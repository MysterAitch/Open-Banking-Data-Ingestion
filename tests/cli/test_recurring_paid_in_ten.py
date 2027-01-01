"""A yearly bill paid in ten instalments is one thing that rests for two months (EC-LEDGER-13).

THE GAP. Council tax is taken from April to January and not in February or March. That was read as
a monthly payment that stopped every February, had two more payments missing every year, and was
still usually at the first year's price after two rises.

WHAT CANNOT BE KNOWN. Ten payments and then none looks the same as ten payments and a
cancellation. Only the payment coming back, or the owner's word, tells them apart, so a first gap
is asked about, and the same gap in later years is shown as inferred until the payment is due back.

KNOWN ANSWERS, decided before the first run. All invented: ten payments on the 3rd of April to
January, at 150.00 from April 2024, 157.00 from April 2025, and 164.00 from April 2026, and an
unrelated purchase today so the account is known to be read to now.

  - 20 February 2026: the same two months are being skipped a second time. Ten a year from April,
    not stopped, none missed, due again on 3 April 2026, inferred from 1 earlier gap.
  - 9 February 2026: 3 February is not yet a week past, so nothing is said of a second gap: it is
    monthly, due on the 3rd, and not stopped.
  - 10 April 2026 with nothing in April: still awaited (the 3rd and seven days). 11 April: stopped.
  - 7 October 2026: 27 payments, none missed, usually 164.00, up from 157.00 last year, next due on
    3 November 2026, inferred from 2 earlier gaps.
  - July 2025 also not paid: one missed, and the plan is the same.
  - 20 February 2025, the first gap: stopped, and no plan is claimed.
  - One skipped pair of months that is not skipped again is two missed payments, as before.
  - Three months skipped every year is not ten payments: monthly, as before.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from obdi.analysis.commitments import (
    CONFIRM,
    IN_TEN,
    apply_press,
    change_price,
    confirm,
    declared_terms,
    match_dismissals,
    match_series,
    series_refs,
)
from obdi.analysis.free_position import due_days
from obdi.analysis.recurring import TEN_MONTHLY, Series, find_recurring
from obdi.analysis.this_month import PAID, _state
from obdi.core.models import SourceTier, Transaction
from obdi.ingest.commitment_records import CommitmentRefused
from obdi.ingest.store import Store

A = "acct-a"
COUNCIL = "QUOKKA BOROUGH COUNCIL"
PRICES = {2024: 15000, 2025: 15700, 2026: 16400}


def months(year: int, month: int, count: int, day: int = 3) -> list[date]:
    return [
        date(year + (month - 1 + n) // 12, (month - 1 + n) % 12 + 1, day) for n in range(count)
    ]


def paid(day: date, minor: int, payee: str = COUNCIL) -> Transaction:
    return Transaction(
        account_id=A,
        amount_minor=-minor,
        value_date=day,
        booking_date=day,
        description=payee,
        source="synthetic",
        tier=SourceTier.SYNTHETIC,
        entity_id=f"{payee}-{day.isoformat()}-{minor}",
    )


def plan(*years: int) -> list[Transaction]:
    return [paid(day, PRICES[year]) for year in years for day in months(year, 4, 10)]


def seen_on(today: date, rows: list[Transaction]) -> list[Series]:
    held = [row for row in rows if row.value_date <= today]
    return find_recurring([*held, paid(today, 320, "CORNER BAKERY")], (), today)


ALL = plan(2024, 2025, 2026)
FEBRUARY = date(2026, 2, 20)
OCTOBER = date(2026, 10, 7)


class TestTheSameTwoMonthsSkippedEachYear:
    def test_Plan_InItsSecondGap_RestsUntilAprilAndHasMissedNothing(self):
        (series,) = seen_on(FEBRUARY, ALL)

        assert (series.cadence, series.usual_month, series.usual_day) == (TEN_MONTHLY, 4, 3)
        assert (series.stopped, series.missed, series.gaps_before) == (False, 0, 1)
        assert series.next_expected == date(2026, 4, 3)

    def test_Plan_BeforeTheFirstMonthOfTheSecondGapHasPassed_IsStillMonthlyAndDue(self):
        (series,) = seen_on(date(2026, 2, 9), ALL)

        assert (series.cadence, series.stopped) == ("monthly", False)
        assert series.next_expected == date(2026, 2, 3)

    @pytest.mark.parametrize(("day", "stopped"), [(10, False), (11, True)])
    def test_Plan_WhenItDoesNotComeBackInApril_StopsOnceAWeekLate(self, day, stopped):
        (series,) = seen_on(date(2026, 4, day), plan(2024, 2025))

        assert (series.cadence, series.stopped) == (TEN_MONTHLY, stopped)

    def test_Plan_InItsThirdYear_IsAtThisYearsPriceAndSaysLastYears(self):
        (series,) = seen_on(OCTOBER, ALL)

        assert (series.cadence, series.count, series.missed) == (TEN_MONTHLY, 27, 0)
        assert (series.usual_minor, series.last_year_minor) == (16400, 15700)
        assert (series.changed, round(series.drift_percent, 1)) == (True, 4.5)
        assert (series.next_expected, series.gaps_before) == (date(2026, 11, 3), 2)

    def test_Plan_WithAnotherMonthNotPaid_CountsOnlyThatOneAsMissed(self):
        (series,) = seen_on(OCTOBER, [r for r in ALL if r.value_date != date(2025, 7, 3)])

        assert (series.cadence, series.missed) == (TEN_MONTHLY, 1)

    def test_Plan_WhoseFirstInstalmentIsOdd_IsStillAtTheYearsPrice(self):
        odd = [
            replace(r, amount_minor=r.amount_minor - 230) if r.value_date.month == 4 else r
            for r in ALL
        ]

        (series,) = seen_on(OCTOBER, odd)

        assert (series.cadence, series.usual_minor, series.last_year_minor) == (
            TEN_MONTHLY,
            16400,
            15700,
        )


class TestWhatIsNotAPlan:
    def test_Series_InItsFirstGap_IsStoppedAndNoPlanIsClaimed(self):
        (series,) = seen_on(date(2025, 2, 20), ALL)

        assert (series.cadence, series.stopped) == ("monthly", True)

    def test_Series_StoppedForYearsAfterTenPayments_IsNotAPlan(self):
        (series,) = seen_on(OCTOBER, plan(2024))

        assert (series.cadence, series.stopped) == ("monthly", True)

    def test_Series_ThatSkippedOnePairOfMonthsOnce_HasTwoMissed(self):
        rows = [paid(day, 999) for day in months(2024, 4, 30) if day.isoformat()[:7] not in
                ("2025-02", "2025-03")]

        (series,) = seen_on(date(2026, 9, 10), rows)

        assert (series.cadence, series.missed) == ("monthly", 2)

    def test_Series_ThatRestsThreeMonthsEachYear_IsNotTenAYear(self):
        rows = [paid(day, 999) for year in PRICES for day in months(year, 4, 9)]

        (series,) = seen_on(OCTOBER, rows)

        assert series.cadence == "monthly"


@pytest.fixture
def store(tmp_path):
    with Store(tmp_path / "store.sqlite3") as opened:
        yield opened


def press(store: Store, found: list[Series], action: str, today: date, **form: str) -> str:
    return apply_press(store, found, action, {k: [v] for k, v in form.items()}, today=today)


class TestAPaymentAnsweredBeforeThePlanWasSeen:
    def test_Commitment_ConfirmedAsMonthly_IsOfferedThePlanOnceAndStaysOne(self, store):
        then = seen_on(date(2024, 9, 10), ALL)
        confirm(store, then, series_refs(then)[0], CONFIRM, today=date(2024, 9, 10))
        found = seen_on(OCTOBER, ALL)
        (match,) = match_series(found, store.commitments())
        assert match is not None and match.offer is not None
        assert (match.offer.rhythm, match.offer.amount_minor, match.offer.from_day) == (
            TEN_MONTHLY,
            16400,
            date(2026, 4, 3),
        )

        change_price(store, found, series_refs(found)[0], today=OCTOBER)

        (commitment,) = store.commitments()
        now = commitment.current
        assert now is not None
        assert (now.cadence, now.usual_month, now.amount_minor) == (TEN_MONTHLY, 4, 16400)
        (match,) = match_series(found, store.commitments())
        assert match is not None and match.offer is None

    def test_Series_DismissedAsMonthly_StaysDismissed(self, store):
        then = seen_on(date(2024, 9, 10), ALL)
        press(store, then, "dismiss", date(2024, 9, 10), ref=series_refs(then)[0])

        (dismissal,) = match_dismissals(seen_on(OCTOBER, ALL), store.dismissals())

        assert dismissal is not None

    def test_ThisMonth_BeforeThePlanIsRecorded_StillCountsAPaymentAtTheNewPriceAsPaid(
        self, store
    ):
        then = seen_on(date(2024, 9, 10), ALL)
        confirm(store, then, series_refs(then)[0], CONFIRM, today=date(2024, 9, 10))
        (series,) = seen_on(OCTOBER, ALL)
        window = store.commitments()[0].current
        assert window is not None

        state, _, _ = _state(date(2026, 10, 3), window, series, "2026-10-07", OCTOBER)

        assert state == PAID


class TestAConfirmedPlan:
    def test_NextYearsPrice_IsOfferedFromItsFirstInstalmentOnceTwoAgree(self, store):
        then = seen_on(FEBRUARY, ALL)
        confirm(store, then, series_refs(then)[0], CONFIRM, today=FEBRUARY)

        (one,) = match_series(seen_on(date(2026, 4, 20), ALL), store.commitments())
        (two,) = match_series(seen_on(date(2026, 5, 20), ALL), store.commitments())

        assert one is not None and one.offer is None, "a first instalment is often an odd amount"
        assert two is not None and two.offer is not None
        assert (two.offer.amount_minor, two.offer.from_day) == (16400, date(2026, 4, 3))

    def test_DueDays_OfAPlan_AreNoneInItsTwoFreeMonthsAndTenInAYear(self, store):
        then = seen_on(FEBRUARY, ALL)
        confirm(store, then, series_refs(then)[0], CONFIRM, today=FEBRUARY)
        window = store.commitments()[0].current
        assert window is not None

        days = due_days(window, date(2026, 1, 1), date(2026, 12, 31))

        assert [d.month for d in days] == [1, 4, 5, 6, 7, 8, 9, 10, 11, 12]


class TestTheFirstGap:
    """20 February 2025: ten payments, and then none. It is the owner's to say which it is."""

    DAY = date(2025, 2, 20)

    def test_SayingItIsPaidInTen_MakesACommitmentNotDueUntilApril(self, store):
        found = seen_on(self.DAY, ALL)
        press(store, found, "confirm", self.DAY, ref=series_refs(found)[0], how=IN_TEN)

        window = store.commitments()[0].current
        assert window is not None
        assert (window.cadence, window.usual_month, window.amount_minor) == (TEN_MONTHLY, 4, 15000)
        (series,) = declared_terms(found, store.commitments())
        assert (series.cadence, series.stopped, series.missed) == (TEN_MONTHLY, False, 0)
        assert (series.next_expected, series.declared) == (date(2025, 4, 3), True)

    def test_SayingItIsPaidInTen_WhenItDoesNotComeBack_IsStoppedInApril(self, store):
        found = seen_on(self.DAY, ALL)
        press(store, found, "confirm", self.DAY, ref=series_refs(found)[0], how=IN_TEN)

        (series,) = declared_terms(seen_on(date(2025, 4, 11), plan(2024)), store.commitments())

        assert series.stopped

    def test_SayingItIsPaidInTen_OfOneStillBeingPaid_IsRefused(self, store):
        day = date(2024, 9, 10)
        found = seen_on(day, ALL)

        with pytest.raises(CommitmentRefused, match="ten payments"):
            press(store, found, "confirm", day, ref=series_refs(found)[0], how=IN_TEN)

        assert store.commitments() == []

    def test_TermsTypedByHand_PartWayThroughAPlan_TakeItsFirstMonth(self, store):
        day = date(2024, 9, 10)
        found = seen_on(day, ALL)
        confirm(store, found, series_refs(found)[0], CONFIRM, today=day)
        ident = str(store.commitments()[0].id)

        press(store, found, "edit", day, commitment=ident, cadence=TEN_MONTHLY,
              from_day="2024-09-03", first_month="April")

        window = store.commitments()[0].current
        assert window is not None
        assert (window.cadence, window.usual_month) == (TEN_MONTHLY, 4)
        (series,) = declared_terms(seen_on(self.DAY, ALL), store.commitments())
        assert (series.stopped, series.next_expected) == (False, date(2025, 4, 3))

    def test_TermsTypedByHand_WithAFirstPaymentInAFreeMonth_AreRefused(self, store):
        day = date(2024, 9, 10)
        found = seen_on(day, ALL)
        confirm(store, found, series_refs(found)[0], CONFIRM, today=day)
        ident = str(store.commitments()[0].id)

        with pytest.raises(CommitmentRefused, match="two months"):
            press(store, found, "edit", day, commitment=ident, cadence=TEN_MONTHLY,
                  from_day="2025-02-03", first_month="April")

        assert len(store.commitments()[0].windows) == 1
