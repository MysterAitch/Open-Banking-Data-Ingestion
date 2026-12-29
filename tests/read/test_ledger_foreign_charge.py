"""A payment abroad opens to what the payee charged and the rate it works out at.

The bank's feed states both amounts, and the account's page showed the one that left the account.

KNOWN ANSWERS, over real HTTP, every value invented; all left one account in March 2026:

  HOTEL BAR     £10.00, charged USD 12.50: 1.250 dollars to the pound
  RAMEN COUNTER £10.00, charged JPY 1,902 (a currency with no pence): 190.2 yen to the pound
  CORNER SHOP   £9.00, stated in pounds on both sides: nothing said
  CAFE DUBLIN   £12.99, from a card statement that prints 15.00 EUR @ 1.1546: 1.155 euros
Masked, the currency is said and no digit of the charge or the rate is.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from obdi.core.models import Transaction
from obdi.ingest.store import Store
from served_store import environment_for, served_store
from test_ledger import land, txn
from test_ledger_row_folds import fold_of, masked, row_with, shown

TRAVEL = "travel-account"
MONTH = "2026-03"


def paid(uid: str, day: int, pence: int, name: str, currency: str, minor: int) -> Transaction:
    row = txn(TRAVEL, "starling", uid, date(2026, 3, day), -pence, name)
    return replace(row, raw={"sourceAmount": {"currency": currency, "minorUnits": minor}})


def _build(store: Store) -> None:
    land(
        store,
        "dig-travel",
        paid("u1", 3, 1000, "HOTEL BAR", "USD", 1250),
        paid("u2", 4, 1000, "RAMEN COUNTER", "JPY", 1902),
        paid("u3", 5, 900, "CORNER SHOP", "GBP", 900),
        txn(TRAVEL, "card-pdf", "", date(2026, 3, 6), -1299, "CAFE DUBLIN 15.00 EUR @ 1.1546"),
    )


@pytest.fixture(scope="module")
def root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("foreign-charge")


@pytest.fixture(scope="module")
def base(root: Path) -> Iterator[str]:
    with served_store(root, _build, bound=[TRAVEL]) as address:
        yield address


@pytest.fixture(autouse=True)
def _environment(base: str, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in environment_for(root).items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize(
    ("name", "said"),
    [
        ("HOTEL BAR", "12.50 USD , which works out at 1.250 USD to 1 GBP"),
        ("RAMEN COUNTER", "1,902 JPY , which works out at 190.2 JPY to 1 GBP"),
        ("CAFE DUBLIN", "15.00 EUR , which works out at 1.155 EUR to 1 GBP"),
    ],
)
def test_Fold_OfAPaymentAbroad_SaysWhatWasChargedAndTheRate(base, name, said):
    assert said in fold_of(row_with(shown(base, TRAVEL, MONTH), name)).text()


def test_Fold_OfAPaymentAtHome_SaysNothingOfACharge(base):
    assert "Charged" not in fold_of(row_with(shown(base, TRAVEL, MONTH), "CORNER SHOP")).text()


def test_Fold_WhenMasked_SaysTheCurrencyAndNoFigure(base):
    page = masked(base, TRAVEL, MONTH).text()

    assert "99.99 USD , which works out at 9.999 USD to 1 GBP" in page
    for figure in ("12.50", "1.250", "1,902", "190.2", "15.00", "1.155", "1.1546"):
        assert figure not in page
