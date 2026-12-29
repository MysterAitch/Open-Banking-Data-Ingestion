"""A confirmed commitment can be renamed, given new terms, ended, and taken back, by hand.

THE GAP. Once a series was confirmed nothing on any page could undo it. A subscription moved from
monthly to yearly stayed a monthly commitment and was overdue every month after, and a payment
confirmed by mistake stayed a commitment for good.

KNOWN ANSWERS, decided before the first run. The invented store is read on the real clock, so its
dates are made from today: a streaming subscription of 41.37 on the 3rd of each of the last six
months, and an unrelated purchase yesterday so the account is known to be read to now.

  - Confirmed, it is listed once under "1 commitment you confirmed": monthly, about the 3rd,
    41.37 from the first payment.
  - New terms start on the day of their first payment, which is also where their day of the month
    (and month of the year) is read from. The old terms end the day before and stay listed.
  - Moved to yearly, no series matches its current terms: it stays listed, and the monthly series
    still says what it was confirmed as and is not offered to be confirmed again.
  - Ended, it says the day. Removed, the series is offered to be confirmed as if it never was.
  - The last change can be undone: an end, or else the newest terms, whose place the terms before
    them take again. One press takes back the one change its page showed, never the one before.
  - Whatever cannot be done is refused with nothing written, a change of name sent with it
    included.
  - Masked, neither the name nor an amount is anywhere in the page, attributes included, and the
    same forms work and are answered masked.
"""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest

from obdi.ingest.commitment_records import Commitment, CommitmentRefused, WindowTerms
from obdi.ingest.store import Store
from page_dom import Node, elements, parse
from recurring_press_support import (
    confirm_press,
    forms_of,
    months_back,
    row_of,
    served_export,
    shown,
    today,
)

PAYEE = "Zephyrine Quokka Subscriptions"


@pytest.fixture
def confirmed(tmp_path, monkeypatch):
    """The served address, the store's path, and the payment days, with the series confirmed."""
    days = months_back(today(), 6, 3)
    rows = [(d, PAYEE, "41.37") for d in days]
    rows.append((today() - timedelta(days=1), "Corner Bakery", "3.20"))
    with served_export(tmp_path, monkeypatch, rows) as (base, db):
        press = confirm_press(row_of(shown(base), "quokka"))
        assert httpx.post(f"{base}{press['action']}", data=press, timeout=60).status_code == 200
        yield base, db, days


def kept(page: str) -> Node:
    (fold,) = [d for d in elements(parse(page), "details") if "recur-kept" in d.classes]
    return fold


def form_for(page: str, action: str) -> dict[str, str]:
    (form,) = [f for f in forms_of(kept(page)) if f["action"] == action]
    return form


def send(base: str, action: str, *, page: str | None = None, **typed: str) -> httpx.Response:
    form = form_for(page or shown(base), action)
    return httpx.post(f"{base}{action}", data={**form, **typed}, timeout=60)


def the_commitment(db):
    with Store(db) as store:
        (commitment,) = store.commitments()
    return commitment


class TestWhatIsConfirmedIsListed:
    def test_List_OfAConfirmedPayment_SaysItsTermsAndFromWhen(self, confirmed):
        base, _db, days = confirmed

        text = kept(shown(base)).text()

        assert "1 commitment you confirmed" in text
        assert PAYEE.casefold() in text.casefold()
        assert f"monthly, about the 3rd, £41.37 from {days[0].isoformat()}" in text

    def test_List_WhenNothingIsConfirmed_IsNotThere(self, tmp_path, monkeypatch):
        rows = [(d, PAYEE, "41.37") for d in months_back(today(), 6, 3)]
        with served_export(tmp_path, monkeypatch, rows) as (base, _db):
            assert "you confirmed" not in shown(base)


class TestAChangeByHand:
    def test_Change_OfTheNameAndWhoStartsIt_KeepsTheTerms(self, confirmed):
        base, db, _days = confirmed
        before = the_commitment(db)

        response = send(base, "/recurring-edit", name="Films at home", kind="scheduled")

        after = the_commitment(db)
        assert response.status_code == 200
        assert (after.name, after.kind) == ("Films at home", "scheduled")
        assert after.windows == before.windows
        assert "Films at home" in kept(response.text).text()

    def test_Change_OfTheAmount_StartsNewTermsAndKeepsTheOldOnesListed(self, confirmed):
        base, db, days = confirmed

        response = send(base, "/recurring-edit", amount="45.10", from_day=days[5].isoformat())

        old, new = the_commitment(db).windows
        assert (old.amount_minor, old.to_day) == (4137, days[5] - timedelta(days=1))
        assert (new.amount_minor, new.from_day, new.to_day) == (4510, days[5], None)
        assert (new.cadence, new.usual_day, new.tolerance_days) == ("monthly", 3, 4)
        assert new.basis == f"edited on {today().isoformat()}"
        text = kept(response.text).text()
        assert f"monthly, about the 3rd, £45.10 from {days[5].isoformat()}" in text
        assert f"£41.37 from {days[0].isoformat()} to {old.to_day}" in text

    def test_Change_ToYearly_IsStillListedAndTheMonthlySeriesStaysAnswered(self, confirmed):
        base, db, _days = confirmed
        first = today() + timedelta(days=1)

        response = send(
            base, "/recurring-edit", cadence="yearly", amount="399.00", from_day=first.isoformat()
        )

        new = the_commitment(db).windows[-1]
        assert (new.cadence, new.usual_day, new.usual_month) == ("yearly", first.day, first.month)
        assert new.tolerance_days == 7
        assert f"yearly, {first:%B}, £399.00 from {first.isoformat()}" in kept(response.text).text()
        line = row_of(response.text, "quokka")
        assert "confirmed as" in line.text()
        assert forms_of(line) == []

    def test_Change_ToYearly_LeavesThePayeesOtherMonthlyPaymentStillToBeAnswered(
        self, tmp_path, monkeypatch
    ):
        """Two products of one payee, 41.37 and 12.00 a month; only the dearer is confirmed."""
        rows = [(d, PAYEE, "41.37") for d in months_back(today(), 6, 3)]
        rows += [(d, PAYEE, "12.00") for d in months_back(today(), 6, 17)]
        rows.append((today() - timedelta(days=1), "Corner Bakery", "3.20"))
        with served_export(tmp_path, monkeypatch, rows) as (base, _db):
            press = confirm_press(row_of(shown(base), "£41.37"))
            httpx.post(f"{base}{press['action']}", data=press, timeout=60)
            first = (today() + timedelta(days=1)).isoformat()
            send(base, "/recurring-edit", cadence="yearly", amount="399.00", from_day=first)

            page = shown(base)

        assert forms_of(row_of(page, "£41.37")) == []
        assert confirm_press(row_of(page, "£12.00"))["action"] == "/recurring-confirm"

    def test_Change_ToWeekly_TakesTheWeekdayOfItsFirstPayment(self, confirmed):
        base, db, _days = confirmed
        first = today() + timedelta(days=1)

        send(base, "/recurring-edit", cadence="weekly", from_day=first.isoformat())

        new = the_commitment(db).windows[-1]
        assert (new.cadence, new.usual_day, new.usual_month) == ("weekly", first.weekday(), 0)
        assert new.amount_minor == 4137

    @pytest.mark.parametrize(
        ("typed", "said"),
        [
            ({}, "Nothing was changed: nothing on the form differs from what is kept."),
            ({"amount": "45.10"}, "Say the day of the first payment on the new terms."),
            ({"cadence": "yearly"}, "Say the day of the first payment on the new terms."),
            ({"amount": "lots", "from_day": "2999-01-01"}, "That is not an amount"),
            ({"amount": "-4.00", "from_day": "2999-01-01"}, "must be more than nothing"),
            ({"amount": "45.10", "from_day": "soon"}, "A date is written year-month-day"),
            ({"cadence": "daily", "from_day": "2999-01-01"}, "A commitment recurs weekly,"),
            ({"amount": "45.10", "from_day": "2001-01-01"}, "must start after the terms"),
            ({"kind": "optional"}, "A commitment is pulled, scheduled, or a habit."),
        ],
    )
    def test_Change_ThatCannotBeMade_IsRefusedAndWritesNothing(self, confirmed, typed, said):
        base, db, _days = confirmed
        before = the_commitment(db)
        named = {"name": "Films at home"} if typed else {}

        response = send(base, "/recurring-edit", **{**named, **typed})

        assert response.status_code == 400
        assert said in response.text
        assert the_commitment(db) == before


class TestEndingAndTakingBack:
    def test_End_OnADay_SaysTheDayAndOffersNoMoreTerms(self, confirmed):
        base, db, days = confirmed

        response = send(base, "/recurring-end", on_day=days[5].isoformat())

        assert the_commitment(db).ended == days[5]
        fold = kept(response.text)
        assert f"ended {days[5].isoformat()}" in fold.text()
        assert [f["action"] for f in forms_of(fold)] == [
            "/recurring-edit",
            "/recurring-undo",
            "/recurring-remove",
        ]

    def test_End_WithoutADay_IsRefused(self, confirmed):
        base, db, _days = confirmed

        response = send(base, "/recurring-end")

        assert response.status_code == 400
        assert the_commitment(db).ended is None

    def test_Rename_OfAnEndedCommitment_IsStillPossible(self, confirmed):
        base, db, days = confirmed
        send(base, "/recurring-end", on_day=days[5].isoformat())

        response = send(base, "/recurring-edit", name="Films at home")

        assert response.status_code == 200
        assert the_commitment(db).name == "Films at home"

    def test_Remove_OfACommitment_OffersTheSeriesToBeConfirmedAgain(self, confirmed):
        base, db, _days = confirmed

        response = send(base, "/recurring-remove")

        with Store(db) as store:
            assert store.commitments() == []
        assert "you confirmed" not in response.text
        assert confirm_press(row_of(response.text, "quokka"))["action"] == "/recurring-confirm"

    def test_Remove_PressedTwice_IsRefusedTheSecondTime(self, confirmed):
        base, _db, _days = confirmed
        page = shown(base)
        send(base, "/recurring-remove", page=page)

        again = send(base, "/recurring-remove", page=page)

        assert again.status_code == 400
        assert "There is no such commitment" in again.text

    def test_Press_NamingNoCommitment_IsRefused(self, confirmed):
        base, db, _days = confirmed

        response = httpx.post(
            f"{base}/recurring-remove", data={"commitment": "first"}, timeout=60
        )

        assert response.status_code == 400
        assert the_commitment(db).ended is None


class TestUndoingTheLastChange:
    def test_Undo_OfMistypedTerms_PutsBackTheTermsBeforeThem(self, confirmed):
        base, db, days = confirmed
        before = the_commitment(db)
        send(base, "/recurring-edit", amount="451.00", from_day=days[5].isoformat())

        response = send(base, "/recurring-undo")

        assert response.status_code == 200
        assert the_commitment(db) == before
        assert "451.00" not in kept(response.text).text()

    def test_Undo_OfAnEnd_LeavesItRunningOnTheTermsItHad(self, confirmed):
        base, db, days = confirmed
        before = the_commitment(db)
        send(base, "/recurring-end", on_day=days[5].isoformat())

        response = send(base, "/recurring-undo")

        assert response.status_code == 200
        assert the_commitment(db) == before
        assert "ended" not in kept(response.text).text().casefold().split("change,")[0]

    def test_Undo_WhenChangedThenEnded_TakesBackOneAtATimeNewestFirst(self, confirmed):
        base, db, days = confirmed
        send(base, "/recurring-edit", amount="45.10", from_day=days[5].isoformat())
        changed = the_commitment(db)
        send(base, "/recurring-end", on_day=today().isoformat())

        send(base, "/recurring-undo")

        assert the_commitment(db) == changed

    def test_Undo_KeepsANewNameGivenWithTheTerms(self, confirmed):
        base, db, days = confirmed
        send(
            base,
            "/recurring-edit",
            name="Films at home",
            amount="45.10",
            from_day=days[5].isoformat(),
        )

        send(base, "/recurring-undo")

        after = the_commitment(db)
        assert (after.name, len(after.windows)) == ("Films at home", 1)

    def test_Undo_PressedTwiceFromOnePage_TakesBackOnlyTheChangeItNamed(self, confirmed):
        base, db, days = confirmed
        send(base, "/recurring-edit", amount="45.10", from_day=days[4].isoformat())
        once = the_commitment(db)
        send(base, "/recurring-edit", amount="46.10", from_day=days[5].isoformat())
        page = shown(base)
        send(base, "/recurring-undo", page=page)

        again = send(base, "/recurring-undo", page=page)

        assert again.status_code == 400
        assert "That is no longer the last change" in again.text
        assert the_commitment(db) == once

    def test_Undo_WhenNothingHasChangedSinceItWasConfirmed_IsNotOffered(self, confirmed):
        base, _db, _days = confirmed

        assert "/recurring-undo" not in shown(base)

    def test_Undo_SentWithNothingToTakeBack_IsRefusedAndWritesNothing(self, confirmed):
        base, db, _days = confirmed
        before = the_commitment(db)

        response = httpx.post(
            f"{base}/recurring-undo",
            data={"commitment": str(before.id), "last": f"{before.windows[0].id}/"},
            timeout=60,
        )

        assert response.status_code == 400
        assert "nothing to undo" in response.text
        assert the_commitment(db) == before


class TestUndoingWhenThePaymentIsACommitmentAgain:
    """Ended and then declared afresh on the same terms, the payment has a commitment that is
    running. Taking back the end, or terms that replaced those, would leave two for one payment
    and count it twice a month."""

    @staticmethod
    def again(store: Store, first: Commitment) -> None:
        old = first.windows[0]
        store.declare_commitment(
            "Films again",
            kind=first.kind,
            account=first.account,
            direction=first.direction,
            entity_id=first.entity_id,
            name_key=first.name_key,
            from_day=today(),
            to_day=None,
            terms=WindowTerms(
                old.amount_minor, old.currency, old.cadence, old.usual_day, old.usual_month,
                old.tolerance_days, "confirmed",
            ),
        )

    def test_Undo_OfAnEnd_WhenItWasConfirmedAfresh_IsRefusedAndWritesNothing(self, confirmed):
        base, db, days = confirmed
        first = the_commitment(db)
        send(base, "/recurring-end", on_day=days[5].isoformat())
        with Store(db) as store:
            self.again(store, first)
            before = store.commitments()
            with pytest.raises(CommitmentRefused, match="already a commitment"):
                store.undo_commitment_change(first.id, before[0].last_change)

            assert store.commitments() == before

    def test_Undo_OfNewTerms_WhenTheOldOnesAreConfirmedAfresh_IsRefusedAndWritesNothing(
        self, confirmed
    ):
        base, db, days = confirmed
        first = the_commitment(db)
        send(base, "/recurring-edit", amount="45.10", from_day=days[5].isoformat())
        with Store(db) as store:
            self.again(store, first)
            before = store.commitments()
            with pytest.raises(CommitmentRefused, match="already a commitment"):
                store.undo_commitment_change(first.id, before[0].last_change)

            assert store.commitments() == before


class TestUndoingAPaymentConfirmedAsEnded:
    def test_Undo_WhenItWasConfirmedAsOneThatHadEnded_LeavesItRunning(self, confirmed):
        """Pressed "Ended" for a stopped payment that was only late."""
        base, db, days = confirmed
        first = the_commitment(db)
        send(base, "/recurring-remove")
        old = first.windows[0]
        with Store(db) as store:
            store.declare_commitment(
                first.name, kind=first.kind, account=first.account, direction=first.direction,
                entity_id=None, name_key=first.name_key, from_day=old.from_day, to_day=days[5],
                terms=WindowTerms(
                    old.amount_minor, old.currency, old.cadence, old.usual_day, old.usual_month,
                    old.tolerance_days, "confirmed as ended",
                ),
            )

        response = send(base, "/recurring-undo")

        assert response.status_code == 200
        assert the_commitment(db).ended is None


class TestTheMaskedPage:
    def test_Undo_PressedOnTheMaskedPage_IsAnsweredMasked(self, confirmed):
        base, db, days = confirmed
        send(base, "/recurring-edit", amount="45.10", from_day=days[5].isoformat())
        masked = httpx.get(f"{base}/recurring", timeout=60).text

        response = send(base, "/recurring-undo", page=masked)

        assert response.status_code == 200
        assert len(the_commitment(db).windows) == 1
        for page in (masked, response.text):
            assert "quokka" not in page.casefold()
            assert not any(figure in page for figure in ("45.10", "4510", "41.37", "4137"))

    def test_Page_WhenMasked_HoldsNeitherTheNameNorAnAmountAnywhere(self, confirmed):
        base, _db, _days = confirmed

        page = httpx.get(f"{base}/recurring", timeout=60).text

        assert "1 commitment you confirmed" in kept(page).text()
        assert "quokka" not in page.casefold()
        assert "41.37" not in page and "4137" not in page

    def test_Change_MadeOnTheMaskedPage_IsAnsweredMasked(self, confirmed):
        base, db, days = confirmed
        masked = httpx.get(f"{base}/recurring", timeout=60).text

        response = send(
            base, "/recurring-edit", page=masked, amount="45.10", from_day=days[5].isoformat()
        )

        assert response.status_code == 200
        assert the_commitment(db).windows[-1].amount_minor == 4510
        assert "45.10" not in response.text and "quokka" not in response.text.casefold()
