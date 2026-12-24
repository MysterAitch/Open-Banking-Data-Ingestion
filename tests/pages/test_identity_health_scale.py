"""Identity health at the length of a real household's report, in a real browser, on a phone.

The page is four reports, three of them many lines of counts as text.
Served as one run of text it was 9.7 screens of 800 px over three invented accounts (2026-12-24),
with little to say where one report ended and the next began.
Each text report is a closed fold under the name of what it counts, so the page as served is the
list of reports, and one is read by opening it.

The reports here are sixty lines each, which is longer than the three-account store's.
The allowance sits a little above the measurement with every fold closed, recorded beside it.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import HTTPServer
from typing import Any

import httpx
import pytest

from obdi.ingest.connections import ConnectionStore
from obdi.pages.web import AuthorisationSession, ConnectionHandler, Report, WebConfig
from obdi.verify.statement_listing_measure import StatementListingReport
from page_dom import Node, elements, parse
from test_phone_layout import sync_api

SCREEN = 800
#: Measured 1.21 screens with all four folds closed (2026-12-24); the same three text reports as
#: one run of text, with no fourth report, were 6.60 screens.
#: A closed fold is one line whatever it holds, so the figure does not grow with the store.
IDENTITY_HEALTH_SCREENS = 1.5
LINES = 60
#: The page's own heading asks whether a payment is counted twice; the first fold is what answers.
COUNTS = "Each source's count against the transactions held"


def report(name: str) -> str:
    return "\n".join(f"{name} line {n}: counted and compared" for n in range(LINES))


def served(tmp_path, **hooks: Any) -> str:
    config = WebConfig(
        client_id="client-1",
        client_secret="tlcs_live_abcdefghij1234567890",
        redirect_uri="https://obdi.example.com/callback",
        connection_store=ConnectionStore(tmp_path / "c.json"),
        **hooks,
    )
    handler = type(
        "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
    )
    httpd = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        return httpx.get(f"http://127.0.0.1:{httpd.server_port}/identity-health").text
    finally:
        httpd.shutdown()


def every_report(tmp_path) -> str:
    return served(
        tmp_path,
        identity_health_text=lambda: report("identity"),
        movement_completeness_text=lambda: report("movement"),
        statement_listing_report=StatementListingReport,
        exact_rules_text=lambda: report("exact"),
    )


def fold_of(node: Node) -> Node | None:
    return next((a for a in node.ancestors() if a.tag == "details"), None)


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    with sync_api.sync_playwright() as playwright:
        try:
            launched = playwright.chromium.launch()
        except sync_api.Error as exc:
            pytest.skip(f"no browser available: {exc}")
        yield launched
        launched.close()


class TestEachReportIsAFold:
    def test_Page_WithEveryReportWired_HoldsEachReportInAClosedFoldOfItsOwn(self, tmp_path):
        page = parse(every_report(tmp_path))

        folds = [fold_of(block) for block in elements(page, "pre")]

        assert len(folds) == 3
        assert all(fold is not None and "open" not in fold.attrs for fold in folds)
        assert len({id(fold) for fold in folds}) == 3

    def test_Page_WithEveryReportWired_NamesEachFoldByTheQuestionItsReportAnswers(self, tmp_path):
        page = parse(every_report(tmp_path))

        named = [summary.text() for summary in elements(page, "summary")]

        assert named == [COUNTS, "Movements", "Statements by what they list", "Exact rules"]

    def test_Page_WithEveryReportWired_ServesEveryFoldClosed(self, tmp_path):
        page = parse(every_report(tmp_path))

        folds = list(elements(page, "details"))

        assert len(folds) == 4
        assert not any("open" in fold.attrs for fold in folds)

    def test_Page_WithEveryReportWired_StillCarriesEveryLineOfEveryReport(self, tmp_path):
        page = every_report(tmp_path)

        for name in ("identity", "movement", "exact"):
            assert page.count(f"{name} line ") == LINES

    def test_Page_WithOnlyTheIdentityReportWired_HasOneFoldAndNoEmptyOnes(self, tmp_path):
        page = parse(served(tmp_path, identity_health_text=lambda: report("identity")))

        assert [s.text() for s in elements(page, "summary")] == [COUNTS]

    def test_Page_WhenAReportFails_SaysSoAndServesNoFold(self, tmp_path):
        def fails() -> str:
            raise RuntimeError("the store could not be read")

        page = parse(served(tmp_path, identity_health_text=fails))

        assert "the store could not be read" in page.text()
        assert list(elements(page, "details")) == []


class TestAFaultIsNeverBehindAClosedFold:
    """Today sends the reader here when a report names a fault, so the fold that holds it is
    open on arrival and its name says how many; a report with nothing to look at stays closed."""

    def faulty(self, tmp_path, movement_faults: int | None) -> Node:
        return parse(
            served(
                tmp_path,
                identity_health_text=lambda: Report(report("identity"), 0),
                movement_completeness_text=lambda: Report(report("movement"), movement_faults),
                exact_rules_text=lambda: report("exact"),
            )
        )

    def test_Fold_WhenItsReportNamesTwoFaults_IsOpenAndSaysTwoToLookAt(self, tmp_path):
        folds = list(elements(self.faulty(tmp_path, 2), "details"))

        assert [("open" in fold.attrs) for fold in folds] == [False, True, False]
        assert [s.text() for s in elements(folds[1], "summary")] == ["Movements - 2 to look at"]

    def test_Fold_WhenItsReportNamesOneFault_SaysOneToLookAt(self, tmp_path):
        folds = list(elements(self.faulty(tmp_path, 1), "details"))

        assert [s.text() for s in elements(folds[1], "summary")] == ["Movements - 1 to look at"]

    def test_Fold_WhenItsReportNamesNoFault_IsClosedAndItsNameIsBare(self, tmp_path):
        folds = list(elements(self.faulty(tmp_path, 0), "details"))

        assert not any("open" in fold.attrs for fold in folds)
        assert [s.text() for s in elements(folds[1], "summary")] == ["Movements"]

    def test_Fold_WhenItsReportCannotCountFaults_IsClosedAndClaimsNothing(self, tmp_path):
        folds = list(elements(self.faulty(tmp_path, None), "details"))

        assert not any("open" in fold.attrs for fold in folds)
        assert [s.text() for s in elements(folds[1], "summary")] == ["Movements"]


class TestFitsAPhone:
    def test_Page_WithSixtyLineReports_AndEveryFoldClosed_IsWithinItsBudget(
        self, tmp_path, browser: Any
    ) -> None:
        tab = browser.new_page(viewport={"width": 390, "height": SCREEN})
        try:
            tab.set_content(every_report(tmp_path))
            height = float(tab.evaluate("document.documentElement.scrollHeight"))
            width = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            sideways = float(tab.evaluate(width))
        finally:
            tab.close()

        assert sideways <= 0
        assert height <= IDENTITY_HEALTH_SCREENS * SCREEN, (
            f"{height}px is {height / SCREEN:.2f} screens"
        )
