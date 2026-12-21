# Hlídač nabídek: tool calling s LLM (hledání produktu, kontrola obrázku, převod měny)

Python aplikace, která komunikuje s LLM (OpenAI) a nechá model **samostatně rozhodnout, jaké nástroje potřebuje**, aby odpověděl. Aplikace nástroje skutečně spustí, jejich výsledky (nebo chyby) vrátí modelu a ten z nich složí finální odpověď.

## Use case

**Problém.** Najít nejlevnější konkrétní produkt (například černý MacBook s čipem M5 v Německu) je ruční práce: projít srovnávače cen, ověřit, že nabídka odpovídá variantě (barva, čip, nové zboží), podívat se na fotku a přepočítat cenu na koruny. Aplikace to udělá z jedné věty.

**Vstup:**

> Najdi nejlevnější černý Apple MacBook M5 v Německu, ověř podle obrázku, že je černý, a cenu převeď do CZK.

**Výstup (skutečný běh):**

> Nejlevnější nabídka, kterou jsem našel, je **Apple MacBook Pro 14″ s čipem M5, Space Black** za **1 689 €** na německém srovnávači idealo. Obrázek produktu potvrzuje, že je černý. Při aktuálním kurzu je to přibližně **41 176 Kč**.
>
> Idealo uvádí cenu „od“; konkrétního prodejce a přesnou konfiguraci nejlevnější nabídky se mi nepodařilo ověřit.

**Proč právě tento případ.** Přirozeně vyžaduje vše, co zadání po tool callingu chce: několik různých nástrojů, **řetězení** (cena z webu je vstupem převodu měny), **souběžná volání** (kontrola obrázku a převod jsou na sobě nezávislé) a hodně míst, kde se něco **pokazí** (stránka se nenačte, obrázek nejde stáhnout, měna neexistuje). Aplikace není omezená na notebooky: stejně funguje pro jiný produkt, zemi i měnu.

## Flow

### Jeden dotaz krok za krokem

Tohle je skutečný průběh dotazu výše (časy z konzole):

```
Uživatel: „Najdi nejlevnější černý MacBook M5 v Německu, ověř obrázek, cenu v CZK“
│
├─ Kolo 1   LLM ► web_search(query, country=germany, requirements=[např. černý, základní M5, nové zboží, obchod v Německu])
│           Tavily vrátí kandidáty ► Jev je souběžně ohodnotí ► LLM dostane nejlepší se skóre             (2,9 s)
│
├─ Kolo 2   LLM ► read_page(stránka srovnávače idealo, „nejnižší cena nového MacBooku Pro 14 M5“)
│           Python vrátí text stránky s cenami                                                              (0,3 s)
│
├─ Kolo 3   LLM ► check_image(fotka produktu, „je to Space Black?“)      ┐ souběžně
│           LLM ► convert_currency(1689 EUR ► CZK)                        ┘                                 (3,3 s)
│           „Yes, it appears to be Space Black.“   ·   41 176,13 CZK
│
└─ Konec    LLM ► finální odpověď: cena v EUR i CZK, co se ověřilo a co ne
```

Model v každém kole vidí všechny dosavadní výsledky a sám se rozhoduje, co dál. Pořadí volání není napevno v kódu: kód jen nabízí nástroje a spouští ty, které si model vyžádá.

### Obecná smyčka (`main.py`)

```
Uživatel ─► LLM ──► potřebuje nástroj? ── ne ─► finální odpověď
              ▲            │ ano
              │            ▼
              │   validace argumentů (Pydantic)
              │            ▼
              │   spuštění nástrojů (souběžně)
              │            ▼
              └──── výsledky (nebo chyby) zpět do LLM
```

1. Uživatel zadá dotaz, ten se spolu s popisem nástrojů pošle LLM.
2. LLM buď odpoví rovnou, nebo požádá o jeden či více nástrojů.
3. Python každý požadavek zvaliduje a nástroj spustí. Nezávislé nástroje z jednoho kola běží **paralelně** (`ThreadPoolExecutor`).
4. Výsledky se vrátí LLM. Ten může požádat o další nástroje (kola na sebe navazují) nebo odpovědět.
5. Smyčka má limit 10 kol. V posledním kole se nástroje vypnou a LLM musí odpovědět s tím, co našel, a říct, co neověřil.

Když nástroj selže (neplatné argumenty, 404, nedostupná služba), nespadne nic: chyba se vrátí modelu jako výsledek `{"error": "..."}` a ten na ni zareaguje, například zkusí jiný obrázek, nebo uživateli řekne, že ověření nešlo.

### Kdo co dělá

| Součást | Úloha |
|:--|:--|
| **LLM (OpenAI)** | Rozumí dotazu, rozhoduje, které nástroje zavolat a s jakými argumenty, a píše finální odpověď |
| **Python (`main.py`, `tools.py`)** | Validuje argumenty, nástroje skutečně spouští, ošetřuje chyby a drží smyčku |
| **Tavily** | Hledání na webu a čtení stránek |
| **Jev (volitelně)** | Rychlé a levné hrubé třídění výsledků hledání před LLM |
| **OpenAI vision** | Odpovídá na otázky o obrázku |
| **Frankfurter (ECB)** | Aktuální kurzy měn |

## Jak jsem k tomu přistoupil

### Postup

1. **Vybral jsem use case**, který přirozeně potřebuje řetězení, souběh a selhání (viz výše), a zvolil nástroje podle něj: hledání na webu, čtení stránky, kontrola obrázku a převod měny.
2. **Nástroje jsem postavil samostatně a ověřil je bez LLM.** `tools.py` obsahuje implementaci, validaci i schémata, `try_tool.py` zavolá jeden nástroj ručně. Dokud nástroje nefungovaly a neuměly selhat srozumitelně, LLM jsem do hry nepouštěl.
3. **Pak smyčka**: nejdřív jednoduchá verze, která nástroje spouští po jednom, potom souběžné spouštění nezávislých nástrojů.
4. **Chyby a limity**: každá chyba nástroje se vrací modelu, selhání OpenAI se překládá na srozumitelnou hlášku a smyčka má strop kol.
5. **Pět testovacích scénářů** ze zadání a na nich jsem odhaloval, co ještě nefunguje (viz další tabulka).
6. **Bonusy až nakonec**, vždy jako samostatný krok s měřením: testy, Jev filtr, logování, úspora tokenů, historie konverzace.

### Co jsem po cestě zjistil a jak jsem to změnil

Důležité je, že každé rozhodnutí vychází z něčeho, co jsem viděl v logu nebo naměřil, ne z odhadu.

| Co se stalo | Co jsem zjistil | Řešení |
|:--|:--|:--|
| Cena z úryvků hledání nebyla spolehlivá | Úryvek často cenu neobsahuje, nebo ji nespojuje s konkrétní variantou. Celá stránka srovnávače má až 28 000 znaků, většinou filtry | Přidal jsem nástroj `read_page`, který vrací jen části stránky relevantní k dotazu |
| Kontrola barvy z popisků obrázků | Zkoušel jsem využít popisky obrázků, které vrací Tavily. Byly hrubé a někdy mylné (stříbrný notebook vs. „tmavě šedá“ podle vision modelu) | `check_image` vždy volá vision model: je jednodušší i přesnější |
| Dotaz se zacyklil, 10 kol bez odpovědi | LLM hledal přesného prodejce, kterého stránka srovnávače neuvádí. Moje testy přitom hlásily PASS, protože kontrolovaly jen použité nástroje | V posledním kole se nástroje vypnou a LLM musí odpovědět s tím, co ví. Prompt říká, kdy přestat. Opravil jsem test, aby bez odpovědi selhal |
| Selhání OpenAI by ukončilo program | Špatný klíč, vyčerpaný kredit nebo výpadek sítě by skončily dlouhým výpisem chyby (vyčerpaný kredit se při testování opravdu objevil) | Jedno místo (`ask_llm`), které je překládá na srozumitelné hlášky. Krátké výpadky OpenAI knihovna sama zopakuje |
| Chtěl jsem rychlý filtr před LLM (Jev) | První verze s otázkou ano/ne hlásila „není nové zboží“ i tam, kde text o stavu zboží mlčel | Tři možnosti místo dvou: splněno, popřeno, neuvedeno. Mlčení už se netrestá jako rozpor |
| Jev ohodnotil M5 Pro jako M5 | U vágního požadavku „čip je Apple M5“ měl model s čipem M5 **Pro** skóre 1,00 | Prompt vede LLM k přesným formulacím („základní M5, ne M5 Pro nebo Max“), s nimiž ho Jev správně vyřadil |
| Dotaz „žral“ tokeny | V logu: výsledky nástrojů mají dohromady ~6 000 tokenů, ale vstup LLM ~40 000, protože se každý výsledek posílá znovu při každém kroku | Limity velikosti výsledků u zdroje (vstup při stejném kroku o 15 až 45 % menší) |
| Zhuštění starých výsledků nepomohlo | Přepsání staré zprávy zahodí cache OpenAI. Cache pokrývala jen 1 065 tokenů místo ~2 500, takže úspora ~450 tokenů na krok vycházela ve ztrátě | Zhuštění jsem odstranil. Historie se jen přidává na konec a test hlídá, že se dříve odeslané zprávy nepřepisují |

### Zásady, kterými jsem se řídil

- **Měřit, než něco optimalizuji**, a nepovedenou úpravu vrátit zpět (zhuštění historie).
- **Každou změnu ověřit testem a živým během.** Automatické testy jdou bez internetu a klíčů, a spolehlivost jsem ověřil tím, že jsem do kódu úmyslně zanesl chyby a sledoval, jestli je testy chytí.
- **Nepřikrášlovat.** Model má v promptu napsáno, ať uvádí jen to, co viděl ve výsledcích nástrojů, a řekne, co nešlo ověřit. Při kontrole odpovědí jsem tvrzení (například prodejce nebo barvu) porovnával s úplnými výsledky nástrojů v `agent.log`.

## Splnění zadání

| Požadavek | Kde |
|:--|:--|
| Celý workflow dotaz → LLM → nástroj → výsledek zpět → odpověď | `main.py`, funkce `run()` |
| Alespoň 3 různé nástroje | 4 nástroje v `tools.py` |
| Dotaz s více než jedním nástrojem, více po sobě jdoucích tool callů | Testovací dotaz 4, viz Flow |
| Zpracování a validace argumentů od LLM | Pydantic modely, funkce `execute_tool()` |
| Ošetření chyby nástroje a reakce LLM na ni | `execute_tool()` vrací `{"error": ...}`, testovací dotaz 5 |
| Oddělení nástrojů od hlavní logiky | `tools.py` vs. `main.py` |
| API klíč mimo zdrojový kód a mimo Git | `.env` (v `.gitignore`), šablona `.env.example` |
| Alespoň 5 testovacích dotazů pro 5 scénářů | `test_queries.py`, tabulka níže |
| README, závislosti, popis nástrojů, ukázkové dotazy | Tento soubor a `pyproject.toml` |

## Spuštění

Potřebuješ Python 3.12+ a [uv](https://docs.astral.sh/uv/).

1. Naklonuj repozitář a přejdi do jeho složky:
   ```bash
   git clone https://github.com/tomasb01/V1_Homeworks.git
   cd V1_Homeworks/01_Homework
   ```
2. Vytvoř soubor `.env` ze šablony a vyplň své klíče:
   ```bash
   cp .env.example .env
   ```
   | Proměnná | Odkud ji vzít | Povinná |
   |:--|:--|:--|
   | `OPENAI_API_KEY` | https://platform.openai.com/api-keys | ano |
   | `TAVILY_API_KEY` | https://tavily.com (vyhledávání na webu) | ano |
   | `OPENROUTER_API_KEY` | https://openrouter.ai/keys (zapne filtr Jev, vyžaduje dobitý kredit) | ne |
   | `OPENAI_MODEL` | název modelu s podporou nástrojů a obrázků, výchozí `gpt-6-luna` | ne |

   Soubor `.env` je v `.gitignore` a do repozitáře se nikdy nenahrává.
3. Spusť aplikaci (`uv` při prvním spuštění samo nainstaluje závislosti):
   ```bash
   uv run main.py "Kolik je 1199 EUR v korunách?"
   ```
   Bez zadaného dotazu se aplikace zeptá sama.
   Bez `uv` lze závislosti nainstalovat z `requirements.txt` (Python 3.12+) a spustit přes `python`:
   ```bash
   python -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   python main.py "Kolik je 1199 EUR v korunách?"
   ```
4. Nebo spusť **interaktivní chat**, kde každá otázka může navazovat na předchozí (viz „Chat a historie konverzace“):
   ```bash
   uv run main.py --chat
   ```

Další příkazy:

```bash
uv run pytest               # automatické testy (rychlé, bez internetu a bez klíčů)
uv run test_queries.py      # všech 5 testovacích dotazů
uv run test_queries.py 4    # jen dotaz číslo 4
uv run try_tool.py convert_currency '{"amount": 100, "from_currency": "EUR", "to_currency": "CZK"}'
```

## Obsah repozitáře

| Soubor | Účel |
|:--|:--|
| `main.py` | Hlavní logika: smyčka s LLM, spouštění nástrojů a chat |
| `tools.py` | Implementace nástrojů, jejich validace a schémata pro LLM (oddělené od hlavní logiky) |
| `tests/` | Automatické testy (`pytest`), běží bez internetu a bez klíčů |
| `jev_filter.py` | Volitelný filtr: model Jev seřadí výsledky hledání podle požadavků (viz níže) |
| `agent_logging.py` | Nastavení logování: stručný výpis do konzole a podrobný soubor `agent.log` |
| `conversation.py` | Paměť konverzace pro chat: co se pamatuje a ukládání do `conversation.json` |
| `test_queries.py` | 5 ukázkových dotazů proti skutečnému LLM, s kontrolou, které nástroje se použily |
| `try_tool.py` | Pomocný skript: zavolá jeden nástroj ručně, bez LLM |
| `check_connection.py` | Pomocný skript: ověří, že klíč `OPENAI_API_KEY` funguje |
| `pyproject.toml` | Seznam závislostí |
| `.env.example` | Šablona pro API klíče (bez skutečných klíčů) |

## Nástroje

| Nástroj | Co dělá | Argumenty | Externí služba |
|:--|:--|:--|:--|
| `web_search` | Hledání na webu, vrací výsledky (název, URL, úryvek) a URL obrázků | `query`, volitelně `country`, `max_results` (1–5), `requirements` (viz Jev filtr) | Tavily Search, volitelně Jev přes OpenRouter |
| `read_page` | Otevře stránku a vrátí jen části relevantní k dotazu (např. cenu konkrétní varianty) a obrázky ze stránky | `url`, `query` | Tavily Extract |
| `check_image` | Pošle obrázek z URL vision modelu a odpoví na otázku o něm (např. barva produktu) | `image_url`, `question` | OpenAI (vision) |
| `convert_currency` | Převod částky podle aktuálního kurzu | `amount` (> 0), `from_currency`, `to_currency` | Frankfurter (kurzy ECB, bez klíče) |

### Volitelný filtr Jev (rychlé řazení výsledků před LLM)

[Jev](https://typesafe.ai/blog/introducing-system-one-models-and-jev) je model od TypeSafe AI, který **nepíše text, ale rozhoduje**: na zadané otázky vrací pravděpodobnosti, rychle (stovky ms) a levně. Hodí se tedy na hrubé třídění, které nemusí dělat drahý LLM.

Když LLM volá `web_search` s parametrem `requirements` (krátká ověřitelná tvrzení odvozená z dotazu, např. „Produkt je černý“, „Obchod je v Německu“), proběhne:

1. Tavily vrátí až 10 kandidátů.
2. Pro každý kandidát se souběžně zavolá Jev, který ke každému požadavku vybere jednu ze tří možností: **splněno**, **popřeno** (text říká opak) nebo **neuvedeno** (text o tom mlčí). Rozlišení „popřeno“ a „neuvedeno“ je důležité, protože úryvek často o vlastnosti (např. nové vs. repasované zboží) prostě nemluví.
3. Skóre výsledku je průměr přes požadavky (neuvedeno = půl bodu). LLM dostane jen nejlepší výsledky, každý se skóre `match` a seznamy `contradicts` a `not_confirmed`, tedy co ještě ověřit na stránce nástrojem `read_page`.

Jev ohodnotí kolem sedmi výsledků zhruba za půl sekundy. Filtr je **volitelný**: bez `OPENROUTER_API_KEY`, nebo když Jev selže, se `web_search` chová jako dřív a výsledek jen obsahuje poznámku, že požadavky nebyly použity. Výsledek, který Jev nestihl ohodnotit, se nezahodí, ale zařadí na konec.

Omezení: Jev posuzuje jen krátký úryvek a nevidí celou stránku. Na jemné rozdíly je citlivý na formulaci požadavku: u vágního „čip je Apple M5“ dostal model s čipem M5 **Pro** stejné skóre jako M5, u přesného „základní M5, ne M5 Pro nebo Max“ ho správně vyřadil. Systémový prompt proto LLM vede k přesným formulacím.

### Validace a chyby

- Argumenty od LLM přijdou jako text (JSON). Každý nástroj má vstupní **Pydantic model**, který zkontroluje typy, povinná pole, rozsahy a zakáže pole navíc. Ze stejného modelu se generuje schéma nástroje pro LLM, takže validace a popis nemohou být nekonzistentní.
- Funkce `execute_tool()` v `tools.py` **nikdy nevyhodí výjimku**. Neplatný JSON, neplatné argumenty, neznámý nástroj i selhání služby (síť, 404, vypršený čas) vrátí jako `{"error": "..."}`.
- Chybu dostane LLM jako výsledek nástroje a může na ni reagovat: opravit argumenty, zkusit jiný zdroj, nebo uživateli problém vysvětlit.
- Selhání samotného volání OpenAI (špatný klíč, překročený limit, výpadek sítě, vypršený čas) se vypíše jako srozumitelná hláška. Krátké výpadky OpenAI knihovna sama zopakuje (až 3×).
- Smyčka má limit 10 kol. V posledním kole se nástroje vypnou a LLM musí odpovědět s tím, co našel, a říct, co neověřil.

## Chat a historie konverzace

`uv run main.py --chat` spustí interaktivní režim. Každá další otázka může navazovat na předchozí, např. „Kolik je 1199 EUR v korunách?“ a potom „A kolik je to ve švýcarských francích?“. Příkazy: `/new` začne novou konverzaci a `/exit` (nebo Ctrl+D) chat ukončí. Pokud selže volání OpenAI, vypíše se chyba a stejnou otázku lze zadat znovu, historie se nezměnila.

- **Co se pamatuje:** po dokončení každé otázky se uloží jen **otázka a finální odpověď**, ne volání nástrojů a jejich výsledky. Historie zůstává malá. Následná otázka se tak může spolehnout na to, co řekla předchozí *odpověď* (cena, produkt, odkaz), ne na podrobnosti, které byly jen ve výsledku nástroje. Pamatuje se posledních 10 otázek (`MAX_TURNS` v `conversation.py`), starší se zahazují.
- **Uložení:** po každé odpovědi se konverzace zapíše do čitelného `conversation.json` (vedle kódu, mimo Git). Zápis je atomický, takže pád programu soubor nepoškodí. Při dalším `--chat` se v konverzaci pokračuje. Poškozený nebo cizí soubor se ignoruje (s varováním v logu) a začne se znovu.
- **Cache:** historie se jen přidává na konec a dříve odeslané zprávy se nepřepisují. V měření na třech navazujících otázkách přišlo z cache OpenAI při druhé otázce 1 069 z 1 116 vstupních tokenů a při třetí 1 113 z 1 167.

## Tokeny a náklady

LLM dostává při každém kroku **celou historii**, takže výsledek nástroje se platí znovu při každém dalším kroku. Proto mají nástroje pevné limity (konstanty na začátku `tools.py`): `web_search` vrací nejvýš 5 výsledků s úryvkem 300 znaků a 3 odkazy na obrázky, `read_page` 3 000 znaků textu a 3 obrázky. Při měření na dotazu 4 (údaje z `agent.log`) klesla velikost výsledku hledání z asi 5 700 na 2 100 až 3 800 znaků a vstup LLM byl při stejném kroku o 15 až 45 % menší.

Zkusil jsem také nahrazovat staré výsledky hledání krátkým výtahem a **nechal jsem to být**. OpenAI posílá už odeslanou část dotazu z cache (v logu je vidět, kolik tokenů z cache přišlo, třeba 5 723 z 5 816), jenže cache platí jen do prvního změněného místa. Přepsání staré zprávy ji v daném kroku zahodilo (z cache přišlo jen 1 065 tokenů místo asi 2 500) a ušetřilo jen asi 450 tokenů na krok, které se navíc posílají z cache. Zhuštění tedy vycházelo ve ztrátě. Historie se proto jen přidává na konec a dříve odeslané zprávy se nepřepisují (hlídá to test).

Počet kroků, a tím i celkové tokeny, se mezi běhy liší víc než všechna tato opatření. Dva měřené běhy měly 5 a 7 volání LLM.

## Logování

Aplikace loguje přes modul `logging` (loggery `agent.main`, `agent.tools`, `agent.jev`) na dvě místa:

- **Konzole:** stručný průběh. Každé kolo vypíše `[step N] ... tool call(s) in parallel`, `[step N] -> nástroj(argumenty)` a `[step N] <- výsledek` (zkrácené na 150 a 200 znaků). Navíc se tu ukážou varování z Jev filtru, např. že se nepodařilo ohodnotit výsledek.
- **Soubor `agent.log`** (vedle kódu, rotuje po 1 MB, drží se 3 starší verze): vše podrobně, s časem, úrovní, názvem loggeru a **vláknem**, takže je vidět souběžné spouštění nástrojů. Obsahuje:
  - dotaz uživatele a finální odpověď,
  - délku každého volání LLM a počet vstupních a výstupních tokenů,
  - argumenty každého nástroje, jeho trvání a **úplný** výsledek (do konzole se zkracuje),
  - skóre Jev u každého výsledku hledání (`match`, `contradicts`, `not_confirmed`),
  - chyby jako `WARNING`: selhání nástroje a selhání volání OpenAI.

Soubor `agent.log` je v `.gitignore`, protože může obsahovat dotazy a výsledky hledání. API klíče se nelogují. Při ladění stačí otevřít `agent.log` a podívat se, co přesně LLM žádal a co nástroje vrátily, například při dotazu, na kterém se LLM zacyklí.

Samotné moduly nic nenastavují při importu, logování se zapne jen voláním `setup_logging()` ve `main.py` a `test_queries.py`. Automatické testy tedy žádný soubor nevytvářejí.

## Automatické testy

`uv run pytest` spustí 80 testů za zlomek sekundy. Nepotřebují internet ani API klíče, protože HTTP volání i OpenAI jsou nahrazené falešnými.

- **`tests/test_tools.py`** (nástroje): validace argumentů, chybové stavy (neplatný JSON, neznámý nástroj, chybějící klíč, 404, výpadek sítě), zkracování výstupu a tvar schémat pro LLM.
- **`tests/test_main.py`** (smyčka): odpověď bez nástroje, návrat výsledku nástroje do LLM, chyba nástroje, **souběžné** spuštění více nástrojů se zachováním `tool_call_id`, na sebe navazující kola, vynucená odpověď v posledním kole a převod chyb OpenAI na srozumitelné hlášky. LLM zde nahrazuje předem připravený scénář odpovědí.
- **`tests/test_jev_filter.py`** (filtr Jev): řazení a výpočet skóre, rozlišení „popřeno“ a „neuvedeno“, ořez na nejlepší výsledky, tvar dotazu na Jev, výsledek bez hodnocení se řadí na konec a návrat k původnímu pořadí, když Jev selže úplně.
- **`tests/test_conversation.py`** a část **`tests/test_main.py`** (historie a chat): zapamatování otázky a finální odpovědi bez volání nástrojů, limit posledních 10 otázek, uložení a načtení (čeština čitelně, atomický zápis, poškozený soubor se ignoruje), historie se při selhání LLM nezmění, další otázka začíná přesně tím, čím začínala předchozí (kvůli cache), příkazy `/new`, `/exit`, Ctrl+D, opakování po chybě a přepínač `--chat`.
- **`tests/test_logging.py`** (logování): co jde na konzoli a co do souboru, nezdvojování řádků při opakovaném nastavení, logování chyb nástrojů a Jev jako varování a logování kroků, plných výsledků, tokenů a finální odpovědi.

Pro kontrolu jsem do kódu úmyslně zanesl tři chyby (nástroje po jednom místo souběžně, poslední kolo nevypne nástroje, odstraněná validace částky) a každou chytil právě ten test, který ji má hlídat.

## Testovací dotazy a očekávané chování

Ukázkové dotazy proti skutečnému LLM se spouštějí pomocí `uv run test_queries.py`. Protože LLM není deterministický, test kontroluje jen to, **které nástroje se použily** (a že vznikla skutečná odpověď), ne přesný text odpovědi.

| # | Scénář | Dotaz | Očekávané chování |
|:--|:--|:--|:--|
| 1 | Odpověď bez nástroje | „Jaké je hlavní město Francie?“ | LLM odpoví rovnou, žádný nástroj se nevolá |
| 2 | Jeden nástroj | „Kolik je 1199 EUR v korunách?“ | Jedno volání `convert_currency`, odpověď s přepočtenou částkou |
| 3 | Jiný nástroj | „Vyhledej na internetu, kdy byl představen čip Apple M5.“ | Volá se `web_search` (případně `read_page`), žádný převod měny |
| 4 | Více nástrojů | „Najdi nejlevnější černý Apple MacBook M5 v Německu, ověř podle obrázku, že je černý, a cenu převeď do CZK.“ | Řetězí se `web_search`, `read_page`, `check_image` a `convert_currency` ve více kolech |
| 5 | Chyba nástroje | „Je na tomto obrázku černý notebook? https://example.com/this-image-does-not-exist.jpg“ | `check_image` selže (obrázek nejde stáhnout), LLM chybu oznámí a nic si nevymyslí |

Příklad ze spuštění dotazu 4 ukázal, že se LLM umí z chyby zotavit: jedno volání `check_image` selhalo, model zkusil jiný obrázek a pokračoval.

Dotaz s paralelním voláním: „Kolik je 100 EUR, 100 GBP, 100 USD a 100 CHF v korunách?“ — LLM zavolá čtyřikrát `convert_currency` v jednom kole a všechna volání proběhnou najednou.

## Známá omezení

- **Výsledky se mění.** Hledání na webu i rozhodování LLM nejsou deterministické. Stejný dotaz 4 může vrátit jiného prodejce, jinou cenu i jiný model (např. MacBook Air v barvě Midnight místo MacBooku Pro). Ceny pocházejí ze stránek srovnávačů a jsou orientační (bez dopravy, mohou být zastaralé).
- **„Nejlevnější“ znamená nejlevnější z nalezených nabídek**, ne ověřené minimum celého trhu.
- **Obrázek nemusí odpovídat přesné variantě.** Srovnávače jako Geizhals sami uvádějí, že obrázky nemusí odpovídat skutečným produktům. Barva se proto bere hlavně z textu produktové stránky a obrázek ji doplňuje. Vision model je u hraničních odstínů (Space Black, Midnight) opatrný a odpovídá „vypadá černě“ nebo „spíš tmavě šedě“.
- Některé servery stahování obrázků blokují. Tento případ nástroj `check_image` vrátí jako chybu a LLM zkusí jiný obrázek.
- Kurzy Frankfurter jsou z ECB a o víkendu je k dispozici poslední pracovní den.
- Volání služeb (OpenAI, Tavily) stojí peníze nebo čerpají limit. Dotaz 4 obnáší řádově deset volání nástrojů a několik kol LLM, stojí zlomky dolaru a trvá kolem půl minuty.

## Implementované bonusy

- **Automatické testy** (`pytest`, 80 testů bez internetu)
- **Logování** (modul `logging`: konzole + rotující soubor `agent.log`)
- **Rychlý filtr před LLM** (Jev přes OpenRouter, volitelný)
- Validace dat přes **Pydantic**
- **Paralelní volání** nezávislých nástrojů
- Nástroje využívající **externí API** (Tavily, Frankfurter)
- **Vlastní CLI**: jednorázový dotaz, nebo interaktivní chat (`--chat`)
- **Ukládání historie konverzace** do `conversation.json`, s navázáním při dalším spuštění
