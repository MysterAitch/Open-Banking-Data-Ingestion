"""What a bank files a payment as, in words: evidence beside a category, and never one.

A bank guesses, and its guess can be wrong, so nothing here is written as a payment's category.
The word is offered to a person as an answer (Categorise), and said on a row that is filed as
something else (the account's page).

Only the bank's own feed is read. The aggregator's `transaction_classification` is its guess and
not the bank's, and is kept as separate words with no order, so which is the kind and which the
kind within it is not known.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from .payment_links import FIRST_PARTY_FEEDS

_FIELD = "spendingCategory"

#: The feed's words for a payment it has not filed as anything.
_FILED_AS_NOTHING = frozenset({"GENERAL", "NONE"})


def bank_category(source: str, words: Iterable[tuple[str, str]]) -> str:
    """The category in the (field, word) pairs a sighting stated ("Eating out"); "" for none."""
    if source not in FIRST_PARTY_FEEDS:
        return ""
    for field, word in words:
        if field == _FIELD and word.upper() not in _FILED_AS_NOTHING:
            return word.replace("_", " ").capitalize()
    return ""


def same_category(filed: str, stated: str) -> bool:
    """Whether what a person filed says the bank's word: the whole of it, or its group or leaf
    ("Food: Eating out"), whatever the case and punctuation. Two names for one thing ("Food" and
    "Groceries") are not seen to be the same."""

    def plain(text: str) -> str:
        return "".join(c for c in text.casefold() if c.isalnum())

    return plain(stated) in {plain(part) for part in (filed, *filed.split(":"))}


def most_common(stated: Iterable[str]) -> tuple[str, int]:
    """The word more than half of these state, and how many do; ("", 0) where none is, counting
    only the payments that state one."""
    counts = Counter(word for word in stated if word)
    if not counts:
        return "", 0
    word, count = counts.most_common(1)[0]
    return (word, count) if count * 2 > counts.total() else ("", 0)
