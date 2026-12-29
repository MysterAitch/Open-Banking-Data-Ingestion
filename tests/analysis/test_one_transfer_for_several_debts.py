"""One transfer that repays several expenses at once closes each of them, and says which.

KNOWN ANSWERS, decided before the first run (pence; every name and figure invented). Expenses of
4.20 on 10-03, 3.15 on 10-05, and 7.00 on 10-08 are owed by one organisation; today is 10-20.

  7.35 on 10-15            closes 4.20 and 3.15, and not 7.00
  14.35 on 10-15           closes all three
  7.36 on 10-15            closes nothing: a sum must be exact, because several debts make so many
                           sums that a tolerance would find one by chance
  7.35 on 10-04            closes nothing: 3.15 had not been spent
  7.35 from someone else   closes nothing
  7.00 then 7.35           each closes its own: the single debt first, whichever arrived first
  4.20, 4.20, 4.20 owed and 8.40 paid: the two older ones
  5.00, 5.00, 3.00, 7.00 owed and 10.00 paid: two different pairs make it. The older pair is
                           closed, so that what is still owed is right either way, and the line
                           says that other debts come to the same
"""

from __future__ import annotations

from datetime import date

import pytest

from obdi.analysis.flows import REIMBURSED, read_flows, settle_receivables
from obdi.ingest.receivable_records import WRITTEN_OFF
from test_receivables import NAMES, OTHER, TODAY, owed, paid

PAID_ON = date(2026, 10, 15)


def debts(*pence: int) -> list:
    return [owed(n, date(2026, 10, 2 + n), minor) for n, minor in enumerate(pence, start=1)]


THREE = [
    owed(1, date(2026, 10, 3), 420),
    owed(2, date(2026, 10, 5), 315),
    owed(3, date(2026, 10, 8), 700),
]


def closed(receivables, movers) -> dict[int, str]:
    """Each closed debt's id, and the transfer that closed it."""
    states = settle_receivables(receivables, movers, NAMES, TODAY)
    return {s.id: s.closed_by for s in states if s.state == REIMBURSED}


@pytest.mark.parametrize(
    ("movers", "expected"),
    [
        ([paid("t1", PAID_ON, 735)], {1: "t1", 2: "t1"}),
        ([paid("t1", PAID_ON, 1435)], {1: "t1", 2: "t1", 3: "t1"}),
        ([paid("t1", PAID_ON, 736)], {}),
        ([paid("t1", date(2026, 10, 4), 735)], {}),
        ([paid("t1", PAID_ON, 735, party=OTHER)], {}),
        ([paid("t1", PAID_ON, -735)], {}),
        (
            [paid("t1", PAID_ON, 735), paid("t2", date(2026, 10, 16), 700)],
            {1: "t1", 2: "t1", 3: "t2"},
        ),
    ],
    ids=["two", "all", "a penny out", "too early", "someone else", "money out", "one of each"],
)
def test_Transfer_ForSeveralDebts_ClosesThoseItAddsUpTo(movers, expected):
    assert closed(THREE, movers) == expected


def test_Transfer_WhenEqualDebtsAddUp_ClosesTheOldest():
    assert closed(debts(420, 420, 420), [paid("t1", PAID_ON, 840)]) == {1: "t1", 2: "t1"}


@pytest.mark.parametrize(
    ("pence", "other_sets"),
    [((500, 500, 300, 700), True), ((420, 420, 420, 160), False), ((500, 500, 300, 900), False)],
)
def test_Transfer_WhenSetsAddUp_ClosesTheOldestAndSaysWhetherOthersWould(pence, other_sets):
    # The second: three equal debts, of which any two are the same set. 8.40 there, 10.00 else.
    amount = 840 if pence[0] == 420 else 1000

    reading = read_flows([], [paid("t1", PAID_ON, amount)], NAMES, {}, TODAY, debts(*pence))

    assert [s.id for s in reading.receivables if s.state == REIMBURSED] == [1, 2]
    assert reading.repaid[0].others_fit is other_sets


def test_Transfer_WhenADebtWasWrittenOff_DoesNotCountItInTheSum():
    gone = owed(2, date(2026, 10, 5), 315, closed_how=WRITTEN_OFF, closed_reason="x",
                closed_at="2026-10-06T09:00:00+00:00")  # fmt: skip

    assert closed([THREE[0], gone, THREE[2]], [paid("t1", PAID_ON, 735)]) == {}


def test_Transfer_ForManyDebts_IsWorkedOutQuickly():
    # Forty different debts have a million million sets; the sums they make are what is walked.
    many = [owed(n, date(2026, 10, 1), 1000 + n * 37) for n in range(1, 41)]
    total = sum(d.amount_minor for d in many)

    assert len(closed(many, [paid("t1", PAID_ON, total)])) == 40


class TestWhatWasPaidBack:
    def test_Reading_NamesEachTransferWithWhatItPaidFor(self):
        reading = read_flows([], [paid("t1", PAID_ON, 735)], NAMES, {}, TODAY, THREE)

        (line,) = reading.repaid
        assert (line.who, line.on, line.amount.minor) == (
            "Brindlewick Volunteers", "2026-10-15", 735,
        )  # fmt: skip
        assert [(item.what, item.spent) for item in line.items] == [
            ("volunteering", "2026-10-03"),
            ("volunteering", "2026-10-05"),
        ]
        assert [o.amount.minor for o in reading.owed] == [700]

    def test_Reading_OfATransferLastYear_IsNotListed(self):
        old = owed(1, date(2025, 11, 3), 420)

        reading = read_flows([], [paid("t1", date(2025, 11, 20))], NAMES, {}, TODAY, [old])

        assert reading.repaid == () and reading.owed == ()

    def test_Reading_OfADebtNothingCanMeet_CarriesTheReason(self):
        (line,) = read_flows([], [], NAMES, {}, TODAY, [THREE[0]]).owed

        assert "No payment is attributed to that entity yet" in line.why
