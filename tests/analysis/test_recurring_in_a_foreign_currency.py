"""A subscription billed in another currency has that currency's amount as its price.

The bank states both what left the account and what the payee charged. Judged by the first, a
subscription at one unmoving price in dollars is "changed" whenever the exchange rate moves by
more than the detector's tolerance, and "varies" once it has moved a few times.

KNOWN ANSWERS, decided before the first run. Today is 2026-10-07; monthly on the 5th, May to
October; every payee and amount is invented.

  STEADY    USD 10.00 each time; GBP 8.00 four times, then 8.60, 8.70. Not changed, steady, its
            price USD 10.00, and the GBP said to follow the exchange rate.
  RAISED    USD 10.00 four times, then USD 12.00 twice; GBP 8.00, 8.05, 7.98, 8.02, 9.60, 9.62.
            Changed, up 20%, from 2026-09-05.
  HIDDEN    USD 10.00 four times, then USD 11.00 twice, while GBP stays 8.00: the rate moved the
            other way, and the price did rise. Changed, up 10%.
  TWO       One payee, two products taken the same day: USD 10.00 and USD 25.00, with GBP
            different every month. Two series, one for each price.
  MIXED     The charge is stated on two of six payments only: judged in pounds, as before.
  HOME      sourceAmount in GBP, as every payment at home states it: judged in pounds.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from obdi.analysis.commitments import CONFIRM, confirm, match_series, series_refs
from obdi.analysis.recurring import RecurringFindings, Series, find_recurring
from obdi.core.jsontypes import JsonObject
from obdi.core.models import Transaction
from obdi.ingest.foreign_charge import foreign_charge
from obdi.ingest.store import Store
from obdi.pages.web_recurring import render_recurring
from obdi.read.account_names import AccountsShown
from page_dom import parse
from test_recurring import TODAY, A, tx

MONTHS = range(5, 11)
RATE_WORDS = "billed in USD: varies with the exchange rate"


def paid(month: int, pence: int, cents: int | None, currency: str = "USD") -> Transaction:
    name = "CLOUD STORAGE"
    raw: JsonObject = {"direction": "OUT"}
    if cents is not None:
        raw["sourceAmount"] = {"currency": currency, "minorUnits": cents}
    return tx(A, date(2026, month, 5), -pence, name, source="starling", raw=raw)


def run(pence: list[int], cents: list[int | None], **kinds: str) -> list[Transaction]:
    return [paid(m, p, c, **kinds) for m, p, c in zip(MONTHS, pence, cents, strict=True)]


STEADY = run([800, 800, 800, 800, 860, 870], [1000] * 6)
RAISED = run([800, 805, 798, 802, 960, 962], [1000, 1000, 1000, 1000, 1200, 1200])
HIDDEN = run([800] * 6, [1000, 1000, 1000, 1000, 1100, 1100])
MIXED = run([800, 800, 800, 800, 860, 870], [None, None, None, None, 1000, 1000])
HOME = run([800, 800, 800, 800, 860, 870], [800, 800, 800, 800, 860, 870], currency="GBP")


def only(rows: list[Transaction]) -> Series:
    (series,) = find_recurring(rows, (), TODAY)
    return series


def words_of(rows: list[Transaction], *, unmasked: bool = True) -> str:
    found = find_recurring(rows, (), TODAY)
    page = render_recurring(RecurringFindings(found, TODAY), AccountsShown(), unmasked=unmasked)
    return parse(page.decode("utf-8")).text()


class TestAPriceInAnotherCurrency:
    def test_Series_AtOnePriceWhileTheRateMoves_HasNotChanged(self):
        series = only(STEADY)

        assert not series.changed and series.steady
        assert (series.foreign_currency, series.foreign_minor) == ("USD", 1000)

    def test_Series_WhosePriceRose_ChangedByThatMuchFromThatDay(self):
        series = only(RAISED)

        assert series.changed and round(series.drift_percent) == 20
        assert series.latest_from == date(2026, 9, 5)
        assert (series.foreign_minor, series.foreign_latest_minor) == (1000, 1200)

    def test_Series_WhosePriceRoseWhileTheRateHidIt_IsStillSaidToHaveChanged(self):
        series = only(HIDDEN)

        assert series.changed and round(series.drift_percent) == 10

    def test_Series_OfTwoProductsTakenTheSameDay_AreToldApartByTheirPrices(self):
        first = run([800, 812, 825, 790, 841, 860], [1000] * 6)
        second = run([2000, 2030, 2062, 1975, 2102, 2150], [2500] * 6)

        found = find_recurring([*first, *second], (), TODAY)

        assert sorted(s.foreign_minor for s in found) == [1000, 2500]
        assert [s.count for s in found] == [6, 6]

    @pytest.mark.parametrize("rows", [MIXED, HOME], ids=["stated on too few", "stated in pounds"])
    def test_Series_WithNoForeignPriceToGoBy_IsJudgedInPounds(self, rows):
        series = only(rows)

        assert series.changed and series.foreign_currency == ""


class TestWhatThePageSays:
    def test_Page_AtOnePriceWhileTheRateMoves_SaysThePriceAndWhyThePoundsVary(self):
        said = words_of(STEADY)

        assert "10.00 USD" in said and "£8.00 to £8.70" in said and RATE_WORDS in said
        assert "changed:" not in said

    def test_Page_WhosePriceRose_SaysBothPrices(self):
        said = words_of(RAISED)

        assert "10.00 USD, now 12.00 USD" in said and "changed: up 20" in said

    def test_Page_Masked_ShowsNeitherAmount(self):
        said = words_of(STEADY, unmasked=False)

        assert "10.00" not in said and "8.00" not in said and "8.70" not in said


class TestAConfirmedOne:
    def test_Confirmed_WhileOnlyTheRateMoves_IsNeverOfferedANewPrice(self, tmp_path):
        with Store(tmp_path / "store.sqlite3") as store:
            early = find_recurring(STEADY[:4], (), date(2026, 8, 20))
            confirm(store, early, series_refs(early)[0], CONFIRM, today=date(2026, 8, 20))

            (match,) = match_series([only(STEADY)], store.commitments())

        assert match is not None and match.offer is None


class TestWhatAnItemStates:
    @pytest.mark.parametrize(
        "stated",
        [
            None,
            "USD 10",
            {"currency": "USD"},
            {"currency": "USD", "minorUnits": "1000"},
            {"currency": "USD", "minorUnits": True},
            {"currency": "USD", "minorUnits": 0},
            {"currency": 840, "minorUnits": 1000},
            {"currency": "gbp", "minorUnits": 1000},
        ],
    )
    def test_Charge_InAnUnexpectedShape_IsNone(self, stated):
        row = replace(STEADY[0], raw={"sourceAmount": stated})

        assert foreign_charge(row) is None

    def test_Charge_OfARoundUpBesideAPaymentAbroad_IsNone(self):
        assert foreign_charge(replace(STEADY[0], source_id="uid:round-up")) is None

    def test_Charge_OfARowFromAnotherSource_IsNone(self):
        assert foreign_charge(replace(STEADY[0], source="truelayer")) is None
