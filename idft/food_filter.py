"""Decide whether a text (trending query, video title, headline) is about food, and which keyword it matches."""
from __future__ import annotations

import re
from functools import lru_cache

from .config import load_keywords

# Indonesian food vocabulary used to flag food-related items that are NOT in the keyword dictionary yet.
FOOD_LEXICON = {
    "makanan", "makan", "kuliner", "resep", "masak", "masakan", "memasak", "minuman", "jajanan", "camilan",
    "cemilan", "takjil", "kue", "roti", "nasi", "mie", "mi", "bakmi", "ayam", "bebek", "sapi", "kambing",
    "ikan", "udang", "cumi", "kepiting", "seafood", "sambal", "sate", "soto", "bakso", "gorengan", "goreng",
    "bakar", "rebus", "kopi", "teh", "susu", "jus", "es", "boba", "dessert", "cokelat", "coklat", "keju",
    "pedas", "gurih", "manis", "mukbang", "warung", "restoran", "resto", "kafe", "cafe", "foodies", "kuliner",
    "street food", "makan siang", "sarapan", "menu", "rasa", "viral food", "food", "snack", "burger", "pizza",
    "ramen", "sushi", "tteokbokki", "dimsum", "martabak", "donat", "croffle", "mochi", "matcha", "kurma",
    "buah", "sayur", "tahu", "tempe", "telur", "frozen food", "katering", "catering", "gofood", "grabfood",
    "shopeefood", "mcd", "kfc", "mixue", "starbucks",
}
# words that look like food words but usually are not (to reduce false positives)
NON_FOOD_HINTS = {"bola", "liga", "skor", "pemilu", "gempa", "banjir", "saham", "film", "drakor", "lagu", "konser",
                  "timnas", "vs", "motogp", "pilkada", "harga emas"}


def _pattern(term: str) -> re.Pattern:
    return re.compile(r"(?<![\w])" + re.escape(term).replace(r"\ ", r"[\s\-]?") + r"(?![\w])", re.IGNORECASE)


@lru_cache
def _keyword_patterns() -> list[tuple[str, re.Pattern, list[str]]]:
    out = []
    for k in load_keywords():
        for t in sorted(k["terms"], key=len, reverse=True):
            out.append((k["id"], _pattern(t), k["exclude"]))
    # longest terms first so "soto ayam" wins over "soto"
    out.sort(key=lambda x: len(x[1].pattern), reverse=True)
    return out


def reset_cache() -> None:
    _keyword_patterns.cache_clear()


def match_keyword(text: str) -> str | None:
    low = text.lower()
    for kid, pat, excl in _keyword_patterns():
        if pat.search(low) and not any(x in low for x in excl):
            return kid
    return None


def match_term(text: str, terms: list[str], exclude: list[str] | None = None) -> bool:
    low = text.lower()
    if exclude and any(x in low for x in exclude):
        return False
    return any(_pattern(t).search(low) for t in terms)


def lexicon_hit(text: str) -> bool:
    low = text.lower()
    if any(h in low for h in NON_FOOD_HINTS):
        return False
    tokens = set(re.findall(r"[a-z]+", low))
    return bool(tokens & FOOD_LEXICON) or any(" " in w and w in low for w in FOOD_LEXICON)


def classify(text: str) -> tuple[bool, str | None]:
    """(is_food, matched_keyword_id) using the rule-based dictionary."""
    kid = match_keyword(text)
    if kid:
        return True, kid
    return lexicon_hit(text), None
