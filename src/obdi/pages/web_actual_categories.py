"""Sending categories and splits to Actual: the two presses, and what each result says.

The first press counts what would change and changes nothing; the second is offered on that
count, names it, and may change no more than it (`applier/categories.mjs` holds the rule and
what it refuses). Never part of the scheduled push, which promises that what is already in
Actual wins and runs with nobody watching.

Counts only: a category's name is what a payment was for, so none is shown on a GET.
"""

from __future__ import annotations

import html
from collections.abc import Sequence

from ..core.plural import agree, plural
from ..export.actual_audit import count_of
from ..export.actual_verdict import newest

ROUTE = "/categories-actual"
KIND = "categories"

#: The field that says which press it was, and its two values.
STEP = "step"
COUNT = "count"
SEND = "send"

#: What was left alone and why, by the applier's name for it, in reading order: "3 transactions ".
_LEFT = (
    ("transfer", "a side of a transfer, which Actual gives no category"),
    ("refused", "split into parts that no longer add up to the amount"),
    ("missing", "not in Actual yet"),
    ("ambiguous", "in Actual more than once"),
    ("off_budget", "in an account outside the budget"),
)


def _counts(result: dict[str, object]) -> dict[str, int]:
    raw = result.get("counts")
    return {str(k): count_of(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def confirmable(results: Sequence[dict[str, object]]) -> int:
    """How many transactions the second press may change: what the newest result counted, where
    it is a count; 0 where there is none, it failed, or the changes were made since."""
    result = newest(results, KIND)
    if result is None or not result.get("ok") or result.get("only_counted") is not True:
        return 0
    return _counts(result).get("would_change", 0)


def _left_alone(counts: dict[str, int]) -> str:
    said = [
        f"{plural(counts[key], 'transaction')} {agree(counts[key], 'is')} {why}"
        for key, why in _LEFT
        if counts.get(key)
    ]
    return f" Left alone: {'; '.join(said)}." if said else ""


def _sentence(result: dict[str, object]) -> tuple[str, str, str]:
    """(pill class, pill word, sentence) for one result."""
    if not result.get("ok"):
        return "pill-bad", "failed", f"{result.get('error') or 'no reason was recorded'}."
    counts = _counts(result)
    if not counts:
        return "pill-bad", "not understood", "The result names no counts."
    would, left = counts.get("would_change", 0), _left_alone(counts)
    if result.get("stopped"):
        return "pill-warn", "stopped", f"{result['stopped']}. Count again."
    if result.get("only_counted") is True:
        if not would:
            return "pill-ok", "nothing to change", f"Actual already has obdi's categories.{left}"
        said = f"{plural(would, 'transaction')} would change"
        extras = []
        if counts.get("replacing_yours"):
            extras.append(f"{counts['replacing_yours']:,} would lose a category you set in Actual")
        if counts.get("clearing"):
            extras.append(
                f"{counts['clearing']:,} would lose one obdi sent before and no longer has"
            )
        if extras:
            said += f", of which {' and '.join(extras)}"
        return "pill-quiet", "counted", f"{said}.{left}"
    changed, failed = counts.get("changed", 0), counts.get("failed", 0)
    if failed:
        return (
            "pill-bad",
            "partly sent",
            f"{plural(changed, 'transaction')} changed and {failed:,} did not read back as asked. "
            f"Count again to see what is left.{left}",
        )
    return "pill-ok", "sent", f"{plural(changed, 'transaction')} changed.{left}"


def categories_result_row(result: dict[str, object]) -> str:
    """One request's outcome, for the results list and the history."""
    stamp = html.escape(str(result.get("finished_at", ""))[:16].replace("T", " "))
    pill, word, sentence = _sentence(result)
    return (
        f'<div class="row"><strong>{stamp}Z</strong> <span class="pill {pill}">{word}</span>'
        f'<br><span class="muted">categories: {html.escape(sentence)}</span></div>'
    )


def _press(step: str, label: str, *, secondary: bool, tick: str = "") -> str:
    return (
        f'<form method="post" action="{ROUTE}">'
        f'<input type="hidden" name="{STEP}" value="{step}">{tick}'
        f'<button class="button{" secondary" if secondary else ""}" type="submit">'
        f"{html.escape(label)}</button></form>"
    )


def categories_section(results: Sequence[dict[str, object]]) -> str:
    """The fold that sends categories, closed and quiet: nothing on this page waits for it."""
    result = newest(results, KIND)
    said = ""
    if result is not None:
        stamp = html.escape(str(result.get("finished_at", ""))[:16].replace("T", " "))
        said = f"<p>{stamp}Z: {html.escape(_sentence(result)[2])}</p>"
    ready = confirmable(results)
    send = (
        _press(
            SEND,
            f"Change {plural(ready, 'transaction')} in Actual",
            secondary=False,
            tick=(
                '<label class="tick"><input type="checkbox" name="confirm" value="yes" required> '
                f"I understand up to {plural(ready, 'transaction')} in Actual will take "
                "obdi's category or split</label>"
            ),
        )
        if ready
        else ""
    )
    return (
        "<details><summary>Send categories and splits to Actual</summary>"
        "<p>Counts first and changes nothing; you then confirm that number. No amount, date, or "
        "balance changes. obdi's categories go in a group of their own in Actual, named obdi. "
        "The scheduled push never sends them.</p>"
        + said
        + send
        + _press(COUNT, "Count again" if ready else "Count what would change", secondary=True)
        + "</details>"
    )
