# Týdenní objednávka surovin – restaurace Vinohradské dobroty

Agent, který každou neděli ve 20:00 připraví **návrh objednávky surovin** pro českou restauraci
s jídelníčkem měněným každý týden. V pondělí ráno návrh zkontroluje **šéfkuchař**. Objednávka se
dodavatelům odešle **teprve po jeho schválení**.

Domácí úkol z lekce 7 (téma 3: týdenní objednávka surovin, spouštění podle času – CronJob).

> **Zásada celého návrhu: model navrhuje, kód kontroluje, člověk rozhoduje.**
> Model se ptáme jen na dvě věci, které se nedají spočítat (viz [Co rozhoduje model a co kód](#co-rozhoduje-model-a-co-kód)).
> Počty, minima, alergeny a „jedna objednávka na týden“ hlídá kód a databáze, ne prompt.

## Obsah

1. [Architektura](#architektura)
2. [Co rozhoduje model a co kód](#co-rozhoduje-model-a-co-kód)
3. [Proč LangGraph](#proč-langgraph)
4. [Kubernetes: typ zdroje podle způsobu spuštění](#kubernetes-typ-zdroje-podle-způsobu-spuštění)
5. [Databáze](#databáze)
6. [Dokumenty a RAG](#dokumenty-a-rag)
7. [MCP server a jeho nástroje](#mcp-server-a-jeho-nástroje)
8. [Chybové stavy, limity kroků, odolnost](#chybové-stavy-limity-kroků-odolnost)
9. [Testovací scénáře](#testovací-scénáře)
10. [Testovací data](#testovací-data)
11. [Jak to spustit](#jak-to-spustit)
12. [Testy](#testy)
13. [Známá omezení](#známá-omezení)

## Architektura

```mermaid
flowchart LR
    subgraph K3D["k3d cluster (namespace restaurant)"]
        CJ["CronJob weekly-plan<br/>neděle 20:00"] -->|vytvoří| PJ["Job: restaurant.cli plan<br/>(LangGraph agent)"]
        CHEF["Job: restaurant.cli<br/>show / approve / reject<br/>(scripts/chef.sh)"]
        PJ -->|MCP HTTP| MCP["Deployment mcp-server<br/>FastMCP, 8 nástrojů"]
        CHEF -->|MCP HTTP| MCP
        MCP --> PG[("StatefulSet postgres<br/>data + checkpointy<br/>PVC 1 Gi")]
        PJ -->|stav běhu| PG
        CHEF -->|stav běhu| PG
        MCP --- DOCS["docs/*.md (11 dokumentů)<br/>BM25 + vektory"]
    end
    PJ -->|"host.docker.internal:24000"| GW["AI gateway (LiteLLM)<br/>na stroji vývojáře"]
    MCP -->|embeddingy| GW
    GW --> OL["Ollama<br/>qwen3.8:27b, bge-m3"]
    CHEFUSER(["šéfkuchař<br/>pondělí ráno"]) --> CHEF
```

Tok jednoho týdne (graf v [restaurant/graph.py](restaurant/graph.py)):

```mermaid
flowchart TD
    S([start]) --> L["load<br/>menu, prodeje, sklad (MCP)"]
    L -->|"týden už je v DB"| E1([konec: nic nespouštět])
    L --> F["forecast<br/>kód: odhad z historie"]
    F -->|"jídlo bez historie"| ES["estimate<br/>MODEL + RAG"]
    ES -->|"neplatné, max 3×"| ES
    ES -->|"3× neplatné"| FB["fallback<br/>kód: směrnice"]
    F --> N["needs<br/>kód: potřeby − sklad + 10 % rezerva"]
    ES --> N
    FB --> N
    N --> P["purchase<br/>MODEL + RAG: výběr dodavatele"]
    P --> C{"check<br/>kód: celá balení,<br/>alergeny, minima"}
    C -->|"problém, max 3×"| P
    C -->|"3× špatně"| X["fail<br/>zadat ručně"]
    C -->|ok| D["draft_order (MCP)<br/>návrh uložen v DB"]
    D --> A{{"approval<br/>interrupt – čeká na kuchaře"}}
    A -->|"approve [--set]"| SN["send_order (MCP)"]
    A -->|reject| E2([konec])
    A -->|"pravidlo odmítne"| A
```

## Co rozhoduje model a co kód

| Rozhodnutí | Kdo | Jak je to zajištěné |
|---|---|---|
| Odhad prodeje **jídla bez historie** (např. nový koláč) | **model** (uzel `estimate`) | Model jmenuje podobné jídlo a navrhne počet porcí. Kód ho **omezí** na rozsah průměrů existujících jídel a odhad označí pro šéfkuchaře. Po 3 neplatných odpovědích použije kód směrnici. |
| **Volba dodavatele** (a povolené náhrady) | **model** (uzel `purchase`) | Model vybírá jen z nabídek, které vrátil `search_catalog`. Množství nenavrhuje. |
| Odhad prodeje jídla s historií | kód | Průměr z posledních týdnů, týdny bez vaření se nepočítají jako nula. |
| Potřeba surovin, sklad, 10% rezerva | kód | [restaurant/planning.py](restaurant/planning.py) |
| **Celá balení**, cena, součet dodavatele | kód | Dodavatelé prodávají jen celá balení; kód zaokrouhlí nahoru a kuchaři vypíše, kolik zbude a kolik by stačilo bez rezervy. |
| Povolená náhrada (nesmí přidat alergen) | kód | Kontrola proti tabulce `ingredient_substitutes`. |
| **Jedna aktivní objednávka na týden** | databáze | Unikátní částečný index `one_active_batch_per_week`. |
| **Minimální objednávka dodavatele** | kód | Při návrhu i znovu při schválení. |
| Odeslání objednávky | kód | `send_order` odmítne cokoli, co není `approved`. |
| **Schválení** | **člověk** | Mimo agenta, ne jako MCP nástroj. Graf se u `interrupt` zastaví a čeká. |

Agent tak nemůže objednávku sám schválit ani odeslat, i kdyby model chtěl.

## Proč LangGraph

Zadání dovoluje `create_agent`, LangGraph nebo Deep Agents. Zvolil jsem **LangGraph (kostra jako graf, model jen ve dvou uzlech)**:

- **Postup je pevně daný** (načíst → odhadnout → spočítat → vybrat dodavatele → zkontrolovat → čekat na člověka → odeslat). Smyčka „model si sám vybírá nástroje“ (`create_agent`) by nechala model rozhodovat o pořadí a vynechatelných krocích tam, kde to nechceme.
- **Čekání na člověka přes noc a víkend.** `interrupt` + checkpointer v Postgresu uloží stav a proces může skončit. Po schválení se běh obnoví, i v jiném podu.
- **Opakování a limity jsou hrany grafu** (max 3 pokusy u `estimate` i `purchase`, `recursion_limit`), ne věc promptu.
- **Deep Agents** jsou pro dlouhé otevřené úlohy s plánováním a podagenty. Tady by byly zbytečně těžké a hůř předvídatelné.

## Kubernetes: typ zdroje podle způsobu spuštění

Zadání: *typ zdroje vybrat podle toho, jak se práce spouští a jak dlouho trvá*. Manifesty jsou v [k8s/](k8s/) a zdůvodnění je i v komentářích u každého z nich.

| Část | Jak se spouští / jak dlouho trvá | Typ zdroje | Proč ne jiný |
|---|---|---|---|
| **Týdenní plánování** | podle času, každou neděli 20:00, trvá minuty a skončí, jakmile návrh čeká na kuchaře | **CronJob** (`concurrencyPolicy: Forbid`, `timeZone: Europe/Prague`, `activeDeadlineSeconds: 900`, `backoffLimit: 2`) | Deployment by běžel zbytečně celý týden. Forbid zabrání překrytí dvou běhů. |
| **Příkazy kuchaře** (`show`, `approve`, `reject`) | jednorázově, když kuchař chce, trvá sekundy | **Job** ze šablony (`scripts/chef.sh`) | Je to příkaz, který proběhne a skončí. |
| **Naplnění testovacími daty** | jednorázově při prvním nasazení | **Job** (`backoffLimit: 6`, čeká na Postgres) | Doběhne a skončí; opakované spuštění bez `--force` nic nepřepíše. |
| **MCP server** | běží stále, volají ho ostatní pody | **Deployment + Service** | Bezstavová dlouho běžící služba, Kubernetes ji může kdykoli nahradit. |
| **PostgreSQL** | běží stále, vlastní data, která musí přežít restart | **StatefulSet + PVC + headless Service** | Stabilní identita a disk, který zůstane. Deployment s tím počítá jako s odpadním podem. |
| **Hesla a klíč ke gateway** | – | **Secret** vytvořený skriptem, **ne** v gitu | Viz [Secrets](#secrets). |
| **Adresy, aliasy modelů** | – | **ConfigMap** | Nejsou tajné. |

Všechny části sdílí **jeden image** ([Dockerfile](Dockerfile)): co běží, určí příkaz v manifestu. Image běží pod uživatelem bez práv roota.

### Secrets

`.env` je v `.gitignore`. Do clusteru jde klíč ke gateway a heslo k databázi přes `scripts/k8s_secret.sh`
(čte `.env`, heslo k Postgresu vygeneruje náhodně). V repozitáři není žádný klíč ani heslo,
jen [.env.example](.env.example) s placeholderem `<INSERT_GATEWAY_KEY_HERE>`.

## Databáze

PostgreSQL v clusteru (SQLite pro lokální vývoj a rychlé testy; jedna schémata pro obě, viz [restaurant/db.py](restaurant/db.py)).
**12 aplikačních tabulek** + tabulky checkpointů LangGraphu:

| Tabulka | Obsah |
|---|---|
| `restaurant` | název a údaje restaurace |
| `suppliers` | 3 dodavatelé: dny rozvozu, minimální objednávka, dodací lhůta |
| `ingredients` | 40 surovin, jednotky, alergeny |
| `ingredient_substitutes` | povolené i zakázané náhrady |
| `catalog` | co kdo prodává: cena, velikost balení |
| `dishes`, `recipe_lines` | 9 jídel a jejich receptury po surovinách |
| `menu` | co se vaří který týden |
| `sales` | prodeje za 4 týdny |
| `stock` | aktuální sklad (fiktivní) |
| `order_batches`, `order_lines` | objednávky a jejich řádky (`needed_qty`, `min_qty` pro vysvětlení zaokrouhlení) |
| `checkpoints*` | rozpracovaný běh agenta (LangGraph) |

Jedna aktivní objednávka na týden: `UNIQUE INDEX one_active_batch_per_week ON order_batches(week_start) WHERE status IN ('draft','approved','sent')`.

## Dokumenty a RAG

11 českých dokumentů v [docs/](docs/):

| Složka | Dokumenty |
|---|---|
| `receptury/` (5) | kachna na pomerančích, míchaná vajíčka se slaninou, koláč z pohanky, hovězí na nudličky, bramborák s tapiokou |
| `alergeny/` (2) | alergeny surovin a povolené náhrady, shrnutí nařízení 1169/2011 |
| `dodavatele/` (3) | Zelenina Novák, Řeznictví Dvořák, Velkoobchod Mléko & Sucho |
| `provoz/` (1) | směrnice týdenní objednávky |

Vyhledávání je **hybridní**: BM25 (vlastní implementace, bez diakritiky, kmeny a české stop slova) + vektory
(`bge-m3` přes gateway) spojené Reciprocal Rank Fusion. Vektory jsou volitelné: když gateway není, vyhledávání spadne na BM25
(s 30s pauzou před dalším pokusem). Každý nález nese **citaci zdroje**, např.:

```
docs/dodavatele/reznictvi-dvorak.md > Úvod
docs/alergeny/alergeny-surovin-a-nahrady.md > Náhrady surovin
```

Agent RAG používá ve dvou uzlech: `estimate` (jak odhadovat nové jídlo) a `purchase` (pravidla dodavatelů).
Dokumenty a databáze se nesmí rozejít: hlídá to test [tests/test_docs_match_db.py](tests/test_docs_match_db.py).

Kvalita (20 kontrolních otázek, `scripts/eval_rag.py`): správný dokument je na 1. místě u BM25 18/20, u vektorů 18/20, u hybridu 19/20 (v prvních třech 20/20 u všech).
Správná **sekce** na 1. místě: 12/20 BM25, 15/20 hybrid.

## MCP server a jeho nástroje

[restaurant/mcp_server.py](restaurant/mcp_server.py) (FastMCP). V clusteru HTTP (`MCP_URL`), lokálně stdio.
Agent se k datům dostane **jen** přes tyto nástroje:

| Nástroj | Typ | K čemu |
|---|---|---|
| `get_stock` | čtení | Aktuální sklad (volitelně jen vybrané suroviny). |
| `get_menu` | čtení | Jídla vařená v daném týdnu včetně receptur. |
| `get_sales` | čtení | Prodané porce za N týdnů. Týden bez vaření je `null`, ne 0. |
| `search_catalog` | čtení | Kdo surovinu prodává: cena, balení, minimum, dny rozvozu a povolené náhrady. Při překlepu nabídne „Did you mean“. |
| `get_week_order` | čtení | Objednávka, která už na týden existuje (kontrola před návrhem). |
| `search_documents` | čtení | Hledání v dokumentech, vrací úryvky **se zdrojem**. |
| `draft_order` | zápis | Uloží **návrh**, nic neodešle. Odmítne druhou objednávku na týden. |
| `send_order` | zápis | Odešle jen **schválenou** objednávku, nikdy dvakrát. |

Schválení, zamítnutí a úprava množství **nejsou** MCP nástroje, jsou jen v kódu pro kuchaře ([restaurant/cli.py](restaurant/cli.py)).
Každý nástroj má popis určený modelu a chyby jako `ToolError` (např. `send_order` na návrhu: „čekej na kuchaře, neopakuj“).

## Chybové stavy, limity kroků, odolnost

- **Limity:** max 3 pokusy u odhadu a u výběru dodavatele, `recursion_limit` grafu, `activeDeadlineSeconds: 900` u Jobu, timeout a `max_retries=1` u modelu.
- **Selhání:** nedostupný MCP server nebo model končí srozumitelnou českou chybou a kódem ≠ 0. Kubernetes Job zopakuje (`backoffLimit`). Žádná poloviční objednávka nevznikne.
- **Stav přežije restart:** rozpracovaný běh je v Postgresu (`thread_id = order-<pondělí>`), data na PVC.
- **Opakované spuštění je neškodné:** týden, který už je naplánovaný nebo hotový, se znovu nespouští; databáze navíc nedovolí druhou aktivní objednávku.
- **Žádné tajné hodnoty v kódu ani v gitu.**

## Testovací scénáře

Všechny čtyři jsem spustil v clusteru (k3d, model `qwen3.8:27b` přes gateway). Výstupy níže jsou skutečné.
Před nimi: `scripts/chef.sh <příkaz>` spustí příkaz kuchaře jako Job; plánování z CronJobu se vyvolá ručně:
`kubectl -n restaurant create job plan-1 --from=cronjob/weekly-plan`.

### Scénář 1 – běžný případ: od návrhu po odeslání

1. `create job ... --from=cronjob/weekly-plan` → návrh o 21 řádcích, 6 poznámek pro kuchaře, stav `draft`.
2. `scripts/chef.sh show` → kuchař vidí odhad, řádky, součty podle dodavatelů a „K rozhodnutí“ u balení.
3. `scripts/chef.sh approve --set 1=20` → kuchař sníží 40 baget na 20; objednávka přejde na `sent`.

```
[approval] the chef approved order 1
[send] Order sent to Velkoobchod Mléko & Sucho, Zelenina Novák, Řeznictví Dvořák (simulated).
```

Ověřeno: v DB je jedna objednávka `sent`, řádek 1 má množství 20.

### Scénář 2 – složitý případ: nástroje + databáze + RAG + model

Menu má **nové jídlo bez historie** (koláč z pohanky), nové ingredience (pohanková mouka, tapiokový škrob, tahini) a suroviny od tří dodavatelů.
Agent načte menu/prodeje/sklad (`get_menu`, `get_sales`, `get_stock`), vyhledá pravidla v dokumentech (`search_documents`),
zjistí nabídky (`search_catalog`, 22 dotazů do katalogu) a model vybere dodavatele. Log běhu:

```
[load]     loaded the menu, sales and stock for 2026-12-28
[forecast] forecast from history: 4 dishes, 1 need an estimate
[estimate] estimate: Domácí koláč z pohanky = 46 portions like Domácí bramborák s tapiokovou moukou
[needs]    21 ingredients to buy, 22 catalog lookups
[purchase] purchase proposal #1: 21 choices
[check]    draft order 1 saved: 21 lines, 6 notes for the chef
```

Co v tom dělá model a co kód: model jmenoval podobné jídlo a navrhl 46 porcí, kód to ověřil v rozsahu průměrů a označil odhad
jako „model, zkontrolujte“. Zbytek (potřeby, balení, ceny, součty) je kód. Kuchař dostane i vysvětlení zaokrouhlení, např.:

```
- bageta: potřeba 20,4 ks s rezervou, objednáno 40 ks (2× 20). Bez rezervy stačí 20 ks (1×), ušetříte 20 ks.
- citrony: bez rezervy 10 % by nákup nebyl potřeba ... Můžete řádek vynechat.
```

### Scénář 3 – selhání nástroje / služby

Výpadky jsem vyvolal záměrně:

| Co | Jak | Výsledek |
|---|---|---|
| **MCP server nedostupný** | `kubectl scale deploy/mcp-server --replicas=0`, spuštění plánování | `Chyba: Nelze se připojit k MCP serveru: Client failed to connect ...`; Job selže, Kubernetes ho zopakuje (3 pokusy); **v DB 0 objednávek**. |
| **Model (gateway) nedostupný** | `LITELLM_BASE_URL` na mrtvý port | `Chyba: Nelze se spojit s AI gateway (LITELLM_BASE_URL). Běží? ...` po kroku `forecast`; Job selže; **žádný zápis do DB**. |
| **Pod Postgresu smazán uprostřed čekání** | `kubectl delete pod postgres-0` | Data i rozpracovaný běh zůstanou (PVC); kuchařův `status` hlásí „čeká na kuchaře“; Job spuštěný v okamžiku restartu jednou selhal a druhý pokus prošel. |

Po obnovení služeb další plánování proběhne normálně, žádný rozbitý stav nezůstane.

### Scénář 4 – pravidlo zastaví agenta a rozhodne člověk

a) **Agent nesmí sám odeslat.** Dokud kuchař neschválí, je objednávka `draft` a `send_order` ji odmítne.

b) **Kuchař chce pod minimum dodavatele.** Řeznictví Dvořák má minimum 3 000 Kč. Kuchař zruší hovězí kližku (řádek 4):

```
$ scripts/chef.sh approve --set 4=0
[approval] approval not possible: Cannot approve, minimum order not reached -
           Řeznictví Dvořák: 2970.0 CZK, minimum 3000 CZK. Raise a quantity or remove all lines of that supplier.
...
  Řeznictví Dvořák                  2970 Kč  (POD MINIMEM 3000 Kč)
```

Schválení **odmítne kód**, objednávka zůstane `draft`, nic se neodešlo a kuchař může opravit množství nebo dodavatele vyřadit.

c) **Duplicitní událost.** Opakované spuštění plánování pro týden, který čeká na kuchaře nebo už je odeslaný:

```
Týden 2026-12-28 už je naplánovaný a čeká na kuchaře. Nic se nespouští. (show / approve / reject)
Týden 2026-12-28 je hotový. Nic se nespouští.
```

V DB zůstává jediná objednávka. Test: dvě spuštění po sobě i spuštění po odeslání.

Automatizované testy téhož jsou v `tests/` (mj. odeslání návrhu, minimum, alergen v náhradě, přeskočení schvalování, opakované spuštění).

## Testovací data

[restaurant/seed.py](restaurant/seed.py) naplní databázi: 3 dodavatelé, 40 surovin, katalog, 9 jídel (5 aktuálních + 4 starší), 4 týdny prodejů
(generované deterministicky, `seed 42`), sklad. Koláč z pohanky je záměrně **nové jídlo bez prodejů**.
V clusteru ho spouští Job [k8s/30-seed-job.yaml](k8s/30-seed-job.yaml), lokálně:

```bash
uv run python -m restaurant.seed --force          # SQLite data/restaurant.db
uv run python -m restaurant.seed --db postgresql://...  --force
```

## Jak to spustit

Potřebuješ: Docker Desktop, `k3d`, `kubectl`, `uv`, Ollama s modely `qwen3.8:27b` a `bge-m3`.

### 1. AI gateway (lokálně, LiteLLM před Ollamou)

```bash
cp .env.example .env            # doplň vlastní klíč za <INSERT_GATEWAY_KEY_HERE> (libovolný řetězec)
set -a; source .env; set +a
LITELLM_MASTER_KEY="$LITELLM_API_KEY" litellm --config gateway/litellm_config.yaml --host 127.0.0.1 --port 24000
```

Pody se k ní dostanou přes `host.docker.internal:24000` (na Docker Desktop; `host.k3d.internal` tam nefunguje).

### 2. Cluster

```bash
k3d cluster create restaurant
docker build -t restaurant-app:0.1 .
k3d image import restaurant-app:0.1 -c restaurant

kubectl apply -f k8s/00-namespace-config.yaml
scripts/k8s_secret.sh                                  # Secret z .env, heslo k DB náhodně
kubectl apply -f k8s/10-postgres.yaml -f k8s/20-mcp-server.yaml -f k8s/30-seed-job.yaml -f k8s/40-weekly-plan-cronjob.yaml
kubectl -n restaurant get pods
```

### 3. Týdenní běh

```bash
kubectl -n restaurant create job plan-1 --from=cronjob/weekly-plan   # místo čekání na neděli 20:00
kubectl -n restaurant logs job/plan-1                                # trvá cca 2–3 minuty
scripts/chef.sh show
scripts/chef.sh approve --set 1=20      # nebo: approve  /  reject
```

### Lokálně bez Kubernetes

```bash
uv sync
uv run python -m restaurant.seed --force
uv run python -m restaurant.cli plan
uv run python -m restaurant.cli show
uv run python -m restaurant.cli approve --set 1=20
```

Lokální běh používá SQLite a MCP server po stdio (spustí si ho sám).

## Testy

```bash
uv run pytest                                        # SQLite, 171 testů, bez modelu a bez sítě
TEST_PG_URL=postgresql://restaurant@127.0.0.1:55432/restaurant PGPASSWORD=... uv run pytest   # tytéž testy na PostgreSQL
```

Testy neužívají skutečný model (`ScriptedModels` hraje scénář), takže jsou deterministické. Na PostgreSQL má každý test vlastní schéma.
Ověřil jsem je i „zrcadlově“: záměrně rozbitý kód (odeslání návrhu, chybějící kontrola balení, alergenu, minima, přeskočení schválení …) testy chytily.

## Známá omezení

- **Pravidlo o alergenech** se kontroluje, jen když agent vyplní, co nahrazuje (`replaces`).
- **Model píše stereotypně** a občas s překlepem; volba „podobného jídla“ může být sporná, proto se odhad vždy ukazuje kuchaři.
- **BM25 nezná synonyma**; vektory to zmírňují, ale správná sekce na 1. místě není vždy (u dotazu „kdy vozí řezník“ vyjde úvod dokumentu dodavatele).
- **Nové jídlo s krátkou historií** (bramborák má jen 1 týden prodejů) dává hrubý odhad.
- **Drobný schodek se zaokrouhlí na celé balení** (proto poznámky pro kuchaře).
- **Zamítnutí (`reject`)** automaticky nespouští nové plánování.
- **Model musí běžet na stroji vývojáře** (gateway je mimo cluster, odesílání objednávek je simulované).
- **Zprávy v logu grafu jsou anglicky, výstup pro kuchaře česky.**
- Pořadí řazení v PostgreSQL je deterministické jen s locale `C`.
