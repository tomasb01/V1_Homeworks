"""The 14 allergens from EU Regulation 1169/2011 (Annex II), in Czech.

One list, used by the database (validation) and later by the allergen rule.
"""

EU_ALLERGENS: frozenset[str] = frozenset({
    "gluten", "korýši", "vejce", "ryby", "arašídy", "sója", "mléko",
    "skořápkové plody", "celer", "hořčice", "sezam", "oxid siřičitý",
    "vlčí bob", "měkkýši",
})


def parse_allergens(value: str) -> frozenset[str]:
    """'gluten,mléko' -> frozenset. Raises ValueError on an unknown allergen."""
    items = frozenset(a.strip() for a in value.split(",") if a.strip())
    unknown = items - EU_ALLERGENS
    if unknown:
        raise ValueError(f"Unknown allergen(s): {', '.join(sorted(unknown))}")
    return items


def format_allergens(items: frozenset[str] | set[str]) -> str:
    return ",".join(sorted(items))
