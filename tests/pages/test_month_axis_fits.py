"""The month names above a list of bars never print over one another, whatever the day or width.

Twelve names of about 27 px each need about 320 px, and the axis is 288 px wide in a 320 px
window: six pairs overlapped on Today there (measured 2026-12-25).
Below a width the names cannot fit, every other one is not shown, as the narrower strips on the
account and Bring in pages already name every other month.

The axis is drawn inside the application's own page and stylesheet, for the first, the middle,
and the last day of each month of a year, so a month's length and the partial first month are
both met.

Scenarios, each decided before the first run:

  1  At 320 px, on every day tried, no two names that are shown overlap, and at least five are
     shown.
  2  At 390 px, on every day tried, every name the axis holds is shown and none overlap.
  3  At 320 px a name that is not shown takes no room: it is not merely made invisible.
"""

from __future__ import annotations

import calendar
from datetime import date
from itertools import pairwise
from typing import Any

import pytest

from obdi.pages.callback import render_page
from obdi.pages.trust_bar import axis_html
from obdi.verify.trust import month_marks
from test_declare_account_scale import browser  # noqa: F401

DAYS = [
    date(2026, month, day)
    for month in range(1, 13)
    for day in (1, 15, calendar.monthrange(2026, month)[1])
]
#: Either side of the width at which the stylesheet changes what is shown (384 and 385), and
#: other widths between 320 and 390.
#: The rule first changed at 352 px and was held at 320 and 390 only: at 353 px two days of
#: the year still overlapped (2026-05-01 and 2026-11-01), which these widths found. It then
#: changed at 360 px, which fitted this project's Windows typeface and not a wider one: on a
#: Linux runner's default all twelve names overlapped at 360 px on every day and at 375 px
#: on two (2026-12-25), and fitted from 384 px.
BETWEEN = (340, 353, 360, 375, 384, 385)
SHOWN = """() => [...document.querySelectorAll('.axis > span')]
  .filter(s => s.getClientRects().length > 0)
  .map(s => { const r = s.getBoundingClientRect(); return [s.textContent, r.left, r.right]; })"""


def shown_at(browser: Any, day: date, width: int) -> list[tuple[str, float, float]]:  # noqa: F811
    tab = browser.new_page(viewport={"width": width, "height": 800})
    try:
        tab.set_content(render_page("Today", axis_html(day)).decode("utf-8"))
        return [(name, left, right) for name, left, right in tab.evaluate(SHOWN)]
    finally:
        tab.close()


def overlapping(labels: list[tuple[str, float, float]]) -> list[str]:
    return [f"{a[0]}/{b[0]}" for a, b in pairwise(labels) if b[1] < a[2]]


@pytest.mark.parametrize("day", DAYS, ids=lambda day: day.isoformat())
class TestOnEveryDayOfAYear:
    def test_Axis_At320Pixels_ShowsAtLeastFiveNamesAndNoneOverlap(self, browser: Any, day: date):  # noqa: F811
        labels = shown_at(browser, day, 320)

        assert overlapping(labels) == []
        assert len(labels) >= 5

    def test_Axis_At390Pixels_ShowsEveryNameAndNoneOverlap(self, browser: Any, day: date):  # noqa: F811
        labels = shown_at(browser, day, 390)

        assert overlapping(labels) == []
        assert [name for name, _, _ in labels] == [name for name, _ in month_marks(day)]

    @pytest.mark.parametrize("width", BETWEEN)
    def test_Axis_AtTheWidthsBetween_ShowsNoNamesThatOverlap(
        self, browser: Any, day: date, width: int  # noqa: F811
    ):
        assert overlapping(shown_at(browser, day, width)) == []


def test_Axis_At320Pixels_ANameNotShownTakesNoRoom(browser: Any):  # noqa: F811
    day = date(2026, 12, 25)

    shown = shown_at(browser, day, 320)

    assert 0 < len(shown) < len(month_marks(day))
