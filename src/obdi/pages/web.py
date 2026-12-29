"""A small web interface for connecting banks, usable from a phone.

The quarterly re-authorisation is a manual chore by regulation, so the only
thing left to improve is how unpleasant it is. Doing it from a phone means the
bank's own app handles authentication - biometrics rather than typing a
password into a desktop browser and juggling a second factor.

This works because the OAuth redirect is a BROWSER event. The provider never
connects inbound; it sends the browser somewhere. So the whole flow needs only
a page your phone can reach: a loopback-bound service fronted by anything that
gives it a trusted certificate on a privately reachable hostname, with nothing
published to the internet.

Three routes:

    GET /           connections and their consent clocks, and a way to add one
    GET /connect    mint a state, send the browser to the bank
    GET /callback   verify the state, exchange the code, save the connection

The `state` parameter is not decoration. It carries which connection is being
authorised through a redirect this service does not control, and it is verified
on return so that a code cannot be replayed into an unexpected connection.
"""

from __future__ import annotations

import contextlib
import html
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from contextvars import Token
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_urlsafe
from typing import NewType, Protocol
from urllib.parse import ParseResult, parse_qs, quote, urlparse

from ..analysis import entity_actions
from ..analysis.categorise import GROUP_STEPS
from ..analysis.commitments import ACT_CONFIRM, ACT_DISMISS, ACT_END, ACT_PRICE, ACT_RESTORE
from ..analysis.commitments import ACT_EDIT as COMMITMENT_EDIT
from ..analysis.commitments import ACT_REMOVE as COMMITMENT_REMOVE
from ..analysis.commitments import ACT_UNDO as COMMITMENT_UNDO
from ..analysis.entities import EntitiesView, EntityPage, RuleTrial
from ..analysis.free_position import FreeFigures
from ..analysis.goals import ACT_ADD, ACT_EDIT, ACT_REMOVE, GoalsView
from ..analysis.recurring import RecurringFindings
from ..analysis.this_month import MonthNote, ThisMonth
from ..core.classification import redact_summary
from ..core.errors import DataError
from ..core.logs import say
from ..core.masking import MASKED_TOTAL, mask_text
from ..core.models import Transaction
from ..core.namespaces import (
    QUEUE_KINDS,
    UNASSIGNED_ACCOUNT,
    result_kind,
    validate_canonical_name,
    validate_connection_name,
)
from ..core.page_times import instant_of, instant_text
from ..core.page_words import (
    ARTEFACT_MOVED,
    ARTEFACT_REBUILT,
    MOVE_ARTEFACT,
    REBUILD_ARTEFACT,
    SECTION_MOVED,
)
from ..core.plural import plural, word
from ..core.secrets import SecretError, read_secret
from ..core.timings import Timings
from ..export.actual_audit import (
    NAMED_DIFFERENCES as _AUDIT_NAMED_DIFFERENCES,
)
from ..export.actual_audit import (
    WORDED_DIFFERENCES as _AUDIT_WORDED_DIFFERENCES,
)
from ..export.actual_audit import (
    audit_has_differences as _audit_has_differences,
)
from ..export.actual_audit import (
    count_of as _count_of,
)
from ..export.actual_push import NothingQueued, valid_progress
from ..export.actual_verdict import APPLIER_STALE_SECONDS
from ..export.orphan_plan import align_plan, counts_from_audit, removal_split
from ..ingest.accounts import AccountRecord, ArchiveOutcome
from ..ingest.asked_coverage import Hole, describe_spans
from ..ingest.attended_fetch import PRESS_KIND, PressRefused
from ..ingest.connections import ConnectionStore, build_connection
from ..ingest.doctor import shape_problems
from ..ingest.identifier_records import IdentifierEntry
from ..ingest.pipeline import MatcherPreview
from ..ingest.providers.truelayer import build_auth_link, exchange_code
from ..ingest.space_binding import NOTHING_TO_DO, RETRY_NOTE, WHAT_HAPPENS_NEXT, SpacesPress
from ..ingest.space_windows import RANGE_REFUSAL_MARK
from ..ingest.spaces import RECOVERY_BOUND, ArchiveNote
from ..ingest.split_records import Split
from ..ingest.statement_extraction import not_yet_extracted_words
from ..ingest.statement_shape import ShapeReport
from ..ingest.store import Store
from ..ingest.upload_script import UPLOAD_SCRIPT
from ..read.account_names import AccountShown, AccountsShown, accounts_shown, code_html
from ..read.alerts import consent_rung
from ..read.balance_chart import BalanceChart
from ..read.coverage_timeline import AccountTimeline
from ..read.fetch_gaps import FetchReport
from ..read.fetch_marks import MarkSet, MarkWorld
from ..read.known_accounts import DeclareOutcome, KnownAccounts, ParentOutcome, ParentPlan
from ..read.ledger import LedgerData
from ..read.overview import Overview
from ..read.position import Position
from ..verify.coverage import DoubtReport, SourceCoverage
from ..verify.period_reconciliation import PeriodReport
from ..verify.reader_findings import Findings, findings_html, findings_of
from ..verify.review_flags import FlagQueue, Outcome
from ..verify.standing_data import AccountStanding
from ..verify.statement_listing_measure import StatementListingReport
from ..verify.statement_sections import section_token
from . import values_sitting, web_actual_categories
from .bind_form import bind_form
from .callback import render_page
from .navigation import answering, current_route, page_name
from .statement_listing_page import statement_listing_html
from .web_accounts import (
    DOUBT_ACK_FIELD,
    NEW_ACCOUNT_FIELD,
    AccountPages,
    doubt_token,
    submit_button,
)
from .web_balance_chart import BalanceChartPages
from .web_bring_in import BringInPages
from .web_coverage_timeline import CoverageTimelinePages
from .web_destinations import DestinationPages
from .web_empty import (
    EmptyPlan,
    check_empty_post,
    empty_result_row,
    plan_from_audit,
)
from .web_entity import EntityPages
from .web_flags import FlagPages
from .web_goals import GoalPages
from .web_ledger import LedgerPages
from .web_marker import marker_result_row
from .web_overview import overview_html
from .web_position import PositionPages
from .web_prune import (
    RUN_AN_AUDIT_FIRST,
    STAY_REASONS,
    PruneRefused,
    check_prune_post,
)
from .web_recurring import RecurringPages
from .web_scheduler import scheduler_row
from .web_sections import (
    HOME_LINK,
    HookTimer,
    SectionPages,
    referring_page,
    system_strip_html,
    way_back,
)
from .web_set_aside import SetAsidePages
from .web_statements import refile_form
from .web_this_month import ThisMonthPages
from .web_transfer_skips import relinked_pairs_block, skipped_pairs_block

#: A basename that has been through `_scratch_name` and is therefore safe to
#: join onto a directory. The point is not the sanitising - that already
#: existed - but that nothing MADE anyone use it: `Path(scratch) / filename`
#: stayed an ordinary expression which any future edit could write again, and
#: which no test could catch, because what it produces is a path rather than a
#: failure.
#:
#: The alternative was tainting every value arriving from the web layer. A
#: durability review costed that at ~95 edits across five files and established
#: that it would not have caught this bug anyway: a NewType taint permits
#: `Path(scratch) / tainted`, which is the shipped fault exactly. Narrowing the
#: one function that owns the join covers every route to it, including routes
#: nobody has written yet, for ten lines.
ScratchName = NewType("ScratchName", str)


def _in_scratch(scratch: str, name: ScratchName) -> Path:
    """The only way a name becomes a path inside the scratch directory.

    Trivial by design. Its whole value is the type of its second argument, which
    is why it exists rather than the join being written inline.
    """
    return Path(scratch) / name


def _scratch_name(filename: str) -> ScratchName:
    """A safe basename for a file we are about to write to a scratch dir.

    An uploaded name is data from elsewhere and must never decide WHERE
    bytes land. Choosing a folder sends every name with its path attached,
    so joining the name onto a directory asked for a write into a
    subdirectory that does not exist - the whole page failed, and from
    outside that looked like the server going away. The same join would
    honour a name that walked upwards out of the scratch directory
    entirely.

    Only the last component survives, separators of both kinds are
    treated as separators regardless of platform, and a name that is
    nothing but separators or dots yields a plain default rather than
    something that resolves anywhere surprising. The ORIGINAL name is
    still what gets recorded against the artefact - it is meaningful as a
    fact about the document, and meaningless as a path.
    """
    last = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = last.strip().strip(".")
    return ScratchName(cleaned or "statement.pdf")


def _report_slow_route(method: str, route: str, seconds: float) -> None:
    """Any route slower than the threshold names itself in the log.

    Route-level for EVERY page, hook-level only on the index: the 40s
    index taught that a slow page invisible outside its own render is
    diagnosed by guesswork, but blanket fine-grained instrumentation is
    noise - one line per slow request is the proportionate net. The
    index additionally prints its per-hook breakdown, so a slow / gets
    two lines that agree.
    """
    threshold = float(os.environ.get("OBDI_WEB_SLOW_RENDER_SECS", "2.0"))
    if seconds >= threshold:
        say(
            "web.slow",
            method=method,
            route=route,
            seconds=f"{seconds:.2f}",
            threshold=f"{threshold:.2f}",
        )


# A person walking to another room mid-authorisation is normal; a state hanging
# around for hours is not.
STATE_LIFETIME = timedelta(minutes=30)


@dataclass
class PendingAuthorisation:
    connection_name: str
    created_at: datetime


class AuthorisationSession:
    """Tracks in-flight authorisations, keyed by their state parameter."""

    def __init__(self) -> None:
        self._pending: dict[str, PendingAuthorisation] = {}

    def begin(self, connection_name: str, *, now: datetime | None = None) -> str:
        moment = now or datetime.now(UTC)
        # Evict on the way in. /connect needs no authentication, so anything
        # that can reach it could mint states indefinitely - and abandoned
        # authorisations accumulate in ordinary use too, since starting one and
        # not finishing it is common. Without this the process grows for as
        # long as it runs.
        self._evict_expired(moment)
        state = token_urlsafe(24)
        self._pending[state] = PendingAuthorisation(
            connection_name=connection_name, created_at=moment
        )
        return state

    def _evict_expired(self, now: datetime) -> None:
        expired = [
            state
            for state, pending in self._pending.items()
            if now - pending.created_at > STATE_LIFETIME
        ]
        for state in expired:
            del self._pending[state]

    def peek(self, state: str) -> str:
        """The connection name behind a state, WITHOUT consuming it.

        A refused authorisation should still be attributable to the
        connection it was for, but reading that name must not spend the
        state: the person may retry the same link, and a consumed state
        would then be refused as forgery.
        """
        pending = self._pending.get(state)
        return pending.connection_name if pending is not None else ""

    def claim(self, state: str, *, now: datetime | None = None) -> str:
        """Consume a state and return its connection name.

        Single use: a state that has been redeemed cannot be redeemed again,
        so a code replayed from a browser history cannot rebind a connection.
        """
        pending = self._pending.pop(state, None)
        if pending is None:
            raise KeyError("unknown or already-used state")
        if (now or datetime.now(UTC)) - pending.created_at > STATE_LIFETIME:
            raise KeyError("this authorisation took too long and has expired")
        return pending.connection_name

    def __len__(self) -> int:
        return len(self._pending)


class UploadSession:
    """Uploaded bytes held between preview and confirm, keyed by token.

    Same shape as AuthorisationSession and for the same reason: the walk
    from preview to confirm crosses two requests, and abandoned uploads
    must not accumulate for as long as the process lives.
    """

    LIFETIME = timedelta(minutes=15)

    #: How many finished uploads are remembered by token, newest kept.
    REMEMBERED = 200

    def __init__(self) -> None:
        self._pending: dict[str, tuple[bytes, str, datetime, bool]] = {}
        self._landed: dict[str, tuple[str, str, datetime]] = {}
        self._results: dict[str, tuple[dict[str, object], datetime]] = {}

    def mark_landed(self, token: str, filename: str, account: str) -> None:
        """Remember that the import held under `token` went through.

        Pressing Import consumes the stash, so reloading the answer re-sends a token nothing
        holds. Without this record the reload said only that the upload had expired, which a
        person who had just imported cannot tell from an import that never happened.
        """
        self._landed[token] = (filename, account, datetime.now(UTC))
        while len(self._landed) > self.REMEMBERED:
            del self._landed[next(iter(self._landed))]

    def landed(self, token: str) -> tuple[str, str, datetime] | None:
        """(file name, account, when) of an import that went through under `token`."""
        return self._landed.get(token)

    def keep_result(self, result: dict[str, object]) -> str:
        """Hold an import's answer, so its values can be shown by a later press.

        The answer page is masked, and the press that shows values comes back with this token
        instead of recomputing the comparison from rows that have since changed. Read without
        being consumed, because the page can be asked again; it lapses with the stash.
        """
        now = datetime.now(UTC)
        for token in [t for t, (_, made) in self._results.items() if now - made > self.LIFETIME]:
            del self._results[token]
        token = token_urlsafe(16)
        self._results[token] = (result, now)
        return token

    def result(self, token: str) -> dict[str, object] | None:
        """The answer held under `token`, or None where there is none or it has lapsed."""
        held = self._results.get(token)
        if held is None or datetime.now(UTC) - held[1] > self.LIFETIME:
            return None
        return held[0]

    def stash(self, payload: bytes, filename: str, *, doubted: bool = False) -> str:
        """`doubted` rides the stash so the CONFIRM can enforce the
        wrong-destination override server-side - a checkbox the browser
        merely requires is decoration, and the misfile this guards against
        happened on a phone at 22:51."""
        now = datetime.now(UTC)
        expired = [
            token
            for token, (_, _, created, _) in self._pending.items()
            if now - created > self.LIFETIME
        ]
        for token in expired:
            del self._pending[token]
        token = token_urlsafe(16)
        self._pending[token] = (payload, filename, now, doubted)
        return token

    def peek(self, token: str) -> tuple[bytes, str]:
        """The held file, left in place. KeyError where there is none or it has lapsed."""
        payload, filename, created, _ = self._pending[token]
        if datetime.now(UTC) - created > self.LIFETIME:
            raise KeyError("upload expired - upload the file again")
        return payload, filename

    def claim(self, token: str) -> tuple[bytes, str, bool]:
        payload, filename, created, doubted = self._pending.pop(token)
        if datetime.now(UTC) - created > self.LIFETIME:
            raise KeyError("upload expired - upload the file again")
        return payload, filename, doubted


def _parse_multipart_files(
    content_type: str, body: bytes
) -> tuple[list[tuple[bytes, str]], dict[str, str]]:
    """EVERY file in a multipart form, plus the text fields.

    Minimal on purpose: our own form, not a general parser. Parts carrying
    a filename are files, in the order the browser sent them; parts with a
    plain name are fields.

    All of them rather than the first, because keeping statements is a PURE
    upload step - no destination to choose, nothing imported, no preview to
    verify against - so a dozen documents at once carries none of the risk
    that keeps the import flow to one file at a time.
    """
    marker = "boundary="
    if marker not in content_type:
        raise ValueError("not a multipart upload")
    boundary = content_type.split(marker, 1)[1].split(";")[0].strip().strip('"')
    delimiter = b"--" + boundary.encode()
    files: list[tuple[bytes, str]] = []
    fields: dict[str, str] = {}
    for part in body.split(delimiter):
        header_end = part.find(b"\r\n\r\n")
        if header_end == -1:
            continue
        headers = part[:header_end].decode("utf-8", "replace")
        content = part[header_end + 4 :]
        if content.endswith(b"\r\n"):
            content = content[:-2]
        if "filename=" in headers:
            filename = (
                headers.split("filename=", 1)[1].split("\r\n")[0].strip().strip('"')
            )
            # A file input with nothing chosen still sends an empty part.
            if filename or content:
                files.append((content, filename))
        elif 'name="' in headers:
            name = headers.split('name="', 1)[1].split('"')[0]
            fields[name] = content.decode("utf-8", "replace").strip()
    return files, fields


def _parse_multipart(
    content_type: str, body: bytes
) -> tuple[bytes, str, dict[str, str]]:
    """The FIRST file and the text fields.

    The shape the import flow wants: it takes one file at a time so the
    preview can verify it against the destination chosen beforehand.
    """
    files, fields = _parse_multipart_files(content_type, body)
    if not files:
        raise ValueError("no file found in the upload")
    payload, filename = files[0]
    return payload, filename or "upload.csv", fields


@dataclass(frozen=True)
class ExtendableAccount:
    """One provider account whose history window can be pushed further back."""

    connection: str
    provider_ref: str
    display: str
    earliest: date | None
    #: How far back a window has ALREADY been asked for, held data or not.
    #: This is what lets repeated presses on an empty account keep walking
    #: back instead of re-asking the same span forever.
    probed_back_to: date | None = None
    #: One advisory line about the authentication window ("likely OPEN, 3 min
    #: left" / "closed - re-authorise"). Never a gate: the provider is the
    #: authority, this just saves spending a call to learn the obvious.
    auth_note: str = ""
    #: Where the provider stopped granting, once found to the day. When set,
    #: probing is DE-EMPHASISED (folded away), not prohibited - the boundary
    #: was observed, and observations can be re-tested.
    boundary: date | None = None
    #: The canonical id this account currently resolves to, and whether that
    #: is still the source-qualified fallback - unbound accounts get a bind
    #: form right in their row, because naming things should not need a shell.
    canonical: str = ""
    unbound: bool = False
    #: The forward edge: how recent the asked coverage runs (latest `to=`
    #: across landed windows) and when the last payload landed. This is what
    #: makes a quietly-stopped scheduler VISIBLE - held transactions age
    #: silently, but "covered to" falling behind today is unambiguous.
    covered_to: date | None = None
    last_landed: str = ""
    #: The oldest day any landed ask named, and the days inside the span from
    #: there to `covered_to` that no landed ask covered (`asked_coverage` owns
    #: the rule). A hole is what "covered to" alone cannot say.
    covered_from: date | None = None
    holes: tuple[Hole, ...] = ()


class AssignKeptStatement(Protocol):
    """Give a kept statement its account and read it in.

    A doubt about whose the statement is stops it unless `doubt_acknowledged`.
    """

    def __call__(
        self, artefact_id: int, account_id: str, *, doubt_acknowledged: bool = False
    ) -> str: ...


class AssignStatementSection(Protocol):
    """The same for one account of an "all accounts" statement."""

    def __call__(
        self,
        artefact_id: int,
        section_key: str,
        account_id: str,
        *,
        doubt_acknowledged: bool = False,
    ) -> str: ...


#: The fields a request names its account by: the picked one, and the typed one.
_ACCOUNT_FIELDS = ("account", "account_other", NEW_ACCOUNT_FIELD)

#: The field that carries the page an upload came from, from press to press, so the answer at the
#: end leads back there (`_answer_back`).
BACK_FIELD = "back"


def _back_field(back: str) -> str:
    """The hidden input that carries `back` onward, nothing where it is the default."""
    return f'<input type="hidden" name="{BACK_FIELD}" value="{html.escape(back)}">' if (
        back != "/import"
    ) else ""


def _asked(fields: Mapping[str, str], names: tuple[str, ...]) -> dict[str, str]:
    """The named fields a request actually carried, to be posted back as asked."""
    return {name: fields[name] for name in names if name in fields}


@dataclass(frozen=True)
class Report:
    """A report as text, and how many faults it names.

    The page that shows several reports folds each closed, and opens the one a fault is in.
    `faults` is None for a report that measures and judges nothing, or that cannot say.
    """

    text: str
    faults: int | None = None


@dataclass
class WebConfig:
    client_id: str
    #: Either the value itself, or a callable that fetches it. The callable
    #: form is what production uses, and it is the fix for a failure observed
    #: live: the secret is used only at code exchange, a handful of times a
    #: quarter, so caching it at startup buys nothing - and it made a rotation
    #: invisible, with the new value on disk approved by every fresh process
    #: while the serving one kept the old value in memory. Reading at USE makes
    #: rotation atomic with the write, and no restart choreography exists to
    #: get wrong.
    client_secret: str | Callable[[], str]
    redirect_uri: str
    connection_store: ConnectionStore
    #: Called with the connection name and the AUTHORISER'S address the moment
    #: fetch deep history while the strong customer authentication is still
    #: fresh. Injected rather than imported so this module keeps knowing nothing
    #: about stores and providers - and so a test can prove the callback fires
    #: without a database or a bank. Returning False makes the page say plainly
    #: that no backfill ran, rather than implying one did.
    start_backfill: Callable[[str, str | None], bool] | None = None

    #: Whether a bank provider is configured at all. False makes the page SAY that
    #: bank authorisation is unavailable rather than quietly omitting the way in.
    #: A missing section reads as a fault, and somebody acts on that reading by
    #: restarting things that were never wrong - so the difference between "this
    #: deployment does not do banks" and "the bank part is broken today" has to be
    #: on the page. Defaults True, so every existing caller keeps the behaviour it
    #: was written against and only a deployment that deliberately configured no
    #: provider passes False.
    bank_authorisation: bool = True

    #: Ran between the connect click and the redirect to the bank, returning
    #: human-readable concerns; empty means clear. Injected like the backfill
    #: hook, so this module stays ignorant of doctors and providers and a test
    #: can exercise the fork without a network. The expensive failure this
    #: prevents is a completed bank login whose single-use code burns against a
    #: credential that could never exchange it.
    preflight: Callable[[], list[str]] | None = None
    #: Returns per-account coverage rows for the homepage, so "did the backfill
    #: work, and how far back?" is answered where the person already is instead
    #: of in a shell. Injected like the others; None hides the section.
    holdings: Callable[[], list[SourceCoverage]] | None = None
    #: Cross-witness staleness warnings (already described, evidence and all):
    #: a scheduled feed proven behind by another witness's newer rows for the
    #: same account. Rendered above the holdings so a stuck feed cannot hide
    #: behind a quiet-looking coverage bar.
    feed_warnings: Callable[[], list[str]] | None = None
    #: Accounts whose history can be extended from the page, and the hook that
    #: performs one extension. Injected like everything else. Each extension is
    #: a real person pressing a real button - the forwarded address rides along
    #: as the attended declaration, which is what makes button-driven probing
    #: legitimately exempt from the unattended cap rather than a workaround.
    extendables: Callable[[], list[ExtendableAccount]] | None = None
    extend_window: Callable[..., str] | None = None
    #: The raw-evidence browser: a listing of landed artefacts, and per-id
    #: detail carrying static circumstances beside computed shape. Injected
    #: like every other hook; the page renders whatever dictionaries arrive,
    #: so the analysis lives beside the store, not in the HTML.
    artefact_index: Callable[[], list[dict[str, object]]] | None = None
    #: Keep an uploaded statement as evidence before an account is
    #: chosen - the exports worth keeping most are the ones that
    #: cannot be fetched twice.
    #: Returns the artefact id and whether this upload CREATED it.
    #: Both, because a statement already held is a different outcome
    #: from one newly kept, and reporting them identically hides the
    #: answer to the question a person re-uploading actually has.
    keep_statement: Callable[[bytes, str], tuple[int, bool]] | None = None
    #: Which of these digests the store already holds. Lets a browser ask
    #: before sending: the answer costs 64 characters where the file costs
    #: megabytes, which on a slow uplink is the difference between minutes
    #: and seconds.
    statement_digests_held: Callable[[set[str]], set[str]] | None = None
    #: A kept statement's filename and bytes, by artefact id.
    statement_payload: Callable[[int], tuple[str, bytes] | None] | None = None
    #: A kept statement's shape and what its reader found, from its stored extraction, never
    #: from the file: (artefact id, whether to mask, the account a section key is assigned to,
    #: the account a document read whole is filed under) to the shape's description without a
    #: file name and the reader's findings, or None where the statement has no extraction at the
    #: current version yet. Unwired, the shape page reads the bytes, as it did before extractions
    #: were stored.
    kept_statement_view: (
        Callable[[int, bool, Callable[[str], str], str], tuple[str, Findings] | None] | None
    ) = None
    #: Give a kept statement its account and read it in. Separate from
    #: keeping, because deciding whose a document is and deciding what
    #: it says are different acts, and only one of them can be undone.
    assign_kept_statement: AssignKeptStatement | None = None
    #: Give ONE account of a kept "all accounts" statement its account and read
    #: that section in: (artefact id, section key, account) to the outcome.
    assign_statement_section: AssignStatementSection | None = None
    #: The doubt assigning would raise, with the matcher's dry run beside it,
    #: asked without writing anything: (artefact id, account) for a statement,
    #: (artefact id, section key, account) for a section. None is no doubt.
    review_kept_statement: Callable[[int, str], DoubtReport | None] | None = None
    review_statement_section: Callable[[int, str, str], DoubtReport | None] | None = None
    #: How the matcher would resolve a kept statement's transactions against an account, counted
    #: and not done: (artefact id, account) to the counts, or None where the statement cannot be
    #: read or is not a kept statement.
    preview_kept_statement: Callable[[int, str], MatcherPreview | None] | None = None
    #: Every kept statement, with no cap: id, origin (file name), fetched_at,
    #: account_ref, and the name of the parser that reads it (None when none does).
    kept_statements: Callable[[], list[dict[str, object]]] | None = None
    #: How many statements are kept for one account (filed under it, or sections of all-accounts
    #: documents assigned to it): the count on the account's page that leads to its own list.
    kept_statement_count: Callable[[str], int] | None = None
    #: Each account's note on its declared terms as of a day, by account
    #: (`account_about.row_notice`), for the quiet flag on its row of Today. Accounts with nothing
    #: to note are absent.
    account_term_notes: Callable[[date], Mapping[str, str]] | None = None
    #: Which artefact ids are kept statements, without reading any of them.
    kept_statement_ids: Callable[[], set[int]] | None = None
    artefact_detail: Callable[..., dict[str, object] | None] | None = None
    #: Correct one artefact's landed account (the mis-tapped destination
    #: remedy). Takes (artefact_id, new_account_ref); returns the old ref,
    #: or None for an unknown artefact.
    refile_artefact: Callable[[int, str], str | None] | None = None
    #: Move one assigned section of a kept "all accounts" statement, with the rows it read in, to
    #: another account: (artefact id, section key or token, account) to the account it was under.
    #: A refusal is a `DataError`.
    move_statement_section: Callable[[int, str, str], str] | None = None
    #: What recurs in the transactions held (`recurring.find_recurring` over every account),
    #: judged against today: the Recurring page's one read.
    recurring_data: Callable[[], RecurringFindings] | None = None
    #: One press on the Recurring page: (the action, the form it sent) to the sentence that says
    #: what was done. A refusal is a `CommitmentRefused`.
    recurring_act: Callable[[str, dict[str, list[str]]], str] | None = None
    #: Where each goal stands against the held position (`analysis.goals`): the Goals page's one
    #: read.
    goals_data: Callable[[], GoalsView] | None = None
    #: One press on the Goals page: (the action, the form it sent) to the sentence that says what
    #: was done. A refusal is a `GoalRefused`.
    goals_act: Callable[[str, dict[str, list[str]]], str] | None = None
    #: Every counterparty name held with its transactions, and the entities made from them, with
    #: what the rules propose from the names under none: the Entities page's one read.
    entities_data: Callable[[], EntitiesView] | None = None
    #: One press on the Entities page: (merge, split, or rename; the form it sent) to the
    #: sentence that says what was done. A refusal is an `EntityRefused`.
    entities_act: Callable[[str, dict[str, list[str]]], str] | None = None
    #: One entity's page (`entities.EntityPage`) by its id, or None where no entity has it: the
    #: entity page's one read.
    entity_page: Callable[[int], EntityPage | None] | None = None
    #: What keeping a rule would attach, worked out and written nowhere: (entity id, kind, words)
    #: to the names it would attach. A rule that could not be kept is an `EntityRefused`.
    entity_trial: Callable[[int, str, str], RuleTrial] | None = None
    #: The fetch-attempt ledger: every ask made of a provider, refused or
    #: landed, plus per-account call counts over the last day. The probing
    #: workflow is press, read, decide - and deciding needs this without a
    #: shell.
    attempts_index: Callable[[], dict[str, object]] | None = None
    #: The standing cross-source review: per-account agreement outlines,
    #: contradicted missing months, and transposition alarms - the
    #: import-page verdicts, browsable after a bulk import session.
    agreement_report: Callable[[], dict[str, object]] | None = None
    #: One press, walked as far as the provider allows: attended because the
    #: person is present and waiting, honest because it stops the moment the
    #: provider says stop and never replays unattended.
    extend_max: Callable[..., str] | None = None
    #: Start one connection's routine pull as an attended press, in the
    #: background: (connection, requester address) to what was started, or a
    #: PressRefused saying why nothing was. None hides every press.
    fetch_now: Callable[[str, str | None], str] | None = None
    #: Starling Spaces that existed once and do not exist now, recovered from
    #: the movements they made. REPORT ONLY - reading this changes nothing,
    #: which is what lets the page be opened without deciding anything.
    historical_spaces: Callable[[], list[dict[str, object]]] | None = None
    #: Declare the recovered Spaces as accounts and bind their categories.
    #: Separate from the report on purpose: this one writes accounts into a
    #: store of real financial history, and the first run of the recovery
    #: offered the live current account as a deleted Space. Returns what it did.
    declare_spaces: Callable[[], SpacesPress] | None = None
    #: The merged layer summarised per account - the same computed-shape
    #: analysis as an artefact, over what the store believes after matching.
    account_shape: Callable[..., dict[str, object] | None] | None = None
    #: Bind a provider account to a canonical name from the page: the map
    #: entry plus label moves across every layer. Returns a summary line.
    bind_account: Callable[..., str] | None = None
    #: Facts the pulls have LEARNT per connection (accepted windows, SCA
    #: window length, history boundaries) - a stricter bank shows up here as
    #: different numbers, not as a surprise.
    provider_knowledge: Callable[[], list[dict[str, object]]] | None = None
    #: Starling's presence: a first-party token is not an OAuth connection,
    #: so without this the configured-and-pulling Starling account was
    #: entirely invisible on the page that lists banks.
    starling_status: Callable[[], dict[str, object] | None] | None = None
    #: Every account as a page shows it (`account_names`): the name he gave it, else the
    #: provider's, with the reference beside. The id is the query key, not the thing a person
    #: recognises.
    account_names: Callable[[], AccountsShown] | None = None
    #: Per-account timeline marks (boundary/probed/covered, iso dates) for
    #: the holdings strips - the axis and segments render in the page, the
    #: dates come from the store.
    account_timelines: Callable[[], dict[str, dict[str, str]]] | None = None
    #: File imports from the page: preview parses WITHOUT landing (a wrong
    #: file inspected costs nothing); confirm lands through the same
    #: import_file as the CLI, so the two routes cannot drift.
    preview_upload: Callable[..., dict[str, object]] | None = None
    #: Returns either a plain summary string, or a dict with "summary" and
    #: structured "agreements" (Agreement.outline() entries) - the page
    #: renders whichever shape it is handed.
    confirm_upload: Callable[..., str | dict[str, object]] | None = None
    #: The provider id an existing connection goes through, for pinning the
    #: bank picker on reconnects - the wrong bank should not be one tap away.
    pinned_providers: Callable[[str], str | None] | None = None
    #: Queue a push to Actual (returns a summary line) and read the latest
    #: applier results - the file-queue boundary rendered as a button and a
    #: status list, so the budget sync needs neither a shell nor ansible.
    push_actual: Callable[[], str] | None = None
    actual_status: Callable[[], list[dict[str, object]]] | None = None
    #: Per-account sync fates for the roster: syncing / provision / unnamed.
    actual_roster: Callable[[], list[dict[str, object]]] | None = None
    #: Envelopes queued but not yet picked up by the applier.
    actual_queue: Callable[[], list[dict[str, object]]] | None = None
    #: Queue a read-only audit: the applier reads Actual back and reports.
    audit_actual: Callable[[], str] | None = None
    #: Queue a write of the sync marker alone: no store rows are read or moved.
    marker_actual: Callable[[], str] | None = None
    #: Whether this instance has been told which Actual budget to sync with. Unwired reads as
    #: configured, so a deployment that never wired it keeps its buttons.
    actual_configured: Callable[[], bool] | None = None
    #: The sync history behind the homepage's newest handful. Either the
    #: bare list of results, or a mapping of {"results", "total",
    #: "unreadable"} - the reading side caps and skips, and a page can
    #: only state a denominator it is handed.
    actual_history: (
        Callable[[], list[dict[str, object]] | dict[str, object]] | None
    ) = None
    #: The audit's action arm: delete provably-ours orphaned imports. Called
    #: bare for a prune with no counts to confirm, and with `clear_empty` or
    #: `confirmed` (Actual account id -> rows the person was shown) otherwise.
    prune_actual: Callable[..., str] | None = None
    #: Queue the one job that brings Actual into line (push, audit, removal, push, audit),
    #: called with `scope` and `confirmed` as `web_prune.align_plan` judged them from the
    #: newest audit. Raises ValueError, with a sentence the page shows, when it refuses to queue.
    align_actual: Callable[..., str] | None = None
    #: Queue a count of the categories Actual would take from obdi (called with None), or the
    #: sending of them, called with the most transactions that may change.
    categories_actual: Callable[[int | None], str] | None = None
    #: Empty the whole Actual budget, called with the Actual account id -> rows
    #: the person was shown. Raises ValueError, with a sentence the page shows,
    #: when it refuses to queue (a rebuild in flight, another job in the queue).
    empty_actual: Callable[[Mapping[str, int]], str] | None = None
    #: The review queue decomposed by class, account, source, and age. Called
    #: with True for the masked rendering (counts only) and False for the one
    #: that adds descriptions, which only a request made on purpose receives.
    review_report_text: Callable[[bool], str] | None = None
    #: The open review flags as cards a person can answer (`review_flags`), as DATA with real
    #: values, so the page decides in one place whether a reader may see them.
    review_flags_data: Callable[[], FlagQueue] | None = None
    #: Answer one flag: ("two" or "one", flag id, neighbour id, fingerprint of what was shown).
    #: Raises `FlagRefused`, with a sentence the page shows, where the answer is not taken.
    review_flags_answer: Callable[[str, str, str, str], Outcome] | None = None
    #: Withdraw an answer: ("two" or "one", flag or surviving row id, joined row id).
    review_flags_undo: Callable[[str, str, str], Outcome] | None = None
    #: The uncategorised worklist as data: coverage, then groups with the
    #: evidence needed to judge them (a real example, how many distinct
    #: strings, whether it is a reference code rather than a payee).
    categorise_overview: Callable[[], dict[str, object]] | None = None
    #: Answer a whole group at human rank. Separate from the overview so a
    #: read cannot write, and a test can exercise either alone.
    categorise_apply: Callable[[str, str, str], int] | None = None
    #: Record that a group was looked at and left unanswered - an outcome in
    #: its own right, since a queue emptied only by answering is a queue
    #: emptied by guessing.
    categorise_defer: Callable[[str], int] | None = None
    #: Settlement-lag measurement from the starling truth set.
    date_lag_text: Callable[[], str] | None = None
    #: Balance-walk integrity: bank running balances vs held transactions.
    balance_walk_text: Callable[[bool], str] | None = None
    #: Rows sharing an identity, and payments with no row of their own.
    #: Counts and account names only, by design of the report itself.
    identity_health_text: Callable[[], str | Report] | None = None
    #: Whether every listed row is held once, every transfer leg has its partner,
    #: and the two sides of a chain agree. Shown on the identity health page.
    movement_completeness_text: Callable[[], str | Report] | None = None
    #: How often each exact rule (the aggregator's own id, the settlement day) holds,
    #: counted from the landed artefacts; counts and account names only.
    #: Shown on the identity health page beside the movement checks.
    exact_rules_text: Callable[[], str | Report] | None = None
    #: Each statement tested by what it lists, set beside the account's standing
    #: (`statement_listing_measure`). Shown on the identity health page above the exact rules.
    statement_listing_report: Callable[[], StatementListingReport] | None = None
    #: The store's rows against the bank's end-of-day balances. The argument
    #: is whether to MASK the figures, and the page only passes False when
    #: the viewer asked for them.
    balance_reconciliation_text: Callable[[bool], str] | None = None
    #: The rows between consecutive statement balances, period by period, and
    #: which explanation of a gap holds. The arguments are whether to MASK the
    #: figures (False only when the viewer asked) and the account reference to
    #: limit to, "" for every account.
    period_reconciliation_text: Callable[[bool, str], str] | None = None
    #: The same report as DATA, which the page words itself (`web_period_reconciliation`): the
    #: argument is the account reference to limit to, "" for every account, and a string is the
    #: sentence a report gives instead of findings while a rebuild holds the layer. Where it is
    #: wired the page prefers it to the text.
    period_report: Callable[[str], PeriodReport | str] | None = None
    #: One account's ledger for a month ("" for the newest), or for a window of days where one
    #: is given, as DATA, real values included. Returning data rather than text is what lets
    #: the page decide, in one place, whether a reader may see the values.
    ledger_data: LedgerData | None = None
    #: One account's stated balances against its rows, as DATA with real values,
    #: for the timeline and the values chart (`balance_chart`).
    balance_chart_data: Callable[[str], BalanceChart] | None = None
    #: One account's coverage timeline for a day, as DATA with no value in it, or None where the
    #: account is unknown (`coverage_timeline`).
    coverage_timeline_data: Callable[[str, date], AccountTimeline | None] | None = None
    #: The same without the known balances' own readings, from the memoised standing alone, for
    #: the compact timeline on an account's page (`web_account_timeline`).
    coverage_timeline_compact: Callable[[str, date], AccountTimeline | None] | None = None
    #: The same for every account that holds rows, not archived first (the household view).
    coverage_timeline_household: Callable[[date], list[AccountTimeline]] | None = None
    #: Everything held and what it comes to, as DATA with real values, for the
    #: same reason `ledger_data` is data: the page decides in one place whether
    #: a reader may see them.
    position_data: Callable[[], Position] | None = None
    #: What is held, owed, committed before the next income, and free, for the position the page
    #: was just handed (`analysis.free_position`); None leaves the section off the page.
    free_data: Callable[[Position], FreeFigures] | None = None
    #: The month's calendar and funding (`analysis.this_month`), for the month after this one where
    #: the flag is true; the This month page's one read.
    this_month_data: Callable[[bool], ThisMonth] | None = None
    #: What Today says of the month - days overdue, accounts short - or None where there is
    #: nothing to say or no commitment is confirmed. Never read for a page other than Today.
    this_month_note: Callable[[], MonthNote | None] | None = None
    #: One press on an account's ownership (`analysis.ownership.apply_press`): the action and the
    #: form, answered by a sentence that holds no name; a refusal is an `OwnershipRefused`.
    ownership_act: Callable[[str, dict[str, list[str]]], str] | None = None
    #: The transaction a row's anchor names (`Store.transaction_by_key`), or None; one select.
    owed_row: Callable[[str], Transaction | None] | None = None
    #: One press on what is owed back on a transaction (`analysis.receivable_press`): the action
    #: and the form, answered by (a sentence holding no name or amount, the account, the month);
    #: a refusal is a `DataError`.
    receivable_act: Callable[[str, dict[str, list[str]]], tuple[str, str, str]] | None = None
    #: The transaction a row's anchor names, its split, and how many parts the form has room for.
    split_row: Callable[[str], tuple[Transaction | None, Split | None, int]] | None = None
    #: One press on a payment's split (`analysis.split_press`), answered as `receivable_act` is.
    split_act: Callable[[str, dict[str, list[str]]], tuple[str, str, str]] | None = None
    #: The transaction a row's anchor names, the labels it carries, and every label in use.
    label_row: (
        Callable[[str], tuple[Transaction | None, tuple[str, ...], tuple[str, ...]]] | None
    ) = None
    #: The press that says which labels a payment carries, answered as `receivable_act` is.
    label_act: Callable[[dict[str, list[str]]], tuple[str, str, str]] | None = None
    #: State a balance for an account: (ref, day, amount, currency), all as
    #: typed. Raises a DataError whose text never quotes the amount.
    anchor_save: Callable[[str, str, str, str], None] | None = None
    #: Remove the balance stated for (ref, day); whether there was one.
    anchor_remove: Callable[[str, str], bool] | None = None
    #: Disregard one source's known balance for one day: (ref, day, source, basis, which);
    #: whether it newly was. Raises a DataError for a balance the account does not hold.
    balance_disregard: Callable[[str, str, str, str, int], bool] | None = None
    #: Read a disregarded balance again: (ref, day, source, basis, which); whether it was
    #: disregarded. `which` is the balance's place among those under one key.
    balance_use_again: Callable[[str, str, str, str, int], bool] | None = None
    #: The window every account's page opens on when the address names none, as its key
    #: (`ledger_scope.DEFAULTABLE`); the owner's setting, or the page's own where none is set.
    window_default: Callable[[], str] | None = None
    #: Keep a window as that default. Raises a DataError for a key that is not one offered.
    window_default_set: Callable[[str], None] | None = None
    #: Type a transaction into an account: (ref, day, direction, amount,
    #: description), all as typed. Raises a DataError that never quotes any of them.
    typed_save: Callable[[str, str, str, str, str], None] | None = None
    #: Withdraw a typed transaction: (ref, entry id). Same refusal rule.
    typed_withdraw: Callable[[str, str], None] | None = None
    #: Every account's known balances, agreement, and protection, for the Accounts page.
    account_standings: Callable[[], Mapping[str, AccountStanding]] | None = None
    #: The files still to fetch, as of the day given (`fetch_gaps`), held while nothing it reads
    #: has changed.
    fetch_gaps: Callable[[date], FetchReport] | None = None
    #: The owner's decisions about those files, read as of a day with what they are weighed
    #: against (`fetch_marks`), and a door that runs one write against the store and that world.
    fetch_marks_read: Callable[[date], tuple[MarkWorld, MarkSet]] | None = None
    fetch_marks_write: Callable[[Callable[[Store, MarkWorld], str]], str] | None = None
    #: Work out what the next page would otherwise pay for, and what the store looks like, which
    #: differs whenever that has to be done again and is None while a rebuild holds the store. Run
    #: in the background from the start (`cli._keep_warm`).
    warm: Callable[[], None] | None = None
    warm_state: Callable[[], object | None] | None = None
    #: Protect an account through a date: (ref, through). Raises a DataError whose
    #: text never quotes a figure (`protection`).
    protect: Callable[[str, str], None] | None = None
    #: Withdraw an account's protection: (ref).
    protect_withdraw: Callable[[str], None] | None = None
    #: Accept a changed protected span as the new protected state: (ref).
    protect_accept: Callable[[str], None] | None = None
    #: Move a connection's name everywhere it was recorded.
    rename_connection: Callable[[str, str], str] | None = None
    #: Land a refused authorisation in the attempt ledger.
    record_auth_failure: Callable[[str, str, str], None] | None = None
    #: Additively replay one landed artefact into the store (see the cli).
    replay_artefact: Callable[[int], str] | None = None
    #: When the applier last checked the queue (ISO stamp, empty if never).
    actual_heartbeat: Callable[[], str] | None = None
    #: Danger zone: wipe and replay the derived layers from raw artefacts.
    #: Returns immediately - the work runs in the background and its state
    #: is read back via rebuild_status.
    rebuild_derived: Callable[[], str] | None = None
    rebuild_status: Callable[[], dict[str, object]] | None = None
    #: The same answer the CLI's gates refuse on - the rebuild lease
    #: first, a status file stuck at "running" second - as the refusal
    #: sentence itself, or None when nothing is in flight. The banner
    #: asks this rather than reading the status file, so a page cannot
    #: present a mid-replay store as settled while every button on it is
    #: being refused.
    rebuild_busy_note: Callable[[], str | None] | None = None
    recent_rebuilds: Callable[[], list[dict[str, object]]] | None = None
    #: (account, source) -> connection names, for the roster's via-labels.
    source_connections: Callable[[], dict[tuple[str, str], list[str]]] | None = None
    #: Raw attempt rows for the fetch timeline - more history than the
    #: ledger page shows, projected into bars by obdi.timeline.
    recent_attempts: Callable[[], list[dict[str, object]]] | None = None
    #: Run the Starling changesSince probe at a cutoff; None when the web
    #: process has no Starling token. Returns the rendered-ready report.
    starling_probe: Callable[[str], object] | None = None
    #: Cutoff suggestions derived from the store's known amendments.
    probe_suggestions: Callable[[], list[object]] | None = None
    #: Danger zone: drop the canonical-to-Actual links (source names kept).
    forget_actual: Callable[[], int] | None = None
    #: True while a stack update holds its lease - new bank authorisations
    #: are deferred rather than risked mid-SCA (that window is five minutes
    #: and does not come back).
    update_in_progress: Callable[[], bool] | None = None
    #: Taken while an authorisation is in flight, released on callback -
    #: tells the updater a person is mid-SCA.
    auth_lease_take: Callable[[], None] | None = None
    auth_lease_release: Callable[[], None] | None = None
    #: The scheduler's cycle heartbeat: {"at": iso, "interval_seconds": n}.
    scheduler_heartbeat: Callable[[], dict[str, object]] | None = None
    #: What stops the store being used, "" when nothing does; `/healthz` answers with it.
    store_fault: Callable[[], str] | None = None
    #: The post-auth backfill-and-ladder thread's progress.
    backfill_status: Callable[[], dict[str, object]] | None = None
    #: canonical -> provider refs bound to it; the map's edges, readable.
    account_feeders: Callable[[], dict[str, list[str]]] | None = None
    #: The account registry: which accounts EXIST, as declared by a person,
    #: and the act of declaring or editing one. Declared state, not derived
    #: - an account with no feed exists nowhere else - so these are the only
    #: hooks on this config that CREATE something a rebuild cannot restore.
    #: Wiring them is also what arms the typed-name guard: without a place
    #: to declare an account there is nothing to confirm against.
    declared_accounts: Callable[[], list[AccountRecord]] | None = None
    #: The references of the accounts that hold rows, declared or not, so a picker can offer an
    #: account that was imported into but never declared.
    held_accounts: Callable[[], list[str]] | None = None
    #: The newest landed ask of each connection, by its name, as the ledger stamps it: what the
    #: Bring in page says of when each bank last answered.
    connection_last_answered: Callable[[], dict[str, str]] | None = None
    declare_account: Callable[[AccountRecord], AccountRecord] | None = None
    #: The numbers an account answers to, for its edit page: what was declared, and the first and
    #: last day payments state each account number. Add one (account, kind, value, valid from,
    #: valid to as typed; whether it was new) and remove one (account, entry); both refuse with a
    #: `DataError` that says why.
    account_identifier_view: (
        Callable[[str], tuple[list[IdentifierEntry], dict[str, tuple[date, date]]]] | None
    ) = None
    add_identifier: Callable[[str, str, str, str, str], bool] | None = None
    remove_identifier: Callable[[str, int], bool] | None = None
    #: Every account obdi holds, declared or not, with the parent changes the
    #: provider's structure would make. Reads only; names, kinds, and counts.
    known_accounts: Callable[[], tuple[KnownAccounts, ParentPlan]] | None = None
    #: Declare the listed references among the undeclared accounts obdi holds,
    #: and set the parent of the listed Spaces. Each acts only on what it is
    #: handed and what is still a candidate, and returns what it did.
    declare_known: Callable[[list[str]], DeclareOutcome] | None = None
    set_parents: Callable[[list[str]], ParentOutcome] | None = None
    #: Archive an account (reference, closing date or None, the basis of an
    #: inferred date or "") and undo it. Both write the registry and nothing else.
    archive_account: Callable[[str, date | None, str], ArchiveOutcome] | None = None
    unarchive_account: Callable[[str], ArchiveOutcome] | None = None
    #: A note for each archived account and each Space the provider's listings
    #: say has left, keyed by reference. Read-only, counts and dates only.
    archive_notes: Callable[[], dict[str, ArchiveNote]] | None = None
    #: The home page's Overview: what needs a person, and one row per account.
    #: Read-only and figure-free, because it is served by GET. None means the
    #: page SAYS no checks ran, rather than showing an empty list. The argument
    #: asks for a fresh assembly rather than a recently held one.
    overview: Callable[[bool], Overview] | None = None

    def current_client_secret(self) -> str:
        value = self.client_secret
        return value() if callable(value) else value


def _connection_rows(store: ConnectionStore, rename_available: bool = False) -> str:
    connections = sorted(store, key=lambda c: c.connection_id)
    if not connections:
        return "<p>No banks connected yet.</p>"

    rows = []
    for connection in connections:
        days = connection.consent_days_remaining()
        expiry = connection.consent_expires_on()
        on = f" on {expiry.isoformat()}" if expiry else ""
        if days is None:
            state = '<span class="muted">no consent expiry recorded</span>'
        elif connection.consent_expired():
            state = f'<span class="bad">expired{on} - reconnect now</span>'
        elif connection.consent_needs_attention() or consent_rung(days) is not None:
            state = f'<span class="warn">expires in {days} days{on}</span>'
        else:
            state = f'<span class="ok">{days} days left - expires{on}</span>'
        display = html.escape(connection.connection_id)
        # Escaping protects the page but not the query string. An unencoded
        # ampersand or hash truncates the name in the link, so the reconnect
        # would target a DIFFERENT connection - and using a name that does not
        # already exist silently creates a second connection to one bank.
        target = quote(connection.connection_id, safe="")
        # Reconnect is the page's heaviest control only when the alert ladder
        # has begun for this consent; before that it is still thumb-sized, but
        # a column of identical blue buttons would bury the one that matters.
        weight = "button" if consent_rung(days) is not None else "button secondary"
        rename = (
            '<details><summary>Rename this connection</summary>'
            '<form method="post" action="/rename-connection" '
            'style="margin:.4rem 0 0">'
            f'<input type="hidden" name="old_name" value="{display}">'
            '<label class="muted">'
            "The name is obdi's label, not the bank's - it moves everywhere at once"
            f'<input name="new_name" value="{display}">'
            "</label>"
            '<button class="button secondary" type="submit" style="width:100%;'
            'font-size:inherit;cursor:pointer">Rename</button></form></details>'
            if rename_available
            else ""
        )
        rows.append(
            f'<div class="row"><strong>{display}</strong><br>{state}'
            f'<br><a class="{weight}" href="/connect?name={target}">Reconnect {display}</a>'
            f"{rename}</div>"
        )
    return "".join(rows)


#: The way back from a result page to the page its action came from, then the Overview.
BACK_TO_CONNECTIONS = way_back("/connections")
BACK_TO_ACTUAL = way_back("/actual")
BACK_TO_ADMIN = way_back("/diagnostics")
BACK_TO_IMPORT = way_back("/import")


def _onward(back: str) -> str:
    """The way on from an upload's answer. From Bring in the page's own way out (the link under
    the heading) already leads back there, so only the Overview is added; from the import page
    its own way back is."""
    return HOME_LINK if back == "/bring-in" else BACK_TO_IMPORT

#: What the provider's own OAuth codes mean, in words. Deliberately
#: describes the CLASS of cause rather than asserting which one occurred -
#: the provider sent a code, not a diagnosis, and inventing certainty here
#: would be the same fault as a bare code, dressed better.
_AUTH_ERROR_READINGS = {
    "access_denied": (
        "The request was declined at the bank - either by you, or by the bank "
        "on your behalf. Nothing was created."
    ),
    "provider_error": (
        "The bank refused the request itself. The usual causes are a bank "
        "relationship with nothing it is willing to share through an "
        "aggregator (a mortgage-only or product-only login is the common "
        "one), or a fault on the bank's side. Nothing was created."
    ),
    "temporarily_unavailable": (
        "The bank or the aggregator was temporarily unavailable. Trying again "
        "later is reasonable; nothing was created."
    ),
    "server_error": (
        "The aggregator reported an internal error. Nothing was created."
    ),
    "invalid_request": (
        "The request obdi built was rejected as malformed. That points at "
        "obdi's configuration rather than at the bank."
    ),
    "invalid_scope": (
        "The permissions obdi asked for were rejected. That points at obdi's "
        "configuration rather than at the bank."
    ),
    "unauthorized_client": (
        "The aggregator did not accept obdi's client credentials. Check the "
        "client id and secret before retrying."
    ),
}


def _auth_failure_body(name: str, code: str, described: str) -> str:
    """The refusal in parts: who it was for, what the provider said, what
    that class of code means, and what state now exists (none)."""
    lines = []
    if name:
        lines.append(
            f"<p>The authorisation for <strong>{html.escape(name)}</strong> "
            "did not complete.</p>"
        )
    else:
        lines.append("<p>An authorisation did not complete.</p>")
    lines.append(
        f'<p class="muted">provider code: <code>{html.escape(code)}</code></p>'
    )
    if described:
        lines.append(
            f'<p class="muted">provider said: {html.escape(described)}</p>'
        )
    else:
        lines.append(
            '<p class="muted">The provider sent no description with it.</p>'
        )
    reading = _AUTH_ERROR_READINGS.get(code.strip().lower())
    if reading:
        lines.append(f"<p>{reading}</p>")
    lines.append(
        "<p>No connection was created and no data was fetched - the refusal "
        "came before any account list was seen. The attempt is recorded in "
        'the <a href="/attempts">fetch attempts</a> ledger, so this answer '
        "survives the page.</p>"
    )
    return "".join(lines) + BACK_TO_CONNECTIONS


def _short_ref(ref: str) -> str:
    """Account references compactly: opaque ids earn eight characters.

    The full id is provenance and lives in the store; on a phone-width page
    it is thirty-two characters of noise between the reader and the answer.
    Bound accounts (human names) pass through untouched.
    """
    bare = ref.removeprefix("truelayer:")
    if bare != ref and len(bare) > 12:
        return f"{bare[:8]}..."
    return ref


def _is_range_refusal(row: dict[str, object]) -> bool:
    """A refusal the pull's range ladder asked for, not a fault.

    Keyed on the provider's own wording in the recorded detail: the ledger
    keeps the status and code but the Starling refusal carries its reason
    only there. A 429 is a quota answer and never matches.
    """
    return row.get("outcome") == "refused" and RANGE_REFUSAL_MARK in str(
        row.get("detail", "")
    )


def _trigger_of(request_meta: object) -> str:
    try:
        meta = json.loads(str(request_meta or ""))
    except ValueError:
        return ""
    return str(meta.get("trigger", "")) if isinstance(meta, dict) else ""


def _shape_detail(field: dict[str, object]) -> str:
    """One cell saying what a field CONTAINS, chosen by what it is.

    Categories get their values tallied, identifiers get their shape
    (cardinality, length, prefix, format), ordered things keep their range.
    Escaped here because the values are provider data, not our markup.
    """
    caveat = field.get("caveat")
    warning = (
        f'<br><span class="warn">the provider documents this field as: '
        f"{html.escape(str(caveat))}</span>"
        if caveat
        else ""
    )
    note = field.get("note")
    values = field.get("values")
    if note and not values:
        # "no value" and "withheld" are different facts about a payload,
        # and a reader deserves to be told which one they are looking at.
        shape = []
        length = field.get("length")
        if isinstance(length, dict):
            shape.append(f"length {length.get('min')}-{length.get('max')}")
        if field.get("format"):
            shape.append(html.escape(str(field.get("format"))))
        if field.get("distinct"):
            shape.append(f"{field.get('distinct')} distinct")
        rendered = ", ".join(shape)
        return (
            f'<span class="muted">{html.escape(str(note))}</span>'
            + (f"<br>{rendered}" if rendered else "")
            + warning
        )
    if isinstance(values, list) and values:
        # The values of the `source` field are the names of sources, which are identifiers.
        shown_value = code_html if field.get("path") == "source" else html.escape
        listed = ", ".join(
            f"{shown_value(str(v.get('value')))} x{v.get('count')}"
            for v in values
            if isinstance(v, dict)
        )
        return f"{field.get('distinct')} distinct: {listed}{warning}"
    length = field.get("length")
    if isinstance(length, dict):
        bits = [
            f"{field.get('distinct')} distinct",
            f"length {length.get('min')}-{length.get('max')}",
        ]
        prefix = field.get("prefix")
        if prefix:
            bits.append(f"prefix {html.escape(str(prefix))}")
        fmt = field.get("format")
        if fmt:
            bits.append(html.escape(str(fmt)))
        return ", ".join(bits)
    if field.get("min") is not None:
        return (
            f"{html.escape(str(field.get('min')))} .. "
            f"{html.escape(str(field.get('max')))}"
        )
    return "-"


def _breakdown_html(breakdown: dict[str, object]) -> str:
    """Which feeders made this account, and how much each contributed.

    Transactions and sightings are stated separately and always: they are
    equal until a payment is seen twice, and the moment they diverge is
    exactly the moment the difference matters. Corroboration is the point
    of running more than one pipe, so it gets its own line rather than
    being inferred from the arithmetic.
    """
    feeders = breakdown.get("by_feeder")
    rows = [f for f in feeders if isinstance(f, dict)] if isinstance(feeders, list) else []
    if not rows:
        return ""
    transactions = int(str(breakdown.get("transactions", 0) or 0))
    sightings = int(str(breakdown.get("sightings", 0) or 0))
    corroborated = int(str(breakdown.get("corroborated", 0) or 0))
    single = int(str(breakdown.get("single_source", 0) or 0))
    sources = breakdown.get("sources")
    source_count = len(sources) if isinstance(sources, list) else 0

    lines = [
        "<h2>Where these transactions came from</h2>",
        f"<p>{plural(transactions, 'transaction')}, {plural(sightings, 'report')} from "
        f"{plural(source_count, 'source')}. A transaction that two sources report is one "
        "transaction and two reports.</p>",
        '<div class="row">',
    ]
    for entry in sorted(
        rows, key=lambda e: -int(str(e.get("transactions", 0) or 0))
    ):
        label = html.escape(str(entry.get("label") or entry.get("feeder") or ""))
        source = code_html(str(entry.get("source", "")))
        count = int(str(entry.get("transactions", 0) or 0))
        raw_connections = entry.get("connections")
        connections = (
            [str(c) for c in raw_connections]
            if isinstance(raw_connections, list) and raw_connections
            else []
        )
        via = (
            f' <span class="muted">via {html.escape(", ".join(connections))}</span>'
            if connections
            else ""
        )
        lines.append(
            f"{source} {label}: "
            f"<strong>{count:,}</strong> {word(count, 'transaction')}{via}<br>"
        )
    lines.append("</div>")
    if source_count > 1:
        lines.append(
            f'<p><span class="ok">{plural(corroborated, "transaction")} corroborated '
            f"by two or more sources</span>; {single:,} seen by one source only. "
            "A transaction only one source has reported is either a gap in the others "
            "or a mismatch worth reading.</p>"
        )
    else:
        lines.append(
            '<p class="muted">One source, so nothing is corroborated yet - '
            "every transaction here rests on a single source's word.</p>"
        )
    return "".join(lines)


def _shape_html(summary: dict[str, object]) -> str:
    """The computed-shape block, shared by the artefact and account pages.

    Every field passes the disclosure allowlist on the way out. The shape
    - nesting, types, presence, formats, cardinality - is untouched,
    because that is what this block is FOR; only example values are
    gated, and a field nobody has classified is withheld rather than
    shown.
    """
    summary = redact_summary(summary)
    raw_fields = summary.get("fields")
    fields = raw_fields if isinstance(raw_fields, list) else []
    field_rows = "".join(
        f'<tr><td>{html.escape(str(field.get("path")))}</td>'
        f'<td>{field.get("present")}</td>'
        f'<td>{html.escape(", ".join(field.get("types", [])))}</td>'
        f"<td>{_shape_detail(field)}</td></tr>"
        for field in fields
        if isinstance(field, dict)
    )
    withheld = int(str(summary.get("withheld_fields", 0) or 0))
    unclassified = int(str(summary.get("unclassified_fields", 0) or 0))
    disclosure = ""
    if withheld:
        disclosure = (
            f'<p class="muted">{plural(withheld, "field")} '
            f'{"shows" if withheld == 1 else "show"} shape without values'
            + (
                f", {unclassified} because nothing has classified them yet"
                if unclassified
                else ""
            )
            + ". The payload itself is unchanged - this is what the page "
            "chooses to render, not what was stored.</p>"
        )
    return (
        f'<p>{plural(int(str(summary.get("items", 0) or 0)), "item")}, '
        f'{summary.get("bytes", 0):,} bytes</p>'
        f"{disclosure}"
        '<div class="scroll"><table><tr><th>field</th><th>present</th><th>types</th>'
        f"<th>values / shape</th></tr>{field_rows}</table></div>"
        f"{_insight_sections(summary)}"
    )


def _insight_sections(summary: dict[str, object]) -> str:
    """The cross-field evidence: sign agreement, presence patterns, months.

    Payload forensics, deliberately not finance analytics - the boundary is
    "evidence about the payload" (parsing decisions, gaps, provider
    semantics) versus "insight about the money" (the budgeting app's job).
    """
    parts: list[str] = []
    sign_by = summary.get("sign_by")
    if isinstance(sign_by, list) and sign_by:
        def shown_cell(r: dict[str, object]) -> str:
            # The values of the `source` field are the names of sources, which are identifiers.
            value = str(r.get("value"))
            return code_html(value) if r.get("field") == "source" else html.escape(value)

        rows = "".join(
            f'<tr><td>{html.escape(str(r.get("field")))}</td>'
            f"<td>{shown_cell(r)}</td>"
            f'<td>{r.get("positive")}</td><td>{r.get("negative")}</td>'
            f'<td>{r.get("zero")}</td></tr>'
            for r in sign_by
            if isinstance(r, dict)
        )
        parts.append(
            "<h2>Amount sign by category</h2>"
            "<p>The sign-convention check: a category whose transactions mix "
            "positive and negative amounts is either genuinely mixed or a parsing "
            "problem.</p>"
            '<div class="scroll"><table><tr><th>field</th><th>value</th><th>positive</th>'
            f"<th>negative</th><th>zero</th></tr>{rows}</table></div>"
        )
    links = summary.get("presence_links")
    if isinstance(links, list) and links:
        items = "".join(
            f"<li><code>{html.escape(str(link.get('field')))}</code> is present in "
            f"{link.get('present')} of {link.get('total')} items where "
            f"<code>{html.escape(str(link.get('by')))}</code> = "
            f"{html.escape(str(link.get('value')))} "
            f"({link.get('overall_present')} of {summary.get('items')} overall)</li>"
            for link in links
            if isinstance(link, dict)
        )
        parts.append(
            "<h2>Presence patterns</h2>"
            "<p>Fields that appear or vanish exactly with one category value "
            "- provider semantics nothing documents.</p>"
            f"<ul>{items}</ul>"
        )
    by_month = summary.get("by_month")
    if isinstance(by_month, list) and by_month:
        counts = [
            int(str(m.get("count")))
            for m in by_month
            if isinstance(m, dict) and str(m.get("count")).isdigit()
        ]
        peak = max(counts, default=1) or 1
        bars = "".join(
            '<div style="display:flex;align-items:center;gap:.5rem;margin:.15rem 0">'
            f'<span class="mono" style="flex:0 0 4.6rem">'
            f"{html.escape(str(m.get('month')))}</span>"
            '<div style="flex:1;background:var(--rule);border-radius:.25rem">'
            f'<div style="width:{max(2, round(int(str(m.get("count"))) * 100 / peak))}%;'
            'background:var(--act);height:.8rem;border-radius:.25rem"></div></div>'
            f'<span class="muted" style="flex:0 0 2.6rem;text-align:right">'
            f"{m.get('count')}</span></div>"
            for m in by_month
            if isinstance(m, dict) and str(m.get("count")).isdigit()
        )
        parts.append(
            "<h2>Items per month</h2>"
            "<p>A month that should have data and shows no bar is a gap "
            "worth chasing.</p>" + bars
        )
    return "".join(parts)


def _agreement_row_text(item: object, *, masked: bool) -> str:
    """One entry of a ledger bucket, as a reader may see it.

    FIELD CLASSIFICATION, decided here and nowhere else. A row dict carries
    `date` (structural: shown always), `amount` (a value: becomes the fixed
    masked token while masked), and `description` (a value: omitted while
    masked, never mimicked). Any other key on a row is unclassified and so
    treated as a value: it is never rendered. A string entry is a count line
    ("+N more not shown", "<account>: <count>") and is shown always.
    """
    if isinstance(item, str):
        return item
    if not isinstance(item, dict):
        return "" if masked else str(item)
    when = str(item.get("date", "unknown date"))
    if masked:
        return f"{when} {MASKED_TOTAL}"
    return f"{when} {item.get('amount')} '{item.get('description')}'"


def _transposition_text(item: object, *, masked: bool) -> str:
    """One day/month transposition finding, as a reader may see it.

    FIELD CLASSIFICATION: `account`, `left`, `right`, `left_date`, and
    `right_date` are structural. `amount` and `description` are values and are
    omitted while masked. A bare string is an unclassified line from a caller
    that formatted its own, so it is treated as a value and withheld while
    masked.
    """
    if isinstance(item, str):
        if masked:
            return "A finding from an older caller is withheld while values are masked."
        return item
    if not isinstance(item, dict):
        return ""
    where = (
        f"dated {item.get('left_date', 'unknown date')} by {item.get('left', 'unknown')} "
        f"but {item.get('right_date', 'unknown date')} by {item.get('right', 'unknown')}"
    )
    account = f"{item.get('account', 'unknown account')}: "
    if masked:
        return f"{account}{where}"
    return f'{account}{item.get("amount")} "{item.get("description")}" {where}'


def _agreements_html(entries: object, *, masked: bool) -> str:
    """Render agreement outlines as per-source ledgers.

    Accepts Agreement.outline() dicts, and falls back to a plain paragraph
    for string entries (the no-other-source message, older callers). Each
    side renders as its own heading with one bucket per line, so the counts
    visibly sum to the side's total and every line names whose rows it
    counts - the two questions a flat prose line made the reader
    reconstruct forensically.

    While `masked`, no sum of money, amount, or payee text is rendered. The
    classification of each outline field is made in this function and in
    `_agreement_row_text`: `sources`, `window`, `verdict`, `warn`, `note`,
    `figures` (a pair of counts), and the bucket and side labels are
    structural; `net_left` and `net_right` are sums of money and so values;
    row entries follow `_agreement_row_text`. Any other key is unclassified
    and is never rendered.
    """
    if not isinstance(entries, list):
        return ""
    parts: list[str] = []
    for entry in entries:
        if isinstance(entry, str):
            parts.append(f"<p>{html.escape(entry)}</p>")
            continue
        if not isinstance(entry, dict):
            continue
        warn = ' class="warn"' if entry.get("warn") else ""
        figures = str(entry.get("figures"))
        if entry.get("net_left") is not None and entry.get("net_right") is not None:
            figures += (
                "; the nets were compared without being stated here"
                if masked
                else f"; net {entry.get('net_left')} vs {entry.get('net_right')}"
            )
        parts.append(
            f"<p><strong>{html.escape(str(entry.get('sources')))}</strong> "
            f"[{html.escape(str(entry.get('window')))}]: "
            f"<strong{warn}>{html.escape(str(entry.get('verdict')))}</strong><br>"
            f'<span class="muted">{html.escape(figures)}</span>'
            + (
                f'<br><span class="muted">{html.escape(str(entry.get("note")))}</span>'
                if entry.get("note")
                else ""
            )
            + "</p>"
        )
        raw_sides = entry.get("sides")
        if isinstance(raw_sides, list) and raw_sides:
            side_html = ""
            for side in raw_sides:
                if not isinstance(side, dict):
                    continue
                bucket_html = ""
                raw_buckets = side.get("buckets")
                for bucket in raw_buckets if isinstance(raw_buckets, list) else []:
                    if not isinstance(bucket, dict):
                        continue
                    label = html.escape(str(bucket.get("label")))
                    raw_items = bucket.get("items")
                    inner = ""
                    if isinstance(raw_items, list) and raw_items:
                        inner = (
                            "<ul>"
                            + "".join(
                                f"<li>{html.escape(_agreement_row_text(item, masked=masked))}</li>"
                                for item in raw_items
                            )
                            + "</ul>"
                        )
                    bucket_html += f"<li>{label}{inner}</li>"
                side_html += (
                    f"<li><strong>{html.escape(str(side.get('heading')))}</strong>"
                    f"<ul>{bucket_html}</ul></li>"
                )
            parts.append(f"<ul>{side_html}</ul>")
    return "".join(parts)


def _spaces_html(spaces: list[dict[str, object]]) -> str:
    """Starling Spaces recovered from the feed, and the offer to declare them.

    SEPARATED FROM THE ACTION ON PURPOSE. Declaring writes accounts into a
    store of real financial history, and the first live run of this recovery
    offered the current account - 1,028 transfers, still active - as a deleted
    Space. Reporting first turned that from a silent duplicate into a line
    somebody read, so the page shows the evidence and the button is a separate
    press.

    The offer is split by BEHAVIOUR rather than shown-and-disabled: a control
    that is present but inert teaches the reader that pressing it does nothing,
    which is exactly the lesson to avoid on the one control here that writes.

    Each Space shows where it stands (`space_binding.SpaceState`), and the one
    press finishes every unfinished Space: declaring one that has no account and
    binding one whose category no account claims. A Space whose category is
    bound to a different account is listed and left alone.
    """
    unfinished = [space for space in spaces if space.get("unfinished")]
    parts: list[str] = [
        # Said whether anything was found or not - a count without it implies a
        # completeness this method cannot have. Two of the four archived Spaces
        # on the live account never moved money and cannot appear here.
        f'<p class="muted">{html.escape(RECOVERY_BOUND)}</p>'
    ]
    if not spaces:
        parts.append(
            "<p>no historical Spaces found - every Space the feed moved money "
            "through is still returned by the savings-goals endpoint.</p>"
        )
        return "".join(parts)

    parts.append(
        '<p class="warn">The dates below are <strong>inferred</strong> from the '
        "first and last movement through each Space. They bound its life rather "
        "than dating it: a Space created in January and first used in March "
        "reads as March here, and no Starling statement shows Space transfers, "
        "so nothing will ever corroborate them.</p>"
    )
    parts.append(
        "<table><tr><th>Space</th><th>First .. last movement</th>"
        "<th>Transfers</th><th>State</th></tr>"
    )
    for space in spaces:
        aka = space.get("also_known_as") or []
        former = (
            " <span class=\"muted\">(previously "
            + html.escape(", ".join(str(name) for name in aka))
            + ")</span>"
            if isinstance(aka, list) and aka
            else ""
        )
        state = html.escape(str(space.get("state", "")))
        # Narrowed rather than coerced: the count is the evidence a reader
        # judges the span by, so a value that is not a number is worth showing
        # as absent instead of quietly becoming zero.
        raw_transfers = space.get("transfers")
        transfers = (
            f"{raw_transfers:,}" if isinstance(raw_transfers, int) else "unknown"
        )
        parts.append(
            "<tr>"
            f"<td>{html.escape(str(space.get('name', '')))}{former}"
            f"<br><code>{html.escape(str(space.get('ref', '')))}</code></td>"
            f"<td>{html.escape(str(space.get('first_seen', '')))} .. "
            f"{html.escape(str(space.get('last_seen', '')))}</td>"
            f"<td>{transfers}</td>"
            f"<td>{state}</td>"
            "</tr>"
        )
    parts.append("</table>")

    if not unfinished:
        parts.append(
            f"<p>{html.escape(NOTHING_TO_DO)} Re-running the recovery mints no "
            "new accounts, because each ref is derived from the Space's own "
            "uid.</p>"
        )
        return "".join(parts)

    noun = "Space" if len(unfinished) == 1 else "Spaces"
    parts.append(
        '<form method="post" action="/declare-spaces">'
        "<p>The press gives each Space without an account one, with its dates "
        "marked as inferred, and binds each Space's category to its account so "
        "the pull can ask for its history. A Space whose category is bound to a "
        "different account is left alone. It is safe to repeat: a second press "
        "finds nothing left and says so.</p>"
        f'<button type="submit">Declare and bind {len(unfinished)} {noun}</button>'
        "</form>"
    )
    return "".join(parts)


def refusal_html(exc: Exception) -> str:
    """A provider refusal in parts, not one blob.

    The machine code, the provider's prose, and the upstream detail have
    different audiences; rendered together they read as noise and the actual
    fault hides inside the generic wrapper. Errors without parts fall back to
    their plain text, and the one refusal with a known remedy states it.
    """
    code = str(getattr(exc, "code", "") or "")
    description = str(getattr(exc, "description", "") or "")
    if not code and not description:
        return f"<p>{html.escape(str(exc))}</p>"
    status = getattr(exc, "status", None)
    details = str(getattr(exc, "provider_details", "") or "")
    parts = [
        '<p class="bad">'
        + html.escape(f"HTTP {status}" if status else "Refused")
        + (f" - <code>{html.escape(code)}</code>" if code else "")
        + "</p>"
    ]
    asked = str(getattr(exc, "asked_window", "") or "")
    if asked:
        # What was asked is half the diagnosis - a refusal of "since
        # 2011-04-12 until 2013-04-12" locates the boundary; a bare refusal
        # locates nothing.
        parts.append(f"<p>This press asked for {html.escape(asked)}.</p>")
    if description:
        parts.append(f"<p>{html.escape(description)}</p>")
    if details:
        parts.append(
            f'<p class="muted">Provider detail: {html.escape(details)}</p>'
        )
    remedy = _REMEDIES.get(code)
    if remedy:
        parts.append(f"<p>{html.escape(remedy)}</p>")
    jargon = [
        (term, meaning)
        for term, meaning in _JARGON.items()
        if term in f"{code} {description} {details}"
    ]
    if jargon:
        parts.append(
            '<p class="muted" style="font-size:.9em">'
            + "<br>".join(
                f"<strong>{html.escape(term)}</strong>: {html.escape(meaning)}"
                for term, meaning in jargon
            )
            + "</p>"
        )
    other = [(c, r) for c, r in _REMEDIES.items() if c != code]
    if other:
        parts.append(
            "<details><summary>Other refusal codes and their remedies</summary><ul>"
            + "".join(
                f"<li><code>{html.escape(c)}</code> - {html.escape(r)}</li>"
                for c, r in other
            )
            + "</ul></details>"
        )
    raw = str(getattr(exc, "raw", "") or "")
    if raw:
        try:
            pretty = json.dumps(json.loads(raw), indent=2)
        except ValueError:
            pretty = raw
        parts.append(
            "<details><summary>Full provider response</summary>"
            f'<pre style="overflow-x:auto;white-space:pre-wrap">{html.escape(pretty)}</pre>'
            "</details>"
        )
    return "".join(parts)


# Refusal codes met in practice, each with its one next step. The provider's
# prose says what happened; this says what to do about it - kept apart so
# neither reads as the other. The matching remedy is shown prominently; the
# rest stay a fold away for when the page is being read as documentation.
_JARGON = {
    "SCA": "Strong Customer Authentication - the bank's own login-and-approve step",
    "PSU": "Payment Services User - the account holder themselves; you",
}

_REMEDIES = {
    "sca_exceeded": (
        "History beyond the routine window is only reachable shortly after "
        "authenticating with the bank. Re-authorise this connection from the "
        "home page, then press extend again straight away."
    ),
    "invalid_date_range": (
        "The provider rejected the window itself. When this happens while "
        "walking history back, the refusal boundary is a fixed DATE, not a "
        "span - step down (+90, +7, +1) to find it to the day."
    ),
    "invalid_grant": (
        "The authorisation code was already used or has expired. Start a "
        "fresh authorisation from the home page."
    ),
    "invalid_client": (
        "The provider rejected the client secret."
    ),
    "invalid_redirect_uri": (
        "The redirect URI registered with the provider differs from the one "
        "this deployment used - they must match byte for byte."
    ),
}


def error_page(title: str, message_html: str, back: str = HOME_LINK) -> bytes:
    """An error page that always offers the way back.

    Read on a phone mid-flow, a dead-end error page forces editing the address
    bar to recover - the exact friction this interface exists to remove, at the
    moment the reader is most likely to retry. `back` is the way back to the
    page the action came from (see `way_back`), which also carries the Overview.
    """
    return render_page(title, f"{message_html}{back}")


def _credential_banner(bank_authorisation: bool = True) -> str:
    """A prominent warning when the secret on disk cannot work, or empty.

    On the homepage rather than at startup, and a banner rather than a refusal:
    the page's local duties - consent clocks, reconnect links - owe nothing to
    an online-only credential, so a malformed secret must not take them down.
    But it must also not wait silently for the next authorisation to fail with
    a burnt single-use code. Checked at render, so it reflects the file as it
    is NOW - a fixed secret clears the banner on refresh, no restart.

    SILENT WHERE NO PROVIDER IS CONFIGURED, and that took a screenshot to notice.
    A deployment holding no credentials points at a secret file nobody ever wrote,
    which this read as unreadable and announced in red as a fault that would break
    bank authorisation - on an instance where nothing is wrong and nothing is
    expected to work. Loud enough to send somebody hunting a deployment problem
    that does not exist.

    It stays loud in the case that matters, which is why this is a parameter and
    not a deletion: a secret can go unreadable AFTER startup, on a deployment that
    genuinely uses a provider - rotated badly, or a mount that vanished - and that
    is a real fault arriving exactly when the banner is the only thing watching.
    """
    if not bank_authorisation:
        return ""
    try:
        value = read_secret("TRUELAYER_CLIENT_SECRET", required=False)
    except SecretError as exc:
        return (
            f'<p class="bad"><strong>TrueLayer secret unreadable:</strong> '
            f"{html.escape(str(exc))} Bank authorisation will fail until this is fixed.</p>"
        )
    if not value:
        return ""
    problems = shape_problems("TRUELAYER_CLIENT_SECRET", value)
    if not problems:
        return ""
    detail = html.escape("; ".join(problems))
    return (
        f'<p class="bad"><strong>TrueLayer secret looks malformed:</strong> {detail}. '
        "Bank authorisation will fail until this is fixed - the value itself is "
        "never shown here.</p>"
    )


# 1 exists for the endgame: once +7 fails, the boundary is within a week,
# and finding it to the day takes single steps.
EXTEND_CHOICES = (1, 7, 30, 90, 365, 730)


def _fetch_button(connection: str, label: str) -> str:
    """The one press that runs a connection's routine pull, attended."""
    return (
        '<form method="post" action="/fetch-now" style="display:inline">'
        f'<input type="hidden" name="connection" value="{html.escape(connection)}">'
        '<button class="button" style="display:inline-block;padding:.4rem .7rem;'
        f'border:0;cursor:pointer" type="submit">{html.escape(label)}</button></form>'
    )


def _freshness_line(account: ExtendableAccount, fetch_these: str = "") -> str:
    """One line saying how CURRENT the coverage is, loud when it is not.

    The scheduler covers to today on every six-hour cycle, so covered-to
    lagging more than two days behind means the pulls have quietly stopped -
    the exact failure a week away from the system would otherwise hide.
    """
    if account.covered_to is None:
        return ""
    lag = (datetime.now(UTC).date() - account.covered_to).days
    landed = instant_of(account.last_landed) if account.last_landed else ""
    stale = (
        f' <span class="pill pill-bad">stale: {lag} days behind</span>'
        if lag > 2
        else ""
    )
    if account.holes and account.covered_from is not None:
        # "covered to" alone would hide a span nothing asked for, so a hole
        # replaces it with the span covered and what is missing inside it.
        missing = sum(hole.days for hole in account.holes)
        coverage = (
            f"covered from {account.covered_from.isoformat()} to "
            f"{account.covered_to.isoformat()}, with {missing} "
            f"day{'' if missing == 1 else 's'} not asked for: "
            f"{html.escape(describe_spans(account.holes))}"
            + (f" - {fetch_these}" if fetch_these else "")
        )
    else:
        coverage = f"covered to {account.covered_to.isoformat()}"
    return (
        f'<br><span class="muted">{coverage}'
        + (f", last landed {landed}" if landed else "")
        + "</span>"
        + stale
    )


def _suggest_slug(label: str, ref: str) -> str:
    """A ready-to-accept canonical name from the provider's display label,
    so naming a new account is a choice rather than a typing exercise. Empty
    when the label offers nothing better than the opaque ref."""
    if label == ref:
        return ""
    source = ref.split(":", 1)[0] if ":" in ref else ""
    head, _, parenthetical = label.partition("(")
    base = re.sub(r"[^a-z0-9]+", "-", head.strip().lower()).strip("-")
    if not base:
        return ""
    # "Bills (starling space)" is a Space and the house convention names
    # it starling-space-bills; "Personal (starling)" is the main account.
    if "space" in parenthetical.lower() and source:
        return f"{source}-space-{base}"[:64].rstrip("-")
    if source and source not in base:
        base = f"{source}-{base}"
    return base[:64].rstrip("-")


def _shared_labels(labels: list[str]) -> set[str]:
    """The labels that appear more than once in one list.

    Two accounts labelled alike are indistinguishable by label alone, so
    only those get their reference shown beside them; unique labels stay
    free of the noise."""
    seen: set[str] = set()
    shared: set[str] = set()
    for label in labels:
        if label in seen:
            shared.add(label)
        seen.add(label)
    return shared


def _reference_tag(ref: str) -> str:
    return f' <small><code>{html.escape(ref)}</code></small>'


def _roster_row(
    entry: dict[str, object], show_ref: bool = False, names: Iterable[AccountShown] = ()
) -> str:
    """One account of the push's roster. `names` is what an unnamed one may be bound to."""
    ref = str(entry.get("ref", ""))
    label = AccountShown.named(ref, str(entry.get("label", ""))).as_name()
    if show_ref:
        label += _reference_tag(ref)
    state = str(entry.get("state", ""))
    raw_count = entry.get("count", 0)
    count = raw_count if isinstance(raw_count, int) else 0
    held = plural(count, "transaction") if count else "no transactions yet"
    form = ""
    # "syncing" is the hook's name for bound; what the page may claim is
    # only that the account is bound, because a bound account that has
    # never been pushed (nothing applied for seven weeks) read as live.
    if state == "syncing":
        badge = '<span class="pill pill-ok">bound</span>'
        note = held + " - included in each push"
    elif state == "provision":
        badge = '<span class="pill pill-quiet">creates on next push</span>'
        note = held + (
            "" if count else " - created empty in Actual, fills as data arrives"
        )
    else:
        badge = '<span class="pill pill-bad">not bound - needs a name</span>'
        note = f"{held} - name it and the next push takes it"
        suggestion = _suggest_slug(str(entry.get("label", "")), ref)
        form = bind_form(ref, suggestion=suggestion, names=names)
    return (
        f'<div class="row"><strong>{label}</strong> {badge}'
        f'<br><span class="muted">{note}</span>{form}</div>'
    )


#: Seconds without a heartbeat after which queued work is called stuck. The
#: applier renews it every 60 seconds while a request runs.
_HEARTBEAT_STALE_SECONDS = APPLIER_STALE_SECONDS


def _heartbeat_reading(heartbeat: str, now: datetime) -> tuple[str, float | None]:
    """The heartbeat's clock time and its age in seconds; blank and None when
    it is absent or unparseable."""
    if heartbeat:
        with contextlib.suppress(ValueError):
            seen = datetime.fromisoformat(heartbeat.replace("Z", "+00:00"))
            return seen.strftime("%H:%M:%S"), (now - seen).total_seconds()
    return "", None


def _progress_sentence(raw: object) -> str:
    """What a request has got through so far, in counts only; empty unless
    the report is well formed."""
    progress = valid_progress(raw)
    if not progress:
        return ""
    done, total = f"{progress['done']:,}", f"{progress['total']:,}"
    if progress["phase"] == "removing":
        return f"removed {done} of {total} transactions so far, in the account being worked on"
    if progress["phase"] == "categorising":
        return f"set the category of {done} of {total} transactions so far"
    return f"worked through {done} of {total} transfer pairs so far"


def _applier_liveness(heartbeat: str, queued_count: int, now: datetime) -> str:
    """The queue's counterparty, made visible.

    Quiet fact when the applier is checking in; a warning naming the
    container when work is queued and nobody has looked at it - which
    otherwise reads as a silent, minutes-long mystery."""
    stamp, age_seconds = _heartbeat_reading(heartbeat, now)
    if not stamp:
        if queued_count:
            return (
                '<p class="warn">the applier has never checked this queue - '
                "look at the obdi-applier container</p>"
            )
        return ""
    if queued_count and age_seconds is not None and age_seconds > _HEARTBEAT_STALE_SECONDS:
        minutes = int(age_seconds // 60)
        return (
            f'<p class="warn">work is queued but the applier last checked '
            f"the queue at {stamp}Z ({minutes} min ago) - look at the "
            "obdi-applier container</p>"
        )
    return f'<p class="muted">applier last checked the queue at {stamp}Z</p>'


def _scheduler_row(
    scheduler_heartbeat: Callable[[], dict[str, object]] | None,
    now: datetime | None = None,
) -> str:
    """The pull loop's pulse, stated as what the scheduler is doing.

    "Container running" does not prove "loop looping", so the scheduler says
    for itself whether it completed, is waiting, is running a step, or failed
    one; see `scheduler_status` for how that is decided.
    """
    return scheduler_row(scheduler_heartbeat, now)


def _backfill_running_banner(
    backfill_status: Callable[[], dict[str, object]] | None,
    now: datetime | None = None,
) -> str:
    """The post-auth ladder announces itself: it races a five-minute
    window in a background thread, and its silence read as not-started -
    which sent a human off to race it manually, in parallel."""
    if backfill_status is None:
        return ""
    status: dict[str, object] = {}
    try:
        status = backfill_status() or {}
    except Exception:
        return ""
    if str(status.get("state", "")) != "running":
        return ""
    updated_raw = str(status.get("updated_at", ""))
    with contextlib.suppress(ValueError):
        updated = datetime.fromisoformat(updated_raw.replace("Z", "+00:00"))
        # A crashed thread must not banner forever: the ladder updates its
        # status every step, so a stale stamp means it is gone.
        # A press writes once at its start and once at its end, so it is given
        # the length of its lease rather than the ladder's per-step allowance.
        stale_after = 1800 if status.get("kind") == PRESS_KIND else 900
        if ((now or datetime.now(UTC)) - updated).total_seconds() > stale_after:
            return ""
    connection = html.escape(str(status.get("connection", "")))
    stage = str(status.get("stage", ""))
    if status.get("kind") == PRESS_KIND:
        return (
            f'<p class="warn">attended fetch running for {connection}: asking the '
            "provider now, in the background - the result appears below when it "
            "finishes, and pressing again meanwhile is refused</p>"
        )
    detail = "fetching deep history"
    if stage == "ladder":
        target = status.get("target")
        targets = status.get("targets")
        if isinstance(target, int) and isinstance(targets, int):
            detail = (
                f"walking history to each wall - account {target} of {targets}"
            )
        else:
            detail = "walking history to each wall"
    return (
        f'<p class="warn">post-authorisation backfill running for '
        f"{connection}: {detail} - it races the five-minute window in the "
        "background; no need to press anything</p>"
    )


def _rebuild_running_banner(
    rebuild_status: Callable[[], dict[str, object]] | None,
    rebuild_busy_note: Callable[[], str | None] | None = None,
) -> str:
    """Shown at the TOP of the page while a rebuild runs: the account
    listing below is a store mid-replay, and without a banner it
    masquerades as the truth.

    The banner and the gates that refuse a push, an audit, a prune or a
    bind must answer "is a rebuild in flight" from the same authority,
    or the page calls the store settled while every action on it is
    being refused. That authority is the busy note (the lease first, a
    status file stuck at running second); the status file on its own is
    only the progress detail, and it is absent for the whole window
    between taking the lease and the first status write.
    """
    status: dict[str, object] = {}
    if rebuild_status is not None:
        with contextlib.suppress(Exception):
            status = rebuild_status() or {}
    if str(status.get("state", "")) == "running":
        return _rebuild_status_line(lambda: status)
    note = ""
    if rebuild_busy_note is not None:
        with contextlib.suppress(Exception):
            note = (rebuild_busy_note() or "").strip()
    if not note:
        return ""
    return f'<p class="warn">{html.escape(note)}</p>'


@dataclass(frozen=True)
class _RebuildProgress:
    """What is known about a running rebuild, derived once.

    Deriving and rendering in one pass is what turned this display into a
    seven-clause sentence: each new fact was appended to whatever string
    existed, so the reading order followed the computation order and
    every addition needed another conditional fragment. Facts are worked
    out here and given a fixed home by the renderer, so adding one is a
    new row rather than another clause.

    Every field is optional because a status file may be written by an
    older build, and a missing fact must read as unknown rather than as
    zero.
    """

    started: str = ""
    artefacts: tuple[int, int] | None = None
    #: How big the artefact in flight is, and how far into it the replay
    #: has reached. Separate fields because the size is worth stating on
    #: its own - it explains a pause even when nothing reports position.
    artefact_size: int | None = None
    artefact_position: int | None = None
    records: tuple[int, int] | None = None
    transactions: int | None = None
    per_minute: float | None = None
    eta_minutes: float | None = None
    still_for: float | None = None
    #: Whether this status came from a build that reports within an
    #: artefact. It decides what a gap in updates MEANS: builds that tick
    #: per record should never go quiet, while older ones fall silent for
    #: the length of a big artefact as a matter of course.
    ticks_per_record: bool = False

    @property
    def fraction(self) -> float | None:
        if self.records is None or self.records[1] <= 0:
            return None
        return min(self.records[0] / self.records[1], 1.0)


def _parse_stamp(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _pair(status: dict[str, object], first: str, second: str) -> tuple[int, int] | None:
    """Two counts that only mean anything together."""
    left = status.get(first)
    right = status.get(second)
    if isinstance(left, int) and isinstance(right, int) and right > 0:
        return (left, right)
    return None


def _read_progress(status: dict[str, object], now: datetime) -> _RebuildProgress:
    started_raw = str(status.get("started_at", ""))
    began = _parse_stamp(started_raw)
    records = _pair(status, "records_done", "records_total")
    transactions = status.get("transactions")

    per_minute: float | None = None
    eta_minutes: float | None = None
    if began is not None and records is not None:
        elapsed = (now - began).total_seconds()
        # Below half a minute the rate says more about start-up than
        # about throughput, and an ETA drawn from it would be fiction.
        if elapsed > 30 and records[0] > 0:
            per_minute = records[0] / (elapsed / 60)
            remaining = max(records[1] - records[0], 0)
            if per_minute > 0 and remaining > 0:
                eta_minutes = max(remaining / per_minute, 1)

    still_for: float | None = None
    updated = _parse_stamp(str(status.get("updated_at", "")))
    if updated is not None:
        still_for = max((now - updated).total_seconds(), 0)

    size = status.get("current_records")
    position = status.get("records_in_flight")
    return _RebuildProgress(
        started=started_raw,
        artefacts=_pair(status, "done", "total"),
        artefact_size=size if isinstance(size, int) and size > 0 else None,
        artefact_position=position if isinstance(position, int) and position > 0 else None,
        records=records,
        transactions=transactions if isinstance(transactions, int) else None,
        per_minute=per_minute,
        eta_minutes=eta_minutes,
        still_for=still_for,
        ticks_per_record="records_in_flight" in status,
    )


def _stillness_note(progress: _RebuildProgress) -> str:
    """How long since the numbers moved, and whether that is worrying.

    The same silence means opposite things depending on what is
    reporting. A build that ticks per record should refresh every second,
    so a minute of quiet is a symptom; one that reports only at artefact
    boundaries goes quiet for the length of a large file as a matter of
    course. Saying "stuck" in the second case would be wrong, and saying
    "this is normal" in the first would hide a fault.
    """
    if progress.still_for is None:
        return ""
    seconds = progress.still_for
    if seconds < 10:
        return ""
    minutes = int(seconds // 60)
    if progress.ticks_per_record:
        if minutes < 1:
            return f"Last update {int(seconds)}s ago."
        return (
            f'<strong>No update for {minutes} min</strong> - this build '
            "reports every record, so it may be stuck."
        )
    if minutes < 1:
        return f"Last update {int(seconds)}s ago."
    return (
        f"Counts last moved {minutes} min ago; this build reports only at "
        "artefact boundaries, so a large one holds them still."
    )


def _rebuild_running_html(progress: _RebuildProgress) -> str:
    """One row per fact, each with a fixed home.

    Ordered by what a reader needs and in what order they need it: how
    far along, what has been banked, what is happening right now, how
    long it will take, whether it is healthy, and what it stops them
    doing. Anything unknown omits its row rather than collapsing the
    others together.
    """
    rows: list[str] = []

    heading = "Rebuilding derived data"
    records = progress.records
    fraction = progress.fraction
    if records is not None and fraction is not None:
        done, expected = records
        rows.append(
            f'<p><strong>{heading}</strong> <span class="muted">'
            f"{fraction * 100:.0f}%</span></p>"
            f'<progress value="{done}" max="{expected}" '
            'style="width:100%"></progress>'
        )
    else:
        rows.append(f"<p><strong>{heading}</strong></p>")

    if progress.records is not None:
        banked = f"{progress.records[0]:,} of {progress.records[1]:,} records"
        if progress.transactions is not None:
            banked += f" replayed into {plural(progress.transactions, 'transaction')}"
        rows.append(f"<p>{banked}.</p>")
    elif progress.transactions is not None:
        rows.append(f"<p>{plural(progress.transactions, 'transaction')} so far.</p>")

    if progress.artefacts is not None:
        where = f"Artefact {progress.artefacts[0]:,} of {progress.artefacts[1]:,}"
        if progress.artefact_size is not None:
            if progress.artefact_position is not None:
                # Position within the batch is stated as resolved-not-banked
                # on purpose: a batch commits once, at its end, so this
                # much is real work that a crash would still take back.
                where += (
                    f", {progress.artefact_position:,} of "
                    f"{progress.artefact_size:,} records into it "
                    "(not yet committed)"
                )
            else:
                where += f", which holds {progress.artefact_size:,} records"
        rows.append(f'<p class="muted">{where}.</p>')

    pace: list[str] = []
    if progress.per_minute is not None:
        pace.append(f"~{progress.per_minute:,.0f} records/min")
    if progress.eta_minutes is not None:
        pace.append(f"about {progress.eta_minutes:.0f} min remaining")
    note = _stillness_note(progress)
    if pace or note:
        # Only the first character is raised. str.capitalize() would
        # lower-case everything after it, quietly mangling any term that
        # is capitalised for a reason.
        sentence = ", ".join(pace)
        sentence = sentence[:1].upper() + sentence[1:]
        tail = ". ".join(part for part in [sentence, note] if part)
        rows.append(f'<p class="muted">{tail}</p>')

    rows.append(
        '<p class="muted">Started '
        f"{html.escape(progress.started)}. Refresh to follow it; deploys "
        "defer while it holds its lease.</p>"
    )
    return '<div class="warn">' + "".join(rows) + "</div>"


def _rebuild_status_line(
    rebuild_status: Callable[[], dict[str, object]] | None,
    now: datetime | None = None,
) -> str:
    if rebuild_status is None:
        return ""
    status: dict[str, object] = {}
    try:
        status = rebuild_status() or {}
    except Exception:
        return ""
    state = str(status.get("state", ""))
    if state == "running":
        return _rebuild_running_html(_read_progress(status, now or datetime.now(UTC)))
    if state == "done":
        badge = "ok" if status.get("ok") else "bad"
        finished = html.escape(instant_of(status.get("finished_at", "")))
        summary = html.escape(str(status.get("summary", ""))).replace(
            chr(10), "<br>"
        )
        return (
            f'<p><span class="pill pill-{badge}">last rebuild</span> '
            f'<span class="muted">{finished}: {summary}</span></p>'
        )
    return ""


def _via_label(source: str, connections: list[str] | None) -> str:
    """What an account row was fed BY: the witness, as specifically as known.

    The connection name when attribution knows it ("via halifax"), the
    bare pipe when it does not ("via truelayer") - never a guess dressed
    as a name. Several connections on one pipe all get named, because
    that is exactly the situation the label exists to disambiguate.
    """
    if connections:
        return ", ".join(connections)
    return source


def _rebuild_history_html(
    recent_rebuilds: Callable[[], list[dict[str, object]]] | None,
) -> str:
    """The cost record over time, from rows rather than log-greps.

    Each run stores what the timings flag prints, so "is it getting
    slower as the corpus grows" is answered by this table - which is
    exactly the question the journal decision is parked on.
    """
    if recent_rebuilds is None:
        return ""
    try:
        runs = recent_rebuilds()
    except Exception:
        return ""
    if not runs:
        return ""

    rows = []
    for run in runs:
        ok = bool(run.get("ok"))
        badge = "ok" if ok else "bad"
        started = str(run.get("started_at", ""))
        finished = str(run.get("finished_at", ""))
        duration = ""
        with contextlib.suppress(ValueError):
            span = datetime.fromisoformat(
                finished.replace("Z", "+00:00")
            ) - datetime.fromisoformat(started.replace("Z", "+00:00"))
            duration = f"{span.total_seconds():,.0f}s"
        records = run.get("records_total")
        transactions = run.get("transactions")
        # Both figures measure REPLAY WORK, and neither is a holding. An arrow
        # between them said otherwise: `43,015 records -> 46,640` reads as
        # "became 46,640 transactions", and the store it was rendered from held
        # 8,760, with 17,219 sightings behind them. The second figure counts a
        # resolution per record processed, so a payment reported by five
        # overlapping fetches is counted five times - which is why it can
        # EXCEED the record count and still be right. Naming them is the whole
        # fix; the arithmetic was never wrong.
        volume = ""
        if isinstance(records, int):
            volume = f"{records:,} records read"
            if isinstance(transactions, int):
                volume += f", {transactions:,} resolutions to a transaction"
        timings = run.get("timings")
        slowest = ""
        if isinstance(timings, dict) and timings:
            # A step records as `phase/step`: it is named beside its phase and
            # is never the slowest phase itself.
            phases = [(n, f) for n, f in timings.items() if "/" not in str(n)]
            name, figures = phases[0] if phases else next(iter(timings.items()))
            if isinstance(figures, dict):
                slowest = f"{html.escape(str(name))} {figures.get('seconds')}s"
                steps = [
                    (str(n)[len(str(name)) + 1 :], f)
                    for n, f in timings.items()
                    if str(n).startswith(f"{name}/") and isinstance(f, dict)
                ]
                if steps:
                    step, step_figures = steps[0]
                    slowest += (
                        f" (slowest step {html.escape(step)} {step_figures.get('seconds')}s)"
                    )
        rows.append(
            "<tr>"
            f'<td><span class="pill pill-{badge}">{"ok" if ok else "failed"}</span></td>'
            f"<td>{html.escape(instant_of(finished))}</td>"
            f"<td>{duration}</td>"
            f"<td>{volume}</td>"
            f'<td class="muted">{slowest}</td>'
            f'<td class="muted">{html.escape(str(run.get("build", "")))}</td>'
            "</tr>"
        )
    return (
        "<h3>Recent rebuilds</h3>"
        '<div style="overflow-x:auto"><table>'
        "<tr><th></th><th>finished</th><th>took</th><th>replay work</th>"
        "<th>slowest phase</th><th>build</th></tr>"
        + "".join(rows)
        + "</table></div>"
        # Said beside the numbers rather than in a note elsewhere, because the
        # comparison that misled was made ON this table.
        '<p class="muted">What the replay did, not what the store holds. A '
        "payment several artefacts report is resolved once per report, so "
        "resolutions run well ahead of the transactions that survive merging."
        "</p>"
    )


def _probe_result_html(report: object) -> str:
    """The verdict first, then exactly the numbers behind it.

    The wording comes from the report itself, which states no more than
    the single response proved - a probe page that editorialised beyond
    its evidence would poison the decision it exists to inform.
    """
    verdict = ""
    with contextlib.suppress(Exception):
        verdict = str(report.verdict())  # type: ignore[attr-defined]
    cutoff = html.escape(str(getattr(report, "cutoff", "")))
    decisive = bool(getattr(report, "before_cutoff", 0))

    rows_html = ""
    for account in getattr(report, "accounts", []) or []:
        rows_html += (
            "<tr>"
            f"<td>{html.escape(str(getattr(account, 'label', '')))}</td>"
            f"<td>{getattr(account, 'items', 0):,}</td>"
            f"<td>{getattr(account, 'before_cutoff', 0):,}</td>"
            "<td class=muted>"
            + html.escape(str(getattr(account, "oldest_transaction_time", ""))[:19])
            + "</td><td class=muted>"
            + html.escape(str(getattr(account, "newest_transaction_time", ""))[:19])
            + "</td>"
            "</tr>"
        )
    problems = "".join(
        f"<p class=warn>{html.escape(str(problem))}</p>"
        for problem in getattr(report, "problems", []) or []
    )

    pill = "ok" if decisive else "warn"
    return (
        f'<h3>changesSince probe</h3>'
        f'<p class="muted">cutoff {cutoff}</p>'
        f'<p><span class="pill pill-{pill}">'
        f'{"decisive" if decisive else "not decisive"}</span> '
        f"{html.escape(verdict)}</p>"
        '<div style="overflow-x:auto"><table>'
        "<tr><th>account</th><th>items</th><th>transactionTime before cutoff</th>"
        "<th>oldest txn</th><th>newest txn</th></tr>"
        f"{rows_html}</table></div>"
        f"{problems}"
        '<p class="muted">Every response above was landed in layer 0 with its '
        "asked-for cutoff recorded, so this experiment is replayable "
        "evidence, not a screenshot.</p>"
        + BACK_TO_ADMIN
    )


def _add_a_bank_section(available: bool) -> str:
    """The way in to a bank authorisation, or a plain statement that there is none.

    When no provider is configured the section STAYS, and says so. Omitting it
    would be tidier and worse: a person arriving at the page cannot tell a
    deployment that does not do banks from one whose bank section is broken today,
    and the second reading is the one people act on - by restarting a service that
    was never wrong. The wording names the cause and the remedy, so the page
    answers the question instead of prompting a search through configuration.
    """
    if not available:
        return (
            "<h2>Add a bank</h2>\n"
            '<p>Bank authorisation is <strong>not configured</strong> '
            "on this instance, so there is no bank to add and no feed to expect. "
            "Statements, imports, categorisation and coverage are unaffected.</p>\n"
            '<p class="muted" style="font-size:.9rem">Set a provider client id, its '
            "redirect URI and its secret to enable it.</p>"
        )
    return """<h2>Add a bank</h2>
<form action="/connect" method="get">
  <p><input name="name" aria-label="Connection name"
     placeholder="a name you will recognise, e.g. halifax" required></p>
  <p><button class="button" type="submit"
     style="width:100%;font-size:inherit;cursor:pointer">Connect</button></p>
</form>
<p class="muted" style="font-size:.9rem">Reconnecting keeps the same name on purpose:
a new name would create a second connection to the same bank.</p>"""


def _probe_section_html(
    available: bool,
    probe_suggestions: Callable[[], list[object]] | None,
) -> str:
    """The changesSince experiment as buttons.

    The naive probe is ambiguous - an empty answer is what BOTH possible
    semantics produce on a quiet account - so the suggestions row is the
    heart of this section: cutoffs derived from amendments the store has
    already witnessed, each placed between a transaction's own time and
    the moment its record changed. Only update-time filtering can return
    that item, so one tap gives a decisive answer.
    """
    if not available:
        return ""
    suggestions = []
    if probe_suggestions is not None:
        with contextlib.suppress(Exception):
            suggestions = probe_suggestions()

    def form(cutoff: str, label: str, note: str = "") -> str:
        return (
            '<form method="post" action="/starling-probe" '
            'style="display:inline-block;margin:.2rem .3rem .2rem 0">'
            f'<input type="hidden" name="cutoff" value="{html.escape(cutoff)}">'
            '<button class="button" type="submit" '
            'style="border:0;cursor:pointer;padding:.4rem .7rem">'
            f"{html.escape(label)}</button>"
            f'{f"<span class=muted> {html.escape(note)}</span>" if note else ""}'
            "</form>"
        )

    now = datetime.now(UTC)
    presets = "".join(
        form((now - timedelta(days=days)).isoformat().replace("+00:00", "Z"), label)
        for days, label in ((7, "7 days ago"), (28, "28 days ago"), (90, "90 days ago"))
    )
    straddles = "".join(
        form(
            str(getattr(s, "cutoff", "")),
            f"straddle amendment {getattr(s, 'item_hint', '')}",
            f"txn {str(getattr(s, 'transaction_time', ''))[:10]}, "
            f"changed {str(getattr(s, 'changed_at', ''))[:10]}",
        )
        + "<br>"
        for s in suggestions
    )
    if not straddles:
        straddles = (
            '<p class="muted">No amendment straddles available yet - the store '
            "has not witnessed a feed item change. Presets still answer the "
            '"anything new since" question; the semantics question needs an '
            "amendment to straddle.</p>"
        )

    return (
        "<h3>Starling changesSince probe</h3>"
        '<p class="muted">One read-only ask that decides the sync design: '
        "does changesSince return items by when they HAPPENED or by when "
        "their record last CHANGED? A cutoff placed between a known "
        "amendment's two timestamps distinguishes the two - only "
        "update-time filtering can return that item. Every response lands "
        "in layer 0 as evidence.</p>"
        f"<p>{presets}</p>"
        f"<p>Decisive cutoffs, from amendments the store has seen:<br>{straddles}</p>"
        '<form method="post" action="/starling-probe" '
        'style="display:flex;gap:.4rem;margin:.35rem 0">'
        '<input name="cutoff" placeholder="or any cutoff: 2026-08-03T09:00:00Z" '
        'style="flex:1">'
        '<button class="button" type="submit" '
        'style="border:0;cursor:pointer">Probe</button></form>'
    )


def _danger_zone(
    rebuild_available: bool,
    forget_available: bool,
    rebuild_status: Callable[[], dict[str, object]] | None = None,
    recent_rebuilds: Callable[[], list[dict[str, object]]] | None = None,
) -> str:
    if not (rebuild_available or forget_available):
        return ""
    parts = [
        "<h2>Danger zone</h2>",
        '<p class="muted">Administrative repairs. Each asks for '
        "confirmation; none touches the stored raw artefacts.</p>",
    ]
    def checkbox(confirms: str) -> str:
        """A confirmation that says what it confirms, never a bare "I understand"."""
        return (
            '<label class="tick">'
            '<input type="checkbox" name="confirm" value="yes" required> '
            f"I understand this will {confirms}</label>"
        )

    button_style = 'style="width:100%;font-size:inherit;cursor:pointer"'
    if rebuild_available:
        parts.append(_rebuild_status_line(rebuild_status))
        parts.append(_rebuild_history_html(recent_rebuilds))
        parts.append(
            '<form method="post" action="/rebuild-derived">'
            "<p>Wipe the derived transaction layer and replay every raw "
            "artefact through the current account map and rules - binds "
            "made since the artefacts landed are applied, so transactions and "
            "coverage consolidate under one name per account. Fixes "
            "duplicated or misfiled transactions; identities are content-keyed, so "
            "downstream imports dedupe cleanly. Runs in the background - "
            "the result appears here.</p>"
            # Says what SURVIVES, not only what is safe. The previous copy
            # reassured the reader that layer 0 is untouched and left every
            # other question open, at the door of the one operation that
            # deletes derived rows wholesale - so the reader had to guess
            # about the two things here that no replay can reproduce.
            "<p class=\"muted\">Your own work is kept: categories and payees "
            "you have set, and review decisions you have already made. "
            "Unresolved review flags are raised again by the current rules "
            "rather than carried over, so a flag the rules have since learned "
            "to settle does not come back.</p>"
            + checkbox("rebuild every derived transaction from the stored originals")
            + f'<p><button class="button danger" type="submit" {button_style}>'
            "Rebuild from raw</button></p></form>"
        )
    if forget_available:
        parts.append(
            '<form method="post" action="/forget-actual-bindings">'
            "<p>Forget which Actual account each canonical account maps to "
            "(names are kept). Use after deleting accounts on the Actual "
            "side: the next push re-provisions by name, reusing any "
            "same-named accounts that still exist.</p>"
            + checkbox("forget which Actual account each of obdi's accounts is linked to")
            + f'<p><button class="button danger" type="submit" {button_style}>'
            "Forget Actual account links</button></p></form>"
        )
    return "".join(parts)


def _result_row(result: dict[str, object]) -> str:
    """One sync outcome, whatever its kind - shared by the homepage
    section (newest handful) and the full history page.

    Dispatch is a lookup in the renderer table rather than a chain of
    comparisons with a renderer on the end: a chain answers an unknown
    kind with whichever renderer sits in the fallback, so a destructive
    outcome this build cannot read would be announced as a successful
    push. `result_kind` says what an unnamed kind is; a NAMED kind nobody
    renders is reported as such.
    """
    kind = result_kind(result)
    renderer = _RESULT_ROWS.get(kind)
    if renderer is None:
        return _unknown_kind_result_row(result, kind)
    return renderer(result)


def _push_result_row(result: dict[str, object]) -> str:
    ok = bool(result.get("ok"))
    badge = (
        '<span class="pill pill-ok">applied</span>'
        if ok
        else '<span class="pill pill-bad">failed</span>'
    )
    detail = (
        f"{result.get('added', 0)} added, "
        f"{plural(_count_of(result.get('provisioned')), 'account')} provisioned"
        f"{_push_transfer_note(result.get('transfers'))}"
        if ok
        else html.escape(str(result.get("error", "")))
    )
    stamp = html.escape(str(result.get("finished_at", ""))[:16].replace("T", " "))
    skipped = skipped_pairs_block(result.get("transfers")) if ok else ""
    relinked = relinked_pairs_block(result.get("transfers")) if ok else ""
    return (
        f'<div class="row"><strong>{stamp}Z</strong> {badge}'
        f'<br><span class="muted">{detail}</span>{relinked}{skipped}</div>'
    )


def _push_transfer_note(transfers: object) -> str:
    """What the push's linking step did, as counts and nothing else.

    A result from an applier that predates linking carries no `transfers`
    and says nothing about them, rather than claiming none were linked.
    """
    if not isinstance(transfers, dict):
        return ""
    skipped = transfers.get("skipped")
    skipped_total = (
        sum(_count_of(n) for n in skipped.values()) if isinstance(skipped, dict) else 0
    )
    relinked = (
        f"{_count_of(transfers.get('relinked'))} re-linked, " if "relinked" in transfers else ""
    )
    return (
        f", transfers: {_count_of(transfers.get('linked'))} linked, "
        f"{relinked}"
        f"{_count_of(transfers.get('already_linked'))} already linked, "
        f"{skipped_total} skipped, {_count_of(transfers.get('failed'))} failed"
    )


def _unknown_kind_result_row(result: dict[str, object], kind: str) -> str:
    """A result whose kind this build has no renderer for.

    Named and shown with its own contents rather than dropped or guessed
    at: the applier and the page are deployed separately, so the page
    meeting a kind it does not know means the two are out of step, and
    the outcome is still worth reading by eye.
    """
    stamp = html.escape(str(result.get("finished_at", ""))[:16].replace("T", " "))
    evidence = ", ".join(
        f"{html.escape(str(key))} {html.escape(str(value))}"
        for key, value in result.items()
        if key not in {"kind", "finished_at", "request"}
    )
    return (
        f'<div class="row"><strong>{stamp}Z</strong> '
        f'<span class="pill pill-bad">unknown result kind: '
        f"{html.escape(kind)}</span><br>"
        f'<span class="muted">this build cannot read it - the applier is '
        f"newer than the page. {evidence}</span></div>"
    )


def _prune_result_row(result: dict[str, object]) -> str:
    stamp = html.escape(str(result.get("finished_at", ""))[:16].replace("T", " "))
    if not result.get("ok"):
        return (
            f'<div class="row"><strong>{stamp}Z</strong> '
            '<span class="pill pill-bad">prune failed</span>'
            f'<br><span class="muted">{html.escape(str(result.get("error", "")))}'
            "</span></div>"
        )
    raw = result.get("accounts")
    accounts = [a for a in raw if isinstance(a, dict)] if isinstance(raw, list) else []
    removed_total = sum(_count_of(a.get("removed")) for a in accounts)
    refused_total = sum(1 for a in accounts if a.get("refused"))
    stopped_total = sum(1 for a in accounts if a.get("stopped"))
    lines = []
    for account in accounts:
        name = html.escape(str(account.get("name") or account.get("account_id", "")))
        if account.get("refused"):
            lines.append(
                f'<span class="warn">{name}: refused, nothing deleted - '
                f"{html.escape(str(account.get('refused')))}</span>"
            )
            continue
        if account.get("skipped"):
            lines.append(
                f'<span class="warn">{name}: '
                f"{html.escape(str(account.get('skipped')))}</span>"
            )
            continue
        removed = _count_of(account.get("removed"))
        left: list[str] = []
        unlinked = _count_of(account.get("unlinked"))
        if unlinked:
            left.append(
                f"{unlinked} of them {'was' if unlinked == 1 else 'were'} a linked "
                "transfer leg, unlinked first, and the other "
                f"{'leg' if unlinked == 1 else 'legs'} kept"
            )
        linked = _count_of(account.get("linked_left"))
        if linked:
            reasons = account.get("left")
            why = (
                "; ".join(
                    f"{_count_of(number)} because "
                    f"{html.escape(STAY_REASONS.get(str(reason), str(reason)))}"
                    for reason, number in sorted(reasons.items())
                )
                if isinstance(reasons, dict)
                else ""
            )
            left.append(
                f"{linked} linked transfer {'leg' if linked == 1 else 'legs'} left"
                + (f" ({why})" if why else "")
            )
        foreign = _count_of(account.get("foreign_ids"))
        if foreign:
            left.append(
                f"{plural(foreign, 'transaction')} carrying another importer's id left"
            )
        if removed or left:
            said = f"removed {removed} orphaned {'import' if removed == 1 else 'imports'}"
            lines.append(f'<span class="muted">{name}: {"; ".join([said, *left])}</span>')
        if account.get("stopped"):
            # A stop means rows may be half-changed, so it is shown as a fault
            # and not as a footnote to the count.
            lines.append(
                f'<span class="warn"><strong>{name}: stopped</strong> - '
                f"{html.escape(str(account.get('stopped')))}</span>"
            )
    if stopped_total:
        pill = (
            f'<span class="pill pill-bad">prune stopped on {stopped_total} '
            f"{'account' if stopped_total == 1 else 'accounts'}: "
            f"{removed_total} removed</span>"
        )
    elif refused_total:
        pill = (
            f'<span class="pill pill-bad">prune {"partly " if removed_total else ""}'
            f"refused: {removed_total} removed, {refused_total} refused</span>"
        )
    else:
        pill = f'<span class="pill pill-ok">pruned ({removed_total} removed)</span>'
    return (
        f'<div class="row"><strong>{stamp}Z</strong> {pill}<br>'
        + "<br>".join(lines)
        + "</div>"
    )


def _audit_sample_entry(item: object) -> str:
    if not isinstance(item, dict):
        return html.escape(str(item))
    parts: list[str] = []
    for key, value in item.items():
        if isinstance(value, dict):
            inner = ", ".join(
                text
                for text in (
                    _audit_sample_field(sub_key, sub_value)
                    for sub_key, sub_value in value.items()
                )
                if text
            )
            parts.append(f"{html.escape(str(key))}({inner})")
        else:
            text = _audit_sample_field(str(key), value)
            if text:
                parts.append(text)
    actual, store = item.get("actual"), item.get("store")
    if (
        isinstance(actual, dict)
        and isinstance(store, dict)
        and actual.get("amount") != store.get("amount")
    ):
        # Said in words: the figures themselves are not shown on a page
        # that is served on a GET.
        parts.append("amount differs")
    return " ".join(parts)


def _audit_sample_field(key: str, value: object) -> str:
    # No amount is ever rendered here - this section is served on a GET,
    # and no GET shows a monetary value. Ids and dates are what a person
    # searches on, so they are shown bare; anything else is labelled with
    # the key it arrived under.
    if key == "amount":
        return ""
    if key in {"imported_id", "date"}:
        return html.escape(str(value))
    return f"{html.escape(key)} {html.escape(str(value))}"


def _audit_sample_lines(account: dict[str, object]) -> list[str]:
    """The rows behind the counts, as the applier sampled them.

    A count says how bad it is; the sample says where to start looking,
    and the applier already pays to compute it - "missing 37" with the
    ids dropped on the floor cannot be acted on without a shell. Every
    "<category>_sample" key present is rendered, so a category added on
    the applier's side arrives on the page rather than waiting for this
    function to learn its name. The sample is capped upstream, so it
    carries the count it was drawn from.
    """
    lines: list[str] = []
    for key in sorted(account):
        if not key.endswith("_sample"):
            continue
        sample = account[key]
        if not isinstance(sample, list) or not sample:
            continue
        category = key[: -len("_sample")]
        total = account.get(category)
        denominator = (
            total
            if isinstance(total, int) and not isinstance(total, bool)
            else len(sample)
        )
        entries = "; ".join(_audit_sample_entry(item) for item in sample)
        lines.append(
            f'<span class="muted">{html.escape(category)} - showing '
            f"{len(sample)} of {denominator}: {entries}</span>"
        )
    return lines


def _audit_difference_sentences(
    account: dict[str, object], differences: dict[str, object]
) -> list[str]:
    """One sentence per difference: what it means as applier/audit.mjs
    defines it, and what, if anything, answers it. HTML-safe on return.

    Where the applier's code does not settle the right action the sentence
    says so rather than advising: a diverged payment is not corrected by a
    push (only opening-balance rows are, in applyOpeningBalances), and
    nothing removes a duplicate. A category not named here is reported
    with its count and said to be unknown, so it still reads as a difference.
    """
    sentences: list[str] = []
    expected = _count_of(account.get("expected"))
    for key in _AUDIT_NAMED_DIFFERENCES:
        if key not in differences:
            continue
        n = _count_of(differences[key])
        if key == "missing":
            one = n == 1
            sentences.append(
                f"{n} expected {'transaction is' if one else 'transactions are'} not in "
                "Actual "
                f"- the next push adds {'it' if one else 'them'}"
            )
        elif key == "orphaned" and expected == 0:
            sentences.append(
                f"{plural(n, 'transaction')} in Actual {'carries' if n == 1 else 'carry'} an "
                "imported id, but nothing is sent for this account now - "
                f"{'it comes' if n == 1 else 'they come'} from an earlier "
                "binding or mapping. Remove orphaned imports will not clear "
                f"{'it' if n == 1 else 'them'}: it skips an account that "
                "expects nothing. Under Remove orphaned imports, this account "
                "has a clearing form of its own"
            )
        elif key == "orphaned":
            will_go, staying = removal_split(account, n)
            if will_go is None:
                # An audit that gave no split, or one that does not add up to
                # the count: no figure is claimed for what a removal would do.
                remedy = (
                    "Remove orphaned imports deletes those that are obdi's "
                    "own, unlinking a leg of a linked transfer first; a transaction "
                    "with another importer's id is left alone"
                )
            else:
                left = sum(staying.values())
                reasons = "; ".join(
                    f"{count} because {STAY_REASONS.get(reason, reason)}"
                    for reason, count in sorted(staying.items())
                )
                remedy = (
                    f"Remove orphaned imports will remove {will_go} and leave "
                    + (f"{left} ({reasons})" if left else "none")
                    + "; one that is a leg of a linked transfer is unlinked "
                    "first, so the other leg stays"
                )
            sentences.append(
                f"{plural(n, 'transaction')} in Actual {'carries' if n == 1 else 'carry'} an "
                "imported id this account does not expect, usually left by an earlier "
                f"binding or mapping. {remedy}"
            )
        elif key == "diverged":
            sentences.append(
                f"{plural(n, 'transaction')} in Actual "
                f"{'differs' if n == 1 else 'differ'} in date "
                "or value from what obdi expects. A push corrects only "
                "opening-balance transactions, so no action is offered for the rest "
                "yet"
            )
        elif key == "duplicated":
            sentences.append(
                f"{n} imported {'id appears' if n == 1 else 'ids appear'} on "
                "more than one transaction in Actual, which inflates the balance. "
                "No action is offered for this yet"
            )
    if "balance" in differences:
        sentences.append(
            "the balance in Actual is not the sum of the transactions obdi expects"
            + (
                "; transactions entered by hand count in Actual's balance and can "
                "explain this"
                if _count_of(account.get("human"))
                else ""
            )
        )
    if "unlinked_transfers" in differences:
        n = _count_of(differences["unlinked_transfers"])
        sentences.append(
            f"{n} transfer {'pair' if n == 1 else 'pairs'} not linked - a push "
            "links what it can and names each pair it skips and why; most "
            "reasons stay until the transactions are changed in Actual"
        )
    sentences = [html.escape(s, quote=False) for s in sentences]
    for key in sorted(differences):
        if (
            key in _AUDIT_NAMED_DIFFERENCES
            or key in _AUDIT_WORDED_DIFFERENCES
        ):
            continue
        sentences.append(
            f"{html.escape(key)} {html.escape(str(differences[key]))} - not a "
            "category this page knows, so read it as a difference to look at"
        )
    return sentences


#: How each step of an align is named for a reader, and where "stopped at" puts it.
_ALIGN_STEP_WORDS = {
    "push": "push",
    "audit": "audit",
    "prune": "remove",
    "push_again": "push again",
    "audit_final": "audit again",
}
_ALIGN_STOPPED_AT = {
    "push": "the push step",
    "audit": "the audit step",
    "prune": "the removal step",
    "push_again": "the second push step",
    "audit_final": "the final audit step",
}


def _align_result_row(result: dict[str, object]) -> str:
    """One alignment: a verdict, the steps that ran, and where and why it stopped.

    Each step's own result is listed beside this one in the history, as it is for a push,
    an audit, or a removal on its own (`actual_push.expand_align`), so only the verdict and
    the order are said here. A result with no `complete` flag is a result this build cannot
    read, and is never reported as a success.
    """
    stamp = html.escape(str(result.get("finished_at", ""))[:16].replace("T", " "))
    if not result.get("ok"):
        return (
            f'<div class="row"><strong>{stamp}Z</strong> '
            '<span class="pill pill-bad">align failed</span>'
            f'<br><span class="muted">{html.escape(str(result.get("error", "")))}'
            "</span></div>"
        )
    complete = result.get("complete")
    if not isinstance(complete, bool):
        return (
            f'<div class="row"><strong>{stamp}Z</strong> '
            '<span class="pill pill-bad">align result not understood</span>'
            '<br><span class="muted">this build cannot read it - the applier is newer '
            "than the page.</span></div>"
        )
    raw = result.get("steps")
    steps = [s for s in raw if isinstance(s, dict)] if isinstance(raw, list) else []
    ran = [
        _ALIGN_STEP_WORDS.get(str(s.get("step")), html.escape(str(s.get("step"))))
        for s in steps
        if "skipped" not in s
    ]
    skipped = [
        f"{_ALIGN_STEP_WORDS.get(str(s.get('step')), html.escape(str(s.get('step'))))}: "
        f"skipped - {html.escape(str(s.get('skipped')))}"
        for s in steps
        if "skipped" in s
    ]
    detail = f"steps that ran: {', '.join(ran) or 'none'}"
    if skipped:
        detail += "<br>" + "<br>".join(skipped)
    if complete:
        badge = '<span class="pill pill-ok">aligned</span>'
    else:
        where = _ALIGN_STOPPED_AT.get(
            str(result.get("stopped_at")), html.escape(str(result.get("stopped_at")))
        )
        badge = f'<span class="pill pill-bad">stopped at {where}</span>'
        detail += f"<br>{html.escape(str(result.get('stopped', '')))}"
    return (
        f'<div class="row"><strong>{stamp}Z</strong> {badge}'
        f'<br><span class="muted">{detail}</span></div>'
    )


def _audit_result_row(result: dict[str, object]) -> str:
    """One audit outcome, summarised: `web_actual.audit_row` builds it."""
    from .web_actual import audit_row

    return audit_row(result)


#: One renderer per queue kind, keyed by the kind the applier stamps on
#: its result. A test reads namespaces.QUEUE_KINDS and fails when a kind
#: in the registry has no entry here, so the table cannot fall behind the
#: kinds the applier is allowed to emit.
_RESULT_ROWS: dict[str, Callable[[dict[str, object]], str]] = {
    "push": _push_result_row,
    "audit": _audit_result_row,
    "prune": _prune_result_row,
    "empty": empty_result_row,
    "marker": marker_result_row,
    "align": _align_result_row,
    "categories": web_actual_categories.categories_result_row,
}


@dataclass(frozen=True)
class _ResultHistory:
    """The sync results a history hook handed over, and what it admits
    it left behind.

    The results directory is read with a cap and with unreadable files
    skipped, and both are invisible in the rows themselves: a page that
    prints the length of what it was given describes its own list, not
    the record. The totals ride alongside the rows so the page can state
    the denominator, and a hook that reports no total is said to report
    no total rather than being taken as complete.
    """

    results: tuple[dict[str, object], ...] = ()
    #: How many results exist to be shown, or None when the hook cannot say.
    total: int | None = None
    #: Result files that could not be read, named where the hook names them.
    unreadable: tuple[str, ...] = ()
    unreadable_count: int = 0


def _read_history(payload: object) -> _ResultHistory:
    """Accept either shape a history hook may hand back: a bare list of
    results, or a mapping carrying the same list with its totals."""
    if isinstance(payload, dict):
        raw = payload.get("results")
        results = (
            tuple(r for r in raw if isinstance(r, dict))
            if isinstance(raw, list)
            else ()
        )
        total = payload.get("total")
        unreadable_raw = payload.get("unreadable")
        names: tuple[str, ...] = ()
        count = 0
        if isinstance(unreadable_raw, list):
            names = tuple(str(name) for name in unreadable_raw)
            count = len(names)
        elif isinstance(unreadable_raw, int) and not isinstance(unreadable_raw, bool):
            count = unreadable_raw
        return _ResultHistory(
            results=results,
            total=(
                total
                if isinstance(total, int) and not isinstance(total, bool)
                else None
            ),
            unreadable=names,
            unreadable_count=count,
        )
    if isinstance(payload, list):
        return _ResultHistory(
            results=tuple(r for r in payload if isinstance(r, dict))
        )
    return _ResultHistory()


def _history_summary(history: _ResultHistory) -> str:
    """The count line, with its denominator and its omissions."""
    shown = len(history.results)
    if history.total is None:
        sentence = (
            f"{plural(shown, 'result')} shown - this history hook reports no total, "
            "so whether older results were left out is unknown"
        )
    elif history.total > shown:
        sentence = (
            f"showing {shown} of {plural(history.total, 'result')} - the newest "
            "ones, the rest are on disk only"
        )
    else:
        sentence = f"{shown} of {plural(history.total, 'result')}"
    if history.unreadable_count:
        named = (
            ": " + ", ".join(html.escape(name) for name in history.unreadable)
            if history.unreadable
            else " (not named by the hook)"
        )
        sentence += (
            f". {plural(history.unreadable_count, 'result file')} could not be read"
            f"{named}"
        )
    return f'<p class="muted">{sentence}</p>'


def _queued_kind_note(kind: str) -> str:
    """How a queued envelope names itself in its pill.

    Every registered kind carries its own name. A push adds rows to
    Actual and a prune deletes them, so a label written for one kind
    only leaves the rest sharing a pill with no way to tell which piece
    of work is waiting.
    """
    if not kind:
        return ""
    if kind in QUEUE_KINDS:
        return f" ({html.escape(kind)})"
    return f" (unknown kind: {html.escape(kind)})"


def _actual_rows(
    actual_status: Callable[[], list[dict[str, object]]] | None,
    push_available: bool,
    actual_roster: Callable[[], list[dict[str, object]]] | None = None,
    actual_queue: Callable[[], list[dict[str, object]]] | None = None,
    audit_available: bool = False,
    actual_heartbeat: Callable[[], str] | None = None,
    prune_available: bool = False,
    empty_available: bool = False,
    marker_available: bool = False,
    align_available: bool = False,
    configured: bool = True,
    now: datetime | None = None,
    categories_available: bool = False,
) -> str:
    """The Actual page's body; `web_actual.actual_rows` builds it."""
    from .web_actual import actual_rows

    return actual_rows(
        actual_status,
        push_available,
        actual_roster,
        actual_queue,
        audit_available,
        actual_heartbeat,
        prune_available,
        empty_available,
        marker_available,
        align_available,
        configured,
        now,
        categories_available,
    )


def _empty_plan(results: list[dict[str, object]]) -> tuple[EmptyPlan | None, str | None]:
    """What an empty would delete, from the newest audit, unless an empty has
    finished since that audit: the audit then describes a budget that is gone."""
    audit = _newest_of_kind(results, "audit")
    newest_empty = _newest_of_kind(results, "empty")
    emptied_since = (
        audit is not None
        and newest_empty is not None
        and str(newest_empty.get("finished_at", "")) > str(audit.get("finished_at", ""))
    )
    return plan_from_audit(audit, emptied_since=emptied_since)


def _newest_of_kind(
    results: list[dict[str, object]], kind: str
) -> dict[str, object] | None:
    """The newest result of one kind."""
    matching = [r for r in results if result_kind(r) == kind]
    return max(matching, key=lambda r: str(r.get("finished_at", "")), default=None)


def _stamp_z(result: dict[str, object]) -> str:
    """A result's finish time as the row lists write it: date and minute on the page's clock."""
    return html.escape(instant_of(result.get("finished_at", "")))


#: The times `ingest/tiers.py` keeps, in words.
_PULL_TIERS = {
    "tier-last-daily": "last daily pull",
    "tier-last-weekly": "last weekly pull",
}


def _knowledge_rows(
    provider_knowledge: Callable[[], list[dict[str, object]]] | None,
    names: AccountsShown,
) -> str:
    """What the pulls have learnt, per connection - shown where decisions
    get made. Fact keys are translated for reading; unknown keys pass
    through raw rather than being hidden."""
    if provider_knowledge is None:
        return ""
    try:
        facts = provider_knowledge()
    except Exception:
        return ""
    if not facts:
        return ""
    lines = []
    for row in facts:
        fact = str(row.get("fact", ""))
        value = html.escape(str(row.get("value", "")))
        connection = html.escape(str(row.get("connection_id", "")))
        if fact == "reconnect_drift":
            lines.append(
                f'<li class="bad"><strong>{connection}</strong> - reconnect '
                f"drift: {value} "
                f'<span class="muted">'
                f'({html.escape(str(row.get("observed_at", ""))[:10])})</span></li>'
            )
            continue
        if fact == "accepted_backfill_days":
            text = f"accepted backfill window: {value} days"
        elif fact == "sca_window_minutes":
            text = f"deep-history window after authentication: {value} min"
        elif fact.startswith("history_boundary:"):
            # In full where nothing names the account: cut short, two of them read the same.
            shown = names.of(fact.split(":", 1)[1])
            text = f"{shown.as_name()}: the bank gives no history before {value}"
        elif fact in _PULL_TIERS:
            text = f"{_PULL_TIERS[fact]}: {html.escape(instant_of(row.get('value', '')))}"
        else:
            text = f"{html.escape(fact)}: {value}"
        lines.append(
            f'<li><strong>{connection}</strong> - {text} '
            f'<span class="muted">'
            f'({html.escape(str(row.get("observed_at", ""))[:10])})</span></li>'
        )
    return (
        "<h2>What the pulls have learnt</h2>"
        "<p>Per connection, from real refusals and grants - a stricter bank "
        "shows up here as different numbers.</p>"
        f"<ul>{''.join(lines)}</ul>"
    )


def _extend_suggestions(accounts: list[ExtendableAccount]) -> dict[str, str]:
    """A suggested canonical name per unbound account, batch-aware.

    The display is "Title (TYPE)". A real title slugs through whole; a
    holder-name display is useless as a name and shows up as a COLLISION
    within the connection (every account titled after the same person),
    in which case the type is the informative part."""

    def _slug(text: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")

    titles: dict[tuple[str, str], int] = {}
    parsed: dict[str, tuple[str, str, str]] = {}
    for account in accounts:
        head, _, parenthetical = account.display.partition("(")
        title = head.strip()
        kind = parenthetical.rstrip(")").strip()
        parsed[account.provider_ref] = (account.connection, title, kind)
        titles[(account.connection, title)] = (
            titles.get((account.connection, title), 0) + 1
        )
    suggestions: dict[str, str] = {}
    for ref, (connection, title, kind) in parsed.items():
        informative = kind if titles[(connection, title)] > 1 else title
        slug = _slug(f"{connection}-{informative}")
        if slug:
            suggestions[ref] = slug[:64].rstrip("-")
    return suggestions


def _names_or_none(names: Callable[[], AccountsShown] | None) -> AccountsShown:
    """The named accounts, or none where nothing gives them or the read fails: a box that
    completes from nothing is still a box, and no page may fail over a convenience."""
    if names is None:
        return AccountsShown()
    with contextlib.suppress(Exception):
        return names()
    return AccountsShown()


def _extend_rows(
    extendables: Callable[[], list[ExtendableAccount]] | None,
    only_ref: str | None = None,
    fetch_now: bool = False,
    names: Callable[[], AccountsShown] | None = None,
) -> str:
    """The extend controls - all accounts on the homepage, ONE on a result.

    `names` gives the accounts an unnamed one may be bound to, and is asked only where a row
    needs it.

    `fetch_now` puts the connection's press beside any sentence that reports
    days no request has covered.

    A result page repeats only the account that was just pressed: mid-probe,
    a wall of every account's buttons is where the wrong account gets
    pressed, and it stops scaling past a handful of accounts at all.
    """
    if extendables is None:
        return ""
    try:
        accounts = extendables()
    except Exception:
        return ""
    if only_ref is not None:
        accounts = [a for a in accounts if a.provider_ref == only_ref]
    if not accounts:
        return ""
    suggestions = _extend_suggestions([a for a in accounts if a.unbound])
    known: AccountsShown | None = None
    rows = []
    for account in accounts:
        reach = account.earliest.isoformat() if account.earliest else "nothing held yet"
        buttons = "".join(
            f'<form action="/extend" method="post" style="display:inline">'
            f'<input type="hidden" name="connection" value="{html.escape(account.connection)}">'
            f'<input type="hidden" name="account" value="{html.escape(account.provider_ref)}">'
            f'<button class="button" style="display:inline-block;width:auto;'
            f'padding:.5rem .8rem;border:0;cursor:pointer" '
            f'name="days" value="{days}">+{days}d</button></form> '
            for days in EXTEND_CHOICES
        )
        max_button = (
            f'<form method="post" action="/extend-max" style="display:inline">'
            f'<input type="hidden" name="connection" value="{html.escape(account.connection)}">'
            f'<input type="hidden" name="account" value="{html.escape(account.provider_ref)}">'
            f'<button class="button" style="display:inline-block;'
            f'padding:.5rem .8rem;border:0;cursor:pointer" type="submit">'
            f"Extend as far as possible</button></form>"
        )
        # The coverage line stays outside the fold because it is the state;
        # the seven buttons are the rarely-used act. A result page after a
        # press keeps them open, since probing is press, read, press again.
        opened = " open" if only_ref is not None else ""
        controls = (
            f"<details{opened}><summary>Extend this account's history</summary>"
            f"{buttons}{max_button}</details>"
        )
        if account.boundary:
            controls = (
                f'<p class="ok">Boundary reached: the provider refuses anything '
                f"earlier than {account.boundary.isoformat()} - probing is "
                f"de-emphasised, not forbidden.</p>"
                f"<details{opened}><summary>Probe anyway</summary>"
                f"{buttons}{max_button}</details>"
            )
        note = (
            f'<br><span class="muted">{html.escape(account.auth_note)}</span>'
            if account.auth_note
            else ""
        )
        bind_form_html = ""
        if account.unbound:
            if known is None:
                # Read once, and only when a row needs it: most pages hold no unnamed account.
                known = _names_or_none(names)
            bind_form_html = bind_form(
                account.provider_ref,
                suggestion=suggestions.get(account.provider_ref, ""),
                names=known,
            )
        rows.append(
            f'<div class="row"><strong>{html.escape(account.display)}</strong> '
            f"({html.escape(account.connection)})<br>history reaches {reach}"
            + (
                f" - probed back to {account.probed_back_to.isoformat()}"
                if account.probed_back_to
                and (account.earliest is None or account.probed_back_to < account.earliest)
                else ""
            )
            + _freshness_line(
                account,
                _fetch_button(account.connection, "Fetch these now")
                if fetch_now and account.holes
                else "",
            )
            + f"{note}{bind_form_html}<br>{controls}</div>"
        )
    return (
        "<h2>Extend history</h2>"
        "<p>Each press fetches one further window, attended - you are the "
        "customer, actively requesting.</p>" + "".join(rows)
    )


def _starling_row(
    starling_status: Callable[[], dict[str, object] | None] | None,
) -> str:
    if starling_status is None:
        return ""
    try:
        status = starling_status()
    except Exception:
        return ""
    if not status:
        return ""
    raw_accounts = status.get("accounts")
    accounts = raw_accounts if isinstance(raw_accounts, list) else []
    listed = "".join(
        f'<br><span class="muted">{html.escape(str(a.get("name", "account")))} '
        f"({html.escape(str(a.get('accountUid', ''))[:8])}...)</span>"
        for a in accounts
        if isinstance(a, dict)
    )
    return (
        '<div class="row"><strong>starling</strong><br>'
        '<span class="ok">first-party token - no consent clock, no expiry '
        "chore</span>" + listed + "</div>"
    )


def _press_sentence(result: Mapping[str, object]) -> str:
    """What a finished press did, in counts and the provider's own words.

    Masked like the rest of the page: names, dates, counts and error codes only.
    """
    stamp = html.escape(instant_of(result.get("finished_at", "")))
    parts = [
        f"Last press finished {stamp}: {result.get('asked', 0)} asked, "
        f"{result.get('landed', 0)} landed"
    ]
    refused_total = _as_int(result.get("refused_total"))
    parts[0] += f", {refused_total} refused"
    if result.get("new_rows") is not None:
        parts[0] += f", {plural(_as_int(result.get('new_rows')), 'new transaction')}"
    parts[0] += "."
    raw = result.get("refused")
    refusals = [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []
    for refusal in refusals:
        status = refusal.get("status")
        code = str(refusal.get("code") or "")
        reason = str(refusal.get("reason") or "")
        parts.append(
            "Refused"
            + (f" with HTTP {status}" if status else "")
            + (f" and code {html.escape(code)}" if code else "")
            + (f': "{html.escape(reason)}"' if reason else "")
            + "."
        )
    if refusals:
        parts.append(
            "The pull stopped at the refusal, so the connection's tier is not spent "
            "and the asks after it were not made; the next pull asks them again."
            if result.get("stopped")
            else "Healing stopped at the refusal, so the asks after it were not made; "
            "the asks before it stand."
        )
    spans = _as_int(result.get("spans_remaining"))
    days = _as_int(result.get("days_remaining"))
    lost = _as_int(result.get("days_lost"))
    if spans:
        parts.append(
            f"{days} day{'' if days == 1 else 's'} in {spans} "
            f"span{'' if spans == 1 else 's'} still not asked for: press again."
        )
    elif result.get("attended"):
        parts.append("No days remain that no request has covered.")
    if lost:
        parts.append(
            f"{lost} day{'' if lost == 1 else 's'} are beyond unattended reach: "
            "the extend buttons below ask for those."
        )
    return " ".join(parts)


def _as_int(value: object) -> int:
    return value if isinstance(value, int) else 0


def _fetch_now_rows(
    store: ConnectionStore,
    starling_status: Callable[[], dict[str, object] | None] | None,
    backfill_status: Callable[[], dict[str, object]] | None,
) -> str:
    """One press per connection, with what its last press did beside it."""
    status: dict[str, object] = {}
    if backfill_status is not None:
        with contextlib.suppress(Exception):
            status = backfill_status() or {}
    raw = status.get("presses")
    presses = raw if isinstance(raw, dict) else {}
    running = status.get("state") == "running" and status.get("kind") == PRESS_KIND
    names = sorted(store.in_use())
    if starling_status is not None:
        with contextlib.suppress(Exception):
            if starling_status():
                names.append("starling")
    if not names:
        return ""
    rows = []
    for name in names:
        last = presses.get(name)
        if running and status.get("connection") == name:
            outcome = "Running now."
        elif isinstance(last, dict):
            outcome = _press_sentence(last)
        else:
            outcome = "Not pressed yet."
        note = (
            "<br>This provider has no customer-present distinction, so this is "
            "the same pull the scheduler runs."
            if name == "starling"
            else ""
        )
        rows.append(
            f'<div class="row"><strong>{html.escape(name)}</strong> '
            f"{_fetch_button(name, 'Fetch now')}"
            f'<br><span class="muted">{outcome}{note}</span></div>'
        )
    return (
        "<h2>Fetch now</h2>"
        "<p>Runs one connection's routine pull now, with you as the customer "
        "present, so it does not spend the unattended allowance. It runs in the "
        "background and the result appears here.</p>" + "".join(rows)
    )


def account_options(texts: dict[str, str], *, selected: str = "") -> str:
    """The import destination picker's options, every one self-identifying.

    `texts` is the option text of each account by reference, built from the one naming
    component by `picker_account_options`.

    `selected` pre-selects one account, for a form that has a suggestion to
    offer. It is only ever a starting point: nothing is submitted until the
    person presses the button, and an account no option names selects nothing.

    Providers reuse display names (Starling labels a main account's uid
    AND its defaultCategory identically), so two different destinations
    can share a label - and a picker showing identical text for
    different refs is a wrong import waiting to happen. Colliding labels
    get their canonical ref appended; unique labels stay clean, because
    the ref is noise when nothing collides.
    """
    from collections import Counter

    counts = Counter(texts.values())
    options = []
    for ref, name in sorted(texts.items(), key=lambda kv: (kv[1], kv[0])):
        shown = f"{name} [{ref}]" if counts[name] > 1 else name
        if ":" in ref:
            # A provider-qualified ref is an UNBOUND passthrough (resolve's
            # deliberate fallback): importing into it lands rows in a
            # separate, uncorroborated account. Legitimate for genuinely
            # new accounts - but never as an innocent-looking twin of a
            # bound canonical, so the option states the consequence.
            shown += " (unbound - imports here land in a separate account)"
        mark = " selected" if selected and ref == selected else ""
        options.append(
            f'<option value="{html.escape(ref)}"{mark}>{html.escape(shown)}</option>'
        )
    return "".join(options)


def account_picker(
    texts: dict[str, str],
    *,
    field: str = "account",
    other_field: str = "account_other",
    other_placeholder: str = "or type a canonical name, e.g. hsbc-old-current",
    selected: str = "",
) -> str:
    """The shared destination picker: a labelled dropdown plus a free-text
    escape hatch, one component wherever an account is chosen.

    Extracted after the refile form shipped as a bare text input - typing a
    canonical name by hand to CORRECT a mis-pick is exactly where a second
    typo compounds the first. Every chooser gets the same self-identifying
    options and the same fallback.
    """
    return (
        f'<p><select name="{html.escape(field)}" aria-label="Account" '
        'style="width:100%;padding:.6rem">'
        '<option value="">choose an account...</option>'
        f"{account_options(texts, selected=selected)}</select></p>"
        f'<p><input name="{html.escape(other_field)}" aria-label="Account name, typed" '
        f'placeholder="{html.escape(other_placeholder)}"></p>'
    )


def render_index(
    store: ConnectionStore,
    actual_status: Callable[[], list[dict[str, object]]] | None = None,
    rebuild_status: Callable[[], dict[str, object]] | None = None,
    rebuild_busy_note: Callable[[], str | None] | None = None,
    recent_rebuilds: Callable[[], list[dict[str, object]]] | None = None,
    scheduler_heartbeat: Callable[[], dict[str, object]] | None = None,
    backfill_status: Callable[[], dict[str, object]] | None = None,
    #: Defaults True so every existing caller is unchanged; only a deployment with
    #: no provider configured at all passes False, and then the page says so.
    bank_authorisation: bool = True,
    overview: Callable[[bool], Overview] | None = None,
    fresh_overview: bool = False,
    #: The files still to fetch, as of a day: what the things to do about files are made from.
    fetch_gaps: Callable[[date], FetchReport] | None = None,
    #: The quiet note each account's row may carry about its declared terms.
    term_notes: Callable[[date], Mapping[str, str]] | None = None,
    #: What the month asks of the owner (`analysis.this_month.MonthNote`): one quiet line.
    month_note: Callable[[], MonthNote | None] | None = None,
    #: The Actual page's other hooks, so the home page's line about Actual reads everything
    #: that page's verdict reads and the two cannot say different things.
    actual_queue: Callable[[], list[dict[str, object]]] | None = None,
    actual_heartbeat: Callable[[], str] | None = None,
    actual_configured: Callable[[], bool] | None = None,
) -> bytes:
    """Today: a verdict, one line of evidence, what to do, and the accounts with how far each can
    be trusted.

    No forms live here. Everything a person does is on a page of its own,
    reached from the navigation strip; the banners stay because a secret that
    cannot work, a rebuild mid-replay, and a backfill racing its window are
    each a reason to look before doing anything anywhere.
    """
    system = system_strip_html(
        store,
        scheduler_heartbeat=scheduler_heartbeat,
        actual_status=actual_status,
        rebuild_status=rebuild_status,
        recent_rebuilds=recent_rebuilds,
        with_actual=False,
    )
    body = f"""
{_credential_banner(bank_authorisation)}
{_rebuild_running_banner(rebuild_status, rebuild_busy_note)}
{_backfill_running_banner(backfill_status)}{overview_html(
    overview,
    fresh=fresh_overview,
    actual_status=actual_status,
    scheduler_heartbeat=scheduler_heartbeat,
    system_html=system,
    actual_queue=actual_queue,
    actual_heartbeat=actual_heartbeat,
    actual_configured=actual_configured,
    fetch=fetch_gaps,
    term_notes=term_notes,
    month_note=month_note,
)}
"""
    return render_page("Overview", body, wide=True)


def _unfit_splits(anchors: object) -> str:
    """The payments whose amount changed after they were split, each with a link to its parts;
    "" for none. A link names the payment by its anchor, so nothing here needs masking."""
    if not isinstance(anchors, list) or not anchors:
        return ""
    links = ", ".join(
        f'<a class="tap" href="/split?r={html.escape(str(anchor))}">payment {place}</a>'
        for place, anchor in enumerate(anchors, start=1)
    )
    return (
        f'<p class="warn">{plural(len(anchors), "split payment")} changed amount afterwards, so '
        f"the parts no longer add up: {links}.</p>"
    )


def _groups_method() -> str:
    """What puts two transactions in one group, from the steps the grouping runs on."""
    steps = "".join(f"<li>{html.escape(sentence)}</li>" for sentence, _step in GROUP_STEPS)
    return (
        "<details><summary>How a group is made</summary>"
        "<p>From each transaction's description as printed, by these steps in order:</p>"
        f"<ol>{steps}</ol>"
        "<p>Transactions left with the same words are one group, whichever account they are on "
        "and whether money went in or out. The counterparty a bank states is not used.</p>"
        "</details>"
    )


def _group_printed(group: dict[str, object]) -> str:
    """The descriptions a group gathers, as printed, commonest first; "" where it holds one,
    which the group already shows. An answer is given to all of them at once. A row of its own,
    the table's whole width: in the group's column a phone breaks each word."""
    printed = group.get("printed")
    distinct = int(str(group.get("distinct", 0) or 0))
    if distinct < 2 or not isinstance(printed, list):
        return ""
    lines = "".join(
        f'<li><span class="mono">{html.escape(str(text))}</span> &times;{count}</li>'
        for text, count in printed
    )
    more = distinct - len(printed)
    rest = f'<li class="muted">and {more:,} more</li>' if more > 0 else ""
    return (
        f'<tr><td colspan="3"><details><summary>{distinct:,} different descriptions</summary>'
        f"<ul>{lines}{rest}</ul></details></td></tr>"
    )


def _bank_offer(label: str, group: dict[str, object]) -> str:
    """The bank's own word for most of a group, with its basis and a press that answers with it;
    "" where it has none. It answers nothing by itself: a bank's category is a guess."""
    word = html.escape(str(group.get("bank_says") or ""))
    if not word:
        return ""
    return (
        '<form action="/review-apply" method="post">'
        f'<input type="hidden" name="label" value="{html.escape(label)}">'
        f'<input type="hidden" name="value" value="{word}">'
        f'<span class="muted">The bank\'s feed files {group.get("bank_count", 0)} of '
        f'{group.get("count", 0)} as {word}.</span> '
        f'<button type="submit">Answer all as {word}</button></form>'
    )


class ConnectionHandler(
    AccountPages,
    LedgerPages,
    FlagPages,
    BalanceChartPages,
    CoverageTimelinePages,
    PositionPages,
    ThisMonthPages,
    GoalPages,
    RecurringPages,
    EntityPages,
    DestinationPages,
    BringInPages,
    SetAsidePages,
    SectionPages,
    BaseHTTPRequestHandler,
):
    config: WebConfig | None = None
    session: AuthorisationSession | None = None

    @property
    def bound_config(self) -> WebConfig:
        """Configuration, or a clear failure if the handler was never bound.

        The class attributes exist because the server instantiates handlers
        itself, so they cannot be constructor arguments. Narrowing here means
        an unbound handler fails once, saying so, rather than raising an
        attribute error on None somewhere inside request handling.
        """
        if self.config is None:
            raise RuntimeError("handler was not bound to a configuration")
        return self.config

    @property
    def bound_session(self) -> AuthorisationSession:
        if self.session is None:
            raise RuntimeError("handler was not bound to an authorisation session")
        return self.session

    # A socket that opens and then says nothing must not hold the handler
    # forever. Without this a single idle connection wedges the whole service,
    # including the OAuth callback - so an authorisation already in flight
    # could never complete, and the failure would look like the bank's fault.
    timeout = 30

    @staticmethod
    def make_server(address: tuple[str, int], handler: type) -> ThreadingHTTPServer:
        """Build the server this handler expects.

        Threading rather than the single-threaded default: the callback must
        stay answerable while anything else is connected, and a phone that
        backgrounds mid-authorisation leaves exactly that kind of half-open
        connection behind.
        """
        return ThreadingHTTPServer(address, handler)

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        except TimeoutError:
            self.close_connection = True

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"
        began = time.perf_counter()
        # The layout marks the current section from this, and a handler thread
        # can serve several requests, so it is reset rather than left behind.
        marked = current_route.set(route)
        in_sitting = self._enter_sitting(self.path)
        try:
            self._dispatch_get(parsed, route)
        except Exception as exc:
            self._report_fault("GET", route, exc)
        finally:
            self._leave_sitting(in_sitting)
            current_route.reset(marked)
            _report_slow_route("GET", route, time.perf_counter() - began)

    def _enter_sitting(self, where: str) -> tuple[Token[datetime | None], Token[str]]:
        """Read this request's cookie into the context the pages render from.

        `where` is the address a control may return to; a POST passes "" because an answer page
        has no address that a GET could come back to.
        """
        until = values_sitting.sitting_end(self.headers.get("Cookie"), datetime.now(UTC))
        return (
            values_sitting.sitting.set(until),
            values_sitting.address.set(values_sitting.path_only(where) if where else ""),
        )

    @staticmethod
    def _leave_sitting(tokens: tuple[Token[datetime | None], Token[str]]) -> None:
        values_sitting.sitting.reset(tokens[0])
        values_sitting.address.reset(tokens[1])

    def _unmasked_for_sitting(self, route: str, params: dict[str, list[str]]) -> bool:
        """Answer a GET with the page's unmasked rendering where the sitting shows values.

        Each page is sent down the code its own POST uses, with the query read as the form it
        stands in for, so there is one unmasked rendering of each page and not two. True where
        the page was answered. The ledger is not here: `_ledger` itself renders unmasked inside a
        sitting, so that the answers to its saves do as well.
        """
        if not values_sitting.shown():
            return False
        if route == "/position":
            self._position_post(params)
        elif route == "/this-month":
            self._this_month_post(params)
        elif route == "/balance-chart":
            self._balance_chart_post(params)
        elif route == "/review":
            self._review_page()
        elif route == "/review-report":
            self._review_report(masked=False)
        elif route == "/agreements":
            self._agreements_page(masked=False)
        elif route == "/balance-walk":
            self._balance_walk(masked=False)
        elif route == "/balance-reconciliation":
            self._balance_reconciliation(masked=False)
        elif route == "/period-reconciliation":
            self._period_reconciliation(masked=False, ref=params.get("ref", [""])[0].strip())
        elif route == "/review-flags":
            self._flags_post()
        elif route == "/recurring":
            self._recurring_post()
        elif route == "/goals":
            self._goals_post()
        elif route == "/entities":
            self._entities_page(unmasked=True)
        elif route == "/entity":
            self._entity_show(params)
        else:
            return False
        return True

    def _report_fault(self, method: str, route: str, exc: Exception) -> None:
        """Answer a request whose handler raised, instead of hanging up.

        A handler that raises writes nothing, so the socket closes and a
        fronting proxy reports 502 - which says that something, somewhere,
        failed. That is the least useful true statement available: the site
        was healthy, one page was not, and the error named neither which
        page nor why.

        The trace goes to the log, where the whole of it is useful. The
        page carries the route and the exception, because the person
        reading it is the one deciding whether it matters - and because a
        failure that names itself can be reported without a second trip to
        fetch the detail.
        """
        import traceback

        # The trace goes BELOW the line rather than into a field: it is
        # worth having in full, and worth keeping away from anything that
        # might try to parse a value.
        say(
            "web.fault",
            detail=traceback.format_exc(),
            method=method,
            route=route,
            error=type(exc).__name__,
            message=str(exc),
        )
        try:
            self._respond(
                500,
                error_page(
                    "That page failed",
                    f"<p><code>{html.escape(method)} {html.escape(route)}</code> "
                    "could not be built.</p>"
                    f"<p class=\"bad\">{html.escape(type(exc).__name__)}: "
                    f"{html.escape(str(exc))}</p>"
                    "<p>The full trace is in the log. Everything else on the "
                    "site is unaffected by this.</p>" + HOME_LINK,
                ),
            )
        except Exception as also:  # pragma: no cover - socket already gone
            # The response could not be delivered either. Nothing useful
            # remains to say to the client, but the log should not lose
            # the fact that a failure failed to report itself.
            say("web.fault.unreported", route=route, error=str(also))

    def _dispatch_get(self, parsed: ParseResult, route: str) -> None:
        params = parse_qs(parsed.query)

        if self._unmasked_for_sitting(route, params):
            return
        if route == "/account":
            self._account(params)
            return
        if route == "/ledger":
            self._ledger_get(params)
            return
        if route == "/balance-chart":
            self._balance_chart_get(params)
            return
        if route == "/coverage-timeline":
            self._coverage_timeline_get(params)
            return
        if route == "/position":
            self._position_get()
            return
        if route == "/this-month":
            self._this_month_get(params)
            return
        if route == "/owed":
            self._owed_get(params)
            return
        if route == "/split":
            self._split_get(params)
            return
        if route == "/label":
            self._label_get(params)
            return
        if route == "/connections":
            self._connections_page()
            return
        if route == "/more":
            self._more_page()
            return
        if route == "/actual":
            self._actual_page()
            return
        if route == "/coverage":
            self._coverage_page()
            return
        if route == "/import":
            self._import_page()
            return
        if route == "/bring-in":
            self._bring_in_page(params)
            return
        if route == "/gaps":
            self._gaps_redirect(params)
            return
        if route == "/gaps-mark":
            self._gaps_mark_form(params)
            return
        if route == "/checks":
            self._checks_page(params.get("fresh", [""])[0] == "1")
            return
        if route == "/diagnostics":
            self._diagnostics_page()
            return
        # Addresses that were pages of their own before these three were destinations.
        if route == "/admin":
            self._diagnostics_page()
            return
        if route == "/reports":
            self._checks_page(params.get("fresh", [""])[0] == "1")
            return
        if route == "/evidence":
            self._diagnostics_page()
            return
        if route == "/accounts":
            self._accounts_page()
            return
        if route == "/declare-account":
            self._declare_account_form()
            return
        if route == "/edit-account":
            self._edit_account_form(params)
            return
        if route == "/fetch-timeline":
            self._fetch_timeline(parse_qs(parsed.query))
            return
        if route == "/attempts":
            self._attempts()
            return
        if route == "/agreements":
            self._agreements_page(masked=True)
            return
        if route == "/spaces":
            self._spaces_page()
            return
        if route == "/statement-shape":
            params = parse_qs(parsed.query)
            kept = params.get("artefact", [""])[0].strip()
            if kept.isdigit():
                self._kept_statement_shape(int(kept))
                return
            self._statement_shape_form()
            return
        if route == "/statements":
            self._statements_page(parse_qs(parsed.query).get("ref", [""])[0].strip())
            return
        if route == "/review":
            self._review_page(masked=True)
            return
        if route == "/actual-history":
            self._actual_history()
            return
        if route == "/review-report":
            self._review_report(masked=True)
            return
        if route == "/review-flags":
            self._flags_get()
            return
        if route == "/recurring":
            self._recurring_get()
            return
        if route == "/goals":
            self._goals_get()
            return
        if route == "/entities":
            self._entities_get()
            return
        if route == "/entity":
            self._entity_get(params)
            return
        if route == "/date-lag":
            self._date_lag()
            return
        if route == "/balance-walk":
            self._balance_walk()
            return
        if route == "/identity-health":
            self._identity_health()
            return
        if route == "/balance-reconciliation":
            self._balance_reconciliation(masked=True)
            return
        if route == "/period-reconciliation":
            self._period_reconciliation(masked=True, ref=params.get("ref", [""])[0].strip())
            return
        if route == "/artefacts":
            self._artefacts()
            return
        if route == "/artefact":
            self._artefact(params)
            return
        if route == "/healthz":
            # The serve loop answers, and the store can be used (`store_health`
            # says how that is asked and why). The container healthcheck
            # rides THIS, never a content page - the index once grew past
            # the probe's timeout and kept a working container 'unhealthy'
            # for its entire 3-day life, invisibly.
            ask = self.config.store_fault if self.config is not None else None
            fault = ask() if ask is not None else ""
            body = (fault or "ok").encode("utf-8")
            self.send_response(503 if fault else 200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if route == "/":
            # Every hook individually timed, and a slow render publishes
            # its own cost breakdown to the log (see HookTimer).
            timer = HookTimer()
            config = self.bound_config
            page = render_index(
                config.connection_store,
                bank_authorisation=config.bank_authorisation,
                actual_status=timer.wrap("actual_status", config.actual_status),
                rebuild_status=timer.wrap("rebuild_status", config.rebuild_status),
                rebuild_busy_note=timer.wrap(
                    "rebuild_busy_note", config.rebuild_busy_note
                ),
                recent_rebuilds=timer.wrap("recent_rebuilds", config.recent_rebuilds),
                scheduler_heartbeat=timer.wrap(
                    "scheduler_heartbeat", config.scheduler_heartbeat
                ),
                backfill_status=timer.wrap("backfill_status", config.backfill_status),
                overview=timer.wrap("overview", config.overview),
                fresh_overview=params.get("fresh", [""])[0] == "1",
                fetch_gaps=timer.wrap("fetch_gaps", config.fetch_gaps),
                term_notes=timer.wrap("account_term_notes", config.account_term_notes),
                month_note=timer.wrap("this_month_note", config.this_month_note),
                actual_queue=config.actual_queue,
                actual_heartbeat=config.actual_heartbeat,
                actual_configured=config.actual_configured,
            )
            timer.report("/")
            self._respond(200, page)
        elif route == "/connect":
            self._connect(params)
        elif route == "/callback":
            self._callback(params)
        else:
            self._respond(404, error_page("Not found", "<p>Nothing is served here.</p>"))

    def _fetch_timeline(self, params: dict[str, list[str]]) -> None:
        """Every ask as a bar over the history it asked about."""
        hook = self.bound_config.recent_attempts
        if hook is None:
            self._respond(404, error_page("Not available", "<p>No ledger wired.</p>"))
            return
        raw_days = (params.get("days") or ["7"])[0]
        days: int | None
        if raw_days == "all":
            days = None
        else:
            try:
                days = max(1, min(int(raw_days), 730))
            except ValueError:
                days = 7

        # The horizontal axis is its own control. `days` filters which
        # asks appear; `span` says how far back the CHART reaches - the
        # two once shared one knob and every row filter narrower than
        # the clamp drew the identical axis. "fit" stretches the domain
        # to hold every drawn bar, so nothing clips.
        raw_span = (params.get("span") or ["120"])[0]
        span: int | None
        if raw_span == "fit":
            span = None
        else:
            try:
                span = max(1, min(int(raw_span), 4000))
            except ValueError:
                span = 120

        # Pan: `until` moves the right edge; zoom is the range presets.
        # Server-side on purpose - the page stays script-free until the
        # redesign decides about client scripting once, deliberately.
        from datetime import UTC as _UTC

        until: datetime | None = None
        raw_until = (params.get("until") or [""])[0].strip()
        if raw_until:
            with contextlib.suppress(ValueError):
                parsed = datetime.fromisoformat(raw_until.replace("Z", "+00:00"))
                until = (
                    parsed if parsed.tzinfo else parsed.replace(tzinfo=_UTC)
                ).astimezone(_UTC)

        from ..read.timeline import timeline_svg

        def link(query: str, label: str, current: bool = False) -> str:
            if current:
                return f"<strong>{label}</strong>"
            return f'<a href="/fetch-timeline?{query}">{label}</a>'

        # Links are rebuilt from the PARSED values, never the raw params:
        # a raw string that failed parsing must not be reflected into hrefs.
        span_value = "fit" if span is None else str(span)
        span_query = f"&span={span_value}" if span != 120 else ""
        until_field = (
            '<input type="hidden" name="until" '
            f'value="{until.isoformat().replace("+00:00", "Z")}">'
            if until is not None
            else ""
        )

        def choice(name: str, label: str, current: str, options: list[tuple[str, str]]) -> str:
            """One select, the current choice marked; a value the list lacks is added, marked."""
            if current not in {value for value, _ in options}:
                options = [*options, (current, f"{current} days")]
            rendered = "".join(
                f'<option value="{value}"{" selected" if value == current else ""}>{text}</option>'
                for value, text in options
            )
            return f'<label>{label}<select name="{name}">{rendered}</select></label>'

        chosen_days = "all" if days is None else str(days)
        chosen_span = "fit" if span is None else str(span)
        choices = (
            '<form class="timeline-choices" method="get" action="/fetch-timeline">'
            + choice(
                "days",
                "Asks made in the last",
                chosen_days,
                [
                    ("1", "24 hours"),
                    ("7", "7 days"),
                    ("30", "30 days"),
                    ("56", "56 days"),
                    ("72", "72 days"),
                    ("365", "1 year"),
                    ("730", "2 years"),
                    ("all", "everything"),
                ],
            )
            + choice(
                "span",
                "Chart reaches back",
                chosen_span,
                [
                    ("fit", "to the oldest ask"),
                    ("30", "30 days"),
                    ("56", "56 days"),
                    ("90", "90 days"),
                    ("120", "120 days"),
                    ("365", "1 year"),
                    ("730", "2 years"),
                ],
            )
            + until_field
            + '<button type="submit">Show</button></form>'
        )

        pan = ""
        if days is not None:
            anchor = until or datetime.now(_UTC)
            older = (anchor - timedelta(days=days / 2)).isoformat().replace("+00:00", "Z")
            newer = (anchor + timedelta(days=days / 2)).isoformat().replace("+00:00", "Z")
            pan_links = [link(f"days={days}{span_query}&until={older}", "&larr; older")]
            if until is not None:
                pan_links.append(link(f"days={days}{span_query}&until={newer}", "newer &rarr;"))
                pan_links.append(link(f"days={days}{span_query}", "now"))
            pan = "<p>Pan: " + " | ".join(pan_links) + "</p>"

        body = (
            "<h2>Fetch timeline</h2>"
            '<p class="muted">Each line is one ask from the attempt ledger, '
            "newest at the top; the bar spans the history it asked about. "
            "The fetch strategy reads straight off the shapes: steps in how far back it asks, "
            "cursor slivers hugging now, ladder bursts, probe cuts.</p>"
            f"{choices}"
            f"{pan}"
            + timeline_svg(hook(), days=days, clamp_days=span, now=until)
            + '<p><a class="button" href="/attempts">Fetch attempts ledger</a></p>'
            + '<p class="muted"><a class="tap" href="/coverage-timeline">'
            "The same history, by day, as a chart</a></p>"
            + HOME_LINK
        )
        self._respond(200, render_page("Fetch timeline", body))

    def _agreements_page(self, *, masked: bool) -> None:
        """The standing cross-source review: the import-page verdicts,
        browsable any time - built for the bulk-import-then-review workflow,
        where reading every transient import result is exactly what nobody
        does.

        Masked when fetched and unmasked only when posted for, like
        `_balance_reconciliation`: the nets, the amounts of the rows one
        source alone holds, and their payees answer only a request somebody
        made on purpose, and that answer is marked not to be kept.
        """
        hook = self.bound_config.agreement_report
        if hook is None:
            self._respond(404, error_page("Not available", "<p>No report wired.</p>"))
            return
        report = hook()
        showing = (
            '<p class="muted">Showing the masked rendering: counts, source '
            "names, account names, dates, and verdicts only.</p>"
            '<form method="post" action="/agreements">'
            '<button class="button" type="submit" style="width:100%">'
            "Show values</button></form>" + values_sitting.show_everywhere_press()
            if masked
            else values_sitting.unless_sitting(
                '<p class="warn">Showing the real values: net totals, '
                "amounts, and payee descriptions are visible.</p>"
                '<p><a class="button" href="/agreements">'
                "Back to the masked rendering</a></p>"
            )
        )
        parts: list[str] = [
            showing,
            '<p class="muted">Every pair of sources that describes the same '
            "account, compared over the period they share. Each side is a "
            "ledger whose buckets sum to that side's own total. Alarms lead: "
            "a transposed date passes every count, and a missing month that "
            "another source contradicts is a file worth fetching.</p>"
            '<p class="muted">Two sources <strong>differ as expected</strong> '
            "when each transaction held by only one of them has an explanation on this "
            "page: the money was reported under a sibling account (a Starling "
            "Space, say), or it is an internal transfer whose other leg is held "
            "in another account. Anything else is reported as the sources "
            "<strong>not matching</strong>, with the number of unexplained "
            "transactions to look at.</p>"
        ]
        raw_transposed = report.get("transposed")
        if isinstance(raw_transposed, list) and raw_transposed:
            parts.append("<h2>Dates do not match - possible day/month transposition</h2>")
            parts += [
                f'<p class="warn">{html.escape(_transposition_text(item, masked=masked))}</p>'
                for item in raw_transposed
            ]
        raw_missing = report.get("missing")
        if isinstance(raw_missing, list) and raw_missing:
            parts.append("<h2>Missing - another source has data for these months</h2>")
            parts += [
                f'<p class="warn">{html.escape(str(line))}</p>' for line in raw_missing
            ]
        raw_accounts = report.get("accounts")
        rendered_any = False
        for group in raw_accounts if isinstance(raw_accounts, list) else []:
            if not isinstance(group, dict):
                continue
            parts.append(f"<h2>{self._named(str(group.get('account')))}</h2>")
            parts.append(_agreements_html(group.get("entries"), masked=masked))
            rendered_any = True
        if not rendered_any:
            parts.append(
                "<p>No account is described by more than one overlapping "
                "source yet - nothing to compare.</p>"
            )
        parts.append(HOME_LINK)
        self._respond(
            200,
            render_page(page_name("/agreements"), "".join(parts)),
            no_store=not masked,
        )

    def _spaces_page(self) -> None:
        """Starling Spaces the feed remembers and the bank no longer lists.

        A GET that changes nothing, so it can be opened and read without
        deciding anything - which is the point of separating it from the
        declaration.
        """
        hook = self.bound_config.historical_spaces
        if hook is None:
            self._respond(
                404, error_page("Not available", "<p>No Space recovery wired.</p>")
            )
            return
        parts = [_spaces_html(hook()), HOME_LINK]
        self._respond(200, render_page("Historical Starling Spaces", "".join(parts)))

    def _declare_spaces(self) -> None:
        """Declare the recovered Spaces and bind their categories.

        The only writing path here, and deliberately a POST reached from the
        page that showed the evidence rather than a link anybody could follow.
        Safe to repeat: a second press finds nothing unfinished and says so.
        A refusal that is known before anything is written (a rebuild running,
        the account map not configured) is shown as one, with nothing changed.
        """
        hook = self.bound_config.declare_spaces
        if hook is None:
            self._respond(
                404, error_page("Not available", "<p>No Space recovery wired.</p>")
            )
            return
        back = '<p><a href="/spaces">Back to the Spaces</a></p>' + HOME_LINK
        try:
            pressed = hook()
        except (ValueError, RuntimeError) as exc:
            self._respond(
                400,
                error_page(
                    "Could not declare and bind",
                    f"<p>{html.escape(str(exc))}.</p><p>Nothing was declared or "
                    "bound.</p>",
                    back,
                ),
            )
            return
        rows = "".join(f"<li>{html.escape(line)}</li>" for line in pressed.lines())
        listing = f"<ul>{rows}</ul>" if rows else ""
        notes = ""
        if pressed.failed:
            notes += f'<p class="warn">{html.escape(RETRY_NOTE)}</p>'
        if pressed.bound:
            notes += f"<p>{html.escape(WHAT_HAPPENS_NEXT)}</p>"
        self._respond(
            200,
            render_page(
                "Spaces declared and bound",
                f"<p>{html.escape(pressed.summary())}</p>{listing}{notes}{back}",
            ),
        )

    def _attempts(self) -> None:
        hook = self.bound_config.attempts_index
        if hook is None:
            self._respond(404, error_page("Not available", "<p>No ledger wired.</p>"))
            return
        from .web_attempts import attempts_body

        self._respond(200, render_page("Fetch attempts", attempts_body(hook()) + HOME_LINK))

    @staticmethod
    def _as_count(value: object) -> int:
        """A count from an untyped hook, or zero when there is not one."""
        return value if isinstance(value, int) else 0

    def _artefacts(self) -> None:
        hook = self.bound_config.artefact_index
        if hook is None:
            self._respond(404, error_page("Not available", "<p>No browser wired.</p>"))
            return
        rows = []
        for item in hook():
            origin = html.escape(str(item.get("origin", "")))
            rows.append(
                f'<div class="row"><strong>{html.escape(str(item.get("source", "")))}</strong> '
                f'- {html.escape(str(item.get("account_ref", "")))}<br>'
                f'{html.escape(instant_of(item.get("fetched_at", "")))} - '
                # Size shown only when it is KNOWN. Rendering an absent
                # payload as "0 bytes" would state something false about
                # the evidence layer, which is the one place a wrong
                # figure is worst.
                + (
                    f'{self._as_count(item.get("bytes")):,} bytes'
                    if item.get("bytes_known", True)
                    else '<span class="bad">size unknown - no payload stored</span>'
                )
                + ' - '
                f'trigger: {html.escape(str(item.get("trigger", "unrecorded")))}<br>'
                f'<span class="muted" style="word-break:break-all">{origin}</span><br>'
                f'<a class="button" href="/artefact?id={item.get("id")}">'
                f'Open artefact {item.get("id")}</a></div>'
            )
        body = (
            "<p>Every payload landed, newest first: the evidence everything else "
            "derives from.</p>"
            + ("".join(rows) or "<p>Nothing landed yet.</p>")
            + HOME_LINK
        )
        self._respond(200, render_page("Raw artefacts", body))

    def _artefact(self, params: dict[str, list[str]]) -> None:
        hook = self.bound_config.artefact_detail
        if hook is None:
            self._respond(404, error_page("Not available", "<p>No browser wired.</p>"))
            return
        try:
            artefact_id = int(params.get("id", ["0"])[0])
        except ValueError:
            artefact_id = 0
        # The payload is every amount, name, and reference the artefact holds, so it is never
        # read for a GET: an address that showed it could be followed, shared, and cached.
        # An old address asking for it gets this page and the sentence saying where it went.
        asked_for_payload = params.get("view", [""])[0] == "payload"
        detail = hook(artefact_id, with_payload=False)
        if detail is None:
            self._respond(404, error_page("Not found", "<p>No such artefact.</p>"))
            return

        moved = (
            '<p class="warn">The payload is no longer shown at an address. '
            "Press the button at the foot of this page to see it.</p>"
            if asked_for_payload
            else ""
        )
        raw_meta = detail.get("request_meta")
        meta = raw_meta if isinstance(raw_meta, dict) else {}
        meta_rows = "".join(
            f"<tr><td>{html.escape(str(key))}</td>"
            f"<td>{html.escape(str(value))}</td></tr>"
            for key, value in meta.items()
        )
        raw_provenance = detail.get("provenance")
        # Where the filing has been changed: one line per move, oldest first, so a page that
        # offers to move the artefact again also says it has been moved before.
        filing = (
            "<h2>Filing</h2><ul>"
            + "".join(f"<li>{html.escape(str(note))}</li>" for note in raw_provenance)
            + "</ul>"
            if isinstance(raw_provenance, list) and raw_provenance
            else ""
        )
        raw_summary = detail.get("summary")
        summary: dict[str, object] = raw_summary if isinstance(raw_summary, dict) else {}
        # Declared accounts included: an account with no feed is invisible
        # to every provider-derived label, and filing a document into one
        # is the reason it was declared.
        refile_options = self.picker_account_options()
        # Names beyond the first, which the line above already shows. The
        # same document arrives under a folder path and bare, and a
        # rolling fetch re-lands identical bytes under each window it
        # asked for - all of them facts about this artefact that its
        # payload does not state.
        raw_origins = detail.get("origins")
        also_seen = [
            str(name)
            for name in (raw_origins if isinstance(raw_origins, list) else [])
            if str(name) != str(detail.get("origin", ""))
        ]
        body = (
            moved
            + f'<p><strong>{html.escape(str(detail.get("source", "")))}</strong> - '
            f'{html.escape(str(detail.get("account_ref", "")))}<br>'
            f'fetched {html.escape(instant_of(detail.get("fetched_at", "")))}<br>'
            f'<span class="muted" style="word-break:break-all">'
            f'{html.escape(str(detail.get("origin", "")))}</span></p>'
            + (
                "<p>Also seen as:<br>"
                + "<br>".join(
                    f'<span class="muted" style="word-break:break-all">'
                    f"{html.escape(name)}</span>"
                    for name in also_seen
                )
                + "</p>"
                if also_seen
                else ""
            )
            + "<h2>Request circumstances</h2>"
            f'<table><tr><th>key</th><th>value</th></tr>{meta_rows or ""}</table>'
            + filing
            + "<h2>Computed shape</h2>"
            + _shape_html(summary)
            + self._layout_offer(artefact_id, str(detail.get("media_type", "")))
            + (
                '<form method="post" action="/replay-artefact">'
                f'<input type="hidden" name="id" value="{artefact_id}">'
                '<p><button class="button" type="submit" '
                'style="border:0;width:100%;font-size:inherit;cursor:pointer">'
                f"{html.escape(REBUILD_ARTEFACT)}</button></p></form>"
            )
            + (
                # The wrong-destination remedy: the payload is evidence, the
                # account_ref is our filing of it, and a mis-tapped picker
                # needed no way back until three statement chunks spent a
                # night deriving 1,571 rows into a Space.
                "<h2>Landed under the wrong account?</h2>"
                + refile_form(
                    artefact_id,
                    refile_options,
                    confirm="I understand this will change which account the artefact is "
                    "filed under, and a rebuild will derive its transactions again",
                    button=html.escape(MOVE_ARTEFACT),
                    placeholder="or type the correct canonical, e.g. starling-personal",
                )
            )
            + "<h2>The stored payload</h2>"
            '<p class="muted">Every amount, name, and reference the artefact holds, '
            "unmasked. Shown only to a request made on purpose, and marked not to be "
            "kept.</p>"
            '<form method="post" action="/artefact">'
            f'<input type="hidden" name="id" value="{artefact_id}">'
            '<p><button class="button" type="submit" '
            'style="border:0;width:100%;font-size:inherit;cursor:pointer">'
            "Show raw payload (real values)</button></p></form>" + HOME_LINK
        )
        self._respond(200, render_page("Artefact", body))

    def _artefact_payload_post(self, form: dict[str, list[str]]) -> None:
        """The stored payload, unmasked, for a request somebody made on purpose.

        A POST, never kept (`no_store`), and behind the cross-site refusal every POST has,
        because reading unmasked data must be deliberately attempted rather than stumbled on.
        """
        hook = self.bound_config.artefact_detail
        if hook is None:
            self._respond(404, error_page("Not available", "<p>No browser wired.</p>"))
            return
        try:
            artefact_id = int(form.get("id", ["0"])[0])
        except ValueError:
            artefact_id = 0
        detail = hook(artefact_id, with_payload=True)
        if detail is None:
            self._respond(404, error_page("Not found", "<p>No such artefact.</p>"))
            return
        pretty = html.escape(str(detail.get("payload_pretty", "")))
        body = (
            f'<p><a class="button" href="/artefact?id={artefact_id}">'
            "Back to the analysis</a></p>"
            f'<pre style="overflow-x:auto;white-space:pre-wrap">{pretty}</pre>' + HOME_LINK
        )
        self._respond(200, render_page("Payload", body), no_store=True)

    def _layout_offer(self, artefact_id: int, media_type: str) -> str:
        """The question the computed-shape panel above cannot answer.

        That panel describes PARSED RECORDS, and `rawview.summarise` returns
        no fields for anything that is not JSON - so every kept PDF statement
        reads "0 item(s)" beside its size, which looks like a fault and is
        really a different question at a different address. Drawn only for a
        PDF because the reader answers "could not be read as a PDF" for
        anything else, and a link whose only outcome is that message is worse
        than no link.
        """
        if media_type != "application/pdf" or self.bound_config.statement_payload is None:
            return ""
        return (
            "<h2>Statement layout</h2>"
            "<p>A statement's records are not in its bytes the way an export's "
            "are, so the panel above has nothing to count. Its LAYOUT can be "
            "read instead - column order, header wording, date format - with "
            "every value masked.</p>"
            f'<p><a class="button" href="/statement-shape?artefact={artefact_id}">'
            "Read this statement's layout (values masked)</a></p>"
        )

    def _refile_artefact(self, form: dict[str, list[str]]) -> None:
        hook = self.bound_config.refile_artefact
        if hook is None:
            self._respond(
                404, error_page("Not available", "<p>Moving an artefact is not wired.</p>")
            )
            return
        if form.get("confirm") != ["yes"]:
            self._respond(
                400,
                error_page(
                    "Not confirmed",
                    "<p>Moving an artefact changes which account its transactions "
                    "derive into. Tick the confirmation box to proceed.</p>",
                ),
            )
            return
        try:
            artefact_id = int(form.get("id", ["0"])[0] or "0")
        except ValueError:
            artefact_id = 0
        typed = (form.get("account_other", [""])[0] or "").strip()
        picked = (form.get("account", [""])[0] or "").strip()
        if not artefact_id or not (typed or picked):
            self._respond(
                400,
                error_page("Bad request", "<p>Artefact id and account required.</p>"),
            )
            return
        # A name typed to CORRECT a mis-pick is exactly where a second typo
        # compounds the first, so an unrecognised one asks before it becomes
        # an account of its own.
        account = self.chosen_account(
            typed=typed,
            picked=picked,
            confirmed=(form.get(NEW_ACCOUNT_FIELD, [""])[0] or ""),
            action="/refile-artefact",
            carry=lambda: {"id": str(artefact_id), "confirm": "yes"},
            proceed_label=f"Declare it and move artefact {artefact_id} to it",
        )
        if account is None:
            return
        before = self.answer_standing(account)
        old = hook(artefact_id, account)
        if old is None:
            self._respond(404, error_page("Not found", "<p>No such artefact.</p>"))
            return
        verification = self.answer_sentence(account, before)
        self._respond(
            200,
            render_page(
                ARTEFACT_MOVED,
                self.answer_link(account)
                + (self.answer_link(old) if old != account else "")
                + (f"<p>{html.escape(verification)}</p>" if verification else "")
                + f"<p>Moved from <strong>{html.escape(old)}</strong> to "
                f"<strong>{html.escape(account)}</strong>. The correction is "
                "recorded in the artefact's provenance.</p>"
                "<p>Now run <strong>Rebuild from raw</strong> (danger zone) so "
                "the transactions follow the corrected filing.</p>" + HOME_LINK,
            ),
        )

    def _account(self, params: dict[str, list[str]]) -> None:
        hook = self.bound_config.account_shape
        if hook is None:
            self._respond(404, error_page("Not available", "<p>No shape wired.</p>"))
            return
        ref = (params.get("ref", [""])[0] or "").strip()
        shape = hook(ref) if ref else None
        if shape is None:
            self._respond(
                404,
                error_page(
                    "Nothing held",
                    "<p>No merged transactions for this account yet.</p>",
                ),
            )
            return
        raw_summary = shape.get("summary")
        summary: dict[str, object] = raw_summary if isinstance(raw_summary, dict) else {}
        sources = shape.get("sources")
        source_list = ", ".join(
            code_html(str(s)) for s in (sources if isinstance(sources, list) else [])
        )
        shown = self._account_names().of(ref)
        raw_details = shape.get("details")
        details = raw_details if isinstance(raw_details, dict) else {}
        details_html = ""
        if details:
            details_html = (
                f'<br><span class="muted">'
                f'{html.escape(str(details.get("display_name", "")))} '
                f'({html.escape(str(details.get("account_type", "")))}) '
                f'via {html.escape(str(details.get("connection", "")))}</span>'
            )
        id_line = f"<br>{shown.code()}" if shown.labelled else ""
        raw_breakdown = shape.get("breakdown")
        breakdown = raw_breakdown if isinstance(raw_breakdown, dict) else {}
        body = (
            f"<p><strong>{shown.as_name()}</strong>{id_line}{details_html}<br>"
            f"{plural(int(str(shape.get('count', 0) or 0)), 'merged transaction')} "
            f"from {source_list or 'unknown sources'}</p>"
            "<p>This is the merged layer - what the store believes after "
            "matching - not one payload. The raw artefacts remain the "
            "evidence underneath.</p>"
            + _breakdown_html(breakdown)
            + "<h2>Computed shape</h2>"
            + _shape_html(summary)
            + (
                # Where the render cost went, on the page it cost - the
                # 40-second-index lesson: a slow page must name its own
                # hotspot where the person suffering it is already looking.
                '<p class="muted mono">computed: '
                + html.escape(
                    ", ".join(str(entry) for entry in raw_timings)
                    if isinstance(raw_timings := shape.get("timings"), list)
                    else ""
                )
                + "</p>"
                if shape.get("timings")
                else ""
            )
            + HOME_LINK
        )
        self._respond(200, render_page(page_name("/account"), body))

    def _connect(self, params: dict[str, list[str]]) -> None:
        # Reachable by a bookmark or an old link long after the form stopped being
        # offered, and a settled configuration must not present as a fault: without
        # this the request runs on into provider code with no client id and fails
        # somewhere that reads like a bug.
        if not self.bound_config.bank_authorisation:
            self._respond(
                501,
                error_page(
                    "Bank authorisation is not configured",
                    "<p>This instance has no bank provider configured, so there is "
                    "nothing to authorise against. Statements, imports, "
                    "categorisation and coverage are unaffected.</p>",
                ),
            )
            return
        checker = self.bound_config.update_in_progress
        if checker is not None:
            in_progress = False
            with contextlib.suppress(Exception):
                in_progress = checker()
            if in_progress:
                self._respond(
                    503,
                    error_page(
                        "Stack update in progress",
                        "<p>A stack update is running and could interrupt an "
                        "authorisation mid-SCA - that five-minute window does "
                        "not come back. Try again in a minute.</p>",
                    ),
                )
                return
        take = self.bound_config.auth_lease_take
        if take is not None:
            with contextlib.suppress(Exception):
                take()
        name = (params.get("name", [""])[0] or "").strip()
        # Validated HERE as well as on rename: a namespace policed at one
        # entrance is not policed. Reconnects legitimately reuse an
        # existing name, so the already-taken rule is not applied - only
        # the shape, and the names no connection may ever have.
        try:
            validate_connection_name(name)
        except ValueError as exc:
            self._respond(
                400, error_page("Name required", f"<p>{html.escape(str(exc))}</p>")
            )
            return

        forced = params.get("force", ["0"])[0] == "1"
        check = self.bound_config.preflight
        if check is not None and not forced:
            concerns = check()
            if concerns:
                # Stop HERE, before any state is minted: no journey has
                # started, so nothing should be waiting for one to return. The
                # override exists because a preflight that cannot be overridden
                # becomes a gate whenever the check itself is wrong.
                listed = "".join(f"<li>{html.escape(c)}</li>" for c in concerns)
                target = quote(name, safe="")
                self._respond(
                    200,
                    error_page(
                        "Before you go to the bank",
                        f"<p>These would make the authorisation fail at the last "
                        f"step, after the bank login:</p><ul>{listed}</ul>"
                        f'<p><a class="button" href="/connect?name={target}&force=1">'
                        "Try anyway</a></p>",
                    ),
                )
                return

        state = self.bound_session.begin(name)
        # A reconnect pins the picker to the bank this connection already
        # goes through - the wrong bank must not be one tap away. New
        # connections get the full picker.
        pinned = None
        if self.bound_config.pinned_providers is not None:
            try:
                pinned = self.bound_config.pinned_providers(name)
            except Exception:
                pinned = None
        if pinned:
            link = build_auth_link(
                client_id=self.bound_config.client_id,
                redirect_uri=self.bound_config.redirect_uri,
                state=state,
                providers=pinned,
            )
        else:
            link = build_auth_link(
                client_id=self.bound_config.client_id,
                redirect_uri=self.bound_config.redirect_uri,
                state=state,
            )
        self.send_response(302)
        self.send_header("Location", link)
        self.end_headers()

    def _actual_history(self) -> None:
        hook = self.bound_config.actual_history
        if hook is None:
            self._respond(404, error_page("Not available", "<p>No history wired.</p>"))
            return
        payload: object = []
        try:
            payload = hook()
        except Exception:
            payload = []
        history = _read_history(payload)
        from .web_actual_history import actual_history_body

        body = actual_history_body(history) + HOME_LINK
        self._respond(200, render_page("Actual sync history", body))

    def _artefact_account(self, artefact_id: int) -> str:
        """The account an artefact is filed under, or "" where it has no ledger to open."""
        detail_hook = self.bound_config.artefact_detail
        if detail_hook is None:
            return ""
        try:
            detail = detail_hook(artefact_id)
        except Exception:
            return ""
        account = str(detail.get("account_ref", "")) if detail else ""
        return "" if account == UNASSIGNED_ACCOUNT else account

    def _replay_artefact(self, form: dict[str, list[str]]) -> None:
        hook = self.bound_config.replay_artefact
        if hook is None:
            self._respond(404, error_page("Not available", "<p>Not wired.</p>"))
            return
        try:
            artefact_id = int((form.get("id", [""])[0] or "").strip())
        except ValueError:
            self._respond(400, error_page("Bad request", "<p>Artefact id required.</p>"))
            return
        account = self._artefact_account(artefact_id)
        before = self.answer_standing(account)
        try:
            summary = hook(artefact_id)
        except Exception as exc:
            self._respond(
                400,
                error_page(
                    "Could not rebuild the artefact's transactions",
                    self.answer_link(account) + f"<p>{html.escape(str(exc))}</p>",
                ),
            )
            return
        verification = self.answer_sentence(account, before)
        self._respond(
            200,
            render_page(
                ARTEFACT_REBUILT,
                self.answer_link(account)
                + f"<p>{html.escape(summary)}</p>"
                + (f"<p>{html.escape(verification)}</p>" if verification else "")
                + "<p>Additive and idempotent: rebuilding again matches "
                "instead of duplicating. A full rebuild is only for transactions "
                "that are wrong, not merely absent.</p>"
                f'<p><a class="button" href="/artefact?id={artefact_id}">'
                "Back to the artefact</a></p>" + HOME_LINK,
            ),
        )

    #: Nothing is stored and nothing is parsed here - the page reads a PDF's
    #: LAYOUT so a parser can be written for a bank's format. Masked output
    #: is the default and the only thing safe to send anywhere.
    STATEMENT_SHAPE_BLURB = (
        "<p>Bank statements carry facts no feed exposes: the terms (rates "
        "by kind, fees, promotional periods and when they revert), the "
        "opening and closing balances, and - for accounts with no feed at "
        "all - the transactions themselves. Writing a parser for a bank's "
        "format needs its LAYOUT, not its contents.</p>"
        # What the shape shows. Left out of a sitting that shows values
        # (`values_sitting`), whose banner already says what is shown.
        "{masking}"
        "<p>The file is KEPT as evidence, before any account is chosen - "
        "the exports worth keeping most are the ones that cannot be "
        "fetched twice. Nothing is imported until it is assigned to an "
        "account.</p>"
    )
    STATEMENT_SHAPE_MASKING = (
        "<p>This page reads a PDF and shows its shape with every value "
        "masked: digits become 9s, other words become Xs of the same "
        "length and casing, and spacing, headers and punctuation survive. "
        "The masked output is safe to share; the real contents are not.</p>"
    )

    def _statement_shape_form(self, note: str = "") -> None:
        body = (
            "<h2>Statement shape</h2>"
            + self.STATEMENT_SHAPE_BLURB.format(
                masking=values_sitting.unless_sitting(self.STATEMENT_SHAPE_MASKING)
            )
            + note
            + '<form action="/statement-shape" method="post" '
            'enctype="multipart/form-data">'
            # NOT `required`. Either box may supply the files, and the
            # browser validates this one before any script runs - so
            # choosing a folder and nothing else was refused by the page
            # itself, with a message pointing at the empty box rather than
            # the full one. Emptiness is checked where both boxes can be
            # seen at once: in the script, and at the door behind it.
            '<p><input type="file" name="file" accept="application/pdf" '
            'aria-label="Statement files" multiple></p>'
            '<p class="muted">Several at once is fine - keeping a statement '
            "asks nothing about it, so a batch carries no more risk than "
            "one.</p>"
            # Offered as a SECOND input rather than replacing the first.
            # Directory picking is not available everywhere - notably not
            # on every phone - and a browser that does not support it
            # treats this as an ordinary file box, which still works.
            '<p><label>...or choose a whole folder, if your browser offers '
            'it: <input type="file" name="folder" id="folder" '
            'webkitdirectory directory multiple></label></p>'
            '<p class="muted">Anything in it that is not a PDF is ignored, '
            "and the count of what was left out is reported. Files already "
            "held are recognised before they are sent, so choosing the same "
            "folder twice costs almost nothing the second time.</p>"
            '<p><label><input type="checkbox" name="force" value="1" '
            'id="force"> Send every file even if this statement is already '
            "held - slower, and the way to replace a stored copy you "
            "doubt</label></p>"
            '<p><button type="submit">Read the shape</button></p>'
            '<div id="progress" class="muted mono"></div>'
            # Reachable from where statements are sent, because "what have
            # I already uploaded?" is the question asked immediately
            # before uploading and immediately after.
            '<p><a href="/statements">Every statement kept so far</a></p>'
            + f"<script>{UPLOAD_SCRIPT}</script>"
            "</form>" + HOME_LINK
        )
        self._respond(200, render_page("Statement shape", body))

    def _statement_shape(self) -> None:

        length = int(self.headers.get("Content-Length") or 0)
        # Generous, because a batch of statements is the ordinary case now
        # and a person who has just chosen a dozen files should not have to
        # discover a limit by tripping over it.
        if length > 200 * 1024 * 1024:
            self._respond(
                413,
                error_page(
                    "Too large",
                    "<p>Even a batch of statements is not this big. Upload "
                    "them in smaller groups.</p>",
                ),
            )
            return
        # Timed separately from the reading that follows, because they fail
        # differently: this is the network carrying the bytes here, and a
        # slow one looks identical to slow processing from a browser.
        handling_began = time.perf_counter()
        received_began = handling_began
        try:
            uploaded, _fields = _parse_multipart_files(
                self.headers.get("Content-Type") or "", self.rfile.read(length)
            )
        except Exception as exc:
            self._respond(
                400,
                error_page(
                    "Could not read the upload", f"<p>{html.escape(str(exc))}</p>"
                ),
            )
            return
        received_seconds = time.perf_counter() - received_began
        if not uploaded:
            self._statement_shape_form(
                '<p class="alarm">No file was chosen.</p>'
            )
            return

        # What this request asks for in its own fields never discloses:
        # one request with one extra field is exactly the shape an
        # automated caller produces by accident, and these pages are read
        # programmatically as well as by a person. Real contents come with
        # the values sitting only (`values_sitting`), the one rule every
        # other page follows, and the answer is then not kept.
        in_sitting = values_sitting.shown()
        keeper = self.bound_config.keep_statement
        # Name, shape, kept id, and what that file cost. The cost travels
        # per file because an aggregate cannot say WHICH one was slow.
        read: list[tuple[str, ShapeReport, int, Timings, bool]] = []
        already_held = 0
        # A batch listing shows counts and a link per file, and nothing
        # else - so reading each page's GEOMETRY here buys an answer that
        # is then thrown away, at seconds per page per file. A person who
        # picks fifteen statements waits minutes for a table of numbers.
        # The geometry is read when a shape is actually displayed: for the
        # single-file case below, and at each kept statement's own address.
        want_columns = len(uploaded) == 1
        timings = Timings()
        timings.record("receive", received_seconds)
        pages = 0
        for payload, filename in uploaded:
            # One clock per file, merged into the batch's afterwards, so
            # the per-file and aggregate views come from the SAME
            # measurements and cannot drift apart.
            per_file = Timings()
            shape = self._read_shape(
                payload,
                filename,
                mask=not in_sitting,
                columns=want_columns,
                timings=per_file,
            )
            pages += shape.page_count
            artefact_id = 0
            was_new = False
            if keeper is not None and shape.readable and shape.line_count:
                # Kept BEFORE an account is chosen, because the exports most
                # worth keeping are the ones that cannot be fetched twice.
                with per_file.phase("keep"):
                    artefact_id, was_new = keeper(payload, filename)
            already_held += 0 if was_new or not artefact_id else 1
            timings.merge(per_file)
            read.append((filename, shape, artefact_id, per_file, was_new))

        shape = read[0][1]
        rows = "".join(
            "<tr><td>"
            + html.escape(name or "(unnamed)")
            + "</td><td>"
            + (
                f'<a href="/statement-shape?artefact={kept_id}">{kept_id}</a>'
                if kept_id
                else '<span class="alarm">not kept</span>'
            )
            + f"</td><td>{plural(report.line_count, 'line')}, "
            f"{plural(report.page_count, 'page')}</td><td>"
            + (
                "kept"
                if kept_id and is_new
                else "already held"
                if kept_id
                else html.escape(report.describe().split(" - ")[0].split(": ", 1)[-1])
            )
            # Per file as well as in aggregate, because the aggregate
            # cannot say WHICH file was the slow one - and "one pathological
            # document" and "every document costs this" are different
            # faults with different fixes.
            + f"</td><td class='mono'>{took.total():.2f}s</td>"
            # The breakdown beside the total, because "this file was slow"
            # and "this STEP was slow for this file" are different findings
            # and the second is the one that says what to do next.
            + "<td class='mono'>"
            + html.escape(
                " ".join(
                    f"{phase.name} {phase.total:.2f}" for phase in took.summary()
                )
                or "-"
            )
            + "</td></tr>"
            for name, report, kept_id, took, is_new in read
        )
        kept_ids = [str(kept_id) for _n, _r, kept_id, _t, _new in read if kept_id]
        matrix = (
            "<table><tr><th>Phase</th><th>Runs</th><th>Total</th>"
            "<th>Least</th><th>Median</th><th>Most</th></tr>"
            + "".join(
                f"<tr><td>{html.escape(phase.name)}</td>"
                f"<td class='mono'>{phase.count}</td>"
                f"<td class='mono'>{phase.total:.2f}s</td>"
                f"<td class='mono'>{phase.least:.2f}s</td>"
                f"<td class='mono'>{phase.middle:.2f}s</td>"
                f"<td class='mono'>{phase.most:.2f}s</td></tr>"
                for phase in timings.summary()
            )
            + "</table>"
        )
        # Reading is per PAGE; receiving is per byte over whatever link the
        # browser is on. Dividing the pair by pages produces a rate that
        # moves when the network does and reads as though pages got dearer.
        processing = timings.total() - timings.seconds("receive")
        per_page = (
            f", {processing / pages:.2f}s per page across {plural(pages, 'page')} "
            "to read (receiving is not per page)"
            if pages
            else ""
        )
        summary = (
            f"<p>{plural(len(read), 'file')} read, {len(kept_ids) - already_held} "
            f"newly kept"
            # Named rather than folded into the total. Uploading the same
            # statement twice is the ordinary case when a person cannot
            # recall what they sent before, and a listing that reports a
            # duplicate identically to a new file answers the wrong
            # question - it says how many files were sent, which they
            # already know, instead of how many were new.
            + (
                f", {already_held} already held (same contents, so the "
                "statement it was kept as first time is reused rather than "
                "stored twice)"
                if already_held
                else ""
            )
            + f". Each {'shape' if in_sitting else 'masked shape'} stays at its own "
            "address, so it can be read again without uploading anything again, "
            "and assigned to an account later.</p>"
            "<table><tr><th>File</th><th>Statement</th><th>Size</th>"
            f"<th>Outcome</th><th>Took</th><th>Breakdown</th></tr>{rows}</table>"
            + (
                f'<p class="mono">statements {", ".join(kept_ids)}</p>'
                if len(kept_ids) > 1
                else ""
            )
            # Shown whether or not it is alarming. A figure that appears
            # only once somebody suspects a problem cannot be the thing
            # that tells them there is one.
            + '<p class="muted mono" id="timings">timings: '
            + html.escape(
                timings.describe(
                    wall_seconds=time.perf_counter() - handling_began
                )
            )
            + html.escape(per_page)
            + "</p>"
            # Its own paragraph, OUTSIDE the timings element. The upload
            # script reads that element to show the phases beside its own
            # measurements, so prose living inside it arrived in the
            # middle of a table cell.
            + '<p class="muted">'
            # Whatever is left after the residue is OUTSIDE this process:
            # the browser reading files off disk and encoding them, the
            # link, and the response travelling back. Said plainly, because
            # a person comparing this against a stopwatch deserves to know
            # which side of the wire the difference lives on.
            + "Server side only - a browser also spends time reading "
            "and encoding the files before any of this starts, and "
            "receiving the reply after it ends.</p>"
            + matrix
        )
        body = "<h2>Statement shape</h2>" + summary
        if len(read) == 1:
            # One file, so show its shape here rather than making the
            # person follow a link to the thing they just asked for.
            body += (
                f'<pre class="scroll" style="white-space:pre">'
                f"{html.escape(shape.describe())}</pre>"
            )
        body += (
            '<p><a class="button" href="/statement-shape">Read another</a></p>'
            + HOME_LINK
        )
        self._respond(200, render_page("Statement shape", body), no_store=in_sitting)

    def _read_shape(
        self,
        payload: bytes,
        filename: str,
        *,
        mask: bool,
        columns: bool = True,
        timings: Timings | None = None,
    ) -> ShapeReport:
        from ..ingest.statement_shape import shape_report

        with tempfile.TemporaryDirectory() as scratch:
            # Written to a temporary file because the readers take a path,
            # and removed on the way out: this page stores nothing.
            temporary = _in_scratch(scratch, _scratch_name(filename))
            temporary.write_bytes(payload)
            return shape_report(
                temporary,
                mask=mask,
                limit=1200,
                columns=columns,
                timings=timings,
            )

    def _kept_statement_shape(self, artefact_id: int) -> None:
        """A kept statement's shape, at an address that stays put.

        Masked unless the request is inside a values sitting (`values_sitting`), which is
        a deliberate act of its own, never a link, and then the real shape is answered with
        `no-store`. An address that returned real contents to any request would be a standing
        bypass of that act, and a link that exists at all is a link something can follow.
        """
        hook = self.bound_config.statement_payload
        if hook is None:
            self._respond(404, error_page("Not available", "<p>Not wired.</p>"))
            return
        held = hook(artefact_id)
        if held is None:
            self._respond(
                404,
                error_page("Not found", "<p>No kept statement with that id.</p>"),
            )
            return
        filename, payload = held
        in_sitting = values_sitting.shown()
        values = "values shown for this sitting" if in_sitting else "values masked"
        view = self.bound_config.kept_statement_view
        if view is None:
            shape = self._read_shape(payload, filename, mask=not in_sitting)
            shape_text = shape.describe()
            found_html = self._reader_found_html(artefact_id, payload)
        else:
            by_token, whole = self._section_accounts(artefact_id)
            stored = view(
                artefact_id, not in_sitting, lambda key: by_token.get(section_token(key), ""), whole
            )
            if stored is None:
                shape_text = f"{filename}: {not_yet_extracted_words()}"
                found_html = ""
            else:
                shape_text = f"{filename}: {stored[0]}"
                found_html = findings_html(stored[1], code_html)
        body = (
            f"<h2>Statement shape</h2><p class=\"muted\">Kept statement "
            f"{artefact_id}, {values}. This address stays put, so the "
            "shape can be read again without uploading the file again.</p>"
            f'<pre class="scroll" style="white-space:pre">'
            f"{html.escape(shape_text)}</pre>"
            + found_html
            + (self._assign_form(artefact_id) if self._is_kept(artefact_id) else "")
            + '<p><a class="button" href="/statement-shape">Read another</a></p>'
            + HOME_LINK
        )
        self._respond(200, render_page("Statement shape", body), no_store=in_sitting)

    def _section_accounts(self, artefact_id: int) -> tuple[dict[str, str], str]:
        """The account each of a kept statement's sections is assigned to, by section token, and
        the account a document read whole is filed under ("" while it waits for one). From the
        kept-statements listing, which a GET already serves."""
        whole = ""
        by_token: dict[str, str] = {}
        listing = self.bound_config.kept_statements
        if listing is not None:
            for entry in listing():
                if int(str(entry["id"])) != artefact_id:
                    continue
                filed = str(entry.get("account_ref") or "")
                whole = "" if filed == UNASSIGNED_ACCOUNT else filed
                sections = entry.get("sections")
                for part in sections if isinstance(sections, list) else []:
                    by_token[str(part["token"])] = str(part.get("account") or "")
        return by_token, whole

    def _reader_found_html(self, artefact_id: int, payload: bytes) -> str:
        """What the reader concluded from a kept statement, beneath its masked shape.

        Masked only, like the shape: dates, counts, and fixed labels (`reader_findings`). Read
        from the bytes, so only where the shape page has no `kept_statement_view` wired.
        """
        by_token, whole = self._section_accounts(artefact_id)
        found = findings_of(
            payload,
            account_of=lambda key: by_token.get(section_token(key), ""),
            whole_account=whole,
        )
        return findings_html(found, code_html)

    def _assign_form(self, artefact_id: int) -> str:
        """Whose is this, and read it in.

        Offered on the kept statement's own page, because deciding an
        account is a judgement about a document a person is looking at -
        not a box to fill before they are allowed to look.
        """
        if self.bound_config.assign_kept_statement is None:
            return ""
        options = self.picker_account_options()
        return (
            "<h3>Assign to an account</h3><p>Reading it in resolves its transactions "
            "against everything already held. The parser's own arithmetic "
            "gate still applies: a statement whose transactions do not carry its "
            "declared balances is refused rather than stored.</p>"
            '<form action="/statement-assign" method="post">'
            f'<input type="hidden" name="artefact" value="{artefact_id}">'
            + account_picker(options)
            + '<p><button type="submit">Assign and read in</button></p></form>'
        )

    def _is_kept(self, artefact_id: int) -> bool:
        """Is this a kept statement, as opposed to a PDF imported to an account?"""
        hook = self.bound_config.kept_statement_ids
        return hook is None or artefact_id in hook()


    def _statements_page(self, ref: str = "") -> None:
        """Every kept statement, grouped by what it is waiting for, or with `ref` the statements
        kept for that one account, newest first.

        Served on a GET, so file names, dates, account labels, parser names
        and counts only: nothing a statement says.
        """
        hook = self.bound_config.kept_statements
        if hook is None:
            self._respond(404, error_page("Not available", "<p>Not wired.</p>"))
            return
        entries = hook()
        names = self._account_names()
        options = self.picker_account_options()
        can_assign = self.bound_config.assign_kept_statement is not None
        can_section_assign = self.bound_config.assign_statement_section is not None
        from .web_statements import statements_body

        can_move = self.bound_config.refile_artefact is not None
        can_move_section = self.bound_config.move_statement_section is not None

        self._respond(
            200,
            render_page(
                "Kept statements",
                statements_body(
                    entries,
                    names=names,
                    options=options,
                    can_assign=can_assign,
                    can_section_assign=can_section_assign,
                    can_move=can_move,
                    can_move_section=can_move_section,
                    ref=ref,
                )
                + HOME_LINK,
            ),
        )

    def _statements_assign(self) -> None:
        """Give several kept statements one account, each read in turn.

        One refusal never stops the rest: a statement the parser's own
        arithmetic gate refuses is reported against its file name and the
        others are still read, so a month that does not balance costs one
        line rather than the whole batch.
        """
        hook = self.bound_config.assign_kept_statement
        shape = self.bound_config.statement_payload
        if hook is None or shape is None:
            self._respond(404, error_page("Not available", "<p>Not wired.</p>"))
            return
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(
            self.rfile.read(length).decode("utf-8", "replace"), keep_blank_values=True
        )
        # Bring in's one form, a chooser for each statement or account of one, is answered
        # there; the fields below are the older form of one account for several statements.
        if self.statements_assign_each(form):
            return
        wanted = [
            part.strip()
            for value in form.get("artefacts", []) + form.get("artefact", [])
            for part in value.split(",")
            if part.strip()
        ]
        typed = (form.get("account_other") or [""])[0].strip()
        picked = (form.get("account") or [""])[0].strip()
        if (
            not wanted
            or not all(part.isdigit() for part in wanted)
            or not (typed or picked)
        ):
            self._respond(
                400,
                error_page(
                    "Not assigned",
                    "<p>A kept statement and an account are both needed.</p>"
                    + HOME_LINK,
                ),
            )
            return
        ids = list(dict.fromkeys(int(part) for part in wanted))
        # Every id is checked before any is assigned, so one that is not a
        # kept statement stops the batch instead of leaving half of it done.
        named: list[tuple[str, int]] = []
        for ident in ids:
            held = shape(ident)
            if held is None or not self._is_kept(ident):
                self._respond(
                    400,
                    error_page(
                        "Not assigned",
                        f"<p>No kept statement {ident}. Nothing was assigned.</p>"
                        + HOME_LINK,
                    ),
                )
                return
            named.append((held[0], ident))
        account = self.chosen_account(
            typed=typed,
            picked=picked,
            confirmed=(form.get(NEW_ACCOUNT_FIELD) or [""])[0],
            action="/statements-assign",
            carry=lambda: {"artefacts": ",".join(str(ident) for ident in ids)},
            proceed_label="Declare it and read the statements in",
        )
        if account is None:
            return
        try:
            validate_canonical_name(account)
        except ValueError as exc:
            self._respond(
                400,
                error_page(
                    "Not assigned", f"<p>Not assigned: {html.escape(str(exc))}</p>" + HOME_LINK
                ),
            )
            return
        lines = []
        read_in = 0
        waiting = 0
        before = self.answer_standing(account)
        review = self.bound_config.review_kept_statement
        for name, ident in sorted(named):
            try:
                report = review(ident, account) if review is not None else None
            except Exception:
                # The assignment below says what is wrong in that case.
                report = None
            if report is not None:
                waiting += 1
                lines.append(
                    f'<li class="account"><p><strong>{html.escape(name)}</strong></p>'
                    '<p class="alarm">Needs confirming, and was not read in: '
                    f"{html.escape(report.doubt)}</p>"
                    + (f"<p>{html.escape(report.evidence)}</p>" if report.evidence else "")
                    + '<form method="post" action="/statement-assign">'
                    f'<input type="hidden" name="artefact" value="{ident}">'
                    f'<input type="hidden" name="account" value="{html.escape(account)}">'
                    f'<input type="hidden" name="{DOUBT_ACK_FIELD}" '
                    f'value="{html.escape(doubt_token(str(ident), "", account))}">'
                    + submit_button("It is this account's - read it in anyway", secondary=True)
                    + "</form></li>"
                )
                continue
            try:
                outcome = hook(ident, account)
            except Exception as exc:
                lines.append(
                    f'<li class="account"><p><strong>{html.escape(name)}</strong></p>'
                    f'<p class="alarm">Refused: {html.escape(str(exc))}</p>'
                    "<p>Still kept, and still waiting for an account.</p></li>"
                )
                continue
            if " read by " in outcome:
                read_in += 1
                css = "ok"
            else:
                css = "alarm"
            lines.append(
                f'<li class="account"><p><strong>{html.escape(name)}</strong></p>'
                f'<p class="{css}">{html.escape(outcome)}</p></li>'
            )
        refused = len(named) - read_in - waiting
        confirming = f", {waiting} needing confirmation" if waiting else ""
        verification = self.answer_sentence(account, before)
        self._respond(
            200,
            render_page(
                "Statements read in",
                self.answer_link(account)
                + f"<h2>Statements read in</h2><p>{read_in} read in, {refused} refused"
                f"{confirming}, each in file-name order.</p>"
                + (f"<p>{html.escape(verification)}</p>" if verification else "")
                + f'<ul class="accounts">{"".join(lines)}</ul>'
                '<p><a class="button" href="/statements">Back to kept statements</a></p>'
                + HOME_LINK,
            ),
        )

    def _statement_assign(self) -> None:
        hook = self.bound_config.assign_kept_statement
        if hook is None:
            self._respond(404, error_page("Not available", "<p>Not wired.</p>"))
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        fields = {
            key: values[0]
            for key, values in parse_qs(raw, keep_blank_values=True).items()
        }
        artefact = fields.get("artefact", "").strip()
        typed = (fields.get("account_other") or "").strip()
        picked = (fields.get("account") or "").strip()
        if not artefact.isdigit() or not (typed or picked):
            self._respond(
                400,
                error_page(
                    "Not assigned",
                    "<p>A kept statement and an account are both needed.</p>"
                    + HOME_LINK,
                ),
            )
            return
        # Where the press came from, read once and carried through the doubt and new-account
        # pages as a field, because the Referer of the press that follows them is theirs.
        back = self._answer_back({BACK_FIELD: [fields.get(BACK_FIELD, "")]})
        carried_back = {BACK_FIELD: back} if back == "/bring-in" else {}
        # Asked before a typed new name is declared, so walking away from the
        # doubt page leaves no account behind.
        review = self.bound_config.review_kept_statement
        acknowledged = self.doubt_acknowledged(
            fields=fields,
            action="/statement-assign",
            carried={**_asked(fields, ("artefact", *_ACCOUNT_FIELDS)), **carried_back},
            artefact=artefact,
            section="",
            account=typed or picked,
            review=(lambda: review(int(artefact), typed or picked))
            if review is not None
            else None,
        )
        if acknowledged is None:
            return
        account = self.chosen_account(
            typed=typed,
            picked=picked,
            confirmed=fields.get(NEW_ACCOUNT_FIELD, ""),
            action="/statement-assign",
            carry=lambda: {**_asked(fields, ("artefact", DOUBT_ACK_FIELD)), **carried_back},
            proceed_label="Declare it and read the statement in",
        )
        if account is None:
            return
        before = self.answer_standing(account)
        # A statement assigned from Bring in is answered by Bring in: what it settled at the top
        # and what is still wanted beneath. Anywhere else the plain answer page is kept.
        from_bring_in = back == "/bring-in"
        bring_in_before = self.answer_standings() if from_bring_in else {}
        bring_in_wanted = self.answer_wanted() if from_bring_in else None
        try:
            outcome = hook(int(artefact), account, doubt_acknowledged=acknowledged)
        except Exception as exc:
            # The gate speaks here: a statement whose rows do not carry its
            # own balances is refused, and saying why is the whole point.
            self._respond(
                200,
                render_page(
                    "Not read in",
                    self.answer_link(account)
                    + '<h2>Not read in</h2><p class="alarm">'
                    + html.escape(str(exc))
                    + "</p><p>The file is still kept, so a better parser can "
                    "read it later without it being uploaded again.</p>"
                    + HOME_LINK,
                ),
            )
            return
        if outcome.startswith("Not assigned"):
            self._respond(
                200,
                render_page(
                    "Not read in",
                    self.answer_link(account)
                    + '<h2>Not read in</h2><p class="alarm">'
                    + html.escape(outcome)
                    + "</p><p>The file is still kept, waiting for an account.</p>"
                    + HOME_LINK,
                ),
            )
            return
        if from_bring_in:
            self.answer_settled(int(artefact), account, bring_in_before, outcome, bring_in_wanted)
            return
        verification = self.answer_sentence(account, before)
        self._respond(
            200,
            render_page(
                "Read in",
                self.answer_link(account)
                + f'<h2>Read in</h2><p class="ok">{html.escape(outcome)}</p>'
                + (f"<p>{html.escape(verification)}</p>" if verification else "")
                + '<p><a class="button" href="/statement-shape">Read another</a>'
                "</p>" + HOME_LINK,
            ),
        )

    def _statement_section_move(self, form: dict[str, list[str]]) -> None:
        """Move one assigned account of an "all accounts" statement to another account, with the
        rows it read in: the whole-statement move (`_refile_artefact`) for one section of it."""
        hook = self.bound_config.move_statement_section
        if hook is None:
            self._respond(
                404,
                error_page("Not available", "<p>Moving a statement's account is not wired.</p>"),
            )
            return
        artefact = (form.get("artefact", [""])[0] or "").strip()
        section = (form.get("section", [""])[0] or "").strip()
        typed = (form.get("account_other", [""])[0] or "").strip()
        picked = (form.get("account", [""])[0] or "").strip()
        if not artefact.isdigit() or not section or not (typed or picked):
            self._respond(
                400,
                error_page(
                    "Not moved",
                    "<p>A kept statement, one of its accounts, and the account to move it to "
                    "are all needed.</p>" + HOME_LINK,
                ),
            )
            return
        if form.get("confirm") != ["yes"]:
            self._respond(
                400,
                error_page(
                    "Not confirmed",
                    "<p>Moving an account of a statement changes which account its "
                    "transactions derive into. Tick the confirmation box to proceed.</p>",
                ),
            )
            return
        account = self.chosen_account(
            typed=typed,
            picked=picked,
            confirmed=(form.get(NEW_ACCOUNT_FIELD, [""])[0] or ""),
            action="/statement-section-move",
            carry=lambda: {"artefact": artefact, "section": section, "confirm": "yes"},
            proceed_label="Declare it and move the account of the statement to it",
        )
        if account is None:
            return
        before = self.answer_standing(account)
        try:
            old = hook(int(artefact), section, account)
        except DataError as exc:
            said = f"<p>{html.escape(str(exc))}</p>"
            self._respond(400, error_page("Not moved", said + HOME_LINK))
            return
        if old == account:
            self._respond(
                200,
                render_page(
                    SECTION_MOVED,
                    self.answer_link(account)
                    + f"<p>That account of the statement is already under "
                    f"<strong>{html.escape(account)}</strong>, so nothing changed.</p>"
                    + HOME_LINK,
                ),
            )
            return
        verification = self.answer_sentence(account, before)
        self._respond(
            200,
            render_page(
                SECTION_MOVED,
                self.answer_link(account)
                + self.answer_link(old)
                + (f"<p>{html.escape(verification)}</p>" if verification else "")
                + f"<p>Moved from <strong>{html.escape(old)}</strong> to "
                f"<strong>{html.escape(account)}</strong>. The choice is kept with the "
                "statement, and the transactions read from that account of it moved with it.</p>"
                "<p>Now run <strong>Rebuild from raw</strong> (danger zone) so every other "
                "figure follows the corrected filing.</p>" + HOME_LINK,
            ),
        )

    def _statement_section_assign(self) -> None:
        """Give one account of an "all accounts" statement its account.

        The same controls as a whole statement - an existing account, or a
        typed new name that must be confirmed - because the decision is the
        same one. What differs is only what it applies to.
        """
        hook = self.bound_config.assign_statement_section
        if hook is None:
            self._respond(404, error_page("Not available", "<p>Not wired.</p>"))
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        fields = {
            key: values[0]
            for key, values in parse_qs(raw, keep_blank_values=True).items()
        }
        artefact = fields.get("artefact", "").strip()
        section = fields.get("section", "").strip()
        typed = (fields.get("account_other") or "").strip()
        picked = (fields.get("account") or "").strip()
        if not artefact.isdigit() or not section or not (typed or picked):
            self._respond(
                400,
                error_page(
                    "Not assigned",
                    "<p>A kept statement, one of its accounts, and an account to "
                    "give it are all needed.</p>" + HOME_LINK,
                ),
            )
            return
        if not self._is_kept(int(artefact)):
            self._respond(
                400,
                error_page(
                    "Not assigned",
                    f"<p>No kept statement {html.escape(artefact)}. Nothing was "
                    "assigned.</p>" + HOME_LINK,
                ),
            )
            return
        section_review = self.bound_config.review_statement_section
        acknowledged = self.doubt_acknowledged(
            fields=fields,
            action="/statement-section-assign",
            carried=_asked(fields, ("artefact", "section", *_ACCOUNT_FIELDS)),
            artefact=artefact,
            section=section,
            account=typed or picked,
            review=(lambda: section_review(int(artefact), section, typed or picked))
            if section_review is not None
            else None,
        )
        if acknowledged is None:
            return
        account = self.chosen_account(
            typed=typed,
            picked=picked,
            confirmed=fields.get(NEW_ACCOUNT_FIELD, ""),
            action="/statement-section-assign",
            carry=lambda: _asked(fields, ("artefact", "section", DOUBT_ACK_FIELD)),
            proceed_label="Declare it and read the account in",
        )
        if account is None:
            return
        before = self.answer_standing(account)
        try:
            outcome = hook(int(artefact), section, account, doubt_acknowledged=acknowledged)
        except Exception as exc:
            self._respond(
                200,
                render_page(
                    "Not read in",
                    self.answer_link(account)
                    + '<h2>Not read in</h2><p class="alarm">'
                    + html.escape(str(exc))
                    + "</p><p>The statement is still kept and this account of it "
                    "is still waiting, so nothing needs uploading again.</p>"
                    '<p><a class="button" href="/statements">Back to kept '
                    "statements</a></p>" + HOME_LINK,
                ),
            )
            return
        if outcome.startswith("Not assigned"):
            self._respond(
                200,
                render_page(
                    "Not read in",
                    self.answer_link(account)
                    + '<h2>Not read in</h2><p class="alarm">'
                    + html.escape(outcome)
                    + "</p><p>The statement is still kept and this account of it "
                    "is still waiting.</p>"
                    '<p><a class="button" href="/statements">Back to kept '
                    "statements</a></p>" + HOME_LINK,
                ),
            )
            return
        verification = self.answer_sentence(account, before)
        self._respond(
            200,
            render_page(
                "Read in",
                self.answer_link(account)
                + f'<h2>Read in</h2><p class="ok">{html.escape(outcome)}</p>'
                + (f"<p>{html.escape(verification)}</p>" if verification else "")
                + '<p><a class="button" href="/statements">Back to kept '
                "statements</a></p>" + HOME_LINK,
            ),
        )

    def _review_page(self, note: str = "", *, masked: bool = False) -> None:
        """The worklist, with the evidence needed to judge each group.

        Deliberately not a list of transactions: the fastest way to empty a
        thousand-row pile is to answer the ten groups that dominate it, and
        the fastest way to answer one wrongly is to be shown a stripped
        label with no example behind it.

        A group's label and example are payees and references, so a GET shows the groups by
        their counts alone and the labels only to a POST made on purpose, marked not to be kept.
        The answers are forms inside that rendering, and what they answer comes back as one.
        """
        hook = self.bound_config.categorise_overview
        if hook is None:
            self._respond(404, error_page("Not available", "<p>Not wired.</p>"))
            return
        try:
            overview = hook()
        except Exception as exc:
            self._respond(
                500, error_page("Worklist failed", f"<p>{html.escape(str(exc))}</p>")
            )
            return

        covered = int(str(overview.get("covered", 0) or 0))
        eligible = int(str(overview.get("eligible", 0) or 0))
        legs = int(str(overview.get("transfer_legs", 0) or 0))
        share = f" ({covered / eligible:.0%})" if eligible else ""
        rows = []
        groups = overview.get("groups")
        for number, group in enumerate(groups if isinstance(groups, list) else [], start=1):
            if masked:
                rows.append(
                    f'<tr><td>Group {number}</td><td>{group.get("count", 0)}</td></tr>'
                )
                continue
            label = str(group.get("label", ""))
            example = str(group.get("example", ""))
            marks = []
            if group.get("reference_coded") and group.get("repeating"):
                marks.append(
                    "opaque reference, but it repeats - identify it once, "
                    "then it can be answered exactly"
                )
            elif group.get("reference_coded"):
                marks.append(
                    "reference codes rather than a payee - an answer here "
                    "would be a guess"
                )
            rows.append(
                "<tr><td class=\"mono\">"
                + html.escape(label)
                + (
                    f'<br><span class="muted mono">{html.escape(example)}</span>'
                    if example and example != label
                    else ""
                )
                + (
                    f'<br><span class="muted">{html.escape("; ".join(marks))}</span>'
                    if marks
                    else ""
                )
                + f"</td><td>{group.get('count', 0)}</td><td>"
                + '<form action="/review-apply" method="post">'
                + f'<input type="hidden" name="label" value="{html.escape(label)}">'
                + f'<input type="text" name="value" size="28" '
                f'aria-label="Answer for {html.escape(label)}" '
                'placeholder="Group: Leaf" autocomplete="off" required>'
                + '<button type="submit">Answer all</button>'
                + "</form>"
                + _bank_offer(label, group)
                + '<form action="/review-defer" method="post">'
                + f'<input type="hidden" name="label" value="{html.escape(label)}">'
                + '<button type="submit">Cannot decide yet</button>'
                + "</form>"
                + (
                    f'<span class="muted">{group.get("deferred", 0)} already '
                    "set aside</span>"
                    if int(str(group.get("deferred", 0) or 0))
                    else ""
                )
                + "</td></tr>"
                + _group_printed(group)
            )

        body = (
            "<h2>Categorise</h2>"
            + note
            + '<p class="muted">This is not the queue the '
            '<a href="/review-report">review queue report</a> lists. That '
            "one holds possible duplicate reports; this one holds payments "
            "with no category.</p>"
            + f"<p>{covered:,} of {plural(eligible, 'eligible transaction')} carry a "
            f"category{share}. {plural(legs, 'confirmed transfer leg')} "
            f"{'is' if legs == 1 else 'are'} excluded - "
            "money that stayed in the household is not spending.</p>"
            + _unfit_splits(overview.get("splits_unfit"))
            + "<p>Answering a group here writes at human rank: it outranks "
            "every later rule sweep and survives every rebuild. Groups with "
            "no obvious answer are better left alone than guessed - the "
            "shape of a payment identifies it when the string does not.</p>"
            + (_groups_method() if rows else "")
            + (
                (
                    '<p class="muted">Showing the masked rendering: the groups are counted, '
                    "and neither their payees nor their references appear.</p>"
                    '<form method="post" action="/review">'
                    '<button class="button" type="submit" style="width:100%">'
                    "Show values and answer them</button></form>"
                    + values_sitting.show_everywhere_press()
                    + "<table><tr><th>Group</th><th>Transactions</th></tr>"
                    if masked
                    else "<table><tr><th>Group</th><th>Transactions</th><th>Answer</th></tr>"
                )
                + "".join(rows)
                + "</table>"
                if rows
                else "<p>Nothing uncategorised.</p>"
            )
            + HOME_LINK
        )
        self._respond(200, render_page("Categorise", body), no_store=not masked)

    def _review_defer(self) -> None:
        hook = self.bound_config.categorise_defer
        if hook is None:
            self._respond(404, error_page("Not available", "<p>Not wired.</p>"))
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        fields = {
            key: values[0]
            for key, values in parse_qs(raw, keep_blank_values=True).items()
        }
        label = fields.get("label", "").strip()
        if not label:
            self._review_page('<p class="alarm">No group was named.</p>')
            return
        try:
            marked = hook(label)
        except Exception as exc:
            self._respond(
                500, error_page("Could not defer", f"<p>{html.escape(str(exc))}</p>")
            )
            return
        self._review_page(
            f'<p class="ok">Set aside {plural(marked, "transaction")} in '
            f"{html.escape(label)} - recorded as looked at and undecided, "
            "and still listed.</p>"
        )

    def _review_apply(self) -> None:
        hook = self.bound_config.categorise_apply
        if hook is None:
            self._respond(404, error_page("Not available", "<p>Not wired.</p>"))
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        fields = {
            key: values[0]
            for key, values in parse_qs(raw, keep_blank_values=True).items()
        }
        label = fields.get("label", "").strip()
        value = fields.get("value", "").strip()
        if not label or not value:
            self._review_page(
                '<p class="alarm">Nothing was answered - a group and a '
                "category are both needed.</p>"
            )
            return
        try:
            written = hook(label, value, "category")
        except Exception as exc:
            self._respond(
                500, error_page("Could not answer", f"<p>{html.escape(str(exc))}</p>")
            )
            return
        self._review_page(
            f'<p class="ok">Answered {plural(written, "transaction")} in '
            f"{html.escape(label)} as {html.escape(value)}.</p>"
        )

    def _review_report(self, *, masked: bool) -> None:
        """The report, masked when fetched and unmasked only when posted for.

        The unmasked rendering names the payees of the largest flagged
        clusters, so it follows `_balance_reconciliation`: no address shows
        it, and the answer is marked not to be kept.
        """
        hook = self.bound_config.review_report_text
        if hook is None:
            self._respond(404, error_page("Not available", "<p>No report wired.</p>"))
            return
        try:
            text = hook(masked)
        except Exception as exc:
            self._respond(
                500, error_page("Report failed", f"<p>{html.escape(str(exc))}</p>")
            )
            return
        showing = (
            '<p class="muted">Showing the masked rendering: counts, account '
            "names, source names, and age bands only.</p>"
            '<form method="post" action="/review-report">'
            '<button class="button" type="submit" style="width:100%">'
            "Show values</button></form>" + values_sitting.show_everywhere_press()
            if masked
            else values_sitting.unless_sitting(
                '<p class="warn">Showing the real values: the '
                "descriptions of the largest flagged clusters are visible.</p>"
                '<p><a class="button" href="/review-report">'
                "Back to the masked rendering</a></p>"
            )
        )
        body = (
            "<p>A flag marks a transaction stored as new that looks like a "
            "duplicate report: another transaction in the same account "
            "matches it on value and date, and only the same-source rule "
            "kept them apart. Each needs a person to confirm it is a "
            "repeated payment and not a duplicate report. "
            '<a href="/review-flags">The review flags page</a> is where they are '
            'answered. The <a href="/review">Categorise</a> page is a different queue '
            "(payments with no category) and does not clear them.</p>"
            "<p>What the open flags are made of: each is given the "
            "strongest proof on file that it is two payments, and a rule "
            "closes the ones already proven on every rebuild and import. "
            "What stays open, by class, account, source, and age, is the "
            "real question.</p>"
            f"{showing}"
            f'<pre class="scroll" style="white-space:pre-wrap">'
            f"{self._named(text)}</pre>" + HOME_LINK
        )
        self._respond(
            200, render_page(page_name("/review-report"), body), no_store=not masked
        )

    def _account_names(self) -> AccountsShown:
        """Every account as a page shows it (`account_names`).

        A naming hook that fails leaves the declared accounts, which are named as ever: a name
        is a convenience, and no page may depend on the provider-label scan succeeding.
        """
        hook = self.bound_config.account_names
        if hook is not None:
            with contextlib.suppress(Exception):
                return hook()
        declared: list[AccountRecord] = []
        with contextlib.suppress(Exception):
            declared = self.declared_accounts()
        return accounts_shown({}, declared)

    def _named(self, text: str) -> str:
        """A report's plain text, escaped, with each account's label beside its reference."""
        return html.escape(self._account_names().in_text(text))

    def _date_lag(self) -> None:
        hook = self.bound_config.date_lag_text
        if hook is None:
            self._respond(404, error_page("Not available", "<p>No report wired.</p>"))
            return
        try:
            text = hook()
        except Exception as exc:
            self._respond(
                500, error_page("Report failed", f"<p>{html.escape(str(exc))}</p>")
            )
            return
        body = (
            "<p>Starling reports both when a payment happened and when it "
            "settled - the truth set for how often dates drift, and how "
            "often the drift would file a payment into the wrong week or "
            "month. Measurement before mechanism: this page decides "
            "whether a date-override layer earns building.</p>"
            f'<pre class="scroll" style="white-space:pre-wrap">'
            f"{html.escape(text)}</pre>" + HOME_LINK
        )
        self._respond(200, render_page(page_name("/date-lag"), body))

    def _identity_health(self) -> None:
        hook = self.bound_config.identity_health_text
        if hook is None:
            self._respond(404, error_page("Not available", "<p>No report wired.</p>"))
            return
        movement_hook = self.bound_config.movement_completeness_text
        exact_hook = self.bound_config.exact_rules_text
        listing_hook = self.bound_config.statement_listing_report
        try:
            text = hook()
            movement = "" if movement_hook is None else movement_hook()
            exact = "" if exact_hook is None else exact_hook()
            listing = None if listing_hook is None else listing_hook()
        except Exception as exc:
            self._respond(
                500, error_page("Report failed", f"<p>{html.escape(str(exc))}</p>")
            )
            return
        def fold(name: str, why: str, report: str | Report) -> str:
            # A report is many lines of counts, so each is closed under the name of what it
            # counts: the page as served is the list of reports, and one is read by opening it.
            # Today sends the reader here when a report names a fault,
            # so that report's fold is open on arrival and its name says how many.
            shown = report if isinstance(report, Report) else Report(report)
            look = f" - {shown.faults} to look at" if shown.faults else ""
            return folded(
                f"{name}{look}",
                f'{why}<pre class="scroll" style="white-space:pre-wrap">'
                f"{self._named(shown.text)}</pre>",
                opened=bool(shown.faults),
            )

        def folded(name: str, inside: str, *, opened: bool = False) -> str:
            return (
                f'<div class="diag-detail"><details{" open" if opened else ""}>'
                f"<summary>{name}</summary>{inside}</details></div>"
            )

        movement_section = (
            ""
            if movement_hook is None
            else fold(
                "Movements",
                "<p>Balances cannot see a fault that nets to nil: two movements held as "
                "one, a pair missing altogether, or a leg paired with the wrong partner. "
                "These checks count the movements themselves on every day.</p>",
                movement,
            )
        )
        listing_section = (
            ""
            if listing is None
            # A measurement that changes no conclusion, and the one report that grows with
            # every account, so it is closed like the others and counts nothing to look at.
            else folded(
                "Statements by what they list",
                statement_listing_html(listing, self._account_names()),
            )
        )
        exact_section = (
            ""
            if exact_hook is None
            else fold(
                "Exact rules",
                "<p>Two facts could replace guesswork in matching: an aggregator item's own "
                "id is a feed item's own id, and the export lists a card payment on the day the "
                "feed says it settled. These count how often each holds, read from the "
                "landed artefacts and not from the transactions held.</p>",
                exact,
            )
        )
        body = (
            "<p>Two faults that are easy to miss: two payments that look identical and "
            "are held as one transaction, and one payment held as two. Each source's own "
            "count of an account's payments is set against the transactions that hold "
            "them.</p>"
            '<p class="muted">Counts and account names only - no amount, '
            "payee or description appears here, so this page can be shown "
            "to somebody who should not see the money.</p>"
            + fold("Each source's count against the transactions held", "", text)
            + movement_section
            + listing_section
            + exact_section
            + HOME_LINK
        )
        self._respond(200, render_page(page_name("/identity-health"), body))

    def _balance_reconciliation(self, *, masked: bool) -> None:
        """The report, masked when fetched and unmasked only when posted for.

        No address shows a figure: a link can be followed, shared, cached,
        and read by anything able to read a page, so the figures answer
        only a request somebody made on purpose, and the answer is marked
        not to be kept.
        """
        hook = self.bound_config.balance_reconciliation_text
        if hook is None:
            self._respond(404, error_page("Not available", "<p>No report wired.</p>"))
            return
        try:
            text = hook(masked)
        except Exception as exc:
            self._respond(
                500, error_page("Report failed", f"<p>{html.escape(str(exc))}</p>")
            )
            return
        showing = (
            '<p class="muted">Showing the masked rendering: account names, '
            "dates, and counts only.</p>"
            '<form method="post" action="/balance-reconciliation">'
            '<button class="button" type="submit" style="width:100%">'
            "Show values</button></form>" + values_sitting.show_everywhere_press()
            if masked
            else values_sitting.unless_sitting(
                '<p class="warn">Showing the real values: balances and '
                "differences are visible.</p>"
                '<p><a class="button" href="/balance-reconciliation">'
                "Back to the masked rendering</a></p>"
            )
        )
        body = (
            "<p>For each account and day, the bank's closing balance is "
            "derived from the running balances on its records without "
            "assuming any order. The sum of the transactions the store holds for "
            "that day is set against the bank's movement, and each day's "
            "closing balance against the next day's opening.</p>"
            f"{showing}"
            f'<pre class="scroll" style="white-space:pre-wrap">'
            f"{self._named(text)}</pre>" + HOME_LINK
        )
        self._respond(
            200, render_page(page_name("/balance-reconciliation"), body), no_store=not masked
        )

    def _period_reconciliation(self, *, masked: bool, ref: str) -> None:
        """The report, masked when fetched and unmasked only when posted for.

        Follows `_balance_reconciliation`: the figures and the leftover rows
        answer only a request made on purpose, and the answer is marked not to
        be kept. The account reference travels in the query on a fetch and in
        a hidden field on the post, and is only ever a name.
        """
        report_hook = self.bound_config.period_report
        hook = self.bound_config.period_reconciliation_text
        if hook is None and report_hook is None:
            self._respond(404, error_page("Not available", "<p>No report wired.</p>"))
            return
        text = ""
        report: PeriodReport | None = None
        try:
            if report_hook is not None:
                found = report_hook(ref)
                if isinstance(found, str):
                    text = found
                else:
                    report = found
            elif hook is not None:
                text = hook(masked, ref)
        except Exception as exc:
            self._respond(
                500, error_page("Report failed", f"<p>{html.escape(str(exc))}</p>")
            )
            return
        held = html.escape(ref, quote=True)
        scope = (
            f'<input type="hidden" name="ref" value="{held}">' if ref else ""
        )
        back = (
            f"/period-reconciliation?ref={quote(ref, safe='')}"
            if ref
            else "/period-reconciliation"
        )
        showing = (
            '<p class="muted">Showing the masked rendering: account names, '
            "dates, counts, and which explanation holds only.</p>"
            '<form method="post" action="/period-reconciliation">'
            + scope
            + '<button class="button" type="submit" style="width:100%">'
            "Show values</button></form>" + values_sitting.show_everywhere_press()
            if masked
            else values_sitting.unless_sitting(
                '<p class="warn">Showing the real values: figures and the '
                "unmatched transactions are visible.</p>"
                f'<p><a class="button" href="{html.escape(back, quote=True)}">'
                "Back to the masked rendering</a></p>"
            )
        )
        if report is not None:
            from .web_period_reconciliation import period_reconciliation_body

            body = (
                period_reconciliation_body(
                    report, masked=masked, names=self._account_names(), control=showing
                )
                + HOME_LINK
            )
        else:
            body = (
                "<p>Between each pair of known balances from consecutive statements, the "
                "transactions the store counts are set against the statement's own movement. "
                "Where they differ, the transactions each source holds that the "
                "source comparison page could not match are used to say whether the "
                "same money is held twice, and whether the difference is undone "
                "by the next period.</p>"
                f"{showing}"
                f'<pre class="scroll" style="white-space:pre-wrap">'
                f"{self._named(text)}</pre>" + HOME_LINK
            )
        self._respond(
            200, render_page(page_name("/period-reconciliation"), body), no_store=not masked
        )

    def _balance_walk(self, *, masked: bool = True) -> None:
        """The walk, masked when fetched and unmasked only when posted for.

        A break names the balance the rows explain and the balance the bank stated,
        so the figures answer only a request somebody made on purpose, and the
        answer is marked not to be kept.
        """
        hook = self.bound_config.balance_walk_text
        if hook is None:
            self._respond(404, error_page("Not available", "<p>No report wired.</p>"))
            return
        try:
            text = hook(masked)
        except Exception as exc:
            self._respond(
                500, error_page("Report failed", f"<p>{html.escape(str(exc))}</p>")
            )
            return
        showing = (
            '<p class="muted">Showing the masked rendering: counts and artefact names only.</p>'
            '<form method="post" action="/balance-walk">'
            '<button class="button" type="submit" style="width:100%">'
            "Show values</button></form>" + values_sitting.show_everywhere_press()
            if masked
            else values_sitting.unless_sitting(
                '<p class="warn">Showing the real values: balances are visible.</p>'
                '<p><a class="button" href="/balance-walk">Back to the masked rendering</a></p>'
            )
        )
        body = (
            showing
            + "<p>TrueLayer reports the account's running balance on each "
            "transaction. Consecutive balances must differ by exactly the "
            "amounts in between - a break means money moved that no held "
            "transaction explains. This is the store checked against the "
            "bank's own arithmetic.</p>"
            f'<pre class="scroll" style="white-space:pre-wrap">'
            f"{self._named(text)}</pre>" + HOME_LINK
        )
        self._respond(200, render_page(page_name("/balance-walk"), body), no_store=not masked)

    def _statement_held(self) -> None:
        """Which of these digests is already held - asked before sending.

        The store keys artefacts by content, so a browser that can hash a
        file locally can ask whether sending it would tell us anything new.
        On a 0.27 Mbps uplink a directory of statements is minutes of
        upload, most of it re-sending documents already held.

        Answers about DIGESTS, never about accounts, amounts or names: the
        caller has to already know the exact hash of a document to learn
        anything, which is only true of somebody holding that document.
        """
        length = int(self.headers.get("Content-Length") or 0)
        if length > 1024 * 1024:
            # Refused without reading it, so the connection cannot be
            # reused - there would be a megabyte of unread request sitting
            # in front of the next one.
            self.close_connection = True
            self._respond_json(413, {"error": "too many digests"})
            return
        # Read BEFORE deciding anything, including whether this is wired at
        # all. A body left unread is still in the socket when the next
        # request arrives on the same connection, and the failure that
        # causes surfaces intermittently and somewhere else entirely.
        raw = self.rfile.read(length)
        hook = self.bound_config.statement_digests_held
        if hook is None:
            # Not wired is not "holds nothing". A browser told the latter
            # would upload everything, which is merely slow - but it would
            # have been told something false, and the page can say plainly
            # that the check is unavailable instead.
            self._respond_json(404, {"error": "not wired"})
            return
        try:
            asked = json.loads(raw.decode("utf-8"))
            digests = [str(digest) for digest in asked["digests"]]
        except Exception:
            self._respond_json(400, {"error": "expected {\"digests\": [...]}"})
            return
        # Checked at the door rather than trusted onward: these go straight
        # into a store lookup, and a hex digest is a shape that can be
        # verified completely.
        if any(
            len(digest) != 64 or not all(c in "0123456789abcdef" for c in digest)
            for digest in digests
        ):
            self._respond_json(400, {"error": "not a sha256 hex digest"})
            return
        held = hook(set(digests))
        self._respond_json(
            200,
            {
                # The denominator travels with the count, so a caller can
                # see every digest it asked about was considered.
                "asked": len(digests),
                "held": [digest for digest in digests if digest in held],
            },
        )

    def _respond_json(self, status: int, body: dict[str, object]) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _read_form(self) -> dict[str, list[str]]:
        length = int(self.headers.get("Content-Length") or 0)
        return parse_qs(self.rfile.read(length).decode("utf-8"))

    def _is_cross_site(self) -> bool:
        """Is this POST being driven by a page on somebody else's site?

        Origin is the header browsers attach to cross-site form
        submissions, so a value that disagrees with the Host we were
        asked on is a forgery attempt by definition. ABSENCE is treated
        as trustworthy on purpose: only a browser can be tricked into
        submitting somebody else's form, and a client that sends no
        Origin is not one - so the CLI and deliberate automation keep
        working, as a decision rather than an oversight.
        """
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return False
        host = (self.headers.get("Host") or "").strip().casefold()
        return urlparse(origin).netloc.casefold() != host

    def _discard_small_body(self, limit: int = 64 * 1024) -> None:
        """Read and drop a request body of at most `limit` bytes."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return
        if 0 < length <= limit:
            self.rfile.read(length)

    def do_POST(self) -> None:
        began = time.perf_counter()
        route = urlparse(self.path).path.rstrip("/") or "/"
        # An answer page is marked with the section its action belongs to, as a GET is.
        marked = current_route.set(route)
        replying = answering.set(True)
        in_sitting = self._enter_sitting("")
        try:
            self._dispatch_post()
        except Exception as exc:
            self._report_fault("POST", route, exc)
        finally:
            self._leave_sitting(in_sitting)
            answering.reset(replying)
            current_route.reset(marked)
            _report_slow_route("POST", route, time.perf_counter() - began)

    def _dispatch_post(self) -> None:
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"
        if self._is_cross_site():
            # Refused before the body is parsed. A small body is discarded
            # unread-as-a-form first, because closing a socket that still
            # holds unread bytes makes Windows reset the connection and the
            # refusal never reaches the browser: the test posting to every
            # route failed one run in three for exactly that. Bounded, so a
            # forged upload cannot make the server read what it will refuse.
            self._discard_small_body()
            self._respond(
                403,
                error_page(
                    "Refused",
                    "<p>This request came from a page on another site. "
                    "Actions that change anything are accepted only from "
                    "obdi's own pages.</p>",
                ),
            )
            return
        if route == "/values-shown":
            self._values_sitting_post(begin=True)
            return
        if route == "/values-hidden":
            self._values_sitting_post(begin=False)
            return
        if route == "/ledger":
            # A POST because showing values is a decision, not a link.
            self._ledger_post(self._read_form())
            return
        if route == "/balance-chart":
            # A POST because showing values is a decision, not a link.
            self._balance_chart_post(self._read_form())
            return
        if route == "/artefact":
            # A POST because showing values is a decision, not a link.
            self._artefact_payload_post(self._read_form())
            return
        if route == "/balance-walk":
            # A POST because showing balances is a decision, not a link.
            self._discard_small_body()
            self._balance_walk(masked=False)
            return
        if route == "/review":
            # A POST because showing payees is a decision, not a link.
            self._discard_small_body()
            self._review_page()
            return
        if route == "/position":
            # A POST because showing values is a decision, not a link.
            self._position_post(self._read_form())
            return
        if route == "/this-month":
            # A POST because showing values is a decision, not a link.
            self._this_month_post(self._read_form())
            return
        if route == "/account-ownership":
            self._ownership_post(self._read_form())
            return
        if route == "/owed":
            # A POST because showing values is a decision, not a link.
            self._owed_get(self._read_form(), unmasked=True)
            return
        if route == "/split":
            # A POST because showing values is a decision, not a link.
            self._split_get(self._read_form(), unmasked=True)
            return
        if route == "/label":
            # A POST because showing values is a decision, not a link.
            self._label_get(self._read_form(), unmasked=True)
            return
        if route == "/label-save":
            self._label_post(self._read_form())
            return
        if route == "/split-save":
            self._split_post("split", self._read_form())
            return
        if route == "/split-remove":
            self._split_post("join", self._read_form())
            return
        if route == "/receivable-declare":
            self._receivable_declare_post(self._read_form())
            return
        if route == "/receivable-close":
            self._receivable_close_post(self._read_form())
            return
        if route == "/ledger-anchor":
            self._anchor_save_post(self._read_form())
            return
        if route == "/ledger-anchor-remove":
            self._anchor_remove_post(self._read_form())
            return
        if route == "/ledger-balance-disregard":
            self._balance_disregard_post(self._read_form())
            return
        if route == "/ledger-balance-use-again":
            self._balance_use_again_post(self._read_form())
            return
        if route == "/ledger-window-default":
            self._window_default_post(self._read_form())
            return
        if route == "/ledger-typed":
            self._typed_save_post(self._read_form())
            return
        if route == "/ledger-typed-withdraw":
            self._typed_withdraw_post(self._read_form())
            return
        if route == "/protect":
            self._protect_post(self._read_form())
            return
        if route == "/protect-withdraw":
            self._protect_withdraw_post(self._read_form())
            return
        if route == "/protect-accept":
            self._protect_accept_post(self._read_form())
            return
        if route == "/bring-in":
            length = int(self.headers.get("Content-Length") or 0)
            self._bring_in_post(
                self.headers.get("Content-Type") or "",
                length,
                lambda: self.rfile.read(length),
            )
            return
        if route == "/gaps-mark":
            self._gaps_mark_post(self._read_form())
            return
        if route == "/gaps-mark-undo":
            self._gaps_mark_undo_post(self._read_form())
            return
        if route == "/gaps-scope":
            self._gaps_scope_post(self._read_form())
            return
        if route == "/statement-held":
            self._statement_held()
            return
        if route == "/statement-shape":
            self._statement_shape()
            return
        if route == "/declare-spaces":
            self._declare_spaces()
            return
        if route == "/declare-known":
            self._declare_known_post(self._read_form())
            return
        if route == "/set-parents":
            self._set_parents_post(self._read_form())
            return
        if route == "/balance-reconciliation":
            self._balance_reconciliation(masked=False)
            return
        if route == "/period-reconciliation":
            self._period_reconciliation(
                masked=False, ref=self._read_form().get("ref", [""])[0].strip()
            )
            return
        if route == "/review-report":
            self._review_report(masked=False)
            return
        if route == "/review-flags":
            # A POST because showing values is a decision, not a link.
            self._flags_post()
            return
        if route == "/recurring":
            self._recurring_post()
            return
        if route == "/goals":
            self._goals_post()
            return
        if route == "/goals-add":
            self._goals_press_post(ACT_ADD)
            return
        if route == "/goals-edit":
            self._goals_press_post(ACT_EDIT)
            return
        if route == "/goals-remove":
            self._goals_press_post(ACT_REMOVE)
            return
        if route == "/recurring-confirm":
            self._recurring_press_post(ACT_CONFIRM)
            return
        if route == "/recurring-price":
            self._recurring_press_post(ACT_PRICE)
            return
        if route == "/recurring-dismiss":
            self._recurring_press_post(ACT_DISMISS)
            return
        if route == "/recurring-restore":
            self._recurring_press_post(ACT_RESTORE)
            return
        if route == "/recurring-edit":
            self._recurring_press_post(COMMITMENT_EDIT)
            return
        if route == "/recurring-end":
            self._recurring_press_post(ACT_END)
            return
        if route == "/recurring-undo":
            self._recurring_press_post(COMMITMENT_UNDO)
            return
        if route == "/recurring-remove":
            self._recurring_press_post(COMMITMENT_REMOVE)
            return
        if route == "/entities":
            self._entities_show_post()
            return
        if route == "/entities-merge":
            self._entities_press_post(entity_actions.MERGE)
            return
        if route == "/entities-split":
            self._entities_press_post(entity_actions.SPLIT)
            return
        if route == "/entities-rename":
            self._entities_press_post(entity_actions.RENAME)
            return
        if route == "/entities-fold":
            self._entities_press_post(entity_actions.FOLD)
            return
        if route == "/entities-child":
            self._entities_press_post(entity_actions.CHILD)
            return
        if route == "/entities-new":
            self._entities_press_post(entity_actions.NEW)
            return
        if route == "/entities-external":
            self._entities_press_post(entity_actions.DECLARE_EXTERNAL)
            return
        if route == "/entities-held":
            self._entities_press_post(entity_actions.IDENTIFY_HELD)
            return
        if route == "/entities-not-external":
            self._entities_press_post(entity_actions.NOT_EXTERNAL)
            return
        if route == "/entities-rule-settings":
            self._entities_press_post(entity_actions.RULE_SETTINGS)
            return
        if route == "/entities-rule-tick":
            self._entities_press_post(entity_actions.RULE_TICK)
            return
        if route == "/entities-offer-again":
            self._entities_press_post(entity_actions.OFFER_AGAIN)
            return
        if route == "/entity":
            self._entity_show_post()
            return
        if route == "/entity-rule":
            self._entity_press_post(entity_actions.KEEP_RULE)
            return
        if route == "/entity-rule-remove":
            self._entity_press_post(entity_actions.DROP_RULE)
            return
        if route == "/entity-rename":
            self._entity_press_post(entity_actions.RENAME)
            return
        if route == "/entity-split":
            self._entity_press_post(entity_actions.SPLIT)
            return
        if route == "/entity-split-locations":
            self._entity_press_post(entity_actions.SPLIT_LOCATIONS)
            return
        if route == "/entity-parent":
            self._entity_press_post(entity_actions.PARENT)
            return
        if route == "/entity-link-keep":
            self._entity_press_post(entity_actions.KEEP_LINK)
            return
        if route == "/entity-link-refuse":
            self._entity_press_post(entity_actions.REFUSE_LINK)
            return
        if route == "/entity-rule-try":
            self._entity_trial_post()
            return
        if route == "/review-flags-two":
            self._flags_answer_post(self._read_form(), one=False)
            return
        if route == "/review-flags-one":
            self._flags_answer_post(self._read_form(), one=True)
            return
        if route == "/review-flags-undo":
            self._flags_undo_post(self._read_form())
            return
        if route == "/agreements":
            self._agreements_page(masked=False)
            return
        if route == "/review-apply":
            self._review_apply()
            return
        if route == "/review-defer":
            self._review_defer()
            return
        if route == "/statement-assign":
            self._statement_assign()
            return
        if route == "/statements-assign":
            self._statements_assign()
            return
        if route == "/statement-section-assign":
            self._statement_section_assign()
            return
        if route == "/statement-section-move":
            self._statement_section_move(self._read_form())
            return
        if route == "/statement-dry-run":
            self.statement_dry_run(self._read_form())
            return

        if route == "/save-account":
            self._save_account(self._read_form())
            return
        if route == "/add-account-identifier":
            self._identifier_press(self._read_form(), adding=True)
            return
        if route == "/remove-account-identifier":
            self._identifier_press(self._read_form(), adding=False)
            return
        if route == "/archive-account":
            self._archive_account(self._read_form())
            return
        if route == "/unarchive-account":
            self._unarchive_account(self._read_form())
            return
        if route == "/upload":
            self._upload()
            return
        if route == "/upload-preview":
            self._resume_upload(self._read_form())
            return
        if route == "/upload-confirm":
            self._upload_confirm(parse_qs(self.rfile.read(
                int(self.headers.get("Content-Length") or 0)
            ).decode("utf-8")))
            return
        if route == "/upload-result":
            self._upload_result(self._read_form())
            return
        if route == "/starling-probe":
            self._starling_probe(parse_qs(self.rfile.read(
                int(self.headers.get("Content-Length") or 0)
            ).decode("utf-8")))
            return
        if route == "/push-actual":
            self._push_actual()
            return
        if route == "/audit-actual":
            self._audit_actual()
            return
        if route == "/marker-actual":
            self._marker_actual()
            return
        if route == "/prune-actual":
            self._prune_actual(self._read_form())
            return
        if route == "/align-actual":
            self._align_actual(self._read_form())
            return
        if route == "/categories-actual":
            self._categories_actual(self._read_form())
            return
        if route == "/empty-actual":
            self._empty_actual(self._read_form())
            return
        if route == "/rename-connection":
            self._rename_connection(self._read_form())
            return
        if route == "/retire-connection":
            self._retire_connection(self._read_form(), retire=True)
            return
        if route == "/bring-back-connection":
            self._retire_connection(self._read_form(), retire=False)
            return
        if route == "/rebuild-derived":
            self._rebuild_derived(self._read_form())
            return
        if route == "/forget-actual-bindings":
            self._forget_actual(self._read_form())
            return
        if route == "/replay-artefact":
            self._replay_artefact(self._read_form())
            return
        if route == "/refile-artefact":
            self._refile_artefact(self._read_form())
            return
        if route == "/bind":
            self._bind(parse_qs(self.rfile.read(
                int(self.headers.get("Content-Length") or 0)
            ).decode("utf-8")))
            return
        if route == "/fetch-now":
            self._fetch_now(self._read_form())
            return
        if route not in ("/extend", "/extend-max"):
            self._respond(404, error_page("Not found", "<p>Nothing is served here.</p>"))
            return
        walk = route == "/extend-max"
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode("utf-8"))

        hook = self.bound_config.extend_max if walk else self.bound_config.extend_window
        if hook is None:
            self._respond(
                404,
                error_page(
                    "Not available", "<p>Extension is not wired.</p>", BACK_TO_CONNECTIONS
                ),
            )
            return

        connection = (form.get("connection", [""])[0] or "").strip()
        account = (form.get("account", [""])[0] or "").strip()
        try:
            days = int(form.get("days", ["0"])[0])
        except ValueError:
            days = 0
        if not connection or not account or (not walk and days <= 0):
            self._respond(
                400,
                error_page(
                    "Bad request",
                    "<p>Connection, account and days required.</p>",
                    BACK_TO_CONNECTIONS,
                ),
            )
            return

        psu_ip = self._requester_address()
        # The audit line: who pressed, from where, for what - to the container
        # log now, and the landed artefact carries the same declaration
        # permanently in layer 0.
        print(
            f"attended extend{'-max' if walk else ''}: connection={connection} "
            f"account={account} days={days if not walk else 'walk'} "
            f"requested_by={psu_ip or 'unknown'}",
            file=sys.stderr,
        )
        try:
            if walk:
                summary = hook(
                    connection=connection, provider_ref=account, psu_ip=psu_ip
                )
            else:
                summary = hook(
                    connection=connection, provider_ref=account, days=days, psu_ip=psu_ip
                )
        except Exception as exc:
            print(f"extend failed: {exc}", file=sys.stderr)
            # The buttons stay on the refusal page: probing is press, read,
            # press again - the five-minute window after authentication is
            # too short to spend round-tripping through the home page.
            self._respond(
                502,
                error_page(
                    "Could not extend",
                    refusal_html(exc)
                    + _extend_rows(
                        self.bound_config.extendables, only_ref=account, names=self._account_names
                    ),
                    BACK_TO_CONNECTIONS,
                ),
            )
            return
        # A walk returns a multi-line transcript; line breaks are meaning.
        rendered = html.escape(summary).replace(chr(10), "<br>")
        self._respond(
            200,
            render_page(
                "Window extended",
                f"<p>{rendered}</p>"
                + _extend_rows(
                    self.bound_config.extendables, only_ref=account, names=self._account_names
                )
                + BACK_TO_CONNECTIONS,
            ),
        )

    def _fetch_now(self, form: dict[str, list[str]]) -> None:
        """Start one connection's attended routine pull, or say why not.

        The address rule and the collision rule live in `attended_fetch`.
        A refusal is an answer, not a fault: the sentence is shown as written.
        """
        hook = self.bound_config.fetch_now
        if hook is None:
            self._respond(
                404,
                error_page(
                    "Not available", "<p>Fetching now is not wired.</p>", BACK_TO_CONNECTIONS
                ),
            )
            return
        connection = (form.get("connection", [""])[0] or "").strip()
        if not connection:
            self._respond(
                400,
                error_page("Bad request", "<p>A connection is required.</p>", BACK_TO_CONNECTIONS),
            )
            return
        psu_ip = self._requester_address()
        print(
            f"attended fetch-now: connection={connection} requested_by={psu_ip or 'unknown'}",
            file=sys.stderr,
        )
        try:
            started = hook(connection, psu_ip)
        except PressRefused as refused:
            self._respond(
                refused.status,
                error_page(
                    "Not started", f"<p>{html.escape(str(refused))}</p>", BACK_TO_CONNECTIONS
                ),
            )
            return
        self._respond(
            200,
            render_page("Fetch started", f"<p>{html.escape(started)}</p>" + BACK_TO_CONNECTIONS),
        )

    uploads: UploadSession = UploadSession()

    def _upload(self) -> None:
        """Receive a file, preview it, commit NOTHING yet."""
        # Refused before the body is read: an unwired door should not cost
        # a phone the upload of five megabytes it will not use.
        if self.bound_config.preview_upload is None:
            self._respond(
                404,
                error_page("Not available", "<p>Uploads are not wired.</p>", BACK_TO_IMPORT),
            )
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > 5 * 1024 * 1024:
            self._respond(
                413,
                error_page(
                    "Too large",
                    "<p>Bank exports are small; this is not one.</p>",
                    BACK_TO_IMPORT,
                ),
            )
            return
        try:
            payload, filename, fields = _parse_multipart(
                self.headers.get("Content-Type") or "", self.rfile.read(length)
            )
        except Exception as exc:
            self._respond(
                400, error_page(
                    "Could not read the file",
                    f"<p>{html.escape(str(exc))}</p>",
                    BACK_TO_IMPORT,
                )
            )
            return
        back = self._answer_back({BACK_FIELD: [fields.get(BACK_FIELD, "")]})
        # Destination FIRST: the preview verifies the file against what
        # this account already holds, which is impossible to do after the
        # fact - and it makes the confirm page a single honest button.
        typed = (fields.get("account_other") or "").strip()
        picked = (fields.get("account") or "").strip()
        if not (typed or picked):
            self._respond(
                400,
                error_page(
                    "Choose the destination first",
                    "<p>Pick the account this statement belongs to (or type a "
                    "canonical name) before uploading - the preview verifies "
                    "the file against what that account already holds.</p>",
                    BACK_TO_IMPORT,
                ),
            )
            return
        # The file has already crossed the wire, so the question about an
        # unrecognised destination hands back a token rather than the file:
        # refusing must not cost a phone on a slow uplink a second upload.
        account = self.chosen_account(
            typed=typed,
            picked=picked,
            confirmed=fields.get(NEW_ACCOUNT_FIELD, ""),
            action="/upload-preview",
            carry=lambda: {"token": self.uploads.stash(payload, filename), BACK_FIELD: back},
            proceed_label="Declare it and preview the import",
        )
        if account is None:
            return
        self._preview_import(payload, filename, account, back=back)

    def _resume_upload(self, form: dict[str, list[str]]) -> None:
        """Preview a file already held, once its destination is settled.

        The import door's second entrance: the destination question is
        answered here rather than at the door, because the answer arrives
        in a form and a form cannot carry a file back.
        """
        if self.bound_config.preview_upload is None:
            self._respond(
                404,
                error_page("Not available", "<p>Uploads are not wired.</p>", BACK_TO_IMPORT),
            )
            return
        token = (form.get("token", [""])[0] or "").strip()
        typed = (form.get("account_other", [""])[0] or "").strip()
        picked = (form.get("account", [""])[0] or "").strip()
        if not token or not (typed or picked):
            self._respond(
                400,
                error_page(
                    "Bad request",
                    "<p>A held file and an account are needed.</p>",
                    BACK_TO_IMPORT,
                ),
            )
            return
        try:
            if "show_values" in form:
                # Showing or hiding values previews the same file again, so the page it came
                # from can still be imported from: the press must not use up its token.
                payload, filename = self.uploads.peek(token)
            else:
                payload, filename, _ = self.uploads.claim(token)
        except KeyError:
            self._respond(
                410,
                error_page(
                    "Upload expired",
                    "<p>No file is held for this press: it was held for more than "
                    f"{int(UploadSession.LIFETIME.total_seconds() // 60)} minutes, or this "
                    "server has restarted. Upload the file again.</p>",
                    BACK_TO_IMPORT,
                ),
                no_store=True,
            )
            return
        back = self._answer_back(form)
        account = self.chosen_account(
            typed=typed,
            picked=picked,
            confirmed=(form.get(NEW_ACCOUNT_FIELD, [""])[0] or ""),
            action="/upload-preview",
            # Claiming consumed the stash, so asking again re-stashes: the
            # file survives however many times the destination is queried.
            carry=lambda: {"token": self.uploads.stash(payload, filename), BACK_FIELD: back},
            proceed_label="Declare it and preview the import",
        )
        if account is None:
            return
        self._preview_import(
            payload, filename, account, show_values=form.get("show_values") == ["yes"], back=back
        )

    def _answer_back(self, form: dict[str, list[str]]) -> str:
        """Where an upload's answers lead back to: Bring in where the file came from there (the
        press carries it from step to step, and the first press shows it by its Referer), and
        the import page otherwise. Only these two are ever chosen, whatever a request says."""
        said = (form.get(BACK_FIELD, [""])[0] or "").strip()
        came = said or referring_page(self._referer(), "/import")
        return "/bring-in" if came == "/bring-in" else "/import"

    def _preview_import(
        self,
        payload: bytes,
        filename: str,
        account: str,
        *,
        show_values: bool = False,
        back: str = "/import",
    ) -> None:
        """Parse without landing, and offer the single confirm button.

        The sample rows and the comparison with other sources are masked unless the person has
        pressed "Show values", and the page is never cached either way: it answers a POST, so
        Back returns to it, and a preview that showed an amount and a payee to anyone pressing
        Back was the reviewer's finding.
        """
        hook = self.bound_config.preview_upload
        if hook is None:
            self._respond(
                404,
                error_page("Not available", "<p>Uploads are not wired.</p>", BACK_TO_IMPORT),
            )
            return
        try:
            preview = hook(payload, filename, account)
        except Exception as exc:
            self._respond(
                400,
                error_page(
                    "Could not read the file",
                    f"<p>{html.escape(str(exc))}</p>",
                    BACK_TO_IMPORT,
                ),
                no_store=True,
            )
            return
        doubt_messages = []
        for key in ("destination_doubt", "lifecycle_doubt"):
            raw_doubt = preview.get(key)
            if isinstance(raw_doubt, dict) and raw_doubt.get("message"):
                doubt_messages.append(str(raw_doubt.get("message")))
        doubt_message = " ALSO: ".join(doubt_messages)
        token = self.uploads.stash(payload, filename, doubted=bool(doubt_message))
        raw_sample = preview.get("sample")
        def shown(value: object) -> str:
            text = str(value)
            return text if show_values else mask_text(text)

        sample_rows = "".join(
            f'<tr><td>{html.escape(str(r.get("date")))}</td>'
            f'<td style="text-align:right">{html.escape(shown(r.get("amount")))}</td>'
            f'<td>{html.escape(shown(r.get("description")))}</td></tr>'
            for r in (raw_sample if isinstance(raw_sample, list) else [])
            if isinstance(r, dict)
        )
        warning = (
            '<p class="warn">Every date in this file falls on the 12th or '
            "earlier, so nothing rules out the opposite day/month reading. "
            "Cross-check against another source after importing.</p>"
            if preview.get("date_ambiguous")
            else ""
        )
        raw_verdicts = preview.get("verdicts")
        verdict_rows = ""
        for v in raw_verdicts if isinstance(raw_verdicts, list) else []:
            if not isinstance(v, dict):
                continue
            ok = v.get("ok")
            mark, style = (
                ("PASS", "") if ok is True
                else ("FAIL", ' class="warn"') if ok is False
                else ("n/a", ' class="muted"')
            )
            verdict_rows += (
                f"<tr{style}><td>{html.escape(str(v.get('name')))}</td>"
                f"<td>{mark}</td>"
                f"<td>{html.escape(str(v.get('detail')))}</td></tr>"
            )
        verdicts_html = (
            "<h2>Should this parse be believed?</h2>"
            '<div class="scroll"><table><tr><th>check</th><th></th>'
            f"<th>evidence</th></tr>{verdict_rows}</table></div>"
            if verdict_rows
            else ""
        )
        raw_agreements = preview.get("agreement_preview")
        agreement_html = ""
        rendered_agreements = _agreements_html(raw_agreements, masked=not show_values)
        if rendered_agreements:
            agreement_html = (
                f"<h2>Against what {html.escape(account)} already holds</h2>"
                + rendered_agreements
            )
        values_form = (
            '<form method="post" action="/upload-preview">'
            f'<input type="hidden" name="token" value="{token}">'
            f'<input type="hidden" name="account" value="{html.escape(account)}">'
            f'<input type="hidden" name="show_values" value="{"no" if show_values else "yes"}">'
            + _back_field(back)
            + submit_button("Hide values" if show_values else "Show values", secondary=True)
            + "</form>"
        )
        body = (
            f"<p><strong>{html.escape(filename)}</strong> parsed as "
            f"{html.escape(str(preview.get('parser')))} "
            f"(dates {html.escape(str(preview.get('date_format')))}): "
            f"{plural(int(str(preview.get('rows') or 0)), 'transaction')}, "
            f"{preview.get('earliest')} .. {preview.get('latest')}</p>"
            + (
                (
                    f'<p class="warn">{html.escape(str(preview.get("claimed_window")))}</p>'
                    if "OUTSIDE" in str(preview.get("claimed_window"))
                    else f'<p class="muted">{html.escape(str(preview.get("claimed_window")))}</p>'
                )
                if preview.get("claimed_window")
                else ""
            )
            + warning
            + verdicts_html
            + agreement_html
            + '<div class="scroll"><table><tr><th>date</th><th>amount</th>'
            f"<th>description</th></tr>{sample_rows}</table></div>"
            + (
                # The wrong-destination guard, prevention half of the misfile
                # that put three statement chunks in a Space: the doubt rides
                # the stash, so the override below is enforced server-side at
                # confirm - a checkbox the browser merely requires is
                # decoration on a phone at 22:51.
                '<h2 class="bad">Wrong destination?</h2>'
                f'<p class="warn">{html.escape(doubt_message)}</p>'
                if doubt_message
                else ""
            )
            + values_form
            + f"<p>Nothing has been stored yet. Confirm to import into "
            f"<strong>{html.escape(account)}</strong>.</p>"
            '<form method="post" action="/upload-confirm">'
            f'<input type="hidden" name="token" value="{token}">'
            f'<input type="hidden" name="account" value="{html.escape(account)}">'
            + _back_field(back)
            + (
                '<label class="tick">'
                '<input type="checkbox" name="override" value="yes" required> '
                "Import here anyway - I have checked the destination</label>"
                if doubt_message
                else ""
            )
            + '<p><button class="button" type="submit" '
            'style="border:0;width:100%;font-size:inherit;cursor:pointer">'
            f"Import into {html.escape(account)}</button></p></form>" + _onward(back)
        )
        self._respond(200, render_page("Preview import", body), no_store=True)

    def _upload_gone_page(self, token: str, account: str) -> bytes:
        """The answer to Import pressed for a token nothing holds, saying whether it landed.

        Two causes look alike from the page: the import went through the first time (this is a
        reload or a second press), or the file was never held (expired, or the server
        restarted). The first is recorded when the import lands, so it is said plainly; the
        second cannot be told from an import this process never saw, so the page says what it
        does not know and offers the account's ledger to look in.
        """
        landed = self.uploads.landed(token)
        if landed is not None:
            filename, landed_account, when = landed
            return render_page(
                "Already imported",
                self.answer_link(landed_account)
                + f"<p><strong>{html.escape(filename)}</strong> was imported into "
                f"<strong>{html.escape(self.answer_name(landed_account))}</strong> at "
                f"{instant_text(when)}. This press did nothing more: "
                "nothing was imported twice.</p>" + BACK_TO_IMPORT,
            )
        return render_page(
            "Upload expired",
            self.answer_link(account)
            + "<p>No file is held for this press. It was either held for more than "
            f"{int(UploadSession.LIFETIME.total_seconds() // 60)} minutes, or this server has "
            "restarted since it was uploaded. If you pressed Import earlier, that press may "
            "have landed and this page cannot tell: look in the account's ledger above. "
            "Otherwise upload the file again.</p>" + BACK_TO_IMPORT,
        )

    def _upload_confirm(self, form: dict[str, list[str]]) -> None:
        hook = self.bound_config.confirm_upload
        if hook is None:
            self._respond(
                404,
                error_page("Not available", "<p>Uploads are not wired.</p>", BACK_TO_IMPORT),
            )
            return
        token = (form.get("token", [""])[0] or "").strip()
        account = (
            (form.get("account_other", [""])[0] or "").strip()
            or (form.get("account", [""])[0] or "").strip()
        )
        if not token or not account:
            self._respond(
                400,
                error_page(
                    "Bad request", "<p>Token and account required.</p>", BACK_TO_IMPORT
                ),
            )
            return
        back = self._answer_back(form)
        try:
            payload, filename, doubted = self.uploads.claim(token)
        except KeyError:
            self._respond(410, self._upload_gone_page(token, account))
            return
        if doubted and form.get("override") != ["yes"]:
            # The claim consumed the stash, so hand back a fresh token with
            # the override stated plainly - refusal must not cost the person
            # their upload.
            fresh = self.uploads.stash(payload, filename, doubted=True)
            self._respond(
                409,
                render_page(
                    "Destination doubted",
                    "<p>The preview doubted this destination: most of this "
                    "file's transactions match transactions another source filed under a "
                    "DIFFERENT account. Import only if you have checked "
                    "the destination is right.</p>"
                    '<form method="post" action="/upload-confirm">'
                    f'<input type="hidden" name="token" value="{fresh}">'
                    f'<input type="hidden" name="account" value="{html.escape(account)}">'
                    + _back_field(back)
                    + '<label class="tick">'
                    '<input type="checkbox" name="override" value="yes" required> '
                    "Import here anyway - I have checked the destination</label>"
                    '<p><button class="button" type="submit" '
                    'style="border:0;width:100%;font-size:inherit;cursor:pointer">'
                    f"Import into {html.escape(account)}</button></p></form>"
                    + _onward(back),
                ),
            )
            return
        before = self.answer_standing(account)
        standings_before = self.answer_standings() if back == "/bring-in" else {}
        try:
            summary = hook(payload, filename, account)
        except Exception as exc:
            self._respond(
                500,
                error_page(
                    "Import failed", f"<p>{html.escape(str(exc))}</p>", BACK_TO_IMPORT
                ),
            )
            return
        self.uploads.mark_landed(token, filename, account)
        print(f"web import: {filename} -> {account}", file=sys.stderr)
        # An import reached from Bring in says what it settled in Bring in's words, as a
        # statement given its account there does.
        verification = (
            self.answer_settled_words(account, standings_before)
            if back == "/bring-in"
            else self.answer_sentence(account, before)
        )
        result_token = self.uploads.keep_result(
            {
                "summary": summary,
                "account": account,
                "verification": verification,
                BACK_FIELD: back,
            }
        )
        self._respond(
            200,
            self._import_result_page(
                summary, account, verification, result_token, show_values=False, back=back
            ),
            no_store=True,
        )

    def _import_result_page(
        self,
        summary: str | dict[str, object],
        account: str,
        verification: str,
        result_token: str,
        *,
        show_values: bool,
        back: str = "/import",
    ) -> bytes:
        """What an import did, with the comparison against other sources masked by default.

        The comparison names rows and amounts, which a person who has just uploaded a file did
        not ask to be shown a second time; "Show values" asks, and "Hide values" undoes it.
        """
        if isinstance(summary, dict):
            summary_html = (
                f"<p>{html.escape(str(summary.get('summary')))}</p>"
                + _agreements_html(summary.get("agreements"), masked=not show_values)
            )
        else:
            summary_html = "".join(
                f"<p>{html.escape(line)}</p>" for line in summary.splitlines()
            )
        values_form = (
            '<form method="post" action="/upload-result">'
            f'<input type="hidden" name="result" value="{result_token}">'
            f'<input type="hidden" name="show_values" value="{"no" if show_values else "yes"}">'
            + submit_button("Hide values" if show_values else "Show values", secondary=True)
            + "</form>"
        )
        # A statement-chunk session imports many files into ONE account;
        # sending the person back to the homepage to re-scroll and re-pick
        # the same destination each time taxes exactly the workflow the
        # door exists for. The destination is already known - only the
        # file is new - and the pre-filled form still routes through the
        # same preview, so destination-first verification is preserved.
        another = (
            f"<h2>Import another into {html.escape(account)}</h2>"
            '<form action="/upload" method="post" enctype="multipart/form-data">'
            f'<input type="hidden" name="account" value="{html.escape(account)}">'
            + _back_field(back)
            + '<p><input type="file" name="statement" aria-label="Statement file" required></p>'
            '<p><button class="button" type="submit" '
            'style="border:0;width:100%;font-size:inherit;cursor:pointer">'
            "Preview import</button></p></form>"
        )
        return render_page(
            "Imported",
            self.answer_link(account)
            + summary_html
            + (f"<p>{html.escape(verification)}</p>" if verification else "")
            + values_form
            + another
            + _onward(back),
        )

    def _upload_result(self, form: dict[str, list[str]]) -> None:
        """Show or hide the values on an import's answer, from the answer held for it."""
        token = (form.get("result", [""])[0] or "").strip()
        held = self.uploads.result(token)
        if held is None:
            self._respond(
                410,
                error_page(
                    "Result expired",
                    "<p>This import's answer is no longer held, so its values cannot be "
                    "shown again. The import itself is recorded: look in the account's "
                    "ledger.</p>",
                    BACK_TO_IMPORT,
                ),
                no_store=True,
            )
            return
        summary = held["summary"]
        self._respond(
            200,
            self._import_result_page(
                summary if isinstance(summary, (str, dict)) else "",
                str(held["account"]),
                str(held["verification"]),
                token,
                show_values=form.get("show_values") == ["yes"],
                back="/bring-in" if held.get(BACK_FIELD) == "/bring-in" else "/import",
            ),
            no_store=True,
        )

    def _starling_probe(self, params: dict[str, list[str]]) -> None:
        """Run the changesSince experiment and say what one response proves."""
        probe = self.bound_config.starling_probe
        if probe is None:
            self._respond(
                503,
                error_page(
                    "Probe unavailable",
                    "<p>The web process has no Starling token configured.</p>",
                    BACK_TO_ADMIN,
                ),
            )
            return
        cutoff = (params.get("cutoff") or [""])[0].strip()
        if not cutoff:
            self._respond(
                400,
                error_page(
                    "Missing cutoff", "<p>Choose or enter a cutoff.</p>", BACK_TO_ADMIN
                ),
            )
            return
        try:
            report = probe(cutoff)
        except ValueError as exc:
            self._respond(
                400,
                error_page(
                    "Bad cutoff", f"<p>{html.escape(str(exc))}</p>", BACK_TO_ADMIN
                ),
            )
            return
        except Exception as exc:
            self._respond(
                502,
                error_page(
                    "Probe failed", f"<p>{html.escape(str(exc))}</p>", BACK_TO_ADMIN
                ),
            )
            return
        print(f"starling probe via page: cutoff={cutoff}", file=sys.stderr)
        self._respond(200, render_page("changesSince probe", _probe_result_html(report)))

    def _push_actual(self) -> None:
        hook = self.bound_config.push_actual
        if hook is None:
            self._respond(
                404,
                error_page("Not available", "<p>Push is not wired.</p>", BACK_TO_ACTUAL),
            )
            return
        try:
            summary = hook()
        except Exception as exc:
            self._respond(
                500,
                error_page(
                    "Could not queue", f"<p>{html.escape(str(exc))}</p>", BACK_TO_ACTUAL
                ),
            )
            return
        print(f"actual push queued via page: {summary}", file=sys.stderr)
        self._queue_answer(
            summary,
            "Push queued",
            "<p>The applier container picks requests up within its poll "
            "interval; results appear on the Actual sync page.</p>",
        )

    def _queue_answer(self, summary: str, title: str, applier_note: str) -> None:
        """The answer to a press that asks for a request to be queued.

        What happened leads, in the title and in the first sentence. The note about the applier
        picking requests up is only true of a request that was written, so a press that queued
        nothing never carries it (it said "Push queued" over "nothing queued", with the applier
        sentence beneath).
        """
        if isinstance(summary, NothingQueued):
            self._respond(
                200,
                render_page(
                    "Nothing queued",
                    "".join(f"<p>{html.escape(line)}</p>" for line in summary.splitlines())
                    + BACK_TO_ACTUAL,
                ),
            )
            return
        self._respond(
            200,
            render_page(title, f"<p>{html.escape(summary)}</p>" + applier_note + BACK_TO_ACTUAL),
        )

    def _audit_actual(self) -> None:
        hook = self.bound_config.audit_actual
        if hook is None:
            self._respond(
                404,
                error_page("Not available", "<p>Audit is not wired.</p>", BACK_TO_ACTUAL),
            )
            return
        try:
            summary = hook()
        except Exception as exc:
            self._respond(
                500,
                error_page(
                    "Could not queue", f"<p>{html.escape(str(exc))}</p>", BACK_TO_ACTUAL
                ),
            )
            return
        print(f"actual audit queued via page: {summary}", file=sys.stderr)
        self._queue_answer(
            summary,
            "Audit queued",
            "<p>Read-only: the applier reads each bound account back "
            "from Actual and reports differences on the Actual sync "
            "page - nothing is changed on either side.</p>",
        )

    def _categories_actual(self, form: dict[str, list[str]]) -> None:
        hook = self.bound_config.categories_actual
        if hook is None:
            self._respond(
                404, error_page("Not available", "<p>Not wired.</p>", BACK_TO_ACTUAL)
            )
            return
        ceiling: int | None = None
        if form.get(web_actual_categories.STEP) == [web_actual_categories.SEND]:
            # The number is read from the newest count as it is now, never from the form.
            results: list[dict[str, object]] = []
            status_hook = self.bound_config.actual_status
            if status_hook is not None:
                with contextlib.suppress(Exception):
                    results = status_hook()
            ceiling = web_actual_categories.confirmable(results)
            if form.get("confirm") != ["yes"] or not ceiling:
                self._respond(
                    400,
                    error_page(
                        "Nothing was queued",
                        "<p>Count what would change first, then tick the box beside that "
                        "count.</p>",
                        BACK_TO_ACTUAL,
                    ),
                )
                return
        elif form.get(web_actual_categories.STEP) != [web_actual_categories.COUNT]:
            self._respond(
                400,
                error_page(
                    "Nothing was queued", "<p>The press was not understood.</p>", BACK_TO_ACTUAL
                ),
            )
            return
        try:
            summary = hook(ceiling)
        except Exception as exc:
            self._respond(
                500,
                error_page(
                    "Could not queue", f"<p>{html.escape(str(exc))}</p>", BACK_TO_ACTUAL
                ),
            )
            return
        print(f"actual categories queued via page: {summary}", file=sys.stderr)
        self._queue_answer(
            summary,
            "Count queued" if ceiling is None else "Categories queued",
            "<p>The result appears on the Actual sync page.</p>",
        )

    def _marker_actual(self) -> None:
        hook = self.bound_config.marker_actual
        if hook is None:
            self._respond(
                404,
                error_page("Not available", "<p>The marker is not wired.</p>", BACK_TO_ACTUAL),
            )
            return
        try:
            summary = hook()
        except Exception as exc:
            self._respond(
                500,
                error_page(
                    "Could not queue", f"<p>{html.escape(str(exc))}</p>", BACK_TO_ACTUAL
                ),
            )
            return
        print(f"actual marker queued via page: {summary}", file=sys.stderr)
        self._queue_answer(
            summary,
            "Marker queued",
            "<p>The applier renames the sync marker account in Actual to "
            "the time it writes it; nothing else in the budget changes "
            "and it reads nothing from the store. The result appears on "
            "the Actual sync page.</p>",
        )

    def _rename_connection(self, form: dict[str, list[str]]) -> None:
        hook = self.bound_config.rename_connection
        if hook is None:
            self._respond(
                404, error_page("Not available", "<p>Not wired.</p>", BACK_TO_CONNECTIONS)
            )
            return
        old_name = (form.get("old_name", [""])[0] or "").strip()
        new_name = (form.get("new_name", [""])[0] or "").strip()
        if not old_name or not new_name:
            self._respond(
                400,
                error_page(
                    "Name required", "<p>Both names are needed.</p>", BACK_TO_CONNECTIONS
                ),
            )
            return
        try:
            summary = hook(old_name, new_name)
        except Exception as exc:
            self._respond(
                400,
                error_page(
                    "Could not rename",
                    f"<p>{html.escape(str(exc))}</p>",
                    BACK_TO_CONNECTIONS,
                ),
            )
            return
        self._respond(
            200,
            render_page(
                "Connection renamed",
                f"<p>{html.escape(summary)}</p>"
                "<p>The bank was not contacted: a name is obdi's label for a "
                "connection, so renaming moves the label and leaves every "
                "payload, digest and account reference exactly as landed.</p>"
                + BACK_TO_CONNECTIONS,
            ),
        )

    def _retire_connection(self, form: dict[str, list[str]], *, retire: bool) -> None:
        """Retire a bank or bring it back, then show Connections, which says the result."""
        name = (form.get("name", [""])[0] or "").strip()
        note = (form.get("note", [""])[0] or "").strip()
        store = self.bound_config.connection_store
        try:
            if not name:
                raise KeyError("no connection was named")
            if retire:
                store.retire(name, on=datetime.now(UTC).date(), note=note)
            else:
                store.bring_back(name)
        except (KeyError, OSError, ValueError) as exc:
            said = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
            self._respond(
                400,
                error_page(
                    "Could not retire" if retire else "Could not bring back",
                    f"<p>{html.escape(str(said))}</p>",
                    BACK_TO_CONNECTIONS,
                ),
            )
            return
        self._redirect("/connections")

    def _prune_actual(self, form: dict[str, list[str]]) -> None:
        hook = self.bound_config.prune_actual
        if hook is None:
            self._respond(
                404, error_page("Not available", "<p>Not wired.</p>", BACK_TO_ACTUAL)
            )
            return
        # The counts are read from the newest audit again here: what the page
        # showed is the browser's claim, and a removal is judged against the
        # record.
        counts = None
        status_hook = self.bound_config.actual_status
        if status_hook is not None:
            with contextlib.suppress(Exception):
                counts = counts_from_audit(_newest_of_kind(status_hook(), "audit"))
        try:
            clear_empty, confirmed = check_prune_post(form, counts)
        except PruneRefused as refused:
            self._respond(
                400, error_page(refused.title, refused.message_html, BACK_TO_ACTUAL)
            )
            return
        counted: dict[str, dict[str, int]] = {}
        if clear_empty:
            counted["clear_empty"] = clear_empty
        if confirmed:
            counted["confirmed"] = confirmed
        try:
            summary = hook(**counted)
        except Exception as exc:
            self._respond(
                500,
                error_page(
                    "Could not queue", f"<p>{html.escape(str(exc))}</p>", BACK_TO_ACTUAL
                ),
            )
            return
        self._respond(
            200,
            render_page(
                "Prune queued",
                f"<p>{html.escape(summary)}</p>"
                "<p>Only transactions whose imported id has obdi's own shape are "
                "ever considered - transactions without an imported id, and those "
                "imported by Actual itself (file imports, bank sync), are "
                "never touched. An account with an empty expected set is "
                "skipped rather than pruned blind, unless it was cleared from "
                "its own form. A removal larger than the count you were shown "
                "is refused. Results appear on the Actual sync page.</p>"
                + BACK_TO_ACTUAL,
            ),
        )

    def _align_actual(self, form: dict[str, list[str]]) -> None:
        hook = self.bound_config.align_actual
        if hook is None:
            self._respond(
                404, error_page("Not available", "<p>Not wired.</p>", BACK_TO_ACTUAL)
            )
            return
        if form.get("confirm") != ["yes"]:
            self._respond(
                400,
                error_page(
                    "Not confirmed",
                    "<p>Bringing Actual into line can delete transactions from it (only ones "
                    "carrying obdi's imported ids that obdi can explain). Tick the "
                    "confirmation box.</p>",
                    BACK_TO_ACTUAL,
                ),
            )
            return
        # What it may remove is judged here from the newest audit as it is now,
        # whatever the browser says the page showed: no field of the form is read
        # beyond the tick.
        audit = None
        status_hook = self.bound_config.actual_status
        if status_hook is not None:
            with contextlib.suppress(Exception):
                audit = _newest_of_kind(status_hook(), "audit")
        if audit is None or not audit.get("ok"):
            self._respond(
                400,
                error_page(
                    "Run an audit first",
                    f"<p>{RUN_AN_AUDIT_FIRST} Nothing was queued.</p>",
                    BACK_TO_ACTUAL,
                ),
            )
            return
        if not _audit_has_differences(audit):
            self._respond(
                400,
                error_page(
                    "Nothing to bring into line",
                    "<p>The newest audit found no differences, so nothing was queued.</p>",
                    BACK_TO_ACTUAL,
                ),
            )
            return
        plan = align_plan(counts_from_audit(audit) or [])
        try:
            summary = hook(scope=plan.scope, confirmed=plan.confirmed)
        except ValueError as refusal:
            # The hook's own refusals are sentences meant for the page; nothing was
            # queued. A duplicate-id refusal carries a form without the content key.
            self._respond(
                409,
                error_page(
                    "Not queued",
                    f"<p>{html.escape(str(getattr(refusal, 'public', refusal)))}"
                    " Nothing was queued.</p>",
                    BACK_TO_ACTUAL,
                ),
            )
            return
        except Exception as exc:
            self._respond(
                500,
                error_page(
                    "Could not queue", f"<p>{html.escape(str(exc))}</p>", BACK_TO_ACTUAL
                ),
            )
            return
        print(f"actual align queued via page: {summary}", file=sys.stderr)
        self._respond(
            200,
            render_page(
                "Align queued",
                f"<p>{html.escape(summary)}</p>"
                "<p>The applier runs the whole sequence as one job and stops at the first "
                "step that fails. Its result appears on the Actual sync page, with each "
                "step beside it, and says at which step it stopped if it did. A job "
                "that is interrupted writes no result, which the page shows as a "
                "failed request and not as a finished one.</p>" + BACK_TO_ACTUAL,
            ),
        )

    def _empty_actual(self, form: dict[str, list[str]]) -> None:
        hook = self.bound_config.empty_actual
        if hook is None:
            self._respond(
                404, error_page("Not available", "<p>Not wired.</p>", BACK_TO_ACTUAL)
            )
            return
        # Judged against the newest audit as it is now, never against what the
        # browser says the page showed.
        plan: EmptyPlan | None = None
        why_not: str | None = None
        status_hook = self.bound_config.actual_status
        if status_hook is not None:
            with contextlib.suppress(Exception):
                plan, why_not = _empty_plan(status_hook())
        try:
            shown = check_empty_post(form, plan, why_not)
        except PruneRefused as refused:
            self._respond(
                400, error_page(refused.title, refused.message_html, BACK_TO_ACTUAL)
            )
            return
        try:
            summary = hook(shown)
        except ValueError as refusal:
            # The hook's own refusals (a rebuild in flight, another job in the
            # queue) are sentences meant for the page; nothing was queued.
            self._respond(
                409,
                error_page(
                    "Not queued", f"<p>{html.escape(str(refusal))}</p>", BACK_TO_ACTUAL
                ),
            )
            return
        except Exception as exc:
            self._respond(
                500,
                error_page(
                    "Could not queue", f"<p>{html.escape(str(exc))}</p>", BACK_TO_ACTUAL
                ),
            )
            return
        self._respond(
            200,
            render_page(
                "Empty queued",
                f"<p>{html.escape(summary)}</p>"
                "<p>The applier re-counts the budget first and refuses, changing "
                "nothing, if Actual holds more than you were shown. When the "
                "result appears on the Actual sync page, obdi has forgotten its "
                "links to Actual accounts; press &quot;Push to Actual now&quot; "
                "to rebuild the budget from nothing. Nothing is pushed "
                "automatically.</p>" + BACK_TO_ACTUAL,
            ),
        )

    def _rebuild_derived(self, form: dict[str, list[str]]) -> None:
        hook = self.bound_config.rebuild_derived
        if hook is None:
            self._respond(
                404,
                error_page("Not available", "<p>Rebuild is not wired.</p>", BACK_TO_ADMIN),
            )
            return
        if form.get("confirm") != ["yes"]:
            self._respond(
                400,
                error_page(
                    "Not confirmed",
                    "<p>Rebuilding wipes the derived transaction layer. Tick "
                    "the confirmation box to proceed.</p>",
                    BACK_TO_ADMIN,
                ),
            )
            return
        try:
            summary = hook()
        except Exception as exc:
            message = str(exc)
            if "database is locked" in message:
                message = (
                    "the store is busy (a scheduled pull is writing) - "
                    "try again in a moment"
                )
            self._respond(
                500,
                error_page("Rebuild failed", f"<p>{html.escape(message)}</p>", BACK_TO_ADMIN),
            )
            return
        print(f"rebuild via page: {summary}", file=sys.stderr)
        self._respond(
            200,
            render_page(
                "Rebuild",
                f"<p>{html.escape(summary)}</p>"
                "<p>Raw artefacts are untouched; every derived transaction is "
                "replayed through the current account map and rules.</p>" + BACK_TO_ADMIN,
            ),
        )

    def _forget_actual(self, form: dict[str, list[str]]) -> None:
        hook = self.bound_config.forget_actual
        if hook is None:
            self._respond(
                404, error_page("Not available", "<p>Not wired.</p>", BACK_TO_ADMIN)
            )
            return
        if form.get("confirm") != ["yes"]:
            self._respond(
                400,
                error_page(
                    "Not confirmed",
                    "<p>Tick the confirmation box to drop the Actual account "
                    "links.</p>",
                    BACK_TO_ADMIN,
                ),
            )
            return
        try:
            count = hook()
        except Exception as exc:
            self._respond(
                500,
                error_page(
                    "Could not forget", f"<p>{html.escape(str(exc))}</p>", BACK_TO_ADMIN
                ),
            )
            return
        self._respond(
            200,
            render_page(
                "Actual links forgotten",
                f"<p>Dropped {plural(count, 'link')}. The account names are kept; "
                "the next push will re-provision by name - existing "
                "same-named accounts in Actual are reused, and imports "
                "dedupe by imported id.</p>" + BACK_TO_ADMIN,
            ),
        )

    def _bind(self, form: dict[str, list[str]]) -> None:
        """Name an account from the page: the map entry plus label moves.

        Mutating, so POST only. The result page is just the confirmation -
        repeating the extend section here made a naming action look like a
        fetching context, and the home page is one tap away.
        """
        # Bind forms sit on three pages (coverage, Actual, extend history), so
        # the way back is the page the press came from, and coverage when the
        # browser did not say.
        back = way_back(referring_page(self._referer(), "/coverage"))
        hook = self.bound_config.bind_account
        if hook is None:
            self._respond(
                404, error_page("Not available", "<p>Binding is not wired.</p>", back)
            )
            return
        account = (form.get("account", [""])[0] or "").strip()
        canonical = (form.get("canonical", [""])[0] or "").strip()
        if not account or not canonical:
            self._respond(
                400,
                error_page("Bad request", "<p>Account and name required.</p>", back),
            )
            return
        try:
            summary = hook(account, canonical)
        except Exception as exc:
            self._respond(
                400,
                error_page("Could not bind", f"<p>{html.escape(str(exc))}</p>", back),
            )
            return
        print(f"bound via page: {account} -> {canonical}", file=sys.stderr)
        self._respond(
            200,
            render_page(
                "Account bound",
                self.answer_link(canonical) + f"<p>{html.escape(summary)}</p>" + back,
            ),
        )

    def _referer(self) -> str | None:
        """The page the request was made from, as the browser reported it."""
        return self.headers.get("Referer")

    def _requester_address(self) -> str | None:
        """The pressing device's address: forwarded first, never loopback."""
        forwarded = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        peer = self.client_address[0]
        return forwarded or (peer if not peer.startswith("127.") else None)

    def _callback(self, params: dict[str, list[str]]) -> None:
        release = self.bound_config.auth_lease_release
        if release is not None:
            with contextlib.suppress(Exception):
                release()
        error = params.get("error", [""])[0]
        if error:
            described = params.get("error_description", [""])[0]
            # The name is only knowable through the state we minted, and a
            # failed journey may not carry it back - peek without consuming,
            # so a retry with the same state still works.
            name = ""
            with contextlib.suppress(Exception):
                name = self.bound_session.peek(params.get("state", [""])[0])
            recorder = self.bound_config.record_auth_failure
            if recorder is not None:
                with contextlib.suppress(Exception):
                    recorder(name, error, described)
            self._respond(
                400,
                error_page(
                    "Authorisation failed",
                    _auth_failure_body(name, error, described),
                    back="",
                ),
            )
            return

        code = params.get("code", [""])[0]
        state = params.get("state", [""])[0]
        if not code:
            self._respond(
                400,
                error_page(
                    "No code returned",
                    "<p>The provider sent no authorisation code back.</p>",
                ),
            )
            return

        try:
            name = self.bound_session.claim(state)
        except KeyError as exc:
            # Refusing here is the point of the state parameter: without it a
            # code could be redeemed into a connection nobody chose.
            self._respond(
                400,
                error_page("Could not verify this request", f"<p>{html.escape(str(exc))}</p>"),
            )
            return

        try:
            tokens = exchange_code(
                code=code,
                client_id=self.bound_config.client_id,
                client_secret=self.bound_config.current_client_secret(),
                redirect_uri=self.bound_config.redirect_uri,
            )
            connection = build_connection(
                connection_id=name, provider=name, token_response=tokens
            )
            self.bound_config.connection_store.put(connection)
        except Exception as exc:
            # To the container log as well as the page: the page vanishes with
            # the phone browser, and this is the one failure that has to be
            # debuggable after the fact.
            print(f"authorisation for {name!r} failed: {exc}", file=sys.stderr)
            detail = refusal_html(exc)
            if "invalid_client" in str(exc):
                # Say what the secret file looks like RIGHT NOW, so a stale
                # process and a bad file are distinguishable from the error
                # page itself instead of needing a shell.
                verdict = _credential_banner() or (
                    '<p>The secret file currently on disk looks well-formed, so if '
                    "this happened just after a rotation the provider may not have "
                    "propagated it yet (up to 15 minutes) - or the value, though "
                    "shaped correctly, is not the one the provider issued.</p>"
                )
                detail += verdict
            self._respond(500, error_page("Could not save", detail))
            return

        # Start the backfill NOW, before the page is even rendered. Anything
        # older than ninety days needs strong customer authentication, and the
        # only moment one has just happened is this one. A scheduler running
        # hours later gets the ninety-day cap and the rest is unrecoverable -
        # not harder to fetch, gone. Leaving it to the operator makes the
        # irreplaceable part of the job depend on remembering to act within
        # minutes, on a phone, having just finished a bank login.
        starter = self.bound_config.start_backfill
        # The device on THIS request just completed the bank's strong customer
        # authentication - presence proven, not assumed - so the backfill may
        # honestly declare its address. But behind the TLS-terminating proxy
        # the socket peer is loopback, not the person: the true client address
        # arrives in X-Forwarded-For. Prefer it, and when the only candidate is
        # loopback, declare NOTHING - asserting 127.0.0.1 as a customer's
        # address to a regulated counterparty is worse than silence.
        psu_ip = self._requester_address()
        started = starter(name, psu_ip) if starter is not None else False

        days = connection.consent_days_remaining()
        note = (
            "<p>Fetching your history now, then walking every account and "
            "card back as far as this provider allows - this is the one "
            "moment deep history is reachable, so all of it starts "
            "automatically. It runs in the background; check back shortly.</p>"
            if started
            else "<p><strong>No backfill was started.</strong> Run "
            f"<code>obdi pull {html.escape(name)}</code> <strong>now</strong> - "
            "anything beyond ninety days needs the authentication you just "
            "completed, and that window closes within minutes.</p>"
        )
        self._respond(
            200,
            render_page(
                f"Connected {name}",
                f"<p>Consent lasts {days} days and cannot be extended by software.</p>"
                f"{note}" + BACK_TO_CONNECTIONS,
            ),
        )

    def _respond(self, status: int, body: bytes, *, no_store: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if no_store:
            # A page showing unmasked figures must not be kept by the browser
            # or anything between: the back button and a shared cache are both
            # ways a posted-for answer becomes one nobody asked for.
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _values_sitting_post(self, *, begin: bool) -> None:
        """Begin or end the sitting, then go back to the page the press was made on.

        Answered with a 303 so the browser fetches the page again as a GET, now carrying (or no
        longer carrying) the cookie. The return address is validated as a path on this site.
        """
        form = self._read_form()
        where = values_sitting.local_address(form.get(values_sitting.RETURN_FIELD, [""])[0])
        secure = values_sitting.is_secure(
            self.headers.get("X-Forwarded-Proto"), self.headers.get("Host")
        )
        cookie = (
            values_sitting.shown_cookie(datetime.now(UTC), secure=secure)
            if begin
            else values_sitting.hidden_cookie(secure=secure)
        )
        self.send_response(303)
        self.send_header("Location", where)
        self.send_header("Set-Cookie", cookie)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _stash(self, payload: bytes, filename: str) -> str:
        return self.uploads.stash(payload, filename)

    def log_message(self, format: str, *args: object) -> None:
        """Silence the access log: the callback URL carries the code."""
        return


def serve(config: WebConfig, *, host: str = "127.0.0.1", port: int = 8080) -> None:
    """Run the interface.

    Loopback by default. Exposure is the fronting layer's job - binding to all
    interfaces would put a page that can initiate bank authorisations onto the
    LAN, reachable by anything on the network.
    """
    handler = type(
        "BoundConnectionHandler",
        (ConnectionHandler,),
        {"config": config, "session": AuthorisationSession()},
    )
    server = ConnectionHandler.make_server((host, port), handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()
