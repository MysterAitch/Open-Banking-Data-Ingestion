"""An account fed by statements alone, whose statements stop, is asked about.

THE FAULT. "A statement is overdue" needed a transaction after the last known balance. An account
fed by statements alone never holds one: its newest transaction is on its newest statement. Its
statements could stop for a year and nothing asked for the next.

What such an account does have is a rhythm. The next statement is due when the statements held
arrive about a month apart, the next closing day has passed, and the account has waited as long
as any other must. Each scenario has its opposite beside it.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from fetch_gaps_world import Household, santander_statements
from obdi.ingest.accounts import AccountRecord, AccountRef
from obdi.ingest.store import Store
from obdi.read.fetch_gaps import Basis, GapKind, fetch_report, gather_evidence
from obdi.read.fetch_reasons import gap_lines
from obdi.read.overview import standing_items_from, statement_awaited
from obdi.read.todo import gap_todos
from obdi.verify.balance_anchors import record_stated_anchor
from obdi.verify.standing_data import standings_for

D = date
REF = "card-paper"
#: Closes on the 10th; the newest held is July's. By October the 5th, August's and September's
#: have closed and October's has not.
MONTHLY = [D(2026, 4, 10), D(2026, 5, 10), D(2026, 6, 10), D(2026, 7, 10)]
TODAY = D(2026, 10, 5)


class Read:
    def __init__(
        self,
        root: Path,
        closings: list[date],
        *,
        today: date = TODAY,
        closed: date | None = None,
        stated: tuple[str, str] | None = None,
    ) -> None:
        with Store(root / "store.sqlite3") as store:
            store.declare_account(
                AccountRecord(ref=AccountRef(REF), label="Paper card", closed=closed)
            )
            santander_statements(store, root, REF, closings, Household())
            if stated is not None:
                record_stated_anchor(store, REF, *stated, today=today)
            self.standings = standings_for(store, [REF], families=None, movement=None)
            report = fetch_report(gather_evidence(store), self.standings, today)
        self.today = today
        self.wanted = [
            gap
            for outlook in report.accounts
            for gap in outlook.gaps
            if gap.kind is GapKind.NEWER_STATEMENT
        ]

    def on_today(self, set_aside=None):
        return [
            item
            for item in standing_items_from(
                self.standings, lambda ref: ref, lambda ref: False, self.today, set_aside
            )
            if item.kind == "statement-due"
        ]


def test_StatementOnlyAccount_WhenTwoClosingsHavePassed_AsksForBothAndSaysItIsAGuess(tmp_path):
    read = Read(tmp_path, MONTHLY)

    (gap,) = read.wanted
    assert (gap.first_day, gap.last_day) == (D(2026, 7, 11), D(2026, 9, 10))
    assert gap.closings == (D(2026, 8, 10), D(2026, 9, 10))
    assert gap.basis is Basis.INFERRED
    assert [todo.days for todo in gap_todos(gap)] == [
        (D(2026, 7, 11), D(2026, 8, 10)),
        (D(2026, 8, 11), D(2026, 9, 10)),
    ]
    assert all(todo.guess for todo in gap_todos(gap))


def test_StatementOnlyAccount_WhenAsked_IsNotToldItHoldsTransactionsItDoesNot(tmp_path):
    read = Read(tmp_path, MONTHLY)

    (gap,) = read.wanted
    said = [gap.why, gap_lines(gap)[2], *(todo.why for todo in gap_todos(gap))]
    assert not [text for text in said if "ransactions are held" in text]
    assert all("2026-07-10" in text for text in said[1:])


def test_StatementOnlyAccount_WhenOneClosingHasPassed_WaitedSinceTheDayItClosed(tmp_path):
    read = Read(tmp_path, MONTHLY, today=D(2026, 9, 1))

    (gap,) = read.wanted
    (todo,) = gap_todos(gap)
    assert todo.days == (D(2026, 7, 11), D(2026, 8, 10))
    assert todo.since == D(2026, 8, 10)


def test_StatementOnlyAccount_TodayAndTheFilesToFetchNameItTogether(tmp_path):
    read = Read(tmp_path, MONTHLY)

    (item,) = read.on_today()
    assert item.accounts == (REF,)
    assert "after its last known balance" not in item.message
    assert statement_awaited(read.standings[REF], TODAY) == D(2026, 7, 10)


def test_StatementOnlyAccount_WhenTheDaysWaitedForAreSetAside_IsLeftOutOfToday(tmp_path):
    read = Read(tmp_path, MONTHLY)
    asked = []

    def set_aside(ref: str, first: date, last: date) -> bool:
        asked.append((ref, first, last))
        return True

    assert read.on_today(set_aside) == []
    assert asked == [(REF, D(2026, 7, 11), D(2026, 9, 10))]


@pytest.mark.parametrize(
    ("closings", "today", "why_not"),
    [
        (MONTHLY, D(2026, 8, 20), "the next closed ten days ago, inside the wait given to all"),
        (MONTHLY[:2], TODAY, "two statements show no rhythm"),
        ([D(2026, 1, 10), D(2026, 4, 10), D(2026, 7, 10)], TODAY, "quarterly, so nothing is said"),
    ],
)
def test_StatementOnlyAccount_WhenNothingSaysTheNextIsOut_IsNotAsked(
    tmp_path, closings, today, why_not
):
    read = Read(tmp_path, closings, today=today)

    assert read.wanted == [], why_not
    assert read.on_today() == [], why_not


def test_StatementOnlyAccount_WhenClosed_IsNotAsked(tmp_path):
    assert Read(tmp_path, MONTHLY, closed=D(2026, 7, 31)).wanted == []


def test_StatementOnlyAccount_WhenABalanceWasStatedAfterTheClosings_IsNotAskedForThem(tmp_path):
    """The owner has confirmed the account on 09-20, so the closings before it are answered."""
    assert Read(tmp_path, MONTHLY, stated=("2026-09-20", "-100.00")).wanted == []
