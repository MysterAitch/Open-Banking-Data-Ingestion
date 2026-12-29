"""What a payment was charged as, where its source states a charge in another currency.

A feed item states two amounts: what left the account (`amount`) and what the payee charged
(`sourceAmount`). For a payment abroad the second is the one the payee set, and the first is that
figure on the day's exchange rate. The row carries the first; the second is read here from the
row's own raw record. A card statement prints the charge and its rate under the purchase, which the
reader keeps at the end of the description ("15.00 EUR @ 1.1546"), and it is read from there. A row
whose source states one amount has none.
"""

from __future__ import annotations

import re

from ..core.models import Transaction
from .payment_links import FIRST_PARTY_FEEDS

#: Currencies whose smallest unit is the whole one, so an amount in minor units has no pence.
_WHOLE_UNITS = frozenset({"CLP", "ISK", "JPY", "KRW", "VND"})


#: A charge and its rate as a card statement prints them, at the end of a description.
_PRINTED = re.compile(r"(?<!\S)([\d,]*\d)\.(\d{2})\s+([A-Z]{3})\s+@\s+(\d+(?:\.\d+)?)\s*$")

#: How far, as a percentage, the printed charge at the printed rate may be from what was paid.
#: The rate is printed to a few figures, so a small charge is out by its rounding; words that
#: only look like a charge are out by far more.
_RATE_PERCENT = 1


def _printed_charge(row: Transaction) -> tuple[str, int] | None:
    """The charge printed in the row's description, where at its printed rate it comes to what
    the row paid (or is a penny from it); None otherwise."""
    found = _PRINTED.search(row.description)
    if found is None:
        return None
    whole, hundredths, currency, rate = found.groups()
    figure = int(whole.replace(",", "")) * 100 + int(hundredths)
    if not figure or not float(rate) or currency == row.currency.upper():
        return None
    paid = abs(row.amount_minor)
    if abs(figure / float(rate) - paid) > max(1, paid * _RATE_PERCENT / 100):
        return None
    return currency, figure // 100 if currency in _WHOLE_UNITS else figure


def charge_text(currency: str, minor: int) -> str:
    """The figure of a charge, without its currency: a page always says the code beside it, since
    `$` alone is several countries' sign."""
    if currency in _WHOLE_UNITS:
        return f"{minor:,}"
    return f"{minor // 100:,}.{minor % 100:02d}"


def rate_text(row: Transaction) -> str:
    """How much of the foreign currency one unit of the row's own bought, to four figures, worked
    out from the two amounts; "" for a row with no foreign charge. What the bank took as a fee is
    inside it, since the feed states no rate."""
    charge = foreign_charge(row)
    if charge is None or not row.amount_minor:
        return ""
    currency, minor = charge
    major = minor if currency in _WHOLE_UNITS else minor / 100
    # Not `:.4g`, which writes a rate in the tens of thousands as a power of ten.
    rate = major / (abs(row.amount_minor) / 100)
    places = max(0, 4 - len(str(int(rate)))) if rate >= 1 else 4
    return f"{rate:,.{places}f}"


def foreign_charge(row: Transaction) -> tuple[str, int] | None:
    """The currency and the magnitude, in its minor units, of the charge the row's source states
    in a currency other than the row's own; None where it states none.

    A round-up leg is not the payment its item describes, so it has no charge of its own."""
    from .providers.starling import ROUND_UP_LEG_SUFFIX

    if row.source not in FIRST_PARTY_FEEDS:
        return _printed_charge(row)
    if (row.source_id or "").endswith(ROUND_UP_LEG_SUFFIX):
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
