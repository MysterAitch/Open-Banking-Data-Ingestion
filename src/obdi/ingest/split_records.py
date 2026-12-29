"""What the store returns and raises where one transaction serves several purposes.

A SPLIT is the owner's word that one payment was for several things: an order holding a gift, a
tool, and the week's cleaning. It is declared on the transaction in PARTS that add up to it, each
with a category and an optional note, and the transaction itself is never altered.

THE AMOUNT IT WAS MADE AGAINST IS KEPT (`whole_minor`), because a payment's amount can change
under a split: one still pending settles at another figure. The parts are then neither rebalanced
nor dropped, which would be obdi deciding what the owner bought; `adds_up_to` says they no longer
fit and the owner is asked.

A split OUTRANKS the transaction's own category, which is kept and returns if the split is removed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from ..core.errors import DataError

#: The longest a category or a note may be typed.
TEXT_LENGTH = 120

#: Fewer than two parts is a category and not a split.
FEWEST_PARTS = 2


class SplitRefused(DataError):
    """A split that was not made, said in the words the page shows."""


@dataclass(frozen=True)
class SplitPart:
    """One purpose of a payment. `amount_minor` is a magnitude."""

    amount_minor: int
    category: str
    note: str = ""


@dataclass(frozen=True)
class Split:
    """One payment's parts, in the order the owner gave them. `day` is the payment's, kept so that
    a split whose payment has gone can still be described."""

    row_ref: str
    day: date
    whole_minor: int
    parts: tuple[SplitPart, ...]
    declared_at: str

    def adds_up_to(self, amount_minor: int) -> bool:
        """Whether the parts still come to a payment of `amount_minor`, signed or not."""
        return sum(part.amount_minor for part in self.parts) == abs(amount_minor)


def sound_parts(whole_minor: int, parts: Sequence[SplitPart]) -> tuple[SplitPart, ...]:
    """`parts` with their words tidied, or `SplitRefused` where they are not a split of
    `whole_minor`. No refusal quotes an amount: a page repeats it."""
    if len(parts) < FEWEST_PARTS:
        raise SplitRefused("A split has at least two parts; one purpose is a category.")
    tidied = tuple(
        SplitPart(p.amount_minor, " ".join(p.category.split()), " ".join(p.note.split()))
        for p in parts
    )
    if any(p.amount_minor <= 0 for p in tidied):
        raise SplitRefused("Every part is more than nothing.")
    if any(not p.category for p in tidied):
        raise SplitRefused("Every part needs a category.")
    if any(len(text) > TEXT_LENGTH for p in tidied for text in (p.category, p.note)):
        raise SplitRefused(f"A category or a note is at most {TEXT_LENGTH} characters.")
    if sum(p.amount_minor for p in tidied) != whole_minor:
        raise SplitRefused("The parts do not add up to the payment.")
    return tidied
