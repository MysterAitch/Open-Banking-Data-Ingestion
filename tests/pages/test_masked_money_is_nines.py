"""On a page served masked, an amount of money is a placeholder: its digits are all nines.

`masking.mask_characters` writes every digit of a masked figure as 9, keeping its length and
punctuation.
So the answer for any page as first served is known before it is fetched: whatever follows a
currency symbol holds no digit but 9.
The walk that looks for stored values compares against what the store holds; a figure a page
computes (a total, a difference) is in no row to compare against, and this is what holds it.

Scenarios, each decided before the first run:

  1  Every page of the walk over the invented store, as first served: no amount holds a digit
     other than 9, where an amount is whatever follows a currency symbol or any number with
     thousands separators and two decimal places. The walk reads more than ten, so the answer
     is about figures that were written.
  2  The reader used for (1) finds an amount with another digit, with or without thousands
     separators or a space after the symbol, and passes over one made of nines and over a
     number that is neither after a currency symbol nor in thousands.

Not held: an amount under a thousand written with no currency symbol cannot be told from a
count or a timing by its shape.
"""

from __future__ import annotations

import re

from page_walk import household, household_served, invented, served, walked_pages  # noqa: F401

AFTER_A_SYMBOL = re.compile(r"[£€$¥]\s?(\d[\d,]*(?:\.\d+)?)")
IN_THOUSANDS = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+\.\d\d)(?![\d.])")


def amounts(page: str) -> list[str]:
    """The digits and punctuation of each amount: whatever follows a currency symbol, and any
    number written with thousands separators and two decimal places."""
    after_a_symbol = AFTER_A_SYMBOL.findall(page)
    # Taken out before the second reading, so an amount that is both is counted once.
    return after_a_symbol + IN_THOUSANDS.findall(AFTER_A_SYMBOL.sub(" ", page))


def unmasked(page: str) -> list[str]:
    return [amount for amount in amounts(page) if set(amount) - set("9,.")]


class TestTheReader:
    def test_Reader_FindsAnAmountHoldingAnotherDigit(self):
        assert unmasked("<span>out £1,234.56</span>") == ["1,234.56"]
        assert unmasked("<span>€ 20.00</span>") == ["20.00"]
        assert unmasked("<span>$7</span>") == ["7"]
        assert unmasked("<td>2,400.10</td>") == ["2,400.10"]

    def test_Reader_PassesOverNinesAndNumbersAfterNoCurrencySymbol(self):
        assert unmasked("<span>out £9,999.99</span>") == []
        assert unmasked('<i style="left:20.5%"></i> 12 transactions on 2026-09-03') == []


class TestEveryWalkedPage:
    def test_Page_AsFirstServed_WritesEveryAmountInNines(self, walked_pages):  # noqa: F811
        # Only the route and a count are reported, so a failure never prints a figure.
        found = {
            url.split("?")[0]: len(shown)
            for url, page in walked_pages.items()
            if (shown := unmasked(page))
        }

        assert found == {}

    def test_Walk_ReadsAmountsThatWereWritten(self, walked_pages):  # noqa: F811
        written = sum(len(amounts(page)) for page in walked_pages.values())

        # Measured 18 on 2026-12-25: most masked figures are the one sealed slot, not nines.
        assert written > 10, "the walk wrote too few amounts for the answer above to mean anything"
