"""No style attribute holds a number in the shape of a money figure.

A figure is written with two decimal places, and a test that a figure is absent searches the
whole response for it: text, attributes, and stylesheet.
A bar's place on a time axis was written `left:60.00%` and moves with the date, so it met such a
test on the day the two coincided, with no change to the page: a masking test that looked for
"60.00" failed on 2026-12-24, and three that looked for "20.00" were due to fail on 2026-12-26.
`trust_bar.percent` is where a place is written.

What this does not hold: a masked amount keeps the shape of the figure it hides, by design, and
a timing printed to two places on a diagnostic page varies by run and not by date.

Scenarios, each decided before the first run:

  1  Every page of the walk over the invented store, as first served: no style attribute holds
     a number with exactly two decimal places. The walk reads over a hundred style attributes
     that place something by a percentage, so the answer is about bars that were drawn.
  2  The reader used for (1) finds a two-decimal number in a style attribute, and passes over a
     one-decimal one, a whole one, and a two-decimal number that is text.
"""

from __future__ import annotations

import re

from page_walk import household, household_served, invented, served, walked_pages  # noqa: F401

STYLE = re.compile(r'style="([^"]*)"')
MONEY_SHAPED = re.compile(r"(?<![\d.])\d+\.\d\d(?![\d.])")
PLACED = re.compile(r"(?:left|width):[\d.]+%")


def money_shaped_styles(page: str) -> list[str]:
    """Each style attribute holding a number with exactly two decimal places."""
    return [style for style in STYLE.findall(page) if MONEY_SHAPED.search(style)]


class TestTheReader:
    def test_Reader_FindsATwoDecimalNumberInAStyleAttribute(self):
        assert money_shaped_styles('<i style="left:60.00%;width:3.0%"></i>') == [
            "left:60.00%;width:3.0%"
        ]

    def test_Reader_PassesOverOneDecimalAWholeNumberAndTextOutsideAStyle(self):
        assert money_shaped_styles('<i style="left:60.0%;width:100%"></i>') == []
        assert money_shaped_styles("<p>12.50</p>") == []


class TestEveryWalkedPage:
    def test_Page_AsFirstServed_PlacesNothingToTwoDecimalPlaces(self, walked_pages):  # noqa: F811
        # Digits are replaced before anything is reported, so a failure never prints a number.
        found = sorted(
            {
                f"{re.sub(r'[0-9]+', 'N', style)} on {url.split('?')[0]}"
                for url, page in walked_pages.items()
                for style in money_shaped_styles(page)
            }
        )

        assert found == []

    def test_Walk_ReadsBarsThatWereDrawn(self, walked_pages):  # noqa: F811
        placed = sum(
            len(PLACED.findall(style))
            for page in walked_pages.values()
            for style in STYLE.findall(page)
        )

        assert placed > 100, "the walk drew too few bars for the answer above to mean anything"
