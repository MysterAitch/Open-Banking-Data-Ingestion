"""Sending categories and splits to Actual, from the press to the request it queues.

KNOWN ANSWERS, decided before the first run. The household of `test_transfer_pairs_payload` holds
a main account (an income, a transfer to a pot, one spend) and the pot (the arriving leg, one
spend). The main spend is categorised Food; the pot's spend is split into two parts:

    the request holds one row for each account, the pot's with parts in the row's own sign;
    the income and both legs of the transfer are not in it;
    with nothing categorised, both accounts are listed with no rows, so obdi's old ones clear;
    the first press asks for a count (no ceiling); the second carries the count as its ceiling,
    read from the newest result and never from the form;
    a press with no count to stand on, or after the changes were made, queues nothing.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest

from obdi.cli import queue_actual_categories
from obdi.core.namespaces import result_kind
from obdi.export.actual_push import (
    NothingQueued,
    build_categories_envelope,
    build_envelope,
    queued_requests,
)
from obdi.ingest.split_records import SplitPart
from obdi.ingest.store import Store
from obdi.pages.web import _result_row
from obdi.pages.web_actual_categories import categories_result_row, confirmable
from test_prune_clear import page_of, serve  # noqa: F401
from test_transfer_pairs_payload import BOUND_BOTH, MAIN, POT, _household, _imported_id


def result(*, only_counted: bool = True, at: str = "2026-10-01T13:00:00Z", **counts: int):
    return {
        "kind": "categories",
        "ok": True,
        "finished_at": at,
        "only_counted": only_counted,
        "counts": counts,
    }


class Asked:
    def __init__(self) -> None:
        self.ceilings: list[int | None] = []

    def __call__(self, confirmed: int | None) -> str:
        self.ceilings.append(confirmed)
        return "queued categories-x.json"


def spend_of(store: Store, account: str):
    (row,) = [
        t
        for t in store.all_transactions()
        if t.account_id == account and t.amount_minor < 0 and not t.is_internal_transfer
    ]
    return row


@pytest.fixture
def household(tmp_path):
    with Store(tmp_path / "s.sqlite3") as store:
        _household(store)
        yield store


class TestWhatIsSent:
    def test_Request_HoldsTheCategorisedAndTheSplitRowsAndNoOther(self, household):
        main, pot = spend_of(household, MAIN), spend_of(household, POT)
        household.annotate(main.entity_id, "category", "Food", provenance="human")
        household.annotate(pot.entity_id, "category", "Superseded", provenance="human")
        whole = -pot.amount_minor
        household.declare_split(
            pot.entity_id,
            pot.value_date,
            whole,
            [SplitPart(whole - 100, "House", "paint"), SplitPart(100, "Gifts")],
        )

        sent = build_categories_envelope(household, BOUND_BOTH, confirmed=None)

        assert sent["version"] == 4
        assert sent["kind"] == "categories"
        assert sent["confirmed"] is None
        assert sent["categories"] == {
            "act-main": [
                {
                    "imported_id": _imported_id(household, MAIN, main.amount_minor),
                    "category": "Food",
                }
            ],
            "act-pot": [
                {
                    "imported_id": _imported_id(household, POT, pot.amount_minor),
                    "parts": [
                        {"amount": -(whole - 100), "category": "House", "note": "paint"},
                        {"amount": -100, "category": "Gifts", "note": ""},
                    ],
                }
            ],
        }

    def test_Request_IsTheOneTheAppliersOwnTestsCarryOut(self, household):
        """`applier/categories.watcher.engine.test.mjs` runs this file through Actual's engine."""
        main, pot = spend_of(household, MAIN), spend_of(household, POT)
        household.annotate(main.entity_id, "category", "Food", provenance="human")
        household.declare_split(
            pot.entity_id,
            pot.value_date,
            120000,
            [SplitPart(119900, "House", "paint"), SplitPart(100, "Gifts")],
        )
        shared = Path(__file__).parents[2] / "applier" / "categories.request.json"

        built = build_categories_envelope(household, BOUND_BOTH, confirmed=2)

        assert built == json.loads(shared.read_text(encoding="utf-8"))

    def test_Request_WhenNothingIsCategorised_StillNamesEveryAccount(self, household):
        sent = build_categories_envelope(household, BOUND_BOTH, confirmed=None)

        assert sent["categories"] == {"act-main": [], "act-pot": []}

    @pytest.mark.parametrize("setter", ["human", "rule:sweep", "model:propagation"])
    def test_Request_SendsACategoryWhoeverOrWhateverSetIt_AsThePagesShowIt(
        self, household, setter
    ):
        spend = spend_of(household, MAIN)
        household.annotate(spend.entity_id, "category", "Food", provenance=setter)

        sent = build_categories_envelope(household, BOUND_BOTH, confirmed=None)

        assert [row["category"] for row in sent["categories"]["act-main"]] == ["Food"]

    def test_Request_WhenACategorisedPaymentIsProvedATransfer_DoesNotNameIt(self, household):
        (leg,) = [
            t
            for t in household.all_transactions()
            if t.account_id == MAIN and t.transfer_confirmed
        ]
        household.annotate(leg.entity_id, "category", "Savings", provenance="human")

        sent = build_categories_envelope(household, BOUND_BOTH, confirmed=None)

        assert sent["categories"] == {"act-main": [], "act-pot": []}

    def test_ScheduledPush_WhenARowIsCategorised_CarriesNoCategory(self, household):
        spend = spend_of(household, MAIN)
        household.annotate(spend.entity_id, "category", "Zebra", provenance="human")

        assert "Zebra" not in json.dumps(build_envelope(household, BOUND_BOTH, {}))


class TestTheQueue:
    @pytest.fixture
    def db(self, tmp_path, monkeypatch) -> Path:
        path = tmp_path / "accounts.json"
        path.write_text(
            json.dumps(
                {
                    "bindings": [],
                    "actual": [{"canonical_id": MAIN, "actual_account_id": "act-main"}],
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("ACTUAL_SYNC_ID", "sync-1")
        monkeypatch.setenv("OBDI_ACCOUNT_MAP", str(path))
        monkeypatch.setenv("OBDI_ACTUAL_DIR", str(tmp_path / "actual"))
        db = tmp_path / "s.sqlite3"
        with Store(db) as store:
            _household(store)
        return db

    def test_Queue_WhenPressedTwice_QueuesOneCountAndSaysTheOtherIsWaiting(self, db, tmp_path):
        first = queue_actual_categories(db, None)
        second = queue_actual_categories(db, None)

        assert "nothing in it changes" in first
        assert isinstance(second, NothingQueued)
        (waiting,) = queued_requests(tmp_path / "actual")
        assert waiting["kind"] == "categories"

    def test_Queue_WhenActualIsNotConfigured_QueuesNothing(self, db, tmp_path, monkeypatch):
        monkeypatch.delenv("ACTUAL_SYNC_ID")

        assert isinstance(queue_actual_categories(db, 5), NothingQueued)
        assert not queued_requests(tmp_path / "actual")


class TestThePresses:
    def press(self, base: str, **fields: str) -> httpx.Response:
        return httpx.post(f"{base}/categories-actual", data=fields, timeout=20)

    def test_Page_WhenNothingWasCounted_OffersOnlyTheCount(self, serve):  # noqa: F811
        page = page_of(serve([], categories_actual=Asked()))

        assert "Count what would change" in page
        assert not re.search(r"Change [\d,]+ transactions? in Actual", page)

    def test_Page_WhenSomeWouldChange_SaysHowManyAndWhoseAndOffersToChangeThem(
        self, serve  # noqa: F811
    ):
        counted = result(would_change=1204, replacing_yours=3, clearing=2, transfer=40)

        page = page_of(serve([counted], categories_actual=Asked()))

        assert "Change 1,204 transactions in Actual" in page
        assert "3 would lose a category you set in Actual" in page
        assert "2 would lose one obdi sent before and no longer has" in page
        assert "40 transactions are a side of a transfer" in page

    def test_Page_WhenNotWired_OffersNothing(self, serve):  # noqa: F811
        assert "/categories-actual" not in page_of(serve([]))

    def test_Count_AsksWithNoCeiling(self, serve):  # noqa: F811
        asked = Asked()

        answer = self.press(serve([], categories_actual=asked), step="count")

        assert answer.status_code == 200
        assert asked.ceilings == [None]

    def test_Send_TakesItsCeilingFromTheNewestCountAndNotFromTheForm(self, serve):  # noqa: F811
        asked = Asked()
        base = serve([result(would_change=7)], categories_actual=asked)

        answer = self.press(base, step="send", confirm="yes", confirmed="9999")

        assert answer.status_code == 200
        assert asked.ceilings == [7]

    @pytest.mark.parametrize(
        ("results", "fields"),
        [
            pytest.param([], {"step": "send", "confirm": "yes"}, id="nothing-counted"),
            pytest.param([result(would_change=7)], {"step": "send"}, id="box-not-ticked"),
            pytest.param(
                [result(would_change=0)], {"step": "send", "confirm": "yes"}, id="none-to-change"
            ),
            pytest.param(
                [
                    result(would_change=7),
                    result(
                        only_counted=False, at="2026-10-01T14:00:00Z", would_change=7, changed=7
                    ),
                ],
                {"step": "send", "confirm": "yes"},
                id="already-sent",
            ),
            pytest.param([result(would_change=7)], {"confirm": "yes"}, id="no-step"),
        ],
    )
    def test_Send_WhenThereIsNoCountToStandOn_QueuesNothing(
        self, serve, results, fields  # noqa: F811
    ):
        asked = Asked()

        answer = self.press(serve(results, categories_actual=asked), **fields)

        assert answer.status_code == 400
        assert asked.ceilings == []


class TestWhatAResultSays:
    def test_Row_WhenSomeDidNotReadBack_SaysItWasPartlySent(self):
        row = categories_result_row(
            result(only_counted=False, would_change=9, changed=7, failed=2)
        )

        assert "partly sent" in row
        assert "7 transactions changed and 2 did not read back as asked" in row

    def test_Row_WhenMoreWouldChangeThanConfirmed_SaysItStopped(self):
        stopped = {
            **result(only_counted=False, would_change=9),
            "stopped": "9 would change and 7 were confirmed; nothing was changed",
        }

        assert "9 would change and 7 were confirmed" in categories_result_row(stopped)
        assert confirmable([stopped]) == 0

    def test_Page_WhenTheRequestCrashed_SaysWhyAndDoesNotCallItAFailedPush(
        self, serve  # noqa: F811
    ):
        """A crashed request is answered with its name and no kind (applier/watcher.mjs)."""
        crashed = {
            "ok": False,
            "request": "categories-20261001T130000000000Z.json",
            "finished_at": "2026-10-01T13:00:00Z",
            "error": "unsupported envelope version 4",
        }

        page = page_of(serve([crashed], categories_actual=Asked()))

        assert "categories: unsupported envelope version 4" in page
        assert "The last push failed" not in page
        assert confirmable([crashed]) == 0

    @pytest.mark.parametrize(
        ("request_name", "kind"),
        [
            ("audit-1.json", "audit"),
            ("empty-1.json", "empty"),
            ("push-1.json", "push"),
            ("surprise-1.json", "push"),
            (None, "push"),
        ],
    )
    def test_CrashedResult_IsOfTheKindItsRequestWasNamedFor(self, request_name, kind):
        assert result_kind({"ok": False, "request": request_name}) == kind

    def test_PushRow_WhenAPairWasSkippedForASplit_SaysWhatToDo(self):
        pushed = {
            "ok": True,
            "finished_at": "2026-10-01T13:00:00Z",
            "transfers": {
                "pairs": 1,
                "skipped": {"split": 1},
                "skipped_pairs": [
                    {
                        "debit_account": "main",
                        "credit_account": "pot",
                        "date": "2026-07-05",
                        "reason": "split",
                    }
                ],
            },
        }

        assert "send categories to Actual to clear a split obdi sent" in _result_row(pushed)

    def test_Row_WhenNoCountsCame_IsNotReadAsSuccess(self):
        assert "not understood" in categories_result_row({**result(), "counts": None})
