"""Recognise the same posting when it arrives from more than one source."""

from __future__ import annotations

import re
import unicodedata

_COMPANY_SUFFIXES = {
    "inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation",
    "co", "company", "gmbh", "plc", "ag", "sa", "bv", "pbc",
}


def _tokens(value: str) -> list[str]:
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(ch for ch in value if not unicodedata.combining(ch)).lower()
    return re.sub(r"[\W_]+", " ", value).split()


def norm_company(name: str) -> str:
    """"JPMorgan Chase & Co." and "JPMorganChase" both become "jpmorganchase"."""
    tokens = _tokens(name)
    kept = [t for t in tokens if t not in _COMPANY_SUFFIXES] or tokens
    return "".join(kept)


def norm_title(title: str) -> str:
    return " ".join(_tokens(title))


def norm_location(location: str) -> str:
    """Keep the city, so "New York, NY" and "New York, NY (HQ)" agree."""
    if "remote" in _tokens(location):
        return "remote"
    first_part = re.split(r"[,(/;|]", location or "", maxsplit=1)[0]
    return " ".join(_tokens(first_part))


def dedupe_key(company: str, title: str, location: str) -> str:
    return "|".join((norm_company(company), norm_title(title), norm_location(location)))
