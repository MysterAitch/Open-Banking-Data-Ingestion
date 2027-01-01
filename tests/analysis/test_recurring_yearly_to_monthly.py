"""A yearly bill that came to be paid monthly is one thing, at whatever price each year was.

THE GAP. Car insurance moved from a yearly payment to monthly ones was joined only where every
yearly payment was the same amount and the first monthly one came within a fortnight of the
renewal. A premium is new each year, so the yearly payments were in no series at all.

KNOWN ANSWERS, decided before the first run. All invented: yearly payments on 3 March 2022 to 2025
of 380.00, 410.00, 455.00, and 489.00, then 39.00 a month in 2026, read on 7 October 2026.

  - Monthly from 3 March: one series of 8, which was yearly, 489.00 the last time.
  - Where half the premiums are within 3% of each other (the last one 420.00), that is the usual
    price, as for any series: it was yearly at 410.00.
  - Monthly from 3 April (31 days after the renewal), with or without a deposit of 78.00 on the
    renewal day: one series. The deposit is the first of the monthly payments.
  - From 7 April, 35 days after: one. From 8 April, 36 days after: two things.
  - From 27 January, 35 days before the renewal: one. From 26 January: two things, since the year
    paid for had too long to run. So is monthly begun in June, three months into that year: a
    second thing from the same payee, and the yearly one may have stopped.
  - In ten instalments from March 2025 at 39.00, and from March 2026 at 41.00, after yearly
    payments to 2024: one series of ten a year, at 41.00, which was yearly.
  - The other way, six monthly payments and then yearly ones that vary: one series, which was
    monthly.
  - Yearly and monthly payments that overlap are two things, as before; so is monthly begun a year
    after the yearly ones lapsed.
  - A shop paid yearly for one thing and at random for others gains no series it did not have.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from obdi.analysis.recurring import TEN_A_YEAR, Series, find_recurring
from obdi.core.models import Transaction
from test_recurring import TODAY, A, tx

PAYEE = "ZEPHYRINE MOTOR INSURANCE"
PREMIUMS = {2022: 38000, 2023: 41000, 2024: 45500, 2025: 48900}


def yearly(*years: int) -> list[Transaction]:
    return [tx(A, date(y, 3, 3), -PREMIUMS[y], PAYEE) for y in years]


def monthly_from(first: date, count: int, minor: int = 3900) -> list[Transaction]:
    days = [
        date(first.year + (first.month - 1 + n) // 12, (first.month - 1 + n) % 12 + 1, first.day)
        for n in range(count)
    ]
    return [tx(A, day, -minor, PAYEE) for day in days if day <= TODAY]


def found_in(rows: list[Transaction]) -> list[Series]:
    return find_recurring([*rows, tx(A, TODAY, -320, "CORNER BAKERY")], (), TODAY)


def was(series: Series) -> list[tuple[str, int, bool]]:
    return [(t.cadence, t.usual_minor, t.varied) for t in series.before]


FOUR = (2022, 2023, 2024, 2025)


def test_Series_WhenEachPremiumDiffers_IsOneMonthlySeriesThatWasYearly():
    (series,) = found_in(yearly(*FOUR) + monthly_from(date(2026, 3, 3), 8))

    assert (series.cadence, series.usual_minor, series.count) == ("monthly", 3900, 8)
    assert was(series) == [("yearly", 48900, True)]
    assert series.changed and not series.stopped


def test_Series_WhenHalfThePremiumsAreAlike_WasAtTheirUsualPrice():
    last = tx(A, date(2025, 3, 3), -42000, PAYEE)

    (series,) = found_in([*yearly(*FOUR[:3]), last, *monthly_from(date(2026, 3, 3), 8)])

    assert was(series) == [("yearly", 41000, False)]


def test_Series_WhenTheFirstInstalmentIsAMonthAfterTheRenewal_IsOne():
    (series,) = found_in(yearly(*FOUR) + monthly_from(date(2026, 4, 3), 7))

    assert (series.count, was(series)) == (7, [("yearly", 48900, True)])


def test_Series_WhenADepositIsPaidOnTheRenewalDay_IsOneWithTheDepositInIt():
    deposit = tx(A, date(2026, 3, 3), -7800, PAYEE)

    (series,) = found_in([*yearly(*FOUR), deposit, *monthly_from(date(2026, 4, 3), 7)])

    assert (series.cadence, series.usual_minor, series.count) == ("monthly", 3900, 8)
    assert was(series) == [("yearly", 48900, True)]


@pytest.mark.parametrize("first", [date(2026, 1, 26), date(2025, 6, 3)])
def test_Series_WhenMonthlyBeganWellBeforeTheRenewal_IsNotTheYearlyOneMoved(first):
    found = found_in(yearly(*FOUR) + monthly_from(first, 9))

    assert [s.cadence for s in found] == ["monthly"]
    assert not any(s.before or s.changed for s in found)


@pytest.mark.parametrize(
    ("days_late", "joined"), [(-36, False), (-35, True), (35, True), (36, False)]
)
def test_Series_OfOnePremiumThroughout_IsOneWhereMonthlyBeginsWithin35Days(days_late, joined):
    same = [tx(A, date(y, 3, 3), -42000, PAYEE) for y in FOUR]
    first = date(2026, 3, 3) + timedelta(days=days_late)

    found = found_in(same + monthly_from(first, 7))

    assert len(found) == (1 if joined else 2)
    assert any(s.before for s in found) == joined


def test_Series_WhenItMovedToTenInstalmentsAtANewPriceEachYear_IsOneOfTenAYear():
    rows = yearly(2022, 2023, 2024)
    rows.insert(0, tx(A, date(2021, 3, 3), -36500, PAYEE))
    rows += monthly_from(date(2025, 3, 3), 10) + monthly_from(date(2026, 3, 3), 10, 4100)

    (series,) = found_in(rows)

    # Its second gap comes in January 2027, so until then the payments show a monthly one with the
    # first gap unexplained.
    assert (series.cadence, series.missed, was(series)) == (
        "monthly",
        2,
        [("yearly", 45500, True)],
    )
    later = date(2027, 1, 20)
    rows += [tx(A, date(2026, m, 3), -4100, PAYEE) for m in (11, 12)]
    (series,) = find_recurring([*rows, tx(A, later, -320, "CORNER BAKERY")], (), later)
    assert (series.cadence, series.usual_month, series.usual_minor) == (TEN_A_YEAR, 3, 4100)
    assert (series.stopped, series.missed, series.next_expected) == (False, 0, date(2027, 3, 3))
    assert was(series) == [("yearly", 45500, True)]


def test_Series_WhenMonthlyBecameYearlyAtPricesThatVary_IsOneYearlySeries():
    rows = [tx(A, date(2021, m, 3), -999, PAYEE) for m in range(9, 13)]
    rows += [tx(A, date(2022, m, 3), -999, PAYEE) for m in (1, 2)]

    (series,) = found_in(rows + yearly(*FOUR) + [tx(A, date(2026, 3, 3), -43300, PAYEE)])

    assert (series.cadence, series.count, was(series)) == (
        "yearly",
        5,
        [("monthly", 999, False)],
    )


def test_Series_WhenMonthlyBeganBeforeTheLastYearlyPayment_IsNotJoined():
    found = found_in(yearly(*FOUR) + monthly_from(date(2025, 1, 10), 21))

    assert not any(s.before for s in found)


def test_Series_WhenMonthlyBeganAYearAfterTheYearlyOneLapsed_IsNotJoined():
    lapsed = [
        tx(A, date(y, 3, 3), -minor, PAYEE)
        for y, minor in ((2021, 38000), (2022, 41000), (2023, 45500), (2024, 42000))
    ]

    found = found_in(lapsed + monthly_from(date(2026, 3, 3), 8))

    assert not any(s.before for s in found)


def test_Shop_WithOneYearlyPurchaseAmongOthers_GainsNoSeries():
    others = [tx(A, date(2022, 1, 9) + timedelta(days=37 * n + n % 5), -1000 - 37 * n, PAYEE)
              for n in range(40)]

    assert found_in(yearly(*FOUR) + others) == []
