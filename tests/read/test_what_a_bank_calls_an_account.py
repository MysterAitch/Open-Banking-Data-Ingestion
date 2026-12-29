"""The account page says what each bank's own list calls the account, and since when.

The lists arrive with every pull, and of each only the ids were used: the name the bank gives the
account, its type, its currency, and the brand were in the payload and on no page.

KNOWN ANSWERS. The account "everyday" is bound to two providers' accounts:

  through the connection "invented-bank": "Club Current", type TRANSACTION, GBP, from the bank
    INVENTED BANK, first on 2026-03-01; renamed "Plus Current" on 2026-05-01; and "Club Current"
    again on 2026-06-01 in bytes identical to the first, which the store keeps once.
        Both names are said, each with the day it was first seen, and neither as the current one.
  through Starling: "Personal", type PRIMARY, GBP, on 2026-04-01.

The card "plastic" is a VISA CREDIT ending 4321, with a person's name printed on it: the number is
masked until values are shown, and the person's name is on neither page.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from account_about_world import _rows, masked, set_environment, shown, stated_of
from obdi.core.models import RawArtefact
from obdi.ingest.accounts import AccountMap
from obdi.ingest.identity import artefact_digest
from obdi.ingest.provider_accounts import provider_statements
from obdi.ingest.store import Store
from served_store import served_store

EVERYDAY = "everyday"
PLASTIC = "plastic"
PLAIN = "plain"
HOLDER = "MX I N VENTED"


def said_on(page: str) -> list[str]:
    """What the sources state, as read: a node's text puts a space after the source's code."""
    return [line.replace(" ,", ",") for line in stated_of(page)]


def land(store: Store, source: str, through: str, day: date, body: object) -> None:
    payload = body if isinstance(body, bytes) else json.dumps(body).encode()
    store.land_artefact(
        RawArtefact(
            source=source,
            account_ref=through,
            fetched_at=datetime(day.year, day.month, day.day, 9, tzinfo=UTC),
            media_type="application/json",
            digest=artefact_digest(payload),
            payload=payload,
            origin=f"{source}-{day.isoformat()}",
        )
    )


def bank_list(name: str) -> dict[str, object]:
    return {
        "results": [
            {
                "account_id": "tl-1",
                "display_name": name,
                "account_type": "TRANSACTION",
                "currency": "GBP",
                "provider": {"provider_id": "invented", "display_name": "INVENTED BANK"},
            }
        ]
    }


def lists(store: Store) -> None:
    land(store, "truelayer-accounts", "invented-bank", date(2026, 3, 1), bank_list("Club Current"))
    land(store, "truelayer-accounts", "invented-bank", date(2026, 5, 1), bank_list("Plus Current"))
    land(store, "truelayer-accounts", "invented-bank", date(2026, 6, 1), bank_list("Club Current"))
    land(
        store,
        "starling-accounts",
        "starling-personal",
        date(2026, 4, 1),
        {
            "accounts": [
                {
                    "accountUid": "st-1",
                    "name": "Personal",
                    "accountType": "PRIMARY",
                    "currency": "GBP",
                }
            ]
        },
    )
    land(
        store,
        "truelayer-cards",
        "invented-bank",
        date(2026, 3, 1),
        {
            "results": [
                {
                    "account_id": "tl-card",
                    "display_name": "Everyday Card",
                    "card_type": "CREDIT",
                    "card_network": "VISA",
                    "partial_card_number": "4321",
                    "name_on_card": HOLDER,
                    "currency": "GBP",
                }
            ]
        },
    )


@pytest.fixture(scope="module")
def root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("bank-names")


@pytest.fixture(scope="module")
def base(root: Path) -> Iterator[str]:
    def build(store: Store) -> None:
        for ref in (EVERYDAY, PLASTIC, PLAIN):
            _rows(store, ref)
        lists(store)
        (root / "accounts.json").write_text(
            json.dumps(
                {
                    "bindings": [
                        {"source": s, "provider_account_id": p, "canonical_id": c}
                        for s, p, c in (
                            ("truelayer", "tl-1", EVERYDAY),
                            ("starling", "st-1", EVERYDAY),
                            ("truelayer", "tl-card", PLASTIC),
                        )
                    ]
                }
            ),
            encoding="utf-8",
        )

    with served_store(root, build, bound=()) as address:
        yield address


@pytest.fixture(autouse=True)
def _environment(base: str, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    set_environment(root, monkeypatch)


class TestWhatTheBankCallsAnAccount:
    def test_Fold_OfAnAccountTwoProvidersFeed_SaysWhatEachCallsItAndSinceWhen(self, base):
        assert said_on(shown(base, EVERYDAY)) == [
            "Listed as INVENTED BANK, Club Current, TRANSACTION, GBP - invented-bank, "
            "first seen 2026-03-01",
            "Listed as Personal, PRIMARY, GBP - starling, first seen 2026-04-01",
            "Listed as Plus Current - invented-bank, first seen 2026-05-01",
        ]

    def test_Fold_OfACard_MasksItsNumberUntilValuesAreShown(self, base):
        line = "Listed as Everyday Card, CREDIT, VISA, ending {}, GBP - invented-bank, first seen "

        assert said_on(masked(base, PLASTIC)) == [line.format("9999") + "2026-03-01"]
        assert "4321" not in masked(base, PLASTIC)
        assert said_on(shown(base, PLASTIC)) == [line.format("4321") + "2026-03-01"]

    def test_Fold_OfACard_NeverSaysTheNamePrintedOnIt(self, base):
        assert HOLDER not in shown(base, PLASTIC) and HOLDER not in masked(base, PLASTIC)

    def test_Fold_OfAnAccountNoBankFeeds_SaysNothingOfOne(self, base):
        assert stated_of(shown(base, PLAIN)) == []


class TestANameThatArrivesLater:
    def test_Fold_WhenAPullLandsANewNameAfterThePageWasRead_SaysItOnTheNextLoad(
        self, tmp_path, monkeypatch
    ):
        def build(store: Store) -> None:
            _rows(store, EVERYDAY)
            binding = {
                "source": "truelayer",
                "provider_account_id": "tl-1",
                "canonical_id": EVERYDAY,
            }
            (tmp_path / "accounts.json").write_text(
                json.dumps({"bindings": [binding]}), encoding="utf-8"
            )

        with served_store(tmp_path, build, bound=()) as address:
            set_environment(tmp_path, monkeypatch)
            assert stated_of(shown(address, EVERYDAY)) == []

            with Store(tmp_path / "store.sqlite3") as store:
                day = date(2026, 7, 1)
                land(store, "truelayer-accounts", "invented-bank", day, bank_list("Gold Current"))

            assert any("Gold Current" in line for line in stated_of(shown(address, EVERYDAY)))


class TestListsThatDoNotRead:
    @pytest.mark.parametrize(
        "body",
        [
            b"not json",
            [],
            {"results": None},
            {"results": ["a string", {"display_name": "No id"}]},
            {"results": [{"account_id": "tl-1", "display_name": 7, "provider": "a string"}]},
        ],
    )
    def test_Statements_OfAListInAnUnexpectedShape_AreLeftOutAndTheRestAreRead(
        self, tmp_path, body
    ):
        with Store(tmp_path / "store.sqlite3") as store:
            land(store, "truelayer-accounts", "odd-bank", date(2026, 1, 1), body)
            lists(store)

            said = provider_statements(store, AccountMap())

        assert {s.source for items in said.values() for s in items} == {"invented-bank", "starling"}
        assert len(said) == 3
