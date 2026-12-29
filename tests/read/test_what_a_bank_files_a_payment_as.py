"""A bank's own category is offered as an answer and is never taken as one.

KNOWN ANSWERS, every value invented; all in one account in March 2026, as the bank's feed files
them:

  CORNER CAFE   four payments: EATING_OUT three times, SHOPPING once    offered "Eating out", 3 of 4
  TWO MINDS     two: GROCERIES, and SHOPPING                            nothing offered: no majority
  PLAIN GENERAL two, both GENERAL, the bank's word for none             nothing offered
  FILED SAME    EATING_OUT, filed here as "Food: Eating out"            the row says nothing more
  FILED OTHER   EATING_OUT, filed here as "Work: Travel"                the row says the bank's word
  FILED NONE    GENERAL, filed here as "Work: Travel"                   the row says nothing more
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from pathlib import Path

import httpx
import pytest

from obdi.analysis.categorise import uncategorised_summary
from obdi.core.models import Transaction
from obdi.ingest.store import Store
from served_store import environment_for, served_store
from test_ledger import land, txn
from test_ledger_row_folds import fold_of, masked, row_with, shown

ACCOUNT = "everyday-account"
MONTH = "2026-03"
SAID = "The bank's feed calls it Eating out"

PAID = (
    ("c1", 2, "CORNER CAFE", "EATING_OUT"),
    ("c2", 3, "CORNER CAFE", "EATING_OUT"),
    ("c3", 4, "CORNER CAFE", "SHOPPING"),
    ("c4", 5, "CORNER CAFE", "EATING_OUT"),
    ("m1", 6, "TWO MINDS", "GROCERIES"),
    ("m2", 7, "TWO MINDS", "SHOPPING"),
    ("g1", 8, "PLAIN GENERAL", "GENERAL"),
    ("g2", 9, "PLAIN GENERAL", "GENERAL"),
    ("s1", 10, "FILED SAME", "EATING_OUT"),
    ("o1", 11, "FILED OTHER", "EATING_OUT"),
    ("n1", 12, "FILED NONE", "GENERAL"),
)
FILED = {
    "FILED SAME": "Food: Eating out",
    "FILED OTHER": "Work: Travel",
    "FILED NONE": "Work: Travel",
}


def paid(uid: str, day: int, name: str, word: str) -> Transaction:
    row = txn(ACCOUNT, "starling", uid, date(2026, 3, day), -100 * day, name)
    return replace(row, raw={"spendingCategory": word})


def _build(store: Store) -> None:
    land(store, "dig-everyday", *(paid(*one) for one in PAID))
    for row in store.all_transactions():
        if row.description in FILED:
            store.annotate(row.entity_id, "category", FILED[row.description], provenance="human")


@pytest.fixture(scope="module")
def root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("bank-category")


@pytest.fixture(scope="module")
def base(root: Path) -> Iterator[str]:
    with served_store(root, _build, bound=[ACCOUNT]) as address:
        yield address


@pytest.fixture(autouse=True)
def _environment(base: str, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in environment_for(root).items():
        monkeypatch.setenv(name, value)


def test_Worklist_OfEachGroup_OffersTheBanksWordOnlyWhereMostOfThemAgree(tmp_path):
    with Store(tmp_path / "s.sqlite3") as store:
        _build(store)
        groups = {g.label: (g.bank_says, g.bank_count) for g in uncategorised_summary(store).groups}

    assert groups == {
        "CORNER CAFE": ("Eating out", 3),
        "TWO MINDS": ("", 0),
        "PLAIN GENERAL": ("", 0),
    }


def test_Categorise_WhenTheBankFilesAGroup_OffersItAsOnePressWithItsBasis(base):
    page = httpx.post(f"{base}/review", timeout=30).text

    assert "The bank's feed files 3 of 4 as Eating out." in page.replace("&#x27;", "'")
    assert page.count('name="value" value="Eating out"') == 1
    assert "General" not in page


def test_Categorise_WhenFetchedPlainly_OffersNothing(base):
    page = httpx.get(f"{base}/review", timeout=30).text

    assert "Eating out" not in page and "CORNER" not in page


def test_Fold_WhenFiledDifferentlyFromTheBank_SaysTheBanksWord(base):
    assert SAID in fold_of(row_with(shown(base, ACCOUNT, MONTH), "FILED OTHER")).text()


@pytest.mark.parametrize("name", ["FILED SAME", "FILED NONE", "TWO MINDS"])
def test_Fold_WhenTheBankAgreesOrSaysNothingOrNothingIsFiled_SaysNoMore(base, name):
    assert "calls it" not in fold_of(row_with(shown(base, ACCOUNT, MONTH), name)).text()


def test_Fold_WhenMasked_SaysTheBanksWordAndNotWhatItIsFiledAs(base):
    page = masked(base, ACCOUNT, MONTH).text()

    assert SAID in page and "Travel" not in page


def test_BanksWord_IsNeverFiledAsTheAnswer(tmp_path):
    with Store(tmp_path / "s.sqlite3") as store:
        _build(store)
        uncategorised_summary(store)
        filed = sorted(value for value, _ in store.annotations("category").values())

    assert filed == sorted(FILED.values())
