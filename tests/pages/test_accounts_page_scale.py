"""The Accounts page, at the length a phone shows it apart from the accounts themselves.

The page is a list of accounts, which grows with the household, and a fixed part around it.
The fixed part was 2.7 screens of 800 px at 390 px wide while six accounts waited to be declared
(2026-12-25), for three reasons that are not the list:
the accounts waiting were listed a second time above the button that declares them,
the page explained the balance-only kind, which the declare form's own glossary explains,
and it defined "declared" twice.
What is measured is the page less its account cards, so the allowance holds for any household.

Scenarios, each decided before the first run:

  1  With six accounts waiting, what each will be declared as is in one closed fold whose
     summary gives the count, and all six are named in it.
  2  The button that declares them is in no fold.
  3  The balance-only kind is explained on the declare form and not on the Accounts page.
  4  With accounts waiting, the page less its cards fits its allowance and does not scroll
     sideways.
  5  With every account declared, the page less its cards fits a smaller allowance.
"""

from __future__ import annotations

from typing import Any

from obdi.pages.web_accounts import ACCOUNT_KINDS, BALANCE_ONLY_KIND
from page_dom import elements, parse
from test_declare_account_scale import browser, fold_of, summary_of  # noqa: F401
from test_known_accounts import HELD_UNDECLARED, lab, shown_refs  # noqa: F401

SCREEN = 800
#: Measured 1.82 screens less the cards with six accounts waiting (2026-12-25); 2.69 before.
WAITING_SCREENS = 2.0
#: Measured 1.45 screens less the cards with every account declared (2026-12-25); 1.73 before.
DECLARED_SCREENS = 1.6
LESS_CARDS = (
    "document.documentElement.scrollHeight - "
    "[...document.querySelectorAll('[id^=\"account-\"]')]"
    ".reduce((sum, card) => sum + card.offsetHeight, 0)"
)
SIDEWAYS = "document.documentElement.scrollWidth - document.documentElement.clientWidth"


def measured(browser: Any, page: str) -> tuple[float, float]:  # noqa: F811
    tab = browser.new_page(viewport={"width": 390, "height": SCREEN})
    try:
        tab.set_content(page)
        return float(tab.evaluate(LESS_CARDS)), float(tab.evaluate(SIDEWAYS))
    finally:
        tab.close()


class TestWhatWaitsToBeDeclared:
    def test_Page_WithSixAccountsWaiting_NamesEachInOneClosedFoldThatGivesTheCount(self, lab):  # noqa: F811
        root = parse(lab.get("/accounts").text)

        (form,) = [f for f in elements(root, "form") if f.attrs.get("action") == "/declare-known"]
        (fold,) = [
            d for d in elements(root, "details") if "be declared as" in summary_of(d)
        ]
        said = fold.text()

        assert "open" not in fold.attrs
        assert summary_of(fold) == "What each will be declared as (6)"
        assert [ref for ref in sorted(HELD_UNDECLARED) if ref not in said] == []
        assert fold_of(form) is None

    def test_Page_WithSixAccountsWaiting_OffersTheButtonInNoFold(self, lab):  # noqa: F811
        root = parse(lab.get("/accounts").text)

        (button,) = [b for b in elements(root, "button") if "Declare these 6" in b.text()]

        assert fold_of(button) is None


class TestWhatTheFormExplains:
    def test_BalanceOnlyKind_IsExplainedOnTheDeclareFormAndNotOnTheAccountsPage(self, lab):  # noqa: F811
        (line,) = [line for name, line in ACCOUNT_KINDS if name == BALANCE_ONLY_KIND]

        assert line in parse(lab.get("/declare-account").text).text()
        assert BALANCE_ONLY_KIND not in parse(lab.get("/accounts").text).text()


class TestFitsAPhone:
    def test_Page_WithAccountsWaiting_LessItsCardsIsWithinItsBudget(self, lab, browser: Any):  # noqa: F811
        height, sideways = measured(browser, lab.get("/accounts").text)

        assert sideways <= 0
        assert height <= WAITING_SCREENS * SCREEN, f"{height}px is {height / SCREEN:.2f} screens"

    def test_Page_WithEveryAccountDeclared_LessItsCardsIsWithinASmallerBudget(
        self, lab, browser: Any  # noqa: F811
    ):
        lab.post("/declare-known", {"ref": shown_refs(lab.get("/accounts").text)})
        page = lab.get("/accounts").text
        assert "not declared" not in parse(page).text()

        height, sideways = measured(browser, page)

        assert sideways <= 0
        assert height <= DECLARED_SCREENS * SCREEN, f"{height}px is {height / SCREEN:.2f} screens"
