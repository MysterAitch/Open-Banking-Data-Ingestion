"""Bring in: one place to put files in, and what is still wanted, account by account.

THE QUESTION is "what do I fetch and where does it go". The page answers it in the order a person
asks it: an upload target that takes statements (PDF) and exports (CSV, QIF) together, one muted
line that says every source was looked at, and then the files wanted, GROUPED BY ACCOUNT, each
account with the same sentence and bar it has on Today and the lanes for its statements and
exports beneath, so the gap can be seen where it lies.

WHAT IS WANTED is `fetch_gaps`' to say and the owner's decisions (`fetch_marks`) have already cut
from it; `bring_in` turns it into files. Nothing is decided here: no verdict, no calculation.
Each file has a quiet "Set aside" link to the form that says what the store holds for the period
before the owner confirms (`web_set_aside`), and the decisions already made are folded at the foot
with their Undo (`web_marks`).

AN UPLOAD never says which account it is for: nothing a bank prints names an account the store
knows. So a file is read in at once only where the owner scoped the upload to an account
(`/bring-in?account=`). Otherwise it is kept (a statement, before anyone decides whose it is) or
held (an export, which is previewed against its account before anything is stored), and the
results page asks for the account of that file alone, through the doors that already do the
asking: `/statement-assign` and `/upload-preview`. What a file settled is said in the trust
sentence's terms, once the standing is read again.

Every first view is masked: dates, counts, names, and words. The answer to an upload is a page
served in reply to a POST, and it shows no figure either: a refusal's digits are masked.
"""

from __future__ import annotations

import contextlib
import html
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING
from urllib.parse import quote

from ..core.namespaces import UNASSIGNED_ACCOUNT
from ..core.page_times import clock_text, instant_of, local_day, span_phrase
from ..core.plural import plural
from ..ingest.bring_in_guess import Guess, GuessBasis, guess_account, section_guess
from ..ingest.connections import Connection, ConnectionStore
from ..ingest.pipeline import MatcherPreview
from ..ingest.pull import STARLING_CONNECTION
from ..ingest.rebuild_hold import RebuildInProgress
from ..read.account_names import AccountsShown, code_html
from ..read.bring_in import (
    BALANCE_KINDS,
    UploadKind,
    WantedFile,
    by_account,
    files_wanted,
    newly_lockable,
    settled_sentence,
    upload_kind,
    wanted_heading,
)
from ..read.bring_in_outcome import coverage, new_transactions, open_flags_by_account, sentences
from ..read.coverage_timeline import EXPORT, STATEMENT, AccountTimeline
from ..read.fetch_gaps import FetchReport, GapKind
from ..read.fetch_marks import AGGREGATOR
from ..read.fetch_reasons import gap_lines
from ..read.overview import AccountOverview, Overview
from ..read.todo import account_page, wanted_days
from ..verify.standing_data import AccountStanding
from ..verify.trust import Trust, month_marks, trust_of
from .bring_in_dry_run import (
    VALUES_BUTTON,
    decision_line,
    dry_run_fold,
    values_page_body,
)
from .bring_in_preview import preview_html, second_witness_html, unreadable_html
from .callback import render_page
from .trust_bar import bar_html, percent, source_lane_html
from .web_marks import (
    MARKS_STYLE_TAG,
    contradicted_html,
    folded_html,
    mark_query,
    offers_html,
    scope_lines_html,
    verdict_clauses,
)
from .web_overview import _age_words, _whole_dates
from .web_statements import kept_count, names_found_words

if TYPE_CHECKING:  # pragma: no cover - imported for types alone
    from ..ingest.statement_shape import ShapeReport
    from .web import WebConfig

_esc = html.escape

#: How big an export may be: bank exports are small, and a file this large is not one.
EXPORT_LIMIT = 5 * 1024 * 1024
#: How big a whole upload may be, so a batch of statements is the ordinary case and a mistake is
#: still refused before it is read.
UPLOAD_LIMIT = 200 * 1024 * 1024

_LANES = ((STATEMENT, "Statements"), (EXPORT, "Exports"))

#: The name of a chooser in the one form of statements waiting for an account: a whole statement
#: by its kept id, or one account of a document of several by its kept id and section token.
_CHOOSER = re.compile(r"^(?:account-(\d+)|section-(\d+)-([0-9a-f]+))$")


def _section_tokens(entry: Mapping[str, object]) -> set[str]:
    parts = entry.get("sections")
    return (
        {str(part["token"]) for part in parts if isinstance(part, Mapping)}
        if isinstance(parts, list)
        else set()
    )


# ------------------------------------------------------------------------------ What an upload did


class Outcome(StrEnum):
    #: Read in to the account the upload was scoped to.
    PLACED = "placed"
    #: A statement kept, waiting to be told whose it is.
    KEPT = "kept"
    #: An export held, waiting to be told which account to check it against.
    HELD = "held"
    #: A statement kept whose reading in raises a doubt the owner must answer.
    CONFIRM = "confirm"
    #: Already held, under an account.
    ALREADY = "already"
    #: Not read in, and why.
    REFUSED = "refused"


@dataclass(frozen=True)
class FileResult:
    """What became of one file."""

    filename: str
    kind: UploadKind
    outcome: Outcome
    #: The account it was read in to, or was scoped to.
    account: str = ""
    #: A kept statement's id, or an export's held token.
    artefact: int = 0
    token: str = ""
    #: Why it was refused, with every digit masked.
    note: str = ""
    #: The accounts a document of several accounts was read in to (or is held under), where
    #: `account` cannot say it.
    accounts: tuple[str, ...] = ()
    #: The account a statement waiting for one is probably for, pre-selected in its chooser.
    guess: Guess | None = None
    #: How many transactions the statement lists, where every one is already held by the account
    #: guessed for it (reading it in would add nothing but its balances); 0 where not so, or
    #: where that could not be counted.
    all_held: int = 0
    #: Which account of a document of several accounts this result is for: its token and the
    #: label it prints (digits masked), or "" for a whole document.
    section: str = ""
    section_label: str = ""
    #: What the document is, as markup (`bring_in_preview`), for a statement waiting for an
    #: account; "" where the kept listing could not say.
    preview: str = ""
    #: What reading a statement in counted, in the importer's own words (`ingest`): shown folded,
    #: and never the lead of an answer.
    counted: str = ""
    #: What reading it in did for what the owner wanted, as markup (`_outcome_html`).
    outcomes: str = ""
    #: What reading a statement in to the account guessed for it would do, a transaction at a
    #: time (`bring_in_dry_run`), as markup, and the sentence beside its chooser that it would
    #: ask for decisions; "" where no account is guessed or the dry run could not be made.
    dry_run: str = ""
    decision: str = ""
    #: A kept statement no reader reads yet, and the issuer names found in it as markup
    #: (`names_found_words`). It is kept and nothing more can be done with it, so it is never
    #: offered an account and the answer leads with it.
    unreadable: bool = False
    names: str = ""
    #: Where these very bytes were already held (identical bytes are one statement, and nothing
    #: is landed for them): the name the held copy was kept under and the day it was kept, as
    #: ISO text. "" for a statement this press kept for the first time.
    twin_name: str = ""
    twin_day: str = ""
    #: Where another statement of the account guessed for it lists the same days, the sentence
    #: that this one adds only a second witness to it, as markup (`bring_in_preview`); "".
    witness: str = ""

    @property
    def placed_in(self) -> tuple[str, ...]:
        """Every account this file was read in to."""
        return self.accounts or ((self.account,) if self.account else ())


@dataclass(frozen=True)
class UploadResults:
    files: tuple[FileResult, ...]
    #: What the files settled, one sentence per account that was read in to.
    settled: tuple[str, ...] = ()
    #: The accounts that have days to lock in after this and had none before.
    lockable: tuple[str, ...] = ()
    #: The account chooser for an export waiting for one: markup, since one component draws it.
    picker: str = ""
    #: Each account's words in a statement's chooser, by reference.
    options: Mapping[str, str] = field(default_factory=dict)
    #: Said above the statements' chooser when no account could be suggested for them.
    guess_note: str = ""

    def awaiting(self) -> tuple[FileResult, ...]:
        """The statements kept and waiting for an account: the ones the one form asks about,
        each once however many uploaded files were the same bytes."""
        asked: dict[tuple[int, str], FileResult] = {}
        for item in self.files:
            if (
                item.outcome is Outcome.KEPT
                and item.kind is UploadKind.STATEMENT
                and not item.account
            ):
                asked.setdefault((item.artefact, item.section), item)
        return tuple(asked.values())


# ----------------------------------------------------------------------------------- What it reads


@dataclass(frozen=True)
class Evidence:
    """The one muted line that every source was looked at, and what it opens to."""

    summary: str
    lines: tuple[str, ...] = ()


@dataclass(frozen=True)
class BringInData:
    today: date
    #: None where what is wanted could not be worked out, with `unread` saying why.
    report: FetchReport | None
    unread: str
    names: AccountsShown
    trust: Mapping[str, Trust] = field(default_factory=dict)
    timelines: Mapping[str, AccountTimeline] = field(default_factory=dict)
    #: The banks that fed an account, as a connection names them: a secondary label.
    banks: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    evidence: Evidence = Evidence("")
    #: The account an upload is scoped to, "" for any.
    scoped: str = ""
    results: UploadResults | None = None
    #: The notice an upload that could not start is answered with.
    notice: str = ""
    #: Kept statements waiting for an account, and how many are kept in all (None: unreadable).
    kept: int | None = None
    kept_waiting: int = 0

    @property
    def decided(self) -> list[str]:
        """What the owner's decisions took out of the list, for the one quiet sentence."""
        if self.report is None:
            return []
        return verdict_clauses(
            self.report.set_aside,
            self.report.out_of_scope,
            len(self.report.marks.contradicted),
        )


# ------------------------------------------------------------------------------------- Drawing


def _ref_anchor(ref: str) -> str:
    return "account-" + quote(ref, safe="")


def _target_html(data: BringInData) -> str:
    scoped = ""
    hidden = ""
    if data.scoped:
        shown = data.names.of(data.scoped)
        scoped = (
            f'<p class="bi-scoped">For {shown.as_name()}. '
            '<a class="tap" href="/bring-in">Any account</a></p>'
        )
        hidden = f'<input type="hidden" name="account" value="{_esc(data.scoped)}">'
    return (
        '<form id="upload" method="post" action="/bring-in" enctype="multipart/form-data">'
        f"{scoped}{hidden}"
        '<input type="file" name="file" aria-label="Statements and exports" multiple required '
        'accept=".pdf,.csv,.qif,application/pdf,text/csv">'
        '<button class="button" type="submit">Read these files</button>'
        "<p>Statements (PDF) and exports (CSV or QIF), several at once. "
        + (
            "Each is read in to this account."
            if data.scoped
            else "You say which account each is for."
        )
        + "</p></form>"
    )


def _evidence_html(evidence: Evidence, data: BringInData) -> str:
    if not evidence.summary:
        return ""
    lines = list(evidence.lines)
    if data.decided:
        lines.append(_esc("Set aside by you: " + "; ".join(data.decided) + "."))
    lines.append(
        '<a class="tap bi-door" href="/statement-shape">A statement, on its own</a>'
        '<a class="tap bi-door" href="/import">An export, on its own</a>'
    )
    items ="".join(f"<li>{line}</li>" for line in lines)
    return (
        f'<details class="evidence"><summary>{_esc(evidence.summary)}</summary>'
        f"<ul>{items}</ul></details>"
    )


def _kept_line(data: BringInData) -> str:
    if not data.kept_waiting:
        return ""
    return (
        f'<p class="bi-notice">{plural(data.kept_waiting, "kept statement")} '
        f'{"is" if data.kept_waiting == 1 else "are"} waiting for an account. '
        '<a class="tap" href="/statements">Give '
        f'{"it" if data.kept_waiting == 1 else "them"} one</a></p>'
    )


def _strip_html(
    trust: Trust | None,
    timeline: AccountTimeline | None,
    files: Sequence[WantedFile],
    today: date,
) -> str:
    """The trust bar, then one lane each for the statements and the exports held and wanted."""
    rows = ""
    if trust is not None:
        rows += f'<span class="lane first">Trust</span>{bar_html(trust, today)}'
    held: dict[str, list[tuple[date, date]]] = {STATEMENT: [], EXPORT: []}
    if timeline is not None:
        for lane in timeline.lanes:
            if lane.kind in held:
                held[lane.kind].extend((run.first, run.last) for run in lane.runs)
    for kind, name in _LANES:
        wanted = [
            (item.first, item.last) for item in files if item.export == (kind == EXPORT)
        ]
        if held[kind] or wanted:
            rows += f'<span class="lane">{name}</span>{source_lane_html(held[kind], wanted, today)}'
    return f'<div class="bi-strip">{rows}</div>' if rows else ""


def _axis_html(today: date) -> str:
    names = "".join(
        f'<span style="left:{percent(left)}">{_esc(name)}</span>'
        for name, left in month_marks(today)[::2]
    )
    return (
        f'<div class="bi-strip"><span></span><span class="axis" aria-hidden="true">{names}</span>'
        "</div>"
    )


def _file_html(item: WantedFile, today: date, *, who: str = "") -> str:
    """`who` is MARKUP already escaped - the account's `as_name()`, which the section headings
    interpolate the same way - and leads the row where the file is listed away from its
    account's section."""
    what = "Export" if item.export else "Statement"
    if who:
        what = f"{who} &middot; {what}"
    days = f"{item.first.isoformat()} to {item.last.isoformat()}"
    why = _esc(item.words)
    if item.since is not None:
        head, age = _age_words(item.since, today)
        aged = f' <span class="age">{_esc(age)}</span>' if age else ""
        if item.kind is GapKind.NEWER_STATEMENT:
            why += f" since {head}{aged}"
        elif age:
            why += f" &middot;{aged}"
    href = mark_query(item.account, item.source, item.first, item.last)
    css = "bi-file guess" if item.guess else "bi-file"
    # A file wanted for the party it states tests nothing, and setting aside is a decision about
    # what a file would test.
    aside = (
        ""
        if item.tests_nothing
        else f'<a class="tap bi-aside" href="{_esc(href)}">Set aside&hellip;</a>'
    )
    return (
        f'<li class="{css}"><p class="bi-what"><b>{what}</b> '
        f'<span class="mono">{_whole_dates(_esc(days))}</span> '
        f"{span_phrase(item.first, item.last)}</p>"
        f'<p class="bi-why">{_whole_dates(why)}</p>{aside}</li>'
    )


def _account_html(
    ref: str, files: Sequence[WantedFile], data: BringInData
) -> str:
    shown = data.names.of(ref)
    trust = data.trust.get(ref)
    bank = data.banks.get(ref, ())
    label = (
        f'<span class="muted">{_esc(", ".join(bank))}</span>' if bank else ""
    )
    said = (
        f'<p class="bi-trust">{_whole_dates(_esc(trust.short))}</p>'
        if trust is not None and trust.short
        else ""
    )
    upload = (
        f'<a class="tap bi-upload" href="/bring-in?account={quote(ref, safe="")}#upload" '
        f'aria-label="Upload for {_esc(shown.name)}">Upload</a>'
    )
    return (
        f'<section class="bi-account" id="{_esc(_ref_anchor(ref))}" '
        f'aria-label="{_esc(shown.name)}">'
        f'<h3 class="bi-who"><a class="tap" href="{_esc(account_page(ref))}">{shown.as_name()}</a>'
        f"{label}{upload}</h3>{said}"
        f"{_strip_html(trust, data.timelines.get(ref), files, data.today)}"
        f'<ul class="bi-files">{"".join(_file_html(item, data.today) for item in files)}</ul>'
        "</section>"
    )


def _party_html(data: BringInData, party: Sequence[WantedFile]) -> str:
    """The exports wanted only for the party they would state, in one closed fold at the foot:
    such a file tests no balance, and listing each beside the files that do - with a section,
    a trust line, and a strip for an account that wanted nothing else - took the invented
    household's page from 3.15 to 3.74 screens."""
    if not party:
        return ""
    rows = sum(item.rows for item in party)
    accounts = {item.account for item in party}
    plural = "" if len(party) == 1 else "s"
    items = "".join(
        _file_html(item, data.today, who=data.names.of(item.account).as_name())
        for item in party
    )
    return (
        f'<details class="bi-party"><summary>{len(party)} export{plural} would state the party '
        f"for {rows} transaction{'' if rows == 1 else 's'} across "
        f"{len(accounts)} account{'' if len(accounts) == 1 else 's'}</summary>"
        f'<ul class="bi-files">{items}</ul></details>'
    )


def _wanted_html(data: BringInData, *, still: bool, fold: bool = False) -> str:
    if data.report is None:
        said = data.unread or "What is wanted could not be worked out just now."
        return f'<p class="warn">{_esc(said)}</p>'
    files = files_wanted(data.report)
    if not files:
        return "" if still else '<p class="quiet-ok bi-clear">Nothing is wanted.</p>'
    testing = [item for item in files if not item.tests_nothing]
    party = [item for item in files if item.tests_nothing]
    groups = by_account(testing)
    heading = _esc(wanted_heading(files, still=still))
    body = (
        (_axis_html(data.today) if groups else "")
        + "".join(_account_html(ref, items, data) for ref, items in groups.items())
        + _party_html(data, party)
    )
    if fold:
        return f'<details class="bi-fold"><summary>{heading}</summary>{body}</details>'
    return f"<h2>{heading}</h2>{body}"


def _mask(text: str) -> str:
    """A refusal's words with every digit masked: it can state a discrepancy in figures."""
    return re.sub(r"\d", "9", text)[:300]


_FILE_SAYS = {
    Outcome.KEPT: "kept, waiting for an account",
    Outcome.HELD: "held, waiting for an account to check it against",
    Outcome.CONFIRM: "kept, and needs your confirmation before it is read in",
}


def _named(refs: Sequence[str], names: AccountsShown) -> str:
    """Accounts as a phrase: "A", "A and B", or "A, B, and C"."""
    shown = [names.of(ref).as_name() for ref in refs]
    if len(shown) <= 2:
        return " and ".join(shown)
    return f"{', '.join(shown[:-1])}, and {shown[-1]}"


def _called(result: FileResult) -> str:
    """A file as a line names it: its name as code, then the account of it that is meant where
    the document holds several."""
    label = f", account {_esc(result.section_label)}" if result.section_label else ""
    return f"{code_html(result.filename)}{label}"


def _says(result: FileResult, names: AccountsShown) -> str:
    if result.unreadable:
        return "not read in: no reader for its layout yet"
    if result.outcome is Outcome.PLACED:
        return f"read in to {_named(result.placed_in, names)}"
    if result.outcome is Outcome.ALREADY:
        return f"already held, under {_named(result.placed_in, names)}"
    if result.outcome is Outcome.REFUSED:
        return f"not read in: {_esc(result.note)}"
    if result.outcome is Outcome.HELD and result.account:
        return f"held, ready to check against {names.of(result.account).as_name()}"
    return _esc(_FILE_SAYS[result.outcome])


def _not_read_in_html(results: UploadResults, names: AccountsShown) -> str:
    """What the answer says FIRST: each file that was not read in, with why, never inside a fold.

    A file no reader reads, one whose reading in was refused, and one whose account is doubted
    are each a line of their own above every success, so that a file left out is not found only
    by opening a fold. The fold of what each file held may repeat it.
    """
    lines = []
    for item in results.files:
        called = _called(item)
        if item.unreadable:
            shape = (
                f'<a class="tap" href="/statement-shape?artefact={item.artefact}">Masked shape</a>'
            )
            why = (
                "no reader for its layout yet. "
                f"Names found: {item.names or 'none of the issuer names looked for'}. "
                f"It stays kept; {shape} is what a reader is written from."
            )
        elif item.outcome is Outcome.REFUSED:
            why = f"{_esc(item.note)}"
        elif item.outcome is Outcome.CONFIRM:
            why = (
                f"it may not be {names.of(item.account).as_name()}'s, so it stays kept until you "
                "have seen why."
            )
        else:
            continue
        lines.append(f'<p class="warn bi-not-read">Not read in: {called} - {why}</p>')
    return "".join(lines)


def _already_html(results: UploadResults, names: AccountsShown) -> str:
    """What the answer says of each file whose bytes were already held, before anything else
    about it: it is not landed again, so there is nothing to ask and nothing to fold later.

    Where the held copy is filed, whose it is; where it waits for an account, that it does and
    that the one form lists it once (`UploadResults.awaiting`). Several files already waiting
    (a folder sent twice) are said once: ten lines saying the same thing pushed the form's
    first chooser off a phone's first screen.
    """
    lines = []
    waiting = []
    for item in results.files:
        if not item.twin_name:
            continue
        held = code_html(item.twin_name)
        if item.outcome is Outcome.ALREADY:
            said = (
                f"Already held - read in to {_named(item.placed_in, names)} "
                f"on {_esc(item.twin_day)} as {held}"
            )
        elif item.outcome is Outcome.KEPT and not item.account:
            waiting.append((item.filename, held))
            continue
        else:
            continue
        lines.append(f'<p class="bi-already">{code_html(item.filename)}: {said}.</p>')
    if len(waiting) == 1:
        filename, held = waiting[0]
        lines.append(
            f'<p class="bi-already">{code_html(filename)}: Already kept, waiting for an '
            f"account, as {held}.</p>"
        )
    elif waiting:
        lines.append(
            f'<p class="bi-already">{len(waiting)} files were already kept, waiting for an '
            "account; they are listed below.</p>"
        )
    return "".join(lines)


def _ask_html(result: FileResult, picker: str, names: AccountsShown) -> str:
    """The question a file waiting for an account asks, with its control, for that file alone."""
    name = _called(result)
    if result.outcome is Outcome.CONFIRM:
        what = "Confirm which account this statement is for"
        why = (
            f"{name} may not be {names.of(result.account).as_name()}'s. It is kept; nothing "
            "is read in until you have seen why."
        )
        door = "/statement-section-assign" if result.section else "/statement-assign"
        section = (
            f'<input type="hidden" name="section" value="{_esc(result.section)}">'
            if result.section
            else ""
        )
        form = (
            f'<form class="todo-form one" method="post" action="{door}">'
            f'<input type="hidden" name="artefact" value="{result.artefact}">{section}'
            f'<input type="hidden" name="account" value="{_esc(result.account)}">'
            '<button class="button" type="submit">See why</button></form>'
        )
    else:
        what = "Say which account this export is for"
        why = f"{name} is held; nothing is stored until you have seen it checked."
        chooser = (
            f'<input type="hidden" name="account" value="{_esc(result.account)}">'
            if result.account
            else picker
        )
        label = (
            f"Check it against {names.of(result.account).name}"
            if result.account
            else "Check it against this account"
        )
        form = (
            '<form class="todo-form one" method="post" action="/upload-preview">'
            f'<input type="hidden" name="token" value="{_esc(result.token)}">'
            f'{chooser}<button class="button" type="submit">{_esc(label)}</button></form>'
        )
    return (
        '<li class="todo soon lead"><div class="todo-text">'
        f'<p class="todo-what">{_esc(what)}</p><p class="todo-why">{why}</p></div>{form}</li>'
    )


def _reasons_html(data: BringInData) -> str:
    """Why each file is wanted, in full, folded: the evidence behind the few words on each line."""
    if data.report is None:
        return ""
    items = []
    for outlook in data.report.accounts:
        if outlook.space_of:
            continue
        for gap in outlook.gaps:
            if gap.kind in BALANCE_KINDS:
                continue
            dates, action, why = gap_lines(gap)
            items.append(
                f"<li><b>{data.names.of(gap.account).as_name()}</b> "
                f'<span class="mono bi-range">{_esc(dates)}</span> '
                f"{_esc(action)} {_esc(why)}</li>"
            )
    if not items:
        return ""
    return (
        '<details class="evidence"><summary>Why each is wanted</summary>'
        f"<ul>{''.join(items)}</ul></details>"
    )


def reason_html(guess: Guess | None, names: AccountsShown) -> str:
    """Why an account is pre-selected beside a chooser, or why none is where the evidence splits.

    Said by every chooser of a statement waiting for an account: the one form here and the Kept
    statements page's own."""
    if guess is None:
        return ""
    if not guess.account:
        return (
            f'<p class="bi-guess">Earlier statements with this heading went to '
            f"{_named(guess.candidates, names)}, so none is chosen for you.</p>"
        )
    whose = names.of(guess.account).as_name()
    if guess.basis is GuessBasis.HEADING:
        return (
            f'<p class="bi-guess">Printed with the heading every earlier statement of it went '
            f"to {whose}.</p>"
        )
    like = f"the {guess.match_year} statement" if guess.match_year else "an earlier statement"
    how = {
        GuessBasis.READER: "Read like",
        GuessBasis.NAME: "Named like",
        GuessBasis.BOTH: "Read and named like",
    }[guess.basis]
    return (
        f'<p class="bi-guess">{how} {like} {code_html(guess.match_origin)}, '
        f"which went to {whose}.</p>"
    )


def _held_html(item: FileResult, names: AccountsShown) -> str:
    """The quiet line that reading a statement in would add nothing, or nothing at all."""
    if not item.all_held or item.guess is None:
        return ""
    count = (
        "Its one transaction is"
        if item.all_held == 1
        else f"Every one of its {item.all_held} transactions is"
    )
    return (
        f'<p class="bi-guess bi-held">{count} already held by '
        f"{names.of(item.guess.account).inline()}; reading it in adds nothing but the "
        "statement's own balances.</p>"
    )


def _assign_html(results: UploadResults, names: AccountsShown) -> str:
    """The one form for every kept statement that needs an account: a chooser for each, and the
    one control at its foot.

    The control sits in a bar that stays at the foot of the screen while the form is on it, so
    it is reachable from the first file's chooser without scrolling past the rest. An account
    already chosen is a guess, with its reason beside it, and is never read in until the press.
    """
    from .web import account_options

    waiting = results.awaiting()
    if not waiting:
        return ""
    readable = [item for item in waiting if not item.unreadable]
    one = len(readable) == 1
    texts = dict(results.options)
    rows = []
    for item in waiting:
        field = f"section-{item.artefact}-{item.section}" if item.section else (
            f"account-{item.artefact}"
        )
        if item.unreadable:
            # Named in the press by an empty choice, so that it is skipped and said to be: a
            # chooser here was set by the owner and then ignored.
            rows.append(
                '<li class="bi-assign-file">'
                f'<p class="bi-assign-name">{_called(item)}</p>'
                f"{unreadable_html(item.artefact, item.names)}"
                f'<input type="hidden" name="{_esc(field)}" value=""></li>'
            )
            continue
        selected = item.guess.account if item.guess else ""
        aria = f"Account for {item.filename}" + (
            f", {item.section_label}" if item.section_label else ""
        )
        listed = replace(item, filename=item.twin_name) if item.twin_name else item
        rows.append(
            '<li class="bi-assign-file">'
            f'<p class="bi-assign-name">{_called(listed)}</p>'
            f"{item.preview}{item.dry_run}"
            f'<select name="{_esc(field)}" aria-label="{_esc(aria)}">'
            '<option value="">choose an account...</option>'
            f"{account_options(texts, selected=selected)}</select>"
            f"{reason_html(item.guess, names)}{item.witness}{_held_html(item, names)}"
            f"{item.decision}</li>"
        )
    if not readable:
        # Nothing here can be pressed for: the rows say so, with no lead and no control.
        return (
            '<form class="bi-assign" method="post" action="/statements-assign">'
            f"<h3>Kept, and not yet readable</h3>"
            f'<ul class="bi-assign-list">{"".join(rows)}</ul></form>'
        )
    guessed = any(item.guess and item.guess.account for item in readable)
    lead = "Nothing is read in until you press." + (
        " An account already chosen is a guess from earlier statements, with its reason beside it."
        if guessed
        else ""
    )
    return (
        '<form class="bi-assign" method="post" action="/statements-assign">'
        f"<h3>Say which account {'this statement is' if one else 'each statement is'} for</h3>"
        f'<p class="bi-assign-lead">{_esc(lead)}</p>'
        + (f'<p class="warn">{_esc(results.guess_note)}</p>' if results.guess_note else "")
        + f'<ul class="bi-assign-list">{"".join(rows)}</ul>'
        '<div class="bi-assign-bar"><button class="button" type="submit">'
        f"{'Read it in' if one else 'Read them all in'}</button></div></form>"
    )


def _results_html(data: BringInData) -> str:
    results = data.results
    if results is None:
        return ""
    names = data.names
    settled = "".join(f'<p class="ok bi-settled">{_esc(text)}</p>' for text in results.settled)
    rows = []
    for ref in results.lockable:
        shown = names.of(ref)
        rows.append(
            '<li class="todo offer"><div class="todo-text">'
            f'<p class="todo-what">Lock in {shown.as_name()}</p>'
            '<p class="todo-why">It has days that add up and are not locked in. Locking in '
            "is done on its page, with its transactions in view.</p></div>"
            f'<a class="button secondary" href="{_esc(account_page(ref))}">Lock in</a></li>'
        )
    rows += [
        _ask_html(item, results.picker, names)
        for item in results.files
        if item.outcome is Outcome.CONFIRM
        or (item.outcome is Outcome.HELD and item.kind is UploadKind.EXPORT)
    ]
    held = "".join(f"<li>{_called(item)}: {_says(item, names)}.</li>" for item in results.files)
    received = len({(item.filename, item.artefact or item.token) for item in results.files})
    outcomes = "".join(
        f"<li>{_called(item)}: {item.outcomes}</li>" for item in results.files if item.outcomes
    )
    counted = "".join(
        f"<li>{_called(item)}: {_esc(item.counted)}</li>"
        for item in results.files
        if item.counted
    )
    return (
        f"<h2>{_esc(plural(received, 'file'))} received</h2>{_not_read_in_html(results, names)}"
        f"{_already_html(results, names)}{settled}"
        + (f'<ul class="bi-outcomes">{outcomes}</ul>' if outcomes else "")
        + _assign_html(results, names)
        + (f'<ul class="todos bi-ask">{"".join(rows)}</ul>' if rows else "")
        + f'<details class="evidence"><summary>What each file held</summary><ul>{held}</ul>'
        "</details>"
        + (
            '<details class="evidence"><summary>What was counted</summary>'
            f"<ul>{counted}</ul></details>"
            if counted
            else ""
        )
    )


def render_bring_in(data: BringInData) -> bytes:
    """The page: the target, what an upload settled, the one evidence line, then what is wanted."""
    after = data.results is not None
    notice = f'<p class="bi-notice">{_esc(data.notice)}</p>' if data.notice else ""
    # Folded while two or more statements wait for an account, so that choosing them is the
    # page and the long list of what is wanted is one press away, not three screens beneath.
    several_wait = data.results is not None and len(data.results.awaiting()) > 1
    wanted = _wanted_html(data, still=after, fold=several_wait)
    drop = (
        f"{_results_html(data)}{notice}{_target_html(data)}{_kept_line(data)}"
        + (wanted if not after and wanted.startswith('<p class="quiet-ok') else "")
        + _evidence_html(data.evidence, data)
    )
    list_ = "" if wanted.startswith('<p class="quiet-ok') else wanted
    links = (
        '<p class="muted bi-links"><a class="tap" href="/connections">Bank connections</a>'
        + (
            f' &middot; <a class="tap" href="/statements">{_esc(plural(data.kept, "file"))} kept'
            "</a>"
            if data.kept
            else ""
        )
        + "</p>"
    )
    return render_page(
        "Bring in",
        MARKS_STYLE_TAG
        + _decisions_html(data, above=True)
        + '<div class="bi">'
        + f'<div class="bi-drop">{drop}</div>'
        + f'<section class="bi-wanted" aria-label="Wanted">{list_}{_reasons_html(data)}{links}'
        "</section></div>"
        + _decisions_html(data, above=False),
        wide=True,
        body_class="bring-page",
    )


def _decisions_html(data: BringInData, *, above: bool) -> str:
    """What the owner has decided about what is wanted, from `web_marks`' own words.

    A mark the store now contradicts is said ABOVE the list, where it cannot be missed. The rest
    is folded beneath it: how far back he keeps, what the aggregator can still be asked for, and
    each decision with its evidence and its Undo.
    """
    report = data.report
    if report is None:
        return ""
    marks, names = report.marks, data.names
    if above:
        return contradicted_html(marks, names, report.today)
    offers = offers_html(marks, names)
    return (
        scope_lines_html(marks, names, report.today, report.first_known_balance)
        + (
            '<details class="evidence"><summary>What the aggregator can still be asked for'
            f"</summary>{offers}</details>"
            if offers
            else ""
        )
        + folded_html(
            marks,
            report.set_aside,
            report.out_of_scope,
            names,
            [o.account for o in report.accounts],
            report.today,
        )
    )


# --------------------------------------------------------------------------------- What it gathers


def source_lines(
    store: ConnectionStore | None,
    answered: Mapping[str, str],
    *,
    feed_configured: bool,
    now: datetime,
) -> Evidence:
    """The line that every source was looked at, and each source beneath it.

    "Looked at today" is said only where every source has answered today; its time is the
    stalest source's last answer, the moment from which every one had been looked at. Otherwise
    the line says that not every source has, and the sources say which.
    """
    sources: list[tuple[str, datetime | None]] = []
    lines: list[str] = []
    try:
        connections: list[Connection] = (
            sorted(store.in_use().values(), key=lambda c: c.connection_id)
            if store is not None
            else []
        )
    except Exception:
        connections = []
        lines.append("The bank connections could not be read just now.")
    for connection in connections:
        moment = _instant(answered.get(connection.connection_id))
        sources.append((connection.connection_id, moment))
        heard = (
            f"last answered {_esc(instant_of(answered.get(connection.connection_id, '')))}"
            if moment
            else "has never answered"
        )
        expires = connection.consent_expires_on()
        consent = f"; consent lasts until {expires.isoformat()}" if expires else ""
        lines.append(
            f"{code_html(connection.connection_id)}, through the aggregator: {heard}{consent}."
        )
    if feed_configured:
        raw = answered.get(STARLING_CONNECTION)
        moment = _instant(raw)
        sources.append((STARLING_CONNECTION, moment))
        lines.append(
            "The bank's own feed: "
            + (f"last answered {_esc(instant_of(raw or ''))}." if moment else "has never answered.")
        )
    if not sources:
        return Evidence("No bank is connected", tuple(lines))
    today = local_day(now)
    times = [moment for _, moment in sources]
    if all(moment is not None and local_day(moment) == today for moment in times):
        stale = min(moment for moment in times if moment is not None)
        return Evidence(
            f"Every source looked at today at {clock_text(stale)}",
            tuple(lines),
        )
    missing = [
        name
        for name, moment in sources
        if moment is None or local_day(moment) != today
    ]
    return Evidence(f"{plural(len(missing), 'source')} not looked at today", tuple(lines))


def _instant(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def quiet_lines(report: FetchReport | None, names: AccountsShown) -> tuple[str, ...]:
    """What needs nothing: when the next statement of each is expected, and the balances stated
    by hand. Said in the evidence, never as a list of what is fine."""
    if report is None:
        return ()
    lines: list[str] = []
    coming = [
        f"{names.of(o.account).as_name()} about {due.isoformat()}"
        for o in report.accounts
        if (due := o.due(report.today)) is not None
    ]
    if coming:
        lines.append("Next statement: " + "; ".join(coming) + ".")
    for outlook in report.accounts:
        if outlook.balance_only:
            lines.append(f"{names.of(outlook.account).as_name()}: you state its balance by hand.")
    return tuple(lines)


def bank_labels(
    held: Mapping[tuple[str, str], list[str]], refs: Sequence[str]
) -> dict[str, tuple[str, ...]]:
    """The banks an account's transactions came through the aggregator from, by the name the
    connection was given: a secondary label, where a connection tells it."""
    wanted = set(refs)
    found: dict[str, set[str]] = {}
    for (account, source), connections in held.items():
        if account in wanted and source.startswith(AGGREGATOR):
            found.setdefault(account, set()).update(connections)
    return {ref: tuple(sorted(names)) for ref, names in found.items()}


def trusts(
    overview: Overview | None, report: FetchReport | None, today: date
) -> dict[str, Trust]:
    """Each account's trust, as Today's list says it, for the accounts a file is wanted for."""
    if overview is None:
        return {}
    wanted = wanted_days(report)
    by_ref: dict[str, AccountOverview] = {a.ref: a for a in overview.accounts}
    return {
        ref: trust_of(
            first=by_ref[ref].first,
            newest=by_ref[ref].newest,
            standing=by_ref[ref].standing,
            wanted=wanted.get(ref, ()),
            today=today,
        )
        for ref in {item.account for item in files_wanted(report)}
        if ref in by_ref
    }


# ------------------------------------------------------------------------------------- The routes


class BringInPages:
    """The Bring in routes, composed into the request handler."""

    @property
    def bound_config(self) -> WebConfig:
        """Supplied by the handler this is composed into."""
        raise NotImplementedError

    def _respond(self, status: int, body: bytes, *, no_store: bool = False) -> None:
        raise NotImplementedError

    def _account_names(self) -> AccountsShown:
        """Supplied by the handler this is composed into."""
        raise NotImplementedError

    def picker_account_options(self) -> dict[str, str]:
        """Supplied by the handler this is composed into."""
        raise NotImplementedError

    def _read_shape(
        self, payload: bytes, filename: str, *, mask: bool, columns: bool = True
    ) -> ShapeReport:
        """Supplied by the handler this is composed into."""
        raise NotImplementedError

    def _stash(self, payload: bytes, filename: str) -> str:
        """Supplied by the handler this is composed into."""
        raise NotImplementedError

    def _redirect(self, location: str) -> None:
        """Supplied by the handler this is composed into."""
        raise NotImplementedError

    # -- reading ----------------------------------------------------------------------------

    def _standings(self) -> dict[str, AccountStanding]:
        hook = self.bound_config.account_standings
        if hook is None:
            return {}
        try:
            return dict(hook())
        except Exception:
            return {}

    def _data(
        self,
        *,
        scoped: str = "",
        results: UploadResults | None = None,
        notice: str = "",
    ) -> BringInData:
        config = self.bound_config
        today = datetime.now(UTC).date()
        now = datetime.now(UTC)
        names = self._account_names()
        report: FetchReport | None = None
        unread = ""
        hook = config.fetch_gaps
        if hook is None:
            unread = "What is wanted is not available on this instance."
        else:
            try:
                report = hook(today)
            except RebuildInProgress as paused:
                unread = paused.hold.sentence()
            except Exception:
                unread = "What is wanted could not be worked out just now."
        overview: Overview | None = None
        if config.overview is not None and report is not None:
            try:
                overview = config.overview(False)
            except Exception:
                overview = None
        refs = sorted({item.account for item in files_wanted(report)})
        timelines: dict[str, AccountTimeline] = {}
        compact = config.coverage_timeline_compact
        if compact is not None:
            for ref in refs:
                try:
                    found = compact(ref, today)
                except Exception:
                    found = None
                if found is not None:
                    timelines[ref] = found
        answered: dict[str, str] = {}
        if config.connection_last_answered is not None:
            try:
                answered = config.connection_last_answered()
            except Exception:
                answered = {}
        held: dict[tuple[str, str], list[str]] = {}
        if config.source_connections is not None:
            try:
                held = config.source_connections()
            except Exception:
                held = {}
        evidence = source_lines(
            config.connection_store,
            answered,
            feed_configured=config.starling_probe is not None,
            now=now,
        )
        extra = quiet_lines(report, names)
        evidence = Evidence(evidence.summary or "Sources", (*evidence.lines, *extra))
        kept, waiting = self._kept_counts(
            frozenset(item.artefact for item in results.awaiting()) if results else frozenset()
        )
        return BringInData(
            today=today,
            report=report,
            unread=unread,
            names=names,
            trust=trusts(overview, report, today),
            timelines=timelines,
            banks=bank_labels(held, refs),
            evidence=evidence,
            scoped=scoped,
            results=results,
            notice=notice,
            kept=kept,
            kept_waiting=waiting,
        )

    def _kept_counts(self, asked_in_form: frozenset[int]) -> tuple[int | None, int]:
        """How many statements are kept, and how many of them wait for an account without the
        one form already asking about them (`asked_in_form`: their kept ids): a file is
        signposted once, where it can be answered."""
        hook = self.bound_config.kept_statements
        if hook is None:
            return None, 0
        try:
            entries = hook()
        except Exception:
            return None, 0
        waiting = sum(
            1
            for e in entries
            if int(str(e["id"])) not in asked_in_form
            and e["account_ref"] == UNASSIGNED_ACCOUNT
            and e["parser"]
            and not e.get("refusal")
            and not e.get("sections")
        )
        return kept_count(entries), waiting

    # -- GET ----------------------------------------------------------------------------------

    def _bring_in_page(self, params: Mapping[str, list[str]]) -> None:
        scoped = (params.get("account", [""])[0] or "").strip()
        if scoped and scoped not in self._account_names():
            scoped = ""
        self._respond(200, render_bring_in(self._data(scoped=scoped)))

    def _gaps_redirect(self, params: Mapping[str, list[str]]) -> None:
        """The old address of What to fetch next, now the wanted list of Bring in."""
        ref = (params.get("ref", [""])[0] or "").strip()
        anchor = f"#{_ref_anchor(ref)}" if ref else ""
        self._redirect(f"/bring-in{anchor}")

    # -- POST ---------------------------------------------------------------------------------

    def _bring_in_post(
        self,
        content_type: str,
        length: int,
        read_body: Callable[[], bytes],
    ) -> None:
        from .web import _parse_multipart_files

        if length > UPLOAD_LIMIT:
            self._respond(
                413,
                render_page(
                    "Too large",
                    "<p>Even a batch of statements is not this big. Upload them in smaller "
                    'groups.</p><p><a class="button" href="/bring-in">Back to Bring in</a></p>',
                ),
            )
            return
        try:
            files, fields = _parse_multipart_files(content_type, read_body())
        except Exception as exc:
            self._respond(
                400,
                self._answer(self._data(notice=f"The upload could not be read: {_mask(str(exc))}")),
                no_store=True,
            )
            return
        if not files:
            self._respond(
                400, self._answer(self._data(notice="No file was chosen.")), no_store=True
            )
            return
        account = (fields.get("account") or "").strip()
        if account and account not in self._account_names():
            self._respond(
                400,
                self._answer(self._data(notice="That is not an account obdi knows.")),
                no_store=True,
            )
            return
        before = self._standings()
        wanted_before = self._wanted_statements()
        results = [self._place(payload, filename, account) for payload, filename in files]
        guess_note = ""
        if not account:
            results, guess_note = self._with_guesses(results)
        summary = self._summarise(
            results, before, wanted_before=wanted_before, guess_note=guess_note
        )
        self._respond(
            200, self._answer(self._data(scoped=account, results=summary)), no_store=True
        )

    def _wanted_statements(self) -> tuple[WantedFile, ...] | None:
        """The statements wanted now, or None where that cannot be worked out."""
        hook = self.bound_config.fetch_gaps
        if hook is None:
            return None
        try:
            report = hook(datetime.now(UTC).date())
        except Exception:
            return None
        return tuple(item for item in files_wanted(report) if not item.export)

    def _open_flags(self) -> Mapping[str, int] | None:
        """How many open flags each account has now: none where flags are not wired here, and
        None where the queue could not be read (a rebuild holds it, say)."""
        hook = self.bound_config.review_flags_data
        if hook is None:
            return {}
        try:
            return open_flags_by_account(hook().cards)
        except Exception:
            return None

    def _listed_days(
        self, listing: Mapping[int, Mapping[str, object]], result: FileResult
    ) -> tuple[date, date] | None:
        """The first and last day a placed statement (or its account of a document of several)
        lists, from the kept listing; None where it lists none or the listing has no word."""
        entry = listing.get(result.artefact)
        if entry is None:
            return None
        source: Mapping[str, object] = entry
        if result.section:
            parts = entry.get("sections")
            source = next(
                (
                    p for p in parts
                    if isinstance(p, Mapping) and str(p.get("token")) == result.section
                ),
                {},
            ) if isinstance(parts, list) else {}
        days = source.get("listed_days")
        if isinstance(days, list) and len(days) == 2 and days[0]:
            try:
                return date.fromisoformat(str(days[0])), date.fromisoformat(str(days[1]))
            except ValueError:
                return None
        return None

    def _with_outcomes(
        self,
        results: Sequence[FileResult],
        wanted_before: tuple[WantedFile, ...] | None,
        names: AccountsShown,
    ) -> list[FileResult]:
        """Each statement read in, with what that did for what was wanted, how many of its
        transactions are new, and how many still need a decision (the open flags read now,
        after every import of this press has settled what it can)."""
        placed = [r for r in results if r.outcome is Outcome.PLACED and r.account]
        if not placed:
            return list(results)
        wanted_after = self._wanted_statements()
        flags = self._open_flags()
        listing: Mapping[int, Mapping[str, object]] = {}
        hook = self.bound_config.kept_statements
        if hook is not None:
            with contextlib.suppress(Exception):
                listing = {int(str(item["id"])): item for item in hook()}
        found: list[FileResult] = []
        for item in results:
            if item not in placed:
                found.append(item)
                continue
            covered = (
                None
                if wanted_before is None or wanted_after is None
                else coverage(
                    wanted_before, wanted_after, item.account, self._listed_days(listing, item)
                )
            )
            lines = sentences(
                covered,
                new_transactions(item.counted),
                None if flags is None else flags.get(item.account, 0),
                account=item.account,
                names=names,
            )
            found.append(replace(item, outcomes=" ".join(lines)))
        return found

    def _summarise(
        self,
        results: Sequence[FileResult],
        before: dict[str, AccountStanding],
        *,
        wanted_before: tuple[WantedFile, ...] | None,
        guess_note: str = "",
    ) -> UploadResults:
        """What the files settled, in the trust sentence's terms, and what is still asked."""
        after = self._standings()
        names = self._account_names()
        results = self._with_outcomes(results, wanted_before, names)
        placed = sorted(
            {ref for r in results if r.outcome is Outcome.PLACED for ref in r.placed_in}
        )
        settled = tuple(
            text
            for ref in placed
            if (text := settled_sentence(names.of(ref).name, before.get(ref), after.get(ref)))
        )
        picker = ""
        if any(r.outcome is Outcome.HELD and not r.account for r in results):
            from .web import account_picker

            picker = account_picker(self.picker_account_options())
        return UploadResults(
            tuple(results),
            settled,
            newly_lockable(before, after),
            picker,
            self.picker_account_options(),
            guess_note,
        )

    def _with_guesses(self, results: list[FileResult]) -> tuple[list[FileResult], str]:
        """The statements kept and waiting for an account, with what is known about whose each
        is: a row of the one form for each, or for each account of a document of several.

        Nothing is read in here. Where the kept listing cannot be read the files stay kept with
        an empty chooser and the page says that no account could be suggested.
        """
        waiting = [
            r for r in results
            if r.outcome is Outcome.KEPT and r.kind is UploadKind.STATEMENT and not r.account
        ]
        hook = self.bound_config.kept_statements
        names = self._account_names()
        if not waiting or hook is None:
            return results, ""
        try:
            listing = hook()
        except Exception:
            return results, "No account could be suggested for these statements just now."
        by_id = {int(str(item["id"])): item for item in listing}
        resolved: list[FileResult] = []
        for item in results:
            entry = by_id.get(item.artefact) if item in waiting else None
            parts = entry.get("sections") if entry is not None else None
            if entry is None:
                resolved.append(item)
            elif not entry.get("parser"):
                resolved.append(
                    replace(
                        item,
                        unreadable=True,
                        names=names_found_words(entry),
                        preview=preview_html(entry),
                    )
                )
            elif not isinstance(parts, list) or not parts:
                guess = guess_account(entry, listing)
                dry = self._dry_run(item.artefact, guess)
                resolved.append(
                    replace(
                        item,
                        guess=guess,
                        all_held=0 if dry is None else (dry.total if dry.new == 0 else 0),
                        preview=preview_html(entry),
                        dry_run="" if dry is None else dry_run_fold(dry, names, item.artefact),
                        decision="" if dry is None else decision_line(dry),
                    )
                )
            else:
                resolved.extend(self._section_results(item, entry, parts))
        return [self._with_witness(item, listing, by_id, names) for item in resolved], ""

    @staticmethod
    def _with_witness(
        item: FileResult,
        listing: Sequence[Mapping[str, object]],
        by_id: Mapping[int, Mapping[str, object]],
        names: AccountsShown,
    ) -> FileResult:
        """`item` with the sentence that it adds only a second witness, where the account
        guessed for it already holds a statement listing the same days."""
        entry = by_id.get(item.artefact)
        if (
            entry is None
            or item.outcome is not Outcome.KEPT
            or item.unreadable
            or item.guess is None
            or not item.guess.account
        ):
            return item
        parts = entry.get("sections")
        part = (
            next(
                (p for p in parts if isinstance(p, Mapping) and p.get("token") == item.section),
                None,
            )
            if isinstance(parts, list) and item.section
            else None
        )
        if item.section and part is None:
            return item
        return replace(
            item, witness=second_witness_html(listing, entry, part, item.guess.account, names)
        )

    def _dry_run(self, artefact: int, guess: Guess | None) -> MatcherPreview | None:
        """What the matcher would do with a statement's transactions against the account guessed
        for it, one pass that writes nothing; None for no guess, or where it could not be made
        (nothing is then said). It gives the "already held" line and the per-transaction fold
        both, so the statement is resolved once."""
        hook = self.bound_config.preview_kept_statement
        if hook is None or guess is None or not guess.account:
            return None
        try:
            return hook(artefact, guess.account)
        except Exception:
            return None

    @staticmethod
    def _section_results(
        item: FileResult, entry: Mapping[str, object], parts: list[object]
    ) -> list[FileResult]:
        """One result for each account of a document of several that still needs one; a
        document with none left says it is already held."""
        sections = [part for part in parts if isinstance(part, Mapping)]
        held = tuple(sorted({str(part["account"]) for part in sections if part.get("account")}))
        waiting = [part for part in sections if not part.get("account")]
        if not waiting:
            return [replace(item, outcome=Outcome.ALREADY, accounts=held)]
        found = []
        for part in waiting:
            label = str(part.get("label") or "")
            if part.get("refusal"):
                found.append(replace(
                    item, outcome=Outcome.REFUSED, section=str(part["token"]),
                    section_label=label, note=_mask(str(part["refusal"])),
                ))
            else:
                found.append(replace(
                    item, section=str(part["token"]), section_label=label,
                    guess=section_guess(part), preview=preview_html(entry, part),
                ))
        return found

    def statements_assign_each(self, form: Mapping[str, list[str]]) -> bool:
        """Read in each kept statement, or account of one, to the account its own chooser says.

        The press of the one form `_assign_html` draws. A chooser left empty keeps its file and
        asks about it again; one file refused, or doubted, never stops the others. Everything is
        checked before anything is read in, so a field naming a statement that is not kept or an
        account nobody declared reads nothing. A statement or an account of a document that
        already has an account is reported as held, never moved, because a second press (or a
        stale page) must not refile what was filed on purpose.

        Returns False where `form` has none of this form's fields, so the older single-account
        bulk door can answer it.
        """
        asked = [
            (int(found[1] or found[2]), found[3] or "", (values[0] if values else "").strip())
            for key, values in form.items()
            if (found := _CHOOSER.match(key)) is not None
        ]
        if not asked:
            return False
        listing_hook = self.bound_config.kept_statements
        if listing_hook is None or self.bound_config.assign_kept_statement is None:
            self._respond(
                404, self._answer(self._data(notice="Reading statements in is not wired here.")),
                no_store=True,
            )
            return True
        try:
            listing = {int(str(item["id"])): item for item in listing_hook()}
        except Exception as exc:
            self._respond(
                400,
                self._answer(self._data(
                    notice=f"The kept statements could not be read, so nothing was read in: "
                    f"{_mask(str(exc))}"
                )),
                no_store=True,
            )
            return True
        known = self._account_names()
        for ident, section, account in asked:
            entry = listing.get(ident)
            if entry is None or (section and section not in _section_tokens(entry)):
                refusal = f"No kept statement {ident} holds that. Nothing was read in."
            elif account and account not in known:
                refusal = "That is not an account obdi knows. Nothing was read in."
            else:
                continue
            self._respond(400, self._answer(self._data(notice=refusal)), no_store=True)
            return True
        before = self._standings()
        wanted_before = self._wanted_statements()
        results = [
            self._assigned_or_kept(listing[ident], ident, section, account)
            for ident, section, account in sorted(asked)
        ]
        summary = self._summarise(results, before, wanted_before=wanted_before)
        self._respond(200, self._answer(self._data(results=summary)), no_store=True)
        return True

    def statement_dry_run(self, form: Mapping[str, list[str]]) -> None:
        """Answer the press of "Show values" under a statement of the one form with that
        statement's per-transaction list, values shown, for the account chosen for it.

        The press submits the whole form of choosers, so the account is the one chosen beside
        the statement at the moment of pressing. Nothing is read in, and the answer is marked
        as showing values and not kept by the browser.
        """
        asked = (form.get(VALUES_BUTTON) or [""])[0].strip()
        account = (form.get(f"account-{asked}") or [""])[0].strip() if asked.isdigit() else ""
        hook = self.bound_config.preview_kept_statement
        listing_hook = self.bound_config.kept_statements
        if not asked.isdigit() or hook is None or listing_hook is None:
            notice = "That statement could not be found."
        elif not account or account not in self._account_names():
            notice = "Choose an account for that statement first; its list is read against it."
        else:
            try:
                dry = hook(int(asked), account)
                entries = {int(str(e["id"])): e for e in listing_hook()}
            except Exception:
                dry, entries = None, {}
            entry = entries.get(int(asked))
            if dry is None or entry is None or not dry.rows:
                notice = "What reading it in would do could not be worked out for that account."
            else:
                body = values_page_body(
                    dry, self._account_names(), str(entry["origin"]), account
                )
                self._respond(
                    200, render_page("What reading it in would do", body), no_store=True
                )
                return
        self._respond(400, self._answer(self._data(notice=notice)), no_store=True)

    def _assigned_or_kept(
        self, entry: Mapping[str, object], ident: int, section: str, account: str
    ) -> FileResult:
        name = str(entry["origin"])
        kind = UploadKind.STATEMENT
        parts = entry.get("sections")
        part = next(
            (p for p in parts if isinstance(p, Mapping) and p["token"] == section), None
        ) if isinstance(parts, list) and section else None
        label = str(part["label"]) if part is not None else ""
        filed = str(entry["account_ref"])
        whole = "" if filed == UNASSIGNED_ACCOUNT else filed
        held = str(part.get("account") or "") if part is not None else whole
        if held:
            return FileResult(
                name, kind, Outcome.ALREADY, account=held, artefact=ident,
                section=section, section_label=label,
            )
        if not entry.get("parser"):
            return FileResult(
                name, kind, Outcome.KEPT, artefact=ident, unreadable=True,
                names=names_found_words(entry),
            )
        if not account:
            return FileResult(
                name, kind, Outcome.KEPT, artefact=ident, section=section, section_label=label
            )
        return self._read_in(name, ident, account, section=section, label=label)

    def _answer(self, data: BringInData) -> bytes:
        return render_bring_in(data)

    def answer_standings(self) -> dict[str, AccountStanding]:
        """The accounts' standings now, for a door outside this page that settles one of its
        files and answers with this page (`answer_settled`)."""
        return self._standings()

    def answer_settled_words(self, account: str, before: dict[str, AccountStanding]) -> str:
        """What a file settled about `account`, in Bring in's own words, for an answer page that
        is not this one but was reached from it (an import's result)."""
        return settled_sentence(
            self._account_names().of(account).name,
            before.get(account),
            self._standings().get(account),
        )

    def answer_wanted(self) -> tuple[WantedFile, ...] | None:
        """The statements wanted now, for a door outside this page that settles one of its
        files and answers with this page (`answer_settled`)."""
        return self._wanted_statements()

    def answer_settled(
        self,
        artefact: int,
        account: str,
        before: dict[str, AccountStanding],
        counted: str,
        wanted_before: tuple[WantedFile, ...] | None,
    ) -> None:
        """Answer a kept statement given its account, from this page's own form, with this page:
        what it settled and covered in the results at the top and what is still wanted beneath,
        so the next file is one press away and the old answer page is not where the person ends
        up. `counted` is the importer's own words for what it read."""
        filename = f"statement {artefact}"
        hook = self.bound_config.kept_statements
        if hook is not None:
            with contextlib.suppress(Exception):
                for entry in hook():
                    if int(str(entry["id"])) == artefact:
                        filename = str(entry.get("origin") or filename)
        placed = FileResult(
            filename, UploadKind.STATEMENT, Outcome.PLACED, account=account, artefact=artefact,
            counted=counted,
        )
        summary = self._summarise([placed], before, wanted_before=wanted_before)
        self._respond(200, self._answer(self._data(results=summary)), no_store=True)

    def _place(self, payload: bytes, filename: str, account: str) -> FileResult:
        name = filename or "upload"
        if upload_kind(name, payload) is UploadKind.STATEMENT:
            return self._place_statement(payload, name, account)
        return self._hold_export(payload, name, account)

    def _place_statement(self, payload: bytes, name: str, account: str) -> FileResult:
        config = self.bound_config
        kind = UploadKind.STATEMENT
        keeper = config.keep_statement
        if keeper is None:
            return FileResult(name, kind, Outcome.REFUSED, note="Statements are not kept here.")
        shape = self._read_shape(payload, name, mask=True, columns=False)
        if not (shape.readable and shape.line_count):
            return FileResult(
                name,
                kind,
                Outcome.REFUSED,
                note="It could not be read as a PDF with text in it, so it was not kept.",
            )
        artefact, was_new = keeper(payload, name)
        if not artefact:
            return FileResult(name, kind, Outcome.REFUSED, note="It could not be kept.")
        twin: Mapping[str, object] = {} if was_new else self._kept_entry(artefact)
        twin_name = str(twin.get("origin") or "")
        twin_day = str(twin.get("fetched_at") or "")[:10]
        held_under = str(twin.get("account_ref") or UNASSIGNED_ACCOUNT)
        if twin_name and held_under != UNASSIGNED_ACCOUNT:
            return FileResult(
                name, kind, Outcome.ALREADY, account=held_under, artefact=artefact,
                twin_name=twin_name, twin_day=twin_day,
            )
        if not account:
            return FileResult(
                name, kind, Outcome.KEPT, artefact=artefact,
                twin_name=twin_name, twin_day=twin_day,
            )
        return self._read_in(name, artefact, account)

    def _read_in(
        self, name: str, artefact: int, account: str, *, section: str = "", label: str = ""
    ) -> FileResult:
        """Read a kept statement, or one account of a kept document of several, in to `account`,
        unless assigning it raises a doubt the owner has to see first. One refusal is that file's
        alone: it is reported against it and stays kept, waiting for an account."""
        config = self.bound_config
        kind = UploadKind.STATEMENT
        base = FileResult(
            name, kind, Outcome.KEPT, account=account, artefact=artefact,
            section=section, section_label=label,
        )
        if section:
            review_section = config.review_statement_section
            assign_section = config.assign_statement_section
            review = (
                (lambda: review_section(artefact, section, account)) if review_section else None
            )
            assign = (
                (lambda: assign_section(artefact, section, account)) if assign_section else None
            )
        else:
            review_whole = config.review_kept_statement
            assign_whole = config.assign_kept_statement
            review = (lambda: review_whole(artefact, account)) if review_whole else None
            assign = (lambda: assign_whole(artefact, account)) if assign_whole else None
        if review is not None:
            try:
                doubt = review()
            except Exception:
                doubt = None
            if doubt is not None:
                return replace(base, outcome=Outcome.CONFIRM)
        if assign is None:
            return base
        try:
            outcome = assign()
        except Exception as exc:
            return replace(base, outcome=Outcome.REFUSED, note=_mask(str(exc)))
        if " read by " not in outcome:
            return replace(base, outcome=Outcome.REFUSED, note=_mask(outcome))
        return replace(base, outcome=Outcome.PLACED, counted=outcome)

    def _kept_entry(self, artefact: int) -> Mapping[str, object]:
        """A kept statement's line in the kept listing, or nothing where the listing cannot say."""
        hook = self.bound_config.kept_statements
        if hook is None:
            return {}
        try:
            entries = hook()
        except Exception:
            return {}
        return next((e for e in entries if int(str(e["id"])) == artefact), {})

    def _hold_export(self, payload: bytes, name: str, account: str) -> FileResult:
        kind = UploadKind.EXPORT
        if self.bound_config.preview_upload is None:
            return FileResult(name, kind, Outcome.REFUSED, note="Exports are not read here.")
        if len(payload) > EXPORT_LIMIT:
            return FileResult(
                name, kind, Outcome.REFUSED, note="Bank exports are small; this is not one."
            )
        return FileResult(
            name, kind, Outcome.HELD, account=account, token=self._stash(payload, name)
        )


__all__ = [
    "BringInData",
    "BringInPages",
    "Evidence",
    "FileResult",
    "Outcome",
    "UploadResults",
    "render_bring_in",
]
