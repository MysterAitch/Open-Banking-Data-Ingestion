"""The Position page says what it leaves out once, and at a length held on a named household.

The page said that an account is left out of the net worth four times over:
a warning under the figure, a paragraph on the provisional total, a count under each of the four
totals, and the section that lists the account.
The section owns it; the warning under the figure is one line that leads there.
The masked page's opening note is two sentences, not four lines.

The length is measured over `test_position_page.household`: five accounts of which one has no
opening balance, and two assets.
The account bars and the asset lines grow with a household, so the allowance is that household's
and no other's.

Scenarios, each decided before the first run:

  1  With one account left out, the warning under the net worth gives the count and links to
     the section that lists it, and the link's target exists.
  2  What being left out means ("no balance, subtotal, or net worth") is said once on the page.
  3  With every account counted there is no warning, no link, and no section.
  4  The household has no card, so "Owed" has no account to count: the page says it applies
     to no account, and never "of 0 accounts".
  5  The masked page for the household fits its allowance and does not scroll sideways.
"""

from __future__ import annotations

from typing import Any

from obdi.ingest.store import Store
from page_dom import elements, parse
from test_declare_account_scale import browser  # noqa: F401
from test_position_page import every_account_counted, lab  # noqa: F401

SCREEN = 800
#: Measured 4.35 screens (2026-12-25); 4.53 before.
#: The allowance is a ceiling on growth with room for another machine's fonts, so it does not
#: tell the two apart: the tests of what is said once do.
HOUSEHOLD_SCREENS = 4.6
LEFT_OUT = "left-out"
MEANS = "no balance, subtotal, or net worth"


class TestWhatIsLeftOutIsSaidOnce:
    def test_Headline_WithOneAccountLeftOut_GivesTheCountAndLinksToItsSection(self, lab):  # noqa: F811
        root = parse(lab.get().text)

        (warning,) = [
            p for p in elements(root, "p") if "is not counted" in p.text() and "warn" in p.classes
        ]
        links = [a.attrs.get("href") for a in elements(warning, "a")]
        (target,) = [h for h in elements(root, "h2") if h.attrs.get("id") == LEFT_OUT]

        assert "1 account is not counted" in warning.text()
        assert links == [f"#{LEFT_OUT}"]
        assert target.text().strip() == "Left out: no opening balance"

    def test_Page_WithOneAccountLeftOut_SaysWhatThatMeansOnce(self, lab):  # noqa: F811
        said = parse(lab.get().text).text()

        assert said.count(MEANS) == 1
        assert said.count("every subtotal") == 0

    def test_Page_WithEveryAccountCounted_HasNoWarningNoLinkAndNoSection(self, lab):  # noqa: F811
        with Store(lab.db) as store:
            every_account_counted(store)
        page = lab.get().text
        root = parse(page)

        said = root.text()
        assert "is not counted" not in said and "are not counted" not in said
        assert f"#{LEFT_OUT}" not in page
        assert [h for h in elements(root, "h2") if h.attrs.get("id") == LEFT_OUT] == []


class TestAFigureWithNoAccountToCount:
    def test_Owed_WhenTheHouseholdHasNoCard_SaysItAppliesToNoAccountAndCountsNoneOfNone(
        self, lab  # noqa: F811
    ):
        said = " ".join(parse(lab.get().text).text().split())

        assert "Owed applies to no account held." in said
        assert "of 0 accounts" not in said


class TestFitsAPhone:
    def test_MaskedPage_ForTheHousehold_IsWithinItsBudget(self, lab, browser: Any):  # noqa: F811
        tab = browser.new_page(viewport={"width": 390, "height": SCREEN})
        try:
            tab.set_content(lab.get().text)
            height = float(tab.evaluate("document.documentElement.scrollHeight"))
            width = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            sideways = float(tab.evaluate(width))
        finally:
            tab.close()

        assert sideways <= 0
        assert height <= HOUSEHOLD_SCREENS * SCREEN, f"{height}px is {height / SCREEN:.2f} screens"
