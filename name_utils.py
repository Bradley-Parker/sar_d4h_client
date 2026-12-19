"""
Name matching helpers for D4H roster comparison with other systems.

D4H stores names as "Last, First" while CalTopo/Connect Rocket often use
"First Last". Email is preferred for matching; these helpers support name fallback.
"""

from __future__ import annotations

import html
import unicodedata


def normalize_name_loose(value: str) -> str:
    """
    Normalize a person name for fuzzy comparison.

    Lowercases, collapses whitespace, strips accents, and HTML-unescapes input so
    "O'Neill" / "O&#39;Neill" and extra spaces do not block a match.
    """
    text = html.unescape(value or "")
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return " ".join(text.lower().split())


def name_match_keys(value: str) -> set[str]:
    """
    Produce comparable name keys for one display string.

    Always includes the loose-normalized original. When the string looks like D4H
    "Last, First", also adds "first last". When it looks like "First Last",
    also adds "last, first".
    """
    keys: set[str] = set()
    loose = normalize_name_loose(value)
    if loose:
        keys.add(loose)
    if "," in value:
        parts = [p.strip() for p in value.split(",", 1)]
        if len(parts) == 2:
            flipped = normalize_name_loose(f"{parts[1]} {parts[0]}")
            if flipped:
                keys.add(flipped)
    else:
        parts = value.split()
        if len(parts) >= 2:
            last = parts[-1]
            first = " ".join(parts[:-1])
            comma_form = normalize_name_loose(f"{last}, {first}")
            if comma_form:
                keys.add(comma_form)
    return keys


def names_loosely_match(a: str, b: str) -> bool:
    """True when two names share any name_match_keys variant."""
    return bool(name_match_keys(a) & name_match_keys(b))
