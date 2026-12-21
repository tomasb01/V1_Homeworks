"""Questions the agent really has, with the passage that answers each one.

(question, document file name, section that contains the answer)
The expected place was fixed from the documents BEFORE looking at the search results.
"""

EVAL_SET = [
    ("jaká je minimální objednávka u Zeleniny Novák", "zelenina-novak.md", "Základní podmínky"),
    ("jaká je minimální objednávka u řezníka", "reznictvi-dvorak.md", "Základní podmínky"),
    ("v které dny vozí maso", "reznictvi-dvorak.md", "Základní podmínky"),
    ("kdy dorazí zboží od velkoobchodu když objednám v neděli", "velkoobchod-mleko-a-sucho.md", "Pravidla objednávání"),
    ("stihne zelenina objednaná v neděli závoz v pondělí", "zelenina-novak.md", "Pravidla objednávání"),
    ("které jídlo obsahuje sezam", "michana-vajicka-se-slaninou.md", "Alergeny"),
    ("můžu nahradit smetanu ovesným nápojem", "alergeny-surovin-a-nahrady.md", "Náhrady surovin"),
    ("čím nahradit pohankovou mouku", "alergeny-surovin-a-nahrady.md", "Náhrady surovin"),
    ("kolik vajec na porci míchaných vajíček", "michana-vajicka-se-slaninou.md", "Suroviny na 1 porci"),
    ("kolik kachního stehna na jednu porci", "kachna-na-pomerancich.md", "Suroviny na 1 porci"),
    ("kolik porcí odhadnout u nového jídla bez historie prodeje", "smernice-tydenni-objednavka.md",
     "Jak se počítá množství"),
    ("jak velká je pojistná zásoba", "smernice-tydenni-objednavka.md", "Jak se počítá množství"),
    ("kdo schvaluje objednávku před odesláním", "smernice-tydenni-objednavka.md", "Kdo co dělá"),
    ("kolik objednávek za týden se smí odeslat", "smernice-tydenni-objednavka.md", "Tvrdá pravidla"),
    ("seznam 14 alergenů a jejich čísla", "narizeni-1169-2011-shrnuti.md", "14 alergenů (příloha II) a české číselné označení"),
    ("musí restaurace informovat o alergenech u nebalených jídel", "narizeni-1169-2011-shrnuti.md",
     "Co z toho plyne pro restauraci"),
    ("je koláč z pohanky bezlepkový", "kolac-z-pohanky.md", "Alergeny"),
    ("proč nepoužít pšeničnou mouku do bramboráku", "bramborak-s-tapiokou.md", "Poznámky"),
    ("čím se omáčka k hovězímu nahradí bez mléka", "hovezi-na-nudlicky.md", "Poznámky"),
    ("jak dlouho se peče kachna", "kachna-na-pomerancich.md", "Postup"),
]
