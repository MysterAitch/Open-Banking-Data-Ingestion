"""What the pages say of a yearly bill paid in ten (`test_recurring_paid_in_ten` has the rules).

The page is read on the real clock, so each world is placed from today and not from April: the
first month not paid is the newest whose 3rd is more than a week ago, which is inside the two free
months whatever day the test is run on.

KNOWN ANSWERS, decided before the first run. Invented: ten payments of 41.37 on the 3rd, then none
for two months, then ten of 43.10 (4.2% more), then none again.

  - In the second gap: ten a year, nothing due until the day it is due back, and the free months
    "inferred, since it came back after them once". No amount and no name on the masked page.
  - In a first gap the page says it cannot tell, and offers "Paid in ten". Pressed, the free
    months are "as you said", and neither This month nor Position expects anything in this one.
  - A payment that stopped after six is not offered it.
"""

from __future__ import annotations

from datetime import date, timedelta

import httpx

from obdi.analysis.commitments import CONFIRM, confirm, series_refs
from obdi.analysis.recurring import find_recurring
from obdi.ingest.store import Store
from recurring_press_support import months_back, press_on, row_of, served_export, shown, today

PAYEE = "Zephyrine Quokka Borough"


def first_free() -> date:
    return months_back(today() - timedelta(days=8), 1, 3)[0]


def back_on() -> date:
    free = first_free()
    index = free.year * 12 + free.month - 1 + 2
    return date(index // 12, index % 12 + 1, 3)


def ten_before(day: date, count: int = 10) -> list[date]:
    return months_back(day - timedelta(days=1), count, 3)


def rows(*years: tuple[list[date], str]) -> list[tuple[date, str, str]]:
    bill = [(day, PAYEE, amount) for days, amount in years for day in days]
    return [*bill, (today(), "Corner Bakery", "3.20")]


def test_Recurring_InTheSecondGap_SaysItIsInferredAndWhenItIsDueBack(tmp_path, monkeypatch):
    this = ten_before(first_free())
    last = months_back(this[0] - timedelta(days=1), 12, 3)[:10]
    with served_export(tmp_path, monkeypatch, rows((last, "41.37"), (this, "43.10"))) as (base, _):
        line = row_of(shown(base), "quokka")
        masked = httpx.get(f"{base}/recurring", timeout=60).text

    said = line.text()
    assert "ten a year, " in said
    assert f"nothing due until {back_on().isoformat()}" in said
    assert "the two free months inferred, since it came back after them once" in said
    assert "£43.10, last year £41.37" in said and "up 4.2% on last year" in said
    assert "stopped" not in said and "not taken" not in said
    assert "recur-attn" not in line.classes, "a new price each year is expected"
    assert "nothing due until" in masked and "43.10" not in masked and "Quokka" not in masked


def test_Recurring_InAFirstGap_AsksWhichAndTakesTheOwnersWord(tmp_path, monkeypatch):
    with served_export(tmp_path, monkeypatch, rows((ten_before(first_free()), "41.37"))) as (
        base,
        db,
    ):
        asked = row_of(shown(base), "quokka")
        assert "Ten payments, then none: ended, missing, or a yearly bill paid in ten" in (
            asked.text()
        )
        (press,) = [p for p in press_on(asked) if p.get("how") == "in-ten"]

        answer = httpx.post(f"{base}{press['action']}", data=press, timeout=60)

        assert answer.status_code == 200
        line = row_of(shown(base), "quokka")
        assert "the two free months as you said" in line.text()
        assert f"nothing due until {back_on().isoformat()}" in line.text()
        assert press_on(line) == [] and "recur-attn" not in line.classes
        month = httpx.post(f"{base}/this-month", timeout=60).text
        position = httpx.post(f"{base}/position", timeout=60).text
        with Store(db) as store:
            (commitment,) = store.commitments()
    window = commitment.current
    assert window is not None and window.usual_month == back_on().month
    if back_on().strftime("%Y-%m") != today().strftime("%Y-%m"):
        assert "Quokka" not in month, "nothing of it falls due this month"
    assert "Commitments could not" not in position and "Quokka" not in position


def test_Recurring_WhenConfirmedAsMonthlyBeforeThePlanShowed_OffersItInPlainWords(
    tmp_path, monkeypatch
):
    this = ten_before(first_free())
    last = months_back(this[0] - timedelta(days=1), 12, 3)[:10]
    with served_export(tmp_path, monkeypatch, rows((last, "41.37"), (this, "43.10"))) as (base, db):
        with Store(db) as store:
            held = [t for t in store.all_transactions() if t.value_date <= last[5]]
            then = find_recurring(held, (), last[5])
            confirm(store, then, series_refs(then)[0], CONFIRM, today=last[5])
        asked = row_of(shown(base), "quokka")
        assert f"Now ten a year at £43.10, from {this[0].isoformat()}" in asked.text()
        (record,) = [p for p in press_on(asked) if "price" in p["action"]]

        assert httpx.post(f"{base}/recurring-price", data=record, timeout=60).is_success

        assert press_on(row_of(shown(base), "quokka")) == []
        with Store(db) as store:
            (commitment,) = store.commitments()
    assert [w.cadence for w in commitment.windows] == ["monthly", "ten a year"]


def test_Recurring_StoppedAfterSixPayments_IsNotOfferedPaidInTen(tmp_path, monkeypatch):
    with served_export(tmp_path, monkeypatch, rows((ten_before(first_free(), 6), "41.37"))) as (
        base,
        _,
    ):
        asked = row_of(shown(base), "quokka")

    assert "ended, or missing?" in asked.text()
    assert all(p.get("how") != "in-ten" for p in press_on(asked))
