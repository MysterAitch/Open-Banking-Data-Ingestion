"""The presses that split a payment between purposes and put it back together.

The payment is named by the opaque anchor the ledger draws it by and found again among those held,
so a press on a page that has gone stale is refused and never applied to another payment. Only
money that has left an account and is settled can be split: a pending payment's amount can still
change, and money in has no purposes to divide.

ONE PART MAY LEAVE ITS AMOUNT EMPTY and takes what the others leave, so nobody has to do the last
subtraction. Two empty amounts are refused: how they share the rest is not known.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from ..core.models import Transaction
from ..core.money import parse_amount
from ..ingest.split_records import SplitPart, SplitRefused
from ..ingest.store import Store
from ..read.ledger import row_anchor
from .recurring import counts_as_occurrence

ACT_SPLIT = "split"
ACT_JOIN = "join"

#: How many parts the form has room for.
PARTS_OFFERED = 6


def _parts(whole: int, form: Mapping[str, Sequence[str]]) -> list[SplitPart]:
    """The parts the form gives, a line left empty being no part."""
    typed: list[tuple[int | None, str, str]] = []
    for place in range(PARTS_OFFERED):
        amount, category, note = (
            " ".join((form.get(f"{name}{place}") or [""])[0].split())
            for name in ("amount", "category", "note")
        )
        if amount or category or note:
            typed.append((parse_amount(amount) if amount else None, category, note))
    empty = sum(amount is None for amount, _, _ in typed)
    if empty > 1:
        raise SplitRefused("Only one part can leave its amount empty, to take the rest.")
    rest = whole - sum(amount or 0 for amount, _, _ in typed)
    if empty and rest <= 0:
        raise SplitRefused("The other parts leave nothing for the part without an amount.")
    return [
        SplitPart(rest if amount is None else amount, category, note)
        for amount, category, note in typed
    ]


def apply_press(
    store: Store,
    action: str,
    form: Mapping[str, Sequence[str]],
    rows: Sequence[Transaction],
) -> tuple[str, str, str]:
    """Do what one press asks and return (what was done, the account, the month). The sentence
    holds no amount, category, or note. A refusal is a `DataError` with nothing written."""
    anchor = (form.get("anchor") or [""])[0].strip()
    row = next((t for t in rows if row_anchor(t.entity_id) == anchor), None) if anchor else None
    if row is None:
        raise SplitRefused("That payment is not held now; the page may have changed.")
    month = f"{row.value_date:%Y-%m}"
    if action == ACT_JOIN:
        if not store.remove_split(row.entity_id):
            raise SplitRefused("That payment is not split.")
        return "The split is removed.", row.account_id, month
    if action != ACT_SPLIT:
        raise SplitRefused("That is not something this page does.")
    if not can_be_split(row):
        raise SplitRefused("Only a payment that has left an account, and is settled, can be split.")
    whole = abs(row.amount_minor)
    parts = _parts(whole, form)
    store.declare_split(row.entity_id, row.value_date, whole, parts)
    return f"Split into {len(parts)} parts.", row.account_id, month


def can_be_split(row: Transaction) -> bool:
    """Whether a payment has purposes to divide: settled money out of the household, so not a
    transfer between its own accounts."""
    return row.amount_minor < 0 and counts_as_occurrence(row) and not row.transfer_confirmed
