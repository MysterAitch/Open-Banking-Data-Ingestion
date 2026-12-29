"""The labels the owner puts on a payment: any number, beside its one category.

A CATEGORY says what a payment was for and there is one, so that totals by category add up to what
was spent. A LABEL says what else it belongs to (a holiday, volunteering, a repair), so a payment
can carry several and totals by label may count one payment more than once.

A label is one label however it is cased, and is shown as it was first typed.
"""

from __future__ import annotations

from collections.abc import Iterable

from ..core.errors import DataError

#: The longest one label may be typed.
LABEL_LENGTH = 60

#: The most labels one payment may carry.
MOST_LABELS = 10


class LabelRefused(DataError):
    """Labels that were not kept, said in the words the page shows."""


def labels_in_use(*carried: Iterable[Iterable[str] | str]) -> tuple[str, ...]:
    """Every label among `carried`, one of each however it is cased, in alphabetical order."""
    kept: dict[str, str] = {}
    for group in carried:
        for held in group:
            for label in (held,) if isinstance(held, str) else held:
                if label:
                    kept.setdefault(label.casefold(), label)
    return tuple(kept[key] for key in sorted(kept))


def sound_labels(typed: Iterable[str]) -> tuple[str, ...]:
    """`typed` tidied, each label once and empty ones dropped, or `LabelRefused`. No refusal
    quotes a label: a page repeats it."""
    kept: dict[str, str] = {}
    for label in typed:
        clean = " ".join(label.split())
        if clean:
            kept.setdefault(clean.casefold(), clean)
    if any(len(label) > LABEL_LENGTH for label in kept.values()):
        raise LabelRefused(f"A label is at most {LABEL_LENGTH} characters.")
    if len(kept) > MOST_LABELS:
        raise LabelRefused(f"A payment can carry at most {MOST_LABELS} labels.")
    return tuple(kept.values())
