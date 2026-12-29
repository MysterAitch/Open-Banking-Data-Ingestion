"""What is still to fetch, once a statement is tested by what it lists (`agreement`, R1).

A statement that adds up by its own listing tests the days it lists, so nothing is asked of the
owner for those days: not an earlier statement, not a second balance, not a balance near a
flagged transaction. Each scenario has its opposite beside it: the same account where the
statement does not add up, or where another source holds days the statement does not reach.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from fetch_gaps_world import (
    MONTHS,
    Household,
    _pounds,
    feed,
    load_household,
    santander_statements,
)
from landing import import_file
from obdi.ingest.accounts import AccountRecord, AccountRef
from obdi.ingest.family_anchors import Families, families_of
from obdi.ingest.store import Store
from obdi.ingest.synthetic_pdf import build_pdf
from obdi.read.fetch_gaps import GapKind, fetch_report, gather_evidence
from obdi.read.fetch_reasons import gap_lines
from obdi.read.todo import gap_todos
from obdi.verify.standing_data import standings_for
from test_family_anchors import STATEMENT, feed_rows, import_statement
from test_space_attribution import MAIN, MAP
from test_space_attribution import Household as FamilyHousehold
from test_statement_listing_measure import starling_statement

D = date
TODAY = D(2026, 10, 5)


def _report(db: Path):
    with Store(db) as store:
        refs = [
            str(row[0])
            for row in store.connection.execute("SELECT DISTINCT account_id FROM transactions")
        ]
        standings = standings_for(store, refs, families=None, movement=None)
        return fetch_report(gather_evidence(store), standings, TODAY)


def _kinds(report, ref: str) -> set[GapKind]:
    return {g.kind for o in report.accounts if o.account == ref for g in o.gaps}


def _declare(store: Store, ref: str) -> None:
    store.declare_account(AccountRecord(ref=AccountRef(ref), label=ref))


def test_FirstStatement_WhenItAddsUpByWhatItLists_RaisesNoEarlierStatementGapForItsOwnDays(
    tmp_path,
):
    db = tmp_path / "store.sqlite3"
    house = Household()
    with Store(db) as store:
        _declare(store, "listed-first")
        santander_statements(
            store,
            tmp_path,
            "listed-first",
            [D(2026, 9, 10)],
            house,
            rows_for={D(2026, 9, 10): [(D(2026, 8, 20), "Listed Zeppelin A", 1500)]},
        )
    assert GapKind.NOTHING_BEFORE not in _kinds(_report(db), "listed-first")


def test_FirstStatement_WhenAnotherSourceHoldsEarlierDays_StillAsksForAnEarlierStatement(
    tmp_path,
):
    db = tmp_path / "store.sqlite3"
    house = Household()
    with Store(db) as store:
        _declare(store, "listed-late")
        feed(
            store,
            "listed-late",
            [(D(2026, 6, 1), -1900, "Early Feed Zeppelin")],
            digest="late",
        )
        santander_statements(
            store,
            tmp_path,
            "listed-late",
            [D(2026, 9, 10)],
            house,
            rows_for={D(2026, 9, 10): [(D(2026, 8, 20), "Listed Zeppelin B", 1500)]},
        )
    report = _report(db)
    (gap,) = [
        g
        for o in report.accounts
        if o.account == "listed-late"
        for g in o.gaps
        if g.kind is GapKind.NOTHING_BEFORE
    ]
    assert gap.first_day == D(2026, 6, 1)
    assert gap.last_day < D(2026, 8, 20)


def _period_statement(
    store: Store,
    root: Path,
    ref: str,
    opens: date,
    closes: date,
    rows: list[tuple[date, str, int]],
) -> None:
    """A first card statement that states its own period and lists `rows`, owed 100.00 before."""
    owed = 10000
    lines = [
        f"Statement  period: {opens:%d/%m/%Y} - {closes:%d/%m/%Y}",
        "Your credit card account is a Virgin Money account (Your credit limit: £4,000)",
        f"Balance  from your  previous statement                    £{_pounds(owed)}",
        "Transaction  date    Post date            Description                  Amount",
        *(
            f"{when.day:02} {MONTHS[when.month - 1]} {when:%y}   {when.day:02} "
            f"{MONTHS[when.month - 1]} {when:%y}   {payee}   £{_pounds(minor)}"
            for when, payee, minor in rows
        ),
        f"Your new  balance                                         "
        f"£{_pounds(owed + sum(m for _, _, m in rows))}",
    ]
    path = root / f"{ref}-{closes.isoformat()}.pdf"
    path.write_bytes(build_pdf(lines))
    import_file(store, path, account_id=ref)


def test_FirstStatement_WhenItListsAPurchaseDatedBeforeItsOwnPeriod_AsksForNothingEarlier(
    tmp_path,
):
    """Card statements list a purchase by the day it was made, which can precede the period the
    statement opens on. That purchase is listed, so it is accounted for; the account adds up and
    the days before the period's start hold nothing that is unaccounted for."""
    db = tmp_path / "store.sqlite3"
    with Store(db) as store:
        _declare(store, "listed-before-start")
        _period_statement(
            store,
            tmp_path,
            "listed-before-start",
            D(2026, 8, 11),
            D(2026, 9, 10),
            [
                (D(2026, 8, 9), "Purchase Before Period Zeppelin", 1500),
                (D(2026, 8, 20), "Purchase In Period Zeppelin", 2500),
            ],
        )
    assert _kinds(_report(db), "listed-before-start") == set()


def _asked_of_the_main_account(tmp_path: Path, *, feed_of_main: bool) -> list:
    """What is wanted for a main account with a Space whose one statement states the balance of
    the two together and closes on 2026-09-30, over the household of `test_family_anchors`."""
    db = tmp_path / "store.sqlite3"
    with Store(db) as store:
        home = FamilyHousehold(store, MAP)
        home.arrive(*(r for r in feed_rows() if feed_of_main or str(r.account_id) != MAIN))
        import_statement(store, tmp_path, STATEMENT)
        families = families_of(store, MAP)
        refs = [
            str(row[0])
            for row in store.connection.execute("SELECT DISTINCT account_id FROM transactions")
        ]
        standings = standings_for(store, refs, families=families, movement=None)
        # The case at hand: the account is read by the whole family's standing, which the
        # statement checks are not laid on.
        assert standings[MAIN].standing.whole is not None
        report = fetch_report(
            gather_evidence(store, space_parents=families.parents), standings, TODAY
        )
    return [(g.kind, g.first_day, g.last_day) for g in report.gaps if g.account == MAIN]


def _balance_wanted(tmp_path: Path, families: Families | None):
    """The one thing wanted for a main account whose statement adds up, whose declared Space has
    never had a transfer, read with or without knowing of the Space."""
    db = tmp_path / "store.sqlite3"
    with Store(db) as store:
        for ref in ("main", "main-space"):
            _declare(store, ref)
        starling_statement(
            store, tmp_path, "main", D(2026, 8, 1), D(2026, 8, 31), 50000,
            [(D(2026, 8, 5), "Listed Zeppelin", 1500), (D(2026, 8, 20), "Second Zeppelin", 2500)],
        )
        standings = standings_for(store, ["main"], families=families, movement=None)
        report = fetch_report(gather_evidence(store), standings, TODAY)
    return [g for g in report.gaps if g.account == "main"]


def test_AccountWithAnUnusedSpace_WhenAStatementIsHeld_IsNotToldToUploadOne(tmp_path):
    """Nothing held shows whether the statement's balance includes the Space, so the balance is
    used for nothing (`balance_meaning`). Another statement would be no clearer, and "no known
    balance is held" is not how it looks to somebody who uploaded one."""
    (gap,) = _balance_wanted(tmp_path, Families({"main-space": "main"}, {}, {}))
    (todo,) = gap_todos(gap)
    said = " ".join([gap.why, *gap_lines(gap), todo.why])

    assert gap.kind is GapKind.NO_BALANCE
    assert "do not show whether their balances include this account's Spaces" in todo.why
    assert "without its Spaces" in todo.why
    assert "upload" not in said.casefold() and "Fetch a statement" not in said
    assert "No known balance" not in said


def test_AccountWithNoSpace_WhenTheSameStatementIsHeld_IsAskedForNothing(tmp_path):
    assert _balance_wanted(tmp_path, None) == []


def test_AccountWithSpaces_WhenItsStatementListsEveryTransactionHeld_IsAskedForNothing(tmp_path):
    assert _asked_of_the_main_account(tmp_path, feed_of_main=False) == []


def test_AccountWithSpaces_WhenTransactionsPrecedeItsStatement_IsAskedOnlyForTheDaysBeforeIt(
    tmp_path,
):
    """The statement's first row is on 2026-09-12 and the feed's first on 2026-09-01."""
    assert _asked_of_the_main_account(tmp_path, feed_of_main=True) == [
        (GapKind.NOTHING_BEFORE, D(2026, 9, 1), D(2026, 9, 11))
    ]


def test_FirstStatement_WhenAFeedHoldsADayBeforeItsPeriod_AsksForExactlyThatEarlierStretch(
    tmp_path,
):
    """The opposite: a feed transaction the statement does not list lies before its period, so
    the statement does not test its days and the earlier days really are untested, from the
    feed's first day to the day before the period opens."""
    db = tmp_path / "store.sqlite3"
    with Store(db) as store:
        _declare(store, "unlisted-before-start")
        feed(
            store,
            "unlisted-before-start",
            [(D(2026, 7, 1), -1900, "Unlisted Before Period Zeppelin")],
            digest="before-start",
        )
        _period_statement(
            store,
            tmp_path,
            "unlisted-before-start",
            D(2026, 8, 11),
            D(2026, 9, 10),
            [(D(2026, 8, 20), "Purchase In Period Zeppelin", 2500)],
        )
    report = _report(db)
    (gap,) = [
        g
        for o in report.accounts
        if o.account == "unlisted-before-start"
        for g in o.gaps
        if g.kind is GapKind.NOTHING_BEFORE
    ]
    assert (gap.first_day, gap.last_day) == (D(2026, 7, 1), D(2026, 8, 10))


def test_FlaggedPair_WhenTheOneStatementListingBothAddsUp_RaisesNoBalanceNeededGap(tmp_path):
    db = tmp_path / "store.sqlite3"
    house = Household()
    pair = [(D(2026, 9, 5), "Pair Zeppelin", 2000), (D(2026, 9, 5), "Pair Zeppelin", 2000)]
    with Store(db) as store:
        _declare(store, "listed-pair")
        santander_statements(
            store, tmp_path, "listed-pair", [D(2026, 9, 10)], house, rows_for={D(2026, 9, 10): pair}
        )
        assert store.review_queue(), "the world must hold a flag for the test to mean anything"
    report = _report(db)
    assert _kinds(report, "listed-pair") == set()


def test_FlaggedPair_WhenTheOneStatementDoesNotAddUp_StillAsksForABalanceNearTheFlag(tmp_path):
    db = tmp_path / "store.sqlite3"
    house = Household()
    pair = [(D(2026, 9, 5), "Pair Zeppelin", 2000), (D(2026, 9, 5), "Pair Zeppelin", 2000)]
    with Store(db) as store:
        _declare(store, "unlisted-pair")
        santander_statements(
            store,
            tmp_path,
            "unlisted-pair",
            [D(2026, 9, 10)],
            house,
            rows_for={D(2026, 9, 10): pair},
        )
        # A feed row the statement does not list: it cannot add up to what the account holds.
        feed(store, "unlisted-pair", [(D(2026, 9, 7), -900, "Unlisted Zeppelin")], digest="u")
        assert store.review_queue()
    assert GapKind.FLAG_SETTLE in _kinds(_report(db), "unlisted-pair")


def test_Account_WhenItsOneStatementAddsUp_RaisesNoOneBalanceGap(tmp_path):
    world = load_household(tmp_path)
    assert GapKind.ONE_BALANCE not in {g.kind for g in world.gaps("card-single")}


def test_Account_WhenItsOneStatementCannotSay_StillAsksForAnotherBalance(tmp_path):
    """The statement lists nothing the account holds, so it adds up to nothing: one balance, and
    rows (from the feed) it does not list."""
    db = tmp_path / "store.sqlite3"
    house = Household()
    with Store(db) as store:
        _declare(store, "listed-silent")
        santander_statements(
            store, tmp_path, "listed-silent", [D(2026, 9, 10)], house, rows_for={D(2026, 9, 10): []}
        )
        feed(
            store,
            "listed-silent",
            [(D(2026, 9, 2), -1900, "Unlisted Feed Zeppelin")],
            digest="silent",
        )
    kinds = _kinds(_report(db), "listed-silent")
    assert kinds & {GapKind.ONE_BALANCE, GapKind.NOTHING_BEFORE, GapKind.NEWER_STATEMENT}
