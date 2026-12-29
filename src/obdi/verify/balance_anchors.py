"""What an account's balance was, and so what it was before the history began.

A provider's history often starts partway through an account's life, so the
sum of the rows held is not the account's balance. The missing piece is the
OPENING balance, and nothing in the rows can say what it was. It can only be
learned from a fact stated about some later moment, which is what an ANCHOR is:
"this account's balance was X at the END of date D", with a BASIS saying where
the statement came from.

  stated      a person said so, through the ledger page. The only kind stored
              (as an account-balance observation in `valuations`, see
              `store.ACCOUNT_BALANCE_KIND`).
  bank        the bank's own running balance on its records, derived on demand
              by `balance_reconciliation` and never stored: its earliest opening
              and the closing of each day, judged by the aggregator's own
              dating. A Starling
              account's own landed balance is of this basis too, stated for a
              moment and judged at it (`bank_balances`).
  statement  the closing balance of a held statement, derived on demand by
              `statement_terms.statement_balances` and never stored. Which side
              of it a row falls on is decided by which statement LISTS the row
              where one does (`statement_membership`), by date otherwise.
  family      the main account's balance derived from a FAMILY anchor, below.
  export      a Space-blind source's balances that `balance_meaning` reads as
              the main account's OWN (a CSV export; a statement or the
              aggregator take the `statement` and `bank` bases in that case).
  opened      nil at the end of the day before the account was created, where
              `family_anchors.opening_evidence` shows its whole history is
              held. It outranks every other basis, so it defines the opening
              and every stated balance is a check.

A balance stated by a source that cannot see an account's Spaces is the balance
of the whole FAMILY (the main account plus its known Spaces), and is never the
main account's own: `family_anchors` says which sources and which balances. It
is checked against the counted rows of the whole family, in which transfers
between main and a Space cancel (`walk_family`). It reaches the main account
only as a FAMILY anchor, the family balance less what the Spaces' own rows sum
to on that day, which assumes every Space's history is held from its first row,
that is, a Space's rows start from nil. The assumption is stated on the page;
where a Space's history begins partway through its life, the main account's
derived balance is off by what the Space held before its first row.

Everything else is derived. The opening balance comes from the EARLIEST anchor
alone,

    opening = anchor.balance - sum(counted rows dated on or before anchor.day)

and every LATER anchor is a CHECK, not an input: the balance the rows predict
at its date is `opening + sum(counted rows dated on or before it)`, and the
anchor either agrees or differs. A difference means rows are missing,
duplicated, or mis-dated between the two anchors, and it is shown, never
absorbed.

THE WEAKNESS, stated where the opening is derived: an opening derived from a
single anchor absorbs every missing or surplus row before that anchor into the
opening figure, and nothing can tell it has done so. A second anchor is what
turns the figure into a test. The one exception is the OPENED anchor: an
account whose complete history is held opened at nil, so nothing is absorbed.

An account with no anchor has NO opening balance. That is a state to report,
and never a zero to assume.

Dates are VALUE dates, the date the ledger and the Actual payload use, so the
figure here and the figure on the ledger page are sums over the same rows.

AN ACCOUNT TRACKED BY ITS STATED BALANCES ALONE (kind `accounts.BALANCE_ONLY_KIND`)
is the one case where a later stated balance is not a check. A mortgage at
another bank has no feed to check against, so its stated balances are the whole
of what is known, and the difference between two consecutive ones is a movement
nobody itemised. `derive_unitemised` turns each such difference, less the counted
rows (typed or otherwise) dated after the earlier balance up to and including the
later one, into a row dated at the later balance; where the rows explain the
whole difference there is no row. The rows are DERIVED on demand and never
stored, so removing or restating a stated balance changes them. With them
included, every later stated balance agrees by construction, and a balance
stated by another basis (a held statement) is still a real check.

A liability is a negative balance, as everywhere else: a mortgage's balance is
what is owed, so it is stated and held as a minus figure, a payment is a
movement IN (towards nil), and interest is a movement OUT.
"""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from itertools import accumulate, pairwise

from ..core.errors import DataError
from ..core.models import SourceTier, Transaction, TransactionStatus
from ..core.money import parse_amount
from ..core.namespaces import UNITEMISED_SOURCE
from ..ingest.accounts import AccountRef, is_balance_only
from ..ingest.family_anchors import (
    CSV_SOURCE,
    OPENED,
    Families,
    FamilyAnchor,
    FamilyAnchors,
    OpeningEvidence,
    RoundUpTally,
    UnheldLegs,
    family_anchors,
    feed_digests,
    feed_round_ups,
    round_up_tally,
    space_fetches,
    unheld_space_legs,
)
from ..ingest.round_up_accounts import RoundUpGaps, feed_carriers, legs_by_payment, round_up_gaps
from ..ingest.sighting_placement import SightingPlacement, sighting_placement
from ..ingest.space_attribution import plan_folds
from ..ingest.statement_membership import statement_membership
from ..ingest.statement_terms import StatementBalance, statement_balances
from ..ingest.store import ACCOUNT_BALANCE_ASSET_PREFIX, ACCOUNT_BALANCE_KIND, Store
from .balance_meaning import MAIN as READ_AS_MAIN
from .balance_meaning import WHOLE, SourceMeaning, read_meanings
from .balance_reconciliation import RUNNING_BALANCE_SOURCE, balance_reconciliation
from .bank_balances import (
    BANK_SOURCE,
    REACH_DAYS,
    BankBalances,
    BankReport,
    FeedMoments,
    by_source,
    landed_balances,
    landed_listing_balances,
    read_meaning,
    rows_through,
    say,
)
from .fault_explanation import Selection, WalkExplanation, explain_walk
from .fault_structure import select_explained

STATED = "stated"
BANK = "bank"
STATEMENT = "statement"
#: A statement's OPENING balance, told apart from its closing (`STATEMENT`). It is judged
#: exactly as a closing is (booked rows, the rows the statement lists on its own days); where it
#: is placed, and why, is said once in `statement_openings`.
STATEMENT_OPENING = "statement-opening"
FAMILY = "family"
EXPORT = "export"
#: Nil before a Space's first row, which is assumed and never shown (`_space_nil`).
ASSUMED_NIL = "assumed-nil"

#: Which basis wins when two anchors fall on one day, and so which of them
#: defines the opening: what a person said outranks a document, and a
#: document outranks a feed. The loser is then a check, which is the useful
#: outcome when the two disagree. A family anchor comes last: it is a
#: document's or a feed's figure with an assumption about the Spaces applied.
_PRECEDENCE = {
    OPENED: -1, ASSUMED_NIL: -1, STATED: 0, STATEMENT: 1, STATEMENT_OPENING: 1, BANK: 2,
    EXPORT: 2, FAMILY: 3,
}

#: The bases of a held statement's own figures, whose rows are placed by what the statements list.
_STATEMENT_BASES = (STATEMENT, STATEMENT_OPENING)

#: The bases of a nil opening, which define the opening whatever day they fall on.
_NIL_BASES = (OPENED, ASSUMED_NIL)

#: What a Space's page says in place of an opening it was never given.
SPACE_NIL_NOTE = (
    "the Space's transactions are taken to start from nil, so that each balance its listings "
    "state can be tested; that is an assumption and not an opening, so none is derived, shown, "
    "or sent"
)

#: An anchor with no instant sorts before one stated for a moment of the same day.
_NO_INSTANT = datetime.min.replace(tzinfo=UTC)

#: The one currency amounts are held in. Actual's budget is single-currency
#: and `money.parse_amount` refuses any other, so a figure in another unit
#: has nowhere correct to land.
CURRENCY = "GBP"

#: What a typed amount may look like before it reaches the decimal parser,
#: which accepts shapes (exponents, "Infinity") nobody means by a balance.
_AMOUNT = re.compile(r"^[-+]?£?[-+]?\d[\d,]{0,14}(\.\d{1,2})?$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class AnchorRefused(DataError):
    """A stated anchor could not be recorded as asked.

    The message never quotes the amount that was typed: a refusal page is
    reachable by an address, and a figure echoed into one would be a value on
    a page whose rule is that values appear only in answer to a POST.
    """


@dataclass(frozen=True)
class Anchor:
    """The account's balance at the END of `day`, and where that is said."""

    day: date
    balance_minor: int
    basis: str
    #: The source that states it, where one does. Not part of equality: it says
    #: whose dating judges the anchor (`sighting_placement`), not what is stated.
    source: str = field(default="", compare=False)
    #: The instant a balance stated for a moment was fetched. Not part of equality, like
    #: `source`: it says how the figure is judged (`bank_balances`), and an anchor with
    #: one is judged against the rows as they stood then, not at the end of its day.
    at: datetime | None = field(default=None, compare=False)
    #: The source that LISTS the rows an anchor of this figure covers, where it is not
    #: also the source whose dating judges the anchor (`source`): a held statement, or
    #: the aggregator's running balance. It names whose rows `fault_explanation` compares
    #: with the store's, and changes nothing about how the anchor is judged.
    stated_by: str = field(default="", compare=False)

    @property
    def stating(self) -> str:
        """The name the anchor goes by in an explanation: whoever states it, else its basis."""
        return self.stated_by or self.source or self.basis


@dataclass(frozen=True)
class AnchorReading:
    """One anchor judged against the opening the earliest anchor defines."""

    anchor: Anchor
    #: True for the earliest anchor, which is the one input to the opening.
    defines_opening: bool
    #: What the rows predict at the anchor's date. None for the defining anchor,
    #: which agrees with itself by construction.
    expected_minor: int | None = None
    #: The anchor's balance minus the predicted one. Equals the amount of a
    #: single missing row, with its sign; None for the defining anchor.
    difference_minor: int | None = None

    @property
    def agrees(self) -> bool | None:
        return None if self.difference_minor is None else self.difference_minor == 0


@dataclass(frozen=True)
class FamilyReading:
    """One family balance judged against the opening the earliest one defines."""

    day: date
    balance_minor: int
    #: Every source that states this balance for this day.
    sources: tuple[str, ...]
    defines_opening: bool
    #: What the family's rows predict at the day's end. None for the defining one.
    expected_minor: int | None = None
    #: Stated minus predicted: the amount of the one movement missing (positive)
    #: or surplus (negative) between the defining anchor and this one, if it is one.
    difference_minor: int | None = None

    @property
    def agrees(self) -> bool | None:
        return None if self.difference_minor is None else self.difference_minor == 0


@dataclass(frozen=True)
class FaultChange:
    """A stated balance at which the difference from the rows CHANGED.

    Balances that differ by the same amount are one fault; each change is one
    more movement missing or surplus, somewhere after `after` and on or before `day`.
    """

    day: date
    #: The day of the previous stated balance (the opening's, for the first).
    after: date
    #: A transfer leg to a Space whose rows are not held falls in that window,
    #: which is explained by declaring the Space and not by finding a row.
    unheld: bool
    #: The stating source, and the position of the balance in `FamilyWalk.readings`.
    source: str = ""
    index: int = -1


@dataclass(frozen=True)
class FamilyWalk:
    """The family's counted rows walked against every family balance stated.

    Where `evidence` holds the opened anchor, the family opened at nil and EVERY
    stated balance is a check. Otherwise the earliest family balance defines the
    family's opening and every later one is a check, exactly as for an account,
    and a fault dated before that earliest balance is absorbed into the opening
    and cannot be seen here.
    """

    main: str
    spaces: tuple[str, ...]
    readings: tuple[FamilyReading, ...]
    #: Printed end-of-day balances refused for disagreeing with their statement.
    refused_figures: int = 0
    #: Why no walk was made although anchors exist, or "".
    withheld: str = ""
    evidence: OpeningEvidence | None = None
    #: Transfer legs whose Space has no rows held: until it is, the family's
    #: rows cannot reach the whole account's balance.
    unheld: UnheldLegs = field(default_factory=UnheldLegs)
    #: Counted rows dated on or before the opened anchor's day. The account
    #: cannot hold a movement before it was created, so any is a contradiction
    #: in the evidence, said aloud rather than folded into the opening.
    before_opening: int = 0
    #: Why each of the first changes happened, by exact arithmetic
    #: (`fault_explanation`); None until `effective_opening` has read the store.
    explanation: WalkExplanation | None = None
    #: The main account's round-ups, legs, and pairings, in counts.
    round_ups: RoundUpTally = field(default_factory=RoundUpTally)
    #: What became of the round-ups that are not a paired leg (`round_up_accounts`).
    round_up_gaps: RoundUpGaps = field(default_factory=RoundUpGaps)
    #: The bank's own whole-account balances (`bank_balances`), each judged against the
    #: same opening as `readings` and at its own moment. A series of their own, never
    #: among `readings`: they would interleave with an export's balances and make a
    #: bank balance that agrees between two that differ read as a pair of timing faults.
    bank_readings: tuple[FamilyReading, ...] = ()
    #: What the family's opening and every counted row come to.
    by_rows_minor: int = 0

    @property
    def whole(self) -> tuple[date, int] | None:
        """The day of the newest whole-account balance, and what the account and its Spaces hold
        now: that balance and every row since. The parts are not added up, since a Space often
        has no known balance, and a row lost before that day does not disturb this figure.

        None with no such balance, and where money has since gone to or from a Space whose rows
        are not held: the leg here would count as money that left the account."""
        # Of two for one day the later is wanted, and `max` gives the first it meets.
        stated = [*reversed(self.bank_readings), *reversed(self.readings)]
        if not stated:
            return None
        newest = max(stated, key=lambda r: r.day)
        if any(day > newest.day for day in self.unheld.days):
            return None
        return newest.day, self.by_rows_minor + (newest.difference_minor or 0)

    @property
    def opened(self) -> FamilyAnchor | None:
        return self.evidence.opened if self.evidence else None

    @property
    def opening_note(self) -> str:
        """What the walk says about its opening. The one place the
        absorbed-fault sentence is written: it is true only while no nil anchor
        exists, so it is never said beside one."""
        if self.opened is not None and self.evidence is not None and self.evidence.created:
            return (
                f"The account's history is held from its opening on "
                f"{self.evidence.created.isoformat()}, so the opening is nil and every "
                "known balance is tested."
            )
        missing = self.evidence.missing if self.evidence else ""
        reason = f" ({missing})" if missing else ""
        earliest = self.readings[0].day.isoformat() if self.readings else ""
        return (
            f"The opening is not shown to be nil{reason}, so the earliest known balance "
            f"is where it is worked out from. A fault dated before {earliest} is absorbed "
            "into the opening and cannot be seen."
        )

    @property
    def anchors(self) -> int:
        """How many whole-account balances are stated (the opened anchor is not one)."""
        return len(self.readings)

    @property
    def agreeing(self) -> int:
        """Later balances the rows reproduce."""
        return sum(1 for r in self.readings if r.agrees is True)

    @property
    def differing(self) -> list[FamilyReading]:
        return [r for r in self.readings if r.agrees is False]

    @property
    def first_differing(self) -> FamilyReading | None:
        return next(iter(self.differing), None)

    @property
    def last_agreeing(self) -> FamilyReading | None:
        """The balance just before the first difference, which agrees (or defines)."""
        first = self.first_differing
        if first is None:
            return None
        at = self.readings.index(first)
        if at == 0 and self.opened is not None:
            return FamilyReading(self.opened.day, self.opened.balance_minor, (OPENED,), True)
        return self.readings[at - 1]

    @property
    def constant(self) -> bool | None:
        """Whether the difference is the same at every balance from the first
        difference on (one movement missing or surplus between two days) rather
        than changing (several). None when nothing differs."""
        first = self.first_differing
        if first is None:
            return None
        later = self.readings[self.readings.index(first) :]
        return len({r.difference_minor for r in later}) == 1

    @property
    def changes(self) -> tuple[FaultChange, ...]:
        """Each stated balance whose difference from the rows is not the one
        before it, earliest first. The difference before the first balance is
        nil: the opening is nil, or defined by the earliest balance itself."""
        found: list[FaultChange] = []
        legs = self.unheld.days
        earlier = self.opened.day if self.opened else None
        latest = earlier
        before = 0
        for index, reading in enumerate(self.readings):
            if latest is None or reading.day > latest:
                earlier, latest = latest, reading.day
            if reading.difference_minor is None:
                continue
            if reading.difference_minor != before:
                start = earlier if earlier is not None else reading.day
                found.append(
                    FaultChange(
                        reading.day,
                        start,
                        bisect_right(legs, reading.day) > bisect_right(legs, start),
                        reading.sources[0],
                        index,
                    )
                )
            before = reading.difference_minor
        return tuple(found)

    @property
    def sources(self) -> tuple[str, ...]:
        return tuple(sorted({s for r in self.readings for s in r.sources}))


@dataclass(frozen=True)
class EffectiveOpening:
    account: str
    #: Every anchor, earliest first.
    readings: tuple[AnchorReading, ...]
    #: None when there is nothing to derive it from, or `withheld` says why not.
    opening_minor: int | None
    #: The opening is the balance at the END of this day: the day before the
    #: first counted row, or the defining anchor's own day when that is earlier.
    as_at: date | None
    #: Held statements that could not supply an anchor, so the page can say
    #: that a quiet statement list is not the same as a statement list that
    #: agreed.
    unusable_statements: int = 0
    #: Why an opening was not derived although anchors exist, or "".
    withheld: str = ""
    #: The walk of the family's balances, for a main account with known Spaces
    #: and at least one family anchor (stated or opened); None otherwise.
    family: FamilyWalk | None = None
    #: The account is tracked by its stated balances alone.
    balance_only: bool = False
    #: The rows derived from the stated balances of such an account, which the
    #: readings already include. Every caller that sums an account's rows adds
    #: these to the stored ones; they are empty for any other account.
    unitemised: tuple[Transaction, ...] = ()
    #: How each Space-blind source's balances were read, whichever way.
    meanings: tuple[SourceMeaning, ...] = ()
    #: What the bank's own landed balances were and how they were read; None where
    #: none was landed for the account (`bank_balances`).
    bank: BankReport | None = None
    #: Why each of the first changes among the account's OWN anchors happened, by exact
    #: arithmetic (`fault_explanation`). Set where some anchor differs and no whole-account
    #: walk speaks for the account (`FamilyWalk.explanation` does); None otherwise.
    explanation: WalkExplanation | None = None
    #: The account's own balances a person has disregarded (`disregard_balance`). They take no
    #: part in `readings`, in any stretch, or in a conflict, and are carried only to be shown.
    disregarded: tuple[Anchor, ...] = ()
    #: Disregards whose balance is no longer held: the typed balance was removed, or a rebuild no
    #: longer finds the statement. They change nothing and are carried so the page can say so.
    stale_disregards: tuple[Anchor, ...] = ()

    @property
    def defining(self) -> Anchor | None:
        return self.readings[0].anchor if self.readings else None

    @property
    def single_anchor(self) -> bool:
        """Only one anchor defines the opening and nothing tests it. The opened
        anchor is not that: it is the account's creation, which needs no test."""
        return len(self.readings) == 1 and self.readings[0].anchor.basis not in _NIL_BASES

    @property
    def differing(self) -> list[AnchorReading]:
        return [r for r in self.readings if r.agrees is False]


def _counts_toward(basis: str, transaction: Transaction) -> bool:
    """Whether a row is part of the balance an anchor of this basis states.

    A void or folded row is history, never money. A PENDING row is not in a
    bank's or a statement's booked balance, so counting it against one would
    report a false difference for every payment still settling; a person
    stating a balance is taken to mean the account as they see it, pending
    included.
    """
    if transaction.status.is_history:
        return False
    return not (basis != STATED and transaction.status is TransactionStatus.PENDING)


def derive_opening(
    account: str,
    anchors: Iterable[Anchor],
    rows: Iterable[Transaction],
    *,
    unusable_statements: int = 0,
    placed: Mapping[str, date] | None = None,
    sightings: SightingPlacement | None = None,
    moments: FeedMoments | None = None,
) -> EffectiveOpening:
    """The opening balance, and each later anchor judged against it.

    Pure: the anchors and rows are handed in, so the arithmetic can be shown
    without a store and the same figures serve the page and the push.

    `placed` is `statement_membership.Membership.placed`: for a STATEMENT anchor
    a row it names counts on that day rather than on its stored date, because
    the statement that lists a row is the authority on which side of its own
    closing the row falls. An anchor naming a source `sightings` dates rows for
    is judged with the rows on that source's days (`sighting_placement`). Anchors
    of every other basis go by stored date.

    An anchor with an instant (`Anchor.at`) is judged against the rows as they stood at
    that moment, by `bank_balances.counts_at` with `moments` the feed's own times.
    """
    held = list(rows)
    # One anchor per statement of it, so two sources stating one figure are two
    # tests, each by its own dating.
    distinct = {(a.day, a.balance_minor, a.basis, a.source, a.at): a for a in anchors}
    # The opened anchor defines the opening whatever day it falls on: a stated
    # balance dated before it is then a check that fails, as `walk_family` judges
    # it, and never the definition of an opening that the nil one outranks.
    ordered = sorted(
        distinct.values(),
        key=lambda a: (
            a.basis not in _NIL_BASES,
            a.day,
            a.at or _NO_INSTANT,
            _PRECEDENCE.get(a.basis, len(_PRECEDENCE)),
            a.balance_minor,
            a.source,
        ),
    )
    if not ordered:
        return EffectiveOpening(account, (), None, None, unusable_statements)

    #: (dates are placed by the statement, pending rows count, the source whose
    #: dating places the rows) -> the days the rows count on, sorted, and the
    #: running total of their amounts. Anchors that agree on all three share one
    #: sort, so each anchor is a bisection.
    totals: dict[tuple[bool, bool, str], tuple[list[date], list[int]]] = {}

    def through(anchor: Anchor) -> int:
        if anchor.at is not None:
            by_feed = sightings is not None and sightings.places(anchor.source)

            def feed_day(t: Transaction) -> date:
                return (
                    sightings.day(anchor.source, t)
                    if by_feed and sightings is not None
                    else t.value_date
                )

            return rows_through(held, anchor.at, feed_day, moments)
        by_statement = anchor.basis in _STATEMENT_BASES and bool(placed)
        by_source = (
            anchor.source
            if sightings is not None
            and not by_statement
            and anchor.basis not in (STATED, *_NIL_BASES)
            and sightings.places(anchor.source)
            else ""
        )
        shape = (by_statement, anchor.basis == STATED, by_source)
        if shape not in totals:
            counted = sorted(
                (
                    placed.get(t.entity_id, t.value_date)
                    if by_statement and placed
                    else sightings.day(by_source, t)
                    if by_source and sightings is not None
                    else t.value_date,
                    t.amount_minor,
                )
                for t in held
                if _counts_toward(anchor.basis, t)
            )
            totals[shape] = (
                [day for day, _ in counted],
                [0, *accumulate(minor for _, minor in counted)],
            )
        days, running = totals[shape]
        return running[bisect_right(days, anchor.day)]

    if any(t.currency != CURRENCY for t in held if not t.status.is_history):
        # Summing pounds with another currency's units would give a figure
        # that is wrong by an amount nobody could name.
        return EffectiveOpening(
            account,
            tuple(AnchorReading(a, i == 0) for i, a in enumerate(ordered)),
            None,
            None,
            unusable_statements,
            withheld="the transactions are not all in GBP",
        )

    first = ordered[0]
    opening = first.balance_minor - through(first)
    readings = [AnchorReading(first, True)]
    for later in ordered[1:]:
        expected = opening + through(later)
        readings.append(
            AnchorReading(later, False, expected, later.balance_minor - expected)
        )

    dated = [t.value_date for t in held if not t.status.is_history]
    first_row = min(dated) if dated else None
    as_at = (
        first.day
        if first_row is None or first.day < first_row
        else first_row - timedelta(days=1)
    )
    return EffectiveOpening(
        account, tuple(readings), opening, as_at, unusable_statements
    )


#: What the payee reads in Actual, and the ledger, for a derived row.
UNITEMISED_DESCRIPTION = "Unitemised change"


def _unitemised_row(account: str, day: date, change_minor: int) -> Transaction:
    """One derived movement, shaped like any other row so every consumer of rows
    (the ledger, the position, the push) takes it without a special case.

    Its content key folds in the account, the date, AND the figure. That is the
    imported id Actual holds it under, and Actual keeps an existing row's values
    when an id is re-imported, so a restated balance has to arrive under a NEW
    id for the change to reach the budget; the superseded row is then an orphan
    that the ordinary removal deletes. Updating in place would need the
    applier to recognise a second id shape, which a changed id does not.
    """
    key = hashlib.sha256(
        "\x1f".join(
            ("obdi-unitemised", account, day.isoformat(), str(change_minor))
        ).encode("utf-8")
    ).hexdigest()
    return Transaction(
        account_id=account,
        amount_minor=change_minor,
        value_date=day,
        booking_date=day,
        description=UNITEMISED_DESCRIPTION,
        source=UNITEMISED_SOURCE,
        currency=CURRENCY,
        tier=SourceTier.SYNTHETIC,
        status=TransactionStatus.BOOKED,
        entity_id=f"unitemised:{account}:{day.isoformat()}",
        content_key=key,
    )


def derive_unitemised(
    account: str, stated: Iterable[Anchor], rows: Iterable[Transaction]
) -> tuple[Transaction, ...]:
    """The movements between consecutive stated balances that no row explains.

    For each later stated balance: the difference from the one before, less the
    counted rows dated after that one up to and including this one. Nothing is
    derived where that is nil, and rows before the first stated balance or after
    the last are never touched. Pure, so the arithmetic can be shown without a store.
    """
    by_day = {a.day: a.balance_minor for a in stated if a.basis == STATED}
    days = sorted(by_day)
    held = [
        t
        for t in rows
        if _counts_toward(STATED, t) and t.currency == CURRENCY
    ]
    derived: list[Transaction] = []
    for earlier, later in pairwise(days):
        explained = sum(t.amount_minor for t in held if earlier < t.value_date <= later)
        change = by_day[later] - by_day[earlier] - explained
        if change:
            derived.append(_unitemised_row(account, later, change))
    return tuple(derived)


def unitemised_for_store(store: Store) -> list[Transaction]:
    """The derived rows of every declared balance-only account, for the push."""
    derived: list[Transaction] = []
    for record in store.declared_accounts():
        if not is_balance_only(record.kind):
            continue
        ref = str(record.ref)
        # The balances still in use: the account's own reading leaves a disregarded one out
        # (`_gather`), and the push must derive the same movements from the same balances.
        disregarded = {
            (day, basis, balance)
            for day, _, basis, balance in store.disregarded_balance_rows(ref)
        }
        derived.extend(
            derive_unitemised(
                ref,
                [
                    a
                    for a in stated_anchors(store, ref)
                    if (a.day, a.basis, a.balance_minor) not in disregarded
                ],
                store.transactions_for_account(ref),
            )
        )
    return derived


def _asset_id(ref: str) -> str:
    return ACCOUNT_BALANCE_ASSET_PREFIX + ref


def stated_anchors(store: Store, ref: str) -> list[Anchor]:
    return [
        Anchor(
            date.fromisoformat(str(row["observed_at"])),
            int(str(row["value_minor"])),
            STATED,
        )
        for row in store.valuations_for(_asset_id(ref))
        if row["kind"] == ACCOUNT_BALANCE_KIND
        and row["source"] == STATED
        and row["value_minor"] is not None
    ]


@dataclass(frozen=True)
class _Gathered:
    #: The account's OWN anchors: what it states about itself.
    own: list[Anchor]
    unusable: int
    #: The balances sources blind to its Spaces state for the family; None when
    #: the account has no known Spaces, so nothing was set aside.
    family: FamilyAnchors | None
    #: Which rows the statements behind the account's STATEMENT anchors list.
    placed: Mapping[str, date] = field(default_factory=dict)
    #: How each blind source's balances were read (`balance_meaning`).
    meanings: tuple[SourceMeaning, ...] = ()
    #: The balances the bank itself stated, landed with each pull. Whether they become
    #: anchors waits for the rows, which say what their figures mean (`bank_balances`).
    bank: BankBalances = field(default_factory=BankBalances)
    #: The account's own balances a person has disregarded: found, and left out of everything
    #: above, so that a page can still show them.
    disregarded: tuple[Anchor, ...] = ()
    #: Disregards whose balance is no longer held (`_gather`).
    stale: tuple[Anchor, ...] = ()


def _bank_balances(store: Store, ref: str, families: Families | None) -> BankBalances:
    """The balances landed for an account of the bank's own feed, none for any other.

    A main account's are the balances landed with each pull; a Space's are what each
    listing of its account states for it.
    """
    if families is None:
        return BankBalances()
    if ref in families.parents:
        return landed_listing_balances(
            store,
            families.provider_ids.get(ref, frozenset()),
            families.provider_ids.get(families.parents[ref], frozenset()),
        )
    return landed_balances(store, families.provider_ids.get(ref, frozenset()))


def _own_basis(source: str) -> str:
    """The basis a blind source's balances take when they prove to be the main
    account's own."""
    if source == RUNNING_BALANCE_SOURCE:
        return BANK
    return EXPORT if source == CSV_SOURCE else STATEMENT


def anchor_key(anchor: Anchor) -> tuple[date, str, str]:
    """What a person points at to disregard one known balance: its day, whoever states it, and
    its basis. The aggregator's balance and a statement's differ by source, and a statement's
    closing and a stated balance by basis."""
    return (anchor.day, anchor.stating, anchor.basis)


#: The bases of the account's own balances that can be disregarded: the ones `_gather_all` reads
#: as the account's own and day-end. A whole-account balance and a bank balance stated for a
#: moment are read in other ways (`walk_family`, `bank_balances`) that a disregard does not
#: reach, and the nil opening of an account is a premise and not a balance, so each is refused
#: loudly (`disregard_balance`) and offers no button. A disregard that reached none of them
#: once said it was done and changed nothing.
DISREGARDABLE_BASES = (STATED, STATEMENT, BANK, EXPORT)


def can_be_disregarded(anchor: Anchor) -> bool:
    return anchor.basis in DISREGARDABLE_BASES and anchor.at is None


def _gather(store: Store, ref: str, families: Families | None) -> _Gathered:
    """The account's balances as `_gather_all` finds them, less any a person has disregarded.

    A disregard names one balance by day, whoever states it, basis, AND its figure, so it ends
    with the balance: a typed balance removed and typed again with another figure is read, and
    two statements of one layout closing on one day are told apart. A disregard whose balance is
    no longer held is returned in `stale` for the page to say so.

    A disregarded balance is left out before anything reads it, so it takes part in no stretch,
    no agreement, and no conflict; it is still found, by `_gather_all`, so a page can show it.
    """
    rows = store.disregarded_balance_rows(ref)
    gathered = _gather_all(store, ref, families, rows)
    if not rows:
        return gathered
    held = {(*anchor_key(a), a.balance_minor) for a in gathered.own if can_be_disregarded(a)}
    matched = {row for row in rows if row in held}
    return replace(
        gathered,
        own=[a for a in gathered.own if (*anchor_key(a), a.balance_minor) not in matched],
        # One entry per balance: a statement held as two files of one figure is one balance.
        disregarded=tuple(
            {
                (*anchor_key(a), a.balance_minor): a
                for a in gathered.own
                if (*anchor_key(a), a.balance_minor) in matched
            }.values()
        ),
        stale=tuple(
            Anchor(day, balance, basis, stated_by=source)
            for day, source, basis, balance in rows
            if (day, source, basis, balance) not in held
        ),
    )


def _gather_all(
    store: Store,
    ref: str,
    families: Families | None,
    disregards: Sequence[tuple[date, str, str, int]] | None = None,
) -> _Gathered:
    """Every balance the account holds, and where the statements place its transactions.
    `disregards` is the account's disregarded balances where the caller has read them."""
    anchors = stated_anchors(store, ref)
    spaces = families.spaces_of(ref) if families is not None else ()
    blind_bank = (
        families is not None
        and bool(spaces)
        and families.blind(RUNNING_BALANCE_SOURCE, ref)
    )
    bank_family: list[FamilyAnchor] = []
    for report in balance_reconciliation(store, ref, aggregator_dating=True).accounts:
        if report.account_id != ref:
            continue
        for b in report.balances():
            if blind_bank:
                bank_family.append(FamilyAnchor(b.day, b.balance_minor, RUNNING_BALANCE_SOURCE))
            else:
                # The opening anchor keeps the stored dating it always had, so adding a
                # closing for every day never moves an opening an account already has.
                anchors.append(
                    Anchor(
                        b.day,
                        b.balance_minor,
                        BANK,
                        "" if b.opening else RUNNING_BALANCE_SOURCE,
                        stated_by=RUNNING_BALANCE_SOURCE,
                    )
                )
    statements, unusable = statement_balances(store, ref)
    anchoring: list[StatementBalance] = []
    for s in statements:
        # A blind statement's balance is the family's, stated afresh and per
        # day by `family_anchors`; keeping it here as well would hand the main
        # account a whole-family figure as its own.
        if families is not None and spaces and s.source and families.blind(s.source, ref):
            continue
        anchors.append(Anchor(s.day, s.balance_minor, STATEMENT, stated_by=s.source))
        anchoring.append(s)
    # A statement a person disregarded lists nothing, here as everywhere (`_gather`): a transaction
    # only it lists is placed by its date like any other source's.
    if disregards is None:
        disregards = store.disregarded_balance_rows(ref)
    set_aside = {
        (day, source, balance) for day, source, basis, balance in disregards if basis == STATEMENT
    }
    in_use = [s for s in anchoring if (s.day, s.source, s.balance_minor) not in set_aside]
    placed = statement_membership(store, ref, in_use).placed if in_use else {}
    bank = _bank_balances(store, ref, families)
    if families is None or not spaces:
        return _Gathered(anchors, unusable, None, placed, bank=bank)
    stated = family_anchors(store, ref, families)
    merged = sorted(
        {*stated.anchors, *bank_family},
        key=lambda a: (a.day, a.balance_minor, a.source),
    )
    by_source: dict[str, list[tuple[date, int, bool]]] = {}
    for candidate in merged:
        by_source.setdefault(candidate.source, []).append(
            (candidate.day, candidate.balance_minor, candidate.day_end)
        )
    meanings = read_meanings(store, ref, by_source)
    verdicts = {m.source: m.verdict for m in meanings}
    whole: list[FamilyAnchor] = []
    for candidate in merged:
        verdict = verdicts[candidate.source]
        if verdict == WHOLE:
            whole.append(candidate)
        elif verdict == READ_AS_MAIN:
            # The main account's own balance, tested against its own rows alone.
            basis = _own_basis(candidate.source)
            anchors.append(Anchor(candidate.day, candidate.balance_minor, basis, candidate.source))
    return _Gathered(
        anchors, unusable, replace(stated, anchors=tuple(whole)), placed, meanings, bank
    )


def gather_anchors(
    store: Store, ref: str, families: Families | None = None
) -> tuple[list[Anchor], int]:
    """The account's own anchors, from all three bases, and how many held
    statements could not supply one. With `families`, a balance a source blind
    to the account's Spaces states is not among them: it is the family's."""
    gathered = _gather(store, ref, families)
    return gathered.own, gathered.unusable


def _counted_through(
    rows: Iterable[Transaction],
    sightings: SightingPlacement | None = None,
    source: str = "",
) -> Callable[[date], int]:
    """The sum of the rows that count, dated on or before a day, in no more
    than a bisection per question. Rows go by `source`'s dating where
    `sightings` places for it, and by stored date otherwise."""
    placed = sightings is not None and sightings.places(source)
    counted = sorted(
        (
            sightings.day(source, t) if placed and sightings is not None else t.value_date,
            t.amount_minor,
        )
        for t in rows
        if _counts_toward(FAMILY, t)
    )
    days = [day for day, _ in counted]
    totals = list(accumulate(minor for _, minor in counted))

    def through(day: date) -> int:
        at = bisect_right(days, day)
        return totals[at - 1] if at else 0

    return through


def counted_by_day(rows: Iterable[Transaction], basis: str) -> list[tuple[date, int]]:
    """The running sum of the rows an anchor of `basis` counts, one entry per day that holds
    any: that day and the sum through its end. The same counting and dating as the prediction
    at an anchor (`derive_opening`, `walk_family`) with rows on their stored dates, so a line
    drawn from it passes through the predictions of anchors counted that way."""
    per_day: dict[date, int] = {}
    for row in rows:
        if _counts_toward(basis, row):
            per_day[row.value_date] = per_day.get(row.value_date, 0) + row.amount_minor
    return list(zip(sorted(per_day), accumulate(per_day[d] for d in sorted(per_day)), strict=True))


def family_main_anchors(
    anchors: Iterable[FamilyAnchor],
    space_rows: Mapping[str, Sequence[Transaction]],
    sightings: SightingPlacement | None = None,
) -> list[Anchor]:
    """The main account's balance at each family anchor: the family's less the
    Spaces' own counted rows through that day (a Space's rows start from nil),
    those rows placed as the anchor's source places them."""
    spaces: dict[str, list[Callable[[date], int]]] = {}

    def through(source: str) -> list[Callable[[date], int]]:
        if source not in spaces:
            spaces[source] = [
                _counted_through(rows, sightings, source) for rows in space_rows.values()
            ]
        return spaces[source]

    return [
        Anchor(
            a.day,
            a.balance_minor - sum(t(a.day) for t in through(a.source)),
            OPENED if a.source == OPENED else FAMILY,
            a.source,
        )
        for a in anchors
    ]


def walk_family(
    main: str,
    anchors: FamilyAnchors,
    members: Mapping[str, Sequence[Transaction]],
    held_categories: frozenset[str] = frozenset(),
    sightings: SightingPlacement | None = None,
    bank: Sequence[FamilyAnchor] = (),
    moments: FeedMoments | None = None,
) -> FamilyWalk:
    """Each family balance against the counted rows of the main account and
    every Space in `members` (keyed by account, main included). Pure.

    Internal transfers appear as a row in each of two members and cancel in the
    sum, so the family's rows are comparable with the family's balance where
    neither account's own are. Each balance is judged with the rows placed as
    its own source places them (`sighting_placement`).

    `bank` is the bank's own whole-account balances, each with the instant it was
    fetched: judged at that moment by `bank_balances.counts_at`, against the opening
    the other balances define, or where there is none against the earliest of them.
    They are returned as `FamilyWalk.bank_readings` and are never among `readings`.
    """
    spaces = tuple(sorted(ref for ref in members if ref != main))
    every = [t for rows in members.values() for t in rows]
    if any(t.currency != CURRENCY for t in every if not t.status.is_history):
        return FamilyWalk(
            main, spaces, (), anchors.refused_figures, "the transactions are not all in GBP"
        )
    stored = _counted_through(every)
    placed: dict[str, Callable[[date], int]] = {}

    def through(source: str, day: date) -> int:
        if sightings is None or not sightings.places(source):
            return stored(day)
        if source not in placed:
            placed[source] = _counted_through(every, sightings, source)
        return placed[source](day)

    ordered = sorted({(a.day, a.balance_minor, a.source) for a in anchors.anchors})
    opened = anchors.opened
    readings: list[FamilyReading] = []
    # With the opened anchor the opening is nil and EVERY stated balance is a
    # check; without it the earliest stated balance defines the opening.
    opening = opened.balance_minor - stored(opened.day) if opened else 0
    for index, (day, balance, source) in enumerate(ordered):
        if index == 0 and opened is None:
            opening = balance - through(source, day)
            readings.append(FamilyReading(day, balance, (source,), True))
            continue
        expected = opening + through(source, day)
        readings.append(
            FamilyReading(day, balance, (source,), False, expected, balance - expected)
        )

    def bank_through(anchor: FamilyAnchor) -> int:
        by_feed = sightings is not None and sightings.places(anchor.source)

        def feed_day(t: Transaction) -> date:
            return (
                sightings.day(anchor.source, t)
                if by_feed and sightings is not None
                else t.value_date
            )

        # `at` is always set on a bank anchor; the end of the day is the fallback that
        # judges it as a day-end figure, which is the most that can be said without it.
        moment = anchor.at or datetime.combine(anchor.day + timedelta(days=1), time.min, UTC)
        return rows_through(every, moment, feed_day, moments)

    bank_readings: list[FamilyReading] = []
    for index, found in enumerate(
        sorted(bank, key=lambda a: (a.day, a.at or _NO_INSTANT, a.balance_minor))
    ):
        if index == 0 and opened is None and not ordered:
            opening = found.balance_minor - bank_through(found)
            bank_readings.append(
                FamilyReading(found.day, found.balance_minor, (found.source,), True)
            )
            continue
        expected = opening + bank_through(found)
        bank_readings.append(
            FamilyReading(
                found.day,
                found.balance_minor,
                (found.source,),
                False,
                expected,
                found.balance_minor - expected,
            )
        )
    return FamilyWalk(
        main,
        spaces,
        tuple(readings),
        anchors.refused_figures,
        evidence=anchors.evidence,
        bank_readings=tuple(bank_readings),
        by_rows_minor=opening + stored(date.max),
        unheld=unheld_space_legs(every, anchors.evidence.known_categories | held_categories)
        if anchors.evidence
        else UnheldLegs(),
        before_opening=(
            sum(
                1
                for t in every
                if _counts_toward(FAMILY, t) and t.value_date <= opened.day
            )
            if opened
            else 0
        ),
    )


def effective_opening(
    store: Store,
    ref: str,
    rows: list[Transaction] | None = None,
    *,
    families: Families | None = None,
    explain_after: date | None = None,
    extra_anchors: Sequence[Anchor] = (),
) -> EffectiveOpening:
    """The account's opening balance as the store can derive it right now.

    `extra_anchors` are known balances to read as if the account's own held them, which only a
    measurement of a rule not yet in force passes (`statement_opening_measure`): nothing is
    stored, and an empty sequence leaves the reading exactly as it was.

    `rows` lets a caller that has already read the account's rows avoid
    reading them again. `families` says which accounts are Spaces of which and
    which sources are blind to them; without it every anchor is taken as the
    account's own, which is right for any account with no known Spaces.

    `explain_after` leaves unexplained every change at or before it, which is what a protected
    span asks (`protection`): the explanation is the costly part of a reading, and a span a
    person has verified is not worth explaining again. Which anchors agree is still judged for
    the whole account, so a balance that stops agreeing inside the span is still seen.
    """
    gathered = _gather(store, ref, families)
    held = store.transactions_for_account(ref) if rows is None else rows
    anchors = [*gathered.own, *extra_anchors]
    balance_only = is_balance_only(store.declared_kind(ref))
    unitemised = (
        derive_unitemised(ref, gathered.own, held) if balance_only else ()
    )
    walk: FamilyWalk | None = None
    stating = {a.source for a in anchors if a.source}
    if gathered.family is not None:
        stating |= {a.source for a in gathered.family.anchors}
    judged = gathered.bank.judged
    if judged:
        stating.add(BANK_SOURCE)
    spaces = families.spaces_of(ref) if families is not None else ()
    sightings = sighting_placement(store, [ref, *spaces], stating - {OPENED})
    moments = (
        FeedMoments(
            store, [ref, *spaces], min(b.day for b in judged) - timedelta(days=REACH_DAYS)
        )
        if judged
        else None
    )
    walks = (
        gathered.family is not None
        and bool(gathered.family.anchors or gathered.family.opened)
        and families is not None
    )
    members: dict[str, list[Transaction]] = {}
    if families is not None and spaces and (walks or judged):
        members = {space: store.transactions_for_account(space) for space in spaces}
    report: BankReport | None = None
    whole_bank: list[FamilyAnchor] = []
    if gathered.bank.usable or gathered.bank.refused:
        report = read_meaning(
            judged,
            members,
            lambda t: sightings.day(BANK_SOURCE, t),
            moments,
            refused=gathered.bank.refused,
            landed=len(gathered.bank.usable),
        )
        report = replace(
            report, absent=gathered.bank.absent, absent_since=gathered.bank.absent_since
        )
        for balance in judged:
            if report.gives_main:
                anchors.append(
                    Anchor(balance.day, balance.figures.cleared, BANK, BANK_SOURCE, balance.at)
                )
            if report.gives_whole:
                whole_bank.append(
                    FamilyAnchor(
                        balance.day,
                        balance.figures.total_cleared,
                        BANK_SOURCE,
                        at=balance.at,
                    )
                )
    if (walks or whole_bank) and families is not None and gathered.family is not None:
        opened = gathered.family.opened
        anchors += family_main_anchors(
            [*([opened] if opened else []), *gathered.family.anchors], members, sightings
        )
        # A Space counts as held only once it has rows: a bound Space whose
        # feed answered empty or was refused still leaves its transfers one-sided.
        held_ids = frozenset(
            uid
            for space, space_rows in members.items()
            if space_rows
            for uid in families.provider_ids.get(space, frozenset())
        )
        # The family's sum counts what the account's own opening counts: typed
        # rows are ordinary rows, and the rows derived for a balance-only account
        # are added once, here and in its own reading, never in the Spaces'.
        walk = walk_family(
            ref,
            gathered.family,
            {ref: [*held, *unitemised], **members},
            held_categories=held_ids,
            sightings=sightings,
            bank=whole_bank,
            moments=moments,
        )
        paired = frozenset(
            entity for pair in store.confirmed_transfer_pairs() for entity in pair
        )
        landed = feed_digests(store, ref)
        walk = replace(
            walk,
            round_ups=round_up_tally(held, paired, feed_round_ups(store, ref, landed)),
            round_up_gaps=round_up_gaps(
                carriers=feed_carriers(store, ref, landed),
                legs=legs_by_payment(held),
                paired=paired,
                held_spaces=held_ids,
                space_rows=[t for rows in members.values() for t in rows],
            ),
        )
        if walk.unheld.legs:
            fetches = space_fetches(store, walk.unheld.uids)
            walk = replace(walk, unheld=replace(walk.unheld, fetches=fetches))
        if walk.readings:
            walk = replace(
                walk,
                explanation=explain_walk(
                    store,
                    ref,
                    walk,
                    {ref: [*held, *unitemised], **members},
                    sightings,
                    {
                        space: families.provider_ids.get(space, frozenset())
                        for space in members
                    },
                    selection=_after(select_explained(walk), walk.changes, explain_after),
                    fold_refusals=lambda: _fold_refusals(store, families, ref, members, held),
                ),
            )
    own_anchors = {id(a) for a in gathered.own}
    assumed_nil = False
    if families is not None and ref in families.parents and anchors:
        if own_anchors:
            # A Space that has an opening of its own keeps it: a listing dated before
            # the earliest anchor it has is not a test of that opening, and would
            # otherwise become its definition.
            earliest = min(a.day for a in gathered.own)
            anchors = [a for a in anchors if id(a) in own_anchors or a.day >= earliest]
        else:
            # A Space with only its listings' balances is tested against rows that
            # start from nil, the assumption `family_main_anchors` already makes of it.
            dated = [t.value_date for t in held if not t.status.is_history]
            start = min([a.day for a in anchors] + dated)
            anchors.append(Anchor(start - timedelta(days=1), 0, ASSUMED_NIL))
            assumed_nil = True
    opening = derive_opening(
        ref,
        anchors,
        [*held, *unitemised],
        unusable_statements=gathered.unusable,
        placed=gathered.placed,
        sightings=sightings,
        moments=moments,
    )
    if assumed_nil:
        # The nil only tests the listings. It is not an opening: nothing derives, shows, or
        # pushes one, so a Space that had none still has none.
        opening = replace(opening, opening_minor=None, as_at=None, withheld=SPACE_NIL_NOTE)
    if report is not None:
        report = replace(report, sayings=_bank_sayings(opening, walk))
    explanation = (
        _explain_own(store, ref, opening, [*held, *unitemised], explain_after)
        if opening.differing and not (walk is not None and walk.readings)
        else None
    )
    return replace(
        opening,
        family=walk,
        balance_only=balance_only,
        unitemised=unitemised,
        meanings=gathered.meanings,
        disregarded=gathered.disregarded,
        stale_disregards=gathered.stale,
        bank=report,
        explanation=explanation,
    )


#: Bases that no source lists rows for, so "the rows it lists that the store does not count"
#: means nothing for them: a person's stated balance, the nil opening, and a family balance
#: with the Spaces' rows taken off.
_NOT_LISTED_BY_ANY_SOURCE = frozenset({STATED, OPENED, ASSUMED_NIL, FAMILY})


def own_walk(ref: str, opening: EffectiveOpening) -> FamilyWalk:
    """The account's own anchors as a walk of one account, which `explain_walk` reads.

    Each reading goes by whoever states it (`Anchor.stating`), so the explanation compares
    that source's rows with the store's. There is no Space and no opened anchor: the
    window of a change with no earlier balance from its own source starts at the anchor
    that defined the opening.
    """
    return FamilyWalk(
        ref,
        (),
        tuple(
            FamilyReading(
                r.anchor.day,
                r.anchor.balance_minor,
                (r.anchor.stating,),
                r.defines_opening,
                r.expected_minor,
                r.difference_minor,
            )
            for r in opening.readings
        ),
    )


def _after(
    selection: Selection, changes: Sequence[FaultChange], after: date | None
) -> Selection:
    """The selection without the changes dated on or before `after`."""
    if after is None:
        return selection
    kept = [n for n in selection.explain if changes[n].day > after]
    return Selection(
        kept,
        {first: later for first, later in selection.pairs.items() if first in kept},
        selection.omitted,
        selection.bound,
    )


def _explain_own(
    store: Store,
    ref: str,
    opening: EffectiveOpening,
    rows: Sequence[Transaction],
    explain_after: date | None = None,
) -> WalkExplanation:
    """Why each change among the account's own anchors happened, for a source that lists rows."""
    walk = own_walk(ref, opening)
    listing = {
        r.anchor.stating
        for r in opening.readings
        if r.anchor.basis not in _NOT_LISTED_BY_ANY_SOURCE
    }
    # The days each stating source gave the rows, for the explanation only: how an anchor
    # is judged is unchanged (`derive_opening`), so no verdict moves.
    placement = sighting_placement(store, [ref], listing)
    changes = walk.changes
    chosen = _after(select_explained(walk), changes, explain_after)
    wanted = [n for n in chosen.explain if changes[n].source in listing]
    return explain_walk(
        store,
        ref,
        walk,
        {ref: rows},
        placement,
        selection=Selection(
            wanted,
            {first: later for first, later in chosen.pairs.items() if first in wanted},
            chosen.omitted,
            chosen.bound,
        ),
    )


def _bank_sayings(opening: EffectiveOpening, walk: FamilyWalk | None) -> tuple[str, ...]:
    """What the newest bank balance says about the differences the other sources show.

    One sentence for the whole-account walk where there is one (the account's own
    anchors are then the same differences with the Spaces' rows taken off, and
    saying both would say each twice), otherwise one for the account's own anchors.
    Nothing where the bank balance defines the opening, since nothing tests it.
    """
    if walk is not None and (walk.readings or walk.bank_readings):
        bank = [r for r in walk.bank_readings if r.difference_minor is not None]
        if not bank:
            return ()
        others = by_source(
            (r.sources[0], r.difference_minor or 0)
            for r in walk.readings
            if r.difference_minor is not None
        )
        newest = bank[-1]
        said = say(newest.day, newest.difference_minor or 0, others, len(walk.changes))
        return (said,) if said else ()
    bank_own = [
        r
        for r in opening.readings
        if r.anchor.source == BANK_SOURCE and r.difference_minor is not None
    ]
    if not bank_own:
        return ()
    others = by_source(
        (r.anchor.source or r.anchor.basis, r.difference_minor or 0)
        for r in opening.readings
        if r.anchor.source != BANK_SOURCE and r.difference_minor is not None
    )
    if not others:
        # Nothing else is stated, so "every other balance agrees" would claim a test
        # that was never made (a Space has only the balances its listings state).
        return ()
    newest_own = bank_own[-1]
    said = say(newest_own.anchor.day, newest_own.difference_minor or 0, others)
    return (said,) if said else ()


def _fold_refusals(
    store: Store,
    families: Families,
    ref: str,
    members: Mapping[str, Sequence[Transaction]],
    held: Sequence[Transaction],
) -> dict[str, str]:
    """Each main-account row of the family the Space fold left counted -> why, in a sentence.

    The fold is a pure function of the rows, their sightings, and the account map
    (`space_attribution.plan_folds`), so the family's own rows answer for the
    family: a copy's candidates are all in the main account or its Spaces.
    """
    rows = [*held, *(row for rows_of in members.values() for row in rows_of)]
    sightings = store.sighting_sources({ref, *members})
    links, uids = store.stated_ids_by_entity()
    plan = plan_folds(
        rows, sightings, families.feeds, families.parents, links=links, uids=uids
    )
    return {refusal.entity_id: refusal.describe() for refusal in plan.refusals}


def effective_openings(
    store: Store, refs: Iterable[str], *, families: Families | None = None
) -> dict[str, EffectiveOpening]:
    return {ref: effective_opening(store, ref, families=families) for ref in refs}


def _known_account(store: Store, ref: str) -> bool:
    if store.declared_account(AccountRef(ref)) is not None:
        return True
    return (
        store.connection.execute(
            "SELECT 1 FROM transactions WHERE account_id = ? LIMIT 1", (ref,)
        ).fetchone()
        is not None
    )


def _parse_day(text: str) -> date:
    if not _DAY.match(text.strip()):
        raise AnchorRefused("the date is written YYYY-MM-DD")
    try:
        return date.fromisoformat(text.strip())
    except ValueError as exc:
        raise AnchorRefused("the date is not a real calendar date") from exc


def parse_pounds_and_pence(amount_text: str) -> int:
    """A typed figure in pounds and pence as signed minor units.

    The one reading of a typed amount, shared by the stated-balance form and the
    typed-transaction form so that two doors cannot come to accept different
    figures. Every refusal is a fixed sentence: the figure typed is never quoted,
    because a refusal page is reachable by an address.
    """
    typed = amount_text.strip()
    if not _AMOUNT.match(typed):
        raise AnchorRefused(
            "the amount is not a decimal figure in pounds and pence, with at most two "
            "decimal places"
        )
    try:
        return parse_amount(typed, currency=CURRENCY)
    except (DataError, ValueError, ArithmeticError):
        # `from None`: the parser's own message quotes the text it was given.
        raise AnchorRefused("the amount could not be read exactly") from None


def parse_calendar_day(text: str) -> date:
    """A typed date, written YYYY-MM-DD, that exists. Shared with the typed-transaction form."""
    return _parse_day(text)


def known_account(store: Store, ref: str) -> bool:
    """Whether the account is declared or holds rows: the test every typed door applies."""
    return _known_account(store, ref)


def record_stated_anchor(
    store: Store,
    ref: str,
    day_text: str,
    amount_text: str,
    *,
    currency: str = CURRENCY,
    today: date | None = None,
) -> Anchor:
    """Add a stated anchor, or replace the one already stated for that date.

    Refuses an account the store has never heard of, a date that has not
    happened yet (it would sort last and read as the current balance), a
    currency other than GBP, and an amount that is not an exact decimal. Every
    refusal is raised BEFORE anything is written.
    """
    ref = ref.strip()
    if not ref or not _known_account(store, ref):
        raise AnchorRefused(
            "no account is declared or holds transactions under that reference, so there "
            "is nothing to state a balance for"
        )
    day = _parse_day(day_text)
    if day > (today or datetime.now(UTC).date()):
        raise AnchorRefused("a balance cannot be stated for a date that has not happened yet")
    if currency != CURRENCY:
        raise AnchorRefused(f"only {CURRENCY} balances are held")
    minor = parse_pounds_and_pence(amount_text)
    store.record_valuation_row(
        asset_id=_asset_id(ref),
        kind=ACCOUNT_BALANCE_KIND,
        observed_at=day,
        source=STATED,
        value_minor=minor,
        currency=CURRENCY,
    )
    return Anchor(day, minor, STATED)


def remove_stated_anchor(store: Store, ref: str, day_text: str) -> bool:
    """Remove the stated anchor for one date, keeping a record of it. False when there was none.

    The figure is kept in the private record of removed balances (`removed_stated_anchors`), so
    a removal made by mistake can be read back on the values view and stated again.
    """
    return store.remove_stated_balance(
        asset_id=_asset_id(ref.strip()),
        observed_at=_parse_day(day_text),
        source=STATED,
    )


def disregard_balance(
    store: Store,
    ref: str,
    day_text: str,
    source: str,
    basis: str,
    *,
    families: Families | None = None,
    which: int = 0,
) -> bool:
    """Disregard ONE known balance: the `which`th, by place, of those `source` states for `day`
    on `basis` that are still read. Every other balance, for that day or another, is as it was.

    This is what removing "the balance for a date" could not do. A removal deletes a stated
    balance and never touches the ones a statement or the aggregator derive; a conflict between
    a statement and the aggregator on one day needs one of the two set aside and the other kept.
    Two statements of one layout closing on one day with different figures are two balances under
    one key, told apart by `which` (the page offers one button each). The record keeps the
    balance's figure so that it ends with the balance (`_gather`); it is never shown.

    Refused, before anything is written, for an account the store has not heard of, for a balance
    the account does not hold, and for a kind a disregard does not reach (`DISREGARDABLE_BASES`),
    the nil opening of an account among them. The decision survives a rebuild from raw, which
    derives the same balance again and finds it disregarded.
    """
    ref = ref.strip()
    if not ref or not _known_account(store, ref):
        raise AnchorRefused("no account is declared or holds transactions under that reference")
    key = (_parse_day(day_text), source.strip(), basis.strip())
    reading = effective_opening(store, ref, families=families)
    in_reading = [r.anchor for r in reading.readings if anchor_key(r.anchor) == key]
    if in_reading and not any(can_be_disregarded(a) for a in in_reading):
        raise AnchorRefused(
            "that kind of known balance cannot be disregarded: only the balances of the account's "
            "own statements, the aggregator, an export, and ones you stated can be"
        )
    held = {a.balance_minor for a in in_reading if can_be_disregarded(a)}
    off = {a.balance_minor for a in reading.disregarded if anchor_key(a) == key}
    rows = store.disregarded_balance_rows(ref)
    stale = {f for day, who, how, f in rows if (day, who, how) == key}
    candidates = place_among(held | off | stale, key)
    if not 0 <= which < len(candidates):
        raise AnchorRefused("the account holds no such known balance for that day")
    figure = candidates[which]
    if figure in off or figure in stale:
        raise AnchorRefused("that balance is already disregarded, so nothing was changed")
    return store.disregard_balance(ref, *key, figure)


def place_among(figures: Iterable[int], key: tuple[date, str, str]) -> list[int]:
    """The figures held under one key in the one order a page and a request agree on.

    A place is named by this order and never by the figures' size, which would tell a page's
    reader which of two balances is lower, and it counts the balances disregarded and the
    disregards no longer applying as well as those still read, so it does not move when one is
    disregarded: the same request sent twice names the same balance both times.
    """
    return sorted(
        set(figures),
        key=lambda figure: hashlib.sha256(f"{key}|{figure}".encode()).hexdigest(),
    )


def use_balance_again(
    store: Store,
    ref: str,
    day_text: str,
    source: str,
    basis: str,
    *,
    which: int = 0,
    families: Families | None = None,
) -> bool:
    """Read a disregarded known balance again: the one at place `which` (`place_among`) among
    those held for that day, whoever states it, and basis. A disregard whose balance is gone is
    removed the same way. False where that place holds no disregard."""
    ref = ref.strip()
    key = (_parse_day(day_text), source.strip(), basis.strip())
    rows = {f for day, who, how, f in store.disregarded_balance_rows(ref) if (day, who, how) == key}
    gathered = _gather_all(store, ref, families)
    held = {a.balance_minor for a in gathered.own if anchor_key(a) == key}
    candidates = place_among(held | rows, key)
    if not 0 <= which < len(candidates) or candidates[which] not in rows:
        return False
    return store.use_balance_again(ref, *key, candidates[which])


@dataclass(frozen=True)
class RemovedAnchor:
    """A stated balance a person removed, and the figure it held."""

    day: date
    source: str
    balance_minor: int
    removed_at: str


def removed_stated_anchors(store: Store, ref: str) -> list[RemovedAnchor]:
    """The balances removed from an account and not stated again since, newest removal first."""
    return [
        RemovedAnchor(
            day=date.fromisoformat(str(row["observed_at"])),
            source=str(row["source"]),
            balance_minor=int(row["value_minor"]),
            removed_at=str(row["removed_at"]),
        )
        for row in store.removed_stated_balances(_asset_id(ref.strip()))
    ]
