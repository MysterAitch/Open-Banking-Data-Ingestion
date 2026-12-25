"""The trust bar's markup: dates in the `trust` module's own terms, percentages and classes out.

A bar holds nothing but where things are on the shared scale, so it reads the same masked or not.
It names no colour: each class (`b-*`) takes its look from `stylesheet_today`, so light and dark
are a change of tokens, and the bar is `aria-hidden` because the sentence beside it says it in
words (a bar of fill says nothing to a screen reader or in greyscale).

The classes, one rung more solid than the one before, so the ladder reads without colour:
`b-held` a hatch, `b-adds` an outline, `b-lock` a solid. `b-bad` is the red mark, `b-want` the
dashed block for a file wanted, and `b-edge` the arrow at the left edge for history older than the
twelve months drawn (an arrow, because a slice there reads as a very narrow stretch).
"""

from __future__ import annotations

import html
from collections.abc import Sequence
from datetime import date, timedelta

from ..verify.standing_data import ADDS_UP
from ..verify.trust import WINDOW_DAYS, MarkKind, Rung, Trust, month_marks, place, window_start

_STRETCH_CLASS = {Rung.HELD: "b-held", Rung.ADDS_UP: "b-adds", Rung.LOCKED: "b-lock"}
_MARK_CLASS = {
    MarkKind.NOT_ADDING_UP: "b-bad",
    MarkKind.LOCK_CHANGED: "b-bad",
    MarkKind.FILE_WANTED: "b-want",
}


def own_life(
    trust: Trust,
    closed: date,
    today: date,
    held_days: Sequence[date] = (),
    opened: date | None = None,
) -> tuple[date, date] | None:
    """The days an account was in use, where it closed before the shared twelve months begin:
    from the day it opened where that is stated, else from the first day anything is held for
    it (a stretch of trust, or one of `held_days`, the days a source holds), to the day it
    closed. None where it closed inside them, and the shared scale serves. The one answer both
    the account page's strip and Today's archived rows draw their bars over.

    A stated opening wins over an earlier held day: a calendar-year statement covers days
    before the account existed and lists nothing in them, which is coverage of nothing, not
    life - a closed loan's bar began on 1 January for an account opened in May."""
    if closed >= window_start(today):
        return None
    first = (
        opened
        if opened is not None and opened < closed
        else min([stretch.start for stretch in trust.stretches] + list(held_days), default=None)
    )
    if first is None or first >= closed:
        first = closed - timedelta(days=WINDOW_DAYS - 1)
    return first, closed


def ends_html(span: tuple[date, date], css: str) -> str:
    """The two dates a bar on its own span runs between, printed under it once, in the face the
    page's `css` class gives them."""
    return (
        f'<span class="{css}" aria-hidden="true">'
        f"<span>{span[0].isoformat()}</span><span>{span[1].isoformat()}</span></span>"
    )


def percent(value: float) -> str:
    """A place along an axis as a style writes it: one decimal place, never two.

    A figure is written with two decimal places, and a test that a figure is absent searches the
    whole response, attributes included.
    A place written `60.00%` moves with the date, so it met such a test on the day the two
    coincided: one masking test failed on 2026-12-24, and three more were due on 2026-12-26.
    `tests/pages/test_positions_are_not_money_shaped.py` holds every style attribute to this.
    """
    return f"{value:.1f}%"


def _cell(css: str, left: float, width: float) -> str:
    # The width is the distance between the two rounded edges, so a cell that begins where
    # another ends still meets it once both are written to one decimal place.
    start, end = round(left, 1), round(left + width, 1)
    return f'<i class="{css}" style="left:{percent(start)};width:{percent(end - start)}"></i>'


def bar_html(trust: Trust, today: date, span: tuple[date, date] | None = None) -> str:
    """One account's bar on the shared scale, or on the `span` it is given. On a span nothing lies
    earlier than the bar's left edge, so no arrow says so."""
    cells: list[str] = []
    if trust.earlier and span is None:
        cells.append('<i class="b-edge"></i>')
    for stretch in trust.stretches:
        placed = place(stretch.start, stretch.end, today, span)
        if placed is not None:
            cells.append(_cell(_STRETCH_CLASS[stretch.rung], placed.left, placed.width))
    # Marks last, so each is drawn over the stretch beneath it.
    for mark in trust.marks:
        placed = place(mark.start, mark.end, today, span)
        if placed is not None:
            cells.append(_cell(_MARK_CLASS[mark.kind], placed.left, placed.width))
    return f'<span class="bar" aria-hidden="true">{"".join(cells)}</span>'


def source_lane_html(
    held: Sequence[tuple[date, date]],
    wanted: Sequence[tuple[date, date]],
    today: date,
    span: tuple[date, date] | None = None,
) -> str:
    """One source's lane on the shared scale (or the `span` given): the days it holds (`b-src`),
    and the days a file from it is wanted for (`b-want`, dashed). A bare line where it holds
    none."""
    cells = [
        _cell("b-src", placed.left, placed.width)
        for start, end in held
        if (placed := place(start, end, today, span)) is not None
    ]
    cells += [
        _cell("b-want", placed.left, placed.width)
        for start, end in wanted
        if (placed := place(start, end, today, span)) is not None
    ]
    return f'<span class="bar" aria-hidden="true">{"".join(cells)}</span>'


def party_lane_html(
    stated: Sequence[tuple[date, date]],
    described: Sequence[tuple[date, date]],
    today: date,
    span: tuple[date, date] | None = None,
) -> str:
    """The "Party stated" lane on the shared scale (or the `span` given): solid (`b-src`) over the
    days every transaction states its party, hollow and dashed (`b-desc`) over the days any is
    named by its printed description only, and nothing where there are no transactions."""
    cells = [
        _cell(css, placed.left, placed.width)
        for css, runs in (("b-src", stated), ("b-desc", described))
        for start, end in runs
        if (placed := place(start, end, today, span)) is not None
    ]
    return f'<span class="bar" aria-hidden="true">{"".join(cells)}</span>'


_ALT = ' class="alt"'


def axis_html(today: date) -> str:
    """The month names, printed once above a list of bars."""
    # Every other name is marked, and the stylesheet drops the marked ones below the width
    # at which twelve names are wider than the axis.
    names = "".join(
        f'<span{_ALT if index % 2 else ""} style="left:{percent(left)}">'
        f"{html.escape(name)}</span>"
        for index, (name, left) in enumerate(month_marks(today))
    )
    return f'<div class="axis-row"><span class="axis" aria-hidden="true">{names}</span></div>'


def key_html() -> str:
    """What each fill and mark is, who did it, and against what. "Who did it" is the point of the
    key: nothing is vouched for by a person except a locked stretch."""
    adds = ADDS_UP.capitalize()
    entries = (
        (
            "b-lock",
            "Locked in",
            "You accepted it, after it was shown to add up. A later change to it is reported.",
        ),
        (
            "b-adds",
            adds,
            "obdi added the transactions up, and they reach the bank's own known balances. "
            "No person has vouched for it.",
        ),
        ("b-held", "Held", "The transactions are held and nothing has yet added them up."),
        ("k-line", "Nothing held", "Before the account existed, or after its sources stopped."),
        (
            "b-bad",
            "A red mark",
            "The transactions stop adding up here, or a locked stretch changed.",
        ),
        ("b-want", "A dashed block", "A file is wanted for these days."),
        ("b-edge", "An arrow at the left edge", "History from before these twelve months is held."),
        (
            "b-desc",
            "Party stated",
            "Solid where every transaction carries the other party's name from its source; "
            "dashed where any is named by its printed description only.",
        ),
    )
    items = "".join(
        f'<li><span class="key {css}"></span><b>{html.escape(name)}</b>: {html.escape(means)}</li>'
        for css, name, means in entries
    )
    return (
        f'<ul class="keylist">{items}</ul>'
        "<p>Every bar runs over the same twelve months and ends today.</p>"
    )
