"""A payment labelled beside its category, through the served pages (FR-RECUR-12).

KNOWN ANSWERS, decided before the first run. Three payments to one shop: 30.00 on 2026-09-03, 20.00
on 2026-10-03, and 5.00 on 2025-12-30; and 2,500.00 of pay on 10-06, which is money in and is never
labelled. Today is 2026-10-20.

    September's is labelled "Holiday, Repairs" and October's "holiday"
        -> Holiday this year 50.00, Repairs this year 30.00, and nothing said to be owed
    last December's labelled Holiday too -> not in this year's
    8.00 of September's is then owed back, under no label of its own
        -> Holiday 50.00 and Repairs 30.00, of which 0.00 reimbursed and 8.00 owed, each
    the same 8.00 owed under the label "holiday" -> counted once for Holiday, not twice
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx
import pytest

from flow_world import pin
from landing import import_file, rebuild_from_raw
from obdi.cli import build_web_config
from obdi.export.export_declared import export_declared
from obdi.ingest.accounts import AccountRecord, AccountRef
from obdi.ingest.label_records import LABEL_LENGTH, MOST_LABELS, LabelRefused, sound_labels
from obdi.ingest.store import Store
from obdi.read.ledger import row_anchor
from section_harness import environment, serve_config
from this_month_world import write_export

ACCOUNT = "current-main"
SHOP = "Riverbend Marketplace"
PAY = "Brindlewick Payroll"


def text_of(html: str) -> str:
    body = re.sub(r"<style>.*?</style>", "", html, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body)).strip()


@dataclass
class World:
    base: str
    db: Path
    #: The anchor of each payment, by its month.
    rows: dict[str, str]

    def post(self, path: str, **data: str) -> httpx.Response:
        return httpx.post(f"{self.base}{path}", data=data, timeout=60)

    def get(self, path: str, **params: str) -> httpx.Response:
        return httpx.get(f"{self.base}{path}", params=params, timeout=60)

    def label(self, month: str, labels: str) -> httpx.Response:
        return self.post("/label-save", anchor=self.rows[month], labels=labels)

    def kept(self) -> list[tuple[str, ...]]:
        with Store(self.db) as store:
            return [labels for _day, labels in store.payment_labels().values()]

    def owe(self, month: str, amount: str, label: str = "") -> None:
        answer = self.post(
            "/receivable-declare",
            anchor=self.rows[month],
            debtor="A friend",
            amount=amount,
            label=label,
        )
        assert answer.status_code == 200

    def year(self) -> str:
        """The labels' lines on This month, with values shown."""
        page = text_of(self.post("/this-month").text)
        return page.partition("Labels this year")[2]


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
                (date(2025, 12, 30), SHOP, "-5.00"),
                (date(2026, 9, 3), SHOP, "-30.00"),
                (date(2026, 10, 3), SHOP, "-20.00"),
                (date(2026, 10, 6), PAY, "2500.00"),
            ],
        )
        import_file(store, tmp_path / "a.csv", account_id=ACCOUNT)
        rows = {
            "pay" if t.amount_minor > 0 else f"{t.value_date:%Y-%m}": row_anchor(t.entity_id)
            for t in store.all_transactions()
        }
    environment(monkeypatch, tmp_path)
    config = build_web_config(db)
    assert config is not None
    base, stop = serve_config(config)
    try:
        yield World(base, db, rows)
    finally:
        stop()


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    with _served(tmp_path, monkeypatch) as served:
        yield served


class TestLabellingAPayment:
    def test_Label_WhenSeveralAreTyped_KeepsEachOnceAndTheRowSaysThem(self, world):
        answer = world.label("2026-09", " Holiday,  Repairs , holiday,")

        assert answer.status_code == 200
        assert "carries 2 labels" in text_of(answer.text)
        assert "Holiday" not in answer.text
        assert world.kept() == [("Holiday", "Repairs")]
        assert "Holiday, Repairs" in text_of(
            world.post("/ledger", ref=ACCOUNT, month="2026-09").text
        )
        assert "Holiday" not in world.get("/ledger", ref=ACCOUNT, month="2026-09").text

    def test_Label_WhenTypedAgain_ReplacesThem_AndAnEmptyBoxTakesThemAway(self, world):
        world.label("2026-09", "Holiday, Repairs")
        world.label("2026-09", "Garden")
        assert world.kept() == [("Garden",)]

        answer = world.label("2026-09", "  ")

        assert "No labels now" in text_of(answer.text)
        assert world.kept() == []

    def test_Label_WhenTheStoreIsRebuiltFromRaw_IsKept(self, world):
        world.label("2026-09", "Holiday")

        with Store(world.db) as store:
            rebuild_from_raw(store)
            held = {t.entity_id for t in store.all_transactions()}
            assert set(store.payment_labels()) <= held

        assert world.kept() == [("Holiday",)]

    def test_Label_OnMoneyIn_IsRefusedWithNothingKept(self, world):
        answer = world.label("pay", "Holiday")

        assert answer.status_code == 400
        assert "Only a payment that has left an account" in answer.text
        assert world.kept() == []

    def test_Label_OnAPaymentNotHeld_IsRefused(self, world):
        answer = world.post("/label-save", anchor="nothing", labels="Holiday")

        assert answer.status_code == 400
        assert world.kept() == []

    @pytest.mark.parametrize(
        "typed",
        [
            pytest.param(["x" * (LABEL_LENGTH + 1)], id="too-long"),
            pytest.param([str(n) for n in range(MOST_LABELS + 1)], id="too-many"),
        ],
    )
    def test_Labels_WhenTooLongOrTooMany_AreRefusedWithoutBeingQuoted(self, typed):
        with pytest.raises(LabelRefused) as refusal:
            sound_labels(typed)

        assert typed[0] * 3 not in str(refusal.value)

    def test_Export_CarriesLabelsByWhatSurvivesARebuild(self, world, tmp_path):
        world.label("2026-09", "Holiday")

        with Store(world.db) as store:
            export_declared(store, tmp_path / "out")

        (entry,) = json.loads((tmp_path / "out" / "labels.json").read_text(encoding="utf-8"))
        assert entry["labels"] == ["Holiday"]
        assert entry["content_key"] and entry["orphaned"] is False


class TestTheLabelsPage:
    def test_Page_WhenMaskedAndLabelled_SaysHowManyAndOffersNoBoxToOverwriteThem(self, world):
        world.label("2026-09", "Holiday, Repairs")

        page = world.get("/label", r=world.rows["2026-09"]).text

        assert "It carries 2 labels" in page
        assert "Holiday" not in page and "Riverbend" not in page and "30.00" not in page
        assert 'name="labels"' not in page

    def test_Page_WhenValuesAreShown_HoldsTheLabelsAndNamesThoseInUse(self, world):
        world.label("2026-09", "Holiday, Repairs")
        world.label("2026-10", "Garden")

        page = world.post("/label", r=world.rows["2026-09"]).text

        assert 'value="Holiday, Repairs"' in page
        assert "In use: Garden, Holiday, Repairs" in text_of(page)

    def test_Page_WhenNotYetLabelled_OffersTheBoxWhileMasked(self, world):
        page = world.get("/label", r=world.rows["2026-09"]).text

        assert 'name="labels"' in page

    @pytest.mark.parametrize("page", ["/owed", "/split"])
    def test_Page_IsReachedFromEveryOtherThingSaidOfAPayment(self, world, page):
        anchor = world.rows["2026-09"]

        assert f'href="/label?r={anchor}"' in world.get(page, r=anchor).text

    def test_Page_WhenThePaymentIsGone_SaysSo(self, world):
        assert "not held now" in world.get("/label", r="nothing").text


class TestTheYearByLabel:
    def test_Year_WhenTwoPaymentsShareALabel_AddsThemAndSaysNothingIsOwed(self, world):
        world.label("2026-09", "Holiday, Repairs")
        world.label("2026-10", "holiday")
        world.label("2025-12", "Holiday")

        year = world.year()

        assert re.search(r"Holiday this year: £?50\.00 ?\.", year), year[:300]
        assert re.search(r"Repairs this year: £?30\.00 ?\.", year), year[:300]
        assert "owed" not in year.partition("Repairs this year")[2][:40]

    @pytest.mark.parametrize("label", ["", "holiday"])
    def test_Year_WhenPartIsOwedBack_EachLabelSaysSoAndCountsThePaymentOnce(self, world, label):
        world.label("2026-09", "Holiday, Repairs")
        world.label("2026-10", "holiday")
        world.owe("2026-09", "8.00", label)

        year = world.year()

        owing = r" ?, of which £?0\.00 reimbursed, £?8\.00 owed"
        assert re.search(rf"Holiday this year: £?50\.00{owing}", year), year[:300]
        assert re.search(rf"Repairs this year: £?30\.00{owing}", year), year[:300]

    def test_Year_WhenMasked_ShowsNoFigure(self, world):
        world.label("2026-09", "Holiday")

        page = world.get("/this-month").text

        assert "Labels this year" in page
        assert "30.00" not in page
