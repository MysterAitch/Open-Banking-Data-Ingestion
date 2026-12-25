"""The wider-face plugin sets pages in the face it names, and does nothing unless asked.

`wider_face` is for measuring (its own header says what and why); these hold the two things a
measurement with it rests on: that a page opened through it really is set in the named face,
and that the ordinary suite, which imports nothing from it, is not.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

import wider_face
from obdi.pages.web import render_page

sync_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def browser() -> Iterator[object]:
    with sync_api.sync_playwright() as playwright:
        try:
            launched = playwright.chromium.launch()
        except sync_api.Error as exc:
            pytest.skip(f"no browser available: {exc}")
        yield launched
        launched.close()


def _faces(page) -> dict[str, str]:
    return dict(
        page.evaluate(
            """() => Object.fromEntries(['body', 'h3', 'button'].map(
                 s => [s, getComputedStyle(document.querySelector(s)).fontFamily]))"""
        )
    )


PAGE = render_page("t", "<h3>A heading</h3><p>Prose.</p><button>Press</button>").decode()


def test_WiderFace_WhenItsRuleIsOnAPage_SetsProseHeadingsAndButtonsInTheNamedFace(browser):
    page = browser.new_page()
    try:
        page.set_content(PAGE)
        page.evaluate(wider_face.rule_for("Verdana"))
        assert set(_faces(page).values()) == {"Verdana"}
    finally:
        page.close()


def test_WiderFace_WhenItsRuleIsNotOnAPage_LeavesThePagesOwnFaces(browser):
    page = browser.new_page()
    try:
        page.set_content(PAGE)
        assert "Verdana" not in "".join(_faces(page).values())
    finally:
        page.close()


def test_WiderFace_WhenOnlyImported_DoesNotChangeHowABrowserOpensAPage(pytestconfig):
    """The plugin changes the browser in `pytest_configure`, which runs only under `-p`: a
    module that changed it on import would set every test's pages in the wider face from the
    moment this file was collected."""
    if pytestconfig.pluginmanager.has_plugin("wider_face"):
        pytest.skip("the plugin is loaded for this run, which is the case this is not about")
    assert sync_api.Browser.new_page.__module__.startswith("playwright")
    assert sync_api.Browser.new_context.__module__.startswith("playwright")
