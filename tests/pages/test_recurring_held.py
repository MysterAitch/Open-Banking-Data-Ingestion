"""What recurs is held between loads, and follows what the owner says about payees.

THE FAULT AS MET. The detector read the whole transaction table on every load of Recurring, and of
Position once a commitment was confirmed. This month did hold what it found, keyed on the
transactions and the commitments and not on the owner's entities, so gathering a payee's new name
under the old one left This month saying a payment had not been seen until something else changed.

KNOWN ANSWERS. An invented subscription is taken on the 1st of every month. It printed as
"FERNHOLLOW PLUS 1041" for six months and as "FERNHOLLOW EUROPE 2209" on the 1st of this month. The
first name is confirmed as a commitment. Until the two names are gathered this month's payment is
not seen; once they are, it is. A server started afresh over the same store has nothing held, so
after every change the running one must say exactly what a fresh one says.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from landing import import_file
from obdi.analysis.entities import shape_of
from obdi.cli import build_web_config
from obdi.core.page_times import local_day
from obdi.ingest.commitment_records import WindowTerms
from obdi.ingest.store import Store
from obdi.pages.web import WebConfig
from section_harness import environment, serve_config

FIRST_PRINT = "FERNHOLLOW PLUS 1041"
SECOND_PRINT = "FERNHOLLOW EUROPE 2209"
FIRST, SECOND = shape_of(FIRST_PRINT), shape_of(SECOND_PRINT)


def firsts(count: int) -> list[date]:
    """The 1st of this month and of the `count` before it, oldest first."""
    today = local_day(datetime.now(UTC))
    index = today.year * 12 + today.month - 1
    return [date(i // 12, i % 12 + 1, 1) for i in range(index - count, index + 1)]


@dataclass(frozen=True)
class World:
    db: Path
    config: WebConfig
    base: str

    def month_states(self, config: WebConfig | None = None) -> list[str]:
        wired = config or self.config
        assert wired.this_month_data is not None
        return [line.state for line in wired.this_month_data(False).lines]

    def series(self, config: WebConfig | None = None) -> list[tuple[str, int]]:
        wired = config or self.config
        assert wired.recurring_data is not None
        return [(s.shape, s.count) for s in wired.recurring_data().series]

    def fresh(self) -> WebConfig:
        started = build_web_config(self.db)
        assert started is not None
        return started

    def gather(self) -> None:
        answer = httpx.post(
            f"{self.base}/entities-merge",
            data={"name": "Fernhollow", "shape": [FIRST, SECOND]},
            timeout=60,
        )
        assert answer.status_code == 200


@pytest.fixture
def world(tmp_path, monkeypatch) -> Iterator[World]:
    days = firsts(6)
    csv = tmp_path / "export.csv"
    lines = ["Date,Counter Party,Reference,Type,Amount (GBP),Balance (GBP)"]
    lines += [f"{d:%d/%m/%Y},{FIRST_PRINT},,CARD,-9.99,0" for d in days[:-1]]
    lines.append(f"{days[-1]:%d/%m/%Y},{SECOND_PRINT},,CARD,-9.99,0")
    csv.write_text("\n".join(lines) + "\n", encoding="utf-8")
    db = tmp_path / "store.sqlite3"
    with Store(db) as store:
        import_file(store, csv, account_id="current-main")
        store.declare_commitment(
            "Fernhollow", kind="pulled", account="current-main", direction="out",
            entity_id=None, name_key=FIRST, from_day=days[0], to_day=None,
            terms=WindowTerms(999, "GBP", "monthly", 1, 0, 0, "invented for a test"),
        )
        store.connection.commit()
    environment(monkeypatch, tmp_path)
    config = build_web_config(db)
    assert config is not None
    base, stop = serve_config(config)
    yield World(db, config, base)
    stop()


class TestWhatTheOwnerSaysOfAPayeeIsFollowed:
    def test_ThisMonth_WhenThePayeesNewNameIsGathered_SeesThePaymentOnTheNextLoad(self, world):
        assert world.month_states() != ["paid"]

        world.gather()

        assert world.month_states(world.fresh()) == ["paid"]
        assert world.month_states() == ["paid"]

    def test_Recurring_WhenTwoNamesAreGathered_IsOneSeriesOnTheNextLoad(self, world):
        assert world.series() == [(FIRST, 6)]

        world.gather()

        assert world.series() == world.series(world.fresh()) == [("Fernhollow", 7)]
