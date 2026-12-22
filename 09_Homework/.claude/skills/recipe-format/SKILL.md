---
name: recipe-format
description: Šablona a pravidla pro zápis a úpravu receptů restaurace Vinohradské dobroty - struktura souboru, tabulka surovin na porci, jednotky, pojmenování souboru a určení alergenů podle EU. Načti před každým vytvořením nebo změnou receptu.
---

# Formát receptu

Recept je jeden soubor `recipes/<nazev-receptu>.md`.

## Název souboru
Z názvu jídla bez diakritiky, malými písmeny, slova spojená pomlčkou: „Domácí koláč z pohanky“ → `kolac-z-pohanky.md`.
Slovo „domácí“ a předložky lze vynechat, aby byl název krátký. Nikdy mezery, diakritika ani velká písmena.

## Šablona (přesně tato struktura a pořadí nadpisů)

```markdown
# <Název jídla>

<Jedna až dvě věty: co to je, případně bezlepkové / vegetariánské apod.>

## Suroviny na 1 porci
- <surovina>: <množství> <jednotka>
- ...

## Postup
<Postup v několika větách.>

## Alergeny
<čísla a názvy alergenů, nebo "Jídlo neobsahuje žádný z 14 hlavních alergenů.">

## Poznámky
- <důležité upozornění, záměna surovin, tipy>
```

## Suroviny
- Vždy **na 1 porci**, v **kg**, **l** nebo **ks** (ne gramy ani lžíce): 30 g = `0,03 kg`, 5 ml = `0,005 l`.
- Desetinná čárka (`0,25 kg`), jedna surovina na řádek, název suroviny malými písmeny a v 1. pádě („vejce“, „brambory“).
- Soli a pepře se do množství nepíše, patří do postupu.

## Alergeny (nařízení EU 1169/2011)
Určuj je **podle surovin v tabulce**, ne odhadem. Úplný seznam a hledaná slova jsou v souboru `allergens.md` v této složce skillu.
- Zapiš jen alergeny, které recept opravdu obsahuje, ve tvaru `Vejce (3), Mléko (7)`.
- Když se při úpravě změní suroviny, **přepočítej alergeny znovu** (přidané i odebrané).
- Když surovinu v seznamu nenajdeš a nejsi si jistý, nepřidávej ani neodebírej alergen, ale napiš to do poznámek.

## Úprava existujícího receptu
Zachovej šablonu a pořadí nadpisů. Změň jen to, co uživatel žádá, a pak zkontroluj alergeny.

## Smazání
Recepty se nemažou natrvalo. Použij `./scripts/archive_recipe.sh <nazev-receptu>.md`, recept se přesune do `recipes/_archive/`.
