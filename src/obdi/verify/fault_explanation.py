"""Why a stated balance and the family's rows part company, by exact arithmetic.

Where the difference from the rows CHANGES between two stated balances, the
change is one number: what the source's balance moved by, less what the counted
rows moved by, over the same window. This module tests, in a fixed order, which
set of rows accounts for exactly that number, and says which tests hold. It
never names a figure, a description, or a payee: a row is named by the day each
source gave it, which way it moved, who saw it, and its status, so the account
reads the same masked or not.

THE WINDOW is (the day of the previous balance the SAME source stated, this
day], each row on the day THAT source gave it (`sighting_placement`). Where the
previous balance in the walk came from another source, its own disagreement
with the rows is not this source's change, which is the first test.

AN ACCOUNT WITHOUT SPACES is explained the same way (`balance_anchors.own_walk`): its
own anchors are a walk of one account, each stated by the source that lists its rows (a
held statement, the aggregator, the bank's own feed), and the window of a change with no
earlier balance from its source starts at the anchor that defined the opening. A source
says nothing of the days before its first listed row, so a row dated earlier is outside
what it covers and is never "counted, not listed". Anchors no source lists rows for (a
person's stated balance) are not explained.

THE TESTS, in order, each decided by exact arithmetic in minor units:

  source disagreement   this source's difference has not moved since its own
                        previous balance: the change is two sources stating
                        different balances, not rows
  listed, not counted   the sum of the rows the source lists in the window that
                        the family does not count, each with why not (void,
                        folded as a Space copy, folded as the same money,
                        pending, reversed, held under another account, or not
                        held at all)
  counted, not listed   minus the sum of the rows the family counts in the
                        window that the source does not list
  a different figure    the source's row and the store's row are one payment
                        under two figures
  combined              none of those alone, but the three taken together
                        equal the change exactly
  one row              a single counted row, or the negative of one
  feed status rows      for each feed status other than SETTLED among the counted
                        rows in the window (`feed_statuses`): the sum, or minus the
                        sum, of the rows of that status
  feed status left out  leave the rows of one such status out of the count and
                        either nothing is left to explain, or the unlisted rows
                        still counted sum to what is left
  no-row status rows    the sum, or minus the sum, of the rows the store counts
                        whose own feed item is, in the newest landed feed, a status
                        that makes no row (`feed_statuses.makes_no_row`): a row made
                        from an earlier fetch whose item the bank later declined, which
                        the provider drops on the later fetch and which stays counted
                        only where another source also lists it (`declined_items`). The
                        statuses are taken together, so it holds where no single
                        status's own test does
  straddling          the rows whose date from the source and stored date fall
                        on different sides of this balance, which would mean the
                        source's dating is not being applied to them
  timing pair          for a change that a later change of exactly the opposite
                        size undoes (`fault_structure`): the counted rows dated
                        inside one change's window by the source and inside the
                        other's by the store sum to the change, exactly. One
                        explanation covers the pair, given at its first change
  an unheld Space       a transfer leg to a Space whose rows are not held
  export opening        the export's own balance before its first row is not nil
  row counts           the export lists a different number of rows in the window
                        from the number of sightings the store holds of it
  none of these         with the counts of rows each side of the window

WITHIN AN EXPORT'S WINDOW the first row after which the export's own balance and the
store's running sum part is named as well (`ChangeExplanation.parting`, by
`export_parting`), which narrows a differing day to a row. It is not one of the
tests above and changes no verdict or count.

WHERE A CHANGE EQUALS A ROW OR A SUM OF ROWS, every source is asked whether it lists
those rows in the window (`ChangeExplanation.searched`, by `_SourceSearch`): counts and
source names, so the reader sees which sources agree with which.

THE FEED ITEMS THAT MADE NO ROW (`ChangeExplanation.no_rows`, by `_NoRowSearch`) are
listed beside every change whose window holds one: a declined attempt beside a counted
payment is the context that explains a difference, and no page showed it. Each is
compared in code, and only the outcome is kept, with the row it sits nearest among
those that explain the change: whether it has the same size, whether it has the same
recipient, and how long before or after that row it sits. It is display only: such an
item is never money and no row is made for it.

THE IDENTITY. A source's step is the sum of the rows it lists, so the change is
always (listed, not counted) - (counted, not listed) + (figure differences); a
residual after that is the finding in itself, and is said.

An export's rows are matched to the store's sightings of it by day and figure,
because an export carries no id. Rows that match nothing are "not held at all",
and sightings that match no row are counted but not listed.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from itertools import accumulate
from typing import TYPE_CHECKING, TypeVar

from ..core.masking import Structural
from ..core.models import Transaction, TransactionStatus
from ..ingest.family_anchors import CSV_SOURCE, ExportReading, ExportRow, held_exports
from ..ingest.feed_item_shape import FeedShapes, ItemShape
from ..ingest.feed_statuses import FeedItem, FeedStatuses, makes_no_row
from ..ingest.identity import normalise_description
from ..ingest.round_up_accounts import (
    Carrier,
    carrier_state,
    feed_carriers,
    feed_uids_by_entity,
    legs_by_payment,
)
from ..ingest.sighting_placement import SightingPlacement
from ..ingest.store import Store
from .bank_balances import FeedMoments
from .export_parting import (
    ELSEWHERE,
    HELD,
    NOT_COUNTED,
    NOTHING,
    Counterpart,
    RowParting,
    Surplus,
    first_parting,
)

if TYPE_CHECKING:
    from .balance_anchors import FamilyWalk, FaultChange

_T = TypeVar("_T")

#: The most explanations worked out for one walk: a safety bound on the page's size
#: and the work, not the usual count.
#: Every permanent change is explained, and a timing pair once between its two
#: changes (`fault_structure.select_explained` chooses which), so a walk reaches
#: this only where it holds hundreds of independent faults.
#: Measured before it was a bound: with a limit of twenty, "five of the 25 changes
#: carry no explanation", and three of those five were permanent.
EXPLAINED_CHANGES = 200

#: How many rows are named under one test before the rest are only counted.
NAMED_ROWS = 6

DISAGREEMENT = "source-disagreement"
LISTED_NOT_COUNTED = "listed-not-counted"
COUNTED_NOT_LISTED = "counted-not-listed"
DIFFERENT_FIGURE = "different-figure"
COMBINED = "combined"
ONE_ROW = "one-row"
FEED_STATUS_ROWS = "feed-status-rows"
FEED_STATUS_LEFT_OUT = "feed-status-left-out"
NO_ROW_STATUS_ROWS = "no-row-status-rows"
STRADDLING = "straddling"
TIMING_PAIR = "timing-pair"
UNHELD_SPACE = "unheld-space"
ROW_COUNTS = "row-counts"
EXPORT_OPENING = "export-opening"
NONE = "none"

#: How near in days a row must lie to be another's counter-item.
COUNTER_ITEM_DAYS = 3

#: The feed status that is an ordinary payment: the baseline the status tests compare against.
ORDINARY_FEED_STATUS = "SETTLED"

#: How far apart in days two rows of one size and direction may lie and still be
#: offered as each other's counterpart across an export comparison (`Lookalike`).
#: Wide on purpose: the matcher's own window is seven days, so a row only
#: further away than that is the case this exists to show.
LOOKALIKE_DAYS = 30


@dataclass(frozen=True)
class RowNote:
    """A row, named without a figure or a description.

    Every field is structural (`masking`): this record is reached through the
    ledger's view, and a value field added here would be masked until somebody
    decided it was safe to show.
    """

    #: (source, ISO day) for each source that dated it, and ("ledger", day) for its stored date.
    dates: Structural[tuple[tuple[str, str], ...]]
    #: "in" or "out".
    direction: Structural[str]
    sources: Structural[tuple[str, ...]]
    status: Structural[str]
    #: Why the family does not count it, or the export does not list it; "" for neither.
    why: Structural[str] = ""
    transfer: Structural[bool] = False
    figure_differs: Structural[bool] = False
    #: The account the row is held in, as "the main account" or "the Space <name>".
    account: Structural[str] = ""
    #: The row is a round-up leg, made beside a payment that carried a round-up.
    round_up_leg: Structural[bool] = False
    #: For a transfer leg: "paired" or "unpaired", and the account of its partner.
    pairing: Structural[str] = ""
    partner_account: Structural[str] = ""
    #: What became of the round-up the row carries (`round_up_accounts.carrier_state`), or "".
    carries: Structural[str] = ""
    #: For a reversed row: whether a row of the opposite direction and equal size
    #: lies within `COUNTER_ITEM_DAYS`; None for any other row.
    counter_item: Structural[bool | None] = None
    #: For a round-up leg with no pair: whether a row of its Space of the same size
    #: coming in lies within `COUNTER_ITEM_DAYS`, paired with something else or not;
    #: None for any other row.
    arrival_near: Structural[bool | None] = None
    #: For a main-account row the Space fold left counted: why it could not be
    #: paired one to one with a Space row (`space_attribution.FoldRefusal`); "" for any other row.
    fold_refusal: Structural[str] = ""
    #: For a confirmed transfer leg: its partner's direction and day, and whether the
    #: partner is itself an internal leg (False: an ordinary payment); "" and None otherwise.
    partner_direction: Structural[str] = ""
    partner_day: Structural[str] = ""
    partner_is_leg: Structural[bool | None] = None
    #: For a row the export does not list, or an export row the store does not count:
    #: what the other side holds that is like it (`Lookalike`); None for any other row.
    lookalike: Structural[Lookalike | None] = None
    #: The bank's own feed status of the row's item, newest landed (`feed_statuses`);
    #: "" for a row no feed item is its own.
    feed_status: Structural[str] = ""
    #: The instant the newest landed feed states for the row's item, in UTC (`feed_statuses`);
    #: None for a row no feed item is its own, or whose item states none.
    feed_at: Structural[datetime | None] = None
    #: How the row's feed item differs from the usual item like it (`feed_item_shape`);
    #: None for a row no feed item is its own.
    feed_shape: Structural[ItemShape | None] = None


@dataclass(frozen=True)
class Lookalike:
    """A row on the other side of an export comparison that has the same size and direction.

    The question it answers is the one a missing row raises: is it really absent,
    or is it there under another day or another row? Every field is structural
    (`masking`): the size is the thing both rows are said to share, and is never stated.
    """

    #: "export": the export lists a row like a counted row it does not list.
    #: "store": the store counts a row like an export row it does not count.
    side: Structural[str]
    #: Whether any row of that size and direction lies within `LOOKALIKE_DAYS`.
    found: Structural[bool]
    #: How many days between the two rows' dates, the nearest being chosen.
    days_away: Structural[int] = 0
    #: For side "export": what the export row is sighted on - "nothing" (no stored row
    #: carries it), "this row", "another row", or "a row of another account".
    #: For side "store": whether the export lists the counted row - "listed" or "unlisted".
    sighted_on: Structural[str] = ""
    #: The other row, named, where it is held in the family.
    other: Structural[RowNote | None] = None
    #: The source whose listing is compared, where it is not the export ("" for the export).
    #: A statement or a feed lists rows as an export does, so the comparison is the same.
    source: Structural[str] = ""
    #: Whether the two rows name the same recipient (`_recipient_agreement`): "agrees",
    #: "differs", or "unknown". Only that, never the recipient. "" where none was found.
    recipient: Structural[str] = ""


@dataclass(frozen=True)
class StatusRows:
    """The counted rows of one feed status in a change's window, and what the status tests say.

    Present for every status other than `ORDINARY_FEED_STATUS` that a counted row in
    the window carries, so the page can say a test did not hold as well as that it did.
    """

    status: Structural[str]
    rows: Structural[RowSet]
    #: The change equals the sum of those rows ("equals"), minus it ("equals minus"),
    #: or neither ("").
    equals: Structural[str] = ""
    #: What leaving them out of the count leaves: "nil", "sum" (the unlisted rows still
    #: counted), or "".
    left: Structural[str] = ""


@dataclass(frozen=True)
class RowSet:
    """Some rows, the first few named and the rest counted."""

    count: Structural[int] = 0
    named: Structural[tuple[RowNote, ...]] = ()
    #: How many were counted without being named.
    more: Structural[int] = 0


@dataclass(frozen=True)
class NoRowItem:
    """A feed item that made no row, and how it sits beside the row nearest it.

    Every field is structural (`masking`): the size and the recipient were compared in
    code and only whether they agree is kept, as in `Lookalike`.
    """

    status: Structural[str]
    #: "in", "out", or "" where the item states neither.
    direction: Structural[str]
    #: The instant the item states, in UTC.
    at: Structural[datetime]
    #: Whether any row that explains the change was there to compare with.
    compared: Structural[bool] = False
    #: That row's direction, and the instant the feed states for it (None where it states none).
    row_direction: Structural[str] = ""
    row_at: Structural[datetime | None] = None
    #: Whether the item and that row have the same size.
    same_size: Structural[bool] = False
    #: Whether they name the same recipient: "agrees", "differs", or "unknown" (`_agreement`).
    recipient: Structural[str] = ""
    #: Seconds from that row to the item: negative where the item came first; None where
    #: either states no time.
    seconds_after: Structural[int | None] = None


@dataclass(frozen=True)
class NoRowItems:
    """The feed items in a window that made no row: the first few named, the rest counted."""

    count: Structural[int] = 0
    named: Structural[tuple[NoRowItem, ...]] = ()
    more: Structural[int] = 0


@dataclass(frozen=True)
class ChangeExplanation:
    """Which tests hold for one change, in the order they are made."""

    day: Structural[date]
    #: The day of the previous balance the same source stated; None when it had none.
    after: Structural[date | None]
    source: Structural[str]
    #: The source whose balance came just before in the walk, when it is another one.
    previous_source: Structural[str]
    holds: Structural[tuple[str, ...]]
    listed_not_counted: Structural[RowSet] = field(default_factory=RowSet)
    counted_not_listed: Structural[RowSet] = field(default_factory=RowSet)
    different_figure: Structural[RowSet] = field(default_factory=RowSet)
    #: The one counted row that equals the change, or minus it.
    one_row: Structural[RowNote | None] = None
    one_row_negated: Structural[bool] = False
    #: Each feed status other than SETTLED among the counted rows in the window.
    feed_status_rows: Structural[tuple[StatusRows, ...]] = ()
    #: Whether the change equals the sum of the counted rows in the window whose own feed
    #: item is a status that makes no row ("equals"), minus it ("equals minus"), or neither
    #: (""); the rows are named only where it does.
    no_row_status_rows: Structural[RowSet] = field(default_factory=RowSet)
    no_row_status_equals: Structural[str] = ""
    #: The feed items in the window that made no row at all.
    no_rows: Structural[NoRowItems] = field(default_factory=NoRowItems)
    straddling: Structural[RowSet] = field(default_factory=RowSet)
    #: Rows the export lists in the window, and sightings of it the store holds there.
    export_rows: Structural[int | None] = None
    store_sightings: Structural[int | None] = None
    #: Counted rows dated before the window, inside it, and after it.
    rows_before: Structural[int] = 0
    rows_inside: Structural[int] = 0
    rows_after: Structural[int] = 0
    #: The change's position in `FamilyWalk.readings`, which ties it to the walk.
    index: Structural[int] = -1
    #: For the first change of a timing pair: the day of the later change that
    #: undoes it, where the explanation covers both. None for any other change.
    undone_on: Structural[date | None] = None
    #: Rows that sit on different sides of the pair's two balances: dated by the
    #: source inside one change's window and by the store inside the other's.
    #: Empty for any change that is not the first of a pair.
    sides: Structural[RowSet] = field(default_factory=RowSet)
    #: Whether the change equals minus the sum of `sides` rather than their sum.
    sides_negated: Structural[bool] = False
    #: For a change an export states: the first of its rows after which the export's
    #: balance and the store's running sum part (`export_parting`); None otherwise.
    parting: Structural[RowParting | None] = None
    #: Where the change equals a single row or a sum of rows: what each source says of
    #: those rows in this window (`SourceSearch`); empty otherwise.
    searched: Structural[tuple[SourceSearch, ...]] = ()


@dataclass(frozen=True)
class SourceSearch:
    """What one source says of the rows a change is explained by, in the change's window.

    Counts and a source's name only: the rows are the ones the explanation names, whose
    size is never stated.
    """

    source: Structural[str]
    #: Of the `of` rows, how many the source sighted on a day inside the window.
    listed: Structural[int]
    of: Structural[int]
    #: Of those it did not list in the window, how many it sighted on another day.
    elsewhere: Structural[int]
    #: Whether the source's own sightings of the family reach into the window at all: a
    #: certified statement covers its own period, and says nothing of days outside it.
    covers: Structural[bool]


@dataclass(frozen=True)
class ExportFacts:
    """What the held exports are like, in counts."""

    exports: Structural[int]
    rows: Structural[int]
    #: Rows dated earlier than a row the export's own sequence had already passed.
    out_of_order: Structural[int]
    #: Days holding a row that its sequence does not cut cleanly, so state no balance.
    uncut_days: Structural[int]
    #: Rows listed that no sighting in the store matches by day and figure.
    unsighted: Structural[int]


@dataclass(frozen=True)
class ReversedFacts:
    """The rows held as history because the bank reversed them, in counts.

    Three numbers, taken over the whole account: they are what says whether the
    reading "a reversed row is not money" still holds. A reversal that arrives as
    a changed status alone (the export omits the row, and no counter-item exists)
    is consistent with it; an export that lists the row, or a counter-item that
    is itself money, is what would show it wrong.
    """

    held: Structural[int] = 0
    #: Of those, the rows an export lists.
    listed: Structural[int] = 0
    #: Of those, the rows with a counter-item (`RowNote.counter_item`).
    counter_item: Structural[int] = 0


@dataclass(frozen=True)
class StatusCount:
    """The counted rows carrying one feed status, in counts over the whole account."""

    status: Structural[str]
    counted: Structural[int]
    #: Of those, the rows an export lists.
    listed: Structural[int]
    #: Of those, the rows with a counter-item (`RowNote.counter_item`).
    counter_item: Structural[int]


@dataclass(frozen=True)
class FeedStatusFacts:
    """What the bank's own feed says its counted rows are, and what it says that yields no row.

    The counts are what say whether a status other than SETTLED is money: a status
    whose rows the export omits and which have no counter-item would be a payment
    the bank took back by changing the item alone.
    """

    by_status: Structural[tuple[StatusCount, ...]] = ()
    #: Status name -> feed items that made no row, for a status the provider's map does not
    #: list, and for one it drops on purpose; the two kinds are kept apart.
    unmapped: Structural[tuple[tuple[str, int], ...]] = ()
    dropped: Structural[tuple[tuple[str, int], ...]] = ()


@dataclass(frozen=True)
class WalkExplanation:
    changes: Structural[tuple[ChangeExplanation, ...]] = ()
    facts: Structural[ExportFacts | None] = None
    reversed: Structural[ReversedFacts] = field(default_factory=ReversedFacts)
    feed_statuses: Structural[FeedStatusFacts] = field(default_factory=FeedStatusFacts)
    #: Changes that were due an explanation and have none because `EXPLAINED_CHANGES`
    #: was reached; nil means the bound was not met.
    omitted: Structural[int] = 0
    #: The bound that applied, so the page names the one that was used.
    bound: Structural[int] = EXPLAINED_CHANGES


@dataclass(frozen=True)
class Selection:
    """Which changes of a walk are explained, and which of them are the first of a timing pair.

    Chosen by `fault_structure.select_explained`, which owns what a pair is.
    Positions are into `FamilyWalk.changes`, earliest first.
    """

    explain: Sequence[int]
    #: The first change of each pair -> the later change that undoes it.
    pairs: Mapping[int, int] = field(default_factory=dict)
    #: Changes due an explanation that the bound left out.
    omitted: int = 0
    bound: int = EXPLAINED_CHANGES


@dataclass(frozen=True)
class _Entry:
    day: date
    minor: int
    #: The day under the other dating, for rows that have two.
    other: date
    note: Callable[[], RowNote]
    #: The stored row it stands for, where it is one ("" for a row only an export lists).
    entity: str = ""


class _Dated:
    """Entries by day, summed and counted over any window in a bisection."""

    def __init__(self, entries: Iterable[_Entry]) -> None:
        self.entries = sorted(entries, key=lambda entry: entry.day)
        self._days = [entry.day for entry in self.entries]
        self._totals = [0, *accumulate(entry.minor for entry in self.entries)]

    def _span(self, after: date | None, through: date) -> tuple[int, int]:
        return (
            0 if after is None else bisect_right(self._days, after),
            bisect_right(self._days, through),
        )

    def total(self, after: date | None, through: date) -> int:
        low, high = self._span(after, through)
        return self._totals[high] - self._totals[low]

    def within(self, after: date | None, through: date) -> list[_Entry]:
        low, high = self._span(after, through)
        return self.entries[low:high]

    def count(self, after: date | None, through: date) -> int:
        low, high = self._span(after, through)
        return high - low

    def __len__(self) -> int:
        return len(self.entries)


def _inside(day: date, after: date | None, through: date) -> bool:
    return (after is None or day > after) and day <= through


def _rowset(entries: Sequence[_Entry]) -> RowSet:
    named = tuple(entry.note() for entry in entries[:NAMED_ROWS])
    return RowSet(len(entries), named, len(entries) - len(named))


@dataclass
class _View:
    """One source's dating of the family's rows, built once and bisected per change."""

    counted: _Dated
    #: Counted rows the source does not list, on their stored dates.
    unlisted: _Dated
    #: Rows the source lists that are not counted, and the figure each adds to its step.
    held_back: _Dated
    #: One payment under two figures: the source's figure less the store's.
    figures: _Dated
    #: Counted rows whose two dates differ, once under each.
    by_source: _Dated
    by_stored: _Dated
    #: The rows the source is shown to list (an export's matched rows), where it is one.
    represented: frozenset[str] = frozenset()
    #: Counted rows by feed status other than `ORDINARY_FEED_STATUS`, and the unlisted
    #: ones among them.
    by_feed_status: Mapping[str, _Dated] = field(default_factory=dict)
    unlisted_by_feed_status: Mapping[str, _Dated] = field(default_factory=dict)
    #: Counted rows whose own feed item is a status that makes no row, whatever the status.
    by_no_row_status: _Dated = field(default_factory=lambda: _Dated(()))


@dataclass(frozen=True)
class RowAbout:
    """What is knowable of a row beyond its dates, direction, and status."""

    account: str
    round_up_leg: bool
    pairing: str
    partner_account: str
    carries: str
    counter_item: bool | None
    arrival_near: bool | None
    fold_refusal: str = ""
    partner_direction: str = ""
    partner_day: str = ""
    partner_is_leg: bool | None = None


class _RowFacts:
    """The pairings, carriers, and counter-items of the family's rows, each read once, on first use.

    The pairings and carriers are whole-account reads, so a page that names
    twenty changes pays for them once and a page that names none pays nothing.
    """

    def __init__(
        self,
        store: Store,
        main: str,
        members: Mapping[str, Sequence[Transaction]],
        by_entity: Mapping[str, Transaction],
        space_uids: Mapping[str, frozenset[str]],
        fold_refusals: Callable[[], Mapping[str, str]] | None = None,
    ) -> None:
        self.store = store
        self.main = main
        self.members = members
        self.by_entity = by_entity
        self.space_uids = space_uids
        self._refusals_of = fold_refusals
        self._refusals: Mapping[str, str] | None = None
        self._pairs: dict[str, str] | None = None
        self._carriers: dict[str, Carrier] | None = None
        self._uids: dict[str, frozenset[str]] = {}
        self._legs: dict[str, Transaction] = {}
        self._counters: dict[tuple[int, int], list[tuple[date, str]]] | None = None
        self._statuses: FeedStatuses | None = None
        self._shapes: FeedShapes | None = None

    @property
    def feed(self) -> FeedStatuses:
        """The feed statuses of every account's items, read on first use."""
        if self._statuses is None:
            self._statuses = FeedStatuses(self.store, self.members)
        return self._statuses

    @property
    def shapes(self) -> FeedShapes:
        """How each row's feed item differs from the usual one, compared on first use."""
        if self._shapes is None:
            self._shapes = FeedShapes(self.feed)
        return self._shapes

    @property
    def pairs(self) -> dict[str, str]:
        """Each entity of a confirmed transfer pair -> the other entity of its pair."""
        if self._pairs is None:
            self._pairs = {}
            for debit, credit in self.store.confirmed_transfer_pairs():
                self._pairs[debit] = credit
                self._pairs[credit] = debit
        return self._pairs

    def _account_of(self, entity: str) -> str:
        found = self.by_entity.get(entity)
        if found is not None:
            return found.account_id
        row = self.store.connection.execute(
            "SELECT account_id FROM transactions WHERE entity_id = ?", (entity,)
        ).fetchone()
        return str(row["account_id"]) if row is not None else ""

    def _partner_of(self, entity: str) -> tuple[str, str, bool | None]:
        """A pair's other row: its direction, its stored day, and whether it is an internal leg.

        Read from the family where it is held, and from the store for a row of
        another account. Whether it is a leg is the question that tells a leg
        paired with a leg from a leg paired with an ordinary payment.
        """
        found = self.by_entity.get(entity)
        if found is not None:
            return _direction(found.amount_minor), found.value_date.isoformat(), (
                found.is_internal_transfer
            )
        row = self.store.connection.execute(
            "SELECT amount_minor, value_date, is_internal_transfer FROM transactions "
            "WHERE entity_id = ?",
            (entity,),
        ).fetchone()
        if row is None:
            return "", "", None
        return (
            _direction(int(row["amount_minor"])),
            str(row["value_date"])[:10],
            bool(row["is_internal_transfer"]),
        )

    def _label(self, account: str) -> str:
        if not account:
            return "an account not held"
        return "the main account" if account == self.main else f"the Space {account}"

    def _carried(self, row: Transaction) -> str:
        if self._carriers is None:
            self._carriers = feed_carriers(self.store, self.main)
            self._uids = feed_uids_by_entity(self.store, self.main)
            self._legs = legs_by_payment(self.members.get(self.main, ()))
        return carrier_state(
            self._uids.get(row.entity_id, ()), self._carriers, self._legs, self.pairs.keys()
        )

    def counter_item(self, row: Transaction) -> bool:
        """Whether another row of the opposite direction and equal size lies within
        `COUNTER_ITEM_DAYS`, among every row the family holds that is not history.

        The row's own confirmed transfer partner is never its counter-item: a
        round-up leg is always matched by the Space's row, and counting that
        would make every reversed leg look reversed-and-returned.
        """
        if self._counters is None:
            counters: dict[tuple[int, int], list[tuple[date, str]]] = defaultdict(list)
            for rows in self.members.values():
                for other in rows:
                    if not other.status.is_history:
                        key = (abs(other.amount_minor), _sign(other.amount_minor))
                        counters[key].append((other.value_date, other.entity_id))
            for found in counters.values():
                found.sort()
            self._counters = counters
        opposite = self._counters.get((abs(row.amount_minor), -_sign(row.amount_minor)), [])
        last = row.value_date + timedelta(days=COUNTER_ITEM_DAYS)
        partner = self.pairs.get(row.entity_id)
        near = bisect_left(opposite, (row.value_date - timedelta(days=COUNTER_ITEM_DAYS), ""))
        for when, entity in opposite[near:]:
            if when > last:
                break
            if entity != partner:
                return True
        return False

    def arrival_near(self, leg: Transaction) -> bool:
        """Whether the Space a round-up leg names holds a row coming in of the leg's size
        within `COUNTER_ITEM_DAYS` of it.

        Told apart from a pairing miss only by this: an arrival that is there
        and unpaired, or paired with another leg, means the round-up reached the
        Space and the pairing missed it; none means it may never have arrived.
        """
        named = str(leg.raw.get("counterPartyUid", "") or "").strip()
        window = timedelta(days=COUNTER_ITEM_DAYS)
        return any(
            row.amount_minor == -leg.amount_minor
            and not row.status.is_history
            and abs(row.value_date - leg.value_date) <= window
            for account, rows in self.members.items()
            if named and named in self.space_uids.get(account, frozenset())
            for row in rows
        )

    def fold_refusal(self, row: Transaction) -> str:
        """Why the Space fold left this row counted, or "" where it did not refuse it."""
        if self._refusals is None:
            self._refusals = self._refusals_of() if self._refusals_of is not None else {}
        return self._refusals.get(row.entity_id, "")

    def about(self, row: Transaction) -> RowAbout:
        partner = self.pairs.get(row.entity_id)
        pairing = ""
        if row.is_internal_transfer:
            pairing = "paired" if partner is not None else "unpaired"
        unpaired_leg = "roundUpOf" in row.raw and partner is None
        partner_direction, partner_day, partner_is_leg = (
            self._partner_of(partner) if partner is not None else ("", "", None)
        )
        return RowAbout(
            account=self._label(row.account_id),
            round_up_leg="roundUpOf" in row.raw,
            pairing=pairing,
            partner_account=self._label(self._account_of(partner)) if partner is not None else "",
            carries="" if "roundUpOf" in row.raw else self._carried(row),
            counter_item=(
                self.counter_item(row) if row.status is TransactionStatus.REVERSED else None
            ),
            arrival_near=self.arrival_near(row) if unpaired_leg else None,
            fold_refusal=self.fold_refusal(row),
            partner_direction=partner_direction,
            partner_day=partner_day,
            partner_is_leg=partner_is_leg,
        )


@dataclass(frozen=True)
class _Evidence:
    """What the store holds about the rows, read once."""

    members: Mapping[str, Sequence[Transaction]]
    placement: SightingPlacement
    sightings: Mapping[str, Mapping[str, str]]
    #: Folded main-account row -> the Space row its sightings were copied onto.
    folds: Mapping[str, str]
    by_entity: Mapping[str, Transaction]
    facts: _RowFacts

    def counted(self, row: Transaction) -> bool:
        return not row.status.is_history and row.status is not TransactionStatus.PENDING

    def day(self, source: str, row: Transaction) -> date:
        if not self.placement.places(source):
            return row.value_date
        return self.placement.day(source, row)

    def note(
        self,
        row: Transaction,
        *,
        why: str = "",
        figure_differs: bool = False,
        lookalike: Callable[[], Lookalike] | None = None,
    ) -> Callable[[], RowNote]:
        def build() -> RowNote:
            seen = {
                **self.sightings.get(row.entity_id, {}),
                **{
                    source: found[row.entity_id].isoformat()
                    for source, found in self.placement.days.items()
                    if row.entity_id in found
                },
            }
            dates = tuple(sorted((s, d) for s, d in seen.items() if d))
            about = self.facts.about(row)
            return RowNote(
                (*dates, ("ledger", row.value_date.isoformat())),
                "in" if row.amount_minor >= 0 else "out",
                tuple(sorted(seen)),
                row.status.value,
                why,
                row.is_internal_transfer,
                figure_differs,
                about.account,
                about.round_up_leg,
                about.pairing,
                about.partner_account,
                about.carries,
                about.counter_item,
                about.arrival_near,
                about.fold_refusal,
                about.partner_direction,
                about.partner_day,
                about.partner_is_leg,
                lookalike() if lookalike is not None else None,
                self.facts.feed.of(row.entity_id),
                self.facts.feed.time_of(row.entity_id),
                self.facts.shapes.of(row.entity_id),
            )

        return build

    def why_not_counted(self, row: Transaction) -> str:
        if row.status is TransactionStatus.VOID:
            return "void"
        if row.status is TransactionStatus.PENDING:
            return "pending"
        if row.status is TransactionStatus.REVERSED:
            return "reversed"
        if row.status is TransactionStatus.FOLDED:
            if row.entity_id in self.folds:
                return "folded as a Space copy"
            return "folded as the same money as another transaction"
        return ""


@dataclass
class _Matches:
    """An export's rows matched to the store's sightings of it."""

    #: Row-for-row, by day and figure, or paired on a day where only the figure differs.
    pairs: list[tuple[ExportRow, dict[str, object]]]
    #: Rows no sighting matches.
    unheld: list[ExportRow]
    #: Every sighting of the export, by its own day.
    sightings: _Dated
    #: The sighting each row is paired with, by the row's place in the export's own sequence.
    at: dict[int, dict[str, object]] = field(default_factory=dict)


def _match(reading: ExportReading, sighted: Sequence[dict[str, object]]) -> _Matches:
    exact: dict[tuple[str, int], list[dict[str, object]]] = defaultdict(list)
    for entry in sighted:
        exact[(str(entry["observed_date"] or ""), int(str(entry["amount_minor"])))].append(entry)
    pairs: list[tuple[ExportRow, dict[str, object]]] = []
    unmatched: list[tuple[int, ExportRow]] = []
    at: dict[int, dict[str, object]] = {}
    taken: set[str] = set()
    for index, row in enumerate(reading.rows):
        candidates = exact.get((row.day.isoformat(), row.amount_minor))
        if candidates:
            found = candidates.pop(0)
            taken.add(str(found["entity_id"]))
            pairs.append((row, found))
            at[index + 1] = found
        else:
            unmatched.append((index + 1, row))
    left: dict[str, list[dict[str, object]]] = defaultdict(list)
    for entry in sighted:
        if str(entry["entity_id"]) not in taken:
            left[str(entry["observed_date"] or "")].append(entry)
    unheld: list[ExportRow] = []
    for position, row in unmatched:
        candidates = left.get(row.day.isoformat())
        if candidates:
            found = candidates.pop(0)
            pairs.append((row, found))
            at[position] = found
        else:
            unheld.append(row)
    dated = [
        _Entry(day, 0, day, lambda: RowNote((), "in", (), ""))
        for entry in sighted
        if (day := _day(str(entry["observed_date"] or ""))) is not None
    ]
    return _Matches(pairs, unheld, _Dated(dated), at)


def _day(text: str) -> date | None:
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _direction(minor: int) -> str:
    return "in" if minor >= 0 else "out"


def _sign(minor: int) -> int:
    return 1 if minor >= 0 else -1


def _csv_view(
    evidence: _Evidence,
    source: str,
    matches: Sequence[_Matches],
    family: frozenset[str],
) -> _View:
    """The export's dating of the rows, its listed rows matched to the store's."""
    held_back: list[_Entry] = []
    figures: list[_Entry] = []
    represented: set[str] = set()
    export_rows_by_figure: dict[int, list[tuple[date, str | None]]] = defaultdict(list)
    for match in matches:
        for export_row, sighting in match.pairs:
            export_rows_by_figure[export_row.amount_minor].append(
                (export_row.day, str(sighting["entity_id"]))
            )
        for export_row in match.unheld:
            export_rows_by_figure[export_row.amount_minor].append((export_row.day, None))
    counted_by_figure: dict[int, list[tuple[date, str]]] = defaultdict(list)
    for account, rows in evidence.members.items():
        if account not in family:
            continue
        for held_row in rows:
            if evidence.counted(held_row):
                counted_by_figure[held_row.amount_minor].append(
                    (evidence.day(source, held_row), held_row.entity_id)
                )

    def export_twin(row: Transaction, day: date) -> Callable[[], Lookalike]:
        """What the export lists that is like a counted row it does not list."""

        def build() -> Lookalike:
            found = _nearest(
                export_rows_by_figure.get(row.amount_minor, ()),
                day,
                lambda candidate: _recipient_rank(
                    _recipient_agreement(row, evidence.by_entity.get(candidate[1] or ""))
                ),
            )
            if found is None:
                return Lookalike("export", False)
            there, entity = found
            away = abs((there - day).days)
            other = evidence.by_entity.get(entity) if entity is not None else None
            recipient = _recipient_agreement(row, other)
            if entity is None:
                return Lookalike("export", True, away, "nothing", recipient=recipient)
            if entity == row.entity_id:
                return Lookalike("export", True, away, "this row", recipient=recipient)
            if other is None:
                return Lookalike(
                    "export", True, away, "a row of another account", recipient=recipient
                )
            return Lookalike(
                "export", True, away, "another row", evidence.note(other)(), recipient=recipient
            )

        return build

    def store_twin(day: date, minor: int, mine: Transaction | None) -> Callable[[], Lookalike]:
        """What the store counts that is like an export row it does not count.

        `mine` is the stored row of that export row, where the store holds one, so the
        recipients of the two can be compared; an export row no stored row carries has none.
        """

        def build() -> Lookalike:
            found = _nearest(
                counted_by_figure.get(minor, ()),
                day,
                lambda candidate: _recipient_rank(
                    _recipient_agreement(mine, evidence.by_entity[candidate[1]])
                ),
            )
            if found is None:
                return Lookalike("store", False)
            there, entity = found
            other = evidence.by_entity[entity]
            return Lookalike(
                "store",
                True,
                abs((there - day).days),
                "listed" if entity in represented else "unlisted",
                evidence.note(other)(),
                recipient=_recipient_agreement(mine, other),
            )

        return build

    for match in matches:
        for export_row, sighting in match.pairs:
            entity = str(sighting["entity_id"])
            row = evidence.by_entity.get(entity)
            amount = int(str(sighting["amount_minor"]))
            status = TransactionStatus(str(sighting["status"]))
            account = str(sighting["account_id"])
            stored = _day(str(sighting["value_date"])) or export_row.day
            if row is None or account not in family:
                held_back.append(
                    _Entry(
                        export_row.day,
                        export_row.amount_minor,
                        stored,
                        _foreign_note(sighting, export_row, evidence),
                    )
                )
                continue
            stand_in = _stand_in(evidence, row)
            if not evidence.counted(stand_in):
                held_back.append(
                    _Entry(
                        export_row.day,
                        export_row.amount_minor,
                        row.value_date,
                        evidence.note(
                            row,
                            why=evidence.why_not_counted(row) or status.value,
                            figure_differs=amount != export_row.amount_minor,
                            lookalike=store_twin(export_row.day, export_row.amount_minor, row),
                        ),
                        row.entity_id,
                    )
                )
                continue
            represented.add(stand_in.entity_id)
            if stand_in.amount_minor != export_row.amount_minor:
                figures.append(
                    _Entry(
                        export_row.day,
                        export_row.amount_minor - stand_in.amount_minor,
                        stand_in.value_date,
                        evidence.note(stand_in, figure_differs=True),
                    )
                )
        held_back.extend(
            _Entry(
                row.day,
                row.amount_minor,
                row.day,
                _absent_note(source, row, store_twin(row.day, row.amount_minor, None)),
            )
            for row in match.unheld
        )
    return _view(
        evidence,
        source,
        family,
        listed=represented,
        held_back=held_back,
        figures=figures,
        twin_of=export_twin,
    )


def _stand_in(evidence: _Evidence, row: Transaction) -> Transaction:
    """The row that counts for a sighted row: itself, or the Space row it was folded onto.

    Said once, here: a row the fold left as history is represented by the counted
    row its sightings were copied onto, and by itself where there is none.
    """
    if not evidence.counted(row):
        target = evidence.by_entity.get(evidence.folds.get(row.entity_id, ""))
        if target is not None and evidence.counted(target):
            return target
    return row


def _parting(
    store: Store,
    evidence: _Evidence,
    view: _View,
    reading: ExportReading,
    match: _Matches,
    after: date | None,
    through: date,
) -> RowParting | None:
    """Where the export's own balance and the store's running sum first part in a window.

    The rule is `export_parting`'s. The family's rows are the store's side, as the
    walk's are, so a Space payment the export lists is compared with the Space's row.
    """
    family = frozenset(evidence.members)
    window = [
        (index + 1, row)
        for index, row in enumerate(reading.rows)
        if _inside(row.day, after, through)
    ]
    if not window:
        return None
    unlisted = [
        row
        for rows in evidence.members.values()
        for row in rows
        if evidence.counted(row)
        and row.entity_id not in view.represented
        and _inside(evidence.day(CSV_SOURCE, row), after, through)
    ]
    moments = (
        FeedMoments(store, family, min(row.day for _, row in window) - timedelta(days=3))
        if unlisted
        else None
    )

    def when(entity: str) -> datetime | None:
        return moments.cleared(entity) if moments is not None else None

    held: dict[int, Counterpart] = {}
    for position, _row in window:
        sighting = match.at.get(position)
        if sighting is None:
            held[position] = Counterpart(NOTHING)
            continue
        stored = evidence.by_entity.get(str(sighting["entity_id"]))
        if stored is None or str(sighting["account_id"]) not in family:
            held[position] = Counterpart(ELSEWHERE)
            continue
        stand = _stand_in(evidence, stored)
        if evidence.counted(stand):
            held[position] = Counterpart(HELD, stand.amount_minor, at=when(stand.entity_id))
        else:
            held[position] = Counterpart(
                NOT_COUNTED,
                why=evidence.why_not_counted(stored) or str(sighting["status"]),
                at=when(stored.entity_id),
            )
    return first_parting(
        window,
        held,
        [
            Surplus(evidence.day(CSV_SOURCE, row), row.amount_minor, when(row.entity_id))
            for row in unlisted
        ],
        len(reading.rows),
    )


def _nearest(
    candidates: Iterable[tuple[date, _T]],
    day: date,
    rank: Callable[[tuple[date, _T]], int] | None = None,
) -> tuple[date, _T] | None:
    """The candidate dated nearest `day` within `LOOKALIKE_DAYS`, the earlier on a tie.

    With a `rank`, a lower rank wins whatever the distance: a row whose recipient agrees
    is preferred to a nearer one whose does not (`_recipient_rank`).
    """

    def distance(candidate: tuple[date, _T]) -> tuple[int, int, date]:
        return (
            0 if rank is None else rank(candidate),
            abs((candidate[0] - day).days),
            candidate[0],
        )

    within = [candidate for candidate in candidates if distance(candidate)[1] <= LOOKALIKE_DAYS]
    return min(within, key=distance, default=None)


AGREES = "agrees"
DIFFERS = "differs"
UNKNOWN = "unknown"


def _recipient_agreement(mine: Transaction | None, other: Transaction | None) -> str:
    """Whether two stored rows name the same recipient: AGREES, DIFFERS, or UNKNOWN.

    Said once, here. The notion of agreement is the one the matcher already has for text:
    `identity.normalise_description`, which is what a row's content key hashes, so two
    spellings the matcher would call one are one here. The matcher never compares
    counterparties, only descriptions, and a description is a payment's reference as often
    as its payee, so the recipient is the counterparty. It is compared only where BOTH
    rows carry one: a row with none, and an export row no stored row carries, are UNKNOWN
    and never DIFFERS, which would claim a comparison that was not made.
    """
    if mine is None or other is None:
        return UNKNOWN
    ours = normalise_description(mine.counterparty)
    theirs = normalise_description(other.counterparty)
    if not ours or not theirs:
        return UNKNOWN
    return AGREES if ours == theirs else DIFFERS


def _recipient_rank(agreement: str) -> int:
    return {AGREES: 0, UNKNOWN: 1, DIFFERS: 2}[agreement]


def _foreign_note(
    sighting: Mapping[str, object], row: ExportRow, evidence: _Evidence
) -> Callable[[], RowNote]:
    def build() -> RowNote:
        seen = evidence.sightings.get(str(sighting["entity_id"]), {})
        stored = str(sighting["value_date"])
        return RowNote(
            ((CSV_SOURCE, row.day.isoformat()), ("ledger", stored)),
            _direction(row.amount_minor),
            (CSV_SOURCE, *sorted(set(seen) - {CSV_SOURCE})),
            str(sighting["status"]),
            "held under another account",
            bool(sighting["internal"]),
        )

    return build


def _absent_note(
    source: str, row: ExportRow, lookalike: Callable[[], Lookalike]
) -> Callable[[], RowNote]:
    def build() -> RowNote:
        return RowNote(
            ((source, row.day.isoformat()),),
            _direction(row.amount_minor),
            (source,),
            "not held",
            "not held at all",
            lookalike=lookalike(),
        )

    return build


def _sighted_twins(
    evidence: _Evidence,
    source: str,
    family: frozenset[str],
    sighted: Mapping[str, date],
) -> tuple[
    Callable[[Transaction, date], Callable[[], Lookalike]],
    Callable[[Transaction, date], Callable[[], Lookalike]],
]:
    """What a source that lists rows (a statement, a feed) lists that is like a counted row
    it does not list, and what the store counts that is like a row it lists and the store
    does not. The same two comparisons `_csv_view` makes for an export, from the sightings."""
    listed_by_figure: dict[int, list[tuple[date, str]]] = defaultdict(list)
    counted_by_figure: dict[int, list[tuple[date, str]]] = defaultdict(list)
    for account, rows in evidence.members.items():
        if account not in family:
            continue
        for row in rows:
            if row.entity_id in sighted:
                listed_by_figure[row.amount_minor].append((sighted[row.entity_id], row.entity_id))
            if evidence.counted(row):
                counted_by_figure[row.amount_minor].append(
                    (evidence.day(source, row), row.entity_id)
                )

    def listed_like(row: Transaction, day: date) -> Callable[[], Lookalike]:
        def build() -> Lookalike:
            found = _nearest(
                listed_by_figure.get(row.amount_minor, ()),
                day,
                lambda candidate: _recipient_rank(
                    _recipient_agreement(row, evidence.by_entity.get(candidate[1]))
                ),
            )
            if found is None:
                return Lookalike("export", False, source=source)
            there, entity = found
            other = evidence.by_entity.get(entity)
            recipient = _recipient_agreement(row, other)
            if other is None:
                return Lookalike(
                    "export", True, abs((there - day).days), "a row of another account",
                    source=source, recipient=recipient,
                )
            return Lookalike(
                "export", True, abs((there - day).days), "another row",
                evidence.note(other)(), source, recipient,
            )

        return build

    def counted_like(row: Transaction, day: date) -> Callable[[], Lookalike]:
        def build() -> Lookalike:
            found = _nearest(
                counted_by_figure.get(row.amount_minor, ()),
                day,
                lambda candidate: _recipient_rank(
                    _recipient_agreement(row, evidence.by_entity[candidate[1]])
                ),
            )
            if found is None:
                return Lookalike("store", False, source=source)
            there, entity = found
            other = evidence.by_entity[entity]
            return Lookalike(
                "store",
                True,
                abs((there - day).days),
                "listed" if entity in sighted else "unlisted",
                evidence.note(other)(),
                source,
                _recipient_agreement(row, other),
            )

        return build

    return listed_like, counted_like


def _view(
    evidence: _Evidence,
    source: str,
    family: frozenset[str],
    *,
    listed: set[str] | None,
    held_back: list[_Entry],
    figures: list[_Entry],
    twin_of: Callable[[Transaction, date], Callable[[], Lookalike]] | None = None,
) -> _View:
    """Build one source's view. `listed` is the rows the source is shown to list
    (an export's matched rows); None means the rows it has a dated sighting of.

    `twin_of` names, for a counted row the source does not list, what the source
    lists that is like it."""
    sighted = evidence.placement.days.get(source, {}) if evidence.placement.places(source) else {}
    # A source that lists rows says nothing of the days before it began to: a statement
    # covers its own period, and a row dated earlier is outside it and not one it omits.
    begins = min(sighted.values()) if listed is None and sighted else None
    held_twin: Callable[[Transaction, date], Callable[[], Lookalike]] | None = None
    if listed is None and sighted:
        twin_of, held_twin = _sighted_twins(evidence, source, family, sighted)
    counted: list[_Entry] = []
    unlisted: list[_Entry] = []
    by_source: list[_Entry] = []
    by_stored: list[_Entry] = []
    extra: list[_Entry] = []
    by_feed_status: dict[str, list[_Entry]] = defaultdict(list)
    unlisted_by_feed_status: dict[str, list[_Entry]] = defaultdict(list)
    by_no_row_status: list[_Entry] = []
    for account, rows in evidence.members.items():
        for row in rows:
            if account not in family:
                continue
            if evidence.counted(row):
                day = evidence.day(source, row)
                counted.append(
                    _Entry(day, row.amount_minor, row.value_date, evidence.note(row), row.entity_id)
                )
                is_listed = (
                    row.entity_id in listed if listed is not None else row.entity_id in sighted
                )
                feed_status = evidence.facts.feed.of(row.entity_id)
                if feed_status and makes_no_row(feed_status):
                    by_no_row_status.append(
                        _Entry(
                            day, row.amount_minor, row.value_date, evidence.note(row), row.entity_id
                        )
                    )
                if feed_status and feed_status != ORDINARY_FEED_STATUS:
                    by_feed_status[feed_status].append(
                        _Entry(
                            day, row.amount_minor, row.value_date, evidence.note(row), row.entity_id
                        )
                    )
                if not is_listed and not (begins is not None and day < begins):
                    entry = _Entry(
                        day,
                        row.amount_minor,
                        row.value_date,
                        evidence.note(
                            row,
                            lookalike=twin_of(row, day) if twin_of is not None else None,
                        ),
                        row.entity_id,
                    )
                    unlisted.append(entry)
                    if feed_status and feed_status != ORDINARY_FEED_STATUS:
                        unlisted_by_feed_status[feed_status].append(entry)
                if day != row.value_date:
                    by_source.append(
                        _Entry(day, row.amount_minor, row.value_date, evidence.note(row))
                    )
                    by_stored.append(
                        _Entry(row.value_date, row.amount_minor, day, evidence.note(row))
                    )
            elif listed is None and row.entity_id in sighted:
                represented = evidence.folds.get(row.entity_id)
                target = evidence.by_entity.get(represented or "")
                if target is not None and evidence.counted(target):
                    continue
                extra.append(
                    _Entry(
                        evidence.day(source, row),
                        row.amount_minor,
                        row.value_date,
                        evidence.note(
                            row,
                            why=evidence.why_not_counted(row),
                            lookalike=(
                                held_twin(row, evidence.day(source, row))
                                if held_twin is not None
                                else None
                            ),
                        ),
                        row.entity_id,
                    )
                )
    return _View(
        _Dated(counted),
        _Dated(unlisted),
        _Dated([*held_back, *extra]),
        _Dated(figures),
        _Dated(by_source),
        _Dated(by_stored),
        frozenset(listed or ()),
        {status: _Dated(entries) for status, entries in by_feed_status.items()},
        {status: _Dated(entries) for status, entries in unlisted_by_feed_status.items()},
        _Dated(by_no_row_status),
    )


def _explain_one(
    *,
    view: _View,
    day: date,
    after: date | None,
    delta: int,
    source: str,
    previous_source: str,
    unheld: bool,
    matches: Sequence[_Matches],
    opening_balance: int | None,
    index: int = -1,
    undone: tuple[date | None, date] | None = None,
    search: Callable[[Sequence[str], date | None, date], tuple[SourceSearch, ...]] | None = None,
    nearby: Callable[[Sequence[str], date | None, date], NoRowItems] | None = None,
) -> ChangeExplanation:
    """Which tests hold for one change.

    `undone` is the window (after, day] of the later change that undoes this one,
    when this is the first change of a timing pair.

    `search` asks every source what it says of the rows the change is explained by,
    where it is explained by a single row or by a sum of them.

    `nearby` lists the feed items in the window that made no row, each compared with
    those same rows; it is asked for every change, since an item is context whether or
    not a test holds.
    """
    listed = view.held_back.within(after, day)
    unlisted = view.unlisted.within(after, day)
    figures = view.figures.within(after, day)
    counted = view.counted.within(after, day)
    held_back_sum = sum(entry.minor for entry in listed)
    unlisted_sum = sum(entry.minor for entry in unlisted)
    figure_sum = sum(entry.minor for entry in figures)
    holds: list[str] = []
    one_row: RowNote | None = None
    negated = False
    straddling: list[_Entry] = []
    feed_status_rows: list[StatusRows] = []
    no_row_status: list[_Entry] = []
    no_row_status_equals = ""
    sides: list[_Entry] = []
    sides_negated = False
    export_rows: int | None = None
    store_sightings: int | None = None
    chosen: _Entry | None = None
    shape: list[str] = []
    if delta == 0:
        holds.append(DISAGREEMENT)
    else:
        if listed and held_back_sum == delta:
            holds.append(LISTED_NOT_COUNTED)
        if unlisted and -unlisted_sum == delta:
            holds.append(COUNTED_NOT_LISTED)
        if figures and figure_sum == delta:
            holds.append(DIFFERENT_FIGURE)
        together = sum(1 for rows in (listed, unlisted, figures) if rows)
        if (
            together >= 2
            and not {LISTED_NOT_COUNTED, COUNTED_NOT_LISTED, DIFFERENT_FIGURE} & set(holds)
            and delta == held_back_sum - unlisted_sum + figure_sum
        ):
            holds.append(COMBINED)
        single = next((e for e in counted if e.minor == delta), None)
        flipped = next((e for e in counted if e.minor == -delta), None)
        if single is not None or flipped is not None:
            holds.append(ONE_ROW)
            chosen = single if single is not None else flipped
            negated = single is None
            one_row = chosen.note() if chosen is not None else None
        for status in sorted(view.by_feed_status):
            ofstatus = view.by_feed_status[status].within(after, day)
            if not ofstatus:
                continue
            status_sum = sum(entry.minor for entry in ofstatus)
            equals = ""
            if status_sum and delta in (status_sum, -status_sum):
                equals = "equals" if delta == status_sum else "equals minus"
            # Leaving the rows out of the count moves the difference by their sum.
            left_over = delta + status_sum
            still = view.unlisted_by_feed_status.get(status)
            still_unlisted = still.within(after, day) if still is not None else []
            rest = len(unlisted) - len(still_unlisted)
            rest_sum = unlisted_sum - sum(entry.minor for entry in still_unlisted)
            left = ""
            if left_over == 0:
                left = "nil"
            elif rest and -rest_sum == left_over:
                left = "sum"
            feed_status_rows.append(StatusRows(status, _rowset(ofstatus), equals, left))
        if any(found.equals for found in feed_status_rows):
            holds.append(FEED_STATUS_ROWS)
        if any(found.left for found in feed_status_rows):
            holds.append(FEED_STATUS_LEFT_OUT)
        no_row_status = view.by_no_row_status.within(after, day)
        no_row_sum = sum(entry.minor for entry in no_row_status)
        if no_row_sum and delta in (no_row_sum, -no_row_sum):
            no_row_status_equals = "equals" if delta == no_row_sum else "equals minus"
            holds.append(NO_ROW_STATUS_ROWS)
        straddling = [
            e for e in view.by_source.within(after, day) if not _inside(e.other, after, day)
        ] + [e for e in view.by_stored.within(after, day) if not _inside(e.other, after, day)]
        crossing = view.by_source.total(after, day) - view.by_stored.total(after, day)
        if crossing and delta in (crossing, -crossing):
            holds.append(STRADDLING)
        if undone is not None:
            later_after, later_day = undone
            sides = [
                e
                for e in view.by_source.within(after, day)
                if _inside(e.other, later_after, later_day)
            ] + [
                e
                for e in view.by_source.within(later_after, later_day)
                if _inside(e.other, after, day)
            ]
            across = sum(e.minor for e in sides)
            if sides and delta in (across, -across):
                holds.append(TIMING_PAIR)
                sides_negated = delta != across
        if unheld:
            holds.append(UNHELD_SPACE)
        if matches:
            export_rows = sum(
                1
                for m in matches
                for row, _ in m.pairs
                if _inside(row.day, after, day)
            ) + sum(1 for m in matches for row in m.unheld if _inside(row.day, after, day))
            store_sightings = sum(m.sightings.count(after, day) for m in matches)
            if export_rows != store_sightings:
                holds.append(ROW_COUNTS)
        residual = delta - (held_back_sum - unlisted_sum + figure_sum)
        if residual and residual == opening_balance:
            holds.append(EXPORT_OPENING)
        if not holds:
            holds.append(NONE)
        # The rows that explain the change, which every source is then asked about: the
        # single row that equals it, else the rows of whichever sum accounts for it.
        if ONE_ROW in holds and chosen is not None and chosen.entity:
            shape = [chosen.entity]
        else:
            shape = [
                *(e.entity for e in listed if {LISTED_NOT_COUNTED, COMBINED} & set(holds)),
                *(e.entity for e in unlisted if {COUNTED_NOT_LISTED, COMBINED} & set(holds)),
            ]
    shape = [entity for entity in shape if entity]
    everything = view.counted
    return ChangeExplanation(
        day=day,
        after=after,
        source=source,
        previous_source=previous_source,
        holds=tuple(holds),
        listed_not_counted=_rowset(listed),
        counted_not_listed=_rowset(unlisted),
        different_figure=_rowset(figures),
        one_row=one_row,
        one_row_negated=negated,
        feed_status_rows=tuple(feed_status_rows),
        no_row_status_rows=_rowset(no_row_status) if no_row_status_equals else RowSet(),
        no_row_status_equals=no_row_status_equals,
        no_rows=nearby(shape, after, day) if nearby is not None else NoRowItems(),
        straddling=_rowset(straddling),
        index=index,
        undone_on=None if undone is None else undone[1],
        sides=_rowset(sides),
        sides_negated=sides_negated,
        export_rows=export_rows,
        store_sightings=store_sightings,
        rows_before=0 if after is None else everything.count(None, after),
        rows_inside=len(counted),
        rows_after=len(everything) - everything.count(None, day),
        searched=search(shape, after, day) if search is not None and shape else (),
    )


class _SourceSearch:
    """What each source says of some rows in a window, from the sightings read once.

    Said once, here: a source "lists" a row in a window where it sighted the row on a day
    inside it, by its own dating, and a source "covers" the window where its sightings of
    the family reach into it at all.
    """

    def __init__(self, sightings: Mapping[str, Mapping[str, str]]) -> None:
        self._sightings = sightings
        self._spans: dict[str, tuple[date, date]] | None = None

    def _reach(self) -> dict[str, tuple[date, date]]:
        if self._spans is None:
            spans: dict[str, tuple[date, date]] = {}
            for by_source in self._sightings.values():
                for source, text in by_source.items():
                    seen = _day(text)
                    if seen is None:
                        continue
                    low, high = spans.get(source, (seen, seen))
                    spans[source] = (min(low, seen), max(high, seen))
            self._spans = spans
        return self._spans

    def __call__(
        self, entities: Sequence[str], after: date | None, through: date
    ) -> tuple[SourceSearch, ...]:
        found: list[SourceSearch] = []
        for source, (low, high) in sorted(self._reach().items()):
            days = [_day(self._sightings.get(entity, {}).get(source, "")) for entity in entities]
            inside = sum(1 for seen in days if seen is not None and _inside(seen, after, through))
            sighted = sum(1 for seen in days if seen is not None)
            covers = low <= through and (after is None or high > after)
            found.append(SourceSearch(source, inside, len(entities), sighted - inside, covers))
        return tuple(found)


@dataclass(frozen=True)
class _Anchor:
    """A row that explains a change, as far as comparing a feed item with it needs."""

    entity: str
    direction: str
    minor: int
    recipient: str
    at: datetime | None


class _NoRowSearch:
    """The feed items that made no row, placed in a change's window and compared with its rows.

    An item belongs to a window by the UTC day it states, which is the day the provider
    dates a row by (`feed_statuses`), so the window is the one the rows are placed in.
    Each is compared with the row of the change it sits nearest: a row of the same
    recipient first, then the nearest in time, the id breaking a tie so the answer never
    depends on the order rows were read in. Said once, here.
    """

    def __init__(self, evidence: _Evidence) -> None:
        self._evidence = evidence
        placed = [(item.at.date(), item) for item in evidence.facts.feed.no_row_items() if item.at]
        self._days = [day for day, _ in placed]
        self._items = [item for _, item in placed]

    def _anchor(self, entity: str) -> _Anchor | None:
        row = self._evidence.by_entity.get(entity)
        if row is None:
            return None
        item = self._evidence.facts.feed.item_of(entity)
        recipient = (item.recipient if item is not None else "") or normalise_description(
            row.counterparty
        )
        return _Anchor(
            entity,
            "in" if row.amount_minor >= 0 else "out",
            abs(row.amount_minor),
            recipient,
            item.at if item is not None else None,
        )

    @staticmethod
    def _agreement(item: FeedItem, anchor: _Anchor) -> str:
        if not item.recipient or not anchor.recipient:
            return UNKNOWN
        return AGREES if item.recipient == anchor.recipient else DIFFERS

    def _noted(self, item: FeedItem, anchors: Sequence[_Anchor]) -> NoRowItem:
        assert item.at is not None  # placed items state a time; see __init__
        if not anchors:
            return NoRowItem(item.status, item.direction, item.at)

        def seconds(anchor: _Anchor) -> int | None:
            if anchor.at is None or item.at is None:
                return None
            return round((item.at - anchor.at).total_seconds())

        def rank(anchor: _Anchor) -> tuple[int, int, str]:
            gap = seconds(anchor)
            return (
                _recipient_rank(self._agreement(item, anchor)),
                abs(gap) if gap is not None else 1 << 62,
                anchor.entity,
            )

        near = min(anchors, key=rank)
        return NoRowItem(
            item.status,
            item.direction,
            item.at,
            True,
            near.direction,
            near.at,
            item.minor == near.minor,
            self._agreement(item, near),
            seconds(near),
        )

    def __call__(self, entities: Sequence[str], after: date | None, through: date) -> NoRowItems:
        low = 0 if after is None else bisect_right(self._days, after)
        high = bisect_right(self._days, through)
        anchors = [found for found in map(self._anchor, entities) if found is not None]
        items = self._items[low:high]
        named = tuple(self._noted(item, anchors) for item in items[:NAMED_ROWS])
        return NoRowItems(len(items), named, len(items) - len(named))


def explain_walk(
    store: Store,
    main: str,
    walk: FamilyWalk,
    members: Mapping[str, Sequence[Transaction]],
    placement: SightingPlacement,
    space_uids: Mapping[str, frozenset[str]] | None = None,
    selection: Selection | None = None,
    fold_refusals: Callable[[], Mapping[str, str]] | None = None,
) -> WalkExplanation:
    """Explain the changes `selection` names, and describe the exports.

    `space_uids` is each Space account's provider ids, which tie a round-up leg's
    named Space to the account whose rows are searched for its arrival.

    `fold_refusals` is asked at most once, and only when a row is named: each
    main-account row the Space fold left counted -> why, in a sentence.

    Without a `selection` the walk's changes are explained in order, none paired,
    up to `EXPLAINED_CHANGES`; the ledger always passes one
    (`fault_structure.select_explained`).

    The family's sightings are read once, each export is read from its
    per-process memo, and each source's dating is built once and bisected per
    change, so the cost does not grow with the number of changes beyond the
    bound.
    """
    all_changes = walk.changes
    if selection is None:
        selection = Selection(
            range(min(len(all_changes), EXPLAINED_CHANGES)),
            omitted=max(0, len(all_changes) - EXPLAINED_CHANGES),
        )
    if not selection.explain:
        return WalkExplanation(omitted=selection.omitted, bound=selection.bound)
    exports = held_exports(store, main)
    matched = {
        digest: _match(reading, store.artefact_sightings([digest])) for digest, reading in exports
    }
    facts = _facts(exports, matched) if exports else None
    family = frozenset(members)
    by_entity = {row.entity_id: row for rows in members.values() for row in rows}
    folds = store.space_fold_map()
    evidence = _Evidence(
        members,
        placement,
        store.sighting_sources(family),
        folds,
        by_entity,
        _RowFacts(store, main, members, by_entity, space_uids or {}, fold_refusals),
    )
    searcher = _SourceSearch(evidence.sightings)
    no_row_search = _NoRowSearch(evidence)
    anchor_digests = {
        (day, balance): digest
        for digest, reading in exports
        for day, balance in reading.anchors
    }
    views: dict[str, _View] = {}
    explained: list[ChangeExplanation] = []
    opened = walk.opened
    # A walk with no evidence of an opening is an account's own anchors (`own_walk`), where
    # the balance that defined the opening is the start of the first window; a whole-account
    # walk with none has no start, as it always had.
    starts = (
        walk.readings[0].day
        if walk.evidence is None and walk.readings and walk.readings[0].defines_opening
        else None
    )

    def window(change: FaultChange) -> tuple[date | None, int, bool]:
        """(the day the same source last stated a balance, the change's size, whether it did)."""
        reading = walk.readings[change.index]
        size = reading.difference_minor or 0
        previous = next(
            (
                walk.readings[i]
                for i in range(change.index - 1, -1, -1)
                if walk.readings[i].sources[0] == change.source
                and walk.readings[i].difference_minor is not None
            ),
            None,
        )
        if previous is not None:
            return previous.day, size - (previous.difference_minor or 0), True
        return (opened.day if opened is not None else starts), size, False

    for position in selection.explain:
        change = all_changes[position]
        reading = walk.readings[change.index]
        source = change.source
        if source not in views:
            if source == CSV_SOURCE:
                views[source] = _csv_view(evidence, source, list(matched.values()), family)
            else:
                views[source] = _view(
                    evidence, source, family, listed=None, held_back=[], figures=[]
                )
        after, delta, has_previous = window(change)
        later = selection.pairs.get(position)
        undone = None
        if later is not None:
            later_change = all_changes[later]
            undone = (window(later_change)[0], later_change.day)
        follows = walk.readings[change.index - 1].sources[0] if change.index else ""
        digest = anchor_digests.get((reading.day, reading.balance_minor), "")
        own = [matched[digest]] if source == CSV_SOURCE and digest in matched else []
        opening_balance = None
        if source == CSV_SOURCE and digest and not has_previous:
            reading_of = dict(exports)[digest]
            opening_balance = reading_of.rows[0].before_minor if reading_of.rows else None
        found = _explain_one(
            view=views[source],
            day=change.day,
            after=after,
            delta=delta,
            source=source,
            previous_source=follows if follows and follows != source else "",
            unheld=change.unheld,
            matches=own,
            opening_balance=opening_balance,
            index=change.index,
            undone=undone,
            search=searcher,
            nearby=no_row_search,
        )
        if own and delta != 0:
            found = replace(
                found,
                parting=_parting(
                    store, evidence, views[source], dict(exports)[digest], own[0], after, change.day
                ),
            )
        explained.append(found)
    return WalkExplanation(
        tuple(explained),
        facts,
        _reversed_facts(evidence, matched.values()),
        _feed_status_facts(evidence, matched.values()),
        selection.omitted,
        selection.bound,
    )


def _reversed_facts(evidence: _Evidence, matches: Iterable[_Matches]) -> ReversedFacts:
    """The whole account's reversed rows, counted in one pass."""
    listed = {str(sighting["entity_id"]) for match in matches for _, sighting in match.pairs}
    rows = [
        row
        for rows in evidence.members.values()
        for row in rows
        if row.status is TransactionStatus.REVERSED
    ]
    return ReversedFacts(
        held=len(rows),
        listed=sum(1 for row in rows if row.entity_id in listed),
        counter_item=sum(1 for row in rows if evidence.facts.counter_item(row)),
    )


def _feed_status_facts(evidence: _Evidence, matches: Iterable[_Matches]) -> FeedStatusFacts:
    """What the feed says the whole account's counted rows are, and the items it says yield none."""
    listed = {str(sighting["entity_id"]) for match in matches for _, sighting in match.pairs}
    by_status: dict[str, list[Transaction]] = defaultdict(list)
    for rows in evidence.members.values():
        for row in rows:
            status = evidence.facts.feed.of(row.entity_id)
            if status and evidence.counted(row):
                by_status[status].append(row)
    return FeedStatusFacts(
        tuple(
            StatusCount(
                status,
                len(rows),
                sum(1 for row in rows if row.entity_id in listed),
                sum(1 for row in rows if evidence.facts.counter_item(row)),
            )
            for status, rows in sorted(by_status.items())
        ),
        tuple(evidence.facts.feed.unmapped().items()),
        tuple(evidence.facts.feed.dropped().items()),
    )


def _facts(
    exports: Sequence[tuple[str, ExportReading]], matched: Mapping[str, _Matches]
) -> ExportFacts:
    unsighted = sum(len(matched[digest].unheld) for digest, _ in exports)
    return ExportFacts(
        exports=len(exports),
        rows=sum(len(reading.rows) for _, reading in exports),
        out_of_order=sum(reading.out_of_order for _, reading in exports),
        uncut_days=sum(reading.uncut_days for _, reading in exports),
        unsighted=unsighted,
    )


__all__ = [
    "COMBINED",
    "COUNTED_NOT_LISTED",
    "DIFFERENT_FIGURE",
    "DISAGREEMENT",
    "EXPLAINED_CHANGES",
    "EXPORT_OPENING",
    "FEED_STATUS_LEFT_OUT",
    "FEED_STATUS_ROWS",
    "LISTED_NOT_COUNTED",
    "LOOKALIKE_DAYS",
    "NAMED_ROWS",
    "NONE",
    "NO_ROW_STATUS_ROWS",
    "ONE_ROW",
    "ROW_COUNTS",
    "STRADDLING",
    "TIMING_PAIR",
    "UNHELD_SPACE",
    "ChangeExplanation",
    "ExportFacts",
    "FeedStatusFacts",
    "Lookalike",
    "NoRowItem",
    "NoRowItems",
    "ReversedFacts",
    "RowNote",
    "RowSet",
    "Selection",
    "StatusCount",
    "StatusRows",
    "WalkExplanation",
    "explain_walk",
]
