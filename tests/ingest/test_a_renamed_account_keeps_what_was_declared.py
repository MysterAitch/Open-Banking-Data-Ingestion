"""An account bound under another name keeps everything its owner declared about it.

Binding moves an account's transactions to the new name. What the owner declared of the account -
a goal, a commitment and how its money moves, who owns it, what is owed on one of its payments -
names the account or the transaction too, and stayed behind under a name nothing resolves to: the
goal gone from its page, and the bill unmatched, with nothing to say so.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date

import pytest

from landing import rebuild_from_raw
from obdi.cli import build_web_config
from obdi.core.errors import DataError
from obdi.core.models import RawArtefact
from obdi.core.namespaces import ACCOUNT_KEYED_TABLES
from obdi.ingest.accounts import AccountRecord
from obdi.ingest.commitment_records import WindowTerms
from obdi.ingest.identity import artefact_digest
from obdi.ingest.store import Store, table_columns
from source_tree import module_text

OLD = "starling:acc-1"
NEW = "starling-personal"
DAY = date(2026, 1, 5)
AT = "2026-01-06T00:00:00+00:00"
FEED = (
    b'{"feedItems": [{"feedItemUid": "u-1", '
    b'"amount": {"currency": "GBP", "minorUnits": 1250}, '
    b'"direction": "OUT", "transactionTime": "2026-01-05T10:00:00.000Z", '
    b'"source": "MASTER_CARD", "status": "SETTLED", '
    b'"counterPartyName": "Shop", "reference": "SOME SHOP"}]}'
)

#: Columns that name an account and are moved elsewhere or not at all, and why.
MOVED_OTHERWISE = {
    ("transactions", "account_id"): "the rename itself",
    ("raw_artefacts", "account_ref"): "the rename itself",
    ("artefact_origins", "account_ref"): "the rename itself",
    ("fetch_attempts", "account_ref"): "the rename itself",
    ("statement_sections", "account_ref"): "`_move_statement_sections`",
    ("same_money_outcomes", "account"): "derived, and rewritten whole by every pass",
}


@pytest.fixture
def store(tmp_path, instant):
    with Store(tmp_path / "s.sqlite3") as opened:
        opened.land_artefact(
            RawArtefact(
                source="starling-feed",
                account_ref=OLD,
                fetched_at=instant,
                media_type="application/json",
                digest=artefact_digest(FEED),
                payload=FEED,
                origin="feed-1",
            )
        )
        rebuild_from_raw(opened)
        yield opened


@pytest.fixture
def instant():
    from datetime import UTC, datetime

    return datetime(2026, 1, 6, tzinfo=UTC)


def _declare_everything(store: Store, account: str) -> None:
    """One of each thing an owner can declare of an account, through its own door."""
    friend = store.create_empty_entity("A friend")
    store.declare_account(AccountRecord(ref=account, kind="current"))
    store.declare_account(AccountRecord(ref=f"{account}-space", kind="space", parent=account))
    store.add_account_identifier(account, "00-00-00 12345678")
    store.declare_goal(
        "Rainy day",
        kind="build",
        account=account,
        target_minor=100_00,
        target_date=None,
        declared_on=DAY,
        start_minor=0,
    )
    bill = store.declare_commitment(
        "Rent",
        kind="pulled",
        account=account,
        direction="out",
        entity_id=None,
        name_key="rent",
        from_day=DAY,
        to_day=None,
        terms=WindowTerms(500_00, "GBP", "monthly", 5, 0, 3, "declared"),
    )
    store.declare_leg(bill, from_account=account, to_entity=friend, amount_minor=500_00, day=5)
    store.declare_leg(bill, from_entity=friend, to_account=account, amount_minor=250_00, day=4)
    store.dismiss_series(
        entity_id=None, name_key="shop", account=account, direction="out", cadence="monthly"
    )
    store.declare_ownership(account, [(store.owner_entity(), 50), (friend, 50)])
    store.disregard_balance(account, DAY, "starling-feed", "closing", 100)
    store.set_record_scope(account, first_day="2025-01-01", months=None, at=AT)
    store.add_fetch_mark(
        dict.fromkeys(table_columns("fetch_marks"), "") | {"account": account}
    )
    store.write_protection(
        dict.fromkeys(table_columns("protections"), "") | {"account": account}
    )
    store.add_protection_event(account, "pressed", at=AT, through="2026-01-05", fingerprint="f")
    store.connection.commit()
    _mark_as_owed(store)


def _mark_as_owed(store: Store) -> None:
    (row,) = store.all_transactions()
    store.declare_receivable(
        account=row.account_id,
        row_ref=row.entity_id,
        day=row.value_date,
        debtor=store.create_empty_entity("Whoever owes it"),
        amount_minor=5,
    )


def _naming(store: Store, account: str) -> set[tuple[str, str]]:
    return {
        (table, column)
        for table, columns in ACCOUNT_KEYED_TABLES.items()
        for column in columns
        if store.connection.execute(
            f"SELECT 1 FROM {table} WHERE {column} = ?",  # noqa: S608
            (account,),
        ).fetchone()
    }


EVERY = {(table, column) for table, columns in ACCOUNT_KEYED_TABLES.items() for column in columns}


def test_RenamedAccount_WithOneOfEverythingDeclared_LeavesNothingUnderTheOldName(store):
    _declare_everything(store, OLD)
    assert _naming(store, OLD) == EVERY, "a table has nothing planted in it here"

    store.rebind_account(OLD, NEW)

    assert _naming(store, OLD) == set()
    assert _naming(store, NEW) == EVERY


def test_RenamedAccount_WithAPaymentMarkedAsOwed_StillShowsItOnThatPayment(store):
    _mark_as_owed(store)

    store.rebind_account(OLD, NEW)
    rebuild_from_raw(store)

    (row,) = store.all_transactions()
    (owed,) = store.receivables(account=NEW)
    assert owed.row_ref == row.entity_id


def test_ReferenceChangedOnItsOwnPage_WhileNothingIsFiledThere_TakesEverythingDeclared(tmp_path):
    with Store(tmp_path / "empty.sqlite3") as store:
        made = store.declare_account(AccountRecord(ref="savngs", kind="savings", label="Savings"))
        store.declare_account(AccountRecord(ref="holiday", kind="space", parent="savngs"))
        store.declare_goal(
            "Holiday",
            kind="build",
            account="savngs",
            target_minor=100_00,
            target_date=None,
            declared_on=DAY,
            start_minor=0,
        )

        store.declare_account(replace(made, ref="savings"))

        assert _naming(store, "savngs") == set()
        assert {("declared_accounts", "parent"), ("goals", "account")} <= _naming(store, "savings")


def test_ReferenceChangedOnItsOwnPage_WhileItHoldsTransactions_IsRefusedAndNothingMoves(store):
    """The transactions would stay under the old name, and so would whatever arrived next."""
    _declare_everything(store, OLD)
    made = store.declared_account(OLD)
    assert made is not None

    with pytest.raises(DataError, match="display name"):
        store.declare_account(replace(made, ref=NEW, label="Everyday"))

    assert _naming(store, NEW) == set()
    assert store.declare_account(replace(made, label="Everyday")).label == "Everyday"


def test_ReferenceOfAnAccountABankFeedIsBoundTo_BeforeItsFirstPull_IsRefused(
    tmp_path, monkeypatch
):
    db, bindings = tmp_path / "bound.sqlite3", tmp_path / "accounts.json"
    bindings.write_text(
        '{"bindings": [{"source": "truelayer", "provider_account_id": "p-1", '
        '"canonical_id": "everyday"}]}',
        encoding="utf-8",
    )
    monkeypatch.setenv("OBDI_ACCOUNT_MAP", str(bindings))
    monkeypatch.setenv("OBDI_CONNECTION_STORE", str(tmp_path / "connections.json"))
    with Store(db) as empty:
        made = empty.declare_account(AccountRecord(ref="everyday", kind="current"))
        spare = empty.declare_account(AccountRecord(ref="spare", kind="savings"))
    config = build_web_config(db)
    assert config is not None and config.declare_account is not None
    declare = config.declare_account

    with pytest.raises(DataError, match="display name"):
        declare(replace(made, ref="daily"))
    assert declare(replace(spare, ref="rainy-day")).ref == "rainy-day", "no feed is bound to it"

    assert declare(replace(made, label="Daily")).label == "Daily"


def test_AccountMergedIntoOneWithItsOwnOwners_KeepsThoseOwnersAlone(store):
    """Two sets of shares on one account would come to 200%; what the kept account says stands."""
    _declare_everything(store, OLD)
    alone = store.owner_entity()
    other = store.create_empty_entity("Someone else")
    store.declare_ownership(NEW, [(alone, 60), (other, 40)])

    store.rebind_account(OLD, NEW)

    assert sorted(s.percent for s in store.account_owners()[NEW]) == [40, 60]


def test_StatementRefiledToAnotherAccount_CarriesWhatIsOwedOnItsPayments(store):
    _mark_as_owed(store)
    artefact = store.connection.execute("SELECT rowid FROM raw_artefacts").fetchone()[0]

    store.refile_artefact(artefact, NEW)

    (moved,) = store.all_transactions()
    (owed,) = store.receivables(account=NEW)
    assert owed.row_ref == moved.entity_id


def test_EveryColumnThatNamesAnAccount_IsMovedOrSaysWhyNot():
    """A table added later and not listed would be left behind by the next rename."""
    found = {
        (block.group(1), column)
        for block in re.finditer(
            r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", module_text("store.py"), re.S
        )
        for column in re.findall(
            r"^\s*((?:\w+_)?account(?:_ref|_id)?|ref|parent)\s+TEXT", block.group(2), re.M
        )
    } - {("transactions", "party_account")}  # the other side's number, not one of our names

    assert found == EVERY | set(MOVED_OTHERWISE)
