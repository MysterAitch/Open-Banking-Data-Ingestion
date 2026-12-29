"""Today opened after a minute's rest costs no more than one opened at once.

THE FAULT AS MET. Today and Position took five seconds on the owner's store whenever nobody had
opened either for a minute, which is most of the times anybody opens them. What they share is put
together again after a minute (`overview.OVERVIEW_CACHE_SECONDS`), because some of it is judged by
the clock, and every transaction in the store was read again with it though none had changed.

The other speed tests hold that minute still (`large_store_pages.serving`), so none of them could
see this. Here it passes.
"""

from __future__ import annotations

from collections import Counter
from datetime import date

import pytest

from large_store_corpus import MAIN, cached_large_store
from large_store_pages import copy_of, serving
from obdi.ingest.pipeline import reconcile_batch
from obdi.ingest.store import Store
from obdi.verify import standing_data
from test_ledger import txn

#: Measured below 0.3 s on the build host, where it was 1.3-1.6 s.
SECONDS = 1.0
#: The quickest of this many is held to the limit: other work on the machine slows a load now and
#: then (1.8 s once, beside a release's other tests, where alone it passed), and slow code slows
#: every one.
LOADS = 3
AGED = 61.0

#: The readings of many rows that none of these pages may make again while no row has changed.
WHOLE_STORE = ("transactions_by_sighting", "all_transactions", "transactions_for_account")


@pytest.fixture
def read(monkeypatch) -> Counter[str]:
    """How many times each whole-store reading was made, starting from a process that holds none:
    a test before this one in the same process would otherwise have paid for it."""
    monkeypatch.setattr(standing_data, "_READINGS", {})
    made: Counter[str] = Counter()

    def counted(name):
        real = getattr(Store, name)

        def reading(self, *args, **kwargs):
            made[name] += 1
            return real(self, *args, **kwargs)

        return reading

    for name in WHOLE_STORE:
        monkeypatch.setattr(Store, name, counted(name))
    return made


@pytest.mark.parametrize("page", ["/", "/position", "/coverage"])
def test_Page_OpenedAfterAMinuteWithNothingChanged_ReadsNoRowAgainAndIsQuick(page, tmp_path, read):
    now = [0.0]
    with serving(cached_large_store(), tmp_path, clock=lambda: now[0]) as pages:
        first = pages.get(page)
        read.clear()
        later = []
        for _ in range(LOADS):
            now[0] += AGED
            later.append(pages.get(page))

    assert {first.status, *(served.status for served in later)} == {200}
    assert read == Counter()
    assert min(served.seconds for served in later) < SECONDS, [s.seconds for s in later]


@pytest.mark.parametrize("page", ["/", "/position", "/coverage"])
def test_Page_OpenedFirstAfterTheServerWarmedUp_ReadsNoRowAgainAndIsQuick(page, tmp_path, read):
    """The warm-up runs after each change to the store (`cli._keep_warm`), so this is the first
    page opened after a pull."""
    with serving(cached_large_store(), tmp_path) as pages:
        read.clear()
        first = pages.get(page)

    assert first.status == 200
    assert read == Counter()
    assert first.seconds < SECONDS, first.seconds


def test_Page_OpenedAfterTheStoreChanged_ReadsTheRowsAgain(tmp_path, read):
    """The control: the count above can count. Several readings share this one, so how many is not
    said; that a finding follows a new row is `test_alert_wiring`'s to say."""
    large = copy_of(cached_large_store(), tmp_path / "copy")
    with serving(large, tmp_path) as pages:
        pages.get("/")
        with Store(large.path) as store:
            late = txn(MAIN, "starling", "late-3", date(2026, 9, 29), -777, "LATE ARRIVAL")
            reconcile_batch(store, [late], digest="late")
        read.clear()
        pages.get("/")

    assert read["transactions_by_sighting"] > 0
