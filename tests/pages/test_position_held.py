"""The Position page is held between loads, and never shows a state older than what it is made from.

THE FAULT AS MET. On the real store every load of Position took 4.2 s, the second as long as the
first, because the page rebuilt the position each time while This month and Goals read a held one.
What makes holding it safe is the store's standing epoch (`store.EPOCH_TABLES`), so each kind of
change the page shows is made here through the door the owner uses.

KNOWN ANSWERS. One account, "Everyday", with one payment and a stated balance. Each scenario loads
the page, changes one thing the page is made from, and loads it again: the second load says the new
thing and not the old. Then, over the large invented store, a second load with nothing changed
issues the key's statements and not the position's.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from http.server import HTTPServer
from pathlib import Path

import httpx
import pytest

from large_store_corpus import cached_large_store
from large_store_pages import serving
from obdi.cli import build_web_config
from obdi.ingest.accounts import AccountRecord, AccountRef
from obdi.ingest.store import Store
from obdi.pages.web import AuthorisationSession, ConnectionHandler, WebConfig
from obdi.verify.balance_anchors import record_stated_anchor
from test_ledger import land, txn

REF = "everyday"
#: Far under the 802 every load issued before; the measured budget is
#: `test_free_position_speed.POSITION_STATEMENTS`.
HELD_STATEMENTS = 60


@dataclass(frozen=True)
class Household:
    path: Path
    config: WebConfig
    port: int

    def page(self, *, values: bool = False) -> str:
        url = f"http://127.0.0.1:{self.port}/position"
        return (httpx.post(url, data={}) if values else httpx.get(url)).text


@pytest.fixture
def household(tmp_path, monkeypatch) -> Iterator[Household]:
    monkeypatch.setenv("OBDI_ACCOUNT_MAP", str(tmp_path / "accounts.toml"))
    monkeypatch.setenv("OBDI_CONNECTION_STORE", str(tmp_path / "connections.json"))
    monkeypatch.setenv("OBDI_RAW_DIR", str(tmp_path / "raw"))
    monkeypatch.setenv("TRUELAYER_CLIENT_ID", "x")
    monkeypatch.setenv("TRUELAYER_CLIENT_SECRET", "tlcs_live_abcdefghij1234567890")
    monkeypatch.setenv("TRUELAYER_REDIRECT_URI", "http://127.0.0.1/callback")
    path = tmp_path / "store.sqlite3"
    today = datetime.now(UTC).date()
    with Store(path) as store:
        store.declare_account(AccountRecord(ref=AccountRef(REF), label="Everyday"))
        nine_days_ago = today - timedelta(days=9)
        land(store, "one", txn(REF, "truelayer", "t1", nine_days_ago, -1000, "SHOP"))
        record_stated_anchor(
            store, REF, (today - timedelta(days=10)).isoformat(), "500.00", currency="GBP"
        )
        store.connection.commit()
    config = build_web_config(path)
    assert config is not None
    handler = type(
        "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
    )
    httpd = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield Household(path, config, httpd.server_port)
    finally:
        httpd.shutdown()
        httpd.server_close()


def edit_account(path: Path, *, label: str = "Everyday", closed: date | None = None) -> None:
    with Store(path) as store:
        (record,) = store.declared_accounts()
        store.declare_account(replace(record, label=label, closed=closed))
        store.connection.commit()


class TestTheNextLoadShowsWhatChanged:
    def test_Position_WhenAnAccountIsRenamed_ShowsTheNewNameOnTheNextLoad(self, household):
        assert "Everyday" in household.page()

        edit_account(household.path, label="Bills and food")

        page = household.page()
        assert "Bills and food" in page
        assert "Everyday" not in page

    def test_Position_WhenAnAccountIsArchived_MovesItOnTheNextLoad(self, household):
        before = household.config.position_data()
        assert [g.key for g in before.groups] == ["in"]

        edit_account(household.path, closed=datetime.now(UTC).date() - timedelta(days=1))

        after = household.config.position_data()
        assert [g.key for g in after.groups] == ["archived"]

    def test_Position_WhenAPaymentArrives_CountsItOnTheNextLoad(self, household):
        assert "490.00" in household.page(values=True)

        with Store(household.path) as store:
            day = datetime.now(UTC).date() - timedelta(days=2)
            land(store, "two", txn(REF, "truelayer", "t2", day, -4000, "ANOTHER"))
            store.connection.commit()

        page = household.page(values=True)
        assert "450.00" in page
        assert "490.00" not in page

    def test_Position_WhenTheStatedBalanceIsCorrected_UsesItOnTheNextLoad(self, household):
        assert "490.00" in household.page(values=True)

        day = (datetime.now(UTC).date() - timedelta(days=10)).isoformat()
        with Store(household.path) as store:
            record_stated_anchor(store, REF, day, "700.00", currency="GBP")
            store.connection.commit()

        assert "690.00" in household.page(values=True)

    def test_Position_WhenAnAssetIsValued_CountsItOnTheNextLoad(self, household):
        before = household.config.position_data()
        assert before.assets == ()

        with Store(household.path) as store:
            store.record_valuation_row(
                asset_id="bike", kind="stated-value", source="stated", value_minor=30000,
                observed_at=datetime.now(UTC).date() - timedelta(days=1),
            )
            store.connection.commit()

        after = household.config.position_data()
        assert [asset.asset_id for asset in after.assets] == ["bike"]


class TestTheCostOfALoad:
    def test_Position_WhenNothingChanged_IsNotWorkedOutAgain(self, tmp_path):
        with serving(cached_large_store(), tmp_path) as pages:
            first = pages.get("/position")
            again = pages.get("/position")

        assert (first.status, again.status) == (200, 200)
        assert again.body == first.body
        assert again.statements <= HELD_STATEMENTS, f"{again.statements} statements"
