"""One order that was a gift, a tool, and cleaning things, through the served pages (EC-LEDGER-10).

KNOWN ANSWERS, decided before the first run. An order of 30.00 on 2026-10-03 is split 12.50 on
Gifts (note "for Morgan"), 10.00 on House, and an amount left empty on Hobbies, which is 7.50. The
2,500.00 of pay on 10-06 is money in and is never split.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx
import pytest

from flow_world import pin
from landing import import_file, rebuild_from_raw
from obdi.analysis.categorise import apply_rules, group_members, propagation_proposals
from obdi.cli import build_web_config
from obdi.export.export_declared import export_declared
from obdi.ingest.accounts import AccountRecord, AccountRef
from obdi.ingest.split_records import SplitPart, SplitRefused
from obdi.ingest.store import Store
from obdi.read.ledger import row_anchor
from section_harness import environment, serve_config
from this_month_world import write_export

ACCOUNT = "current-main"
SHOP = "Riverbend Marketplace"
PAY = "Brindlewick Payroll"
PARTS = {
    "amount0": "12.50",
    "category0": "Gifts",
    "note0": "for Morgan",
    "amount1": "10.00",
    "category1": "House",
    "category2": "Hobbies",
}
KEPT = (
    SplitPart(1250, "Gifts", "for Morgan"),
    SplitPart(1000, "House"),
    SplitPart(750, "Hobbies"),
)
VALUES = ("12.50", "10.00", "7.50", "Gifts", "House", "Hobbies", "Morgan")


def text_of(html: str) -> str:
    body = re.sub(r"<style>.*?</style>", "", html, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body)).strip()


@dataclass
class World:
    base: str
    db: Path
    order: str
    pay: str

    def save(self, **changed: str) -> httpx.Response:
        return self.post("/split-save", anchor=self.order, **(PARTS | changed))

    def post(self, path: str, **data: str) -> httpx.Response:
        return httpx.post(f"{self.base}{path}", data=data, timeout=60)

    def get(self, path: str, **params: str) -> httpx.Response:
        return httpx.get(f"{self.base}{path}", params=params, timeout=60)

    def kept(self) -> list[tuple[SplitPart, ...]]:
        with Store(self.db) as store:
            return [split.parts for split in store.splits().values()]

    def split_when_it_came_to(self, minor: int) -> None:
        """The order was split at `minor` and has since settled at its 30.00."""
        with Store(self.db) as store:
            row = next(
                t for t in store.all_transactions() if row_anchor(t.entity_id) == self.order
            )
            parts = [SplitPart(minor - 1000, "Gifts"), SplitPart(1000, "House")]
            store.declare_split(row.entity_id, row.value_date, minor, parts)


@contextmanager
def _served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    pin(monkeypatch, date(2026, 10, 20))
    db = tmp_path / "store.sqlite3"
    with Store(db) as store:
        store.declare_account(
            AccountRecord(ref=AccountRef(ACCOUNT), kind="current", label="Everyday")
        )
        write_export(
            tmp_path / "a.csv",
            [
                (date(2026, 9, 3), SHOP, "-30.00"),
                (date(2026, 10, 3), SHOP, "-30.00"),
                (date(2026, 10, 6), PAY, "2500.00"),
            ],
        )
        import_file(store, tmp_path / "a.csv", account_id=ACCOUNT)
        held = {(t.description, t.value_date.month): t for t in store.all_transactions()}
    environment(monkeypatch, tmp_path)
    config = build_web_config(db)
    assert config is not None
    base, stop = serve_config(config)
    try:
        yield World(
            base, db, row_anchor(held[SHOP, 10].entity_id), row_anchor(held[PAY, 10].entity_id)
        )
    finally:
        stop()


@pytest.fixture
def world(tmp_path, monkeypatch):
    with _served(tmp_path, monkeypatch) as served:
        yield served


class TestSplittingAnOrder:
    def test_Save_WithOneAmountLeftEmpty_GivesItTheRestAndSaysNoValue(self, world):
        answer = world.save()

        assert answer.status_code == 200
        assert "Split into 3 parts." in text_of(answer.text)
        assert world.kept() == [KEPT]
        for value in VALUES:
            assert value not in text_of(answer.text)

    def test_Ledger_OfASplitPayment_ListsThePartsOnlyWhereValuesAreShown(self, world):
        world.save()
        shown = text_of(world.post("/ledger", ref=ACCOUNT, month="2026-10").text)
        masked = text_of(world.get("/ledger", ref=ACCOUNT, month="2026-10").text)

        assert "£12.50 Gifts for Morgan £10.00 House £7.50 Hobbies" in shown
        assert "no longer add up" not in shown
        assert "Split £••• Xxxxx" in masked
        for value in VALUES:
            assert value not in masked

    def test_Ledger_OfASplitPaymentWithItsOwnCategory_SaysThePartsAndNotTheCategory(self, world):
        with Store(world.db) as store:
            for row in store.all_transactions():
                store.annotate(row.entity_id, "category", "Shopping", provenance="human")
        world.save()
        split = text_of(world.post("/ledger", ref=ACCOUNT, month="2026-10").text)
        world.post("/split-remove", anchor=world.order)
        joined = text_of(world.post("/ledger", ref=ACCOUNT, month="2026-10").text)

        # The pay keeps its own, so one of the two rows says it while the order is split.
        assert split.count("category: Shopping") == 1
        assert joined.count("category: Shopping") == 2
        assert world.kept() == []

    def test_SplitPage_Masked_ShowsNoValueAndOffersNoFormThatWouldReplaceUnseenParts(self, world):
        empty = world.get("/split", r=world.order).text
        world.save()
        held = world.get("/split", r=world.order).text

        assert 'action="/split-save"' in empty
        assert 'action="/split-save"' not in held
        assert "It is split into 3 parts." in text_of(held)
        for value in (*VALUES, "30.00", SHOP):
            assert value not in text_of(empty) + held.split("</style>")[-1]

    def test_SplitPage_WithValuesAskedFor_HoldsThePartsAndIsNotKept(self, world):
        world.save()
        page = world.post("/split", r=world.order)

        assert page.headers["cache-control"].startswith("no-store")
        assert 'name="amount2" value="7.50"' in page.text
        assert 'name="note0" value="for Morgan"' in page.text

    @pytest.mark.parametrize(("parts", "in_view"), [(0, 3), (2, 3), (4, 4), (6, 6)])
    def test_SplitPage_FoldsOnlyTheEmptyPartsBeyondTheThird(self, world, parts, in_view):
        if parts:
            typed = {f"category{n}": "House" for n in range(parts)}
            typed |= {f"amount{n}": "1.00" for n in range(1, parts)}
            assert world.post("/split-save", anchor=world.order, **typed).status_code == 200
        page = world.post("/split", r=world.order).text
        in_sight = page.split("<summary>More parts</summary>")[0]

        assert in_sight.count("<legend>Part") == in_view
        assert page.count("<legend>Part") == 6

    def test_Ledger_OfASplitPayment_OffersToChangeItAndToMarkItOwedButNotToSplitItTwice(
        self, world
    ):
        before = text_of(world.get("/ledger", ref=ACCOUNT, month="2026-10").text)
        world.save()
        after = text_of(world.get("/ledger", ref=ACCOUNT, month="2026-10").text)

        offer = "Owed, split, label"
        assert before.count(offer) == after.count(offer) + 1

    def test_SavingAgain_WithTwoParts_ReplacesTheThree(self, world):
        world.save()
        world.post(
            "/split-save", anchor=world.order, amount0="29.99", category0="Gifts", category1="House"
        )

        assert world.kept() == [(SplitPart(2999, "Gifts"), SplitPart(1, "House"))]

    def test_Ledger_OffersTheLinkOnMoneyOutAndNotOnPay(self, world):
        page = world.get("/ledger", ref=ACCOUNT, month="2026-10").text

        assert f"/owed?r={world.order}" in page
        assert f"r={world.pay}" not in page
        assert f"/split?r={world.order}" in world.get("/owed", r=world.order).text


class TestWhatIsRefused:
    @pytest.mark.parametrize(
        ("changed", "said"),
        [
            ({"amount2": "7.49"}, "do not add up"),
            ({"amount2": "7.51"}, "do not add up"),
            ({"amount0": "20.00"}, "leave nothing"),
            ({"amount1": ""}, "Only one part"),
            ({"amount1": "0"}, "more than nothing"),
            ({"amount1": "-1.00"}, "more than nothing"),
            ({"category1": " "}, "needs a category"),
            ({"amount1": "ten"}, "cannot parse"),
            ({"anchor": "0123456789ab"}, "not held now"),
        ],
    )
    def test_Save_OfPartsThatAreNotASplit_IsRefusedAndNothingIsKept(self, world, changed, said):
        data = {"anchor": world.order} | PARTS | changed
        answer = world.post("/split-save", **data)

        assert answer.status_code == 400
        assert said in text_of(answer.text)
        assert world.kept() == []

    def test_Save_OfOnePart_IsRefusedAsACategory(self, world):
        answer = world.post(
            "/split-save", anchor=world.order, amount0="30.00", category0="Gifts"
        )

        assert answer.status_code == 400
        assert "at least two parts" in text_of(answer.text)

    def test_Save_OnMoneyIn_IsRefused(self, world):
        answer = world.post("/split-save", **({"anchor": world.pay} | PARTS))

        assert answer.status_code == 400
        assert world.kept() == []

    def test_Remove_WhereThereIsNoSplit_IsRefused(self, world):
        assert world.post("/split-remove", anchor=world.order).status_code == 400

    def test_Store_GivenPartsThatDoNotAddUp_RefusesThemWhateverThePageChecked(self, world):
        parts = [SplitPart(50, "A"), SplitPart(49, "B")]
        with Store(world.db) as store, pytest.raises(SplitRefused):
            store.declare_split("x", date(2026, 10, 3), 100, parts)


class TestAPaymentThatChangesAfterwards:
    def test_Pages_WhenTheAmountIsNoLongerWhatWasSplit_SayThePartsDoNotAddUp(self, world):
        world.split_when_it_came_to(3100)

        ledger = text_of(world.get("/ledger", ref=ACCOUNT, month="2026-10").text)
        review = world.get("/review").text
        page = text_of(world.get("/split", r=world.order).text)

        assert "no longer add up" in ledger and "no longer add up" in page
        assert "1 split payment changed amount afterwards" in text_of(review)
        assert f"/split?r={world.order}" in review
        assert world.kept() == [(SplitPart(2100, "Gifts"), SplitPart(1000, "House"))]

    def test_Review_WhenEverySplitAddsUp_SaysNothingOfThem(self, world):
        world.save()

        assert "split payment" not in text_of(world.get("/review").text)


class TestASplitIsAnAnswer:
    def test_Categorise_LeavesASplitPaymentOutOfItsGroupItsRulesAndItsExamples(self, world):
        world.save()
        with Store(world.db) as store:
            rows = {row_anchor(t.entity_id): t.entity_id for t in store.all_transactions()}
            split = rows[world.order]
            store.annotate(split, "category", "Shopping", provenance="human")
            members = group_members(store, SHOP)
            proposed = propagation_proposals(store).proposals
            store.forget_annotation(split, "category", up_to_provenance="human")
            swept = apply_rules(
                store, {"category_rules": [{"match": SHOP, "category": "Shopping"}]}
            )
            filed = store.annotations("category")

        assert split not in members and len(members) == 1
        assert proposed == []
        assert split not in filed and len(filed) == 1
        assert swept.protected == 1
        assert swept.now_categorised == 2

    def test_Split_AfterARebuildAndARename_IsStillOnItsPayment(self, world):
        world.save()
        with Store(world.db) as store:
            rebuild_from_raw(store)
            store.rebind_account(ACCOUNT, "current-renamed")
            rebuild_from_raw(store)
            (ref,) = store.splits()
            row = next(t for t in store.all_transactions() if t.entity_id == ref)

        assert (row.account_id, row.value_date) == ("current-renamed", date(2026, 10, 3))

    def test_Export_OfWhatWasDecidedByHand_CarriesThePartsByTheIdentityThatSurvives(
        self, world, tmp_path
    ):
        world.save()
        with Store(world.db) as store:
            export_declared(store, tmp_path / "out")
        (kept,) = json.loads((tmp_path / "out" / "splits.json").read_text(encoding="utf-8"))

        assert kept["content_key"] and kept["orphaned"] is False
        assert [p["amount_minor"] for p in kept["parts"]] == [1250, 1000, 750]


def test_StoreFromTheReleaseBefore_WhenOpened_CanHoldASplit(tmp_path):
    """A store already stamped with a version does no work when opened unless the version moves."""
    path = tmp_path / "older.sqlite3"
    Store(path).close()
    connection = sqlite3.connect(path)
    connection.execute("DROP TABLE splits")
    connection.execute("UPDATE obdi_meta SET value = '34' WHERE key = 'schema_version'")
    connection.commit()
    connection.close()

    with Store(path) as store:
        store.declare_split("x", date(2026, 10, 3), 3000, KEPT)
        assert store.splits()["x"].parts == KEPT
