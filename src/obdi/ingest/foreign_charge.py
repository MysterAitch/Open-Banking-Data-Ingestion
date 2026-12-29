"""What a payment was charged as, where its source states a charge in another currency.

A feed item states two amounts: what left the account (`amount`) and what the payee charged
(`sourceAmount`). For a payment abroad the second is the one the payee set, and the first is that
figure on the day's exchange rate. The row carries the first; the second is read here from the
row's own raw record, so a row whose record came from a source that states one amount has none.
"""

from __future__ import annotations

from ..core.models import Transaction
from .payment_links import FIRST_PARTY_FEEDS


def foreign_charge(row: Transaction) -> tuple[str, int] | None:
    """The currency and the magnitude, in its minor units, of the charge the row's source states
    in a currency other than the row's own; None where it states none.

    A round-up leg is not the payment its item describes, so it has no charge of its own."""
    from .providers.starling import ROUND_UP_LEG_SUFFIX

    if row.source not in FIRST_PARTY_FEEDS or (row.source_id or "").endswith(ROUND_UP_LEG_SUFFIX):
        return None
    stated = row.raw.get("sourceAmount")
    if not isinstance(stated, dict):
        return None
    currency, minor = stated.get("currency"), stated.get("minorUnits")
    if not isinstance(currency, str) or not isinstance(minor, int) or isinstance(minor, bool):
        return None
    currency = currency.strip().upper()
    if not currency or currency == row.currency.upper() or not minor:
        return None
    return currency, abs(minor)
