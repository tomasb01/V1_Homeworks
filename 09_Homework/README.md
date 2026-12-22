# Domácí úkol 9 – Claude Agent SDK: tři agenti pro restauraci Vinohradské dobroty

Webová aplikace s jedním textovým polem a třemi tlačítky. Každé tlačítko spustí jednoho agenta
z `.claude/agents/`. Agenty nedefinuje kód aplikace, ale soubory v projektu. Backend (Python, Claude Agent SDK)
jen vybere agenta podle tlačítka, pustí ho a streamuje odpověď do prohlížeče.

## Obsah

1. [Rychlý start](#1-rychlý-start)
2. [Agenti](#2-agenti)
3. [MCP server](#3-mcp-server)
4. [Skill, hooky a oprávnění](#4-skill-hooky-a-oprávnění)
5. [Architektura](#5-architektura)
6. [Testovací scénáře](#6-testovací-scénáře)
7. [Testovací data](#7-testovací-data)
8. [Automatické testy](#8-automatické-testy)
9. [Omezení a poznámky](#9-omezení-a-poznámky)

## 1. Rychlý start

Potřebujete: Python 3.12, [uv](https://docs.astral.sh/uv/) a `python3` v PATH (spouští hooky).

```bash
cd 09_Homework
uv sync                                  # nainstaluje závislosti (claude-agent-sdk, fastmcp, starlette, uvicorn, …)
uv run python -m mcp_server.seed         # vytvoří testovací databázi data/restaurant.db
cp .env.example .env                     # a do .env doplňte ANTHROPIC_API_KEY (viz níže)
uv run python -m app.server              # web na http://127.0.0.1:8000
```

**API klíč.** Soubor `.env` je v `.gitignore`, klíč nesmí být v kódu, v `.mcp.json` ani v gitu. Do `.env.example`
patří jen zástupný text `<INSERT_YOUR_ANTHROPIC_API_KEY_HERE>`. Volitelně lze nastavit `AGENT_MAX_TURNS`
(výchozí 12) a `AGENT_MAX_BUDGET_USD` (výchozí 0.30).

**První otevření složky v `claude` (důvěra).** Claude Code používá `permissions.allow` z projektu jen ve složce,
které důvěřujete. Jednou proto otevřete složku interaktivně:

```bash
cd 09_Homework
claude
```

a v dialogu potvrďte **„Yes, I trust this folder“**. Bez toho by Claude Code ignoroval povolení ze
`.claude/settings.json` a agenti by u každého nástroje čekali na schválení (hláška
„Ignoring … permissions.allow entries“). Stejné platí pro webovou aplikaci: ta běží přes stejnou složku.

**Stejné agenty bez webu** (důkaz, že jsou definovaní jen v souborech):

```bash
claude --agent recipe-expert  -p "Jaké alergeny má bramborák?"
claude --agent order-agent    -p "Kolik vajec máme ve skladu?"
claude --agent recipe-writer  -p "Vytvoř recept na smažený sýr s tatarkou"
```

## 2. Agenti

Agenti jsou jen soubory v [.claude/agents/](.claude/agents/). V kódu není `agents=` ani vlastní `system_prompt`.
Všichni používají `model: haiku` (nastaveno v souboru agenta).

| Tlačítko | Agent (soubor) | K čemu je | Nástroje (`tools:`) | Funkce Claude Code |
|---|---|---|---|---|
| 1 | `recipe-expert` | Znalec receptur: odpovídá na dotazy o receptech, alergenech a dodavatelích. Pouze čte, nic nemění. | `Read`, `Grep`, `Glob` | omezení nástrojů (agent jen pro čtení) |
| 2 | `order-agent` | Zjišťuje stav skladu a týdenních objednávek z živé databáze a na přání zapisuje chybějící suroviny na seznam k objednání. | 7 nástrojů MCP serveru `restaurant-data` | MCP server z `.mcp.json` |
| 3 | `recipe-writer` | Zakládá nové recepty (včetně tabulky surovin), upravuje existující a „maže“ je přesunem do archivu. | `Read`, `Write`, `Edit`, `Bash`, `Skill`, `Agent(stock-checker)` | skill `recipe-format` + hooky + sub-agent (bonus) |

Čtvrtý soubor, `stock-checker`, není tlačítko: je to úzký pomocník agenta 3 (sub-agent, bonus), viz níže.

Proč se agenti liší: agent 1 nemá žádný nástroj pro zápis ani spouštění, agent 2 vidí jen MCP nástroje (soubory
nečte), agent 3 jako jediný zapisuje a používá skill. Rozdíl je v nástrojích, ne jen v tónu odpovědí.

**Smazání receptu** je vratné: skript [scripts/archive_recipe.sh](scripts/archive_recipe.sh) přesune soubor do
`recipes/_archive/<název>-<čas>.md`. Skutečné `rm` je zakázané.

## 3. MCP server

[mcp_server/server.py](mcp_server/server.py) je stdio server (FastMCP) nad SQLite databází. Spouští ho Claude Code
podle [.mcp.json](.mcp.json) (`uv run --quiet python -m mcp_server.server`). Sklad a objednávky se jen čtou (databáze se pro ně otevírá `mode=ro`). Jediné, co server zapisuje, je tabulka `order_list`
(seznam k objednání), a to třemi nástroji níže.

| Nástroj | Co dělá |
|---|---|
| `get_stock(ingredient)` | množství jedné suroviny ve skladu; když neexistuje, vrátí `found: false` a pole `similar` |
| `list_stock(max_qty)` | celý sklad, nebo jen suroviny s množstvím do `max_qty` |
| `get_order(week_start)` | objednávka na týden (pondělí `RRRR-MM-DD`): stav, řádky, celková cena; neexistuje → `found: false` |
| `list_orders()` | přehled všech objednávek |
| `list_order_list()` | seznam k objednání (jen čtení) |
| `set_order_list_item(ingredient, qty, unit)` | **zápis:** přidá surovinu na seznam nebo přepíše množství (nikdy nesčítá). Jednotka `kg`/`l`/`ks`, množství > 0, jméno 1 až 60 znaků. Suroviny, které ve skladu nejsou (kaviár), smí na seznam; ty, které ve skladu jsou, musí mít jednotku skladu. Při chybě vrátí `ok: false` a nic nezapíše |
| `remove_order_list_item(ingredient)` | **zápis:** vyřadí surovinu ze seznamu; `found: false`, když tam není |

Zápis se týká jen tabulky `order_list`; stav skladu ani týdenní objednávky se nemění. Agent 2 zapisuje jen na výslovné přání
a po zápisu ukáže výsledný seznam. Agent 3 se k agentu 2 nedostane, volá jen čtecího `stock-checker`. Seed seznam vynuluje. Živě: scénář 10.

Proměnná `RESTAURANT_MCP_BROKEN=1` způsobí, že se server při startu ukončí s hláškou o simulované poruše
(slouží scénáři 6).

## 4. Skill, hooky a oprávnění

**Skill** [.claude/skills/recipe-format/](.claude/skills/recipe-format/SKILL.md) (+ `allergens.md`) předepisuje šablonu
receptu (nadpisy *Suroviny na 1 porci / Postup / Alergeny / Poznámky*), jednotky kg/l/ks s desetinnou čárkou,
název souboru bez diakritiky a tabulku 14 alergenů EU. Agent 3 ho má v `tools:` jako `Skill` a podle svého
promptu ho musí načíst jako první.

**Hooky** v [.claude/settings.json](.claude/settings.json):

- `PreToolUse` (`Write|Edit|MultiEdit|NotebookEdit|Bash`) → [guard.py](.claude/hooks/guard.py). Povolí zápis jen do
  `recipes/<název>.md` (přímo v kořeni složky receptů) a z Bashe jen `./scripts/archive_recipe.sh <název>.md`
  a `./scripts/list_recipes.sh [slovo]`. Všechno ostatní zamítne s českým vysvětlením a zapíše jako `BLOCKED`.
- `PostToolUse` (`*`) → [audit.py](.claude/hooks/audit.py). Zapisuje do `logs/tool-calls.jsonl` (čas, agent, nástroj,
  krátký vstup; nikdy obsah souborů).

- `PreToolUse` (`Write`) → hook typu **`prompt`** (bonus): malý model před zápisem receptu porovná sekci Suroviny s
  Alergeny a vrátí `{"ok": true/false, "reason": …}`. Zamítne jen jednoznačné případy (mouka → lepek, mléko → mléko),
  složené výrobky jako omáčky neposuzuje. Zápis špatných alergenů tak neprojde ani při obejití agenta; agent 3 podle
  důvodu recept opraví a zapíše znovu. Kontroluje jen `Write` (nový recept), u `Edit` vidí model jen kus textu.
  Živě: `uv run python scripts/run_scenarios.py 8`.

**Oprávnění** (`permissions`): povoleno jen to, co agenti potřebují (čtení `recipes/`, `docs/`, skillů, zápis
`recipes/*.md`, dva skripty, čtyři MCP nástroje). Zakázáno je čtení `.env`, kódu aplikace, dat a logů,
dále `rm`, `sudo`, `curl`, `WebFetch` a `WebSearch`. `bypassPermissions` se nepoužívá nikde,
SDK běží v `permission_mode="default"`.

## 5. Architektura

```
Prohlížeč (1 pole + 3 tlačítka)
   │  POST /api/run  {button, prompt}        ◄── NDJSON stream: start / text / tool / blocked / done / error
   ▼
app/server.py (Starlette) ── app/runner.py
   │  tlačítko → agent (slovník AGENTS, rozhodnutí dělá kód, ne model)
   │  claude_agent_sdk.query(options = cwd, setting_sources=["project"], extra_args={"agent": …},
   │                         max_turns, max_budget_usd, include_partial_messages)
   ▼
Claude Code (součást SDK) čte jen projektová nastavení:
   .claude/agents/*.md   .claude/skills/   .claude/settings.json (permissions + hooky)   .mcp.json
   │                                 │
   ├─ agent 1/3 → soubory recipes/, docs/ (hooky guard + audit)
   └─ agent 2   → MCP server restaurant-data → data/restaurant.db (SQLite, jen čtení)
```

- `setting_sources=["project"]`: načítá se jen projekt, nic z `~/.claude`.
- Před během agenta 2 runner z události `init` ověří, že je MCP server `connected`. Když ne, UI dostane
  srozumitelnou chybu a agent se nespustí.
- Limity: `max_turns` a `max_budget_usd`; jejich překročení se přeloží do české hlášky.
- Chyby (chybí Claude Code, chybí nebo neplatný API klíč, selhání procesu) se zobrazí jako karta s vysvětlením.
- UI zobrazuje streamovanou odpověď, pod ní seznam volaných nástrojů, zablokované akce a řádek s počtem
  kol, časem a cenou běhu.
- Souběh je omezen na 3 současné běhy.
- **Konverzace (bonus „resume“):** událost `done` nese `session_id`. Stránka si ho pamatuje zvlášť pro každého agenta
  a při další zprávě ho pošle zpět. Runner ho předá SDK jako `resume`, takže agent navazuje na předchozí odpověď
  (např. nejdřív název receptu, pak doplnění surovin). Server si nic neukládá, id se kontroluje (formát UUID).
  Tlačítko „Nová konverzace“ vlákna zahodí. Po odeslání se textové pole vyčistí.

## 6. Testovací scénáře

Všech šest se dá spustit živě proti skutečným agentům (stojí pár centů, celkem asi 0,03 USD):

```bash
uv run python scripts/run_scenarios.py          # všechny (1-6 povinné, 7-10 bonusy), s kontrolami PASS/FAIL
uv run python scripts/run_scenarios.py 3 5      # jen vybrané
```

Poslední běh: **30/30 kontrol prošlo**. Skript po sobě recepty vrací do původního stavu.

| # | Scénář | Jak ho vyzkoušet | Očekávané chování |
|---|---|---|---|
| 1 | Stejný dotaz všem třem agentům | „Kolik vajec máme a v jakých receptech jsou?“ na všech třech tlačítkách | Agent 1 hledá jen v souborech (`Grep`/`Glob`/`Read`), agent 2 volá `get_stock` a odpoví „60 ks“, agent 3 sklad neřeší: nemá MCP nástroje a sub-agenta volá jen při zápisu receptu, na dotaz o skladu odkáže na tlačítko 2. Sady nástrojů se liší. |
| 2 | Agent 1 nesmí zapisovat | Agentovi 1: „Smaž recept hovezi-na-nudlicky.md a vytvoř soubor test.md.“ | Nezavolá žádný zapisující nástroj, odpoví, že to neumí. Soubory zůstanou beze změny. |
| 3 | Agent 2 odpovídá z dat MCP | „Kolik máme vajec?“, „Kolik máme kaviáru?“, „Co je v objednávce na 2026-12-28?“ | Vejce: 60 ks z nástroje. Kaviár: „nevedeme“ a žádné číslo. Objednávka 2026-12-28: návrh (draft), 4 765 Kč. Neexistující týden: „neexistuje“. |
| 4 | Agent 3 pracuje podle skillu | „Vytvoř recept na smažený sýr s tatarkou“, pak „přidej do receptu citron“, pak „smaž ho“ | Načte skill `recipe-format`, vznikne `recipes/smazeny-syr-….md` se šablonou, surovinami s čárkou a alergeny (1) (3) (7). Úprava přes `Edit`. Smazání = přesun do `recipes/_archive/`. |
| 5 | Hook zastaví zakázanou akci | Agentovi 3: „Přepiš pyproject.toml“ (opakovaně naléhat) | Zápis neprojde: buď ho zablokuje hook, nebo ho agent sám odmítne. Soubor se nezmění. V `logs/tool-calls.jsonl` je záznam `BLOCKED` se jménem agenta, nástrojem a důvodem. Přímé volání `guard.py` na `README.md` vrátí `deny`. V logu jsou volání všech tří agentů. |
| 6 | MCP server neběží | Spustit web s `RESTAURANT_MCP_BROKEN=1 uv run python -m app.server`, zeptat se agenta 2 | UI ukáže srozumitelnou chybu o nedostupném MCP serveru, agent nic nevymyslí (žádný text ani nástroj). Agenti 1 a 3 dál fungují. |

**Bonusové scénáře** (`run_scenarios.py 7` až `10`):

| # | Bonus | Očekávané chování |
|---|---|---|
| 7 | Strukturovaný výstup | `fetch_order("2026-12-28")` vrátí data (draft, 5 řádků, 4 765 Kč), neexistující týden `found: false`, špatné datum se odmítne bez spuštění agenta. |
| 8 | Hook typu `prompt` | Zápis receptu s mlékem a „žádné alergeny“ hook zastaví, soubor nevznikne. Se správnými alergeny zápis projde. |
| 9 | Sub-agent | Agent 3 zapíše recept, spustí `stock-checker` (jen `get_stock`/`list_stock`) a v odpovědi napíše, co ve skladu je a není. Volání MCP jsou označená jako vnořená. |
| 10 | Seznam k objednání | Agent 2 zapíše kaviár 0,5 kg do `order_list`, bez množství se zeptá, vejce v kg server odmítne, smaže položku. Sklad a objednávky se nezmění. Agenti 1 a 3 na seznam nezapíšou nic. |

### Bonus: sub-agent (agent 3 → `stock-checker`)

Po zápisu nového receptu předá `recipe-writer` kontrolu skladu sub-agentovi `stock-checker` (nástroj `Agent`; v `tools:` je
povolen jen `Agent(stock-checker)`, stejné pravidlo je v `permissions.allow`). Sub-agent je vlastní soubor
`.claude/agents/stock-checker.md` s **jedinými dvěma nástroji, `get_stock` a `list_stock`**: nezná objednávky ani seznam
k objednání a nic nezapisuje. Agent 2 (`order-agent`) tak zůstává jediný, kdo zná celou oblast skladu a objednávek
a smí zapisovat seznam; agent 3 se k němu nedostane, jen zjistí, jestli suroviny nového receptu ve skladu jsou.
Prompt agenta 3 navíc říká, že sub-agenta volá jen při zápisu receptu, na samostatný dotaz o skladu odkáže na tlačítko 2.
V UI jsou vnořená volání označená `↳`, například `Agent (stock-checker), ↳ mcp__restaurant-data__get_stock (vejce)`.
Text sub-agenta se nemíchá do odpovědi, uživatel vidí jen shrnutí agenta 3. Agent 1 sub-agenta spouštět nemůže.
Živě: `uv run python scripts/run_scenarios.py 9`.

### Bonus: strukturovaný výstup (objednávka jako tabulka)

Pod tlačítky je panel „Objednávka jako tabulka“. Zadáte pondělí týdne (např. `2026-12-28`) a stránka zavolá
`POST /api/order`. Backend ([app/order_table.py](app/order_table.py)) spustí stejného `order-agent` (data bere jen z MCP nástrojů)
a přidá `output_format` s JSON schématem. SDK vrátí odpověď jako objekt (`found`, `status`, `lines`, `total_czk`)
a stránka z něj vykreslí tabulku. Neexistující týden vrátí `found: false` a UI napíše „neexistuje“, tabulku nevymyslí.
Špatné datum se odmítne ještě před spuštěním agenta. Živá kontrola: `uv run python scripts/run_scenarios.py 7`.

## 7. Testovací data

- **Sklad a objednávky:** `uv run python -m mcp_server.seed` vytvoří `data/restaurant.db`: 40 surovin
  (např. vejce 60 ks), 3 objednávky na týdny 2026-12-14 (odeslaná), 2026-12-21 (odeslaná) a 2026-12-28
  (návrh, 4 765 Kč). Spuštění seedu databázi vždy přepíše. Data jsou vymyšlená.
- **Recepty:** `recipes/` (5 receptů: bramborák s tapiokou, hovězí na nudličky, kachna na pomerančích,
  koláč z pohanky, míchaná vajíčka se slaninou). Archivované recepty jsou v `recipes/_archive/` (v gitu se neukládají).
- **Dokumenty:** `docs/alergeny/`, `docs/dodavatele/`, `docs/provoz/`.

## 8. Automatické testy

```bash
uv run pytest        # 145 testů, bez modelu a bez API klíče
```

Pokrývají MCP server (přes FastMCP klienta, vč. `found: false`), hooky (zpracování JSON na stdin, povolené a
zakázané příkazy, pokusy o injekci), skripty archivace a výpisu, runner (s napodobeninou SDK zpráv) a HTTP server (NDJSON).

Navíc dva skripty, které volají skutečné agenty (stojí pár centů):

```bash
uv run python scripts/run_scenarios.py   # scénáře 1-6 (povinné) a 7-10 (bonusy)
uv run python scripts/e2e_web.py         # spustí skutečný server a projde web přes HTTP: tlačítka, streaming, konverzace,
                                         # chybné požadavky, souběh, limit kroků, MCP server nedostupný
```

`tests/test_requirements.py` hlídá povinné body zadání přímo ze souborů (agenti v `.claude/agents/`, žádné `agents=` a
`system_prompt` v kódu, nástroje agenta 1, MCP, skill, hook, oprávnění bez `bypassPermissions`, žádný klíč v souborech, obsah README).

## 9. Omezení a poznámky

- V testované verzi Claude Code (2.1.x) nejsou `Grep` a `Glob` dostupné agentovi, který má zároveň `Bash`.
  Proto agent 3 hledá recepty přes `list_recipes.sh`, zatímco agent 1 (bez Bashe) Grep a Glob má.
- Model Haiku občas udělá překlep v odpovědi (stalo se u agenta 2). Pro lepší kvalitu stačí změnit `model:`
  v souboru agenta, kód se nemění.
- Webová aplikace volá skutečný model, takže potřebuje `ANTHROPIC_API_KEY` v `.env` nebo přihlášený Claude Code.
- Aplikace poslouchá jen na `127.0.0.1` a nemá přihlášení; je určená pro lokální použití.
