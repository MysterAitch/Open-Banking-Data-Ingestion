"""Connections says how far back each account reaches without building every transaction.

THE FAULT AS MET. On the owner's store the page took 1.3 seconds on every load, the slowest of the
everyday pages. Nine tenths of it was one date for each account - the earliest its aggregator gave -
found by building every sighting of every transaction held.

KNOWN ANSWERS, decided before the first run, for the aggregator in one account (days of March 2026):
    dated the 9th by the aggregator, though the row itself says the 2nd     the 9th
    a sighting that kept no day, on a row of the 5th                        the 5th, the row's own
    a row with no sighting at all, of the 4th, written by the aggregator    the 4th, the earliest
    folded, of the 1st                                                      not counted
    a sighting copied onto a Space's row from a folded one, of the 1st      not counted
    another source's, of the 1st                                            not counted
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from large_store_corpus import cached_large_store
from large_store_pages import serving
from obdi.core.models import SourceTier, Transaction, TransactionStatus
from obdi.ingest.store import FOLDED_SIGHTING_PREFIX, Store

#: Measured 0.1-0.4 s on the laptop and the build host; it was 1.8-2.2 s.
SECONDS = 1.2


def day(number: int) -> date:
    return date(2026, 3, number)


def held(store: Store, name: str, on: int, *, source: str = "truelayer", account: str = "main",
         sighted: str | None = None, copied: bool = False,
         status: TransactionStatus = TransactionStatus.BOOKED) -> None:  # fmt: skip
    """A stored row, and one sighting of it on the day `sighted` ("" for none kept) unless None."""
    row = Transaction(
        account_id=account, amount_minor=-100, value_date=day(on), booking_date=day(on),
        description=name, source=source, source_id=name, tier=SourceTier.AUTHORITATIVE,
        entity_id=name, status=status,
    )  # fmt: skip
    store.upsert_transaction(row, match_tier="new")
    if sighted is not None:
        store.record_source(
            replace(
                row,
                source_id=FOLDED_SIGHTING_PREFIX + name if copied else name,
                value_date=date.fromisoformat(sighted) if sighted else row.value_date,
            )
        )
    if sighted == "":
        store.connection.execute(
            "UPDATE transaction_sources SET observed_date = '' WHERE entity_id = ?", (name,)
        )
    store.connection.commit()


def slowly(store: Store, source: str) -> dict[str, date]:
    """The same question asked of every sighting, which is what the page used to do."""
    found: dict[str, date] = {}
    for row in store.transactions_by_sighting():
        if row.source == source:
            found[row.account_id] = min(found.get(row.account_id, row.value_date), row.value_date)
    return found


@pytest.fixture
def store(tmp_path):
    with Store(tmp_path / "store.sqlite3") as opened:
        yield opened


def test_Earliest_OfASightingWithItsOwnDay_IsThatDayAndNotTheRows(store):
    held(store, "a", 2, sighted="2026-03-09")

    assert store.earliest_sighted("truelayer") == {"main": day(9)}


def test_Earliest_AcrossEveryShapeOfSighting_IsWhatTheWholeReadingSays(store):
    held(store, "own-day", 2, sighted="2026-03-09")
    held(store, "no-day", 5, sighted="")
    held(store, "no-sighting", 4)
    held(store, "folded", 1, sighted="2026-03-01", status=TransactionStatus.FOLDED)
    held(store, "copied", 1, source="starling", sighted="2026-03-01", copied=True, account="space")
    held(store, "other", 1, source="starling", sighted="2026-03-01")

    assert store.earliest_sighted("truelayer") == {"main": day(4)}
    for source in ("truelayer", "starling"):
        assert store.earliest_sighted(source) == slowly(store, source)


def test_Earliest_OverTheLargeStore_IsWhatTheWholeReadingSays():
    with Store(cached_large_store().path) as large:
        for source in ("truelayer", "starling"):
            assert large.earliest_sighted(source) == slowly(large, source) != {}


def test_Connections_OverTheLargeStore_BuildsNoTransactionAndIsQuick(tmp_path, monkeypatch):
    with serving(cached_large_store(), tmp_path) as pages:
        pages.get("/connections")

        # Counted, not refused: a part of the page that raises is left out of it without a word.
        built: list[str] = []
        real = Store.all_transactions

        def counted(self: Store) -> list[Transaction]:
            built.append("all")
            return real(self)

        monkeypatch.setattr(Store, "all_transactions", counted)
        again = pages.get("/connections")

    assert again.status == 200 and built == []
    assert again.seconds < SECONDS
