"""The pages are worked out before somebody asks for them, after every change to the store.

THE FAULT AS MET. On the real store the first Today after a deploy took 17.7 s against an objective
of 10. A warm-up ran at start, but the deploy had just started a rebuild, so the warm-up found the
store held and did nothing; nothing ran it again. What it did work out left out the files still to
fetch, which was 11 of Today's 11.5 s on the invented large store. A scheduled pull changes the
store as well, and the first page after each one paid the same.

KNOWN ANSWERS. A sequence of what the store looks like at each check, and which checks work the
pages out:

    A A A              the first only: nothing changed since
    A B B B            the first, and the second B: a store still changing is left alone
    A B C D D          the first, and the second D: a pull's many writes cost one working out
    - - A A            the first A: a rebuild holds the store, and its end is waited for
    A - B              A, and B at once: the end of a rebuild is not a store still changing
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from obdi import cli
from obdi.cli import build_web_config
from obdi.ingest.store import Store
from section_harness import environment
from test_ledger import land, txn

HELD = "-"


class Checks:
    """The store as each check finds it, and a stop once there are no more."""

    def __init__(self, seen: str) -> None:
        self._seen = seen
        self._at = -1
        self.worked_out: list[int] = []

    def state(self) -> object | None:
        self._at += 1
        found = self._seen[self._at]
        return None if found == HELD else found

    def wait(self, _seconds: float) -> bool:
        return self._at + 1 == len(self._seen)

    def warm(self) -> None:
        self.worked_out.append(self._at)


class TestWhenThePagesAreWorkedOut:
    @pytest.mark.parametrize(
        ("seen", "worked_out"),
        [
            ("AAA", [0]),
            ("ABBB", [0, 2]),
            ("ABCDD", [0, 4]),
            ("--AA", [2]),
            ("A-B", [0, 2]),
        ],
    )
    def test_KeepWarm_AsTheStoreChanges_WorksOutOnceItIsQuiet(self, seen, worked_out):
        checks = Checks(seen)

        cli._keep_warm(checks.warm, checks.state, checks.wait)

        assert checks.worked_out == worked_out

    def test_KeepWarm_WhenWorkingOutFails_SaysSoOnceAndDoesNotRetryTheSameStore(self, capsys):
        checks = Checks("AAA")

        def failing() -> None:
            checks.warm()
            raise RuntimeError("the walk failed")

        cli._keep_warm(failing, checks.state, checks.wait)

        assert checks.worked_out == [0]
        assert capsys.readouterr().err.count("warm-up failed: the walk failed") == 1

    def test_KeepWarm_WhenTheStoreCannotBeRead_SaysSoAndLooksAgain(self, capsys):
        checks = Checks("AAA")

        def unreadable_once() -> object | None:
            found = checks.state()
            if checks._at == 0:
                raise OSError("busy")
            return found

        cli._keep_warm(checks.warm, unreadable_once, checks.wait)

        assert checks.worked_out == [1]
        assert "could not see whether the store changed: busy" in capsys.readouterr().err


@pytest.fixture
def household(tmp_path, monkeypatch):
    environment(monkeypatch, tmp_path)
    path = tmp_path / "store.sqlite3"
    day = datetime.now(UTC).date() - timedelta(days=9)
    with Store(path) as store:
        land(store, "one", txn("everyday", "truelayer", "t1", day, -1000, "SHOP"))
        store.connection.commit()
    config = build_web_config(path)
    assert config is not None
    return path, config


class TestOverARealStore:
    def test_WorkingOut_DoesNotItselfLookLikeAChange(self, household):
        """Or the pages would be worked out for ever."""
        _, config = household
        assert config.warm is not None and config.warm_state is not None
        before = config.warm_state()

        config.warm()

        assert before is not None
        assert config.warm_state() == before

    def test_State_WhenAPaymentArrives_Differs(self, household):
        path, config = household
        assert config.warm_state is not None
        before = config.warm_state()

        with Store(path) as store:
            day = datetime.now(UTC).date() - timedelta(days=2)
            land(store, "two", txn("everyday", "truelayer", "t2", day, -4000, "ANOTHER"))
            store.connection.commit()

        assert config.warm_state() != before

    def test_Today_OnceWorkedOut_WorksNothingOutAgain(self, household, capsys):
        _, config = household
        reads: tuple[Callable[[], object] | None, ...] = (
            config.account_standings, config.position_data, config.recurring_data,
            lambda: config.fetch_gaps(datetime.now(UTC).date()),
        )
        config.warm()
        assert "worked out" in capsys.readouterr().err

        for read in reads:
            assert read is not None
            read()

        assert "worked out" not in capsys.readouterr().err

    def test_Serve_WhenTheServerStops_StopsKeepingWarm(self, household, monkeypatch):
        path, config = household
        warmed = threading.Event()
        monkeypatch.setattr(
            cli, "build_web_config", lambda _path: replace(config, warm=warmed.set)
        )
        monkeypatch.setattr(cli, "serve_web", lambda *_a, **_k: warmed.wait(timeout=60))

        assert cli._serve("127.0.0.1", 0, path) == 0

        for thread in threading.enumerate():
            if thread.name == "warm-memos":
                thread.join(timeout=20)
                assert not thread.is_alive()
        assert warmed.is_set()
