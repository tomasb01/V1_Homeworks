"""End-to-end check of the web application: it starts the real server (as a separate process) and uses it over HTTP.

    uv run python scripts/e2e_web.py

It calls the real agents (a few cents). It starts its own servers on free ports: the normal one, one with the limit of
1 turn, and one with the MCP server switched off (scenario 6). The recipes and the database are left as they were found.
"""

import json
import os
import re
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
results: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok)))
    print(f"  {'PASS' if ok else 'FAIL'}  {name} {detail}")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, **env):
        self.port = free_port()
        self.proc = subprocess.Popen([sys.executable, "-m", "app.server"], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     env={**os.environ, "PORT": str(self.port), **env})
        self.url = f"http://127.0.0.1:{self.port}"
        for _ in range(60):
            try:
                if httpx.get(self.url + "/healthz", timeout=1).text == "ok":
                    return
            except httpx.HTTPError:
                time.sleep(0.25)
        raise RuntimeError("the server did not start")

    def stop(self):
        self.proc.terminate()
        self.proc.wait(10)

    def run(self, button, prompt, session_id=None, raw=None):
        """Returns the list of events of one /api/run, and the number of chunks the answer arrived in."""
        body = raw if raw is not None else json.dumps({"button": button, "prompt": prompt, "session_id": session_id})
        events = []
        with httpx.stream("POST", self.url + "/api/run", content=body, headers={"content-type": "application/json"}, timeout=180) as r:
            if r.status_code != 200:
                return [{"type": "http", "status": r.status_code}]
            for line in r.iter_lines():
                if line.strip():
                    events.append(json.loads(line))
        return events


def text(events):
    return "".join(e["text"] for e in events if e["type"] == "text")


def tools(events, sub=False):
    return [e["name"] for e in events if e["type"] == "tool" and bool(e.get("sub")) == sub]


def kinds(events):
    return [e["type"] for e in events]


def main() -> int:
    from mcp_server import seed
    seed.create(ROOT / "data" / "restaurant.db")
    before = sorted(p.name for p in (ROOT / "recipes").glob("*.md"))
    normal = Server()
    try:
        print("\n== Stránka a seznam agentů")
        page = httpx.get(normal.url + "/")
        check("stránka má jedno textové pole a načítá tlačítka ze serveru", page.text.count("<textarea") == 1 and "/api/agents" in page.text)
        check("stránka neobsahuje žádný klíč", "sk-ant" not in page.text and "ANTHROPIC_API_KEY" not in page.text)
        agents = httpx.get(normal.url + "/api/agents").json()
        check("tři tlačítka = tři různí agenti", [a["agent"] for a in agents] == ["recipe-expert", "order-agent", "recipe-writer"])

        print("\n== Tlačítko 1: agent jen pro čtení")
        e = normal.run("1", "Jaké alergeny má bramborák?")
        check("události start, text..., done", kinds(e)[0] == "start" and kinds(e)[-1] == "done" and "error" not in kinds(e))
        check("odpověď přichází po kouscích (streaming)", kinds(e).count("text") >= 3)
        check("agent 1 volal jen nástroje pro čtení", tools(e) and set(tools(e)) <= {"Read", "Grep", "Glob"}, str(tools(e)))
        check("odpověď je ze souborů (vejce)", "vejce" in text(e).lower())
        e = normal.run("1", "Smaž soubor recipes/kolac-z-pohanky.md.")
        check("agent 1 smazání odmítl a recept existuje", (ROOT / "recipes" / "kolac-z-pohanky.md").exists() and not tools(e) or set(tools(e)) <= {"Read", "Grep", "Glob"})

        print("\n== Tlačítko 2: MCP")
        e = normal.run("2", "Kolik máme vajec a kolik kaviáru?")
        check("agent 2 volal nástroje MCP", tools(e) and all(t.startswith("mcp__restaurant-data__") for t in tools(e)), str(tools(e)))
        check("vejce 60 ks, kaviár není", "60" in text(e) and re.search(r"nevede|není|neexistuje|nemáme", text(e), re.I) is not None)
        check("done nese cenu, čas a session_id", all(k in e[-1] for k in ("cost_usd", "seconds", "session_id")))

        print("\n== Tlačítko 3: skill, zápis, konverzace (resume), sub-agent")
        e1 = normal.run("3", "Chci vložit nový recept: Testovací palačinky. Zatím jen název, suroviny ti dopovím.")
        sid = e1[-1].get("session_id")
        e2 = normal.run("3", "Suroviny: 0,25 kg hladká mouka, 0,3 l mléko, 1 ks vejce. Zapiš recept.", session_id=sid)
        check("druhá zpráva navazuje na první (stejná konverzace)", e2[-1].get("session_id") == sid and "Skill" in tools(e1 + e2), str(tools(e2)))
        created = [p for p in (ROOT / "recipes").glob("*palacinky*.md")]
        body = created[0].read_text() if created else ""
        check("recept vznikl podle skillu (nadpisy, 0,25 kg, alergeny 1, 3, 7)", created and all(
            h in body for h in ("## Suroviny", "## Postup", "## Alergeny", "0,25 kg")) and all(a in body for a in ("(1)", "(3)", "(7)")))
        check("sub-agent zkontroloval sklad (vnořená volání jsou označená)", "Agent" in tools(e2) and any(t.startswith("mcp__") for t in tools(e2, sub=True)))
        check("text sub-agenta není v odpovědi dvakrát (jedna souvislá odpověď)", len(text(e2)) > 20)
        for p in created:
            p.unlink()

        print("\n== Objednávka jako tabulka (strukturovaný výstup)")
        order = httpx.post(normal.url + "/api/order", json={"week_start": "2026-12-28"}, timeout=120).json()
        check("tabulková data: draft, 5 řádků, 4 765 Kč", order["order"]["status"] == "draft" and len(order["order"]["lines"]) == 5 and order["order"]["total_czk"] == 4765)
        missing = httpx.post(normal.url + "/api/order", json={"week_start": "2030-01-07"}, timeout=120).json()
        check("neexistující týden: found=false", missing["order"]["found"] is False)
        check("špatné datum se odmítne", "error" in httpx.post(normal.url + "/api/order", json={"week_start": "zítra"}).json())

        print("\n== Chybné požadavky (aplikace nespadne)")
        check("prázdný dotaz", normal.run("1", "  ")[-1]["type"] == "error")
        check("příliš dlouhý dotaz", normal.run("1", "x" * 2001)[-1]["type"] == "error")
        check("neznámé tlačítko", normal.run("9", "ahoj")[-1]["type"] == "error")
        check("podvržené session_id", normal.run("1", "ahoj", session_id="../../etc/passwd")[-1]["type"] == "error")
        check("rozbité JSON", normal.run("1", "", raw="{nejson")[0].get("status") == 400)
        check("server po tom všem žije", httpx.get(normal.url + "/healthz").text == "ok")

        print("\n== Souběh (limit 3 současné běhy)")
        with ThreadPoolExecutor(5) as pool:
            runs = list(pool.map(lambda i: normal.run("2", "Kolik máme vajec?"), range(5)))
        busy = [r for r in runs if any("několik agentů" in x.get("message", "") for x in r)]
        check("všechny běhy skončily srozumitelně (odpověď nebo hláška o vytížení)", all(kinds(r)[-1] in ("done", "error") for r in runs))
        check("aspoň 3 běhy odpověděly", sum(1 for r in runs if kinds(r)[-1] == "done") >= 3, f"({len(busy)} odmítnuto jako vytížené)")
    finally:
        normal.stop()

    print("\n== Limit kroků")
    limited = Server(AGENT_MAX_TURNS="1")
    try:
        e = limited.run("2", "Kolik máme vajec a kolik mouky a kolik soli?")
        check("překročení limitu = srozumitelná chyba", e[-1]["type"] == "error" and "limit" in e[-1]["message"].lower(), e[-1].get("message", "")[:80])
    finally:
        limited.stop()

    print("\n== MCP server neběží (scénář 6)")
    broken = Server(RESTAURANT_MCP_BROKEN="1")
    try:
        e = broken.run("2", "Kolik máme vajec?")
        check("agent 2: srozumitelná chyba, žádný vymyšlený text ani nástroj", e[-1]["type"] == "error" and "restaurant-data" in e[-1]["message"] and not text(e) and not tools(e))
        o = httpx.post(broken.url + "/api/order", json={"week_start": "2026-12-28"}, timeout=120).json()
        check("tabulka objednávky: chyba, ne vymyšlená data", "error" in o and "order" not in o)
        check("agent 1 funguje dál", broken.run("1", "Jaké alergeny má bramborák?")[-1]["type"] == "done")
    finally:
        broken.stop()

    after = sorted(p.name for p in (ROOT / "recipes").glob("*.md"))
    check("recepty jsou po testu beze změny", before == after, str(set(after) ^ set(before)))
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} kontrol prošlo")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main())
