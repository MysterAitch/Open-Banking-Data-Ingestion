"""A feed item the bank restates at another amount is still one payment.

The deployed page said, of the main account fed by the bank's own feed:

    2026-12-08 starling-personal via starling (out): 2 rows of one size and direction listed,
    1 held: both listed rows are sighted on one stored row, dated 2026-12-08; listed by 4
    artefacts, stating 2 distinct ids
    2026-12-08 starling-personal via starling (out): 1 row of one size and direction listed,
    0 held: the listed row is sighted on no stored row; listed by 3 artefacts, stating 1
    distinct id

and the account stopped being shown to add up from that day.
The feed's uids are stable for an item's life (`matching.SETTLEMENT_KEEPS_ID`),
and an item's amount is not: a card payment is listed at what was authorised and listed again,
under the same uid, at what settled.
The stored row carries the newest amount, so a count keyed on size found the earlier listing
with no row behind it.

Whether the deployed lines are this shape is NOT proven: the real artefacts are not readable
from the development machine.
The last scenario reproduces both lines' counts from one item restated twice beside a
neighbour of the middle amount, which shows the shape is sufficient and not that it is the cause.

Each scenario is bare-store fetches of one account, landed live and rebuilt from raw.

KNOWN ANSWERS, decided before the first run:

    one uid listed at one amount, then by a later fetch at another
        one listed, one held, no fault
    the same, with the later fetch listing a second uid at the first amount
        two listed, two held, no fault
    one uid restated twice, beside a second uid at the middle amount
        two listed, two held, no fault
    one uid at one amount and ANOTHER uid at another amount, only the first held
        still a fault: a restatement is the same uid, never a neighbour
"""

from __future__ import annotations

from typing import Any

import pytest

import test_feed_items_counted_by_uid as by_uid
from obdi.core.models import RawArtefact
from obdi.verify.movement_completeness import check_rows
from round_up_corpus import card_payment
from test_feed_items_counted_by_uid import feed, since
from test_movement_rows_listed import canonical

#: The bare-store builder of the uid-counting scenarios, landed live or rebuilt from raw.
make = by_uid.make

BOTH = pytest.mark.parametrize("rebuild", [False, True], ids=["live", "rebuilt"])


def meal(uid: str, minor: int) -> dict[str, Any]:
    return card_payment(uid, "Restaurant", minor, 3)


def says(store) -> list[str]:
    return [fault.says() for fault in check_rows(store, canonical).row_faults]


@BOTH
def test_Fault_WhenOneItemIsListedAgainAtAnotherAmount_ThereIsNone(make, rebuild):
    def fetches() -> list[RawArtefact]:
        return [
            feed([meal("f-meal", 4000)], since("2026-09-01")),
            feed([meal("f-meal", 4600)], since("2026-09-02")),
        ]

    store = make(fetches, rebuild=rebuild)

    report = check_rows(store, canonical)
    assert [fault.says() for fault in report.row_faults] == []
    assert (report.rows_listed, report.rows_held) == (1, 1)


@BOTH
def test_Fault_WhenARestatedItemSharesItsFirstAmountWithAnotherPayment_ThereIsNone(
    make, rebuild
):
    def fetches() -> list[RawArtefact]:
        return [
            feed([meal("f-meal", 4000)], since("2026-09-01")),
            feed([meal("f-meal", 4600), meal("f-other", 4000)], since("2026-09-02")),
        ]

    store = make(fetches, rebuild=rebuild)

    report = check_rows(store, canonical)
    assert [fault.says() for fault in report.row_faults] == []
    assert (report.rows_listed, report.rows_held) == (2, 2)


@BOTH
def test_Fault_WhenAnItemIsRestatedTwiceBesideAPaymentOfTheMiddleAmount_ThereIsNone(
    make, rebuild
):
    def fetches() -> list[RawArtefact]:
        return [
            feed([meal("f-meal", 5000)], since("2026-09-01")),
            feed([meal("f-meal", 4000), meal("f-other", 4000)], since("2026-09-02")),
            feed([meal("f-meal", 4600)], since("2026-09-03")),
        ]

    store = make(fetches, rebuild=rebuild)

    report = check_rows(store, canonical)
    assert [fault.says() for fault in report.row_faults] == []
    assert (report.rows_listed, report.rows_held) == (2, 2)


def test_Fault_WhenAnotherItemOfAnotherAmountIsListedAndNotHeld_IsStillReported(make):
    def fetches() -> list[RawArtefact]:
        return [
            feed([meal("f-meal", 4000)], since("2026-09-01")),
            feed([meal("f-meal", 4000), meal("f-lost", 4600)], since("2026-09-02")),
        ]

    store = make(fetches, rebuild=False)
    lost = store.connection.execute(
        "SELECT entity_id FROM transactions WHERE amount_minor = -4600"
    ).fetchall()
    assert len(lost) == 1
    store.connection.execute(
        "DELETE FROM transaction_sources WHERE entity_id = ?", (lost[0]["entity_id"],)
    )
    store.connection.execute(
        "DELETE FROM transactions WHERE entity_id = ?", (lost[0]["entity_id"],)
    )
    store.connection.commit()

    (line,) = says(store)

    assert "1 row of one size and direction listed, 0 held" in line
