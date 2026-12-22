"""Web interface for the chef: read the draft, change quantities, approve or reject.

    uv run python -m restaurant.web            # http://127.0.0.1:8080

It is only another door to the same application as the CLI. It does NOT contain a rule of its own:
the draft, the pack check, the supplier minimum and "send only what is approved" all stay in the
graph and in service.py. This file shows what the chef must see and passes his decision on.

Protection of the one risky action (approve = the order goes to the suppliers):
  * CHEF_PASSWORD set  -> HTTP Basic login (user "kuchar"). In the cluster it comes from the Secret.
  * a CSRF token in a cookie and in every form, and the Origin header must match the Host,
    so another web page cannot make the chef's browser press "Approve".
  * everything that comes from the model or the database is HTML-escaped.
Reload and double click are harmless: a week that is no longer waiting for the chef refuses the command.
"""

import base64
import hmac
import html
import json
import os
import secrets
import warnings
from datetime import date
from urllib.parse import parse_qs, quote

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route

from restaurant.checkpointer import open_checkpointer
from restaurant.cli import explain
from restaurant.graph import build_graph, stream_week, thread_config, week_status
from restaurant.mcp_session import McpSession
from restaurant.service import format_number as num
from restaurant.weeks import next_monday

USER = "kuchar"
RESULTS = {  # the text after a command; the reason of a refusal is shown from the saved state
    "sent": ("ok", "Objednávka byla schválena a odeslána dodavatelům."),
    "rejected": ("ok", "Objednávka byla zamítnuta."),
    "refused": ("err", "Příkaz se nepodařil, objednávka zůstává ke schválení. Důvod je v červeném poli níže."),
    "stale": ("err", "Objednávka se mezitím změnila. Zkontrolujte ji znovu a opakujte příkaz."),
    "notwaiting": ("err", "Tento týden už nečeká na schválení."),
    "invalid": ("err", "Neplatné množství. Zadejte číslo, 0 řádek odstraní."),
}


# ---------------------------------------------------------------- what the application knows about a week

async def read_week(week: str) -> dict:
    """{'status': new|waiting|finished, 'payload': the draft the chef sees, 'outcome': ...} from the saved run."""
    async with open_checkpointer() as saver:
        graph = build_graph(saver, None, None)       # only reads the saved state, no node runs
        state = await graph.aget_state(thread_config(week))
        status = await week_status(graph, week)
    payload = state.interrupts[0].value if state.interrupts else None
    saved = {k: state.values.get(k) for k in ("menu", "forecast", "needs", "choices")}   # what the graph worked from
    return {"status": status, "payload": payload, "outcome": state.values.get("outcome"), **saved}


async def decide(week: str, decision: str, adjust: dict, batch_id: int, models=None) -> str:
    """Pass the chef's decision to the graph. Returns a key of RESULTS."""
    async with open_checkpointer() as saver, McpSession() as mcp:
        graph = build_graph(saver, mcp, models)
        if await week_status(graph, week) != "waiting":
            return "notwaiting"
        state = await graph.aget_state(thread_config(week))
        if state.interrupts[0].value["batch"]["batch_id"] != batch_id:
            return "stale"
        async for _ in stream_week(graph, week, {"decision": decision, "adjust": adjust if decision == "approve" else {}}):
            pass
        state = await graph.aget_state(thread_config(week))
    if state.interrupts:
        return "refused"                              # a hard rule said no; the draft still waits
    status = (state.values.get("outcome") or {}).get("status")
    return {"sent": "sent", "rejected": "rejected"}.get(status, "refused")


# ---------------------------------------------------------------- HTML

e = html.escape


def plain(x: float) -> str:
    """A number for an <input type=number>: a DOT, never the Czech comma (the browser would blank the field)."""
    return f"{x:.6f}".rstrip("0").rstrip(".")

CSS = """
:root{--ink:#222;--mut:#666;--line:#ddd;--bg:#faf8f4;--acc:#7a1f2b;--ok:#1d6b3a;--err:#a11a1a;--warn:#8a5a00}
*{box-sizing:border-box}body{font:16px/1.45 system-ui,sans-serif;color:var(--ink);background:var(--bg);margin:0}
main{max-width:980px;margin:0 auto;padding:16px}h1{font-size:1.5rem;margin:.2em 0}h2{font-size:1.15rem;margin:1.4em 0 .4em}
.sub{color:var(--mut);margin:0 0 1em}.box{background:#fff;border:1px solid var(--line);border-radius:8px;padding:12px 14px;margin:12px 0}
.ok{border-color:var(--ok);color:var(--ok)}.err{border-color:var(--err);color:var(--err);background:#fff5f5}.warn{border-color:#d9a400;background:#fffbea}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:.85rem;color:var(--mut);font-weight:600}td.n,th.n{text-align:right;white-space:nowrap}
input[type=number]{width:6.5em;padding:4px;font:inherit}.reason{color:var(--mut);font-size:.88rem}
.tot{display:flex;justify-content:space-between;gap:8px;font-weight:600;margin-top:4px}.low{color:var(--err)}
.bar{display:flex;gap:10px;flex-wrap:wrap;margin:16px 0}button{font:inherit;padding:10px 18px;border-radius:6px;border:1px solid var(--acc);cursor:pointer}
button.go{background:var(--acc);color:#fff}button.no{background:#fff;color:var(--acc)}ul{margin:.3em 0;padding-left:1.2em}

.dish h3{margin:0 0 2px;font-size:1.08rem}.badge{display:inline-block;font-size:.78rem;border-radius:10px;padding:1px 8px;margin-left:6px;background:#eee;color:var(--mut);font-weight:500}
.badge.est{background:#fff1c2;color:var(--warn)}.stock{color:var(--mut)}.sup{white-space:nowrap}.cover{font-size:.85rem;color:var(--mut)}
.mincard{display:flex;justify-content:space-between;gap:8px;margin-top:6px;padding:6px 10px;border-radius:6px;font-weight:600}
.mincard.good{background:#eaf6ee;color:var(--ok)}.mincard.bad{background:#fdeaea;color:var(--err)}.mincard.none{background:#f1f1f1;color:var(--mut);font-weight:500}
.grand{display:flex;justify-content:space-between;font-size:1.1rem;font-weight:700;padding:8px 4px}
a{color:var(--acc)}@media(max-width:640px){th.h,td.h{display:none}}
"""


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        f"<!doctype html><html lang=cs><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{e(title)}</title><style>{CSS}</style><main>{body}</main></html>", status_code=status)


def chosen_qty(values: list[str], current: float) -> float | None:
    """The quantity of one line. An ingredient used by several dishes has a field in each card: they
    show the same number, and if the chef changed it the cards agree. None = not a valid number."""
    numbers = []
    for given in values:
        try:
            qty = float(given.replace(",", "."))
        except ValueError:
            return None
        if qty < 0 or qty != qty:
            return None
        numbers.append(qty)
    changed = {q for q in numbers if abs(q - current) > 1e-9}
    if len(changed) > 1:
        return None                                   # two cards say different things: do not guess
    return changed.pop() if changed else current


def week_nav(week: str) -> str:
    return (f"<form method=get><label>Týden od (pondělí) <input type=date name=week value='{e(week)}'></label> "
            f"<button class=no>Zobrazit</button></form>")


def render_estimates(items: list[dict]) -> str:
    if not items:
        return ""
    rows = []
    for x in items:
        how = f"model, podle jídla {x.get('analog')}" if x["basis"] == "estimate" else "záloha (model neodpověděl použitelně)"
        limited = f", model navrhl {x['proposed']}, omezeno" if x.get("clamped") else ""
        rows.append(f"<li><b>{e(x['dish'])}: {e(str(x['portions']))} porcí</b> ({e(how)}{e(limited)})"
                    f"<div class=reason>{e(x['reason'])}</div></li>")
    return f"<div class='box warn'><b>Odhady, které je třeba zkontrolovat</b><ul>{''.join(rows)}</ul></div>"


def render_recipes(view: dict, batch: dict) -> tuple[str, set]:
    """Returns the cards and the ids of the order lines that have a quantity field in them."""
    """One card per dish: the WHOLE recipe, and for every ingredient how much is ordered and from whom."""
    menu, forecast = view.get("menu"), view.get("forecast")
    if not menu or not forecast:
        return "", set()                                    # a run saved by an older version: only the supplier summary
    by_ingredient = {l["ingredient"]: l for l in batch["lines"]}
    replaced_by = {c["replaces"]: c["ingredient"] for c in (view.get("choices") or []) if c.get("replaces")}
    needs = {n["ingredient"]: n for n in (view.get("needs") or [])}
    cards, shown = [], set()
    for dish in menu["dishes"]:
        info = forecast["portions"].get(dish["dish"], {})
        portions = info.get("portions")
        badge = {"history": "z historie prodejů", "estimate": "odhad modelu – zkontrolovat",
                 "fallback": "záložní odhad – zkontrolovat"}.get(info.get("basis"), "")
        rows = []
        for r in dish["recipe"]:
            name = r["ingredient"]
            total = f"{num(round(portions * r['qty_per_portion'], 3))} {e(r['unit'])}" if portions else ""
            line = by_ingredient.get(name) or by_ingredient.get(replaced_by.get(name, ""))
            need = needs.get(name)
            if need is None:
                order = "<span class=stock>ze skladu, nic se neobjednává</span>"
                supplier = "–"
            elif line is None:
                order = "<span class=low>odstraněno z objednávky</span>"
                supplier = "–"
            else:
                swap = f" <span class=cover>(místo: {e(name)})</span>" if line["ingredient"] != name else ""
                shared = f"<div class=cover>pro {len(need['used_in'])} jídla dohromady</div>" if len(need["used_in"]) > 1 else ""
                field = (f"<input class=q type=number inputmode=decimal name='qty_{line['line_id']}' value='{plain(line['qty'])}' "
                         f"min=0 step='{plain(line['pack_size'])}' data-line='{line['line_id']}' "
                         f"aria-label='množství {e(line['ingredient'])}'> {e(line['unit'])}")
                shown.add(line["line_id"])
                order = f"{field}{swap}<div class=cover>balení {num(line['pack_size'])} {e(line['unit'])}</div>{shared}"
                supplier = e(line["supplier"])
            rows.append(f"<tr><td>{e(name)}</td><td class='n h'>{num(r['qty_per_portion'])} {e(r['unit'])}</td>"
                        f"<td class=n>{total}</td><td class=n>{order}</td><td class=sup>{supplier}</td></tr>")
        count = f" <span class=badge>{portions} porcí</span>" if portions else ""
        source_class = "badge" if info.get("basis") == "history" else "badge est"
        source = f" <span class='{source_class}'>{e(badge)}</span>" if badge else ""
        cards.append(f"<div class='box dish'><h3>{e(dish['dish'])}{count}{source}</h3>"
                     f"<table><tr><th>Surovina</th><th class='n h'>Na porci</th><th class=n>Pro {portions or '?'} porcí</th>"
                     f"<th class=n>Objednat</th><th>Dodavatel</th></tr>{''.join(rows)}</table></div>")
    return ("<h2>Jídla týdne a co se k nim objednává</h2>"
            "<p class=sub>U každého jídla je celý recept. <b>Množství k objednání můžete měnit přímo tady</b> (po baleních, 0 surovinu "
            "odebere z objednávky), souhrn dole se přepočítá. Surovina použitá ve více jídlech se objednává dohromady.</p>"
            + "".join(cards)), shown


def minimum_card(total: float, minimum: float) -> tuple[str, str]:
    """(css class, inner html) of the minimum-order card. The script in PAGE_SCRIPT builds the same text."""
    if total <= 0:
        return "none", "<span>Nic se neobjednává</span><span></span>"
    if total >= minimum:
        return "good", f"<span>Minimum {num(minimum)} Kč splněno</span><span>✔</span>"
    return "bad", f"<span>POD MINIMEM {num(minimum)} Kč, chybí {num(round(minimum - total))} Kč</span><span>✖ nelze schválit</span>"


def render_lines(batch: dict, own_fields: set) -> str:
    """The order by supplier. The quantities are shown, not edited (they are edited in the dish cards), except for
    lines that no card contains (`own_fields`): they keep a field here so the chef can always change them."""
    by_supplier: dict[str, list[dict]] = {}
    for l in batch["lines"]:
        by_supplier.setdefault(l["supplier"], []).append(l)
    out = []
    for name, lines in by_supplier.items():
        t = batch["supplier_totals"][name]
        kind, inner = minimum_card(t["total_czk"], t["min_order_czk"])
        rows = []
        for l in lines:
            if l["line_id"] in own_fields:
                qty = (f"<input class=q type=number inputmode=decimal name='qty_{l['line_id']}' value='{plain(l['qty'])}' min=0 "
                       f"step='{plain(l['pack_size'])}' data-line='{l['line_id']}' aria-label='množství {e(l['ingredient'])}'> {e(l['unit'])}")
            else:
                qty = f"<span class=sq>{num(l['qty'])}</span> {e(l['unit'])}"
            rows.append(f"<tr data-line='{l['line_id']}' data-unit='{e(l['unit'])}'><td>{e(l['ingredient'])}<div class=reason>{e(l['reason'])}</div></td>"
                        f"<td class=n>{qty}<div class=reason>balení {num(l['pack_size'])} {e(l['unit'])}</div></td>"
                        f"<td class='n h'><span class=sp>{num(round(l['qty'] * l['unit_price_czk']))}</span> Kč</td></tr>")
        out.append(f"<div class=box data-supplier='{e(name)}' data-min='{t['min_order_czk']}'><b>{e(name)}</b><table>"
                   f"<tr><th>Surovina</th><th class=n>Množství</th><th class='n h'>Cena</th></tr>{''.join(rows)}</table>"
                   f"<div class=tot><span>Celkem u dodavatele</span><span><span class=st>{num(t['total_czk'])}</span> Kč</span></div>"
                   f"<div class='mincard {kind} mc'>{inner}</div></div>")
    grand = sum(t["total_czk"] for t in batch["supplier_totals"].values())
    out.append(f"<div class=grand><span>Celkem za celou objednávku</span><span><span id=grand>{num(round(grand))}</span> Kč</span></div>")
    return "".join(out)


# Live preview: when a quantity changes, the same ingredient in other cards follows it and the summary is recomputed.
# It only SHOWS the result. What counts is what the server checks when the chef decides.
PAGE_SCRIPT = """
<script>
(function () {
  var unitPrice = JSON.parse(document.getElementById('prices').textContent);
  function fmt(n) { return (Math.round(n * 1000) / 1000).toString().replace('.', ','); }
  function qtyOf(input) { var q = parseFloat((input.value || '0').replace(',', '.')); return isFinite(q) && q > 0 ? q : 0; }
  function update(source) {
    var qty = {};
    document.querySelectorAll('input.q').forEach(function (i) {
      if (source && i !== source && i.dataset.line === source.dataset.line) i.value = source.value;
      qty[i.dataset.line] = qtyOf(i);
    });
    var grand = 0;
    document.querySelectorAll('[data-supplier]').forEach(function (box) {
      var total = 0;
      box.querySelectorAll('tr[data-line]').forEach(function (tr) {
        var q = qty[tr.dataset.line];     // every line has a field: in a dish card, or in the summary
        var price = q * unitPrice[tr.dataset.line];
        total += price; grand += price;
        var sq = tr.querySelector('.sq'); if (sq) sq.textContent = fmt(q);
        tr.querySelector('.sp').textContent = Math.round(price);
        tr.style.opacity = q > 0 ? 1 : 0.45;
      });
      var min = parseFloat(box.dataset.min), card = box.querySelector('.mc');
      box.querySelector('.st').textContent = fmt(Math.round(total * 100) / 100);
      if (total <= 0) { card.className = 'mincard none mc'; card.innerHTML = '<span>Nic se neobjednává</span><span></span>'; }
      else if (total >= min) { card.className = 'mincard good mc'; card.innerHTML = '<span>Minimum ' + fmt(min) + ' Kč splněno</span><span>✔</span>'; }
      else { card.className = 'mincard bad mc'; card.innerHTML = '<span>POD MINIMEM ' + fmt(min) + ' Kč, chybí ' + Math.round(min - total) + ' Kč</span><span>✖ nelze schválit</span>'; }
    });
    document.getElementById('grand').textContent = Math.round(grand);
  }
  document.addEventListener('input', function (ev) { if (ev.target.classList && ev.target.classList.contains('q')) update(ev.target); });
})();
</script>
"""


def render_week(week: str, view: dict, csrf: str, result: str | None) -> str:
    head = f"<h1>Vinohradské dobroty – objednávka surovin</h1><p class=sub>Týden od {e(week)}</p>{week_nav(week)}"
    if result in RESULTS:
        kind, text = RESULTS[result]
        head += f"<div class='box {kind}'>{e(text)}</div>"
    status, payload, outcome = view["status"], view["payload"], view["outcome"]
    if status == "new":
        return head + "<div class=box>Tento týden zatím není naplánovaný. Plánování se spouští v neděli ve 20:00.</div>"
    if status == "finished":
        text = (outcome or {}).get("message") or f"Stav: {e(str((outcome or {}).get('status')))}"
        return head + f"<div class=box>Týden je uzavřený. {e(text)}</div>"
    batch = payload["batch"]
    cards, in_cards = render_recipes(view, batch)
    own = {l["line_id"] for l in batch["lines"]} - in_cards
    body = head
    if payload.get("error"):
        body += f"<div class='box err'><b>Schválení nebylo možné:</b> {e(payload['error'])}</div>"
    body += render_estimates(payload.get("estimates") or [])
    body += (f"<form method=post action='/decide'><input type=hidden name=csrf value='{e(csrf)}'>"
             f"<input type=hidden name=week value='{e(week)}'><input type=hidden name=batch_id value='{batch['batch_id']}'>"
             f"{cards}"
             f"<h2>Souhrn objednávky č. {batch['batch_id']} podle dodavatelů</h2>"
             f"<p class=sub>Přepočítává se podle množství výše. U každého dodavatele se hlídá minimální objednávka, "
             f"pod ní schválení nepůjde.</p>"
             f"{render_lines(batch, own)}")
    if batch["chef_notes"]:
        notes = "".join(f"<li>{e(n)}</li>" for n in batch["chef_notes"])
        body += f"<div class='box warn'><b>K rozhodnutí (zaokrouhlení na celá balení)</b><ul>{notes}</ul></div>"
    body += ("<div class=bar><button class=go name=action value=approve "
             "onclick=\"return confirm('Schválit a odeslat objednávku dodavatelům?')\">Schválit a odeslat</button>"
             "<button class=no name=action value=reject "
             "onclick=\"return confirm('Opravdu zamítnout celý návrh?')\">Zamítnout</button></div></form>")
    prices = {str(l["line_id"]): l["unit_price_czk"] for l in batch["lines"]}
    body += f"<script type='application/json' id=prices>{json.dumps(prices)}</script>" + PAGE_SCRIPT
    return body


# ---------------------------------------------------------------- the application

def create_app(models=None) -> Starlette:
    csrf_cookie = "csrf"

    def denied(request: Request) -> Response | None:
        password = os.environ.get("CHEF_PASSWORD")
        if not password:
            return None
        header = request.headers.get("authorization", "")
        if header.startswith("Basic "):
            try:
                user, _, given = base64.b64decode(header[6:]).decode().partition(":")
            except Exception:  # noqa: BLE001 - a broken header is simply "not logged in"
                user, given = "", ""
            if hmac.compare_digest(user, USER) and hmac.compare_digest(given, password):
                return None
        return PlainTextResponse("Přihlášení je nutné.", status_code=401, headers={"WWW-Authenticate": 'Basic realm="Kuchar"'})

    def week_of(value: str | None) -> str | None:
        try:
            day = date.fromisoformat(value) if value else next_monday(date.today())
        except ValueError:
            return None
        return day.isoformat() if day.weekday() == 0 else None

    async def home(request: Request) -> Response:
        if (blocked := denied(request)) is not None:
            return blocked
        week = week_of(request.query_params.get("week"))
        if week is None:
            return page("Chyba", "<div class='box err'>Zadejte datum pondělí, například 2026-12-28.</div>" + week_nav(""), 400)
        token = request.cookies.get(csrf_cookie) or secrets.token_urlsafe(24)
        try:
            view = await read_week(week)
        except Exception as ex:  # a service is down: say it clearly, no traceback
            return page("Služba nedostupná", f"<div class='box err'><b>Služba není dostupná.</b> {e(explain(ex))}</div>", 503)
        response = page(f"Objednávka {week}", render_week(week, view, token, request.query_params.get("result")))
        response.set_cookie(csrf_cookie, token, httponly=True, samesite="strict")
        return response

    async def post_decide(request: Request) -> Response:
        if (blocked := denied(request)) is not None:
            return blocked
        origin = request.headers.get("origin")
        if origin and origin.split("://", 1)[-1] != request.headers.get("host"):
            return PlainTextResponse("Neplatný původ požadavku.", status_code=403)
        multi = parse_qs((await request.body()).decode(), keep_blank_values=True)
        form = {k: v[0] for k, v in multi.items()}
        cookie = request.cookies.get(csrf_cookie, "")
        if not cookie or not hmac.compare_digest(cookie, form.get("csrf", "")):
            return PlainTextResponse("Neplatný bezpečnostní token. Načtěte stránku znovu.", status_code=403)
        week = week_of(form.get("week"))
        if week is None or form.get("action") not in ("approve", "reject") or not form.get("batch_id", "").isdigit():
            return PlainTextResponse("Neplatný požadavek.", status_code=400)
        try:
            current = await read_week(week)
            if current["status"] != "waiting":
                result = "notwaiting"
            else:
                adjust = {}
                for line in current["payload"]["batch"]["lines"]:
                    values = multi.get(f"qty_{line['line_id']}")
                    if values is None:
                        continue
                    qty = chosen_qty(values, line["qty"])
                    if qty is None:
                        return RedirectResponse(f"/?week={quote(week)}&result=invalid", status_code=303)
                    if abs(qty - line["qty"]) > 1e-9:
                        adjust[str(line["line_id"])] = qty       # only what the chef really changed
                result = await decide(week, form["action"], adjust, int(form["batch_id"]), models)
        except Exception as ex:  # noqa: BLE001
            return page("Služba nedostupná", f"<div class='box err'><b>Příkaz se nepodařil, nic se neodeslalo.</b> {e(explain(ex))}</div>", 503)
        return RedirectResponse(f"/?week={quote(week)}&result={result}", status_code=303)   # reload does not repeat the command

    async def healthz(_: Request) -> Response:
        return PlainTextResponse("ok")

    return Starlette(routes=[Route("/", home), Route("/decide", post_decide, methods=["POST"]), Route("/healthz", healthz)])


app = create_app()

if __name__ == "__main__":
    import uvicorn

    warnings.simplefilter("ignore")
    if not os.environ.get("CHEF_PASSWORD"):
        print("Upozornění: CHEF_PASSWORD není nastavené, přihlášení je vypnuté. Použijte jen na vlastním počítači.")
    uvicorn.run(app, host=os.environ.get("WEB_HOST", "127.0.0.1"), port=int(os.environ.get("WEB_PORT", "8080")), log_level="warning")
