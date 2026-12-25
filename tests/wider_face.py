"""Run the browser tests with every page set in a wider typeface than this machine's own.

Loaded on demand (`-p wider_face`), for measuring and not for the ordinary suite:

    python -m pytest -p wider_face tests/pages/test_account_page_scale.py
    WIDER_FACE=Georgia WIDER_MONO="'Lucida Console'" python -m pytest -p wider_face ...

WHY. The pages name the system's typeface, so a label's width and a page's height are
whatever the machine's face makes them, and the tests that measure a rendered page were all
written on one machine. On a hosted runner 29 of them failed that passed here, and nothing
about a failure says whether the page is at fault or the budget was measured too tightly.
Run here in a wider face, 21 of the 29 failed the same way, and eight of those were faults
in the pages (a chip no narrower than its longest word; a link's reach worked out from its
line's height). The runner takes ten minutes a run and shows one line a failure; this shows
the same failures in seconds, with a page that can be opened and looked at.

WHAT IT IS NOT. Verdana is wider than the runner's face was, so it fails things the runner
passes; a failure under it is a question about the page, not a verdict. It proves nothing
about a machine it has not run on.

Every page a test opens has the face put on the stylesheet's `--sans` and `--serif` tokens
and on form controls, which take their face from the system and not from the page, and a
wider fixed-width face put on `--mono` and on code. That
includes a page a test writes into the browser itself (`set_content`): the first version
reached only fetched pages, and seven failures on the Actual page were recorded as "did
not reproduce" when they had not been measured.
"""

from __future__ import annotations

import os
from typing import Any

#: Installed with Windows and macOS, and about a sixth wider than Segoe UI at the same size.
DEFAULT = "Verdana"


#: The fixed-width face: three fifths of its size a character, as DejaVu Sans Mono is, where
#: Consolas is a little over half. Times and references are set in it and never break, so a
#: page measured only in a wider proportional face passed here and was 326px wide in 320 on
#: the runner.
DEFAULT_MONO = "'Courier New'"


def rule_for(face: str, mono: str = DEFAULT_MONO) -> str:
    """A script that sets the page it runs in in `face`, and its fixed-width text in `mono`,
    now or as soon as it has a head."""
    css = (
        f":root {{ --sans: {face} !important; --serif: {face} !important; "
        f"--mono: {mono} !important; }} "
        f"body, button, input, select, textarea {{ font-family: {face} !important; }} "
        f"code, pre, kbd, samp, .mono {{ font-family: {mono} !important; }}"
    )
    return (
        "(() => { const add = () => { const s = document.createElement('style'); "
        f"s.textContent = {css!r}; document.head.appendChild(s); }}; "
        "if (document.head) add(); else document.addEventListener('DOMContentLoaded', add); })()"
    )


def pytest_configure(config: Any) -> None:
    from playwright.sync_api import Browser, Page

    script = rule_for(
        os.environ.get("WIDER_FACE", DEFAULT), os.environ.get("WIDER_MONO", DEFAULT_MONO)
    )
    new_context, new_page = Browser.new_context, Browser.new_page

    def context_in_the_face(self: Any, *args: Any, **kwargs: Any) -> Any:
        context = new_context(self, *args, **kwargs)
        context.add_init_script(script)
        return context

    def page_in_the_face(self: Any, *args: Any, **kwargs: Any) -> Any:
        page = new_page(self, *args, **kwargs)
        page.add_init_script(script)
        return page

    def content_in_the_face(self: Any, *args: Any, **kwargs: Any) -> Any:
        # A page written into the browser replaces the document the rule was added to.
        result = set_content(self, *args, **kwargs)
        self.evaluate(script)
        return result

    set_content = Page.set_content
    setattr(Browser, "new_context", context_in_the_face)  # noqa: B010
    setattr(Browser, "new_page", page_in_the_face)  # noqa: B010
    setattr(Page, "set_content", content_in_the_face)  # noqa: B010
