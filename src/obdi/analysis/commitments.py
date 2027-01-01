"""Confirming a recurring series as a commitment, and finding it again on a later read.

The detector (`recurring`) measures and keeps nothing; a commitment (`ingest.commitment_records`)
is the owner's word that a series is a recurring payment, with the terms it ran on. This module
is the join between them and holds the presses that make it.

A COMMITMENT FINDS ITS SERIES by who is paid and where the money leaves: the entity the payee was
gathered under, or the name the detector called the payee by when it was confirmed, whichever the
series carries now (`Series.party_entity`, `Series.name_keys`); and the account, direction,
currency, and cadence of its current window. Gathering the name into an entity afterwards
therefore changes nothing, and neither does a name that stops being printed. Two commitments to
one payee (two products) are told apart by amount: each series goes to the commitment whose
current amount is nearest its own, nearest pair first, and a commitment takes one series at most.

PAID IN TEN. Whether a payment that stopped after ten was cancelled or is between two years of
instalments (`instalments`) can be the owner's to say before the payments show it. Their word is a
commitment on `TEN_MONTHLY` terms, and `declared_terms` reads its series by it, once, where the
findings are made, so that no page calls stopped what the owner said is resting.

A PRESS NAMES ITS SERIES BY `series_refs`, which is made from what the masked page already shows
(the account, the cadence and day, the first sighting) and never from the payee or an amount, so
that a masked page can carry the press without carrying a thing to be unmasked. A press arriving
for a series that has since changed shape is refused rather than applied to the wrong one.
"""

from __future__ import annotations

import calendar
import hashlib
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from ..core.money import AmountParseError, parse_amount
from ..ingest.commitment_records import (
    COMMITMENT_KINDS,
    Commitment,
    CommitmentRefused,
    Dismissal,
    Window,
    WindowTerms,
)
from ..ingest.store import Store
from .instalments import is_free
from .recurring import (
    CADENCES,
    CHANGE_PERCENT,
    DAY_CADENCES,
    MONTHLY,
    TEN_MONTHLY,
    Mover,
    Series,
    fitted_as,
    on_plan,
    tolerance_days,
)

#: How a Confirm press settles the open question of a stopped series: it was a commitment that
#: ended at its last occurrence, one that has gone missing and is still expected, or a yearly bill
#: paid in ten that is between two years (offered where `Series.may_rest_until` holds a day).
CONFIRM = "confirm"
ENDED = "ended"
MISSING = "missing"
IN_TEN = "in-ten"
HOWS = (CONFIRM, ENDED, MISSING, IN_TEN)


#: The presses the Recurring page makes, said once here and by name everywhere else.
ACT_CONFIRM = "confirm"
ACT_PRICE = "price"
ACT_DISMISS = "dismiss"
ACT_RESTORE = "restore"
#: These name a commitment and not a series, which a commitment may have none of.
ACT_EDIT = "edit"
ACT_END = "end"
ACT_UNDO = "undo"
ACT_REMOVE = "remove"


@dataclass(frozen=True)
class PriceOffer:
    """A new window the series' newest payments ask for: the amount they are at, from the first
    day of the run of payments at it. `rhythm` is the cadence they are at where the window is on
    another, "" where only the price moved."""

    amount_minor: int
    from_day: date
    rhythm: str = ""


@dataclass(frozen=True)
class Confirmation:
    """The commitment a series belongs to, its current window, and the new price to offer."""

    commitment: Commitment
    window: Window | None
    offer: PriceOffer | None = None


def _structure(series: Series) -> str:
    """What identifies a series on the masked page: nothing of the payee and nothing of the amount.

    The amount is left out because a hash that held it could be run against every plausible amount
    by anyone who has the page, which would unmask it; the first sighting is shown by the page
    already ("over 14 months", "last 2026-07-03")."""
    return "|".join(
        (
            series.account,
            series.direction,
            series.currency,
            series.cadence,
            str(series.usual_day),
            str(series.usual_month),
            str(series.weekday),
            series.kind,
            series.first_seen.isoformat(),
        )
    )


def series_refs(found: Sequence[Series]) -> list[str]:
    """An opaque reference for each series, in step with `found`, that a press can carry.

    Series with the same structure (two prices to one payee that began the same day) are told
    apart by their order of amount, which reveals the order and not the amounts."""
    groups: dict[str, list[int]] = defaultdict(list)
    for index, series in enumerate(found):
        groups[_structure(series)].append(index)
    refs = [""] * len(found)
    for structure, members in groups.items():
        digest = hashlib.sha256(structure.encode("utf-8")).hexdigest()[:16]
        ordered = sorted(members, key=lambda i: (found[i].usual_minor, found[i].shape, i))
        for ordinal, index in enumerate(ordered):
            refs[index] = f"{digest}.{ordinal}"
    return refs


def series_index(found: Sequence[Series], ref: str) -> int:
    """The position in `found` of the series a press named, or a refusal in the words the page
    shows."""
    for index, mine in enumerate(series_refs(found)):
        if mine == ref:
            return index
    raise CommitmentRefused(
        "That payment is not in the list any more, or has changed since the page was drawn. "
        "Reload the page and press again."
    )


def same_payee(entity_id: int | None, name_key: str, series: Series) -> bool:
    """Whether a series is paid to the payee a commitment (or a dismissal) was made about."""
    if entity_id is not None and series.party_entity == entity_id:
        return True
    return bool(name_key) and name_key in series.name_keys


def _distance(series: Series, window: Window) -> float:
    """How far the series' amount is from the window's, as a fraction of the window's: the nearer
    of its usual amount and its latest (a price rise leaves the usual behind for a while)."""
    nearest = min(
        abs(series.usual_minor - window.amount_minor),
        abs(series.latest_minor - window.amount_minor),
    )
    return nearest / window.amount_minor


def match_series(
    found: Sequence[Series], commitments: Sequence[Commitment]
) -> list[Confirmation | None]:
    """The commitment each series belongs to, in step with `found`; None for one that is none.

    A pair is a candidate when the commitment's current window is in the series' currency and
    cadence, it leaves the same account in the same direction, and the payee is the same
    (`same_payee`). The nearest pairs by amount are taken first, so that the series and the
    commitment of two products to one payee meet their own match, and each side is taken once.
    A series whose rhythm changed (`Series.before`) also belongs to the commitment still open on
    what it was before, and is offered to it as new terms (`price_offer`), but only where no
    commitment is on what it is now: recorded on the old one, that would make two of one thing.
    A commitment held as monthly whose payments have shown a plan of ten is offered it likewise;
    one held as a plan owns its series while that is still found as monthly.
    """
    candidates: list[tuple[bool, float, int, int]] = []
    for si, series in enumerate(found):
        for ci, commitment in enumerate(commitments):
            window = commitment.current
            if (
                window is None
                or commitment.account != series.account
                or commitment.direction != series.direction
                or window.currency != series.currency
                or not same_payee(commitment.entity_id, commitment.name_key, series)
            ):
                continue
            if window.cadence in (series.cadence, TEN_MONTHLY) and _one_rhythm(window, series):
                candidates.append((False, _distance(series, window), si, ci))
            elif _one_rhythm(window, series):
                candidates.append((True, _distance(series, window), si, ci))
            elif _was_on(series, window):
                candidates.append((True, _distance_before(series, window), si, ci))
    candidates.sort()
    matched: list[Confirmation | None] = [None] * len(found)
    used: set[int] = set()
    for _was, _nearness, si, ci in candidates:
        if matched[si] is None and ci not in used:
            commitment = commitments[ci]
            matched[si] = Confirmation(
                commitment, commitment.current, price_offer(found[si], commitment)
            )
            used.add(ci)
    return matched


def _one_rhythm(terms: Window | Dismissal, series: Series) -> bool:
    return fitted_as(terms.cadence) == fitted_as(series.cadence)


def declared_terms(found: Sequence[Series], commitments: Sequence[Commitment]) -> list[Series]:
    """`found`, with each monthly series the owner said is a yearly bill paid in ten read as one."""
    read = []
    for series, match in zip(found, match_series(found, commitments), strict=True):
        window = match.window if match else None
        said = window is not None and window.cadence == TEN_MONTHLY and window.to_day is None
        if window is not None and said and series.cadence == MONTHLY:
            read.append(on_plan(series, window.usual_month, declared=True))
        else:
            read.append(series)
    return read


def payments_of(commitment: Commitment, movers: Sequence[Mover]) -> list[Mover]:
    """Every payment to the commitment's payee from its account, whatever the amount or day."""
    sign = -1 if commitment.direction == "out" else 1
    return [
        m
        for m in movers
        if m.account == commitment.account
        and m.amount_minor * sign > 0
        and (
            (commitment.entity_id is not None and m.party == commitment.entity_id)
            or (bool(commitment.name_key) and m.name == commitment.name_key)
        )
    ]


def match_earlier(
    found: Sequence[Series], commitments: Sequence[Commitment]
) -> list[Commitment | None]:
    """The commitment each series was on earlier terms of, in step with `found`: the payee,
    account, direction, and currency agree, and a window from before the commitment changed its
    cadence ran on the series' own, at its amount unless that varies every time.

    A payment moved from monthly to yearly leaves its monthly series behind. `match_series` reads
    the current terms alone, so without this the old series would be asked about again, and
    confirming it would make a second commitment of one thing. A window of the CURRENT cadence is
    not read: a series that did not match it is some other product of the same payee."""

    def was(series: Series, commitment: Commitment) -> bool:
        current = commitment.current
        return (
            current is not None
            and not _one_rhythm(current, series)
            and commitment.account == series.account
            and commitment.direction == series.direction
            and same_payee(commitment.entity_id, commitment.name_key, series)
            and any(
                _one_rhythm(window, series)
                and window.currency == series.currency
                and (
                    not series.amount_repeats
                    or _distance(series, window) * 100 <= CHANGE_PERCENT
                )
                for window in commitment.windows
            )
        )

    return [next((c for c in commitments if was(series, c)), None) for series in found]


def match_dismissals(
    found: Sequence[Series], dismissals: Sequence[Dismissal]
) -> list[Dismissal | None]:
    """The dismissal each series falls under, in step with `found`; None for one that is none.

    A dismissal covers every series of the same payee (`same_payee`), account, direction, and
    cadence, whatever the amount: it answers "is this payee's rhythm a commitment", and two prices
    to one payee on one rhythm are not separately asked about."""
    return [
        next(
            (
                d
                for d in dismissals
                if d.account == series.account
                and d.direction == series.direction
                and _one_rhythm(d, series)
                and same_payee(d.entity_id, d.name_key, series)
            ),
            None,
        )
        for series in found
    ]


def _was_on(series: Series, window: Window) -> bool:
    """Whether `window`, still open, is of the terms the series was on before its rhythm changed.
    One the owner closed is over by their word, so what is paid now is asked about afresh."""
    return (
        window.to_day is None
        and window.from_day < series.first_seen
        and any(terms.cadence == window.cadence for terms in series.before)
    )


def _distance_before(series: Series, window: Window) -> float:
    """`_distance`, of the series' earlier terms on the window's cadence."""
    return min(
        abs(terms.usual_minor - window.amount_minor) / window.amount_minor
        for terms in series.before
        if terms.cadence == window.cadence
    )


@dataclass(frozen=True)
class Tally:
    """How the series found have been answered. The measured precision of the detector is
    `dismissed` over `found`: the share the owner said are not commitments at all."""

    found: int
    confirmed: int
    dismissed: int

    @property
    def to_look_at(self) -> int:
        """Series not yet answered either way."""
        return self.found - self.confirmed - self.dismissed

    @property
    def answered(self) -> bool:
        """Whether any series has been answered, which is when the page says so."""
        return bool(self.confirmed or self.dismissed)


def tally_of(
    confirmations: Sequence[Confirmation | Commitment | None],
    dismissals: Sequence[Dismissal | None],
) -> Tally:
    """Count the series by answer: `confirmations` holds what each was confirmed as, on its
    current terms or earlier ones. A confirmed series is counted as confirmed even where a
    dismissal also covers it (the later answer is the commitment: a dismissal is only ever
    made on a series not yet confirmed)."""
    confirmed = sum(c is not None for c in confirmations)
    dismissed = sum(
        d is not None and c is None for c, d in zip(confirmations, dismissals, strict=True)
    )
    return Tally(len(confirmations), confirmed, dismissed)


def price_offer(series: Series, commitment: Commitment) -> PriceOffer | None:
    """The new window to offer where the series' newest payments are at a price the open window
    does not hold, or None.

    The detector's `changed` is not what is asked: it compares the latest amount with the
    series' USUAL amount, which becomes the new price itself once enough months have passed, so
    it stops saying so while the window still holds the old one. The window is what a price is
    compared with, by the detector's own tolerance (`CHANGE_PERCENT`).

    Nothing is offered for a window already closed (the commitment ended), a series that varies
    every time (`steady` is false, so there is no price to move to), a stopped series (its last
    payment is old news), or a run of newest payments that began no later than the window did
    (the window was written after them, and is the owner's).

    A window on the rhythm the series was on before is offered the one it is on now, from its
    first payment on it, whatever the amounts are. A plan of ten (`_plan_offer`) is asked by year.
    """
    window = commitment.current
    if window is None or window.to_day is not None or series.stopped:
        return None
    if series.cadence == TEN_MONTHLY and _one_rhythm(window, series):
        return _plan_offer(series, window)
    if window.cadence != series.cadence:
        return PriceOffer(series.usual_minor, series.first_seen, series.cadence)
    if not series.steady:
        return None
    if abs(series.latest_minor - window.amount_minor) * 100 <= CHANGE_PERCENT * window.amount_minor:
        return None
    if series.latest_from is None or series.latest_from <= window.from_day:
        return None
    return PriceOffer(series.latest_minor, series.latest_from)


def _plan_offer(series: Series, window: Window) -> PriceOffer | None:
    """The terms to offer a commitment whose series is a yearly bill paid in ten: the plan itself
    where the window is monthly, else this year's price. Either runs from the first payment of the
    plan's year, or the first after the window began where that is later.

    A new price waits for the year's second payment, because the first instalment takes up the
    remainder of dividing the bill by ten and is often an amount of its own."""
    first = series.latest_from
    if first is None:
        return None
    since = [d for d in series.seen_days if d >= first]
    start = next((d for d in since if d > window.from_day), None)
    if start is None:
        return None
    if window.cadence != series.cadence:
        return PriceOffer(series.usual_minor, start, TEN_MONTHLY)
    off = abs(series.usual_minor - window.amount_minor) * 100
    if not series.steady or len(since) < 2 or off <= CHANGE_PERCENT * window.amount_minor:
        return None
    return PriceOffer(series.usual_minor, start)


def terms_of(series: Series, basis: str) -> WindowTerms:
    """The terms a series' history gives a window: its usual amount, cadence, and usual day (the
    weekday for a cadence counted in days), and the tolerance the fit allowed."""
    return WindowTerms(
        amount_minor=series.usual_minor,
        currency=series.currency,
        cadence=series.cadence,
        usual_day=series.weekday if series.weekday is not None else series.usual_day,
        usual_month=series.usual_month,
        tolerance_days=tolerance_days(series.cadence),
        basis=basis,
    )


def confirm(
    store: Store, found: Sequence[Series], ref: str, how: str, *, today: date
) -> str:
    """Make the series named by `ref` a commitment, and commit; returns the name it was given.

    The first window is the series' history: its usual amount, cadence, and day, from the day it
    was first seen. `how` is `CONFIRM` (open), `ENDED` (closed at the last occurrence),
    `MISSING` (open, so that a later build can say it is overdue), or `IN_TEN` (open, on the terms
    of a yearly bill paid in ten). Refused where `how` is none of these, the series is not in
    `found`, it is a commitment already (a second press on a page that has been answered), or it
    is said to be paid in ten and has not just had ten payments.
    """
    if how not in HOWS:
        raise CommitmentRefused(
            "Confirm it, or say it ended, or say it is missing, or say it is paid in ten."
        )
    index = series_index(found, ref)
    series = found[index]
    if match_series(found, store.commitments())[index] is not None:
        raise CommitmentRefused("That payment is already a commitment.")
    if how == IN_TEN:
        back = series.may_rest_until
        if back is None:
            raise CommitmentRefused(
                "That payment did not stop after ten payments in a row, or is past the day it "
                "would have come back."
            )
        series = on_plan(series, back.month, declared=True)
    name = series.shape or series.label
    keys = sorted(series.name_keys)
    store.declare_commitment(
        name,
        kind=series.kind,
        account=series.account,
        direction=series.direction,
        entity_id=series.party_entity or None,
        name_key=keys[0] if keys else "",
        from_day=series.first_seen,
        to_day=series.last_seen if how == ENDED else None,
        terms=terms_of(series, f"confirmed from the series on {today.isoformat()}"),
    )
    return name


def change_price(store: Store, found: Sequence[Series], ref: str, *, today: date) -> None:
    """Close the confirmed series' open window the day before its newest price (or rhythm) began
    and open another on those terms from that day, and commit. The offer is worked out again here
    from what is held, never taken from the form, so a press made on a page that has gone stale can
    only record what is true now. Refused where the series is not a commitment or has no new
    price to record, which includes a second press on one answered.
    """
    index = series_index(found, ref)
    match = match_series(found, store.commitments())[index]
    if match is None or match.offer is None or match.window is None:
        raise CommitmentRefused("There is no new price to record for that payment.")
    old = match.window
    if match.offer.rhythm:
        since = f"{match.offer.rhythm} from {match.offer.from_day.isoformat()}"
        store.change_commitment_window(
            match.commitment.id,
            match.offer.from_day,
            terms_of(found[index], f"{since}, confirmed on {today.isoformat()}"),
        )
        return
    store.change_commitment_window(
        match.commitment.id,
        match.offer.from_day,
        WindowTerms(
            amount_minor=match.offer.amount_minor,
            currency=old.currency,
            cadence=old.cadence,
            usual_day=old.usual_day,
            usual_month=old.usual_month,
            tolerance_days=old.tolerance_days,
            basis=(
                f"price changed from {match.offer.from_day.isoformat()}, "
                f"confirmed on {today.isoformat()}"
            ),
        ),
    )


def dismiss(store: Store, found: Sequence[Series], ref: str) -> None:
    """Keep that the series named by `ref` is not a commitment, and commit. Refused where it is a
    commitment already (it is not set aside behind the owner's back) or is set aside already."""
    index = series_index(found, ref)
    series = found[index]
    if match_series(found, store.commitments())[index] is not None:
        raise CommitmentRefused("That payment is already a commitment.")
    keys = sorted(series.name_keys)
    store.dismiss_series(
        entity_id=series.party_entity or None,
        name_key=keys[0] if keys else "",
        account=series.account,
        direction=series.direction,
        cadence=series.cadence,
    )


def restore(store: Store, found: Sequence[Series], ref: str) -> None:
    """Put the dismissed series named by `ref` back among those to look at, and commit. Refused
    where it is not dismissed."""
    index = series_index(found, ref)
    dismissal = match_dismissals(found, store.dismissals())[index]
    if dismissal is None:
        raise CommitmentRefused("That payment is not set aside; it may have been put back.")
    store.restore_dismissal(dismissal.id)


def _field(form: dict[str, list[str]], name: str) -> str:
    return (form.get(name) or [""])[0].strip()


def _day_field(form: dict[str, list[str]], name: str) -> date | None:
    """The day typed, or None where it was left blank."""
    typed = _field(form, name)
    if not typed:
        return None
    try:
        return date.fromisoformat(typed)
    except ValueError as exc:
        raise CommitmentRefused("A date is written year-month-day, like 2027-01-15.") from exc


def _named_commitment(store: Store, form: dict[str, list[str]]) -> Commitment:
    ident = _field(form, "commitment")
    for commitment in store.commitments():
        if str(commitment.id) == ident:
            return commitment
    raise CommitmentRefused("There is no such commitment; it may have been removed.")


#: The months by name, as the form that says which one a plan of ten starts in lists them.
MONTHS = tuple(calendar.month_name)[1:]


def _edited_terms(
    form: dict[str, list[str]], old: Window, from_day: date, *, today: date
) -> WindowTerms:
    """The terms typed, a blank keeping what `old` holds. The usual day is read from the first
    payment's (`from_day`), which is also what a rhythm counted in days is kept in step with
    (`free_position.next_due`), so there is no second field to disagree with it."""
    cadence = _field(form, "cadence") or old.cadence
    if cadence not in CADENCES:
        raise CommitmentRefused(
            f"A commitment recurs {', '.join(CADENCES[:-1])}, or {CADENCES[-1]}."
        )
    typed = _field(form, "amount")
    try:
        amount = parse_amount(typed, currency=old.currency) if typed else old.amount_minor
    except AmountParseError as exc:
        raise CommitmentRefused("That is not an amount in pounds and pence.") from exc
    month = 0
    if cadence == "yearly":
        month = from_day.month
    elif cadence == TEN_MONTHLY:
        named = _field(form, "first_month")
        month = MONTHS.index(named) + 1 if named in MONTHS else from_day.month
        if is_free(from_day.year * 12 + from_day.month - 1, month):
            raise CommitmentRefused(
                "That first payment is in one of the two months with nothing to pay."
            )
    return WindowTerms(
        amount_minor=amount,
        currency=old.currency,
        cadence=cadence,
        usual_day=from_day.weekday() if cadence in DAY_CADENCES else from_day.day,
        usual_month=month,
        tolerance_days=tolerance_days(cadence),
        basis=f"edited on {today.isoformat()}",
    )


def edit(store: Store, form: dict[str, list[str]], *, today: date) -> None:
    """Change what a commitment is called, who starts it, or its terms, and commit. New terms are
    a new window from the day of their first payment; the old one ends the day before and stays.

    Refused, with nothing written, for terms with no such day, a field that does not read, and a
    form that changes nothing. The terms are written first, since the store may refuse them and
    can no longer refuse the rest."""
    commitment = _named_commitment(store, form)
    old = commitment.current
    name = " ".join(_field(form, "name").split())
    kind = _field(form, "kind")
    if kind and kind not in COMMITMENT_KINDS:
        raise CommitmentRefused("A commitment is pulled, scheduled, or a habit.")
    from_day = _day_field(form, "from_day")
    cadence = _field(form, "cadence")
    wanted = bool(
        from_day or _field(form, "amount") or (cadence and old and cadence != old.cadence)
    )
    new_name = name if name and name != commitment.name else None
    new_kind = kind if kind and kind != commitment.kind else None
    if not (wanted or new_name or new_kind):
        raise CommitmentRefused(
            "Nothing was changed: nothing on the form differs from what is kept."
        )
    if wanted:
        if from_day is None:
            raise CommitmentRefused("Say the day of the first payment on the new terms.")
        if old is None:
            raise CommitmentRefused("That commitment has no terms to change.")
        store.change_commitment_window(
            commitment.id, from_day, _edited_terms(form, old, from_day, today=today)
        )
    if new_name or new_kind:
        store.edit_commitment(commitment.id, name=new_name, kind=new_kind)


def end(store: Store, form: dict[str, list[str]]) -> None:
    """End a commitment on the day typed, the day included, and commit."""
    commitment = _named_commitment(store, form)
    on_day = _day_field(form, "on_day")
    if on_day is None:
        raise CommitmentRefused("Say the day it ended.")
    store.end_commitment(commitment.id, on_day)


#: What each way of confirming says it did. No payee and no amount: the same sentence leads a
#: masked page.
_SAID = {
    CONFIRM: "Confirmed as a commitment.",
    ENDED: "Confirmed as a commitment that has ended.",
    MISSING: "Confirmed as a commitment that is missing, so it is overdue until it is paid.",
    IN_TEN: "Confirmed as a yearly bill paid in ten, so nothing is due in its two free months.",
}


def apply_press(
    store: Store,
    found: Sequence[Series],
    action: str,
    form: dict[str, list[str]],
    *,
    today: date,
) -> str:
    """Do what one press on the Recurring page asks, and say what was done in a sentence that
    holds no payee and no amount. Refused with `CommitmentRefused` for an action that is not
    one, and for whatever the action itself refuses."""
    if action == ACT_EDIT:
        edit(store, form, today=today)
        return "Changed. Any earlier terms are kept as they were."
    if action == ACT_END:
        end(store, form)
        return "Ended. Nothing more is expected of it after that day."
    if action == ACT_UNDO:
        store.undo_commitment_change(_named_commitment(store, form).id, _field(form, "last"))
        return "Undone. The terms are as they were before the last change."
    if action == ACT_REMOVE:
        store.remove_commitment(_named_commitment(store, form).id)
        return "Removed. The payment is back among those to look at."
    ref = _field(form, "ref")
    if action == ACT_CONFIRM:
        how = _field(form, "how") or CONFIRM
        confirm(store, found, ref, how, today=today)
        return _SAID[how]
    if action == ACT_PRICE:
        change_price(store, found, ref, today=today)
        return "New price recorded; the earlier price is kept as it was."
    if action == ACT_DISMISS:
        dismiss(store, found, ref)
        return "Set aside as not a commitment."
    if action == ACT_RESTORE:
        restore(store, found, ref)
        return "Put back among the payments to look at."
    raise CommitmentRefused("That is not something this page does.")
