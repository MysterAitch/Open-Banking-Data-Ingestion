"""The form that declares or edits an account, at the length a phone shows it.

The form was 3.5 screens of 800 px at 390 px wide (2026-12-24).
Two things made it long that are not what the form asks: a line of explanation for each of the
eleven kinds, printed in full under the choice, and the five fields that add a rate or a limit,
which most accounts never have.
Each is a closed fold under the name of what it holds, and every field the form always asks for
stays outside any fold.

Scenarios, each decided before the first run:

  1  Every kind's line of explanation is still served, inside one closed fold named
     "What each kind means".
  2  The five fields that add a window are inside one closed fold named "Add a rate or a limit".
  3  The reference, the display name, the kind, the parent, and the two dates are in no fold.
  4  On the edit form of an account with a limit and a rate, the two windows it has are listed
     outside any fold: what is declared is seen without opening anything.
  5  A window sent from the fold's fields is added, as it was before the fold.
  6  The declare form fits its allowance on a phone and does not scroll sideways.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest

from obdi.ingest.accounts import AccountRecord, AccountRef, LimitWindow, RateWindow
from obdi.pages.web_accounts import ACCOUNT_KINDS
from page_dom import Node, elements, parse
from test_account_pages import lab  # noqa: F401
from test_phone_layout import sync_api

SCREEN = 800
#: Measured 1.76 screens with both folds closed (2026-12-25); 3.47 with neither.
DECLARE_SCREENS = 2.0
KINDS = "What each kind means"
ADD = "Add a rate or a limit"
ALWAYS_ASKED = ("ref", "label", "kind", "kind_other", "parent", "opened", "closed")
ADDS_A_WINDOW = ("window_term", "window_kind", "window_figure", "window_from", "window_to")


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    with sync_api.sync_playwright() as playwright:
        try:
            launched = playwright.chromium.launch()
        except sync_api.Error as exc:
            pytest.skip(f"no browser available: {exc}")
        yield launched
        launched.close()


def fold_of(node: Node) -> Node | None:
    return next((a for a in node.ancestors() if a.tag == "details"), None)


def summary_of(fold: Node) -> str:
    return next(elements(fold, "summary")).text().strip()


def field(root: Node, name: str) -> Node:
    (found,) = [
        n for n in elements(root, "input", "select") if n.attrs.get("name") == name
    ]
    return found


class TestWhatTheFormFolds:
    def test_Form_EveryKindsLine_IsServedInsideOneClosedFold(self, lab):  # noqa: F811
        root = parse(lab.get("/declare-account").text)

        (listed,) = [ul for ul in elements(root, "ul") if "kinds" in ul.classes]
        said = listed.text()
        fold = fold_of(listed)

        assert all(name in said and line in said for name, line in ACCOUNT_KINDS)
        assert fold is not None and "open" not in fold.attrs
        assert summary_of(fold) == KINDS

    def test_Form_TheFieldsThatAddAWindow_AreInsideOneClosedFold(self, lab):  # noqa: F811
        root = parse(lab.get("/declare-account").text)

        folds = [fold_of(field(root, name)) for name in ADDS_A_WINDOW]

        assert all(fold is not None and fold is folds[0] for fold in folds)
        assert folds[0] is not None and "open" not in folds[0].attrs
        assert summary_of(folds[0]) == ADD

    def test_Form_EveryFieldItAlwaysAsksFor_IsInNoFold(self, lab):  # noqa: F811
        root = parse(lab.get("/declare-account").text)

        assert [name for name in ALWAYS_ASKED if fold_of(field(root, name)) is not None] == []


class TestWhatIsDeclaredStaysInSight:
    def card(self) -> AccountRecord:
        return AccountRecord(
            ref=AccountRef("halifax-clarity"),
            label="Halifax Clarity",
            limits=(LimitWindow("credit", date(2025, 7, 1), None, 500000),),
            rates=(RateWindow("purchase", date(2025, 7, 1), None, 22.45),),
        )

    def test_EditForm_OfAnAccountWithALimitAndARate_ListsBothOutsideAnyFold(self, lab):  # noqa: F811
        lab.declare(self.card())
        root = parse(lab.get("/edit-account", ref="halifax-clarity").text)

        (listed,) = [ul for ul in elements(root, "ul") if "windows" in ul.classes]

        assert len([li for li in listed.children if isinstance(li, Node) and li.tag == "li"]) == 2
        assert fold_of(listed) is None

    def test_Save_WithAWindowInTheFoldsFields_AddsIt(self, lab):  # noqa: F811
        lab.declare(AccountRecord(ref=AccountRef("halifax-clarity"), label="Halifax Clarity"))

        lab.post(
            "/save-account",
            {
                "original_ref": "halifax-clarity",
                "ref": "halifax-clarity",
                "label": "Halifax Clarity",
                "window_count": "0",
                "window_term": "limit",
                "window_kind": "credit",
                "window_figure": "5000.00",
                "window_from": "2025-07-01",
                "window_to": "",
            },
        )

        stored = lab.declared_ref("halifax-clarity")
        assert stored is not None
        assert stored.limits == (LimitWindow("credit", date(2025, 7, 1), None, 500000),)


class TestFitsAPhone:
    def test_DeclareForm_WithBothFoldsClosed_IsWithinItsBudget(self, lab, browser: Any):  # noqa: F811
        tab = browser.new_page(viewport={"width": 390, "height": SCREEN})
        try:
            tab.set_content(lab.get("/declare-account").text)
            height = float(tab.evaluate("document.documentElement.scrollHeight"))
            width = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            sideways = float(tab.evaluate(width))
        finally:
            tab.close()

        assert sideways <= 0
        assert height <= DECLARE_SCREENS * SCREEN, f"{height}px is {height / SCREEN:.2f} screens"
