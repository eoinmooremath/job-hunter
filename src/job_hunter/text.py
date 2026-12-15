"""Small text helpers shared by the sources and the filters."""

from __future__ import annotations

import html
import re

_BREAK = re.compile(r"(?i)<\s*br\s*/?\s*>")
_BLOCK_END = re.compile(r"(?i)</\s*(p|div|li|h[1-6]|ul|ol|tr|section)\s*>")
_LIST_ITEM = re.compile(r"(?i)<\s*li[^>]*>")
_TAG = re.compile(r"<[^>]+>")


def html_to_text(value: str | None) -> str:
    """Turn an HTML fragment into readable plain text, keeping paragraph and list breaks."""
    if not value:
        return ""
    text = _BREAK.sub("\n", value)
    text = _BLOCK_END.sub("\n", text)
    text = _LIST_ITEM.sub("- ", text)
    text = _TAG.sub("", text)
    text = html.unescape(text).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def has_term(text: str, term: str) -> bool:
    """True if `term` appears in `text` as a whole word or phrase, ignoring case.

    Whole-word matching keeps "intern" from matching "international" and "US" from
    matching "Australia".
    """
    term = term.strip()
    if not term:
        return False
    pattern = r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def has_any_term(text: str, terms: list[str]) -> bool:
    return any(has_term(text, term) for term in terms)


def plain_words(text: str) -> str:
    """Lower-case words only, so punctuation, markdown and line breaks cannot hide a match."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


def quoted_in(quote: str, source_words: str) -> bool:
    """True if `quote` appears word for word in a source already passed through plain_words."""
    quote = plain_words(quote)
    return bool(quote) and f" {quote} " in f" {source_words} "


_WORD = re.compile(r"[A-Za-z0-9]+")


def _stem(word: str) -> str:
    """A word without its ending, so "designs", "designed" and "designing" compare equal.

    Deliberately crude, and only ever applied to both sides of a comparison. Numbers are left
    alone, as are short words, so "four" never matches "fourteen" or "five".
    """
    word = word.lower()
    if len(word) < 4 or any(ch.isdigit() for ch in word):
        return word
    for ending, replacement in (("ing", ""), ("ies", "i"), ("ied", "i"), ("es", ""), ("ed", ""), ("s", "")):
        if word.endswith(ending) and len(word) - len(ending) >= 3 and not word.endswith("ss"):
            word = word[: len(word) - len(ending)] + replacement
            break
    if len(word) >= 4 and word.endswith("e"):
        word = word[:-1]
    elif len(word) >= 4 and word.endswith("y"):
        word = word[:-1] + "i"
    return word


def find_passage(quote: str, source: str) -> str:
    """The passage of `source` that `quote` copies, as the source writes it, or "" if there is none.

    The quote must match the source word for word, in order. Only case, punctuation, markdown,
    line breaks and word endings may differ: small models often turn "Designs" into "Designed"
    while copying. A changed, added or missing word means no match.
    """
    wanted = [_stem(m.group()) for m in _WORD.finditer(quote)]
    if not wanted:
        return ""
    words = list(_WORD.finditer(source))
    stems = [_stem(m.group()) for m in words]
    size = len(wanted)
    for start in range(len(stems) - size + 1):
        if stems[start:start + size] == wanted:
            passage = source[words[start].start():words[start + size - 1].end()]
            return " ".join(re.sub(r"[*`]+", "", passage).split())
    return ""
