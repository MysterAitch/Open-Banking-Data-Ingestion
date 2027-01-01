"""A yearly bill paid in ten monthly instalments, told from a monthly payment by two free months.

Council tax and a yearly prescription certificate are paid like this: ten months, then none for
two, then ten again at the new year's price. Ten payments and then none is ALSO what a
cancellation looks like, and nothing in the payments tells the two apart until they come back. So a
plan is inferred only where the same two months were skipped before, the payment then returned, and
they are being skipped again. Until the day it is due back the inference may still be wrong, which
is why the page says it is one, and why a payment that does not return is soon called stopped.

Everything here is arithmetic on month indexes (year * 12 + month - 1) and months of the year
(1 to 12); what is a series, and what a page says of one, is not decided here.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection

#: The payments in a year of the plan, and the months after them in which nothing is taken.
PAYMENTS = 10
FREE_MONTHS = 12 - PAYMENTS


def is_free(index: int, first_month: int) -> bool:
    """Whether the month at `index` is one a plan starting each `first_month` takes nothing in."""
    return (index % 12 + 1 - first_month) % 12 >= PAYMENTS


def next_paid(index: int, first_month: int) -> int:
    """The first month at or after `index` the plan takes a payment in."""
    while is_free(index, first_month):
        index += 1
    return index


def plan_year(index: int, first_month: int) -> int:
    """Which of the plan's years the month is in, each starting with a `first_month`."""
    return (index - (first_month - 1)) // 12


def first_month_of(paid: Collection[int], passed: int) -> int | None:
    """The month of the year a plan of ten starts in, or None where the payments show none.

    `paid` is the months paid in, and `passed` the last month whose payment day has come and gone.
    Exactly two months of the year must never have been paid, one after the other; the first of them
    must have been skipped twice, and the payment must have come back between. Months after the last
    payment count only as far as one gap reaches, so one that ended long ago is not a plan."""
    begin, last = min(paid), max(paid)
    held = set(paid)
    span = range(begin, min(passed, last + FREE_MONTHS) + 1)
    skipped = Counter(index % 12 for index in span if index not in held)
    never = [month for month in skipped if not any(index % 12 == month for index in held)]
    if len(never) != FREE_MONTHS:
        return None
    for one, two in (never, reversed(never)):
        if (one + 1) % 12 == two and skipped[one] >= 2:
            return (two + 1) % 12 + 1
    return None


def gaps_before(paid: Collection[int], first_month: int) -> int:
    """How many times both free months were skipped and the payment came back after them."""
    first, last = min(paid), max(paid)
    return sum(
        first < index - FREE_MONTHS and index % 12 + 1 == first_month
        for index in range(first, last + 1)
    )


def ended_a_run_of_ten(paid: Collection[int]) -> int | None:
    """The month of the year the newest unbroken run of payments began in, where it is exactly ten
    long (so that what follows may be a plan's free months), or None."""
    held = set(paid)
    last = first = max(held)
    while first - 1 in held:
        first -= 1
    return first % 12 + 1 if last - first + 1 == PAYMENTS else None
