"""A payment moved from monthly to yearly is one series marked changed (EC-LEDGER-08).

THE GAP. The monthly payments and the yearly ones were two series: the first "stopped, ended or
missing?" and the second new, so one subscription was asked about twice, and confirming the second
made a second commitment beside a first that was overdue every month.

KNOWN ANSWERS, decided before the first run. All invented.

  - 9.99 on the 3rd of January to June 2023, then 99.00 on 3 July 2023, 2024, 2025, and 2026, one
    payee, one account: one series, yearly, not stopped, changed, saying it was monthly at 9.99
    from 2023-01-03 to 2023-06-03.
  - With a price rise before the move (9.99 for July to December 2022, 11.99 for January to June
    2023, then yearly) it is still one series, and both earlier terms are kept, oldest first.
  - Yearly from July 2023, a year after monthly payments that ended in June 2022, stays two: it was
    dropped and taken up again, not moved.
  - Two subscriptions to one payee that overlap by a month stay two series: neither became the
    other. So do two in different accounts, and so does one whose rhythm did not change.
  - A commitment confirmed as monthly is offered the yearly terms from 2023-07-03. Recording them
    ends the monthly window on 2023-07-02 and opens a yearly one of 99.00 on the 3rd of July. It
    is one commitment throughout, and nothing more is offered. Confirming the series instead is
    refused, since it is a commitment already.
  - A commitment that was ended before the move is not offered new terms: the owner said that one
    was over, so the yearly payment is asked about afresh.
  - Where both were confirmed, before the two were read as one, the series is the yearly one's and
    nothing is offered: recording it on the monthly one would make two yearly commitments.
  - Until the new terms are recorded the monthly commitment is still due each month, and the 99.00
    of 3 July 2026 does not make that month's 9.99 paid.
"""

from __future__ import annotations

from datetime import date, timedelta

import httpx
import pytest

from obdi.analysis.commitments import (
    CONFIRM,
    ENDED,
    change_price,
    confirm,
    match_series,
    series_refs,
)
from obdi.analysis.recurring import EarlierTerms, Mover, Series, find_recurring
from obdi.analysis.this_month import OVERDUE, _state
from obdi.core.models import SourceTier, Transaction
from obdi.ingest.commitment_records import CommitmentRefused
from obdi.ingest.store import Store
from recurring_press_support import (
    confirm_press,
    months_back,
    press_on,
    row_of,
    served_export,
    shown,
    today,
)

A, B = "acct-a", "acct-b"
TODAY = date(2026, 10, 7)
PAYEE = "ZEPHYRINE STREAMING"
MONTHLY = [date(2023, m, 3) for m in range(1, 7)]
YEARLY = [date(y, 7, 3) for y in (2023, 2024, 2025, 2026)]


def paid(days: list[date], minor: int, account: str = A) -> list[Transaction]:
    return [
        Transaction(
            account_id=account,
            amount_minor=-minor,
            value_date=day,
            booking_date=day,
            description=PAYEE,
            source="synthetic",
            tier=SourceTier.SYNTHETIC,
            entity_id=f"{account}-{day.isoformat()}-{minor}",
        )
        for day in days
    ]


def found_in(rows: list[Transaction]) -> list[Series]:
    return find_recurring(rows, (), TODAY)


MOVED = paid(MONTHLY, 999) + paid(YEARLY, 9900)


class TestOneSeriesMarkedChanged:
    def test_Series_WhenMonthlyBecameYearly_IsOneYearlySeriesSayingWhatItWas(self):
        (series,) = found_in(MOVED)

        assert (series.cadence, series.usual_minor, series.count) == ("yearly", 9900, 4)
        assert (series.changed, series.stopped) == (True, False)
        assert series.before == (EarlierTerms("monthly", 999, MONTHLY[0], MONTHLY[-1]),)

    def test_Series_WhenThePriceRoseBeforeTheMove_KeepsBothEarlierTermsOldestFirst(self):
        first = [date(2022, m, 3) for m in range(7, 13)]

        (series,) = found_in(paid(first, 999) + paid(MONTHLY, 1199) + paid(YEARLY, 9900))

        assert [(t.cadence, t.usual_minor) for t in series.before] == [
            ("monthly", 999),
            ("monthly", 1199),
        ]

    def test_Series_WhenTheTwoOverlap_StayTwo(self):
        still = [date(2023, m, 3) for m in range(1, 9)]

        found = found_in(paid(still, 999) + paid(YEARLY, 9900))

        assert sorted(s.cadence for s in found) == ["monthly", "yearly"]
        assert not any(s.before or s.changed for s in found)

    def test_Series_WhenTakenUpAgainAYearAfterItLapsed_StayTwo(self):
        lapsed = [date(2022, m, 3) for m in range(1, 7)]

        found = found_in(paid(lapsed, 999) + paid(YEARLY, 9900))

        assert sorted(s.cadence for s in found) == ["monthly", "yearly"]
        assert not any(s.before for s in found)

    def test_Series_WhenInDifferentAccounts_StayTwo(self):
        found = found_in(paid(MONTHLY, 999) + paid(YEARLY, 9900, B))

        assert len(found) == 2 and not any(s.before for s in found)

    def test_Series_WhenOnlyThePriceDiffersAfterAGap_IsNotSaidToHaveChangedRhythm(self):
        later = [date(2026, m, 3) for m in range(4, 11)]

        assert not any(s.before for s in found_in(paid(MONTHLY, 999) + paid(later, 1199)))


@pytest.fixture
def store(tmp_path):
    with Store(tmp_path / "store.sqlite3") as opened:
        yield opened


def confirm_monthly(store: Store, how: str = CONFIRM) -> None:
    then = find_recurring(paid(MONTHLY, 999), (), date(2023, 6, 10))
    confirm(store, then, series_refs(then)[0], how, today=date(2023, 6, 10))


class TestTheCommitmentItWasConfirmedAs:
    def test_Record_WhenConfirmedAsMonthly_GivesTheOneCommitmentItsYearlyTerms(self, store):
        confirm_monthly(store)
        found = found_in(MOVED)
        (match,) = match_series(found, store.commitments())
        assert match is not None and match.offer is not None
        assert (match.offer.amount_minor, match.offer.from_day) == (9900, YEARLY[0])

        change_price(store, found, series_refs(found)[0], today=TODAY)

        (commitment,) = store.commitments()
        old, new = commitment.windows
        assert (old.cadence, old.amount_minor, old.to_day) == (
            "monthly",
            999,
            YEARLY[0] - timedelta(days=1),
        )
        assert (new.cadence, new.amount_minor, new.usual_day, new.usual_month) == (
            "yearly",
            9900,
            3,
            7,
        )
        assert (new.from_day, new.to_day) == (YEARLY[0], None)
        (match,) = match_series(found, store.commitments())
        assert match is not None and match.offer is None

    def test_Confirm_WhenItIsAlreadyACommitmentOnTheOldTerms_IsRefused(self, store):
        confirm_monthly(store)
        found = found_in(MOVED)

        with pytest.raises(CommitmentRefused, match="already a commitment"):
            confirm(store, found, series_refs(found)[0], CONFIRM, today=TODAY)

        assert len(store.commitments()) == 1

    def test_Match_WhenTheMonthlyOneWasEnded_IsNoneSoItIsAskedAboutAfresh(self, store):
        confirm_monthly(store, ENDED)

        assert match_series(found_in(MOVED), store.commitments()) == [None]


    def test_Match_WhenBothWereConfirmed_IsTheYearlyOneWithNothingToRecord(self, store):
        confirm_monthly(store)
        alone = found_in(paid(YEARLY, 9900))
        confirm(store, alone, series_refs(alone)[0], CONFIRM, today=TODAY)

        (match,) = match_series(found_in(MOVED), store.commitments())

        assert match is not None and match.window is not None
        assert (match.window.cadence, match.offer) == ("yearly", None)

    def test_ThisMonth_BeforeTheNewTermsAreRecorded_DoesNotCallTheMonthlyOnePaid(self, store):
        confirm_monthly(store)
        found = found_in(MOVED)
        (match,) = match_series(found, store.commitments())
        assert match is not None and match.window is not None
        yearly = Mover("row", A, YEARLY[-1], -9900)

        state, paid_on, said = _state(
            YEARLY[-1], match.window, found[0], TODAY.isoformat(), TODAY, [yearly]
        )

        assert (state, paid_on) == (OVERDUE, "")
        assert said == "The payee was paid on 2026-07-03, but not about this amount."


class TestAYearlyBillNowPaidMonthly:
    """Yearly at 380.00, 410.00, 455.00, and 489.00 on the 3rd of a month, then 39.00 monthly from
    the next renewal: the page says it was yearly and what the last one was, and a commitment
    confirmed while it was yearly takes the monthly terms, from the page or typed by hand."""

    PAYEE = "Zephyrine Quokka Motor"

    def world(self) -> tuple[list[date], list[date], list[tuple[date, str, str]]]:
        monthly = months_back(today(), 6, 3)
        yearly = [monthly[0].replace(year=monthly[0].year - n) for n in (4, 3, 2, 1)]
        premiums = ("380.00", "410.00", "455.00", "489.00")
        rows = [(d, self.PAYEE, amount) for d, amount in zip(yearly, premiums, strict=True)]
        rows += [(d, self.PAYEE, "39.00") for d in monthly]
        return yearly, monthly, [*rows, (today() - timedelta(days=1), "Corner Bakery", "3.20")]

    def confirm_as_yearly(self, db, last: date) -> None:
        with Store(db) as store:
            then = find_recurring(
                [t for t in store.all_transactions() if t.value_date <= last], (), last
            )
            confirm(store, then, series_refs(then)[0], CONFIRM, today=last)

    def test_Recurring_WhenConfirmedAsYearly_OffersTheMonthlyTermsAndRecordsThem(
        self, tmp_path, monkeypatch
    ):
        yearly, monthly, rows = self.world()
        with served_export(tmp_path, monkeypatch, rows) as (base, db):
            self.confirm_as_yearly(db, yearly[-1])
            asked = row_of(shown(base), "quokka")
            assert "changed: was yearly" in asked.text()
            assert (
                f"Before: yearly, £489.00 the last time, {yearly[0].isoformat()} to "
                f"{yearly[-1].isoformat()}" in asked.text()
            )
            assert f"Now monthly at £39.00, from {monthly[0].isoformat()}" in asked.text()
            (record,) = [p for p in press_on(asked) if "price" in p["action"]]

            assert httpx.post(f"{base}/recurring-price", data=record, timeout=60).is_success

            with Store(db) as store:
                (commitment,) = store.commitments()
            assert [(w.cadence, w.to_day) for w in commitment.windows] == [
                ("yearly", monthly[0] - timedelta(days=1)),
                ("monthly", None),
            ]

    def test_Change_ByHandFromYearlyToMonthly_KeepsTheYearlyTermsAsHistory(
        self, tmp_path, monkeypatch
    ):
        yearly, monthly, rows = self.world()
        with served_export(tmp_path, monkeypatch, rows) as (base, db):
            self.confirm_as_yearly(db, yearly[-1])
            with Store(db) as store:
                ident = store.commitments()[0].id
            typed = {
                "commitment": str(ident),
                "cadence": "monthly",
                "amount": "39.00",
                "from_day": monthly[0].isoformat(),
            }

            assert httpx.post(f"{base}/recurring-edit", data=typed, timeout=60).is_success

            with Store(db) as store:
                (commitment,) = store.commitments()
            assert [(w.cadence, w.amount_minor, w.usual_month) for w in commitment.windows][1] == (
                "monthly",
                3900,
                0,
            )
            assert "recur-attn" not in row_of(shown(base), "quokka").classes


class TestThePage:
    def test_Recurring_WhenConfirmedThenMoved_SaysWhatItWasAndRecordsTheNewTerms(
        self, tmp_path, monkeypatch
    ):
        payee = "Zephyrine Quokka Subscriptions"
        latest = months_back(today(), 1, 3)[0]
        yearly = [latest.replace(year=latest.year - n) for n in (3, 2, 1, 0)]
        monthly = months_back(yearly[0] - timedelta(days=1), 6, 3)
        rows = [(d, payee, "41.37") for d in monthly] + [(d, payee, "413.70") for d in yearly]
        rows.append((today() - timedelta(days=1), "Corner Bakery", "3.20"))
        with served_export(tmp_path, monkeypatch, rows) as (base, db):
            line = row_of(shown(base), "quokka").text()
            assert "changed: was monthly" in line
            assert (
                f"Before: monthly, £41.37, {monthly[0].isoformat()} to {monthly[-1].isoformat()}"
                in line
            )
            masked = httpx.get(f"{base}/recurring", timeout=60).text
            assert "changed: was monthly" in masked and "41.37" not in masked

            press = confirm_press(row_of(shown(base), "quokka"))
            assert httpx.post(f"{base}{press['action']}", data=press, timeout=60).is_success
            with Store(db) as store:
                (commitment,) = store.commitments()
                store.remove_commitment(commitment.id)
                then = find_recurring(
                    [t for t in store.all_transactions() if t.value_date <= monthly[-1]],
                    (),
                    monthly[-1],
                )
                confirm(store, then, series_refs(then)[0], CONFIRM, today=monthly[-1])

            asked = row_of(shown(base), "quokka")
            assert f"Now yearly at £413.70, from {yearly[0].isoformat()}" in asked.text()
            assert "recur-attn" in asked.classes
            (record,) = [p for p in press_on(asked) if "price" in p["action"]]
            answer = httpx.post(f"{base}/recurring-price", data=record, timeout=60)

            assert answer.status_code == 200
            recorded = row_of(shown(base), "quokka")
            assert press_on(recorded) == []
            assert "recur-attn" not in recorded.classes, "a change already recorded is history"
            with Store(db) as store:
                (commitment,) = store.commitments()
            assert [w.cadence for w in commitment.windows] == ["monthly", "yearly"]
