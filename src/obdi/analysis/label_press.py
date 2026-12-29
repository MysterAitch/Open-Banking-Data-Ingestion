"""The press that says which labels a payment carries (`ingest.label_records`).

The box holds all of them, a comma between, so one press adds, changes, or removes any: what it
says is what the payment carries afterwards, and an empty box takes them all away. The payment is
named by the anchor the ledger draws it by and found again among those held, as a split's is, and
the same payments can be labelled as can be split.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from ..core.models import Transaction
from ..core.plural import plural
from ..ingest.label_records import LabelRefused, sound_labels
from ..ingest.store import Store
from ..read.ledger import row_anchor
from .split_press import can_be_split


def apply_press(
    store: Store, form: Mapping[str, Sequence[str]], rows: Sequence[Transaction]
) -> tuple[str, str, str]:
    """Keep the labels the form gives and return (what was done, the account, the month). The
    sentence holds no label. A refusal is a `DataError` with nothing written."""
    anchor = (form.get("anchor") or [""])[0].strip()
    row = next((t for t in rows if row_anchor(t.entity_id) == anchor), None) if anchor else None
    if row is None:
        raise LabelRefused("That payment is not held now; the page may have changed.")
    if not can_be_split(row):
        raise LabelRefused(
            "Only a payment that has left an account, and is settled, can be labelled."
        )
    labels = sound_labels((form.get("labels") or [""])[0].split(","))
    store.set_labels(row.entity_id, row.value_date, labels)
    said = f"The payment carries {plural(len(labels), 'label')}." if labels else "No labels now."
    return said, row.account_id, f"{row.value_date:%Y-%m}"
