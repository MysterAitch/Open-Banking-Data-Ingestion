"""The wider-face plugin sets pages in the face it names, and does nothing unless asked.

`wider_face` is for measuring (its own header says what and why); these hold the two things a
measurement with it rests on: that a page opened through it really is set in the named face,
and that the ordinary suite, which imports nothing from it, is not.
"""

from __future__ import annotations

import os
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


def test_WiderFace_WhenItsRuleIsOnAPage_SetsFixedWidthTextInTheWiderFixedWidthFace(browser):
    """A time or a reference is fixed-width and set never to break, so it is what a wider
    machine overflows first; the first version of the rule left it in this machine's face."""
    page = browser.new_page()
    try:
        page.set_content(
            render_page("t", '<p><code>ref</code> <span class="mono">10:00</span></p>').decode()
        )
        page.evaluate(wider_face.rule_for("Verdana", "'Courier New'"))
        faces = page.evaluate(
            """() => ['main code', 'main .mono'].map(
                 s => getComputedStyle(document.querySelector(s)).fontFamily)"""
        )
        assert faces == ['"Courier New"', '"Courier New"']
    finally:
        page.close()


def test_WiderFace_WhenATestWritesItsPageIntoTheBrowser_IsInTheFaceOnlyIfThePluginIsLoaded(
    browser, pytestconfig
):
    """Both halves in one test, because which one runs depends on how pytest was started: the
    ordinary suite must leave the page alone, and a run under `-p wider_face` must reach a
    page that was written and not fetched (it did not at first, and seven failures were
    recorded as not reproducing that had not been measured)."""
    loaded = pytestconfig.pluginmanager.has_plugin("wider_face")
    page = browser.new_page()
    try:
        page.set_content(PAGE)
        faces = set(_faces(page).values())
    finally:
        page.close()
    if loaded:
        assert faces == {os.environ.get("WIDER_FACE", wider_face.DEFAULT)}
    else:
        assert "Verdana" not in "".join(faces)


def test_WiderFace_WhenOnlyImported_DoesNotChangeHowABrowserOpensAPage(pytestconfig):
    """The plugin changes the browser in `pytest_configure`, which runs only under `-p`: a
    module that changed it on import would set every test's pages in the wider face from the
    moment this file was collected."""
    if pytestconfig.pluginmanager.has_plugin("wider_face"):
        pytest.skip("the plugin is loaded for this run, which is the case this is not about")
    assert sync_api.Browser.new_page.__module__.startswith("playwright")
    assert sync_api.Browser.new_context.__module__.startswith("playwright")
