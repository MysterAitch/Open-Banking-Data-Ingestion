"""Command line entry point.

Deliberately thin. Scheduling, secrets and orchestration stay outside: the
lab's convention is explicit commands over wrappers that hide moving parts.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import sqlite3
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv

from .analysis.entities import (
    HELD_PREFIX,
    Alias,
    Covered,
    EntitiesView,
    EntityPage,
    Named,
    NameOrigin,
    RuleTrial,
    display_names,
    entity_of,
    name_origins,
    name_rows,
    refused_links,
)
from .analysis.external_accounts import dismissed_keys, held_choices, unheld_accounts
from .analysis.flows import FlowReading
from .analysis.free_position import DeclaredLimit, FreeFigures
from .analysis.goals import GoalsView
from .analysis.learned_rules import RULE_PREFERENCES, rule_policy
from .analysis.recurring import Mover, RecurringFindings
from .analysis.rule_confirmation import confirm_inferred
from .analysis.this_month import MonthNote, ThisMonth
from .core.errors import DataError
from .core.money import parse_amount
from .core.namespaces import UNASSIGNED_ACCOUNT
from .core.outbound import install_if_requested as install_outbound_refusal_if_requested
from .core.page_times import instant_of, local_day
from .core.plural import agree, plural
from .core.secrets import SecretError, read_secret, truelayer_readiness
from .export.actual_push import ACTUAL_NOT_CONFIGURED, ENVELOPE_VERSION, NothingQueued
from .export.replay import (
    ActualAccountBinding,
    build_opening_entries,
    build_payload,
    build_transfer_pairs,
    unbound_accounts,
)
from .ingest import fingerprint
from .ingest.accounts import (
    AccountBinding,
    AccountMap,
    AccountRecord,
    AccountRef,
    ArchiveOutcome,
    lifecycle_breach,
    read_registry_file,
    reference_is_fixed,
)
from .ingest.asked_coverage import Coverage, Hole, canonical_resolver, coverage_by_account
from .ingest.attended_fetch import (
    STARLING_TARGET,
    ledger_tail,
    short_reason,
    start_press,
    write_status,
)
from .ingest.backup import BackupRefused, take_backup, verify_copy
from .ingest.commitment_records import Commitment
from .ingest.connections import ConnectionStore
from .ingest.declined_items import void_declined_items
from .ingest.doctor import CheckResult, live_checks, report, run_checks, shape_problems
from .ingest.family_anchors import Families, families_of
from .ingest.finishers import Finishers, SettleReport
from .ingest.identifier_records import ACCOUNT as ACCOUNT_KIND
from .ingest.identifier_records import IdentifierEntry, checked_day
from .ingest.pipeline import (
    MatcherPreview,
    import_file,
    pair_transfers_across_store,
    preview_reconcile,
    unconfirmed_transfers,
)
from .ingest.probing import StepRefused, sca_note, walk_history
from .ingest.provider_accounts import ProviderStatement, provider_statements
from .ingest.pull import STARLING_CONNECTION, PullResult, pull_starling, pull_truelayer
from .ingest.rebuild_hold import (
    RebuildEpoch,
    RebuildInProgress,
    abandoned_for,
    epoch_for,
    hold_for,
    require_idle,
)
from .ingest.same_money_fold import fold_same_money
from .ingest.space_attribution import fold_space_copies
from .ingest.space_binding import UNBOUND, SpacesPress, space_states
from .ingest.spaces import ArchiveNote
from .ingest.store import Store, StoreIsNewer, request_meta_and_provenance
from .ingest.valuations import Asset, AssetKind, record_observation
from .pages.web import ExtendableAccount, Report, WebConfig
from .pages.web import serve as serve_web
from .read.account_about import AccountAbout, StatedText, facts_from_readings, read_about
from .read.account_names import AccountsShown, accounts_shown
from .read.alerts import Finding
from .read.balance_chart import BalanceChart
from .read.coverage_timeline import AccountTimeline
from .read.fetch_gaps import FetchEvidence, FetchGap, FetchReport, fetch_report, gather_evidence
from .read.fetch_marks import MarkSet, MarkWorld, gather_world, read_marks
from .read.known_accounts import (
    DeclareOutcome,
    KnownAccounts,
    ParentOutcome,
    ParentPlan,
    declare_known_accounts,
    plan_parents,
    read_known_accounts,
    set_space_parents,
)
from .read.ledger import Ledger, LedgerWindow
from .read.overview import Overview, OverviewCache, build_overview
from .read.party_coverage import PartyStated, party_row_words
from .read.position import Position
from .read.scheduler_status import StepHandle, run_step
from .read.store_health import store_fault
from .verify.coverage import (
    DoubtReport,
    SourceCoverage,
    agreements,
    coverage,
    destination_doubt,
    export_drift,
    gaps,
    stale_feeds,
    transpositions,
)
from .verify.coverage import report as coverage_report
from .verify.landing import finishers as verify_finishers
from .verify.protection import recheck as recheck_protections
from .verify.review_flags import FlagQueue, Outcome
from .verify.review_settlement import settle_review_flags
from .verify.standing_data import (
    AccountStanding,
    KeyedMemo,
    held_reading,
    movement_key,
    standing_key,
    standings_for,
    statement_checks_for,
)
from .verify.statement_listing_measure import StatementListingReport
from .verify.statement_opening_measure import StatementOpeningReport, statement_opening_report
from .verify.statement_span import STATEMENT_SOURCES, AccountSpans, describe_account

DEFAULT_DB = "./data/store.sqlite3"


def landing_finishers() -> Finishers:
    """What runs once rows have landed: `verify`'s finishers, and after the review flags settle the
    learned rule's inferences are written down and compared with any identifier that has arrived
    (`analysis.rule_confirmation`). The composition root is the one place both layers meet."""
    base = verify_finishers()

    def settle(store: Store) -> SettleReport:
        report = base.settle(store)
        confirm_inferred(store)
        return report

    return replace(base, settle=settle)


def _store_path(explicit: str | None) -> Path:
    return Path(explicit or os.getenv("OBDI_DB_PATH") or DEFAULT_DB)


def held_coverage(store: Store) -> Sequence[SourceCoverage]:
    """What each source holds of each account, read from the rows once for each change to them:
    the alert, Today, and Coverage all ask."""
    return held_reading(store, "coverage", lambda: coverage(store.transactions_by_sighting()))


def account_map_stamp() -> tuple[object, ...]:
    """What identifies the account-map file as it stands: its path, size, and modification time.

    `_account_map` reads the file at every call, so a page that holds a value derived from it
    keys the value on this, and an edit to a binding or a Space's ownership is seen on the next
    view instead of at the next restart. Empty when no file is named or it is not there.
    """
    path = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
    if not path:
        return ()
    try:
        found = Path(path).stat()
    except OSError:
        return ()
    return (path, found.st_size, found.st_mtime_ns)


def _account_map(source: Store | Path | None = None) -> AccountMap:
    """Load the account map: which provider account is which real account.

    The two halves come from two places, and deliberately so.

    DECLARED ACCOUNTS - which accounts exist at all - live in the store.
    They are edited from the pages, so they need a transaction rather than
    a rewritten file, and they need the schema ladder that a file does not
    have. Pass the Store already open at the call site where there is one;
    passing a path (or nothing, taking the configured store) opens a second
    connection, which reads fine but is worth avoiding inside a loop.

    BINDINGS - which provider account feeds which of them - still live in
    the JSON file named by OBDI_ACCOUNT_MAP. Absent means nothing is bound,
    which still works: accounts stay source-qualified and simply do not
    cross-check.

    The file's own "accounts" key is still read, and fills in accounts the
    store has not got, so the file keeps working as an import source for
    anyone still editing it. Where both name the same account the STORE
    wins, because that is where editing now happens.
    """
    if isinstance(source, Store):
        declared = {record.ref: record for record in source.declared_accounts()}
    else:
        with Store(source or _store_path(None)) as store:
            declared = {record.ref: record for record in store.declared_accounts()}

    path = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
    if not path or not Path(path).is_file():
        return AccountMap(records=list(declared.values()))
    # Read the accounts side first: it refuses loudly on a file that cannot
    # be read, which is the answer this whole surface needs - an empty
    # registry is indistinguishable from "no accounts declared".
    from_file = {record.ref: record for record in read_registry_file(Path(path))}
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return AccountMap(
        [AccountBinding(**binding) for binding in raw.get("bindings", [])],
        records=list({**from_file, **declared}.values()),
    )


def _carry_account_facts(store: Store, old_canonical: str, new_canonical: str) -> int:
    """Bring account-keyed provider facts along with a rename.

    Most provider facts describe a CONNECTION (its SCA window, the backfill
    depth it grants) and are untouched by an account changing name. The
    history boundary is the exception: its key names the account, exactly
    like the account_ref columns the rebind moves, so it must travel with
    them. The alias set rescues a fact left under the source-qualified
    fallback, but a name the account has since shed is reachable through no
    alias at all - and the wall cost a provider request to find. OR IGNORE
    because a fact already recorded under the new name is the better-informed
    answer and must not be overwritten by an older one. Returns facts moved.
    """
    cursor = store.connection.execute(
        "UPDATE OR IGNORE provider_facts SET fact = ? WHERE fact = ?",
        (
            f"history_boundary:{new_canonical}",
            f"history_boundary:{old_canonical}",
        ),
    )
    store.connection.commit()
    return int(cursor.rowcount or 0)


def _apply_bind(
    db_path: Path,
    map_file: Path,
    account_map: AccountMap,
    source: str,
    provider_ref: str,
    canonical: str,
) -> int:
    """Move the stored rows, THEN record the name - in that order, so a
    write failure (the store is shared with the scheduler container and
    can be busy) leaves nothing half-bound. Rows are moved from both the
    current resolution and the source-qualified fallback id: the latter
    rescues rows stranded by an earlier bind that recorded its name but
    died before moving them - re-pressing Bind is the repair.
    """
    import sqlite3 as _sqlite3

    old_canonical = account_map.resolve(source, provider_ref)
    qualified = f"{source}:{provider_ref}"
    with Store(db_path) as store:
        moved = 0
        try:
            for stranded in {old_canonical, qualified} - {canonical}:
                moved += store.rebind_account(stranded, canonical)
                _carry_account_facts(store, stranded, canonical)
        except _sqlite3.IntegrityError as exc:
            if "UNIQUE" not in str(exc):
                raise
            # The target already holds rows with the same provider ids -
            # the store has duplicate copies of this account (two label
            # eras), and moving one copy onto the other would double
            # every transaction. The uniqueness constraint is doing its
            # job; the cure is a rebuild, which collapses the duplicates.
            raise ValueError(
                f"'{canonical}' already holds rows with the same provider "
                "ids - the store has duplicate copies of this account. "
                "Run 'Rebuild from raw' first (it collapses duplicates), "
                "then bind. Nothing was changed by this attempt."
            ) from exc
    _persist_binding(map_file, source, provider_ref, canonical)
    return moved


def _bind_refusal(db_path: Path, canonical: str) -> str:
    """The map file path when a bind may proceed; otherwise raises.

    The one statement of what a bind needs before it touches anything, shared by
    the pages' bind and by the Spaces press, which checks it for every Space
    BEFORE declaring any, so a refusal leaves nothing half-done.

    The name rule is the registry's own, not a second copy: this door once
    carried a regex that had drifted and allowed a name identical to a
    PROVIDER, so an account could be bound to "starling" and be
    indistinguishable from the pipe it arrived through.
    """
    from .core.namespaces import validate_canonical_name

    busy = rebuild_in_progress_note(db_path)
    if busy:
        raise ValueError(busy)
    validate_canonical_name(canonical)
    map_path = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
    if not map_path:
        raise RuntimeError("OBDI_ACCOUNT_MAP is not set")
    return map_path


def bind_to_canonical(db_path: Path, provider_ref: str, canonical: str) -> str:
    """The CLI bind, callable from a page: map entry plus label moves.

    Accepts either a bare provider ref (the extend rows post these, and they
    are TrueLayer's) or a source-qualified one like "starling:uid" (the holdings
    rows and the Spaces press post these) - which is what makes Starling
    accounts and Spaces bindable from a page at all.

    The canonical id becomes a query key across every layer, so it stays
    lowercase-slug shaped.
    """
    source, provider_ref = _split_bind_ref(provider_ref)
    canonical = canonical.strip().lower()
    map_path = _bind_refusal(db_path, canonical)
    moved = _apply_bind(
        db_path,
        Path(map_path),
        _account_map(db_path),
        source,
        provider_ref,
        canonical,
    )
    short = f"{provider_ref[:8]}..." if len(provider_ref) > 12 else provider_ref
    return (
        f"bound {short} -> {canonical}: {plural(moved, 'stored row')} "
        "moved; artefacts and the attempt ledger follow the new name"
    )


def finish_recovered_spaces(db_path: Path) -> SpacesPress:
    """Declare each recovered Space that has no account and bind each one's
    category to its account, leaving any already bound to a different account.

    Every refusal that can be known up front is raised before the first write,
    so a press either starts or does not: declaring first and discovering that
    the account map is not configured would leave exactly the declared-but-
    unbound state this exists to repair. Declaring comes before binding because
    that half-state is already named and listed on the Spaces page, where a
    category bound to an account nobody declared would be a third.

    The bind is `bind_to_canonical`, the pages' own door, so the guards and the
    row moves are not restated here. A bind that is refused after the account
    was declared is reported, not raised: the others still finish, and pressing
    again retries only that one.
    """
    from .ingest.space_attribution import provider_mains_by_space_uid
    from .ingest.spaces import account_for, recover

    with Store(db_path) as store:
        found = recover(store)
        account_map = _account_map(store)
        states = space_states(store, account_map, found)
        mains = provider_mains_by_space_uid(store, account_map)
        declared_refs = {str(record.ref) for record in store.declared_accounts()}
    by_uid = {space.uid: space for space in found}
    disagreeing = tuple((s.ref, s.bound_to) for s in states if s.disagrees)
    todo = [s for s in states if s.unfinished]
    if not todo:
        return SpacesPress((), (), disagreeing, ())
    for state in todo:
        _bind_refusal(db_path, state.ref)

    declared: list[str] = []
    bound: list[str] = []
    failed: list[tuple[str, str]] = []
    for state in todo:
        if not state.declared:
            main = mains.get(state.uid)
            record = account_for(
                by_uid[state.uid],
                AccountRef(main) if main and main in declared_refs else None,
            )
            with Store(db_path) as store:
                store.declare_account(record)
            declared.append(state.ref)
        if state.binding == UNBOUND:
            try:
                bind_to_canonical(db_path, f"starling:{state.uid}", state.ref)
            except ValueError as exc:
                failed.append((state.ref, str(exc)))
                continue
            bound.append(state.ref)
    return SpacesPress(tuple(declared), tuple(bound), disagreeing, tuple(failed))


def rename_connection(db_path: Path, old_name: str, new_name: str) -> str:
    """Move a connection's name everywhere obdi wrote it.

    The credential store first: if that fails nothing else has moved, and
    a retry is clean. The store's labels follow, and the counts are
    reported rather than assumed - a rename that moved no ledger rows is
    worth seeing, because it means the name was never used for a pull.
    """
    from .core.namespaces import validate_connection_name
    from .ingest.connections import ConnectionStore

    old_name = (old_name or "").strip()
    new_name = (new_name or "").strip().lower()
    if new_name == old_name:
        return f"'{old_name}' already has that name - nothing to do."

    store_path = os.getenv("OBDI_CONNECTION_STORE", "").strip()
    if not store_path:
        raise ValueError("OBDI_CONNECTION_STORE is not set - nowhere to rename.")
    connections = ConnectionStore(store_path)
    validate_connection_name(new_name, existing=connections.load())
    connections.rename(old_name, new_name)
    with Store(db_path) as store:
        moved = store.rename_connection(old_name, new_name)
    return (
        f"renamed '{old_name}' to '{new_name}': credentials moved, plus "
        f"{plural(moved['artefacts'], 'artefact')}, "
        f"{plural(moved['attempts'], 'ledger row')} "
        f"and {plural(moved['facts'], 'provider fact')}. Payload bytes and account "
        "references are untouched."
    )


def record_auth_failure(db_path: Path, name: str, code: str, detail: str) -> None:
    """Land a refused authorisation in the attempt ledger.

    The one step of the journey that used to leave nothing behind: the
    provider refuses before any code is exchanged, so no fetch happens and
    no artefact lands. Without a row here, "I tried that bank and it said
    something unhelpful" is unanswerable an hour later.
    """
    with contextlib.suppress(Exception), Store(db_path) as store:
        store.record_attempt(
            source="truelayer-auth",
            connection_id=name or "(unnamed)",
            account_ref=name or "(unnamed)",
            asked="authorisation",
            request_meta=json.dumps({"trigger": "web-connect"}),
            outcome="refused",
            error_code=code or "(none given)",
            detail=detail or "(the provider sent no description)",
        )


def _split_bind_ref(ref: str) -> tuple[str, str]:
    """A bind posted from the page is either a bare TrueLayer provider ref
    (the extend rows) or a source-qualified id like "starling:uid" (the
    holdings and sync-roster rows). Resolve to (source, provider_ref)."""
    if ":" in ref:
        source, provider_ref = ref.split(":", 1)
        return source, provider_ref
    return "truelayer", ref


def _actual_bindings() -> list[ActualAccountBinding]:
    """Map canonical accounts to Actual account ids.

    Lives alongside the source bindings in OBDI_ACCOUNT_MAP, under its own key,
    because both answer the same question - which real account is this? - just
    in opposite directions.
    """
    path = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
    if not path or not Path(path).is_file():
        return []
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return [ActualAccountBinding(**entry) for entry in raw.get("actual", [])]


def _actual_dir(db_path: Path) -> Path:
    configured = os.getenv("OBDI_ACTUAL_DIR", "").strip()
    return Path(configured) if configured else db_path.parent / "actual"


def build_push_envelope(store: Store, map_path: Path) -> dict[str, object]:
    """What a push would carry right now, built and handed back, never queued.

    Shared by the push and by the alert's question "could a push be built?",
    so the alert asks exactly what the push will ask. Reads the account map
    and writes nothing; the merge and repair that precede a real push stay in
    `queue_actual_push`, where writing is the point.
    """
    from .export.actual_push import build_envelope
    from .ingest.labels import collect_display_labels

    bindings = _actual_bindings()
    connection_ids: list[str] = []
    store_path_env = os.getenv("OBDI_CONNECTION_STORE", "").strip()
    if store_path_env:
        with contextlib.suppress(OSError, ValueError):
            connection_ids = sorted(ConnectionStore(store_path_env).load())
    named: set[str] = set()
    with contextlib.suppress(OSError, ValueError):
        raw_map = json.loads(map_path.read_text(encoding="utf-8"))
        raw_bind = raw_map.get("bindings", []) if isinstance(raw_map, dict) else []
        named = {
            str(b.get("canonical_id"))
            for b in raw_bind
            if isinstance(b, dict) and b.get("canonical_id")
        }
    account_map = _account_map(store)
    labels = collect_display_labels(store, account_map, connection_ids)
    return build_envelope(
        store,
        bindings,
        labels,
        named_canonicals=named,
        families=families_of(store, account_map),
    )


def actual_configured() -> bool:
    """Whether this instance has been told which Actual budget to sync with.

    The one place the setting that says so (ACTUAL_SYNC_ID) is named for the code that asks, so
    the Actual page and every queueing function agree about it and no page has to quote the
    variable as a remedy.
    """
    return bool(os.getenv("ACTUAL_SYNC_ID", "").strip())


def _held_up(db_path: Path) -> NothingQueued | None:
    """The sentence for a request that cannot be queued now (a rebuild holds the layer), if any."""
    busy = rebuild_in_progress_note(db_path)
    return NothingQueued(busy) if busy else None


def queue_actual_push(db_path: Path) -> str:
    """The push, as one call returning its summary - shared by the CLI
    command and the web button so the two routes cannot drift.

    Returns a `NothingQueued` where no request was written, so a page can say so first.
    """
    from .export.actual_push import (
        empty_pending_note,
        merge_pending_bindings,
        queue_push,
        waiting_of_kind,
    )

    if not actual_configured():
        return NothingQueued(ACTUAL_NOT_CONFIGURED)
    held_up = _held_up(db_path)
    if held_up is not None:
        return held_up
    map_path_env = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
    if not map_path_env:
        raise RuntimeError("Set OBDI_ACCOUNT_MAP to the account map path.")
    actual_dir = _actual_dir(db_path)

    from .export.actual_push import drop_conflicting_bindings

    lines = []
    # Before the merge and the build below read the links: a complete empty
    # has made every one of them point at an account that no longer exists.
    forgotten = settle_emptied_budgets_for(db_path)
    if forgotten is not None:
        lines.append(
            f"Actual was emptied since the last push: forgot {plural(forgotten, 'link')} "
            "to accounts that no longer exist, so every account is provisioned afresh"
        )
    # A sentence and not an error: the scheduler runs this after a pull cycle
    # and must carry on; the push simply waits for the next cycle.
    pending = empty_pending_note(actual_dir)
    if pending:
        return NothingQueued("\n".join([*lines, pending]))
    merge_note = merge_pending_bindings(Path(map_path_env), actual_dir).describe()
    if merge_note:
        lines.append(merge_note)
    dropped = drop_conflicting_bindings(Path(map_path_env))
    if dropped:
        lines.append(
            "repaired a binding conflict: "
            + ", ".join(dropped)
            + " shared one Actual account - re-provisioning them under "
            "unique names (delete the shared account in Actual)"
        )

    with Store(db_path) as store:
        envelope = build_push_envelope(store, Path(map_path_env))
    waiting = waiting_of_kind(envelope, actual_dir, "push")
    if waiting.identical is not None:
        return NothingQueued(
            "\n".join(
                [
                    *lines,
                    f"Nothing queued: an identical push ({waiting.identical}) is already "
                    "waiting for the applier.",
                ]
            )
        )
    if waiting.names:
        lines.append(
            f"{plural(len(waiting.names), 'earlier push', 'earlier pushes')} "
            f"{agree(len(waiting.names), 'was')} already waiting; this one differs "
            "from them (it is built from the store as it is now), so it is queued behind them"
        )
    queued = queue_push(envelope, actual_dir)
    raw_accounts = envelope.get("accounts")
    raw_provision = envelope.get("provision")
    lines.append(
        f"queued {queued.name}: "
        f"{plural(len(raw_accounts) if isinstance(raw_accounts, dict) else 0, 'bound account')}, "
        f"{len(raw_provision) if isinstance(raw_provision, list) else 0} to "
        "provision"
    )
    return "; ".join(lines)


def pull_trigger_label(explicit: str | None, psu_ip: str | None) -> str:
    """How a pull that NAMES a connection is labelled in the fetch ledger.

    A caller's own label wins, then a declared attendance, then the bare command line.
    The environment's standing label (`OBDI_TRIGGER`) is deliberately absent:
    it describes the container, and the scheduler's container carries
    `OBDI_TRIGGER=scheduled` for everything a person runs inside it.
    A day of hand-run pulls there (`docker exec obdi-pull obdi pull starling`, and four with
    `--attended-from`) was ledgered as scheduled, and each one pushed the scheduler's slot later
    until its own bare pull sat asleep for most of a day.
    The standing label applies only to the bare all-connections pull (`standing_trigger_label`),
    because the loop never names a connection:
    a list of names would drift from the connection store.
    """
    return explicit or ("cli-attended" if psu_ip else "") or "cli"


def standing_trigger_label() -> str:
    """The label of the bare all-connections pull: the standing one, else the command line."""
    return os.getenv("OBDI_TRIGGER", "").strip() or "cli"


def rebuild_in_progress_note(db_path: Path) -> str | None:
    """The polite refusal for actions that read or move store rows while a
    rebuild is replaying them. A bind mid-rebuild leaves a SPLIT state
    (rows replayed before it move, rows after it land under the old ref),
    and a push or audit reads a half-populated store - all recoverable,
    none worth allowing."""
    from .ingest import leases

    if leases.held(leases.locks_dir(db_path), "rebuild-derived"):
        return (
            "a rebuild is replaying the store - try again when the danger "
            "zone shows it finished (nothing is lost by waiting)"
        )
    # A status file stuck at "running" with no live lease means a rebuild
    # started and never finished - the process died mid-replay. The store
    # was wiped first and replayed partially, so every per-account view of
    # it is incomplete. Nothing that reads or moves rows (and especially
    # nothing that DELETES in Actual from an expected set) may proceed
    # until a rebuild completes and rewrites this marker.
    status_path = db_path.parent / "rebuild-status.json"
    with contextlib.suppress(OSError, ValueError):
        status = json.loads(status_path.read_text(encoding="utf-8"))
        if isinstance(status, dict) and status.get("state") == "running":
            started = str(status.get("started_at", "unknown time"))
            return (
                f"a rebuild started at {started} but did not finish - the "
                "store may be half-populated. Run 'Rebuild from raw' again "
                "before pushing, auditing, pruning or binding."
            )
    return None


if TYPE_CHECKING:
    from .core.models import Transaction
    from .ingest.parsers.base import StatementParser
    from .ingest.parsers.pdf_statements import SectionReading
    from .ingest.rebuild import RebuildReport
    from .ingest.split_records import Split
    from .verify.balance_anchors import EffectiveOpening
    from .verify.movement_completeness import MovementCompleteness
    from .verify.period_reconciliation import PeriodReport
    from .verify.reader_findings import Findings
    from .verify.statement_sections import AssignmentCheck


def _record_run(
    store: Store,
    report: RebuildReport | None,
    *,
    ok: bool,
    started_at: str,
    error: str = "",
) -> None:
    """One row per rebuild in rebuild_runs, structured rather than logged.

    The same numbers the timings flag prints, kept where a trend is a
    SELECT instead of a docker-logs grep. Never allowed to fail the
    rebuild it describes."""
    from .core.buildinfo import describe as build_describe

    with contextlib.suppress(Exception):
        store.record_rebuild_run(
            kind="rebuild",
            started_at=started_at,
            finished_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            ok=ok,
            summary=(report.describe().splitlines()[0] if report else error)[:300],
            records_total=report.records_total if report else None,
            transactions=report.transactions if report else None,
            artefacts_replayed=report.artefacts_replayed if report else None,
            artefacts_skipped=report.artefacts_skipped if report else None,
            transfers_paired=report.transfers_paired if report else None,
            timings=report.timings if report else {},
            build=build_describe(),
        )


def start_background_rebuild(db_path: Path) -> str:
    """Kick off rebuild-from-raw in a background thread, immediately.

    A rebuild replays every artefact through matching and can take longer
    than a phone keeps a request open - and a browser timeout reads as
    failure while the work quietly completes. The thread records its
    state in rebuild-status.json (running -> done, with the summary), the
    danger zone renders it, and the thread holds a lease so a deploy
    defers rather than recreating the container mid-replay.
    """
    import threading

    from .ingest import leases

    if leases.held(leases.locks_dir(db_path), "pull-cycle"):
        return (
            "the scheduler is mid-cycle and shares the store - try again "
            "in a few minutes (the cycle's lease expires by itself if it "
            "crashed)"
        )
    # The lease itself is the mutex: exclusive acquisition here, in the
    # request thread, means there is no window between "checked" and
    # "started" for a second press or a pull cycle to slip through, and
    # no moment where a rebuild is running without its lease on disk.
    locks = leases.locks_dir(db_path)
    if not leases.acquire_exclusive(locks, "rebuild-derived", "obdi-web", 3600):
        return (
            "a rebuild is already running (its lease is live) - its result "
            "will appear in the danger zone"
        )
    status_path = db_path.parent / "rebuild-status.json"

    def _stamp() -> str:
        return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    started_at = _stamp()
    status_path.write_text(
        json.dumps({"state": "running", "started_at": started_at}),
        encoding="utf-8",
    )

    def run() -> None:
        from .ingest.rebuild import rebuild_from_raw

        # Progress now ticks once per RECORD, tens of thousands of times a
        # run, so publishing is rate-limited while counting is not. The
        # throttle belongs here rather than in the replay: the replay
        # should report everything it knows and let each consumer decide
        # what it can afford to write down.
        published = [0.0, 0.0]

        def on_progress(done: int, total: int, report: RebuildReport) -> None:
            boundary = report.records_in_flight == 0
            now = time.monotonic()
            if not boundary and now - published[0] < 1.0:
                return
            published[0] = now

            # The first, every 25th and the last artefact into the
            # container log too - dockge and docker logs are where people
            # look when a page seems quiet, and the first line proves the
            # replay started at all.
            if boundary and (done % 25 == 0 or done == total or done == 1):
                print(
                    f"rebuild: artefact {done} of {total} "
                    f"({report.current_records:,} records), "
                    f"{report.records_done:,} of {report.records_total:,} "
                    f"records replayed into "
                    f"{report.transactions:,} transaction(s)",
                    flush=True,
                )
            status_path.write_text(
                json.dumps(
                    {
                        "state": "running",
                        "started_at": started_at,
                        "done": done,
                        "total": total,
                        "transactions": report.transactions,
                        "records_total": report.records_total,
                        "records_done": report.records_done,
                        "current_records": report.current_records,
                        "records_in_flight": report.records_in_flight,
                        "updated_at": _stamp(),
                    }
                ),
                encoding="utf-8",
            )
            # Renew the lease while work is provably progressing: a long
            # rebuild must never outlive its own TTL and read as absent
            # to the guards while still replaying. Renewed on its own,
            # slower clock - the TTL is an hour, so writing the lease file
            # every second would be pure noise.
            if now - published[1] >= 60.0:
                published[1] = now
                leases.acquire(locks, "rebuild-derived", "obdi-web", 3600)

        def print_timings(report: RebuildReport) -> None:
            # One line per phase into the container log, biggest first -
            # docker logs is where these numbers get read from a phone.
            for name, figures in report.timings.items():
                print(
                    f"rebuild timing: {name} {figures['seconds']}s "
                    f"across {figures['calls']} call(s)",
                    flush=True,
                )

        payload: dict[str, object]
        run_began = time.monotonic()
        try:
            # The lease was taken exclusively before this thread started;
            # here it is only renewed (on_progress) and released.
            with Store(db_path) as store:
                report = rebuild_from_raw(
                    store,
                    progress=on_progress,
                    account_map=_account_map(store),
                    finishers=landing_finishers(),
                )
                # The stamp says "this data was derived by this code".
                # Success-only, inside the same Store: a failed rebuild
                # keeps the old stamp so the next startup tries again.
                fingerprint.stamp_fingerprint(store, fingerprint.code_fingerprint())
                _record_run(store, report, ok=True, started_at=started_at)
            print_timings(report)
            # The outcome STATED in the log, not only in the status file
            # and the danger zone - docker logs is where a quiet page gets
            # diagnosed from, and a rebuild that ends silently reads as a
            # rebuild that stalled (it did, live, 2026-08-08).
            print(
                f"rebuild complete: {report.describe()} "
                f"(in {time.monotonic() - run_began:.1f}s; fingerprint stamped)",
                flush=True,
            )
            payload = {"ok": True, "summary": report.describe()}
        except Exception as exc:
            # Shout in the log FIRST: a rebuild that dies with its reason
            # visible only in a JSON file is silently no rebuild at all.
            print(
                f"rebuild FAILED after {time.monotonic() - run_began:.1f}s: {exc} "
                "(old fingerprint kept - the next startup retries)",
                flush=True,
            )
            payload = {"ok": False, "summary": str(exc)}
            # The failed run goes in the history too - a run that died is
            # exactly the one whose absence would mislead, because the
            # page would show only the last run that managed to finish.
            with contextlib.suppress(Exception), Store(db_path) as store:
                _record_run(store, None, ok=False, started_at=started_at, error=str(exc))
        finally:
            leases.release(locks, "rebuild-derived")
        payload.update({"state": "done", "started_at": started_at, "finished_at": _stamp()})
        status_path.write_text(json.dumps(payload), encoding="utf-8")

    threading.Thread(target=run, daemon=True, name="rebuild-derived").start()
    return (
        "rebuild started in the background - the store stays usable and the "
        "result appears in the danger zone (refresh to follow it)"
    )


def _refile(db_path: Path, artefact_id: int, account: str) -> str | None:
    with Store(db_path) as store:
        return store.refile_artefact(artefact_id, account)


def _move_section(db_path: Path, artefact_id: int, section: str, account: str) -> str:
    from .verify.statement_sections import move_section

    with Store(db_path) as store:
        return move_section(
            store, artefact_id=artefact_id, section_key=section, account=account
        )


def _scheduled_sources() -> set[str]:
    """Sources the scheduler actually pulls - the first-party token and the
    aggregator pipe. Files are never scheduled, so their lag is the normal
    state of manual uploads, not a fault to watch for."""
    watched: set[str] = set()
    if _starling_token_present():
        watched.add("starling")
    store_path = os.getenv("OBDI_CONNECTION_STORE", "").strip()
    if store_path and Path(store_path).exists() and ConnectionStore(store_path).in_use():
        watched.add("truelayer")
    return watched


def _canonical_for_ref(account_map: AccountMap, ref: str) -> str:
    """The canonical account a ledger `source:provider-id` ref lands under.

    The same translation the rebuild applies to artefact refs, so ledger rows
    and transaction rows name an account identically.
    """
    source, separator, provider_ref = ref.partition(":")
    return str(account_map.resolve(source, provider_ref)) if separator else ref


def _silent_feed_findings(
    store: Store,
    held: Sequence[SourceCoverage],
    watched: set[str],
    now: datetime,
) -> list[Finding]:
    """Single-source scheduled feeds the provider has not answered for days.

    An account holding no rows is invisible here, because its source is
    unknown: a card that has never landed a row is reported by nobody.

    An account DECLARED closed is left out.
    Nothing asks about a closed account again, which is correct, so its
    silence is permanent and a finding for it could never clear.
    The registry is the one place a person can say so, and a closing date
    still in the future excuses nothing.
    """
    from .read.alerts import silent_feed_finding
    from .verify.coverage import silent_feeds

    if not watched:
        return []
    landed = store.last_landed_asks()
    account_map = _account_map(store)
    translate = {
        str(ask["account_ref"]): _canonical_for_ref(account_map, str(ask["account_ref"]))
        for ask in landed
    }
    closed = {
        str(record.ref)
        for record in store.declared_accounts()
        if record.closed is not None and record.closed <= now.date()
    }
    return [
        silent_feed_finding(feed)
        for feed in silent_feeds(
            held, landed, watched=watched, now=now, account_for_ref=translate
        )
        if feed.account_id not in closed
    ]


def _push_refusal_findings(db_path: Path, store: Store) -> list[Finding]:
    """Whether a push could be built right now, asked without queueing one.

    Silent where Actual is off, where a rebuild is replaying (the store is
    half-populated and a push refuses to read it either), and where the build
    succeeds. Only the duplicate-identity refusal and the missing map speak
    here; any other exception propagates to be reported as a failed check.
    """
    from .core.errors import DuplicateImportedIdError
    from .read.alerts import push_refused_finding

    if not os.getenv("ACTUAL_SYNC_ID", "").strip():
        return []
    if rebuild_in_progress_note(db_path):
        return []
    map_path = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
    if not map_path:
        return [
            push_refused_finding(
                "ACTUAL_SYNC_ID is set but OBDI_ACCOUNT_MAP is not, so there are "
                "no bindings to push through"
            )
        ]

    def refused() -> str | None:
        try:
            build_push_envelope(store, Path(map_path))
        except DuplicateImportedIdError as refusal:
            return refusal.public
        return None

    # Two rows that share an identity are a fact of the rows and of the accounts they are bound
    # to; the envelope's other contents (labels, categories) cannot cause this refusal.
    said = held_reading(store, "push refusal", refused, account_map_stamp())
    return [] if said is None else [push_refused_finding(said)]


def _stale_apply_findings(db_path: Path, now: datetime) -> list[Finding]:
    """Whether the applier has applied anything lately.

    Silent unless Actual is configured AND bound: an instance with no Actual
    is a deliberate configuration, and one mid-set-up has nothing to apply yet.
    """
    from .export.actual_push import applier_heartbeat, latest_results_with_totals
    from .read.alerts import stale_apply_finding

    if not os.getenv("ACTUAL_SYNC_ID", "").strip() or not _actual_bindings():
        return []
    actual_dir = _actual_dir(db_path)
    results, _total, unreadable = latest_results_with_totals(actual_dir, limit=sys.maxsize)
    finding = stale_apply_finding(
        results,
        unreadable=len(unreadable),
        now=now,
        applier_seen=applier_heartbeat(actual_dir),
    )
    return [finding] if finding is not None else []


def _guarded(name: str, check: Callable[[], list[Finding]]) -> list[Finding]:
    """Run one check; if it cannot run, say so rather than skip it.

    A check that raised would otherwise take the whole alert cycle down, or
    be dropped and read as a pass. The full error goes to the process log.
    """
    from .read.alerts import check_failed_finding

    try:
        return check()
    except Exception as error:
        print(f"alert check '{name}' could not run: {error!r}", file=sys.stderr)
        return [check_failed_finding(name, error)]


def collect_alert_findings(db_path: Path, *, now: datetime | None = None) -> list[Finding]:
    """Every condition the alert watches, evaluated against the store now.

    Separate from the command so the findings can be tested without a
    notification channel. Reads only: it never queues a push or writes to
    the Actual directory or the account map.
    """
    from .ingest.identity_health import identity_health
    from .read.alerts import (
        consent_rung,
        disk_finding,
        empty_rebuild_finding,
        refusal_trends,
        shared_identity_findings,
    )

    now = now or datetime.now(UTC)
    findings: list[Finding] = []
    # While a rebuild holds the derived layer every condition read from it is skipped, not
    # reported: the live instance said thousands of days disagreed with their sources, and a
    # phone would have been told so.
    # `process` is given `DERIVED_FINDING_PREFIXES` as deferred, so nothing skipped reads as
    # cleared.
    hold = hold_for(db_path, now)
    held: Sequence[SourceCoverage] = ()
    silent: list[Finding] = []
    refused: list[Finding] = []
    shared: list[Finding] = []
    protections: list[Finding] = []
    with Store(db_path) as store:
        attempts = store.attempts(limit=1000)
        rebuilds = store.recent_rebuild_runs(limit=1)
        watched = _scheduled_sources()
        if hold is None:
            held = held_coverage(store)
            silent = _guarded(
                "silent-feeds", lambda: _silent_feed_findings(store, held, watched, now)
            )
            refused = _guarded("push-build", lambda: _push_refusal_findings(db_path, store))
            shared = _guarded(
                "shared-identity",
                lambda: shared_identity_findings(
                    held_reading(store, "identity health", lambda: identity_health(store)).shared
                ),
            )
            protections = _guarded("protections", lambda: _protection_findings(store))
    # First, because an empty derived layer makes every finding below it
    # meaningless: no sightings means no stale feeds and no coverage, so a
    # silent store would otherwise look like a quiet one.
    emptied = empty_rebuild_finding(rebuilds)
    if emptied is not None:
        findings.append(emptied)
    abandoned = abandoned_for(db_path, now)
    if abandoned is not None:
        findings.append(Finding("rebuild:abandoned", abandoned))
    if watched and hold is None:
        findings += [
            Finding(f"stale-feed:{stale.account_id}:{stale.source}", stale.describe())
            for stale in stale_feeds(held, watched=watched)
        ]
    findings += silent
    findings += refusal_trends(attempts)
    findings += refused
    findings += _guarded("push-stale", lambda: _stale_apply_findings(db_path, now))
    findings += protections
    findings += shared
    alert_store_path = os.getenv("OBDI_CONNECTION_STORE", "").strip()
    if alert_store_path and Path(alert_store_path).exists():
        for name, connection in ConnectionStore(alert_store_path).load().items():
            remaining = connection.consent_days_remaining()
            laddered = consent_rung(remaining)
            if laddered is not None:
                rung, label = laddered
                findings.append(
                    Finding(
                        f"consent:{name}",
                        f"connection '{name}': consent expires in "
                        f"{plural(remaining or 0, 'day')} - reconfirm at the bank "
                        f"({label})",
                        rung=rung,
                    )
                )
    volume = disk_finding(Path(db_path).parent)
    if volume is not None:
        findings.append(volume)
    findings += _guarded("scheduler", lambda: _scheduler_findings(db_path, now))
    return findings


def _protection_findings(store: Store) -> list[Finding]:
    """One finding per broken protection, read live from the span so it never lags a rebuild."""
    from .verify.protection import broken_protections, broken_sentence

    return [
        Finding(f"protection-broken:{check.account}", broken_sentence(check))
        for check in broken_protections(store)
    ]


def _scheduler_findings(db_path: Path, now: datetime) -> list[Finding]:
    """What the scheduler's own record says is wrong with the scheduler; see `scheduler_status`."""
    from .read import scheduler_status

    state = scheduler_status.read_scheduler(scheduler_status.read_record(db_path), now)
    return [Finding(key, message) for key, message in scheduler_status.findings(state)]


def _starling_token_present() -> bool:
    from .core.secrets import SecretError, read_secret

    try:
        return bool(read_secret("STARLING_PERSONAL_ACCESS_TOKEN", required=False))
    except SecretError:
        return False


def _starling_probe_runner(db_path: Path) -> Callable[[str], object]:
    """The changesSince experiment, one cutoff in, one verdict out.

    First-party API: no SCA window, no attended/unattended distinction,
    so the page can run it any time. Raises ValueError for a cutoff the
    person mistyped (a 400, their fix) and lets provider errors surface
    as the 502 they are.
    """

    def run(raw_cutoff: str) -> object:
        from .core.secrets import read_secret
        from .ingest.probe import parse_cutoff, probe_starling_changes

        cutoff = parse_cutoff(raw_cutoff)
        if cutoff is None:
            raise ValueError(
                f"could not read {raw_cutoff!r} as a moment in time - "
                "use ISO format, e.g. 2026-08-03T09:00:00Z"
            )
        token = read_secret("STARLING_PERSONAL_ACCESS_TOKEN", required=True)
        with Store(db_path) as store:
            return probe_starling_changes(store, token, cutoff, account_map=_account_map(store))

    return run


def _probe_suggestions(db_path: Path) -> list[object]:
    from .ingest.probe import amendment_cutoff_suggestions

    with Store(db_path) as store:
        return list(amendment_cutoff_suggestions(store))


def _source_connections(db_path: Path) -> dict[tuple[str, str], list[str]]:
    with Store(db_path) as store:
        return store.source_connections()


def _recent_attempts(db_path: Path) -> list[dict[str, object]]:
    with Store(db_path) as store:
        return store.attempts(6000)


def _last_landed_by_connection(db_path: Path) -> dict[str, str]:
    with Store(db_path) as store:
        return store.last_landed_by_connection()


def _recent_rebuilds(db_path: Path) -> list[dict[str, object]]:
    with Store(db_path) as store:
        return store.recent_rebuild_runs(8)


def rebuild_status_for(db_path: Path) -> dict[str, object]:
    status_path = db_path.parent / "rebuild-status.json"
    if not status_path.is_file():
        return {}
    with contextlib.suppress(OSError, ValueError):
        decoded = json.loads(status_path.read_text(encoding="utf-8"))
        if isinstance(decoded, dict):
            return decoded
    return {}


def replay_single_artefact(db_path: Path, artefact_id: int) -> str:
    """Additively replay ONE landed artefact into the live store.

    The tool for a new source whose evidence predates its parser (the
    card): the rows are absent, not wrong, so nothing is wiped - the
    artefact parses through the shared reading path and reconciles like
    a live fetch, idempotent by identity. The full rebuild remains the
    tool for rows that are WRONG.
    """
    busy = rebuild_in_progress_note(db_path)
    if busy:
        raise ValueError(busy)
    from .core.namespaces import MANUAL_SOURCE
    from .ingest.pipeline import ImportSummary, reconcile_batch
    from .ingest.rebuild import (
        _READS_NO_ROWS,
        _starling_defaults,
        parse_artefact_transactions,
        resolve_artefact_ref,
    )
    from .ingest.typed_transactions import withdrawn_entry_ids

    with Store(db_path) as store:
        row = store.connection.execute(
            "SELECT rowid, source, account_ref, digest, payload, origin "
            "FROM raw_artefacts WHERE rowid = ?",
            (artefact_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"no artefact with id {artefact_id}")
        source = str(row["source"])
        if source in _READS_NO_ROWS:
            raise ValueError(f"{source} artefacts carry no transactions to replay")
        if source == "truelayer-pending":
            # Complete-set snapshots are order-sensitive in both directions:
            # replaying an old one without the resolution pass resurrects
            # VOIDed pendings, and running the pass against an old set would
            # void newer pendings that are still live. The full rebuild
            # replays every snapshot in arrival order, which is the only
            # honest way to re-derive pending state.
            raise ValueError(
                "pending artefacts are complete-set snapshots and only replay "
                "correctly in arrival order - run 'Rebuild from raw' instead"
            )
        defaults = _starling_defaults(
            store.connection.execute(
                "SELECT source, payload FROM raw_artefacts WHERE source = 'starling-accounts'"
            ).fetchall()
        )
        account_ref = resolve_artefact_ref(row, _account_map(store), defaults)
        transactions = parse_artefact_transactions(
            source, row["payload"], account_ref, str(row["digest"])
        )
        if source == MANUAL_SOURCE:
            # A withdrawn entry reads into no row, however it is replayed.
            retracted = withdrawn_entry_ids(
                (str(r["source"]), r["payload"])
                for r in store.connection.execute(
                    "SELECT source, payload FROM raw_artefacts WHERE account_ref = ?",
                    (account_ref,),
                )
            )
            transactions = [t for t in transactions if t.source_id not in retracted]
        before = store.counts().get("transactions", 0)
        if transactions:
            reconcile_batch(
                store,
                transactions,
                digest=str(row["digest"]),
                summary=ImportSummary(artefact_new=False),
                space_blind=families_of(store, _account_map(store)).blind_in,
            )
            void_declined_items(store)
            fold_space_copies(store, _account_map(store))
            fold_same_money(store, _account_map(store))
            settle_review_flags(store)
            recheck_protections(store)
        after = store.counts().get("transactions", 0)
    return (
        f"replayed {source} for {account_ref}: {len(transactions)} parsed, "
        f"{after - before} new row(s) - the matcher absorbed the rest"
    )


def queue_actual_prune(
    db_path: Path,
    clear_empty: Mapping[str, int] | None = None,
    confirmed: Mapping[str, int] | None = None,
) -> str:
    """Queue the audit's action arm: remove rows in Actual that carry our
    imported ids but are no longer in the expected payload - stale copies
    of pendings that later VOIDed or superseded. Provably ours only.

    A request that clears named accounts carries only their bindings, so
    pressing one account's clearing form can never prune another account.
    """
    from .export.actual_push import build_prune_envelope, queue_push

    if not actual_configured():
        return NothingQueued(ACTUAL_NOT_CONFIGURED)
    held_up = _held_up(db_path)
    if held_up is not None:
        return held_up
    settle_emptied_budgets_for(db_path)
    bindings = _actual_bindings()
    if clear_empty:
        bindings = [b for b in bindings if b.actual_account_id in clear_empty]
    if not bindings:
        return "no Actual-bound accounts to prune - push first."
    with Store(db_path) as store:
        envelope = build_prune_envelope(
            store,
            bindings,
            clear_empty=clear_empty,
            confirmed=confirmed,
            families=families_of(store, _account_map(store)),
        )
    queued = queue_push(envelope, _actual_dir(db_path), prefix="prune")
    raw_accounts = envelope.get("accounts")
    count = len(raw_accounts) if isinstance(raw_accounts, dict) else 0
    return (
        f"queued {queued.name}: pruning orphaned imports across "
        f"{plural(count, 'bound account')} - only rows carrying our imported ids are ever "
        "touched"
    )


def queue_actual_align(
    db_path: Path, scope: Mapping[str, str], confirmed: Mapping[str, int]
) -> str:
    """Queue the one job that brings Actual into line: push, audit, removal, push, audit.

    `scope` and `confirmed` are what the removal step may take and the ceiling it re-counts
    against, as `web_prune.align_plan` judged them from the newest audit. Raises ValueError,
    in a sentence for the page, when it will not queue. Unlike a push it raises rather than
    returning a sentence, because the page must not report a refusal as a queued job.

    Refused while any other request is queued or being worked on, as an empty is: the scope
    was judged from an audit taken before them, and a push or removal ahead of this job would
    change what that audit described.
    """
    from .export.actual_push import (
        build_align_envelope,
        drop_conflicting_bindings,
        empty_pending_note,
        merge_pending_bindings,
        queue_push,
        queued_requests,
    )

    if not actual_configured():
        raise ValueError(ACTUAL_NOT_CONFIGURED)
    busy = rebuild_in_progress_note(db_path)
    if busy:
        raise ValueError(busy)
    map_path_env = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
    if not map_path_env:
        raise ValueError("Set OBDI_ACCOUNT_MAP to the account map path - nothing queued.")
    actual_dir = _actual_dir(db_path)
    settle_emptied_budgets_for(db_path)
    pending = empty_pending_note(actual_dir)
    if pending:
        raise ValueError(pending)
    waiting = queued_requests(actual_dir)
    if waiting:
        raise ValueError(
            f"{plural(len(waiting), 'request')} to the process that applies requests "
            f"to Actual {agree(len(waiting), 'is')} queued or being worked on "
            f"({', '.join(sorted(str(w.get('kind', '')) for w in waiting))}). "
            "Nothing was queued: wait for them to finish, then audit again and press again."
        )
    merge_pending_bindings(Path(map_path_env), actual_dir)
    drop_conflicting_bindings(Path(map_path_env))
    bindings = _actual_bindings()
    if not bindings:
        raise ValueError("no Actual-bound accounts - push first. Nothing was queued.")
    from .ingest.labels import collect_display_labels

    connection_ids: list[str] = []
    store_path_env = os.getenv("OBDI_CONNECTION_STORE", "").strip()
    if store_path_env:
        with contextlib.suppress(OSError, ValueError):
            connection_ids = sorted(ConnectionStore(store_path_env).load())
    with Store(db_path) as store:
        account_map = _account_map(store)
        envelope = build_align_envelope(
            store,
            bindings,
            collect_display_labels(store, account_map, connection_ids),
            scope=scope,
            confirmed=confirmed,
            named_canonicals=_named_canonicals(Path(map_path_env)),
            families=families_of(store, account_map),
        )
    queued = queue_push(envelope, actual_dir, prefix="align")
    raw_accounts = envelope.get("accounts")
    count = len(raw_accounts) if isinstance(raw_accounts, dict) else 0
    return (
        f"queued {queued.name}: {plural(count, 'bound account')}; the removal step may touch "
        f"{len(scope)} of them, and only rows carrying obdi's own imported ids"
    )


def _named_canonicals(map_path: Path) -> set[str]:
    """The canonical accounts a person has named in the account map, for provisioning."""
    named: set[str] = set()
    with contextlib.suppress(OSError, ValueError):
        raw_map = json.loads(map_path.read_text(encoding="utf-8"))
        raw_bind = raw_map.get("bindings", []) if isinstance(raw_map, dict) else []
        named = {
            str(b.get("canonical_id"))
            for b in raw_bind
            if isinstance(b, dict) and b.get("canonical_id")
        }
    return named


def queue_actual_empty(db_path: Path, shown: Mapping[str, int]) -> str:
    """Queue the emptying of the whole Actual budget.

    `shown` is what the person was shown, Actual account id -> rows, and is
    the applier's ceiling. Raises ValueError, in a sentence for the page, when
    it will not queue: nothing else may be reading or changing the budget while
    every account in it is deleted, and a rebuild that is replaying the store
    is the thing a push after the empty would read.
    """
    from .export.actual_push import build_empty_envelope, queue_push, queued_requests

    if not actual_configured():
        raise ValueError(ACTUAL_NOT_CONFIGURED)
    busy = rebuild_in_progress_note(db_path)
    if busy:
        raise ValueError(busy)
    actual_dir = _actual_dir(db_path)
    waiting = queued_requests(actual_dir)
    if waiting:
        raise ValueError(
            f"{plural(len(waiting), 'request')} to the process that applies requests "
            f"to Actual {agree(len(waiting), 'is')} queued or being worked on "
            f"({', '.join(sorted(str(w.get('kind', '')) for w in waiting))}). "
            "Nothing was queued: wait for them to finish, then press again."
        )
    if not shown:
        raise ValueError("No accounts to empty - nothing queued.")
    queued = queue_push(build_empty_envelope(shown), actual_dir, prefix="empty")
    return (
        f"queued {queued.name}: emptying {plural(len(shown), 'account')} holding "
        f"{plural(sum(shown.values()), 'row')} in Actual"
    )


def settle_emptied_budgets_for(db_path: Path) -> int | None:
    """Forget the Actual links a complete empty has made dead; see
    `settle_emptied_budgets`, which owns the rule. Called wherever the links
    are about to be read or shown, so no consumer sees them before this ran."""
    from .export.actual_push import settle_emptied_budgets

    map_path = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
    if not map_path:
        return None
    return settle_emptied_budgets(Path(map_path), _actual_dir(db_path))


def queue_actual_marker(db_path: Path) -> str:
    """Ask the applier to write the sync marker, and nothing else.

    Not refused while a rebuild is replaying the store, unlike a push, audit,
    or prune: those read or move store rows, which a rebuild leaves half
    populated, whereas this request carries none and the marker it writes names
    only the time of the write.
    """
    from .export.actual_push import build_marker_envelope, queue_push, waiting_of_kind

    if not actual_configured():
        return NothingQueued(ACTUAL_NOT_CONFIGURED)
    envelope = build_marker_envelope()
    waiting = waiting_of_kind(envelope, _actual_dir(db_path), "marker")
    if waiting.identical is not None:
        # Every marker request is the same envelope, so a second would only rename the marker
        # again, a moment later, to the time the first would already have written.
        return NothingQueued(
            f"Nothing queued: a sync marker request ({waiting.identical}) is already waiting "
            "for the applier."
        )
    queued = queue_push(envelope, _actual_dir(db_path), prefix="marker")
    return f"queued {queued.name}: the sync marker will be renamed to the time it is written"


def queue_actual_categories(db_path: Path, confirmed: int | None) -> str:
    """Ask the applier what categories Actual would take from obdi (`confirmed` None), or to set
    them where no more than `confirmed` transactions would change. Only ever from a press."""
    from .export.actual_push import build_categories_envelope, queue_push, waiting_of_kind

    if not actual_configured():
        return NothingQueued(ACTUAL_NOT_CONFIGURED)
    held_up = _held_up(db_path)
    if held_up is not None:
        return held_up
    bindings = _actual_bindings()
    if not bindings:
        return NothingQueued("Nothing queued: no account is linked to Actual yet - push first.")
    with Store(db_path) as store:
        envelope = build_categories_envelope(store, bindings, confirmed=confirmed)
    actual_dir = _actual_dir(db_path)
    waiting = waiting_of_kind(envelope, actual_dir, "categories")
    if waiting.identical is not None:
        return NothingQueued(
            f"Nothing queued: the same request ({waiting.identical}) is already waiting."
        )
    queued = queue_push(envelope, actual_dir, prefix="categories")
    if confirmed is None:
        return f"queued {queued.name}: Actual is read and nothing in it changes"
    return f"queued {queued.name}: up to {plural(confirmed, 'transaction')} in Actual may change"


def queue_actual_audit(db_path: Path) -> str:
    """Ask the applier to read Actual back and report differences.

    Read-only on both sides: the envelope carries what obdi believes each
    bound account holds, the applier partitions what is actually there
    (present / missing / orphaned / yours / diverged) and answers with a
    result file the page renders. Nothing is changed in Actual or in the store.

    The one thing written is obdi's own record of links: an account a push has just created
    in Actual is linked only in the file the applying process left, until something merges
    it. A push merges it, and so does this, because an audit pressed between the push that
    created two accounts and the push after it reported both as differing, "not bound to an
    obdi account", when each was exactly as the push had made it.
    """
    from .export.actual_push import (
        build_audit_envelope,
        drop_conflicting_bindings,
        merge_pending_bindings,
        queue_push,
        waiting_of_kind,
    )

    if not actual_configured():
        return NothingQueued(ACTUAL_NOT_CONFIGURED)
    held_up = _held_up(db_path)
    if held_up is not None:
        return held_up
    settle_emptied_budgets_for(db_path)
    map_path_env = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
    if map_path_env:
        merge_pending_bindings(Path(map_path_env), _actual_dir(db_path))
        drop_conflicting_bindings(Path(map_path_env))
    bindings = _actual_bindings()
    if not bindings:
        return NothingQueued("Nothing queued: no Actual-bound accounts to audit - push first.")
    named: set[str] = set()
    map_path = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
    if map_path and Path(map_path).is_file():
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(Path(map_path).read_text(encoding="utf-8"))
            named = {
                str(b.get("canonical_id"))
                for b in raw.get("bindings", [])
                if isinstance(b, dict) and b.get("canonical_id")
            }
    with Store(db_path) as store:
        envelope = build_audit_envelope(
            store, bindings, families=families_of(store, _account_map(store))
        )
        account_ids = {
            str(row[0])
            for row in store.connection.execute("SELECT DISTINCT account_id FROM transactions")
        }
    waiting = waiting_of_kind(envelope, _actual_dir(db_path), "audit")
    if waiting.identical is not None:
        return NothingQueued(
            f"Nothing queued: an identical audit ({waiting.identical}) is already waiting "
            "for the applier."
        )
    queued = queue_push(envelope, _actual_dir(db_path), prefix="audit")
    raw_accounts = envelope.get("accounts")
    count = len(raw_accounts) if isinstance(raw_accounts, dict) else 0
    # The audit can only read accounts that EXIST in Actual; saying what
    # was skipped and why turns "auditing 7" from a mystery number into
    # the whole picture. Named-but-unprovisioned accounts gain an Actual
    # counterpart on the next push; unnamed ones need a name first.
    bound = {binding.canonical_id for binding in bindings}
    awaiting = len((named | {a for a in account_ids if ":" not in a}) - bound)
    unnamed = len({a for a in account_ids if ":" in a})
    return (
        f"queued {queued.name}: auditing {plural(count, 'Actual-bound account')}; "
        f"not auditable yet: {awaiting} named awaiting provisioning "
        f"(next push creates them), {unnamed} unnamed (bind first)"
    )


def _alert(db_path: Path) -> int:
    from .read.alerts import DERIVED_FINDING_PREFIXES, process, send_heartbeat, send_ntfy

    began_held = hold_for(db_path)
    findings = collect_alert_findings(db_path)
    state_path = Path(
        os.getenv("OBDI_ALERT_STATE", "").strip() or Path(db_path).with_name("alert-state.json")
    )
    ntfy_url = read_secret("OBDI_NTFY_URL", required=False)
    if ntfy_url:

        def deliver(message: str) -> bool:
            return send_ntfy(ntfy_url, message)
    else:
        # No channel configured: the edge protocol still runs so state
        # stays truthful, and the "send" is the process log itself.
        def deliver(message: str) -> bool:
            print(f"alert (no OBDI_NTFY_URL configured): {message}")
            return True

    # Asked on both sides of the collection: a rebuild that began or ended while it ran leaves
    # the findings of one side missing, and a missing finding must not read as a cleared one.
    hold = began_held or hold_for(db_path)
    delivered = process(
        findings,
        state_path,
        deliver,
        deferred=DERIVED_FINDING_PREFIXES if hold is not None else (),
    )
    if hold is not None:
        print(
            "alert: deferred every finding read from the derived layer (stale and silent feeds, "
            "shared identities, protected spans, a refused push build) - "
            f"{hold.sentence()} Findings that do not read it were still sent."
        )
    for finding in findings:
        print(finding.message)
    if not findings:
        print("no findings")
    if delivered:
        print(f"{len(delivered)} notification(s) sent")
    # The dead-man half: alert runs LAST in the scheduler cycle, so this
    # ping means the whole cycle completed. Its absence is the one signal
    # this process cannot send about itself.
    heartbeat_url = read_secret("OBDI_HEARTBEAT_URL", required=False)
    if heartbeat_url:
        send_heartbeat(heartbeat_url)
    return 0


def _pair_transfers(db_path: Path) -> int:
    with Store(db_path) as store:
        confirmed = pair_transfers_across_store(store, _account_map(store))
        # The scheduled cycle's pairing step follows every pull, and `pull.py` is not where a
        # post-batch check belongs, so this is where a pull's effect on a protection is recorded.
        recheck_protections(store)
        unconfirmed = unconfirmed_transfers(store)
    print(f"confirmed {confirmed} internal transfer pair(s)")
    if unconfirmed:
        # An unpaired claim means the opposite side is missing, so the
        # transfer is being excluded from spending on the provider's word
        # alone. Usually an account or savings space not yet ingested.
        accounts = sorted({t.account_id for t in unconfirmed})
        print(
            f"\n{len(unconfirmed)} marked internal by their provider but never paired, "
            f"in: {', '.join(accounts)}"
        )
        print("The other side is missing - is every account and space ingested and bound?")
    return 0


def _push_actual(db_path: Path, step: StepHandle | None = None) -> int:
    try:
        print(queue_actual_push(db_path))
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        if step is not None:
            step.failed_with(exc)
        return 2
    return 0


def _replay(db_path: Path, out: Path | None) -> int:
    bindings = _actual_bindings()
    if not bindings:
        print(
            "No Actual account bindings found. Add an 'actual' section to the file "
            "named by OBDI_ACCOUNT_MAP - see docs/accounts.example.json.",
            file=sys.stderr,
        )
        return 2

    from .export.actual_push import opening_balances, transactions_to_push
    from .verify.clearing import cleared_entity_ids

    with Store(db_path) as store:
        transactions = transactions_to_push(store)
        pairs = store.confirmed_transfer_pairs()
        openings = opening_balances(
            store, bindings, families=families_of(store, _account_map(store))
        )
        cleared = cleared_entity_ids(store)

    payload = build_payload(transactions, bindings, openings, cleared)
    missing = unbound_accounts(transactions, bindings)

    # The envelope shape, so the manual apply links transfers exactly as
    # the queued push does; the flat map alone would leave each pair as two
    # ordinary rows.
    rendered = json.dumps(
        {
            "version": ENVELOPE_VERSION,
            "provision": [],
            "accounts": payload,
            "transfers": build_transfer_pairs(transactions, bindings, pairs),
            "opening_balances": build_opening_entries(bindings, openings),
        },
        indent=2,
    )
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(rendered, encoding="utf-8")
        counts = ", ".join(f"{account}: {len(rows)}" for account, rows in sorted(payload.items()))
        print(f"Wrote {out} ({counts or 'nothing to import'})")
    else:
        print(rendered)

    if missing:
        # An account quietly absent from a budget looks like missing spending,
        # so the gap is named rather than left to be noticed.
        print(
            "\nNot replayed - no Actual account bound for: " + ", ".join(missing),
            file=sys.stderr,
        )
    return 0


def _value(args: argparse.Namespace, db_path: Path) -> int:
    """Record one observation.

    Amounts are taken as text and parsed through the money reader rather than
    as floats, so a command line typo is refused for the same reasons a bad
    statement figure is.
    """
    asset = Asset(asset_id=args.asset, kind=AssetKind(args.kind))
    try:
        value_minor = parse_amount(args.amount) if args.amount else None
        income_minor = parse_amount(args.annual_income) if args.annual_income else None
        unit_price = parse_amount(args.unit_price) if args.unit_price else None
        with Store(db_path) as store:
            record_observation(
                store,
                asset,
                observed_at=args.on,
                source=args.source,
                value_minor=value_minor,
                annual_income_minor=income_minor,
                units=args.units,
                unit_price_minor=unit_price,
                document_ref=args.document,
            )
    except DataError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"Recorded {args.asset} as at {args.on.isoformat()}.")
    return 0


def _evidence_aliases(ref: str) -> list[str]:
    """Every label this account's evidence may carry across vintages.

    Evidence used to be labelled with whatever the map said at landing
    time; since the normalisation it is born provider-qualified. Rather
    than rewriting history, every ref-filtered query accepts the whole
    alias set - the given key plus its counterpart(s) from the map - so
    both vintages stay queryable forever."""
    aliases = {ref}
    path = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
    if path and Path(path).is_file():
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            for binding in raw.get("bindings", []) if isinstance(raw, dict) else []:
                if not isinstance(binding, dict):
                    continue
                canonical = str(binding.get("canonical_id", ""))
                qualified = f"{binding.get('source', '')}:{binding.get('provider_account_id', '')}"
                if ref in (canonical, qualified):
                    aliases.update({canonical, qualified})
    return sorted(alias for alias in aliases if alias and alias != ":")


def _recorded_boundary(store: Store, connection_id: str, canonical: str) -> date | None:
    """The provider's history wall for this account, under any label it wore.

    A boundary is knowledge a refused probe PAID a provider request for, and
    it is keyed by whichever canonical name resolved at the moment it was
    recorded - so binding an account renames it out from under that key. Read
    through the same alias set every other ref-filtered query uses, or a bind
    orphans the wall and the extend rows go back to inviting someone to spend
    quota rediscovering it. The current name is consulted first: where both
    vintages carry a boundary, the one recorded under today's name is the
    better-informed answer.
    """
    aliases = [canonical] + [alias for alias in _evidence_aliases(canonical) if alias != canonical]
    for alias in aliases:
        value = store.provider_fact("truelayer", connection_id, f"history_boundary:{alias}")
        if value:
            return date.fromisoformat(value)
    return None


def _earliest_asked(store: Store, canonical: str) -> date | None:
    """How far back any landed window has ALREADY reached for this account.

    Read from the artefacts' recorded ranges, not from held transactions -
    the difference matters exactly when a window lands empty: the account has
    no data there, but the ask happened, and the next press should walk
    further back rather than re-asking the same span forever (observed live
    on an empty account whose +730 button never moved).

    Every NAME an artefact landed under, not the one on its row: empty
    bodies are byte-identical, so a dozen windows that each came back
    empty are one artefact, and the range each of them asked for survives
    only as the origin it landed under.
    """
    aliases = _evidence_aliases(canonical)
    placeholders = ", ".join("?" for _ in aliases)
    rows = store.connection.execute(
        # Only "?" placeholders are interpolated; the values themselves are
        # parameterised.
        "SELECT o.origin AS origin FROM raw_artefacts a "  # noqa: S608
        "JOIN artefact_origins o "
        "  ON o.digest = a.digest AND o.account_ref = a.account_ref "
        " AND o.source = a.source "
        f"WHERE a.account_ref IN ({placeholders}) "
        "AND a.source IN ('truelayer-booked', 'truelayer-card-booked', 'starling-feed')",
        aliases,
    ).fetchall()
    asked: list[date] = []
    for row in rows:
        query = parse_qs(urlparse(str(row["origin"])).query)
        # TrueLayer says from=, Starling says changesSince= - same edge.
        for value in query.get("from", []) + query.get("changesSince", []):
            try:
                asked.append(date.fromisoformat(value[:10]))
            except ValueError:
                continue
    return min(asked) if asked else None


def _latest_asked(store: Store, canonical: str) -> tuple[date | None, str]:
    """How RECENT the asked coverage runs, and when the last payload landed.

    The forward counterpart of _earliest_asked, and the honest freshness
    measure: the latest transaction date only says when money last moved,
    while the latest asked `to=` says how far the fetching has actually
    covered - the difference is exactly what goes invisible if the scheduler
    quietly stops for a week.

    Dated by the NAME's own first sighting rather than the artefact's
    fetched_at, and the two differ precisely in the case this measures: a
    rolling feed returning identical bytes day after day is one artefact
    holding the earliest fetch, while each day's ask is its own origin.
    An artefact with no recorded name still counts, by its own fetch.
    """
    aliases = _evidence_aliases(canonical)
    placeholders = ", ".join("?" for _ in aliases)
    rows = store.connection.execute(
        "SELECT COALESCE(o.origin, '') AS origin, "  # noqa: S608
        "COALESCE(o.first_seen_at, a.fetched_at) AS fetched_at, "
        "a.source AS source FROM raw_artefacts a "
        "LEFT JOIN artefact_origins o "
        "  ON o.digest = a.digest AND o.account_ref = a.account_ref "
        " AND o.source = a.source "
        f"WHERE a.account_ref IN ({placeholders}) "
        "AND a.source IN ('truelayer-booked', 'truelayer-card-booked', 'starling-feed')",
        aliases,
    ).fetchall()
    covered: date | None = None
    landed = ""
    for row in rows:
        query = parse_qs(urlparse(str(row["origin"])).query)
        candidates: list[date] = []
        for value in query.get("to", []):
            try:
                candidates.append(date.fromisoformat(value[:10]))
            except ValueError:
                continue
        if not candidates and str(row["source"]) == "starling-feed":
            # A changesSince feed has no upper bound: it covers up to the
            # moment it was fetched, so the fetch date IS the forward edge.
            with contextlib.suppress(ValueError):
                candidates.append(date.fromisoformat(str(row["fetched_at"])[:10]))
        for candidate in candidates:
            if covered is None or candidate > covered:
                covered = candidate
        if str(row["fetched_at"]) > landed:
            landed = str(row["fetched_at"])
    return covered, landed


def _asked_from(asked: Mapping[str, Coverage], canonical: str) -> date | None:
    """The oldest day any landed ask named for this account, if one is readable."""
    found = asked.get(canonical)
    return found.first if found is not None else None


def _holes_of(asked: Mapping[str, Coverage], canonical: str) -> tuple[Hole, ...]:
    found = asked.get(canonical)
    return found.holes if found is not None else ()


def extend_bounds(earliest: date | None, days: int, *, today: date) -> tuple[date, date]:
    """The window one extend press asks for.

    Walks back `days` from the earliest held transaction (or from today on a
    first press), with a one-day overlap so the boundary transaction merges
    rather than duplicates. The overlap must never push past today: proven
    live on an account holding nothing, where anchor-plus-one meant tomorrow
    and the provider refused the whole request as invalid_date_range.
    """
    anchor = earliest or today
    since = anchor - timedelta(days=days)
    until = min(anchor + timedelta(days=1), today)
    return since, until


def build_web_config(db_path: Path) -> WebConfig | None:
    """Everything the pages read, wired to a store - without serving it.

    SEPARATE FROM SERVING SO THE PAGES' DATA CAN BE TESTED. Every hook the
    interface reads is defined in here, and while this function also started
    the server there was no way to call one: a test could only reimplement the
    hook and assert against its own copy, which is a test of the copy. That is
    how a wrong denominator survived on the account page - the shape panel
    counted each merged payload once per sighting - until somebody read the
    rendered page and noticed.

    Returns None when the deployment is not configured enough to serve, having
    said which part is missing; the caller turns that into an exit code.
    """
    store_path = os.getenv("OBDI_CONNECTION_STORE", "").strip()
    if not store_path:
        print("Set OBDI_CONNECTION_STORE to the token store path.", file=sys.stderr)
        return None

    client_id = os.getenv("TRUELAYER_CLIENT_ID", "").strip()
    redirect_uri = os.getenv("TRUELAYER_REDIRECT_URI", "").strip()

    # A bank provider is optional. A half-configured one is not.
    #
    # Refusing to start without one was right while a bank feed was the only way
    # data arrived. It stopped being right once statements, manual entry and file
    # imports could carry a deployment on their own - and it made an instance that
    # deliberately holds no credentials impossible to run at all, which is most of
    # what a restore target or a synthetic environment IS. Validation of a provider
    # that IS configured is unchanged: see truelayer_readiness for why intent is
    # read from the identifiers rather than from the secret.
    readiness = truelayer_readiness()
    if readiness.state == "misconfigured":
        print(readiness.problem, file=sys.stderr)
        return None

    bank_authorisation = readiness.usable
    if not bank_authorisation:
        # Said out loud, at startup. A running instance with a capability switched
        # off must never be mistaken for a broken one, by a person or by a probe.
        print(
            "No bank provider is configured, so bank authorisation is unavailable. "
            "Everything that does not need one - statements, imports, matching, "
            "categorisation, coverage - is unaffected. Set TRUELAYER_CLIENT_ID, "
            "TRUELAYER_REDIRECT_URI and the client secret to enable it.",
            file=sys.stderr,
        )

    # Validated above, but not CACHED: the value passed on is a reader, so a
    # rotated secret takes effect at the next exchange with no restart. A merely
    # malformed one only warns, because the page's local duties (consent clocks,
    # reconnect links) owe nothing to an online-only credential.
    if bank_authorisation:
        startup_secret = read_secret("TRUELAYER_CLIENT_SECRET")
        for problem in shape_problems("TRUELAYER_CLIENT_SECRET", startup_secret):
            print(f"WARNING: the TrueLayer secret {problem}", file=sys.stderr)

    def current_secret() -> str:
        return read_secret("TRUELAYER_CLIENT_SECRET")

    def start_backfill(name: str, psu_ip: str | None = None) -> bool:
        """Fetch deep history immediately, in the background.

        A thread rather than inline: a two-year backfill across several accounts
        outlasts a browser's patience, and a timed-out page straight after a
        successful bank login reads as failure. The work must not depend on
        someone keeping the tab open.

        Daemon, so it never delays a shutdown. Errors go to the log rather than
        propagating: the connection is already saved by this point, and a failed
        fetch must not undo an authorisation that succeeded. It stays re-runnable
        by hand - only the deep window is at stake, which is precisely what makes
        starting it here rather than later worth the complexity.
        """

        status_path = db_path.parent / "backfill-status.json"

        def _status(**fields: object) -> None:
            write_status(status_path, name, **fields)

        def run() -> None:
            from .ingest import leases

            locks = leases.locks_dir(db_path)
            # A scheduled pull mid-cycle writes the same accounts; colliding
            # loses one of them to the unique index. Wait briefly - cycles
            # are short next to the SCA window - then take our own lease so
            # the scheduler, a second backfill and a stack update all defer.
            waited = 0
            while leases.held(locks, "pull-cycle") and waited < 60:
                time.sleep(5)
                waited += 5
            if not leases.acquire_exclusive(locks, "post-auth-backfill", "obdi-web", 900):
                _status(
                    state="done",
                    outcome="skipped: another post-auth backfill holds the "
                    "lease - not starting a second",
                )
                return
            try:
                _status(state="running", stage="backfill")
                # Carries the authoriser's address: they completed strong
                # customer authentication from it seconds ago, so this is the
                # one case where attended access is provable rather than
                # merely declared.
                _pull(name, db_path, None, deep=True, psu_ip=psu_ip, trigger="post-auth-backfill")
                # The pull landed a fresh accounts payload; compare it with
                # the previous one NOW, while the reconnect is the freshest
                # thing that happened. Drift recorded as facts, so the
                # homepage warns about the wrong bank or a changed account
                # subset instead of both passing silently.
                with Store(db_path) as store:
                    for finding in store.detect_reconnect_drift(name):
                        print(
                            f"reconnect drift on {name}: {finding}",
                            file=sys.stderr,
                        )
                        store.record_provider_fact("truelayer", name, "reconnect_drift", finding)
                # The five-minute window races from the moment of
                # authorisation, and a machine races better than thumbs on
                # a phone: walk EVERY account and card to its boundary NOW,
                # in the one attended moment deep history is reachable. The
                # manual buttons were the instrument era, when walls and
                # windows were unmeasured; the knowledge is banked, so the
                # ladder runs itself. Per-target it stops at the boundary
                # or the safety cap; ENTIRELY on sca_expired (the window is
                # spent) or rate_limited (the provider asked) - courtesy
                # first on banks whose manners are still unknown. The
                # buttons remain for continuing after the cap or a re-auth.
                with Store(db_path) as store:
                    ladder_targets = [
                        account["account_id"] for account in store.accounts_for_connection(name)
                    ] + [card["account_id"] for card in store.cards_for_connection(name)]
                _status(
                    state="running",
                    stage="ladder",
                    targets=len(ladder_targets),
                )
                for position, provider_ref in enumerate(ladder_targets, start=1):
                    # Renew per target: the lease must outlive the slowest
                    # rung while never surviving a crashed ladder for long.
                    leases.acquire(locks, "post-auth-backfill", "obdi-web", 900)
                    _status(
                        state="running",
                        stage="ladder",
                        targets=len(ladder_targets),
                        target=position,
                        working_on=provider_ref,
                    )

                    def one_step(step_days: int, _ref: str = provider_ref) -> str:
                        try:
                            return extend_window(
                                connection=name,
                                provider_ref=_ref,
                                days=step_days,
                                psu_ip=psu_ip,
                                trigger="post-auth-ladder",
                            )
                        except Exception as exc:
                            raise StepRefused(
                                str(getattr(exc, "code", "") or "error"),
                                str(exc),
                            ) from exc

                    try:
                        _transcript, outcome = walk_history(one_step)
                    except Exception as exc:
                        print(
                            f"ladder for {name}/{provider_ref} failed: {exc}",
                            file=sys.stderr,
                        )
                        continue
                    print(
                        f"post-auth ladder {name}/{provider_ref}: {outcome}",
                        file=sys.stderr,
                    )
                    if outcome in ("sca_expired", "rate_limited"):
                        break
                _status(state="done", outcome="completed")
            except Exception as exc:  # nothing may escape a thread
                print(f"backfill for {name} failed: {exc}", file=sys.stderr)
                _status(state="done", outcome=f"failed: {exc}")
            finally:
                leases.release(locks, "post-auth-backfill")

        threading.Thread(target=run, name=f"backfill-{name}", daemon=True).start()
        return True

    def preflight() -> list[str]:
        """Definite faults only. Inconclusive must not block a real journey.

        A shape problem or an explicit invalid_client from the provider will
        certainly fail the exchange, so stopping now saves a bank login. A
        network hiccup proves nothing and is let through - if the provider is
        genuinely unreachable, the redirect to it will say so harmlessly,
        with no code burnt.
        """
        try:
            concerns = list(shape_problems("TRUELAYER_CLIENT_SECRET", current_secret()))
        except SecretError as exc:
            return [str(exc)]
        concerns += [check.detail for check in live_checks() if not check.ok]
        return concerns

    def extendables() -> list[ExtendableAccount]:
        """Provider accounts and how far their held history reaches.

        Names come from the landed accounts artefacts - layer 0, no API call -
        and the reach is computed per provider account through the account map,
        so bound and unbound accounts both list correctly.
        """
        found = []
        with Store(db_path) as store:
            account_map = _account_map(store)
            reaches = store.earliest_sighted("truelayer")
            connections = ConnectionStore(store_path).in_use()
            asked = coverage_by_account(
                store, canonical_resolver(account_map), datetime.now(UTC).date()
            )
            for connection_id in sorted(connections):
                target = connections[connection_id]
                window_fact = store.provider_fact("truelayer", connection_id, "sca_window_minutes")
                refusal_seen = (
                    store.connection.execute(
                        "SELECT COUNT(*) FROM fetch_attempts "
                        "WHERE connection_id = ? AND error_code = 'sca_exceeded' "
                        "AND attempted_at > ?",
                        (connection_id, target.created_at),
                    ).fetchone()[0]
                    > 0
                )
                note = sca_note(
                    authorised_at=(
                        datetime.fromisoformat(target.created_at) if target.created_at else None
                    ),
                    window_minutes=int(window_fact) if window_fact else None,
                    refusal_seen=refusal_seen,
                )
                for account in store.accounts_for_connection(connection_id):
                    canonical = account_map.resolve("truelayer", account["account_id"])
                    covered_to, last_landed = _latest_asked(store, canonical)
                    found.append(
                        ExtendableAccount(
                            connection=connection_id,
                            provider_ref=account["account_id"],
                            display=f"{account['display_name']} "
                            f"({account['account_type'] or 'account'})",
                            earliest=reaches.get(canonical),
                            probed_back_to=_earliest_asked(store, canonical),
                            auth_note=note,
                            boundary=_recorded_boundary(store, connection_id, canonical),
                            canonical=canonical,
                            unbound=canonical.startswith("truelayer:"),
                            covered_to=covered_to,
                            last_landed=last_landed,
                            covered_from=_asked_from(asked, canonical),
                            holes=_holes_of(asked, canonical),
                        )
                    )
                # Cards join the extend rows with the same buttons: the
                # card side of every payment must be walkable as deep as
                # the account side, or transfer pairing manufactures
                # orphans forever. Whether /cards honours offset windows
                # at all is exactly what pressing these will measure.
                for card in store.cards_for_connection(connection_id):
                    canonical = account_map.resolve("truelayer", card["account_id"])
                    covered_to, last_landed = _latest_asked(store, canonical)
                    suffix = (
                        f"{card['card_type'] or 'card'} card ...{card['partial_card_number']}"
                        if card["partial_card_number"]
                        else f"{card['card_type'] or 'card'} card"
                    )
                    found.append(
                        ExtendableAccount(
                            connection=connection_id,
                            provider_ref=card["account_id"],
                            display=f"{card['display_name']} ({suffix})",
                            earliest=reaches.get(canonical),
                            probed_back_to=_earliest_asked(store, canonical),
                            auth_note=note,
                            boundary=_recorded_boundary(store, connection_id, canonical),
                            canonical=canonical,
                            unbound=canonical.startswith("truelayer:"),
                            covered_to=covered_to,
                            last_landed=last_landed,
                            covered_from=_asked_from(asked, canonical),
                            holes=_holes_of(asked, canonical),
                        )
                    )
        return found

    def extend_window(
        *,
        connection: str,
        provider_ref: str,
        days: int,
        psu_ip: str | None,
        trigger: str = "web-extend",
    ) -> str:
        """One backward step: fetch the window just beyond what is held.

        Walks from the current earliest (or today, on a first press) back by
        `days`, with a one-day overlap so the boundary transaction merges
        rather than duplicates. Whether the provider grants offset windows at
        all is exactly what pressing the button measures - a refusal surfaces
        with the provider's own reason.
        """
        connections = ConnectionStore(store_path).load()
        target = connections.get(connection)
        if target is None:
            raise RuntimeError(f"no connection named {connection!r}")

        with Store(db_path) as store:
            account_map = _account_map(store)
            canonical = account_map.resolve("truelayer", provider_ref)
            reached = store.earliest_sighted("truelayer").get(canonical)
            probed = _earliest_asked(store, canonical)
        # The anchor is the further-back of held data and already-asked
        # windows, so an empty account still walks backward press by press.
        candidates = [d for d in (reached, probed) if d]
        window_since, window_until = extend_bounds(
            min(candidates) if candidates else None, days, today=datetime.now(UTC).date()
        )

        try:
            with Store(db_path) as store:
                result = pull_truelayer(
                    store,
                    target,
                    client_id=client_id,
                    client_secret=current_secret(),
                    connection_store=ConnectionStore(store_path),
                    account_map=account_map,
                    since=window_since,
                    until=window_until,
                    only_account=provider_ref,
                    psu_ip=psu_ip,
                    trigger=trigger,
                    finishers=landing_finishers(),
                )
        except Exception as exc:
            # Half the diagnosis is what was asked: a refused "since
            # 2011-04-12" locates the boundary, a bare refusal locates
            # nothing. Attach it for the error page to state.
            with contextlib.suppress(Exception):
                exc.asked_window = (  # type: ignore[attr-defined]
                    f"since {window_since} until {window_until} ({days} day step)"
                )
            # A refused 1-day step IS the boundary: the reach we already have
            # is as far as this provider will go. Recorded so the page can
            # de-emphasise further probing instead of encouraging it forever.
            if getattr(exc, "code", "") == "invalid_date_range" and days == 1:
                anchor = min(candidates) if candidates else datetime.now(UTC).date()
                with Store(db_path) as store:
                    store.record_provider_fact(
                        "truelayer",
                        connection,
                        f"history_boundary:{canonical}",
                        anchor.isoformat(),
                    )
            raise
        return (
            f"asked {window_since} .. {window_until}: {result.describe()}. "
            f"History for this account now reaches back to at least {window_since} "
            "if the provider granted the window - press again to walk further."
        )

    def bind_account(provider_ref: str, canonical: str) -> str:
        return bind_to_canonical(db_path, provider_ref, canonical)

    def provider_knowledge() -> list[dict[str, object]]:
        """Everything the pulls have LEARNT, per connection - the empirical
        record that makes a stricter bank visible as different numbers
        rather than a surprise."""
        with Store(db_path) as store:
            rows = store.connection.execute(
                "SELECT connection_id, fact, value, observed_at "
                "FROM provider_facts WHERE source = 'truelayer' "
                "ORDER BY connection_id, fact"
            ).fetchall()
        return [dict(r) for r in rows]

    def account_shape(ref: str) -> dict[str, object] | None:
        """The merged layer summarised the same way an artefact payload is.

        More useful than a dozen overlapping artefacts for the same account:
        this is what the store BELIEVES after matching, in one table.
        Phase-timed because the page hit 45s on the largest account with
        every individually-suspected hook measuring fast in isolation -
        when hypotheses run out, the page itself must name its cost.
        """
        import time as _time

        from .ingest.rawview import summarise

        timings: list[tuple[str, float]] = []

        def _timed_phase(name: str, began: float) -> float:
            now = _time.perf_counter()
            timings.append((name, now - began))
            return now

        mark = _time.perf_counter()
        with Store(db_path) as store:
            # TWO VIEWS, deliberately, because this panel answers two questions
            # and they have different denominators. The SHAPE is of the merged
            # layer, which the page says it is, so it is computed over merged
            # rows - one item per transaction. The SOURCE LIST is a per-sighting
            # question ("which pipes contributed"), and the merged row's source
            # is last-writer-wins, so that comes from the sighting view.
            #
            # Shaping over sightings instead counted every merged payload once
            # per source that saw it: 137 items over 70 distinct payloads for
            # one account, so every field's count was inflated and an item
            # carried one source's NAME beside another's verbatim record. It is
            # also strictly more work on a page that once took 45 seconds.
            merged = store.all_transactions()
            sighted = store.transactions_by_sighting()
        mark = _timed_phase("reports", mark)
        rows = [t for t in merged if t.account_id == ref]
        contributing = sorted({t.source for t in sighted if t.account_id == ref})
        if not rows:
            return None
        items = []
        for t in rows:
            item: dict[str, object] = {
                "amount": t.amount_minor / 100,
                "currency": t.currency,
                "value_date": t.value_date.isoformat(),
                "description": t.description,
                "source": t.source,
                "status": str(t.status),
                "tier": str(t.tier),
                "internal_transfer": t.is_internal_transfer,
                "transfer_confirmed": t.transfer_confirmed,
            }
            # The provider's verbatim record rides on every merged row for
            # provenance - surfacing it here (prefixed) is what keeps
            # running_balance, provider categories and the rest visible at
            # the merged level, not only down in the raw artefacts.
            if isinstance(t.raw, dict):
                for key, value in t.raw.items():
                    item[f"provider.{key}"] = value
            items.append(item)
        payload = json.dumps({"results": items}).encode()
        mark = _timed_phase("items+json", mark)
        details: dict[str, object] = {}
        with Store(db_path) as store:
            account_map = _account_map(store)
            for connection_id in sorted(ConnectionStore(store_path).load()):
                for account in store.accounts_for_connection(connection_id):
                    canonical = account_map.resolve("truelayer", account["account_id"])
                    if canonical == ref:
                        details = {
                            "display_name": account["display_name"],
                            "account_type": account["account_type"],
                            "connection": connection_id,
                            "provider_ref": account["account_id"],
                        }
        mark = _timed_phase("connection-details", mark)
        from .ingest.labels import collect_feeder_labels

        with Store(db_path) as store:
            breakdown = store.source_breakdown(ref)
            mark = _timed_phase("source-breakdown", mark)
            feeder_labels = collect_feeder_labels(store, sorted(ConnectionStore(store_path).load()))
        mark = _timed_phase("feeder-labels", mark)
        feeders = breakdown.get("by_feeder")
        for entry in feeders if isinstance(feeders, list) else []:
            if isinstance(entry, dict):
                raw_ref = str(entry.get("feeder", ""))
                entry["label"] = feeder_labels.get(raw_ref, raw_ref or "(not recorded)")
        shape_summary = summarise(payload, "application/json")
        _timed_phase("summarise", mark)
        return {
            "ref": ref,
            # The headline is transactions, never sightings - a payment
            # seen by two pipes is one payment.
            "count": breakdown.get("transactions", len(rows)),
            # From the sightings, not from `rows`: a merged row keeps one
            # source, so counting them here would report a single pipe for an
            # account two pipes cover.
            "sources": contributing,
            "breakdown": breakdown,
            "summary": shape_summary,
            "details": details,
            "timings": [f"{name} {seconds:.2f}s" for name, seconds in timings],
        }

    def account_feeders() -> dict[str, list[str]]:
        """canonical -> the provider refs bound to it, from the map.

        More than one feeder is legitimate (a CSV import and an API feed
        of the same real account) - but three Starling refs feeding one
        Space was the invisible mis-config behind the reassembling blob,
        and it must be readable on the page."""
        path = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
        if not path or not Path(path).is_file():
            return {}
        feeders: dict[str, list[str]] = {}
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            for binding in raw.get("bindings", []) if isinstance(raw, dict) else []:
                if not isinstance(binding, dict):
                    continue
                canonical = str(binding.get("canonical_id", ""))
                source = str(binding.get("source", ""))
                ref = str(binding.get("provider_account_id", ""))
                if canonical and source and ref:
                    feeders.setdefault(canonical, []).append(f"{source}:{ref}")
        return {c: sorted(refs) for c, refs in feeders.items()}

    def provider_labels() -> dict[str, str]:
        """The names the providers gave canonical refs, from layer 0 alone.

        RAW INPUT to `account_names` and used nowhere else: a page that asked for these alone
        ignored the label he declared. `account_names` below is the only way a hook or a page
        reaches an account's name.

        The providers have been TELLING us the names since the first pull -
        TrueLayer's display_name, Starling's account and Space names - all
        landed as evidence. Refusing to show them, and printing opaque ids
        instead, was a page defect, not a data gap. Defaults aggregate the
        provider's name with the connection; binding an account to a chosen
        canonical name remains the override mechanism on top.
        """
        labels: dict[str, str] = {}
        with Store(db_path) as store:
            account_map = _account_map(store)
            store_path_env = os.getenv("OBDI_CONNECTION_STORE", "").strip()
            if store_path_env:
                with contextlib.suppress(OSError, ValueError):
                    for connection_id in sorted(ConnectionStore(store_path_env).load()):
                        for account in store.accounts_for_connection(connection_id):
                            canonical = account_map.resolve("truelayer", account["account_id"])
                            labels[canonical] = f"{account['display_name']} ({connection_id})"
            row = store.connection.execute(
                "SELECT payload FROM raw_artefacts WHERE source = 'starling-accounts' "
                "ORDER BY fetched_at DESC LIMIT 1"
            ).fetchone()
            if row is not None:
                with contextlib.suppress(ValueError):
                    decoded = json.loads(row["payload"])
                    raw = decoded.get("accounts") if isinstance(decoded, dict) else None
                    for account in raw if isinstance(raw, list) else []:
                        if not isinstance(account, dict):
                            continue
                        uid = str(account.get("accountUid", ""))
                        name = str(account.get("name", "") or "account")
                        if uid:
                            canonical = account_map.resolve("starling", uid)
                            labels[canonical] = f"{name} (starling)"
                            # The default category holds the account's own
                            # feed, so it inherits the account's name.
                            default_cat = str(account.get("defaultCategory", ""))
                            if default_cat:
                                labels[account_map.resolve("starling", default_cat)] = (
                                    f"{name} (starling)"
                                )
            for row in store.connection.execute(
                "SELECT payload FROM raw_artefacts WHERE source = 'starling-spaces' "
                "ORDER BY fetched_at ASC"
            ).fetchall():
                with contextlib.suppress(ValueError):
                    decoded = json.loads(row["payload"])
                    raw = decoded.get("savingsGoals") if isinstance(decoded, dict) else None
                    for goal in raw if isinstance(raw, list) else []:
                        if not isinstance(goal, dict):
                            continue
                        uid = str(goal.get("savingsGoalUid", ""))
                        name = str(goal.get("name", "") or "space")
                        if uid:
                            labels[account_map.resolve("starling", uid)] = (
                                f"{name} (starling space)"
                            )
        return labels

    def account_names(store: Store | None = None) -> AccountsShown:
        """Every account as a page shows it: the one place the hooks reach a name.

        A provider scan that fails leaves the declared accounts, named as ever: a name is a
        convenience, and no page may depend on the scan succeeding. `store` is the caller's own,
        where it already holds one open.
        """
        try:
            provider = provider_labels()
        except Exception:
            provider = {}
        if store is not None:
            return accounts_shown(provider, store.declared_accounts())
        with Store(db_path) as opened:
            return accounts_shown(provider, opened.declared_accounts())

    def pinned_providers(name: str) -> str | None:
        """The provider id this connection ALREADY goes through, for pinning
        the bank picker on reconnects.

        The id comes from the landed accounts payload - the provider's own
        claim about itself - so a reconnect for "halifax" shows Halifax, not
        a picker where the wrong bank is one tap away. New connections (no
        landed accounts yet) return None and get the full picker. If the
        pinned id were ever wrong the picker shows empty and the person
        backs out - nothing is burned before the bank login itself.
        """
        with Store(db_path) as store:
            ids = {
                account.get("provider_id", "")
                for account in store.accounts_for_connection(name)
                if account.get("provider_id")
            }
        if len(ids) == 1:
            return ids.pop()
        return None

    def preview_upload(payload: bytes, filename: str, account: str) -> dict[str, object]:
        """Parse without landing: what IS this file, before anything commits.

        The preview must not write - a wrong file inspected costs nothing.
        The destination is chosen BEFORE the upload, which is what makes
        the strongest check possible at preview time: the file compared
        against what that account already holds from OTHER sources, over
        the period they share - the only external truth available to a
        file with no balance column, now visible before anything lands.
        """
        from .ingest.parsers.uk_banks import detect
        from .ingest.pipeline import claimed_window_note, dates_cannot_confirm_format

        parser = detect(payload)
        rows = list(parser.parse(payload, account_id=account))
        sample = [
            {
                "date": r.value_date.isoformat(),
                "amount": f"{r.amount_minor / 100:.2f}",
                "description": r.description[:60],
            }
            for r in rows[:5]
        ]
        ambiguous = dates_cannot_confirm_format([r.value_date for r in rows])
        from .ingest.verification import verify_export
        from .verify.coverage import agreements

        # This file versus every OTHER source of the same account - held
        # rows of the file's own source in THIS account are excluded, or a
        # re-upload of a period already imported would be compared against
        # itself. Other accounts' rows stay in: they are the sibling pool
        # that lets a disagreement be attributed to a space the other
        # source filed the movement under.
        with Store(db_path) as store:
            sightings = store.transactions_by_sighting()
            account_map = _account_map(store)
        own_held = [t for t in sightings if t.account_id == account and t.source == parser.source]
        held = [t for t in sightings if not (t.account_id == account and t.source == parser.source)]
        found = agreements(held + rows, sibling_accounts=account_map.accounts_by_source())
        agreement_preview: list[object] = [
            agreement.outline()
            for agreement in found
            if agreement.account_id == account
            and parser.source in (agreement.left, agreement.right)
        ] or [
            "no other source covers this account over this period yet - "
            "the file stands alone, uncorroborated"
        ]
        # The wrong-destination signal, read from the reconciliation just
        # run: most of this file's rows matching rows a witness filed under
        # OTHER accounts means the chosen destination is probably a
        # mis-tap - the class that put three statement chunks in a Space.
        doubt = destination_doubt(found, source=parser.source, account=account)
        # The registry's lifecycle guard: rows outside the account's
        # declared open window have to explain themselves. Only speaks
        # where a human declared the dates it checks.
        breach = lifecycle_breach(
            [row.value_date for row in rows], account_map.record(AccountRef(account))
        )
        # The excluded own-source rows still get their own check, with the
        # opposite emphasis: agreement here is NOT corroboration (a file
        # cannot witness itself), but DISAGREEMENT is the export-drift
        # signal - the same bank rendering the same period differently.
        agreement_preview = [
            drift.outline() for drift in export_drift(own_held, rows, parser.source)
        ] + agreement_preview

        return {
            "parser": type(parser).__name__,
            "date_format": getattr(parser, "date_format", ""),
            "rows": len(rows),
            "sample": sample,
            "date_ambiguous": ambiguous,
            "earliest": min((r.value_date for r in rows), default=None),
            "latest": max((r.value_date for r in rows), default=None),
            # Should the parse be BELIEVED: the file verified against its
            # own running balances (structure, walk, sign, dates) - shown
            # BEFORE the person decides to import.
            "verdicts": [
                {"name": v.name, "ok": v.ok, "detail": v.detail}
                for v in verify_export(payload, rows, filename)
            ],
            "agreement_preview": agreement_preview,
            # The filename's claim - the file import's "asked". A quiet head
            # or tail is affirmed by the document; rows outside the claim
            # mean the filename and the content disagree.
            "claimed_window": claimed_window_note(
                filename,
                earliest=min((r.value_date for r in rows), default=None),
                latest=max((r.value_date for r in rows), default=None),
            ),
            "destination_doubt": ({"message": doubt.describe()} if doubt is not None else None),
            "lifecycle_doubt": ({"message": breach} if breach else None),
        }

    def confirm_upload(payload: bytes, filename: str, account: str) -> dict[str, object]:
        """Land and reconcile a previewed file against a chosen account."""
        import tempfile

        safe_name = Path(filename).name or "upload.csv"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / safe_name
            path.write_bytes(payload)
            with Store(db_path) as store:
                summary = import_file(
                    store,
                    path,
                    account_id=account,
                    account_map=_account_map(store),
                    finishers=landing_finishers(),
                )
                recheck_protections(store)
                # The cross-source verdict at the moment it becomes
                # answerable: does this file agree with every other
                # source of the same account over the period they share?
                # This is the ONLY sign/completeness check available to
                # a file with no balance column.
                from .verify.coverage import agreements

                held = store.transactions_by_sighting()
                outlines: list[object] = [
                    agreement.outline()
                    for agreement in agreements(
                        held,
                        sibling_accounts=_account_map(store).accounts_by_source(),
                    )
                    if agreement.account_id == account
                ]
        return {
            "summary": f"{safe_name} -> {account}: {summary.describe()}",
            "agreements": outlines,
        }

    def account_timelines() -> dict[str, dict[str, str]]:
        """Timeline marks per canonical ref, from the store alone: how far
        was probed, how recently covered, and any known provider boundary."""
        out: dict[str, dict[str, str]] = {}
        with Store(db_path) as store:
            boundaries: dict[str, str] = {}
            for fact_row in store.connection.execute(
                "SELECT fact, value FROM provider_facts WHERE fact LIKE 'history_boundary:%'"
            ).fetchall():
                boundaries[str(fact_row["fact"]).split(":", 1)[1]] = str(fact_row["value"])
            refs = [
                str(r[0])
                for r in store.connection.execute(
                    "SELECT DISTINCT account_ref FROM raw_artefacts "
                    "WHERE source IN ('truelayer-booked', 'truelayer-card-booked', 'starling-feed')"
                ).fetchall()
            ]
            # Both vintages of a label group under one display key - the
            # canonical when the map knows one - so an account never shows
            # as two timeline rows just because its evidence spans eras.
            grouped: dict[str, list[str]] = {}
            for ref in refs:
                aliases = _evidence_aliases(ref)
                display = next((a for a in aliases if ":" not in a), ref)
                grouped.setdefault(display, aliases)
            for display, aliases in grouped.items():
                entry: dict[str, str] = {}
                probed = _earliest_asked(store, display)
                if probed:
                    entry["probed"] = probed.isoformat()
                covered, _ = _latest_asked(store, display)
                if covered:
                    entry["covered"] = covered.isoformat()
                for alias in aliases:
                    bare = alias.split(":", 1)[1] if ":" in alias else alias
                    if alias in boundaries:
                        entry["boundary"] = boundaries[alias]
                        break
                    if bare in boundaries:
                        entry["boundary"] = boundaries[bare]
                        break
                if entry:
                    out[display] = entry
        return out

    def starling_status() -> dict[str, object] | None:
        """Starling on the front page: configured or not, and which accounts
        the landed accounts artefact says exist. No API call - layer 0 only."""
        try:
            read_secret("STARLING_PERSONAL_ACCESS_TOKEN")
        except SecretError:
            return None
        accounts: list[dict[str, object]] = []
        with Store(db_path) as store:
            row = store.connection.execute(
                "SELECT payload FROM raw_artefacts "
                "WHERE source = 'starling-accounts' "
                "ORDER BY fetched_at DESC LIMIT 1"
            ).fetchone()
        if row is not None:
            import contextlib as _contextlib

            with _contextlib.suppress(ValueError):
                decoded = json.loads(row["payload"])
                raw = decoded.get("accounts") if isinstance(decoded, dict) else None
                if isinstance(raw, list):
                    accounts = [a for a in raw if isinstance(a, dict)]
        return {"configured": True, "accounts": accounts}

    def push_actual_hook() -> str:
        return queue_actual_push(db_path)

    def actual_roster() -> list[dict[str, object]]:
        """Which accounts a push syncs, creates, or skips - and why.

        "2 to provision" must be explainable by reading the page, not the
        source: every known account gets a row stating its fate, and the
        one remaining blocker (no canonical name) carries its remedy.
        """
        from .export.actual_push import declared_to_create

        settle_emptied_budgets_for(db_path)
        actual_bound = {b.canonical_id for b in _actual_bindings()}
        named: set[str] = set()
        map_path = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
        if map_path and Path(map_path).is_file():
            with contextlib.suppress(OSError, ValueError):
                raw = json.loads(Path(map_path).read_text(encoding="utf-8"))
                named = {
                    str(b.get("canonical_id"))
                    for b in raw.get("bindings", [])
                    if isinstance(b, dict) and b.get("canonical_id")
                }
        with Store(db_path) as store:
            names = account_names(store)
            counts = {
                str(row[0]): int(row[1])
                for row in store.connection.execute(
                    "SELECT account_id, COUNT(*) FROM transactions GROUP BY account_id"
                )
            }
            declared = set(declared_to_create(store))
        rows: list[dict[str, object]] = []
        for ref in set(counts) | named | actual_bound | declared:
            if ":" in ref:
                state = "unnamed"
            elif ref in actual_bound:
                state = "syncing"
            else:
                state = "provision"
            rows.append(
                {
                    "ref": ref,
                    "label": names.of(ref).name,
                    "state": state,
                    "count": counts.get(ref, 0),
                }
            )
        order = {"syncing": 0, "provision": 1, "unnamed": 2}
        rows.sort(key=lambda r: (order[str(r["state"])], str(r["label"]).lower()))
        return rows

    def actual_status() -> list[dict[str, object]]:
        from .export.actual_push import VERDICT_WINDOW, latest_results

        # Read here as well as at the doors: the page that shows an emptied
        # budget's result must already have forgotten its links.
        settle_emptied_budgets_for(db_path)
        return latest_results(_actual_dir(db_path), VERDICT_WINDOW)

    def audit_actual_hook() -> str:
        return queue_actual_audit(db_path)

    def marker_actual_hook() -> str:
        return queue_actual_marker(db_path)

    def prune_actual_hook(
        clear_empty: Mapping[str, int] | None = None,
        confirmed: Mapping[str, int] | None = None,
    ) -> str:
        return queue_actual_prune(db_path, clear_empty, confirmed)

    def align_actual_hook(scope: Mapping[str, str], confirmed: Mapping[str, int]) -> str:
        return queue_actual_align(db_path, scope, confirmed)

    def categories_actual_hook(confirmed: int | None) -> str:
        return queue_actual_categories(db_path, confirmed)

    def empty_actual_hook(shown: Mapping[str, int]) -> str:
        return queue_actual_empty(db_path, shown)

    def replay_artefact(artefact_id: int) -> str:
        return replay_single_artefact(db_path, artefact_id)

    def balance_walk_text(masked: bool) -> str:
        from .ingest.rawview import balance_walk_report

        artefacts: list[dict[str, object]] = []
        with Store(db_path) as store:
            rows = store.connection.execute(
                "SELECT account_ref, source, fetched_at, payload FROM raw_artefacts "
                "WHERE source IN ('truelayer-booked', 'truelayer-card-booked') "
                "ORDER BY account_ref, fetched_at"
            ).fetchall()
            for row in rows:
                try:
                    decoded = json.loads(row["payload"])
                except ValueError:
                    continue
                results = decoded.get("results") if isinstance(decoded, dict) else None
                if not isinstance(results, list):
                    continue
                artefacts.append(
                    {
                        "ref": str(row["account_ref"]),
                        "label": f"{row['source']} {instant_of(row['fetched_at'])}",
                        "rows": results,
                    }
                )
        report = balance_walk_report(artefacts)
        with_balance = int(str(report["rows_with_balance"]))
        if not with_balance:
            return (
                "No running balances are held yet. That is expected until a bank connection "
                "that states them has been pulled; nothing needs pressing."
            )
        lines = [
            f"{plural(int(str(report['rows'])), 'transaction')} listed in the artefacts held, "
            f"{with_balance} with the bank's own running balance:",
            "",
        ]
        total_breaks = 0
        accounts = report["accounts"]
        if isinstance(accounts, dict):
            for ref in sorted(accounts):
                entry = accounts[ref]
                checks = int(str(entry["checks"]))
                breaks = int(str(entry["breaks"]))
                total_breaks += breaks
                verdict = "clean" if not breaks else plural(breaks, "break")
                lines.append(f"  {ref}: {plural(checks, 'chain check')}, {verdict}")
                convention = entry.get("convention")
                if convention:
                    lines.append(
                        f"    convention: {convention} (chosen by chain-check "
                        "majority across this account's artefacts)"
                    )
                disagreeing = int(str(entry.get("artefacts_disagreeing", 0) or 0))
                if disagreeing:
                    lines.append(
                        f"    {plural(disagreeing, 'artefact')} "
                        f"{'fits' if disagreeing == 1 else 'fit'} a different "
                        "convention alone - walked under the majority anyway, "
                        "so any break they hide is listed above"
                    )
                examples = entry.get("examples")
                for item in examples if isinstance(examples, list) else []:
                    if not isinstance(item, dict):
                        continue
                    if masked:
                        lines.append(
                            f"    break at transaction {item['position']}: the balance is not "
                            "what the transactions explain (figures hidden) "
                            f"[{item['artefact']}]"
                        )
                        continue
                    expected = int(str(item["expected"])) / 100
                    got = int(str(item["got"])) / 100
                    delta = int(str(item["delta"])) / 100
                    lines.append(
                        f"    break at transaction {item['position']}: balance should "
                        f"be {expected:.2f} but the bank says {got:.2f} "
                        f"(unexplained {delta:+.2f}) [{item['artefact']}]"
                    )
        lines.append("")
        if total_breaks:
            lines.append(
                f"{plural(total_breaks, 'break')}: money moved that the held "
                "transactions do not explain, so some may be missing or held at the "
                "wrong amount, and are worth a targeted re-fetch."
            )
        else:
            lines.append(
                "every balance movement is fully explained by the "
                "transactions held - the store is arithmetically complete "
                "over the walked range."
            )
        joiner = chr(10)
        return joiner.join(lines)

    def date_lag_text() -> str:
        from .ingest.rawview import settlement_lag_report

        with Store(db_path) as store:
            rows = [
                json.loads(r[0])
                for r in store.connection.execute(
                    "SELECT raw FROM transactions WHERE source = 'starling' AND raw IS NOT NULL"
                )
                if r[0]
            ]
        report = settlement_lag_report(rows)
        measured = int(str(report["measured"]))
        if not measured:
            return (
                "No Starling transaction holds both timestamps yet. That is expected until the "
                "Starling feed has been pulled; nothing needs pressing."
            )
        lines = [
            f"{plural(measured, 'payment')} "
            f"{'carries' if measured == 1 else 'carry'} both an economic and a "
            "settlement stamp (starling, the truth set):",
            "",
        ]
        lags = report["lags"]
        if isinstance(lags, dict):
            for bucket, count in lags.items():
                share = count / measured * 100
                lines.append(f"  lag {bucket}: {count} ({share:.1f}%)")
        week = int(str(report["week_crossings"]))
        month = int(str(report["month_crossings"]))
        lines += [
            "",
            f"  crossing an ISO-week boundary: {week} ({week / measured * 100:.1f}%)",
            f"  crossing a month boundary: {month} ({month / measured * 100:.1f}%)",
            "",
            "If only settlement dates were recorded, those crossings are "
            "the payments week-to-week and month-boundary reporting would "
            "file under the wrong period.",
        ]
        joiner = chr(10)
        return joiner.join(lines)

    def categorise_overview() -> dict[str, object]:
        """The worklist as data, with each group's evidence attached."""
        from .analysis.categorise import answered, uncategorised_summary
        from .read.ledger import row_anchor

        with Store(db_path) as store:
            worklist = uncategorised_summary(store, limit=30)
            held = len(answered(store))
            rows = store.all_transactions()
            total = len(rows)
            splits = store.splits()
        unfit = [
            row_anchor(t.entity_id)
            for t in rows
            if t.entity_id in splits and not splits[t.entity_id].adds_up_to(t.amount_minor)
        ]
        return {
            "covered": held,
            "eligible": total - worklist.transfer_legs,
            "transfer_legs": worklist.transfer_legs,
            "splits_unfit": unfit,
            "groups": [
                {
                    "label": group.label,
                    "count": group.count,
                    "example": group.example,
                    "distinct": group.distinct,
                    "printed": group.printed,
                    "reference_coded": group.reference_coded,
                    "repeating": group.repeating,
                    "deferred": group.deferred,
                    "bank_says": group.bank_says,
                    "bank_count": group.bank_count,
                }
                for group in worklist.groups
            ],
        }

    def categorise_defer(label: str) -> int:
        from .analysis.categorise import defer_group

        with Store(db_path) as store:
            return defer_group(store, label)

    def categorise_apply(label: str, value: str, kind: str) -> int:
        from .analysis.categorise import apply_to_group

        with Store(db_path) as store:
            return apply_to_group(store, label, value, kind=kind or "category")

    def paused_text() -> str | None:
        """The sentence a report says instead of its findings while a rebuild holds the layer."""
        hold = hold_for(db_path)
        return None if hold is None else hold.sentence()

    def review_report_text(masked: bool) -> str:
        from .verify.review_report import review_report

        if (paused := paused_text()) is not None:
            return paused
        with Store(db_path) as store:
            return review_report(store).describe(
                masked=masked, unmask_hint="press the Show values button on this page"
            )

    def _flags_held() -> None:
        """Refuses while a rebuild holds the derived layer, which a half-built queue misreads."""
        from .verify.review_flags import FlagRefused

        if (paused := paused_text()) is not None:
            raise FlagRefused(paused)

    def review_flags_data() -> FlagQueue:
        from .verify.review_flags import build_queue

        _flags_held()
        with Store(db_path) as store:
            names = account_names(store)
            return build_queue(store, lambda ref: names.of(ref).name)

    def review_flags_answer(answer: str, flag: str, neighbour: str, fingerprint: str) -> Outcome:
        from .verify.review_flags import answer_one_payment, answer_two_payments

        _flags_held()
        with Store(db_path) as store:
            if answer == "one":
                return answer_one_payment(store, flag, neighbour, fingerprint)
            return answer_two_payments(store, flag, fingerprint)

    def review_flags_undo(answer: str, flag: str, other: str) -> Outcome:
        from .verify.review_flags import undo

        _flags_held()
        with Store(db_path) as store:
            return undo(store, answer, flag, other)

    def identity_health_text() -> str | Report:
        from .ingest.identity_health import identity_health

        if (paused := paused_text()) is not None:
            return paused
        with Store(db_path) as store:
            health = identity_health(store)
            # The two faults the page is for: an identity two payments share,
            # and a payment held by more transactions than the source reported.
            # A payment with no transaction of its own is not counted: the report itself says
            # that is proof of nothing either way.
            faults = sum(shared.identities for shared in health.shared) + health.surplus
            return Report(health.describe(), faults)

    def movement_completeness_text() -> str | Report:
        if (paused := paused_text()) is not None:
            return paused
        with Store(db_path) as store:
            movements = movement_report(store)
            return Report(movements.describe(), movements.faults)

    def exact_rules_text() -> str:
        from .verify.exact_rule_measure import exact_rule_report

        # Read from the stored rows, which a rebuild holding the layer has half built.
        if (paused := paused_text()) is not None:
            return paused
        with Store(db_path) as store:
            account_map = _account_map(store)
            return exact_rules_memo.get(
                store,
                lambda: exact_rule_report(
                    store, account_map, statement_openings(store, account_map)
                ).describe(),
            )

    def statement_listing_report() -> StatementListingReport:
        from .verify.statement_listing_measure import statement_listing_report as measure

        if paused_text() is not None:
            return StatementListingReport()
        with Store(db_path) as store:
            account_map = _account_map(store)
            # Walks every statement and every transaction of every account (about 0.4 s over
            # 3,000 transactions), so it is held while the store has not moved.
            return statement_listing_memo.get(
                store,
                lambda: measure(
                    store,
                    families_of(store, account_map),
                    sibling_accounts=account_map.accounts_by_source(),
                    openings=statement_openings(store, account_map),
                ),
            )

    def balance_reconciliation_text(masked: bool) -> str:
        from .verify.balance_reconciliation import balance_reconciliation

        if (paused := paused_text()) is not None:
            return paused
        with Store(db_path) as store:
            return balance_reconciliation(store).describe(
                masked=masked, unmask_hint="press the Show values button on this page"
            )

    def period_reconciliation_text(masked: bool, ref: str) -> str:
        from .verify.period_reconciliation import period_reconciliation

        if (paused := paused_text()) is not None:
            return paused
        with Store(db_path) as store:
            return period_reconciliation(
                store,
                sibling_accounts=_account_map(store).accounts_by_source(),
                account=ref or None,
            ).describe(masked=masked, unmask_hint="press the Show values button on this page")

    def period_report(ref: str) -> PeriodReport | str:
        from .verify.period_reconciliation import period_reconciliation

        if (paused := paused_text()) is not None:
            return paused
        with Store(db_path) as store:
            return period_reconciliation(
                store,
                sibling_accounts=_account_map(store).accounts_by_source(),
                account=ref or None,
            )

    def archive_notes_for(store: Store, *, only: str | None = None) -> dict[str, ArchiveNote]:
        from .ingest.spaces import archive_notes as read_archive_notes

        account_map = _account_map(store)
        return read_archive_notes(
            store,
            resolve=lambda source, provider_id: str(account_map.resolve(source, provider_id)),
            today=datetime.now(UTC).date(),
            only=only,
        )

    def archive_notes() -> dict[str, ArchiveNote]:
        with Store(db_path) as store:
            today = datetime.now(UTC).date()
            return dict(
                held_reading(
                    store,
                    "archive notes",
                    lambda: archive_notes_for(store),
                    today,
                    account_map_stamp(),
                )
            )

    def archive_account_hook(ref: str, closed: date | None, basis: str) -> ArchiveOutcome:
        """Archive one account, naming it as the pages already do if it is new."""
        from .ingest.accounts import archive_account

        with Store(db_path) as store:
            return archive_account(
                store,
                ref,
                closed=closed,
                basis=basis,
                today=datetime.now(UTC).date(),
                label=account_names(store).of(ref).label,
            )

    def unarchive_account_hook(ref: str) -> ArchiveOutcome:
        from .ingest.accounts import unarchive_account

        with Store(db_path) as store:
            return unarchive_account(store, ref)

    def rebuild_epoch() -> RebuildEpoch:
        return epoch_for(db_path)

    def movement_memo_key(store: Store) -> tuple[object, ...]:
        return (*movement_key(store), *account_map_stamp())

    def standings_memo_key(store: Store) -> tuple[object, ...]:
        return (*standing_key(store), *account_map_stamp())

    movement_memo: KeyedMemo[MovementCompleteness] = KeyedMemo(
        movement_memo_key,
        name="movement report",
        detail=lambda report: report.timing_detail(),
        epoch=rebuild_epoch,
    )
    standings_memo: KeyedMemo[Mapping[str, AccountStanding]] = KeyedMemo(
        standings_memo_key, name="account standings", epoch=rebuild_epoch
    )

    def movement_report(store: Store) -> MovementCompleteness:
        """The whole store's movement report, held while the derived layer is unchanged.

        Raises `RebuildInProgress` while a rebuild holds the layer: the report is a verdict
        read from it, and every reader of this one function says the same sentence.
        """
        from .verify.movement_completeness import movement_completeness

        require_idle(db_path)
        account_map = _account_map(store)
        return movement_memo.get(
            store,
            lambda: movement_completeness(store, lambda ref: _canonical_for_ref(account_map, ref)),
        )

    def account_standings(store: Store | None = None) -> Mapping[str, AccountStanding]:
        """Every account's standing for the Overview and the Accounts page, held while nothing
        it reads has changed, so neither page re-walks every account to draw itself.

        Raises `RebuildInProgress` while a rebuild holds the layer."""
        require_idle(db_path)

        def compute(opened: Store) -> Mapping[str, AccountStanding]:
            refs = [
                str(row[0])
                for row in opened.connection.execute(
                    "SELECT DISTINCT account_id FROM transactions ORDER BY account_id"
                )
            ]
            return standings_for(
                opened,
                refs,
                families=families_of(opened, _account_map(opened)),
                movement=movement_report(opened),
            )

        if store is not None:
            return standings_memo.get(store, lambda: compute(store))
        with Store(db_path) as opened:
            return standings_memo.get(opened, lambda: compute(opened))

    def fetch_evidence_key(store: Store) -> tuple[object, ...]:
        """What the files to fetch are read from beyond the standings: the review queue (a flag
        a person answers changes the gaps) and the registry's kinds and closing dates."""
        queue = store.connection.execute(
            "SELECT COUNT(*), COALESCE(MAX(resolved_at), '') FROM review_queue"
        ).fetchone()
        registry = tuple(
            (str(r.ref), r.kind, r.closed, str(r.parent)) for r in store.declared_accounts()
        )
        return (*standings_memo_key(store), *tuple(queue), registry)

    fetch_evidence_memo: KeyedMemo[FetchEvidence] = KeyedMemo(
        fetch_evidence_key, name="fetch evidence", epoch=rebuild_epoch
    )

    def mark_world_key(store: Store) -> tuple[object, ...]:
        """The standing epoch (every table a mark's evidence reads moves it) and the account map,
        which is one statement where the evidence key's own walk of the registry is several."""
        return (store.standing_epoch(), *account_map_stamp())

    mark_world_memo: KeyedMemo[MarkWorld] = KeyedMemo(
        mark_world_key, name="mark world", epoch=rebuild_epoch
    )

    def party_key(store: Store) -> tuple[object, ...]:
        """The mark world, and the entities' stamp: a learned link the owner refused names its
        rows by their description again (`entities.refused_links`)."""
        return (*mark_world_key(store), *store.entity_stamp())

    party_memo: KeyedMemo[dict[str, PartyStated]] = KeyedMemo(
        party_key, name="party stated", epoch=rebuild_epoch
    )

    def party_stated_all(store: Store) -> dict[str, PartyStated]:
        """Where every account's transactions state their party, from the one read of the booked
        transactions the names need (`analysis.party_stated`), held while they are unchanged."""
        from .analysis.party_stated import party_stated_by_account

        return party_memo.get(store, lambda: party_stated_by_account(store))

    statement_listing_memo: KeyedMemo[StatementListingReport] = KeyedMemo(
        mark_world_key, name="statements by what they list", epoch=rebuild_epoch
    )

    #: The statement-opening figures are the dearest part of two measurements on Identity health
    #: (the exact rules and the statements by what they list), each of which read them whole: two
    #: readings of every account's known balances, per account. Held under the same key as the
    #: measurements that read them, so one visit works them out once and a later one not at all.
    statement_openings_memo: KeyedMemo[StatementOpeningReport] = KeyedMemo(
        mark_world_key, name="statement openings", epoch=rebuild_epoch
    )
    exact_rules_memo: KeyedMemo[str] = KeyedMemo(
        mark_world_key, name="exact rules", epoch=rebuild_epoch
    )

    def statement_openings(store: Store, account_map: AccountMap) -> StatementOpeningReport:
        return statement_openings_memo.get(
            store,
            lambda: statement_opening_report(store, families_of(store, account_map)),
        )

    def mark_world(store: Store) -> MarkWorld:
        return mark_world_memo.get(
            store,
            lambda: gather_world(
                store,
                aliases_of=_evidence_aliases,
                space_parents=families_of(store, _account_map(store)).parents,
            ),
        )

    def fetch_evidence(store: Store) -> FetchEvidence:
        """What the gaps and the statements' spans are read from, held with the standings' key."""
        return fetch_evidence_memo.get(
            store,
            lambda: replace(
                gather_evidence(
                    store, space_parents=families_of(store, _account_map(store)).parents
                ),
                party=party_stated_all(store),
            ),
        )

    def fetch_gaps_report(today: date) -> FetchReport:
        """The files still to fetch. The walk of the store is held with the standings' own key,
        so a page view works out nothing but the gaps from it.

        Raises `RebuildInProgress` while a rebuild holds the layer."""
        standings = account_standings()
        with Store(db_path) as store:
            evidence = fetch_evidence(store)
            # The decisions are read live and applied after the memo, so a mark never has to be
            # part of its key: the memo holds what the store holds, not what the owner decided.
            decisions = read_marks(
                store, mark_world(store), today, statement_sources=STATEMENT_SOURCES
            )
        return fetch_report(evidence, standings, today, decisions)

    def fetch_marks_read(today: date) -> tuple[MarkWorld, MarkSet]:
        """The owner's decisions about the files to fetch, and what they are weighed against.

        Raises `RebuildInProgress` while a rebuild holds the layer."""
        require_idle(db_path)
        with Store(db_path) as store:
            world = mark_world(store)
            return world, read_marks(store, world, today, statement_sources=STATEMENT_SOURCES)

    def fetch_marks_write(action: Callable[[Store, MarkWorld], str]) -> str:
        """Run one write of a decision against the store and its world; its sentence comes back.

        Raises `RebuildInProgress` while a rebuild holds the layer."""
        require_idle(db_path)
        with Store(db_path) as store:
            return action(store, mark_world(store))

    def warm_memos() -> None:
        """Work out what the pages opened every day are made from, so nobody who opens one waits.

        A request that arrives while this runs waits on the same computation
        (`standing_data.KeyedMemo`).

        Computes nothing while a rebuild holds the derived layer: `_keep_warm` waits for its end.
        """
        with contextlib.suppress(RebuildInProgress):
            fetch_gaps_report(datetime.now(UTC).date())
            position_data()
            recurring_data()
            # Held for a minute itself, and what it reads from the rows until they change.
            overview()
            archive_notes()

    def warm_state() -> object | None:
        """What `warm_memos` works from, for `_keep_warm` to see it change: the store's standing
        epoch, the account map, and the dates the position (UTC) and what recurs (the owner's
        clock) are read against. What the owner says of a payee is not here: it is one reading,
        and is made on its next view."""
        if hold_for(db_path) is not None:
            return None
        now = datetime.now(UTC)
        with Store(db_path) as store:
            return (
                store.standing_epoch(),
                *account_map_stamp(),
                now.date().isoformat(),
                local_day(now).isoformat(),
            )

    def openings_key(store: Store) -> tuple[object, ...]:
        """The standings' key, and the provider-request log that a reading's unheld-Space note
        is drawn from: no standing reads that log (`store.NOT_STANDING_TABLES` says so), but the
        page that shows the reading does, so a request recorded must show on the next view."""
        attempts = store.connection.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM fetch_attempts"
        ).fetchone()
        return (*standings_memo_key(store), *tuple(attempts))

    #: Each account's reading of its known balances, as its own page draws it, held while
    #: nothing it reads has changed. A main account's reading is a third of its page (measured
    #: on an invented store of 5,223 rows and five Spaces: 1.9 of 4.5 profiled seconds) and
    #: depends on the store alone, so every month of the page, and every reload, shares it.
    openings_memo: KeyedMemo[dict[tuple[str, date | None], EffectiveOpening]] = KeyedMemo(
        openings_key, name="account openings", epoch=rebuild_epoch
    )

    def held_opening(
        store: Store,
        ref: str,
        rows: list[Transaction] | None = None,
        *,
        families: Families | None = None,
        explain_after: date | None = None,
    ) -> EffectiveOpening:
        from .verify.balance_anchors import effective_opening

        held = openings_memo.get(store, dict)
        key = (ref, explain_after)
        if key not in held:
            held[key] = effective_opening(
                store, ref, rows, families=families, explain_after=explain_after
            )
        return held[key]

    provider_words_memo: KeyedMemo[dict[str, tuple[ProviderStatement, ...]]] = KeyedMemo(
        mark_world_key, name="what providers call accounts", epoch=rebuild_epoch
    )

    def about_account(store: Store, ref: str, names: AccountsShown) -> AccountAbout:
        """What the account's About fold says, with what the flows expect of it where a commitment
        declares a leg that starts or ends there. The flows are read from the month's held inputs
        (`month_memo`), so an account no leg touches pays one select for the question."""
        from .analysis.flows import expected_for

        about = read_about(store, ref, names)
        said = provider_words_memo.get(
            store, lambda: provider_statements(store, _account_map(store))
        ).get(ref, ())
        if said and not about.unread:
            texts = tuple(
                StatedText(
                    "Listed as", ", ".join(s.words), s.source, s.day, "first seen", private=True
                )
                for s in said
            )
            about = replace(about, facts=replace(about.facts, texts=about.facts.texts + texts))
        if not store.account_has_legs(ref):
            return about
        flows = month_memo.get(store, month_inputs)[4]
        return replace(about, expected=expected_for(ref, flows))

    def ledger_data(ref: str, month: str, window: LedgerWindow | None = None) -> Ledger:
        from .read.ledger import build_ledger

        bound = ref in {binding.canonical_id for binding in _actual_bindings()}
        hold = hold_for(db_path)
        with Store(db_path) as store:
            names = account_names(store)
            label = names.of(ref).label
            if hold is not None:
                # The rows are shown as they stand, and the verification - agreement and the
                # protection's comparison with its span - says the one sentence instead.
                built = build_ledger(
                    store,
                    ref,
                    month or None,
                    bound=bound,
                    label=label,
                    archive=archive_notes_for(store, only=ref).get(ref),
                    families=families_of(store, _account_map(store)),
                    movement=None,
                    with_protection=False,
                    window=window,
                    names=names,
                )
                return replace(
                    built,
                    standing=None,
                    protection=None,
                    rebuilding=hold.sentence(),
                    about=about_account(store, ref, names) if built.state != "unknown" else None,
                )
            built = build_ledger(
                store,
                ref,
                month or None,
                bound=bound,
                label=label,
                archive=archive_notes_for(store, only=ref).get(ref),
                families=families_of(store, _account_map(store)),
                movement=movement_report(store),
                with_protection=True,
                opening_reader=held_opening,
                window=window,
                names=names,
            )
            if built.state == "unknown":
                return built
            return replace(built, about=about_account(store, ref, names))

    def balance_chart_data(ref: str) -> BalanceChart:
        from .read.balance_chart import build_balance_chart  # deferred like the other data hooks

        with Store(db_path) as store:
            return build_balance_chart(
                store,
                ref,
                label=account_names(store).of(ref).label,
                families=families_of(store, _account_map(store)),
            )

    def gaps_by_account(today: date) -> dict[str, tuple[FetchGap, ...]]:
        """What to fetch next, by account: the one list the timeline joins (never re-derived)."""
        return {outlook.account: outlook.gaps for outlook in fetch_gaps_report(today).accounts}

    def spans_of(store: Store, ref: str, today: date) -> AccountSpans:
        """One account's statements as `statement_span` describes them, over the held evidence."""
        evidence = fetch_evidence(store)
        return describe_account(evidence.statements.get(ref, ()), today, evidence.unlisted)

    def space_refs(store: Store) -> set[str]:
        return {str(r.ref) for r in store.declared_accounts() if r.kind == "starling-space"}

    #: Each account's timeline data for a day, held while nothing the standings and the gaps are
    #: read from has changed. The window is not part of the key: it is applied when the page is
    #: drawn, so every window of one day is one entry.
    timeline_memo: KeyedMemo[dict[tuple[str, date, bool], AccountTimeline | None]] = KeyedMemo(
        fetch_evidence_key, name="coverage timelines", epoch=rebuild_epoch
    )

    def timeline_for(ref: str, today: date, *, balances: bool) -> AccountTimeline | None:
        """One account's timeline. With `balances` it reads the known balances themselves, for
        the tick on each; without, the standing the memo holds is all it reads of verification,
        which is what an account's own page can afford beside its rows."""
        from .read.coverage_timeline import build_account_timeline
        from .verify.agreement import standing_of
        from .verify.balance_anchors import effective_opening, known_account

        with Store(db_path) as store:
            held = timeline_memo.get(store, dict)
            key = (ref, today, balances)
            if key in held:
                return held[key]
            if not known_account(store, ref):
                held[key] = None
                return None
            account_map = _account_map(store)
            standings = account_standings(store)
            opening = None
            if balances:
                families = families_of(store, account_map)
                opening = effective_opening(store, ref, families=families)
            if ref in standings:
                agreement = standings[ref].standing.own
            else:
                families = families_of(store, account_map)
                opening = opening or effective_opening(store, ref, families=families)
                agreement = standing_of(
                    opening,
                    [ref, *families.spaces_of(ref)],
                    movement_report(store),
                    statement_checks_for(store, ref, families),
                ).own
            record = store.protection_record(ref)
            built = build_account_timeline(
                store,
                ref,
                today=today,
                label=account_names(store).of(ref).label,
                agreement=agreement,
                opening=opening,
                protected_through=(
                    date.fromisoformat(str(record["through"])) if record is not None else None
                ),
                canonical_of=lambda raw: _canonical_for_ref(account_map, raw),
                fetch_gaps=gaps_by_account(today).get(ref, ()),
                is_space=ref in space_refs(store),
                spans=spans_of(store, ref, today),
            )
            built = replace(built, party=party_stated_all(store).get(ref))
            held[key] = built
            return built

    def coverage_timeline_data(ref: str, today: date) -> AccountTimeline | None:
        return timeline_for(ref, today, balances=True)

    def coverage_timeline_compact(ref: str, today: date) -> AccountTimeline | None:
        return timeline_for(ref, today, balances=False)

    def coverage_timeline_household(today: date) -> list[AccountTimeline]:
        from .read.coverage_timeline import build_account_timeline

        by_account = gaps_by_account(today)
        with Store(db_path) as store:
            account_map = _account_map(store)
            names = account_names(store)
            standings = account_standings(store)
            spaces = space_refs(store)
            refs = [
                str(row[0])
                for row in store.connection.execute(
                    "SELECT DISTINCT account_id FROM transactions ORDER BY account_id"
                )
            ]
            return [
                build_account_timeline(
                    store,
                    ref,
                    today=today,
                    label=names.of(ref).label,
                    agreement=standings[ref].standing.own if ref in standings else None,
                    canonical_of=lambda raw: _canonical_for_ref(account_map, raw),
                    fetch_gaps=by_account.get(ref, ()),
                    is_space=ref in spaces,
                    spans=spans_of(store, ref, today),
                )
                for ref in refs
            ]

    def work_out_position() -> Position:
        from .read.position import read_position  # deferred like the other data hooks

        with Store(db_path) as store:
            return read_position(
                store,
                names=account_names(store),
                today=datetime.now(UTC).date(),
                families=families_of(store, _account_map(store)),
            )

    def position_memo_key(store: Store) -> tuple[object, ...]:
        # The date is in the key because the position is "as at" today; the rest is what the
        # standings read, which is what the position's accounts and balances are read from.
        return (*standing_key(store), *account_map_stamp(), datetime.now(UTC).date().isoformat())

    position_memo: KeyedMemo[Position] = KeyedMemo(
        position_memo_key, name="position", epoch=rebuild_epoch
    )

    def position_data() -> Position:
        """The position every page reads, held while nothing it is made from has changed."""
        with Store(db_path) as store:
            return position_memo.get(store, work_out_position)

    def anchor_save(ref: str, day: str, amount: str, currency: str) -> None:
        from .verify.balance_anchors import record_stated_anchor

        with Store(db_path) as store:
            record_stated_anchor(store, ref, day, amount, currency=currency)

    def anchor_remove(ref: str, day: str) -> bool:
        from .verify.balance_anchors import remove_stated_anchor

        with Store(db_path) as store:
            return remove_stated_anchor(store, ref, day)

    def balance_disregard(ref: str, day: str, source: str, basis: str, which: int) -> bool:
        from .verify.balance_anchors import disregard_balance

        with Store(db_path) as store:
            return disregard_balance(
                store,
                ref,
                day,
                source,
                basis,
                families=families_of(store, _account_map(store)),
                which=which,
            )

    def window_default() -> str:
        from .pages.ledger_scope import default_key

        with Store(db_path) as store:
            return default_key(store)

    def window_default_set(key: str) -> None:
        from .pages.ledger_scope import set_default_key

        with Store(db_path) as store:
            set_default_key(store, key)

    def balance_use_again(ref: str, day: str, source: str, basis: str, which: int) -> bool:
        from .verify.balance_anchors import use_balance_again

        with Store(db_path) as store:
            return use_balance_again(
                store,
                ref,
                day,
                source,
                basis,
                which=which,
                families=families_of(store, _account_map(store)),
            )

    def typed_save(ref: str, day: str, direction: str, amount: str, description: str) -> None:
        from .ingest.typed_transactions import TypedRefused, record_typed_transaction

        # A rebuild reads the artefacts once, at its start: an entry landed
        # while it runs would be resolved live into a store about to be wiped
        # and replayed without it.
        busy = rebuild_in_progress_note(db_path)
        if busy:
            raise TypedRefused(f"nothing was typed in: {busy}")
        with Store(db_path) as store:
            record_typed_transaction(
                store,
                ref,
                day,
                direction,
                amount,
                description,
                account_map=_account_map(store),
                finishers=landing_finishers(),
            )

    def protect(ref: str, through: str) -> None:
        from .verify.agreement import standing_of
        from .verify.balance_anchors import effective_opening
        from .verify.protection import ProtectionRefused, press

        busy = rebuild_in_progress_note(db_path)
        if busy:
            raise ProtectionRefused(f"nothing was protected: {busy}")
        with Store(db_path) as store:
            account_map = _account_map(store)
            families = families_of(store, account_map)
            opening = effective_opening(store, ref, families=families)
            standing = standing_of(
                opening,
                [ref, *families.spaces_of(ref)],
                movement_report(store),
                statement_checks_for(store, ref, families),
            )
            press(store, ref, through, opening=opening, standing=standing)

    def protect_withdraw(ref: str) -> None:
        from .verify.protection import withdraw

        with Store(db_path) as store:
            withdraw(store, ref)

    def protect_accept(ref: str) -> None:
        from .verify.protection import accept

        with Store(db_path) as store:
            accept(store, ref)

    def typed_withdraw(ref: str, entry_id: str) -> None:
        from .ingest.typed_transactions import TypedRefused, withdraw_typed_transaction

        busy = rebuild_in_progress_note(db_path)
        if busy:
            raise TypedRefused(f"nothing was removed: {busy}")
        with Store(db_path) as store:
            withdraw_typed_transaction(
                store,
                ref,
                entry_id,
                account_map=_account_map(store),
                finishers=landing_finishers(),
            )

    def actual_queue() -> list[dict[str, object]]:
        from .export.actual_push import queue_with_progress

        return queue_with_progress(_actual_dir(db_path))

    def actual_history() -> dict[str, object]:
        """The recent results WITH their denominator.

        The cap and the unreadable files travel with the rows, because a
        page showing five of two hundred looks identical to a page showing
        everything unless it is told which it is holding.
        """
        from .export.actual_push import latest_results_with_totals

        results, total, unreadable = latest_results_with_totals(_actual_dir(db_path), limit=200)
        return {"results": results, "total": total, "unreadable": unreadable}

    def actual_heartbeat() -> str:
        from .export.actual_push import applier_heartbeat

        return applier_heartbeat(_actual_dir(db_path))

    def update_in_progress() -> bool:
        from .ingest import leases

        return leases.held(leases.locks_dir(db_path), leases.STACK_UPDATE)

    def auth_lease_take() -> None:
        from .ingest import leases

        leases.acquire(leases.locks_dir(db_path), "bank-auth", "obdi-web", ttl_seconds=600)

    def auth_lease_release() -> None:
        from .ingest import leases

        leases.release(leases.locks_dir(db_path), "bank-auth")

    def backfill_status() -> dict[str, object]:
        path = db_path.parent / "backfill-status.json"
        if not path.is_file():
            return {}
        with contextlib.suppress(OSError, ValueError):
            decoded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(decoded, dict):
                return decoded
        return {}

    def scheduler_heartbeat() -> dict[str, object]:
        from .read.scheduler_status import read_record

        return read_record(db_path)

    def rebuild_derived() -> str:
        return start_background_rebuild(db_path)

    def rebuild_status() -> dict[str, object]:
        return rebuild_status_for(db_path)

    def forget_actual() -> int:
        from .export.actual_push import forget_actual_bindings

        map_path = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
        if not map_path:
            raise RuntimeError("OBDI_ACCOUNT_MAP is not set")
        return forget_actual_bindings(Path(map_path))

    def attempts_index() -> dict[str, object]:
        with Store(db_path) as store:
            rows = store.attempts()
            last_day = store.connection.execute(
                "SELECT connection_id, account_ref, COUNT(*) AS count "
                "FROM fetch_attempts "
                "WHERE attempted_at >= datetime('now', '-1 day') "
                "GROUP BY connection_id, account_ref ORDER BY count DESC"
            ).fetchall()
        return {"rows": rows, "last_day": [dict(r) for r in last_day]}

    def extend_max(*, connection: str, provider_ref: str, psu_ip: str | None) -> str:
        """One press, walked as far as the provider allows.

        Attended because the person IS present: the loop runs while they
        wait, every call declares their address, it stops the moment the
        provider says stop, and nothing ever replays it unattended. The
        automation is the mechanics of one explicit request, exactly as the
        post-authorisation backfill ladder already is.
        """

        def one_step(step_days: int) -> str:
            try:
                return extend_window(
                    connection=connection,
                    provider_ref=provider_ref,
                    days=step_days,
                    psu_ip=psu_ip,
                    trigger="web-extend-max",
                )
            except Exception as exc:
                raise StepRefused(str(getattr(exc, "code", "") or "error"), str(exc)) from exc

        transcript, outcome = walk_history(one_step)
        endings = {
            "boundary": "The boundary is found: the provider refuses anything "
            "earlier, even one day. Recorded - further probing of this account "
            "is now de-emphasised.",
            "sca_expired": "The authentication window closed mid-walk. "
            "Re-authorise and press once more to continue from where this "
            "stopped.",
            "rate_limited": "The provider asked us to stop, so we stopped. "
            "Try again after the limit resets.",
            "cap": "Stopped at the per-press safety cap with the provider "
            "still granting - press again to continue.",
            "refused": "Stopped on an unexpected refusal - see the last line.",
        }
        joiner = chr(10)
        return joiner.join([*transcript, endings.get(outcome, outcome)])

    def statement_digests_held(digests: set[str]) -> set[str]:
        """Which of these the store already holds, asked before sending.

        One query for the whole batch rather than one per digest: a
        browser asking about forty files should not cost forty round
        trips on a link slow enough to make this worth doing at all.
        """
        if not digests:
            return set()
        with Store(db_path) as store:
            places = ",".join("?" * len(digests))
            rows = store.connection.execute(
                # Digests are validated as hex at the web door before they
                # reach here, and are bound as parameters regardless.
                f"SELECT digest FROM raw_artefacts WHERE digest IN ({places})",  # noqa: S608
                tuple(digests),
            ).fetchall()
        return {str(row["digest"]) for row in rows}

    def keep_statement(payload: bytes, filename: str) -> tuple[int, bool]:
        """Land a statement as evidence BEFORE anyone decides whose it is.

        The exports that most need keeping are the ones that cannot be
        fetched twice - a search-and-export that expires, an archive a
        provider happens to still hold. Demanding a destination first
        turns a document you are still trying to read into one you cannot
        keep, so the account is assigned later, by the same refile the
        misfile recovery uses.

        Identical bytes are one statement under any account: where they are
        already held, filed or waiting, nothing is landed and the held row's
        id comes back with False. Landing them unassigned beside a copy
        already filed made a second row that a later press folded into the
        first, so the count of what is kept fell with no word said. A filed
        copy is preferred to one waiting, because it says whose the bytes are.
        """
        from .core.models import RawArtefact
        from .ingest.identity import artefact_digest
        from .ingest.statement_extraction import is_kept as extraction_is_kept
        from .ingest.statement_extraction import keep_extraction

        digest = artefact_digest(payload)
        with Store(db_path) as store:
            held = store.connection.execute(
                "SELECT rowid, account_ref FROM raw_artefacts "
                "WHERE digest = ? AND source = 'statement' "
                "ORDER BY account_ref = ?, rowid LIMIT 1",
                (digest, UNASSIGNED_ACCOUNT),
            ).fetchone()
            twin_ref = str(held["account_ref"]) if held is not None else UNASSIGNED_ACCOUNT
            # A name never seen for these bytes is evidence about them, so it is
            # recorded against the held row's own key; the landing stores no
            # second payload (`Store.land_artefact`).
            store.land_artefact(
                RawArtefact(
                    source="statement",
                    account_ref=twin_ref,
                    fetched_at=datetime.now().astimezone(),
                    media_type="application/pdf",
                    digest=digest,
                    payload=payload,
                    origin=filename or "statement.pdf",
                )
            )
            row = store.connection.execute(
                "SELECT rowid FROM raw_artefacts "
                "WHERE digest = ? AND source = 'statement' AND account_ref = ?",
                (digest, twin_ref),
            ).fetchone()
            # Read here, once, so that no page ever reads this document: bytes already held
            # were extracted when first kept, and are read again only if the extractor moved.
            if row is not None and not extraction_is_kept(store, digest):
                keep_extraction(store, digest, payload)
                store.connection.commit()
        return (int(row["rowid"]) if row else 0, held is None)

    def _checked_statement(
        store: Store, artefact_id: int, destination: str
    ) -> tuple[sqlite3.Row, StatementParser, list[Transaction], AssignmentCheck] | str:
        """A kept statement read and checked against `destination`, or the sentence
        that answers without reading it."""
        from .ingest.parsers.uk_banks import detect
        from .verify.statement_sections import check_assignment

        row = store.connection.execute(
            "SELECT digest, origin, payload, account_ref FROM raw_artefacts "
            "WHERE rowid = ? AND source = 'statement'",
            (artefact_id,),
        ).fetchone()
        if row is None:
            return f"No kept statement {artefact_id}."
        payload = bytes(row["payload"])
        parser = detect(payload)
        incoming = list(parser.parse(payload, account_id=destination))
        # Asked BEFORE the refile: the parser's gate proves the document
        # is consistent, not that it is this account's, and once refiled
        # the rows' only undo is a refile and a rebuild.
        check = check_assignment(
            store,
            incoming=incoming,
            source=parser.source,
            account=destination,
            account_map=_account_map(store),
        )
        return row, parser, incoming, check

    def review_kept_statement(artefact_id: int, account_id: str) -> DoubtReport | None:
        """The doubt assigning a kept statement would raise, writing nothing.

        None when there is no doubt, and also for everything `assign_kept_statement`
        answers without reading rows or by raising: those need no confirmation.
        """
        from .core.namespaces import validate_canonical_name

        destination = account_id.strip()
        if not destination:
            return None
        try:
            validate_canonical_name(destination)
        except ValueError:
            return None
        with Store(db_path) as store:
            try:
                checked = _checked_statement(store, artefact_id, destination)
            except (DataError, ValueError):
                return None
        if isinstance(checked, str):
            return None
        return checked[3].report

    def recurring_key(store: Store) -> tuple[object, ...]:
        """Everything `find_the_recurring` reads: the transactions and statement balances, by the
        standings' key, and what the owner has said of payees and series, which moves no standing
        (`store.NOT_STANDING_TABLES`). That part is read whole and not counted, so an edit in
        place is seen, and is kept as a digest, since it holds names and amounts."""
        said = (
            store.entities_with_shapes(),
            store.entity_rules(),
            sorted(store.entity_exclusions()),
            sorted(store.declared_identifiers().items()),
            sorted(store.external_labels().items()),
            sorted(store.preferences_with_prefix(RULE_PREFERENCES).items()),
            store.commitments(),
            store.dismissals(),
        )
        return (
            *standing_key(store),
            *account_map_stamp(),
            local_day(datetime.now(UTC)).isoformat(),
            hashlib.sha256(repr(said).encode()).hexdigest(),
        )

    recurring_memo: KeyedMemo[RecurringFindings] = KeyedMemo(
        recurring_key, name="what recurs", epoch=rebuild_epoch
    )

    def recurring_data() -> RecurringFindings:
        """What recurs, held while nothing it is found from has changed."""
        with Store(db_path) as store:
            return recurring_memo.get(store, find_the_recurring)

    def find_the_recurring() -> RecurringFindings:
        """What recurs across every account's held transactions, judged against today on the
        owner's clock - two whole-table reads, whatever the store's size."""
        from .analysis.commitments import declared_terms
        from .analysis.recurring import find_recurring
        from .ingest.statement_terms import statement_balances

        with Store(db_path) as store:
            transactions = store.all_transactions()
            pairs = store.confirmed_transfer_pairs()
            held, _unusable = statement_balances(store)
            from .analysis.entities import shape_entities
            from .analysis.recurring import counts_as_occurrence

            occurrences = [t for t in transactions if counts_as_occurrence(t)]
            external = store.declared_identifiers()
            row_fields, links, named = name_rows(
                occurrences,
                pairs,
                refused=refused_links(store),
                policy=rule_policy(store),
                external=external,
            )
            held_names = {n: o.rows for n, o in name_origins(named).items()}
            held_entities = shape_entities(store, held_names)
            gathered = {key: name for key, (_id, name) in held_entities.items()}
            entity_ids = {name: ident for ident, name in held_entities.values()}
            external_labels = store.external_labels() if external else {}
            commitments = store.commitments()
            dismissals = store.dismissals()
            # Every live entity, not only those holding a name: an organisation made to be owed
            # money has none until payments from it are gathered.
            entity_names = store.entity_names()
        movers: list[Mover] = []
        for row, item, stated in zip(occurrences, named, row_fields, strict=True):
            linked = entity_of(held_entities, item.kind, item.name) if item.name else None
            movers.append(
                Mover(
                    row.entity_id,
                    row.account_id,
                    row.value_date,
                    row.amount_minor,
                    linked[1][0] if linked is not None else 0,
                    stated.held,
                    item.name,
                )
            )
        closings: dict[str, list[tuple[date, int]]] = {}
        for closing in held:
            owed = (closing.day, closing.balance_minor)
            closings.setdefault(closing.account_ref, []).append(owed)
        today = local_day(datetime.now(UTC))
        found = find_recurring(
            transactions,
            pairs,
            today,
            closings,
            entities=gathered,
            links=links,
            external=external,
            entity_ids=entity_ids,
        )
        return RecurringFindings(
            declared_terms(found, commitments),
            today,
            external_labels,
            commitments,
            dismissals,
            movers,
            entity_names,
        )

    def free_data(position: Position) -> FreeFigures:
        """The Position page's four figures per account. The detector runs only when a confirmed
        outgoing commitment has no confirmed income to be counted to (`wants_detector`), so a
        household that has confirmed its incomes pays one select for the commitments and no
        whole-table detection."""
        from .analysis.free_position import build_free, wants_detector

        on = date.fromisoformat(position.as_of)
        from .analysis.flows import has_checked_legs, read_flows

        with Store(db_path) as store:
            commitments = store.commitments()
            owners = store.account_owners()
            receivables = store.receivables()
            limits = limits_in_force(store, on)
            goals = goals_of(store, position, on)
        asks = wants_detector(position, commitments, today=on)
        # What is owed to the household needs the transactions read once more, for the matcher; a
        # household with no incoming leg and nothing declared owed pays nothing for it.
        owes = bool(receivables) or any(
            leg.incoming for c in commitments for leg in c.legs if not leg.external
        )
        findings = recurring_data() if asks or owes else None
        detected = findings.series if findings is not None and asks else []
        figures = build_free(
            position,
            commitments,
            detected,
            today=on,
            limits=limits,
            owners=owners,
            goals_share=goals.share_total if goals else None,
            goals_sharing=goals.sharing if goals else 0,
        )
        if findings is None or not (has_checked_legs(commitments) or receivables):
            return figures
        flows = read_flows(
            commitments,
            findings.movers,
            findings.entity_names,
            {str(a.ref): a for a in figures.accounts},
            on,
            receivables,
        )
        return replace(
            figures, owed_to_you=flows.owed, owed_to_you_total=flows.owed_total
        )

    def goals_of(store: Store, position: Position, on: date) -> GoalsView | None:
        """Where each goal stands against `position`, or None where none is declared: one select."""
        from .analysis.goals import build_goals

        declared = store.goals()
        return build_goals(declared, position, today=on) if declared else None

    def limits_in_force(store: Store, on: date) -> dict[str, DeclaredLimit]:
        """Each account's declared limit in force on `on`: one select."""
        from .analysis.free_position import limit_in_force

        return {
            ref: limit
            for ref, windows in store.declared_limit_windows().items()
            if (limit := limit_in_force(windows, on)) is not None
        }

    def month_inputs_key(store: Store) -> tuple[object, ...]:
        # What recurs, whose key has all the position's and the commitments too; the position's own
        # date, which is UTC's; and what the calendar reads beyond them: who owns each account,
        # what is owed back, the declared limits a card's free figure is made from, and the goals.
        return (
            *recurring_key(store),
            datetime.now(UTC).date().isoformat(),
            repr(store.account_owners()),
            repr(store.receivables()),
            repr(store.payment_labels()),
            repr(store.declared_limit_windows()),
            repr(store.goals()),
        )

    def month_inputs() -> tuple[
        Position,
        list[Commitment],
        RecurringFindings | None,
        FreeFigures,
        FlowReading,
        GoalsView | None,
    ]:
        from .analysis.flows import NOTHING, has_checked_legs, read_flows
        from .analysis.free_position import build_free

        position = position_data()
        on = date.fromisoformat(position.as_of)
        with Store(db_path) as store:
            commitments = store.commitments()
            owners = store.account_owners()
            receivables = store.receivables()
            limits = limits_in_force(store, on)
            goals = goals_of(store, position, on)
            labelled = {ref: labels for ref, (_day, labels) in store.payment_labels().items()}
        findings = recurring_data() if commitments or receivables or labelled else None
        found = findings.series if findings is not None else []
        free = build_free(
            position,
            commitments,
            found,
            today=on,
            limits=limits,
            owners=owners,
            goals_share=goals.share_total if goals else None,
            goals_sharing=goals.sharing if goals else 0,
        )
        flows = NOTHING
        if findings is not None and (has_checked_legs(commitments) or receivables or labelled):
            flows = read_flows(
                commitments,
                findings.movers,
                findings.entity_names,
                {str(a.ref): a for a in free.accounts},
                on,
                receivables,
                labelled,
            )
        return position, commitments, findings, free, flows, goals

    month_memo: KeyedMemo[
        tuple[
            Position,
            list[Commitment],
            RecurringFindings | None,
            FreeFigures,
            FlowReading,
            GoalsView | None,
        ]
    ] = KeyedMemo(month_inputs_key, name="this month", epoch=rebuild_epoch)

    def this_month_data(ahead: bool) -> ThisMonth:
        """The month's calendar over Position's own figures, read once for Today's note and the
        page together (`month_memo`): the detector is the cost, and it is not run when no
        commitment is confirmed."""
        from .analysis.this_month import build_this_month

        with Store(db_path) as store:
            position, commitments, findings, free, flows, goals = month_memo.get(
                store, month_inputs
            )
        return build_this_month(
            position,
            commitments,
            findings.series if findings is not None else [],
            free,
            payments=findings.movers if findings is not None else (),
            today=date.fromisoformat(position.as_of),
            ahead=ahead,
            flows=flows,
            goals=goals,
        )

    def this_month_note() -> MonthNote | None:
        """What Today says of the month, or None. A household that has confirmed nothing pays one
        select."""
        from .analysis.this_month import note_of

        with Store(db_path) as store:
            if not store.commitments() and not store.receivables():
                return None
        note = note_of(this_month_data(False))
        return note if note.worth_saying() else None

    def ownership_act(action: str, form: dict[str, list[str]]) -> str:
        """One press on an account's ownership. The account is checked against the references the
        store holds, so a press cannot declare ownership of a name nothing holds."""
        from .analysis.ownership import apply_press

        with Store(db_path) as store:
            held = [str(record.ref) for record in store.declared_accounts()]
            return apply_press(store, action, form, accounts=held)

    def owed_row(anchor: str) -> Transaction | None:
        """The transaction a row's anchor names, in one select."""
        from .read.ledger import row_anchor

        with Store(db_path) as store:
            return store.transaction_by_key(row_anchor, anchor)

    def receivable_act(action: str, form: dict[str, list[str]]) -> tuple[str, str, str]:
        """One press on what is owed back. A declaration finds its transaction again among those
        held, so a press on a page that has gone stale is refused and never applied to another."""
        from .analysis.receivable_press import ACT_DECLARE, apply_press

        with Store(db_path) as store:
            rows = store.all_transactions() if action == ACT_DECLARE else []
            return apply_press(store, action, form, rows)

    def split_row(anchor: str) -> tuple[Transaction | None, Split | None, int]:
        """The transaction a row's anchor names, its split, and how many parts the form offers."""
        from .analysis.split_press import PARTS_OFFERED
        from .read.ledger import row_anchor

        with Store(db_path) as store:
            row = store.transaction_by_key(row_anchor, anchor)
            return row, store.splits().get(row.entity_id) if row else None, PARTS_OFFERED

    def label_row(anchor: str) -> tuple[Transaction | None, tuple[str, ...], tuple[str, ...]]:
        """The transaction a row's anchor names, its labels, and every label in use, one of each
        however it is cased."""
        from .ingest.label_records import labels_in_use
        from .read.ledger import row_anchor

        with Store(db_path) as store:
            row = store.transaction_by_key(row_anchor, anchor)
            labelled = store.payment_labels()
            used = labels_in_use(
                [*(labels for _day, labels in labelled.values())],
                [r.label for r in store.receivables()],
            )
        held = labelled.get(row.entity_id) if row else None
        return row, held[1] if held else (), used

    def label_act(form: dict[str, list[str]]) -> tuple[str, str, str]:
        """The press on a payment's labels; the payment is found again among those held."""
        from .analysis.label_press import apply_press

        with Store(db_path) as store:
            return apply_press(store, form, store.all_transactions())

    def split_act(action: str, form: dict[str, list[str]]) -> tuple[str, str, str]:
        """One press on a payment's split; the payment is found again among those held."""
        from .analysis.split_press import apply_press

        with Store(db_path) as store:
            return apply_press(store, action, form, store.all_transactions())

    def goals_data() -> GoalsView:
        """Where each goal stands against the held position, for the Goals page."""
        from .analysis.goals import build_goals

        position = position_data()
        with Store(db_path) as store:
            declared = store.goals()
        return build_goals(declared, position, today=date.fromisoformat(position.as_of))

    def goals_act(action: str, form: dict[str, list[str]]) -> str:
        """One press on the Goals page. A refusal is a `GoalRefused`, with nothing changed."""
        from .analysis.goals import apply_press

        position = position_data()
        with Store(db_path) as store:
            return apply_press(
                store, position, action, form, today=date.fromisoformat(position.as_of)
            )

    def recurring_act(action: str, form: dict[str, list[str]]) -> str:
        """One press on the Recurring page: the series it names is found again from the
        transactions, so that a press made on a page that has gone stale is refused and never
        applied to a different series. A refusal is a `CommitmentRefused`."""
        from .analysis.commitments import apply_press

        findings = recurring_data()
        with Store(db_path) as store:
            return apply_press(store, findings.series, action, form, today=findings.today)

    def _held_labels(
        store: Store,
        rows: Sequence[Transaction],
        named: Sequence[Named],
        names: AccountsShown | None = None,
    ) -> dict[str, str]:
        """The label pages show for each of the household's accounts a row is a transfer to
        ("your <label>"). Nothing is read where no row is one, and `names` is passed where the
        page has them already: reading them is a dozen statements the pages are budgeted without."""
        wanted = {item.name for item in named if item.name.startswith(HELD_PREFIX)}
        if not wanted:
            return {}
        accounts = {t.account_id for t in rows if HELD_PREFIX + t.account_id in wanted}
        labels: dict[str, str] = {}
        if accounts:
            shown = names if names is not None else account_names(store)
            labels = {ref: shown.of(ref).label for ref in accounts}
        if len(accounts) < len(wanted):
            # What is left is a transfer to an account declared external, which no row of its own
            # is filed under and which `account_names` does not list.
            labels |= {
                ref: label
                for ref, label in store.external_labels().items()
                if HELD_PREFIX + ref in wanted
            }
        return labels

    def _held_origins(store: Store) -> dict[str, NameOrigin]:
        """How each name the store holds came to have it, with the source of a stated one."""
        from .analysis.recurring import counts_as_occurrence

        rows = [t for t in store.all_transactions() if counts_as_occurrence(t)]
        _fields, _links, named = name_rows(
            rows,
            store.confirmed_transfer_pairs(),
            refused=refused_links(store), policy=rule_policy(store),
            external=store.declared_identifiers(),
        )
        return name_origins(named, [t.source for t in rows])

    def _held_links(store: Store) -> Mapping[str, Alias]:
        """The links the rows teach now, less those the owner refused: what a press on a learned
        line is checked against."""
        from .analysis.recurring import counts_as_occurrence

        rows = [t for t in store.all_transactions() if counts_as_occurrence(t)]
        _fields, links, _named = name_rows(
            rows,
            store.confirmed_transfer_pairs(),
            refused=refused_links(store), policy=rule_policy(store),
            external=store.declared_identifiers(),
        )
        return links

    def _shape_counts(store: Store) -> dict[str, int]:
        return {n: o.rows for n, o in _held_origins(store).items()}

    def _notes(
        store: Store,
        rows: Sequence[Transaction],
        named: Sequence[Named],
        pairs: Collection[tuple[str, str]],
        names: AccountsShown,
    ) -> dict[str, str]:
        """Why a transfer to a held account has no other leg, by entity: said only where some
        row is a transfer to a held account, so a store without one pays no statement."""
        from .analysis.external_accounts import other_leg_notes
        from .read.overview import first_row_dates

        if not any(item.name.startswith(HELD_PREFIX) for item in named):
            return {}
        return other_leg_notes(rows, named, pairs, first_row_dates(store), names)

    def _covered(
        t: Transaction,
        item: Named,
        names: AccountsShown,
        notes: Mapping[str, str] | None = None,
    ) -> Covered:
        from .read.ledger import row_anchor

        return Covered(
            t.value_date,
            t.account_id,
            names.of(t.account_id).label,
            t.amount_minor,
            t.currency,
            t.description,
            row_anchor(t.entity_id),
            counterparty=t.counterparty,
            kind=item.kind,
            via=item.via,
            support=item.support,
            linked_by=item.linked_by,
            tested=item.tested,
            note=(notes or {}).get(t.entity_id, ""),
        )

    def entities_data() -> EntitiesView:
        """Every payee name held across every account with its transactions, and the entities
        made from them - one whole-table read of the transactions, whatever the store's size."""
        from .analysis.entities import (
            COVERED_SHOWN,
            entities_of,
            name_readings,
            rule_views,
            view_of,
        )
        from .analysis.entity_ties import row_ties
        from .analysis.recurring import counts_as_occurrence

        with Store(db_path) as store:
            rows = [t for t in store.all_transactions() if counts_as_occurrence(t)]
            names = account_names(store)
            refusals = refused_links(store)
            policy = rule_policy(store)
            pairs = store.confirmed_transfer_pairs()
            fields, links, named = name_rows(
                rows,
                pairs,
                refused=refusals,
                policy=policy,
                external=store.declared_identifiers(),
            )
            rule_lines, learning = rule_views(fields, links, policy, refusals)
            notes = _notes(store, rows, named, pairs, names)
            listed: dict[str, list[Covered]] = {}
            order = sorted(
                range(len(rows)),
                key=lambda i: (rows[i].value_date, rows[i].entity_id),
                reverse=True,
            )
            for i in order:
                shape = named[i].name
                shown = listed.setdefault(shape, [])
                if shape and len(shown) < COVERED_SHOWN:
                    shown.append(_covered(rows[i], named[i], names, notes))
            origins = name_origins(named, [t.source for t in rows])
            counts = {n: o.rows for n, o in origins.items()}
            unheld, declined = unheld_accounts(rows, named, dismissed_keys(store), names)
            return view_of(
                counts,
                entities_of(store, counts),
                {shape: tuple(found) for shape, found in listed.items() if shape},
                origins,
                name_readings(fields, named),
                display_names(fields, named, _held_labels(store, rows, named, names)),
                row_ties(fields, named),
                unheld,
                declined,
                rule_lines,
                learning.shared,
                policy.settings,
                held_choices=held_choices(store, names),
            )

    def entities_act(action: str, form: dict[str, list[str]]) -> str:
        from .analysis.entity_actions import (
            CHILD,
            EXTERNAL_ACTIONS,
            KEEP_LINK,
            MERGE,
            REFUSE_LINK,
            RULE_ACTIONS,
            SPLIT,
            SPLIT_LOCATIONS,
            apply_action,
            apply_external_action,
            apply_rule_action,
        )
        from .analysis.recurring import counts_as_occurrence

        with Store(db_path) as store:
            if action in RULE_ACTIONS:
                rows = [t for t in store.all_transactions() if counts_as_occurrence(t)]
                fields, _links, _named = name_rows(
                    rows,
                    store.confirmed_transfer_pairs(),
                    refused=refused_links(store),
                    policy=rule_policy(store),
                    external=store.declared_identifiers(),
                )
                return apply_rule_action(store, fields, action, form)
            if action in EXTERNAL_ACTIONS:
                rows = [t for t in store.all_transactions() if counts_as_occurrence(t)]
                _fields, _links, named = name_rows(
                    rows,
                    store.confirmed_transfer_pairs(),
                    refused=refused_links(store), policy=rule_policy(store),
                    external=store.declared_identifiers(),
                )
                return apply_external_action(store, rows, named, action, form)
            origins = (
                _held_origins(store) if action in (MERGE, SPLIT, CHILD, SPLIT_LOCATIONS) else {}
            )
            known = {name: origin.rows for name, origin in origins.items()}
            links = _held_links(store) if action in (KEEP_LINK, REFUSE_LINK) else None
            labels: dict[str, str] | None = None
            if action == SPLIT_LOCATIONS:
                held = [t for t in store.all_transactions() if counts_as_occurrence(t)]
                named_fields, _named_links, named_rows = name_rows(
                    held,
                    store.confirmed_transfer_pairs(),
                    refused=refused_links(store),
                    policy=rule_policy(store),
                    external=store.declared_identifiers(),
                )
                labels = display_names(named_fields, named_rows)
            return apply_action(
                store, known, action, form, origins=origins, links=links, shown_as=labels
            )

    def entity_page(entity_id: int) -> EntityPage | None:
        """One entity with every name under it and the newest transactions of each: one
        whole-table read of the transactions, whatever the store's size."""
        from .analysis.entities import COVERED_SHOWN, entities_of, entity_page_of
        from .analysis.recurring import counts_as_occurrence

        with Store(db_path) as store:
            rows = [t for t in store.all_transactions() if counts_as_occurrence(t)]
            policy = rule_policy(store)
            pairs = store.confirmed_transfer_pairs()
            fields, links, named = name_rows(
                rows,
                pairs,
                refused=refused_links(store),
                policy=policy,
                external=store.declared_identifiers(),
            )
            origins = name_origins(named, [t.source for t in rows])
            counts = {n: o.rows for n, o in origins.items()}
            entities = entities_of(store, counts)
            found = next((e for e in entities if e.id == entity_id), None)
            if found is None:
                return None
            names = account_names(store)
            wanted = set(found.shapes)
            notes = _notes(store, rows, named, pairs, names)
            listed: dict[str, list[Covered]] = {}
            order = sorted(
                range(len(rows)),
                key=lambda i: (rows[i].value_date, rows[i].entity_id),
                reverse=True,
            )
            for i in order:
                shape = named[i].name
                if shape not in wanted:
                    continue
                shown = listed.setdefault(shape, [])
                if len(shown) < COVERED_SHOWN:
                    shown.append(_covered(rows[i], named[i], names, notes))
            return entity_page_of(
                entity_id,
                entities,
                store.entity_rules(),
                counts,
                {shape: tuple(covered) for shape, covered in listed.items()},
                origins,
                display_names(fields, named, _held_labels(store, rows, named, names)),
                links,
                policy.origins,
            )

    def entity_trial(entity_id: int, kind: str, words: str) -> RuleTrial:
        """What keeping a rule on the entity would attach, writing nothing."""
        from .analysis.entities import trial_rule

        with Store(db_path) as store:
            return trial_rule(
                store.entities_with_shapes(),
                store.entity_rules(),
                store.entity_exclusions(),
                _shape_counts(store).keys(),
                entity_id,
                kind,
                words,
            )

    def preview_kept_statement(artefact_id: int, account_id: str) -> MatcherPreview | None:
        """How the matcher would resolve a kept statement's transactions against an account,
        counted with the dry run `check_assignment` uses and writing nothing.

        None where the statement is not kept, is not read by any parser, or is refused by the
        one that reads it: a count of what cannot be read is no answer.
        """
        from .core.namespaces import validate_canonical_name
        from .ingest.parsers.uk_banks import detect

        destination = account_id.strip()
        try:
            validate_canonical_name(destination)
        except ValueError:
            return None
        with Store(db_path) as store:
            row = store.connection.execute(
                "SELECT payload FROM raw_artefacts WHERE rowid = ? AND source = 'statement'",
                (artefact_id,),
            ).fetchone()
            if row is None:
                return None
            payload = bytes(row["payload"])
            try:
                incoming = list(detect(payload).parse(payload, account_id=destination))
            except (DataError, ValueError):
                return None
            return preview_reconcile(
                store,
                incoming,
                space_blind=families_of(store, _account_map(store)).blind_in,
                transfers=True,
            )

    def review_statement_section(
        artefact_id: int, section_key: str, account_id: str
    ) -> DoubtReport | None:
        """The doubt assigning one section would raise, writing nothing."""
        from .verify.statement_sections import review_section

        with Store(db_path) as store:
            return review_section(
                store,
                artefact_id=artefact_id,
                section_key=section_key,
                account=account_id,
                account_map=_account_map(store),
            )

    def assign_kept_statement(
        artefact_id: int, account_id: str, *, doubt_acknowledged: bool = False
    ) -> str:
        """Give a kept statement its account, then read it in.

        The statement was landed before anyone decided whose it was, which
        is what let it be kept at all. Assigning it is therefore the same
        correction the refile flow makes to a misfiled import, followed by
        the ordinary parse - the rows resolve against the same identity
        rules as an API pull, and the parser's own arithmetic gate still
        refuses a document whose rows do not carry its declared balances.

        Read BEFORE it is filed: a statement the gate refuses must stay
        waiting for an account, not sit under one with no rows - which a
        later rebuild would then replay into the same refusal.
        Only a kept statement is assigned; any other artefact id is
        refused, because refiling a feed payload would corrupt its filing.

        A doubt about whose the statement is stops the assignment unless
        `doubt_acknowledged` says a person has seen it and chose to go on; the
        result sentence then quotes it.
        """
        from .core.namespaces import validate_canonical_name
        from .ingest.pipeline import ImportSummary, reconcile_batch

        destination = account_id.strip()
        if not destination:
            return "No account was named, so nothing was assigned."
        try:
            validate_canonical_name(destination)
        except ValueError as exc:
            return f"Not assigned: {exc}"
        with Store(db_path) as store:
            checked = _checked_statement(store, artefact_id, destination)
            if isinstance(checked, str):
                return checked
            row, parser, incoming, check = checked
            refusal = check.refusal(acknowledged=doubt_acknowledged)
            if refusal is not None:
                return refusal
            store.refile_artefact(artefact_id, destination)
            summary = ImportSummary(artefact_new=False)
            reconcile_batch(
                store,
                incoming,
                digest=str(row["digest"]),
                summary=summary,
                space_blind=families_of(store, _account_map(store)).blind_in,
            )
            void_declined_items(store)
            summary.folded += fold_space_copies(store, _account_map(store)).newly_folded
            summary.same_money_folded += fold_same_money(store, _account_map(store)).newly_folded
            settle_review_flags(store)
            recheck_protections(store)
        return (
            f"{row['origin']} assigned to {destination} and read by "
            f"{parser.source}: {summary.describe()}; {check.outcome_note}"
        )

    def assign_statement_section(
        artefact_id: int,
        section_key: str,
        account_id: str,
        *,
        doubt_acknowledged: bool = False,
    ) -> str:
        """Give one account of a kept "all accounts" statement its account.

        See `statement_sections.assign_section`: the statement stays
        unassigned as a whole, the choice is recorded as declared state, and
        the section's rows go through the same reconcile path as any other.
        """
        from .verify.statement_sections import assign_section

        with Store(db_path) as store:
            return assign_section(
                store,
                artefact_id=artefact_id,
                section_key=section_key,
                account=account_id,
                account_map=_account_map(store),
                doubt_acknowledged=doubt_acknowledged,
            )

    def statement_payload(artefact_id: int) -> tuple[str, bytes] | None:
        # PDFs only: it answered 200 for every artefact in the store, feed
        # payloads and CSVs included, and printed "could not be read as a PDF".
        # An imported PDF is served too, because its artefact page links here.
        with Store(db_path) as store:
            row = store.connection.execute(
                "SELECT origin, payload FROM raw_artefacts WHERE rowid = ? "
                "AND (source = 'statement' OR media_type = 'application/pdf')",
                (artefact_id,),
            ).fetchone()
        if row is None:
            return None
        return str(row["origin"]), bytes(row["payload"])

    def kept_statement_view(
        artefact_id: int,
        mask: bool,
        account_of: Callable[[str], str],
        whole_account: str,
    ) -> tuple[str, Findings] | None:
        """A kept statement's shape and what its reader found, from its stored extraction.

        The shape is the stored masked one when `mask` is set, so a page as first served shows
        nothing it did not show before; the real text is only laid out when the caller is in a
        values sitting. None where the statement has no extraction at the current version, and
        the document is never read.
        """
        from .ingest.statement_extraction import serving
        from .ingest.statement_extraction import stored as stored_extraction
        from .ingest.statement_shape import shape_of_extraction
        from .verify.reader_findings import findings_of

        with Store(db_path) as store, serving(store, strict=True):
            row = store.connection.execute(
                "SELECT digest, payload FROM raw_artefacts WHERE rowid = ? "
                "AND (source = 'statement' OR media_type = 'application/pdf')",
                (artefact_id,),
            ).fetchone()
            if row is None:
                return None
            extraction = stored_extraction(store, str(row["digest"]))
            if extraction is None:
                return None
            description = (
                extraction.masked_shape
                if mask
                else shape_of_extraction(
                    extraction.raw.lines,
                    extraction.raw.table,
                    extraction.raw.page_count,
                ).describe()
            )
            found = findings_of(
                bytes(row["payload"]), account_of=account_of, whole_account=whole_account
            )
        return description, found

    def kept_statement_ids() -> set[int]:
        """The ids that are kept statements - cheap, unlike `kept_statements`."""
        with Store(db_path) as store:
            rows = store.connection.execute(
                "SELECT rowid FROM raw_artefacts WHERE source = 'statement'"
            ).fetchall()
        return {int(row["rowid"]) for row in rows}

    # Keyed by digest, which is a hash of the bytes the parser reads, so a
    # cached answer cannot go stale while this process runs: the same bytes
    # always meet the same parsers. Reading a PDF's text is slow enough that
    # re-reading every kept statement on each page view is not affordable.
    parser_by_digest: dict[str, str | None] = {}
    #: (rows read, why refused) per digest, from reading the statement
    #: without storing anything.
    #: A parser that recognises a statement may still refuse it, so
    #: "recognised" alone told a person a statement was ready when its own
    #: balances did not carry.
    #: Each is (rows it lists or None, why it is refused, first and last day it lists).
    reading_by_digest: dict[str, tuple[int | None, str, tuple[str, str]]] = {}
    #: Which issuer names each statement's text holds; see `statement_names`.
    names_by_digest: dict[str, list[tuple[str, int]]] = {}
    #: A multi-account statement's sections; absent for a statement read whole,
    #: and for one whose sections cannot be told apart (that is its refusal).
    #: Keyed by digest for the same reason.
    sections_by_digest: dict[str, list[SectionReading]] = {}
    #: The account label a document read whole prints ("" where none), by digest.
    heading_by_digest: dict[str, str] = {}

    def _trial_reading(
        parser: StatementParser, payload: bytes
    ) -> tuple[int | None, str, tuple[str, str]]:
        import re

        from .core.errors import DataError

        try:
            days = sorted(
                item.value_date.isoformat()
                for item in parser.parse(payload, account_id=UNASSIGNED_ACCOUNT)
            )
        except (DataError, ValueError) as exc:
            # Shown on a GET: a refusal states a discrepancy in figures, so
            # every digit is masked and the words are kept.
            return None, re.sub(r"\d", "9", str(exc))[:300], ("", "")
        return len(days), "", (days[0], days[-1]) if days else ("", "")

    def kept_statements() -> list[dict[str, object]]:
        """Every kept statement, however old and however many.

        Unlike `artefact_index` there is no LIMIT: a capped list buried
        statements under newer feed payloads, which is why this exists.
        """
        from .core.errors import DataError
        from .ingest.parsers.credit_union_pdf import section_key
        from .ingest.parsers.pdf_statements import PdfStatementParser
        from .ingest.parsers.uk_banks import detect
        from .ingest.statement_extraction import Extracted, serving
        from .ingest.statement_extraction import stored as stored_extraction
        from .verify.statement_sections import masked, section_token

        def divided_by(
            parser: StatementParser, extraction: Extracted
        ) -> list[SectionReading] | str | None:
            """What a document divides into, from its stored extraction: its sections, or
            why they cannot be told apart (digit-masked, because it is shown on a GET), or
            None for a document read whole."""
            if not isinstance(parser, PdfStatementParser):
                return None
            if extraction.sections is not None:
                return extraction.sections
            if extraction.sections_error:
                return masked(extraction.sections_error)[:300]
            return None

        # Strict: a page never reads a PDF, so a document without a stored extraction raises
        # where a parser would have read it, and is listed as not yet extracted instead.
        with Store(db_path) as store, serving(store, strict=True):
            rows = store.connection.execute(
                "SELECT rowid, digest, origin, fetched_at, account_ref "
                "FROM raw_artefacts WHERE source = 'statement' ORDER BY rowid"
            ).fetchall()
            assignments = store.statement_section_assignments()
            held_by: dict[tuple[str, str], str] = {
                (item.digest, item.section_key): item.account_ref for item in assignments
            }
            # Offered for another statement's section of the same key: the most
            # recent choice, since assignments come oldest first.
            offered_for: dict[str, str] = {
                item.section_key: item.account_ref for item in assignments
            }
            listing: list[dict[str, object]] = []
            for row in rows:
                digest = str(row["digest"])
                if digest not in parser_by_digest:
                    extraction = stored_extraction(store, digest)
                    if extraction is None:
                        # Not remembered: the rebuild fills the row, and the next view says
                        # what the document is. A page never reads the document itself.
                        listing.append(
                            {
                                "id": int(row["rowid"]),
                                "origin": str(row["origin"]),
                                "fetched_at": str(row["fetched_at"]),
                                "account_ref": str(row["account_ref"]),
                                "parser": None,
                                "rows": None,
                                "refusal": "",
                                "listed_days": ["", ""],
                                "names": [],
                                "sections": [],
                                "heading": "",
                                "heading_label": "",
                                "heading_given": [],
                                "not_extracted": True,
                            }
                        )
                        continue
                    held = store.connection.execute(
                        "SELECT payload FROM raw_artefacts WHERE rowid = ?",
                        (row["rowid"],),
                    ).fetchone()
                    payload = bytes(held["payload"])
                    try:
                        parser = detect(payload)
                    except (DataError, ValueError):
                        parser_by_digest[digest] = None
                        reading_by_digest[digest] = (None, "", ("", ""))
                    else:
                        parser_by_digest[digest] = parser.source
                        divided = divided_by(parser, extraction)
                        if isinstance(divided, list):
                            sections_by_digest[digest] = divided
                            reading_by_digest[digest] = (None, "", ("", ""))
                        elif isinstance(divided, str):
                            reading_by_digest[digest] = (None, divided, ("", ""))
                        else:
                            reading_by_digest[digest] = _trial_reading(parser, payload)
                            try:
                                heading_by_digest[digest] = (
                                    parser.heading(payload)
                                    if isinstance(parser, PdfStatementParser)
                                    else ""
                                )
                            except (DataError, ValueError):
                                heading_by_digest[digest] = ""
                    # A document not readable as a PDF at all has no names, and the parser
                    # column already says nothing reads it.
                    names_by_digest[digest] = extraction.names
                rows_read, refusal, listed_days = reading_by_digest[digest]
                divided_sections = sections_by_digest.get(digest)
                listing.append(
                    {
                        "id": int(row["rowid"]),
                        "origin": str(row["origin"]),
                        "fetched_at": str(row["fetched_at"]),
                        "account_ref": str(row["account_ref"]),
                        "parser": parser_by_digest[digest],
                        "rows": rows_read,
                        "refusal": refusal,
                        "listed_days": list(listed_days),
                        "names": names_by_digest[digest],
                        # Per account of a multi-account statement, shown on a
                        # GET: so the label and the reason are digit-masked and
                        # nothing but a count of rows is stated.
                        "sections": [
                            {
                                "token": section_token(item.key),
                                "label": masked(item.label),
                                "rows": item.rows,
                                "listed_days": [
                                    min(
                                        (
                                            r.value_date.isoformat()
                                            for r in item.reading.transactions
                                        ),
                                        default="",
                                    ),
                                    max(
                                        (
                                            r.value_date.isoformat()
                                            for r in item.reading.transactions
                                        ),
                                        default="",
                                    ),
                                ],
                                "refusal": masked(item.refusal)[:300],
                                "account": held_by.get((digest, item.key), ""),
                                "suggested": offered_for.get(item.key, ""),
                                "given": [],
                            }
                            for item in divided_sections
                        ]
                        if divided_sections
                        else [],
                        # A document read whole that prints the label of the one account it
                        # covers: the token stands for the label as a section's does.
                        "heading": (
                            section_token(section_key(heading_by_digest[digest]))
                            if heading_by_digest.get(digest)
                            else ""
                        ),
                        "heading_label": masked(heading_by_digest.get(digest, "")),
                        "heading_given": [],
                        "not_extracted": False,
                    }
                )
        # What each heading has been given, from every earlier decision about it: a section
        # assigned under that label, and a document read whole that prints it and was filed.
        # Every account is kept, not the latest, because a heading given two accounts is a
        # question for the owner and a guess made from the newest of them is a wrong answer.
        given_by_token: dict[str, set[str]] = {}
        for item in assignments:
            given_by_token.setdefault(section_token(item.section_key), set()).add(
                item.account_ref
            )
        for entry in listing:
            if entry["heading"] and entry["account_ref"] != UNASSIGNED_ACCOUNT:
                given_by_token.setdefault(str(entry["heading"]), set()).add(
                    str(entry["account_ref"])
                )
        for entry in listing:
            if entry["heading"]:
                entry["heading_given"] = sorted(given_by_token.get(str(entry["heading"]), ()))
            parts = entry["sections"]
            for part in parts if isinstance(parts, list) else []:
                part["given"] = sorted(given_by_token.get(str(part["token"]), ()))
        return listing

    def kept_statement_count(ref: str) -> int:
        with Store(db_path) as store:
            filed = store.connection.execute(
                "SELECT COUNT(DISTINCT digest) FROM raw_artefacts "
                "WHERE source = 'statement' AND account_ref = ?",
                (ref,),
            ).fetchone()[0]
            sections = sum(
                1 for item in store.statement_section_assignments() if item.account_ref == ref
            )
        return int(filed) + sections

    def account_term_notes(today: date) -> dict[str, str]:
        """The note each account's row of Today carries about its declared terms.

        Statements are read only for an account that declares a rate, since a rate that differs
        can only be found against one.
        """
        from .ingest.statement_terms import account_readings
        from .read.account_about import row_notice

        notes: dict[str, str] = {}
        with Store(db_path) as store:
            for record in store.declared_accounts():
                if not (record.rates or record.limits):
                    continue
                rates = (
                    facts_from_readings(account_readings(store, str(record.ref))).rates
                    if record.rates
                    else ()
                )
                note = row_notice(record, rates, today)
                if note:
                    notes[str(record.ref)] = note
            # An export file is a thing to do only where one could state the party
            # (`PartyStated.askable`); a note about terms comes first, as the row has one slot.
            for ref, party in party_stated_all(store).items():
                if party.askable and party.stretches and ref not in notes:
                    notes[ref] = party_row_words(party)
        return notes

    def artefact_index() -> list[dict[str, object]]:
        import json as _json

        with Store(db_path) as store:
            rows = store.connection.execute(
                "SELECT rowid, source, account_ref, fetched_at, length(payload) AS size, "
                "origin, request_meta FROM raw_artefacts ORDER BY fetched_at DESC LIMIT 500"
            ).fetchall()
        listing = []
        for row in rows:
            # Both of these have taken the page down rather than a row.
            # `length(payload)` is NULL when the payload is, and a stored
            # meta of "null" parses to None - so a value that is PRESENT
            # but empty reached code expecting a number and a mapping.
            # Neither is worth losing four hundred readable rows over.
            try:
                parsed = _json.loads(row["request_meta"]) if row["request_meta"] else {}
            except ValueError:
                parsed = None
            meta = parsed if isinstance(parsed, dict) else {}
            listing.append(
                {
                    "id": row["rowid"],
                    "source": row["source"],
                    "account_ref": row["account_ref"],
                    "fetched_at": row["fetched_at"],
                    "bytes": row["size"] if row["size"] is not None else 0,
                    "bytes_known": row["size"] is not None,
                    "origin": row["origin"],
                    "trigger": meta.get("trigger", "unrecorded"),
                }
            )
        return listing

    def artefact_detail(artefact_id: int, with_payload: bool = False) -> dict[str, object] | None:
        import json as _json

        from .ingest.rawview import summarise

        with Store(db_path) as store:
            row = store.connection.execute(
                "SELECT rowid, digest, source, account_ref, fetched_at, media_type, "
                "origin, payload, request_meta FROM raw_artefacts WHERE rowid = ?",
                (artefact_id,),
            ).fetchone()
            if row is None:
                return None
            # Every name these bytes have been seen under, not just the
            # first: the folder a statement was uploaded from and the
            # window a fetch asked for are facts about this artefact that
            # the payload does not state.
            origins = store.origins_for_artefact(
                str(row["digest"]), str(row["account_ref"]), str(row["source"])
            )
        meta, provenance = request_meta_and_provenance(str(row["request_meta"] or ""))
        detail: dict[str, object] = {
            "id": row["rowid"],
            "source": row["source"],
            "account_ref": row["account_ref"],
            "fetched_at": row["fetched_at"],
            "origin": row["origin"],
            "origins": origins,
            "request_meta": meta,
            "provenance": provenance,
            # Carried as well as summarised, because `summarise` reports
            # fields only for JSON: the media type is the one fact on this
            # detail that can tell a page a document has a LAYOUT worth
            # offering rather than records worth counting.
            "media_type": row["media_type"],
            "summary": summarise(row["payload"], row["media_type"]),
        }
        if with_payload:
            # Pretty at DISPLAY time only - the stored bytes stay verbatim, so
            # the digest keeps verifying them.
            try:
                detail["payload_pretty"] = _json.dumps(_json.loads(row["payload"]), indent=2)
            except (ValueError, UnicodeDecodeError):
                detail["payload_pretty"] = row["payload"].decode("utf-8", "replace")
        return detail

    def holdings() -> list[SourceCoverage]:
        with Store(db_path) as store:
            return list(held_coverage(store))

    def historical_spaces_report() -> list[dict[str, object]]:
        """Recovered Spaces, with where each stands.

        Read-only. The press is a separate hook reached by POST, because
        it writes accounts into a store of real financial history and
        the recovery's first live run offered the current account as a deleted
        Space - reporting first is what turned that into a line somebody read.
        """
        from .ingest.spaces import recover

        with Store(db_path) as store:
            found = recover(store)
            states = space_states(store, _account_map(store), found)
        return [
            {
                "ref": state.ref,
                "name": space.name,
                "first_seen": space.first_seen.isoformat(),
                "last_seen": space.last_seen.isoformat(),
                "transfers": space.transfers,
                "also_known_as": list(space.also_known_as),
                "declared": state.declared,
                "state": state.describe(),
                "unfinished": state.unfinished,
            }
            for space, state in zip(found, states, strict=True)
        ]

    def declare_spaces() -> SpacesPress:
        return finish_recovered_spaces(db_path)

    def agreement_report() -> dict[str, object]:
        """The standing cross-source review, computed fresh on request.

        Built for the bulk-import-then-review workflow: import every
        statement without reading the transient results, then open one page
        that says where the sources disagree, which months a file missed
        while another source has data, and whether any dates transposed.
        """
        with Store(db_path) as store:
            held = store.transactions_by_sighting()
            account_map = _account_map(store)
        by_account: dict[str, list[object]] = {}
        for agreement in agreements(held, sibling_accounts=account_map.accounts_by_source()):
            by_account.setdefault(agreement.account_id, []).append(agreement.outline())
        missing = [
            f"{gap.account_id} / {gap.source}: {gap.month} missing - "
            f"{', '.join(gap.seen_in)} has data for it"
            for gap in gaps(held)
            if gap.contradicted
        ]
        transposed = [item.outline() for item in transpositions(held)]
        return {
            "accounts": [
                {"account": account, "entries": entries}
                for account, entries in sorted(by_account.items())
            ],
            "missing": missing,
            "transposed": transposed,
        }

    def feed_warnings() -> list[str]:
        """Cross-witness staleness: a scheduled feed proven behind by another
        witness's newer rows for the same account."""
        watched = _scheduled_sources()
        if not watched:
            return []
        return [stale.describe() for stale in stale_feeds(holdings(), watched=watched)]

    def declared_accounts() -> list[AccountRecord]:
        with Store(db_path) as store:
            return store.declared_accounts()

    def held_accounts() -> list[str]:
        with Store(db_path) as store:
            return [
                str(row[0])
                for row in store.connection.execute(
                    "SELECT DISTINCT account_id FROM transactions ORDER BY account_id"
                )
            ]

    def known_accounts_data() -> tuple[KnownAccounts, ParentPlan]:
        with Store(db_path) as store:
            account_map = _account_map(store)
            return (
                read_known_accounts(store, account_map, account_names(store)),
                plan_parents(store, account_map),
            )

    def declare_known(refs: list[str]) -> DeclareOutcome:
        with Store(db_path) as store:
            return declare_known_accounts(store, _account_map(store), account_names(store), refs)

    def set_parents(spaces: list[str]) -> ParentOutcome:
        with Store(db_path) as store:
            return set_space_parents(store, _account_map(store), spaces)

    overview_cache = OverviewCache()

    def overview(fresh: bool = False) -> Overview:
        """The home page's Overview, reused for a short stated interval.

        The alert's own evaluation supplies the findings, so the page and the
        notification can never disagree about what is wrong. The result is
        stamped with when it was assembled, so a reused one says how old it is.
        """
        # Fresh while a rebuild runs: an Overview held from before it began would still be
        # reporting the layer the rebuild has since emptied.
        with Store(db_path) as store:
            key: tuple[object, ...] = (store.standing_epoch(), *account_map_stamp())
        return overview_cache.get(
            assemble_overview, fresh=fresh or hold_for(db_path) is not None, key=key
        )

    def assemble_overview() -> Overview:
        now = datetime.now(UTC)
        hold = hold_for(db_path, now)
        with Store(db_path) as store:
            account_map = _account_map(store)
            return build_overview(
                store,
                now=now,
                findings=lambda: collect_alert_findings(db_path, now=now),
                canonical_for_ref=lambda ref: _canonical_for_ref(account_map, ref),
                watched=_scheduled_sources(),
                names=account_names(store),
                actual_bound=(
                    {binding.canonical_id for binding in _actual_bindings()}
                    if os.getenv("ACTUAL_SYNC_ID", "").strip()
                    else None
                ),
                rebuild_status=rebuild_status_for(db_path),
                standings=lambda: account_standings(store),
                movement=lambda: movement_report(store),
                rebuilding=hold,
            )

    def fetch_now(name: str, psu_ip: str | None) -> str:
        """One connection's routine pull from the page, attended; see `attended_fetch`."""

        def pull(target: str, address: str | None, trigger: str) -> int | None:
            captured: list[PullResult] = []
            _pull(
                target,
                db_path,
                None,
                psu_ip=address,
                trigger=trigger,
                on_result=captured.append,
                raise_errors=True,
            )
            summary = captured[0].summary if captured else None
            return summary.inserted if summary is not None else None

        def known() -> set[str]:
            names = set(ConnectionStore(store_path).in_use())
            if _starling_token_present():
                names.add(STARLING_TARGET)
            return names

        return start_press(
            name=name,
            psu_ip=psu_ip,
            db_path=db_path,
            connections=known,
            pull=pull,
            account_map=_account_map,
            busy_note=lambda: rebuild_in_progress_note(db_path),
        )

    def declare_account(record: AccountRecord) -> AccountRecord:
        """Declare or edit one account, from the page rather than the host.

        A store per call, like every other hook here: the pages run on the
        server's threads and a sqlite connection belongs to the thread that
        opened it. The store refuses a new reference for an account it holds
        anything under; a binding is in the account map, so it is asked here.
        """
        with Store(db_path) as store:
            held = next(
                (
                    known.ref
                    for known in store.declared_accounts()
                    if record.stable_id is not None and known.stable_id == record.stable_id
                ),
                record.ref,
            )
            if held != record.ref and _account_map(store).sources_for(held):
                raise DataError(reference_is_fixed(str(held)))
            return store.declare_account(record)

    def account_identifier_view(
        ref: str,
    ) -> tuple[list[IdentifierEntry], dict[str, tuple[date, date]]]:
        """An account's declared numbers and the days payments state them: two selects."""
        with Store(db_path) as store:
            entries = store.identifier_entries(AccountRef(ref))
            return entries, store.identifier_sightings(
                [e.value for e in entries if e.kind == ACCOUNT_KIND]
            )

    def add_identifier(ref: str, kind: str, value: str, valid_from: str, valid_to: str) -> bool:
        """Say an account answers to a number as typed; a `DataError` says why not."""
        with Store(db_path) as store:
            return store.add_account_identifier(
                AccountRef(ref),
                value,
                kind=kind,
                valid_from=checked_day(valid_from),
                valid_to=checked_day(valid_to),
            )

    def remove_identifier(ref: str, entry: int) -> bool:
        with Store(db_path) as store:
            return store.remove_account_identifier(AccountRef(ref), entry)

    return WebConfig(
        client_id=client_id,
        client_secret=current_secret,
        redirect_uri=redirect_uri,
        # Carried to the page so an unconfigured provider is STATED there rather
        # than inferred from an absent form - the difference between a deployment
        # that does not do banks and one whose bank section is broken today.
        bank_authorisation=bank_authorisation,
        connection_store=ConnectionStore(store_path),
        start_backfill=start_backfill,
        preflight=preflight,
        holdings=holdings,
        feed_warnings=feed_warnings,
        agreement_report=agreement_report,
        historical_spaces=historical_spaces_report,
        declare_spaces=declare_spaces,
        extendables=extendables,
        extend_window=extend_window,
        fetch_now=fetch_now,
        artefact_index=artefact_index,
        keep_statement=keep_statement,
        statement_digests_held=statement_digests_held,
        statement_payload=statement_payload,
        kept_statement_view=kept_statement_view,
        assign_kept_statement=assign_kept_statement,
        assign_statement_section=assign_statement_section,
        review_kept_statement=review_kept_statement,
        preview_kept_statement=preview_kept_statement,
        review_statement_section=review_statement_section,
        kept_statements=kept_statements,
        kept_statement_count=kept_statement_count,
        account_term_notes=account_term_notes,
        kept_statement_ids=kept_statement_ids,
        artefact_detail=artefact_detail,
        refile_artefact=(lambda artefact_id, account: _refile(db_path, artefact_id, account)),
        move_statement_section=(
            lambda artefact_id, section, account: _move_section(
                db_path, artefact_id, section, account
            )
        ),
        recurring_data=recurring_data,
        recurring_act=recurring_act,
        goals_data=goals_data,
        goals_act=goals_act,
        entities_data=entities_data,
        entities_act=entities_act,
        entity_page=entity_page,
        entity_trial=entity_trial,
        attempts_index=attempts_index,
        extend_max=extend_max,
        account_shape=account_shape,
        bind_account=bind_account,
        provider_knowledge=provider_knowledge,
        starling_status=starling_status,
        account_names=account_names,
        declared_accounts=declared_accounts,
        held_accounts=held_accounts,
        declare_account=declare_account,
        account_identifier_view=account_identifier_view,
        add_identifier=add_identifier,
        remove_identifier=remove_identifier,
        known_accounts=known_accounts_data,
        declare_known=declare_known,
        set_parents=set_parents,
        archive_account=archive_account_hook,
        unarchive_account=unarchive_account_hook,
        archive_notes=archive_notes,
        overview=overview,
        account_feeders=account_feeders,
        push_actual=push_actual_hook,
        actual_status=actual_status,
        actual_roster=actual_roster,
        actual_queue=actual_queue,
        audit_actual=audit_actual_hook,
        marker_actual=marker_actual_hook,
        actual_configured=actual_configured,
        prune_actual=prune_actual_hook,
        align_actual=align_actual_hook,
        categories_actual=categories_actual_hook,
        empty_actual=empty_actual_hook,
        actual_history=actual_history,
        actual_heartbeat=actual_heartbeat,
        review_report_text=review_report_text,
        review_flags_data=review_flags_data,
        review_flags_answer=review_flags_answer,
        review_flags_undo=review_flags_undo,
        identity_health_text=identity_health_text,
        movement_completeness_text=movement_completeness_text,
        exact_rules_text=exact_rules_text,
        statement_listing_report=statement_listing_report,
        balance_reconciliation_text=balance_reconciliation_text,
        period_reconciliation_text=period_reconciliation_text,
        period_report=period_report,
        ledger_data=ledger_data,
        balance_chart_data=balance_chart_data,
        coverage_timeline_data=coverage_timeline_data,
        coverage_timeline_compact=coverage_timeline_compact,
        coverage_timeline_household=coverage_timeline_household,
        position_data=position_data,
        free_data=free_data,
        this_month_data=this_month_data,
        this_month_note=this_month_note,
        anchor_save=anchor_save,
        ownership_act=ownership_act,
        receivable_act=receivable_act,
        owed_row=owed_row,
        split_row=split_row,
        split_act=split_act,
        label_row=label_row,
        label_act=label_act,
        anchor_remove=anchor_remove,
        balance_disregard=balance_disregard,
        balance_use_again=balance_use_again,
        window_default=window_default,
        window_default_set=window_default_set,
        typed_save=typed_save,
        typed_withdraw=typed_withdraw,
        account_standings=account_standings,
        fetch_gaps=fetch_gaps_report,
        fetch_marks_read=fetch_marks_read,
        fetch_marks_write=fetch_marks_write,
        warm=warm_memos,
        warm_state=warm_state,
        protect=protect,
        protect_withdraw=protect_withdraw,
        protect_accept=protect_accept,
        categorise_overview=categorise_overview,
        categorise_apply=categorise_apply,
        categorise_defer=categorise_defer,
        date_lag_text=date_lag_text,
        balance_walk_text=balance_walk_text,
        replay_artefact=replay_artefact,
        rebuild_derived=rebuild_derived,
        rebuild_status=rebuild_status,
        # The banner asks the same gate the refusals ask, so the page
        # and the doors cannot disagree about whether a rebuild is in
        # flight.
        rebuild_busy_note=lambda: rebuild_in_progress_note(db_path),
        recent_rebuilds=lambda: _recent_rebuilds(db_path),
        recent_attempts=lambda: _recent_attempts(db_path),
        connection_last_answered=lambda: _last_landed_by_connection(db_path),
        source_connections=lambda: _source_connections(db_path),
        starling_probe=(_starling_probe_runner(db_path) if _starling_token_present() else None),
        probe_suggestions=lambda: _probe_suggestions(db_path),
        forget_actual=forget_actual,
        update_in_progress=update_in_progress,
        auth_lease_take=auth_lease_take,
        auth_lease_release=auth_lease_release,
        scheduler_heartbeat=scheduler_heartbeat,
        store_fault=lambda: store_fault(db_path),
        backfill_status=backfill_status,
        account_timelines=account_timelines,
        preview_upload=preview_upload,
        confirm_upload=confirm_upload,
        pinned_providers=pinned_providers,
        rename_connection=lambda old, new: rename_connection(db_path, old, new),
        record_auth_failure=lambda name, code, detail: record_auth_failure(
            db_path, name, code, detail
        ),
    )


def _serve(host: str, port: int, db_path: Path) -> int:
    """Build the pages' wiring, then serve it.

    Deliberately thin: everything worth asserting about a page's DATA lives in
    build_web_config, which a test can call. What remains here is the part a
    test cannot meaningfully make claims about anyway - binding a socket.
    """
    config = build_web_config(db_path)
    if config is None:
        return 2

    # Rebuild-on-deploy: rebuild triggers are code changes, and code changes
    # arrive by deploy - so the check belongs at startup, not in anyone's
    # memory. A mismatch starts the ordinary background rebuild behind the
    # ordinary banner; the lease protocol already arbitrates against pulls and
    # second presses; web start is never blocked. A plain restart of unchanged
    # code matches the stamp and does nothing.
    #
    # It lives HERE rather than in build_web_config because STARTUP means
    # starting the server. Building the wiring is not startup, and a builder
    # that silently launches a rebuild thread is a surprise to every caller -
    # measured as one: the first test to call the builder raced that thread and
    # read an account mid-wipe, passing alone and failing in the full suite.
    try:
        with Store(db_path) as _fp_store:
            stale = fingerprint.rebuild_needed(_fp_store)
        if stale:
            print(
                "startup: derived data was built by different code - "
                f"rebuilding: {start_background_rebuild(db_path)}",
                flush=True,
            )
        else:
            # Said out loud on purpose: a silent match is indistinguishable in
            # the logs from the check never having run, and this check exists
            # to kill exactly that ambiguity.
            print(
                "startup: derived data current (code fingerprint match)",
                flush=True,
            )
    except StoreIsNewer:
        # A store written by a newer release is not "stale derived data": serving over it with
        # older code would present, and could write, a shape the code does not know. The process
        # stops here, where whoever deployed it is watching, and `/healthz` is never reached.
        raise
    except Exception as exc:
        # Never let the freshness check keep the service down: serving
        # stale-derived data with the banner absent is bad; not serving at all
        # is worse.
        print(f"startup: rebuild-on-deploy check failed: {exc}", flush=True)

    print(f"Serving on http://{host}:{port} - redirecting to {config.redirect_uri}")
    if host not in ("127.0.0.1", "localhost"):
        # Binding wider puts a page that can start bank authorisations onto the
        # network. Exposure belongs to the layer in front, not to this process.
        print(
            f"WARNING: bound to {host}, not loopback. Anything that can reach this "
            "can begin a bank authorisation.",
            file=sys.stderr,
        )
    stopping = threading.Event()
    if config.warm is not None and config.warm_state is not None:
        threading.Thread(
            target=_keep_warm,
            args=(config.warm, config.warm_state, stopping.wait),
            name="warm-memos",
            daemon=True,
        ).start()
    try:
        serve_web(config, host=host, port=port)
    finally:
        stopping.set()
    return 0


#: How often the server looks whether the store has changed. A change is worked out at the second
#: look that finds it the same, so between one and two of these after the last write.
WARM_CHECK_SECONDS = 20.0
#: The same while a rebuild holds the store: a deploy is when somebody is most likely to look, and
#: the look is one read of a lease file.
WARM_CHECK_SECONDS_WHILE_HELD = 2.0


def _keep_warm(
    warm: Callable[[], None],
    state: Callable[[], object | None],
    wait: Callable[[float], bool],
) -> None:
    """Work the pages out at the start and after each change to the store, until `wait` says stop.

    READS ARE OPTIMISED AT THE EXPENSE OF WRITES: a deploy's rebuild and each scheduled pull make
    everything held out of date, and the first person to open a page then waited 17.7 s for it.

    A store that is still changing is left until two looks agree, so a pull's many writes, or a
    person pressing buttons, are worked out once. The start and the end of a rebuild (`state` was
    None) are not waited on. A failure is said and not retried until the store changes again.
    """
    worked_out: object | None = None
    seen: object | None = None
    while True:
        try:
            found = state()
        except Exception as exc:
            print(f"could not see whether the store changed: {exc}", file=sys.stderr, flush=True)
            found = None
        if found is not None and found != worked_out and seen in (None, found):
            _warm(warm)
            worked_out = found
        seen = found
        if wait(WARM_CHECK_SECONDS_WHILE_HELD if found is None else WARM_CHECK_SECONDS):
            return


def _warm(warm: Callable[[], None]) -> None:
    """Run the warm-up, and say so if it fails: a failed warm-up only costs the first page."""
    try:
        warm()
    except Exception as exc:
        print(f"warm-up failed: {exc}", file=sys.stderr, flush=True)


_MEDIA_EXTENSIONS = {"application/json": ".json", "text/csv": ".csv"}


def _attempts(db_path: Path) -> int:
    """Print the fetch-attempt ledger, newest first, one line per ask.

    The terminal view of the same ledger the web page shows: what was asked,
    under which circumstances, and what the provider answered - refusals
    included, because those are the rows the quota model and the ceiling
    probes are built from.
    """
    import json as _json

    with Store(db_path) as store:
        rows = store.attempts()
    if not rows:
        print("no attempts recorded yet (the ledger began at 0.4.5)")
        return 0
    for row in rows:
        try:
            meta = _json.loads(str(row["request_meta"] or ""))
        except ValueError:
            meta = {}
        trigger = meta.get("trigger", "?") if isinstance(meta, dict) else "?"
        if row["outcome"] == "refused":
            answer = f"REFUSED {row['http_status']} {row['error_code']}"
        else:
            answer = str(row["outcome"])
        print(
            f"{str(row['attempted_at'])[:19]}  "
            f"{row['connection_id']}/{row['account_ref']}  "
            f"{str(row['source']).removeprefix('truelayer-')}  "
            f"[{trigger}]  {row['asked']}  ->  {answer}"
        )
    return 0


def _export_raw(db_path: Path, out_dir: Path, step: StepHandle | None = None) -> int:
    """Project layer 0 onto the filesystem, for eyes and ordinary tools.

    The store keeps raw bytes in SQLite for atomicity and one-file backup, but
    a person exploring the data reasonably expects files to open, grep and
    diff. This is a PROJECTION, never a second source of truth: names are
    deterministic (fetched-at plus digest prefix), re-running overwrites in
    place, and the whole tree can be deleted at will. Each payload gets a
    .meta.json sidecar carrying its provenance - origin including the range
    asked for, the request circumstances, and the account it belongs to.
    """
    with Store(db_path) as store:
        rows = store.connection.execute(
            "SELECT source, account_ref, fetched_at, media_type, origin, payload, "
            "request_meta, digest FROM raw_artefacts ORDER BY fetched_at"
        ).fetchall()
        # Every name each artefact has been seen under, read in ONE
        # statement rather than one per row: the sidecar carries the
        # artefact's provenance, and the first name is not all of it.
        origins: dict[tuple[str, str, str], list[str]] = {}
        for name in store.connection.execute(
            "SELECT digest, account_ref, source, origin FROM artefact_origins "
            "ORDER BY first_seen_at, origin"
        ):
            origins.setdefault(
                (str(name["digest"]), str(name["account_ref"]), str(name["source"])),
                [],
            ).append(str(name["origin"]))

    written = 0
    unreadable: Counter[str] = Counter()
    for position, row in enumerate(rows, start=1):
        if step is not None:
            step.working_on("artefact", position, source=str(row["source"]), total=len(rows))
        stamp = row["fetched_at"][:16].replace(":", "").replace("T", "T")
        name = f"{stamp}_{row['digest'][:8]}"
        extension = _MEDIA_EXTENSIONS.get(row["media_type"], ".bin")
        folder = out_dir / row["source"]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}{extension}").write_bytes(row["payload"])
        sidecar: dict[str, object] = {
            "account_ref": row["account_ref"],
            "origin": row["origin"],
            "origins": origins.get(
                (str(row["digest"]), str(row["account_ref"]), str(row["source"])), []
            ),
            "fetched_at": row["fetched_at"],
            "digest": row["digest"],
            "request_meta": {},
        }
        # One artefact's request record must never end the export.
        # A record that was not JSON raised here and stopped the loop at that
        # artefact, so every artefact landed after it was missing from the
        # files - and the scheduler ran this step with its failure discarded,
        # so nothing said so until the cycle's steps were recorded.
        if row["request_meta"]:
            try:
                sidecar["request_meta"] = json.loads(row["request_meta"])
            except ValueError:
                sidecar["request_meta_unreadable"] = str(row["request_meta"])
                unreadable[str(row["source"])] += 1
        (folder / f"{name}.meta.json").write_text(
            json.dumps(sidecar, indent=2) + "\n", encoding="utf-8"
        )
        written += 1

    print(f"exported {written} artefact(s) to {out_dir}")
    if unreadable:
        by_source = ", ".join(f"{source}: {count}" for source, count in sorted(unreadable.items()))
        print(
            f"{sum(unreadable.values())} carried a request record that is not JSON "
            f"({by_source}); each is exported as text under request_meta_unreadable"
        )
    return 0


def _persist_binding(map_file: Path, source: str, provider_ref: str, canonical: str) -> bool:
    """Write one binding into the account map file; True if it replaced."""
    payload: dict[str, object] = {"bindings": [], "actual": []}
    if map_file.is_file():
        payload = json.loads(map_file.read_text(encoding="utf-8"))
    raw_bindings = payload.get("bindings", [])
    bindings = (
        [b for b in raw_bindings if isinstance(b, dict)] if isinstance(raw_bindings, list) else []
    )

    replaced = False
    for binding in bindings:
        if binding.get("source") == source and binding.get("provider_account_id") == provider_ref:
            binding["canonical_id"] = canonical
            replaced = True
    if not replaced:
        bindings.append(
            {
                "source": source,
                "provider_account_id": provider_ref,
                "canonical_id": canonical,
            }
        )
    payload["bindings"] = bindings
    map_file.parent.mkdir(parents=True, exist_ok=True)
    from .export.actual_push import write_map

    write_map(map_file, payload)
    return replaced


def _bind(source: str, provider_ref: str, canonical: str, db_path: Path) -> int:
    """Bind a provider account to a canonical name - an operation, not a fate.

    Two halves, both required. The account map entry makes FUTURE pulls resolve
    to the canonical name. The row update brings the PAST along: rows landed
    before the binding sit under the source-qualified fallback id, and content
    keys deliberately exclude the account so this is a rename, not a rebuild -
    entity ids survive, nothing is refetched, no quota is spent changing a
    label.
    """
    map_path = os.getenv("OBDI_ACCOUNT_MAP", "").strip()
    if not map_path:
        print("Set OBDI_ACCOUNT_MAP to the account map path.", file=sys.stderr)
        return 2

    map_file = Path(map_path)
    replaced = _persist_binding(map_file, source, provider_ref, canonical)

    with Store(db_path) as store:
        moved = store.rebind_account(f"{source}:{provider_ref}", canonical)
        _carry_account_facts(store, f"{source}:{provider_ref}", canonical)

    print(
        f"bound {source}:{provider_ref} -> {canonical} "
        f"({'updated' if replaced else 'added'} map entry, {moved} stored row(s) moved)"
    )
    return 0


def scheduled_pull_skip_reason(db_path: Path, now: datetime | None = None) -> str | None:
    """Two gates before a scheduled cycle spends bank quota.

    The compose loop runs a pull immediately on container start, so every
    deploy and restart used to cost an unattended fetch - at development
    tempo that is a firehose against a roughly four-per-day cap, and the
    likely source of sca_exceeded refusals on routine asks. Minimum
    spacing is measured from the attempt ledger, so it survives restarts
    by construction. The second gate keeps a cycle from starting while
    the stack is being updated underneath it.
    """
    from .ingest import leases

    directory = leases.locks_dir(db_path)
    if leases.held(directory, leases.STACK_UPDATE):
        return "a stack update is in progress - skipping this cycle"
    if leases.held(directory, "rebuild-derived"):
        # A rebuild mid-replay and a pull cycle write the same store; their
        # collision is the observed cause of a rebuild aborting after the
        # wipe. The pull loses nothing by waiting one interval.
        return "a rebuild is in progress - skipping this cycle"
    if leases.held(directory, "post-auth-backfill"):
        # The ladder is spending an attended SCA window on the same
        # accounts; its work is unrepeatable, a scheduled pull is not.
        return "a post-auth backfill is running - skipping this cycle"
    spacing = _scheduled_spacing(db_path, now)
    if spacing is not None and spacing.remaining_seconds > 0:
        return (
            f"last scheduled cycle ran {int(spacing.age_seconds // 60)} min ago "
            f"(minimum spacing {spacing.min_interval // 60} min) - too soon to "
            "pull again without spending extra bank quota"
        )
    return None


@dataclass(frozen=True)
class _Spacing:
    """How long ago the last scheduled ask was, against the minimum spacing."""

    age_seconds: float
    min_interval: int

    @property
    def remaining_seconds(self) -> float:
        return self.min_interval - self.age_seconds


def _scheduled_spacing(db_path: Path, now: datetime | None = None) -> _Spacing | None:
    """The spacing rule's two numbers, or None where the rule does not apply.

    Measured from the attempt ledger, so it survives restarts by construction.
    None when spacing is switched off, when nothing scheduled has ever been
    asked, or when the ledger's stamp cannot be read.
    """
    interval = int(os.getenv("OBDI_PULL_INTERVAL_SECONDS", "21600") or "21600")
    default_min = int(interval * 0.9)
    raw_min = os.getenv("OBDI_PULL_MIN_INTERVAL_SECONDS", "").strip()
    min_interval = int(raw_min) if raw_min.isdigit() else default_min
    if min_interval <= 0:
        return None
    with Store(db_path) as store:
        row = store.connection.execute(
            "SELECT MAX(attempted_at) FROM fetch_attempts WHERE request_meta LIKE ?",
            ('%"trigger": "scheduled"%',),
        ).fetchone()
    last_raw = row[0] if row else None
    if not last_raw:
        return None
    try:
        last = datetime.fromisoformat(str(last_raw))
    except ValueError:
        return None
    age = ((now or datetime.now(UTC)) - last).total_seconds()
    return _Spacing(age_seconds=age, min_interval=min_interval)


#: How long one step of waiting for the slot lasts.
#: Short, so a stop signal, a deploy's lease, or a clock correction is met
#: within a minute and not after hours.
SLOT_POLL_SECONDS = 60


def _await_scheduled_clearance(
    db_path: Path,
    wait_seconds: int = 600,
    poll_seconds: int = 15,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] | None = None,
    step: StepHandle | None = None,
) -> str | None:
    """Wait until a scheduled cycle may pull, or give up with the reason.

    Each wait is also told to `step`, with the time it expects to proceed,
    so the pages can say what the container's log would.

    Two kinds of wait, and they compose.

    A cycle that starts BEFORE ITS SLOT waits for the slot and then pulls.
    The scheduler's loop sleeps a whole interval after every cycle, so a
    cycle that merely gave up cost that whole interval: on 2026-10-01 a pull
    at 18:45 and restarts for two deploys at 23:11 and 23:34 left the next
    pull due at 05:34, nearly eleven hours later on a six-hour schedule, and
    deploying often enough would have pulled nothing at all. Nothing is held
    while waiting, so a deploy is never blocked by it. The cost is that the
    rest of the cycle - the push and the alert - waits for the slot too.

    A TRANSIENT block - a deploy, a rebuild, a backfill holding its lease for
    minutes - is waited out within a budget, after which the cycle gives up
    and returns the reason (observed live on the blank-slate boot, where the
    play's own lease starved the first pull).

    Returns None when clear to pull.
    """
    waited = 0
    announced = False
    slot_announced = False
    while True:
        now = clock() if clock is not None else None
        moment = now or datetime.now(UTC)
        reason = scheduled_pull_skip_reason(db_path, now=now)
        if reason is None:
            if step is not None:
                step.resume()
            return None
        if "in progress" in reason or "is running" in reason:
            if waited >= wait_seconds:
                return reason
            if step is not None:
                step.wait(
                    "transient",
                    reason.split(" - ")[0],
                    moment + timedelta(seconds=wait_seconds - waited),
                    budget_seconds=wait_seconds,
                )
            if not announced:
                print(f"{reason} - waiting up to {wait_seconds // 60} min for it to clear")
                announced = True
            sleep(poll_seconds)
            waited += poll_seconds
            continue
        spacing = _scheduled_spacing(db_path, now)
        if spacing is None:
            # A reason this loop has no way to wait for: give up, as before.
            return reason
        if spacing.remaining_seconds <= 0:
            # The slot opened between the two readings.
            continue
        if step is not None:
            step.wait(
                "slot",
                reason,
                moment + timedelta(seconds=spacing.remaining_seconds),
                last_scheduled_at=(moment - timedelta(seconds=spacing.age_seconds)).isoformat(),
                min_spacing_seconds=spacing.min_interval,
            )
        if not slot_announced:
            # Hours of silence from a container read as a hang.
            print(
                f"{reason} - waiting {int(spacing.remaining_seconds // 60)} min "
                "for the slot, then pulling, so this restart does not cost a "
                "whole interval"
            )
            slot_announced = True
        sleep(min(spacing.remaining_seconds, SLOT_POLL_SECONDS))


def _connection_record(db_path: Path, name: str, before: int, exit_code: int) -> dict[str, object]:
    """What one connection's pull asked, landed, and was refused, from the ledger rows it added.

    The wording of a refusal is the provider's, cut by `short_reason` as the Connections page's
    fetch-now result cuts it; the ledger holds no description of a payment.
    """
    ledger_id = STARLING_CONNECTION if name == STARLING_TARGET else name
    with Store(db_path) as store:
        rows = store.connection.execute(
            "SELECT outcome, http_status, error_code, detail FROM fetch_attempts "
            "WHERE connection_id = ? AND rowid > ? ORDER BY rowid",
            (ledger_id, before),
        ).fetchall()
    refused = [
        {
            "status": row["http_status"],
            "code": str(row["error_code"] or ""),
            "reason": short_reason(str(row["detail"] or "")),
        }
        for row in rows
        if row["outcome"] == "refused"
    ]
    return {
        "name": name,
        "asked": len(rows),
        "landed": sum(1 for row in rows if row["outcome"] == "landed"),
        "refused": refused[:3],
        "refused_total": len(refused),
        "exit_code": exit_code,
    }


def _pull_everything(db_path: Path, since: date | None, step: StepHandle | None = None) -> int:
    """Pull every stored connection, plus Starling if a token is configured.

    Keeps going after a failure rather than stopping at the first. One expired
    consent is the commonest cause, and letting it abort the run would mean a
    single stale bank silently stops every other bank being fetched.

    `step` receives each connection's account of itself and the wait for the slot.
    """
    step = step or StepHandle(None)
    standing = standing_trigger_label()
    if standing == "scheduled":
        reason = _await_scheduled_clearance(db_path, step=step)
        if reason:
            print(reason)
            step.note(f"nothing was pulled this cycle: {reason}")
            return 0
    store_path = os.getenv("OBDI_CONNECTION_STORE", "").strip()
    names: list[str] = []
    if store_path:
        try:
            names = sorted(ConnectionStore(store_path).in_use())
        except (OSError, ValueError) as exc:
            print(f"Could not read the connection store: {exc}", file=sys.stderr)
            return 2

    # Include Starling only when its token actually RESOLVES, not merely when
    # the variable is set. The deployment always sets the _FILE variable; what
    # may be absent is the file - and attempting the pull anyway prints a
    # failure every cycle until the token exists, a standing wolf-cry that
    # teaches the reader to skim the one log line that will some day be real.
    try:
        if read_secret("STARLING_PERSONAL_ACCESS_TOKEN", required=False):
            names.append("starling")
    except SecretError as exc:
        print(
            f"starling skipped - token configured but not readable: {exc} "
            "(obdi doctor shows the full picture)",
            file=sys.stderr,
        )

    if not names:
        print("No connections to pull. Authorise a bank first.", file=sys.stderr)
        return 1

    from .ingest import leases

    worst = 0
    not_pulled: list[str] = []
    # Held for the whole cycle so a stack update never recreates the
    # container mid-fetch - a killed scheduled pull wastes quota that
    # does not come back until tomorrow.
    with leases.lease(leases.locks_dir(db_path), "pull-cycle", "obdi-pull", ttl_seconds=1800):
        for position, name in enumerate(names, start=1):
            step.working_on("connection", position, total=len(names))
            print(f"--- {name}")
            ledger_id = STARLING_CONNECTION if name == STARLING_TARGET else name
            before = ledger_tail(db_path, ledger_id) if step.recording else 0
            outcome = _pull(name, db_path, since, trigger=standing)
            if step.recording:
                step.connection(_connection_record(db_path, name, before, outcome))
            if outcome:
                not_pulled.append(name)
            worst = max(worst, outcome)
        if not_pulled:
            step.failed_because(
                "PullIncomplete",
                f"{len(not_pulled)} of {len(names)} connections did not pull: "
                f"{', '.join(not_pulled)}",
            )
    return worst


def _pull(
    target: str,
    db_path: Path,
    since: date | None,
    until: date | None = None,
    deep: bool = False,
    only_account: str | None = None,
    psu_ip: str | None = None,
    trigger: str | None = None,
    on_result: Callable[[PullResult], None] | None = None,
    raise_errors: bool = False,
) -> int:
    """Pull one connection and say what happened.

    `raise_errors` is for a caller that reports the refusal itself (the page's
    press): a failure is raised with the provider's own parts intact rather
    than printed and reduced to an exit code. `on_result` hands that caller
    the result, which carries the count of new rows.
    """
    account_map = _account_map(db_path)

    def fail(code: int, message: str) -> int:
        if raise_errors:
            raise RuntimeError(message)
        print(message, file=sys.stderr)
        return code

    if target == "starling":
        try:
            token = read_secret("STARLING_PERSONAL_ACCESS_TOKEN")
        except SecretError as exc:
            return fail(2, str(exc))
        with Store(db_path) as store:
            result = pull_starling(
                store,
                token,
                account_map=account_map,
                since=since,
                trigger=pull_trigger_label(trigger, None),
                finishers=landing_finishers(),
            )
        print(result.describe())
        if on_result is not None:
            on_result(result)
        return 0

    store_path = os.getenv("OBDI_CONNECTION_STORE", "").strip()
    if not store_path:
        return fail(2, "Set OBDI_CONNECTION_STORE to the token store path.")

    connection_store = ConnectionStore(store_path)
    connection = connection_store.load().get(target)
    if connection is None:
        known = ", ".join(sorted(connection_store.load())) or "none stored"
        message = f"No connection named '{target}'. Known: {known}"
        if raise_errors:
            raise RuntimeError(message)
        print(message, file=sys.stderr)
        print("\nTo connect a bank: python scripts/truelayer_probe.py auth-link", file=sys.stderr)
        return 2

    client_id = os.getenv("TRUELAYER_CLIENT_ID", "").strip()
    try:
        client_secret = read_secret("TRUELAYER_CLIENT_SECRET")
    except SecretError as exc:
        return fail(2, str(exc))

    with Store(db_path) as store:
        try:
            result = pull_truelayer(
                store,
                connection,
                client_id=client_id,
                client_secret=client_secret,
                connection_store=connection_store,
                account_map=account_map,
                since=since,
                until=until,
                only_account=only_account,
                psu_ip=psu_ip,
                # Named pathways, so artefacts can be sliced by how they
                # were requested when behaviour ever differs between them.
                trigger=pull_trigger_label(trigger, psu_ip),
                # Forwarded, not defaulted. Dropping this is what disconnected
                # the backfill ladder from the only moment it exists for: the
                # page said deep history was being fetched while a single
                # routine window ran, and a provider rejecting that one range
                # lost the post-authorisation window with nothing to fall back
                # to. Found by adversarial review, invisible to the suite
                # because no test traversed the CLI wiring between the thread
                # and the provider.
                deep=deep,
                finishers=landing_finishers(),
            )
        except RuntimeError as exc:
            if raise_errors:
                raise
            print(str(exc), file=sys.stderr)
            return 1
    print(result.describe())
    if on_result is not None:
        on_result(result)
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    # After the environment is read and before anything can open a connection, so a process
    # told to stay on this machine (the development harness) does from its first statement.
    install_outbound_refusal_if_requested()
    parser = argparse.ArgumentParser(prog="obdi", description=__doc__)
    parser.add_argument("--db", help="path to the SQLite store (or set OBDI_DB_PATH)")
    subcommands = parser.add_subparsers(dest="command", required=True)

    import_command = subcommands.add_parser(
        "import", help="import a bank CSV export into the canonical store"
    )
    import_command.add_argument("path", type=Path)
    import_command.add_argument(
        "--account",
        required=True,
        help="stable account identifier you choose, e.g. starling-personal",
    )

    subcommands.add_parser(
        "pair-transfers",
        help="flag movements between your own accounts across the whole store",
    )
    pull_command = subcommands.add_parser(
        "pull", help="fetch transactions from a live API into the store"
    )
    pull_command.add_argument(
        "target",
        nargs="?",
        # Optional on purpose. A static list of names drifts from the store the
        # moment a bank is added, and the failure is silent: the scheduler keeps
        # pulling the names it was given and the new connection is never
        # fetched at all. Defaulting to "every connection there is" cannot drift.
        help="a stored connection name (see `connections`), or 'starling' for the "
        "first-party API. Omit to pull EVERY stored connection.",
    )
    pull_command.add_argument(
        "--account",
        default=None,
        metavar="PROVIDER_REF",
        help="probe a single provider account rather than the whole connection",
    )
    pull_command.add_argument(
        "--attended-from",
        default=None,
        metavar="YOUR_IP",
        help="declare this pull as actively requested by you, giving the address "
        "of the device you are driving it from. Sends X-PSU-IP, the regulation's "
        "mechanism for attended access. State it only when it is true; scheduled "
        "runs must never use this",
    )
    pull_command.add_argument(
        "--until",
        type=date.fromisoformat,
        default=None,
        metavar="YYYY-MM-DD",
        help="end of an offset probe window; with --since, places the window "
        "anywhere in history rather than pinning it to today",
    )
    pull_command.add_argument(
        "--since",
        type=date.fromisoformat,
        metavar="YYYY-MM-DD",
        help="earliest date to fetch; omit to backfill as far as the provider allows",
    )

    replay_command = subcommands.add_parser(
        "replay", help="emit the store as an Actual Budget import payload"
    )
    replay_command.add_argument(
        "--out",
        type=Path,
        help="write the payload here; omit to write to stdout",
    )

    serve_command = subcommands.add_parser(
        "serve", help="run the web interface for connecting banks from a phone"
    )
    serve_command.add_argument("--host", default="127.0.0.1")
    serve_command.add_argument("--port", type=int, default=8080)

    value_command = subcommands.add_parser(
        "value", help="record an observation of an asset that has no transaction stream"
    )
    value_command.add_argument("asset", help="stable asset id you choose, e.g. workplace-pension")
    value_command.add_argument(
        "--kind",
        required=True,
        choices=[kind.value for kind in AssetKind],
        help="defined_benefit and state_pension have no pot; record income instead",
    )
    value_command.add_argument("--on", required=True, type=date.fromisoformat, metavar="YYYY-MM-DD")
    value_command.add_argument("--source", default="statement")
    value_command.add_argument("--amount", type=str, help="pot value, e.g. 42317.00")
    value_command.add_argument(
        "--annual-income", type=str, help="accrued annual income, for entitlements with no pot"
    )
    value_command.add_argument("--units", help="unit holding, if the statement gives one")
    value_command.add_argument("--unit-price", type=str, help="price per unit, if given")
    value_command.add_argument("--document", default="", help="e.g. paperless:1234")

    subcommands.add_parser("values", help="show recorded observations for an asset")

    subcommands.add_parser(
        "connections", help="show bank connections and how long consent has left"
    )
    rename_command = subcommands.add_parser(
        "rename-connection",
        help="rename a bank connection everywhere obdi recorded it",
    )
    rename_command.add_argument("old_name")
    rename_command.add_argument("new_name")

    bind_command = subcommands.add_parser(
        "bind",
        help="bind a provider account to a canonical name, past rows included",
    )
    bind_command.add_argument("source", help="the source, e.g. truelayer")
    bind_command.add_argument("provider_ref", help="the provider's account id (see pull notes)")
    bind_command.add_argument("canonical", help="the canonical account name, e.g. halifax-current")

    export_command = subcommands.add_parser(
        "export-raw",
        help="write every raw artefact out as files, with a provenance sidecar each",
    )
    export_command.add_argument(
        "--dir",
        dest="export_dir",
        type=Path,
        default=Path("./data/raw"),
        metavar="DIR",
    )

    rebuild_command = subcommands.add_parser(
        "rebuild",
        help="wipe the derived layers and replay every raw artefact through the current rules",
    )
    rebuild_command.add_argument(
        "--yes",
        action="store_true",
        help="required: this deletes and regenerates the transactions layer",
    )

    subcommands.add_parser(
        "push-actual",
        help="queue a push to Actual: merge minted bindings, build the "
        "envelope (with provisioning), drop it for the applier container",
    )

    review_report_command = subcommands.add_parser(
        "review-report",
        help="what the open review flags are made of, by class, account, "
        "source, and age; descriptions are masked unless --show-values is given",
    )
    review_report_command.add_argument(
        "--show-values",
        action="store_true",
        help="also print the descriptions of the largest flagged clusters (private)",
    )

    subcommands.add_parser(
        "identity-health",
        help="count rows sharing an identity, and payments a provider reported "
        "that have no row of their own - counts and account names only",
    )

    period_command = subcommands.add_parser(
        "period-reconciliation",
        help="between each pair of statement balances, whether the rows held add up "
        "and which explanation of a gap holds; figures are masked unless "
        "--show-values is given",
    )
    period_command.add_argument(
        "--account", default="", help="limit the report to one account reference"
    )
    period_command.add_argument(
        "--show-values",
        action="store_true",
        help="also print the figures and the unmatched rows (private)",
    )

    reconciliation_command = subcommands.add_parser(
        "balance-reconciliation",
        help="compare the rows held with the bank's end-of-day balances; "
        "figures are masked unless --show-values is given",
    )
    reconciliation_command.add_argument(
        "--show-values",
        action="store_true",
        help="print balances and differences as well (private)",
    )

    subcommands.add_parser(
        "attempts",
        help="show the fetch-attempt ledger: every ask made of a provider",
    )
    subcommands.add_parser("status", help="show row counts per layer")
    backup_command = subcommands.add_parser(
        "backup",
        help=(
            "copy the store to a file and PROVE the copy holds every row - "
            "a plain file copy silently loses whatever is still in the write-ahead log"
        ),
    )
    backup_command.add_argument("destination", help="path to write; must not already exist")
    verify_command = subcommands.add_parser(
        "verify-backup",
        help=(
            "check a JUST-TAKEN backup against the live store, table by table - "
            "an older archive is short by construction and belongs to inspect-backup"
        ),
    )
    verify_command.add_argument("backup", help="path to a backup file to check")
    inspect_command = subcommands.add_parser(
        "inspect-backup",
        help=(
            "report what a backup file holds, asking the live store nothing - "
            "the check for an archive, which cannot prove its own completeness"
        ),
    )
    inspect_command.add_argument("backup", help="path to a backup file to describe")
    restore_command = subcommands.add_parser(
        "restore",
        help=(
            "make a backup the store again, keeping whatever was there - "
            "the half of a backup that is only ever tested by doing it"
        ),
    )
    export_declared_command = subcommands.add_parser(
        "export-declared",
        help=(
            "write out the layer no fetch can recreate - categories, declared "
            "accounts, review decisions - keyed so it survives a rebuild"
        ),
    )
    export_declared_command.add_argument("directory", help="where to write the export")
    restore_command.add_argument("backup", help="path to the backup to restore")
    restore_command.add_argument(
        "--to",
        dest="destination",
        help="where to restore it (defaults to the configured store path)",
    )
    restore_command.add_argument(
        "--replace",
        action="store_true",
        help=(
            "go ahead when a store is already there. It is moved aside, keeping "
            "its name plus .replaced, and never deleted"
        ),
    )
    subcommands.add_parser(
        "duplication",
        help=(
            "how much of layer 0 is the same information arriving again, "
            "measured by bytes, canonical form and durable identity"
        ),
    )
    subcommands.add_parser(
        "coverage",
        help="what the store holds per account and source, and whether sources agree",
    )
    doctor_command = subcommands.add_parser(
        "doctor",
        help="check configuration and access before anything depends on them",
    )
    doctor_command.add_argument(
        "--live",
        action="store_true",
        help="also verify the TrueLayer credentials against the provider (one "
        "network call; only an explicit invalid_client counts against them)",
    )

    spaces_command = subcommands.add_parser(
        "recover-spaces",
        help="declare accounts for Starling Spaces the feed used but the "
        "savings-goals endpoint no longer returns (a deleted or folded Space)",
    )
    spaces_command.add_argument(
        "--apply",
        action="store_true",
        help="declare them; without this it only reports what it found, "
        "because declaring creates accounts from an inference",
    )

    subcommands.add_parser(
        "rebuild-status",
        help="did the last rebuild work? Exit 0 succeeded or none yet, 1 "
        "failed, 2 still running, 3 the store could not be opened - for a "
        "deploy to gate on",
    )
    subcommands.add_parser(
        "version",
        help="the version and commit this build is, as the page footer says it - for a "
        "deploy to read; a command is a contract, a module path is not",
    )

    categorise_command = subcommands.add_parser(
        "categorise",
        help="apply the category/payee rules in bulk (annotations survive "
        "rebuilds and seed every replay), then show the biggest "
        "uncategorised groups - the rule-writing worklist",
    )
    categorise_command.add_argument(
        "--dry-run",
        action="store_true",
        help="report what the rules would do without writing anything",
    )
    categorise_command.add_argument(
        "--rules",
        type=Path,
        default=None,
        help="rules file (default: OBDI_RULES, else rules.json beside the store)",
    )
    categorise_command.add_argument(
        "--prune",
        action="store_true",
        help="also RETRACT rule-made annotations no current rule would "
        "produce (a deleted rule strands its work; emptying a rule cannot "
        "undo it). Human and model annotations are never pruned",
    )

    propagate_command = subcommands.add_parser(
        "propagate",
        help="generalise each human annotation to its detectable siblings "
        "(same description group, same currency, amount within tolerance - "
        "FX drift on foreign-billed subscriptions included) and write them "
        "at model rank, below the human seed",
    )
    propagate_command.add_argument(
        "--kind",
        default="category",
        help="annotation kind to propagate (default: category; e.g. payee, comment)",
    )
    propagate_command.add_argument(
        "--tolerance",
        type=float,
        default=None,
        help="amount drift allowed within a series, as a fraction of the "
        "seed amount (default: 0.10)",
    )
    propagate_command.add_argument(
        "--dry-run",
        action="store_true",
        help="report the detected families without writing anything",
    )

    shape_command = subcommands.add_parser(
        "statement-shape",
        help="show a PDF statement's LAYOUT with its values masked - safe "
        "to share when writing a parser for a bank's format",
    )
    shape_command.add_argument("path", type=Path, help="the PDF statement")
    shape_command.add_argument(
        "--show-values",
        action="store_true",
        help="print the real contents instead of the masked shape - this "
        "discloses transactions, balances and names, so ask for it only "
        "when that is what you want",
    )
    shape_command.add_argument(
        "--limit",
        type=int,
        default=200,
        help="how many lines to print (default 200)",
    )

    explain_command = subcommands.add_parser(
        "explain",
        help="what is this payment? the shape of every transaction matching "
        "a string - cadence, amounts, accounts, span - for identifying a "
        "reference that names nothing",
    )
    explain_command.add_argument(
        "needle",
        help="substring of the description or counterparty (e.g. a bank "
        "reference like the ones the worklist marks opaque)",
    )

    subcommands.add_parser(
        "alert",
        help="evaluate findings (refusal trends, stale feeds, consent expiry) "
        "and notify on changes - announced when a finding appears or clears, "
        "silent while it persists",
    )

    args = parser.parse_args(argv)
    db_path = _store_path(args.db)

    if args.command == "import":
        if not args.path.is_file():
            print(f"No such file: {args.path}", file=sys.stderr)
            return 2
        with Store(db_path) as store:
            try:
                summary = import_file(
                    store,
                    args.path,
                    account_id=args.account,
                    account_map=_account_map(store),
                    finishers=landing_finishers(),
                )
            except DataError as exc:
                print(f"Refused to import: {exc}", file=sys.stderr)
                return 1
            recheck_protections(store)
        if not summary.artefact_new:
            print("(this exact file was already landed; re-derived anyway)")
        print(summary.describe())
        return 0

    if args.command == "pair-transfers":
        return run_step(db_path, "pair-transfers", lambda _step: _pair_transfers(db_path))

    if args.command == "pull":
        if not args.target:
            return run_step(
                db_path, "pull", lambda step: _pull_everything(db_path, args.since, step)
            )
        return _pull(
            args.target,
            db_path,
            args.since,
            until=args.until,
            only_account=args.account,
            psu_ip=args.attended_from,
        )

    if args.command == "value":
        return _value(args, db_path)

    if args.command == "values":
        print("Usage: obdi values <asset-id>", file=sys.stderr)
        return 2

    if args.command == "replay":
        return _replay(db_path, args.out)

    if args.command == "serve":
        return _serve(args.host, args.port, db_path)

    if args.command == "connections":
        store_path = os.getenv("OBDI_CONNECTION_STORE", "").strip()
        if not store_path:
            print("Set OBDI_CONNECTION_STORE to the token store path.", file=sys.stderr)
            return 2
        connections = list(ConnectionStore(store_path))
        if not connections:
            print("No connections stored yet.\n")
            print("To connect a bank:")
            print("    python scripts/truelayer_probe.py auth-link")
            print("\nFull procedure: docs/REAUTHORISE.md")
            return 0

        needs_attention = []
        for connection in connections:
            days = connection.consent_days_remaining()
            if connection.retired:
                print(f"{connection.connection_id:<20} retired {connection.retired_on}")
                continue
            if connection.consent_expired():
                state = "CONSENT EXPIRED - re-authorise at the bank"
                needs_attention.append(connection.connection_id)
            elif connection.consent_needs_attention():
                state = f"consent expires in {days} days - re-authorise soon"
                needs_attention.append(connection.connection_id)
            else:
                state = f"consent ok, {days} days left"
            token = "access token valid" if connection.access_token_valid() else "needs refresh"
            print(f"{connection.connection_id:<20} {state:<45} {token}")

        # Print the remedy where the problem is noticed. Consent expiry is a
        # quarterly chore, so by the time it fires the procedure has been
        # forgotten - the fix belongs here, not only in a document.
        if needs_attention:
            print("\nTo re-authorise, for EACH bank listed above:\n")
            print("    python scripts/truelayer_probe.py auth-link")
            print("    # open the link, approve at the bank, copy the whole URL you land on")
            for name in needs_attention:
                print(f'    python scripts/truelayer_probe.py exchange "<url>" --save {name}')
            print("\nUse the SAME name shown above, or you will create a duplicate")
            print("connection to the same bank. Full procedure: docs/REAUTHORISE.md")
        return 0

    if args.command == "push-actual":
        return run_step(db_path, "push-actual", lambda step: _push_actual(db_path, step))
    if args.command == "categorise":
        from .analysis.categorise import apply_rules, load_rules, uncategorised_summary

        rules_path = args.rules or Path(
            os.getenv("OBDI_RULES", "").strip() or Path(db_path).with_name("rules.json")
        )
        rules: dict[str, list[dict[str, str]]] = {}
        if rules_path.is_file():
            rules = load_rules(rules_path)
        else:
            print(
                f"No rules file at {rules_path} - the sweep has nothing to "
                "apply. The uncategorised groups below are the worklist for "
                "writing one.",
            )
        with Store(db_path) as store:
            if rules:
                sweep = apply_rules(store, rules, dry_run=args.dry_run, prune=args.prune)
                prefix = "DRY RUN - " if args.dry_run else ""
                print(prefix + sweep.describe())
                for sample in sweep.samples:
                    print(f"  {sample}")
                if sweep.orphans:
                    verb = "pruned" if sweep.pruned else "left in place"
                    print(
                        f"  {sweep.orphans} rule-made annotation(s) no current "
                        f"rule would produce - a retired rule, or a row since "
                        f"confirmed as a transfer leg ({verb}; "
                        "'--prune' retracts them, never touching human or "
                        "model work):"
                    )
                    for sample in sweep.orphan_samples:
                        print(f"    orphan: {sample}")
                dead = sweep.dead_rules()
                if dead:
                    print(
                        f"  {len(dead)} of {len(sweep.hits)} rule(s) matched "
                        "NOTHING - check them against the examples below "
                        "(group labels are stripped of digits and *#, so a "
                        "label is not always a matchable string):"
                    )
                    for match in dead:
                        print(f"    no hits: '{match}'")
            worklist = uncategorised_summary(store)
        if worklist.groups:
            print("Biggest uncategorised groups (rule-writing worklist):")
            print("  count  group -> example description to write rules against")
            for group in worklist.groups:
                suffix = f"  <- '{group.example}'" if group.example != group.label else ""
                note = f"  [{group.distinct} distinct]" if group.distinct > 1 else ""
                if group.reference_coded and group.repeating:
                    note += (
                        "  [opaque reference, but it REPEATS - identify it once "
                        "('obdi explain') then rule on the exact string]"
                    )
                elif group.reference_coded:
                    note += "  [reference codes, not a payee - a rule here would guess]"
                print(f"  {group.count:>5}  {group.label}{suffix}{note}")
        else:
            print("Nothing uncategorised.")
        if worklist.transfer_legs:
            print(
                f"({worklist.transfer_legs} confirmed transfer leg(s) "
                "excluded - transfers stay uncategorised)"
            )
        return 0

    if args.command == "statement-shape":
        from .ingest.statement_shape import shape_report

        if not args.path.is_file():
            print(f"No such file: {args.path}", file=sys.stderr)
            return 2
        shape = shape_report(args.path, mask=not args.show_values, limit=args.limit)
        print(shape.describe())
        return 0 if shape.readable else 1

    if args.command == "explain":
        from .analysis.categorise import explain

        with Store(db_path) as store:
            print(explain(store, args.needle).describe())
        return 0

    if args.command == "propagate":
        from .analysis.categorise import (
            PROPAGATION_AMOUNT_TOLERANCE,
            apply_propagation,
            propagation_proposals,
        )
        from .core.money import format_amount

        tolerance = args.tolerance if args.tolerance is not None else PROPAGATION_AMOUNT_TOLERANCE
        with Store(db_path) as store:
            propagation = propagation_proposals(store, kind=args.kind, tolerance=tolerance)
            written = apply_propagation(store, propagation, dry_run=args.dry_run)
        prefix = "DRY RUN - " if args.dry_run else ""
        print(prefix + propagation.describe())
        for proposal in propagation.proposals:
            band = format_amount(proposal.amount_low, currency=proposal.currency)
            if proposal.amount_high != proposal.amount_low:
                band += " .. " + format_amount(proposal.amount_high, currency=proposal.currency)
            state = f"{len(proposal.targets)} row(s)" if proposal.targets else "no rows reached"
            print(
                f"  {state} <- {args.kind} '{proposal.value}' from "
                f"{proposal.seed_count} seed(s) in '{proposal.group}'; "
                f"{band}; {proposal.first} .. {proposal.last}"
            )
        if not propagation.proposals:
            print(
                "No human-annotated seeds to generalise - annotate one "
                "instance of a recurring charge first."
            )
        if not args.dry_run and written:
            print(f"wrote {written} row(s) at model:propagation")
        return 0

    if args.command == "alert":
        return run_step(db_path, "alert", lambda _step: _alert(db_path))
    if args.command == "review-report":
        from .verify.review_report import review_report

        with Store(db_path) as store:
            print(
                review_report(store).describe(
                    masked=not args.show_values,
                    unmask_hint="add --show-values to see descriptions",
                )
            )
        return 0
    if args.command == "identity-health":
        from .ingest.identity_health import identity_health

        # Exits zero whatever it finds: this measures, and nothing gates on
        # it until the numbers have shown what an acceptable answer is.
        with Store(db_path) as store:
            print(identity_health(store).describe())
        return 0
    if args.command == "period-reconciliation":
        from .verify.period_reconciliation import period_reconciliation

        # Measures only: the exit code never carries the verdict.
        with Store(db_path) as store:
            print(
                period_reconciliation(
                    store,
                    sibling_accounts=_account_map(store).accounts_by_source(),
                    account=args.account or None,
                ).describe(
                    masked=not args.show_values,
                    unmask_hint="add --show-values to see them",
                )
            )
        return 0
    if args.command == "balance-reconciliation":
        from .verify.balance_reconciliation import balance_reconciliation

        # Measures only, like identity-health: the exit code never carries
        # the verdict.
        with Store(db_path) as store:
            print(
                balance_reconciliation(store).describe(
                    masked=not args.show_values,
                    unmask_hint="add --show-values to see them",
                )
            )
        return 0
    if args.command == "rebuild":
        if not args.yes:
            print(
                "rebuild wipes the derived transaction layers and replays "
                "layer 0 through the current rules. Raw artefacts, provider "
                "facts and the attempt ledger are untouched. Re-run with "
                "--yes to proceed.",
                file=sys.stderr,
            )
            return 2
        from .ingest.rebuild import rebuild_from_raw

        cli_started = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        with Store(db_path) as store:
            cli_report = rebuild_from_raw(
                store, account_map=_account_map(store), finishers=landing_finishers()
            )
            fingerprint.stamp_fingerprint(store, fingerprint.code_fingerprint())
            _record_run(store, cli_report, ok=True, started_at=cli_started)
        print(cli_report.describe())
        for name, figures in cli_report.timings.items():
            print(f"timing: {name} {figures['seconds']}s across {figures['calls']} call(s)")
        return 0
    if args.command == "attempts":
        return _attempts(db_path)
    if args.command == "export-raw":
        return run_step(
            db_path, "export-raw", lambda step: _export_raw(db_path, args.export_dir, step)
        )

    if args.command == "bind":
        return _bind(args.source, args.provider_ref, args.canonical, db_path)

    if args.command == "rename-connection":
        try:
            print(rename_connection(db_path, args.old_name, args.new_name))
        except (ValueError, KeyError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        return 0

    if args.command == "coverage":
        with Store(db_path) as store:
            # By sighting, never by stored row. The stored source is
            # last-writer-wins after a merge, so the raw table understates
            # every source that corroborated a payment - the per-sighting view
            # is the only one the comparison reports are correct against.
            held = store.transactions_by_sighting()
            sibling_accounts = _account_map(store).accounts_by_source()
        print(
            coverage_report(
                coverage(held),
                agreements(held, sibling_accounts=sibling_accounts),
                gaps(held),
                transpositions(held),
            )
        )
        return 0

    if args.command == "recover-spaces":
        from .ingest.space_binding import RETRY_NOTE, WHAT_HAPPENS_NEXT
        from .ingest.spaces import RECOVERY_BOUND, former_names_note, recover

        with Store(db_path) as store:
            found = recover(store)
            states = space_states(store, _account_map(store), found)
        # Said on every run, found or not, because a count without it implies a
        # completeness this method cannot have. The sentence and its reasoning
        # live beside the recovery in spaces.py, so the web page that reports
        # the same numbers cannot drift from it.
        print(f"{RECOVERY_BOUND}\n")
        if not found:
            print(
                "no historical Spaces found - every Space the feed moved money "
                "through is still returned by the savings-goals endpoint"
            )
            return 0
        for space, standing in zip(found, states, strict=True):
            former = former_names_note(space)
            span = f"{space.first_seen.isoformat()} .. {space.last_seen.isoformat()}"
            print(
                f"{standing.ref}  '{space.name}'{former}  {span}  "
                f"{space.transfers:,} transfer(s)  [{standing.describe()}]"
            )
        if not args.apply:
            print(
                f"\n{len(found)} Space(s) found. Nothing was declared or bound - "
                "re-run with --apply to declare and bind the unfinished ones"
            )
            return 0
        # The same press the Spaces page makes, so the two cannot disagree
        # about what finishing a Space means.
        try:
            pressed = finish_recovered_spaces(db_path)
        except (ValueError, RuntimeError) as exc:
            print(f"{exc}. Nothing was declared or bound.", file=sys.stderr)
            return 2
        print()
        for line in pressed.lines():
            print(line)
        print(pressed.summary())
        if pressed.failed:
            print(RETRY_NOTE)
        if pressed.bound:
            print(WHAT_HAPPENS_NEXT)
        return 0

    if args.command == "version":
        # The deploy's version gate asked a module by its path and broke when the package was
        # split (0.4.365's converge stopped at the canary on `obdi.buildinfo`); a command on the
        # command line is the surface that stays where it is.
        from .core.buildinfo import describe as build_describe

        print(build_describe())
        return 0

    if args.command == "rebuild-status":
        # One question, one exit code, because a deploy gates on it. The first
        # attempt at that gate used `doctor`, which carries this answer AND
        # every other check - so the disposable instance, which has no
        # credentials by design, failed on two missing secrets and blocked the
        # converge. It converges first as the canary, so the live instance
        # never updated. A gate reading a broader signal than its question is
        # a false positive waiting to happen, and one that blocks a deploy
        # costs more than the noise it was guarding against.
        from .ingest.doctor import rebuild_check

        in_flight = rebuild_in_progress_note(Path(db_path))
        if in_flight:
            print(
                f"last rebuild: not yet known - {in_flight}. The newest record "
                "is the run BEFORE this one"
            )
            return 2
        try:
            with Store(db_path) as store:
                rebuilt = rebuild_check(store.recent_rebuild_runs(limit=1))
        except (sqlite3.Error, OSError) as exc:
            # Said on stdout in one sentence, with its own exit code, because
            # the gate prints stdout as its reason. When the data volume
            # filled, this died with a traceback on stderr, and the converge
            # refused to finish with an empty reason beside a rebuild that had
            # not failed. Not exit 1: this is no verdict on the rebuild.
            print(
                f"last rebuild: cannot be read - the store could not be opened ({exc}). "
                "Check the data volume has free space and is writable"
            )
            return 3
        print(f"last rebuild: {rebuilt.detail}")
        return 0 if rebuilt.ok else 1

    if args.command == "doctor":
        # Deliberately the whole report, pass or fail, on stdout. A deploy gates
        # on the exit code; a human reading it wants to see what was checked,
        # not only what broke - "nothing printed" is indistinguishable from
        # "never ran", which is the failure mode this command exists to end.
        results = run_checks()
        # Configuration checks say whether the machine COULD work; these
        # say whether what it has already recorded is coherent. Both
        # belong in the same report - a person running doctor wants one
        # answer, not two commands.
        with contextlib.suppress(Exception):
            from .ingest.doctor import collision_checks

            store_path = os.getenv("OBDI_CONNECTION_STORE", "").strip()
            known = list(ConnectionStore(store_path).load()) if store_path else []
            with Store(db_path) as store:
                results = results + collision_checks(store, known)
        # The deploy gate, and deliberately NOT inside the suppression above. A
        # converge asserts the container is healthy and running the right image
        # and says nothing about the rebuild the deploy triggers afterwards, so
        # two deploys once reported success over a store serving nothing. A
        # check that VANISHES when it cannot run would restore exactly that:
        # doctor would exit 0 having never looked, and silence would again be
        # indistinguishable from success. Unable-to-check is a failure here.
        from .ingest.doctor import rebuild_check

        try:
            # A rebuild in flight has not written its row yet, so the newest
            # record is the PREVIOUS run - usually a success. Reporting that
            # would pass the deploy on stale evidence, which is worse than not
            # looking, so an unfinished rebuild is reported as not-yet-known
            # and a caller that gates on this retries until it settles.
            in_flight = rebuild_in_progress_note(Path(db_path))
            if in_flight:
                results.append(
                    CheckResult(
                        name="last rebuild",
                        ok=False,
                        detail=(
                            f"not yet known - {in_flight}. The newest record is "
                            "the run BEFORE this one, so passing on it would "
                            "report the wrong rebuild"
                        ),
                    )
                )
            else:
                with Store(db_path) as store:
                    results.append(rebuild_check(store.recent_rebuild_runs(limit=1)))
        except Exception as exc:
            results.append(
                CheckResult(
                    name="last rebuild",
                    ok=False,
                    detail=(f"could not be checked, which is not the same as fine: {exc}"),
                )
            )
        if getattr(args, "live", False):
            results += live_checks()
        print(report(results))
        return 1 if any(not r.ok for r in results) else 0

    if args.command == "duplication":
        from .verify.duplication import analyse

        # Read-only, so it runs safely alongside a scheduled pull rather
        # than needing the store to itself.
        with Store(db_path) as store:
            print(analyse(store).describe())
        return 0

    if args.command == "status":
        with Store(db_path) as store:
            for table, count in store.counts().items():
                print(f"{table:<16} {count}")
            # Beside the row counts, where somebody weighing up a wipe is
            # already looking. Discarding a young store is reasonable and
            # useful - it is the only honest test of installing from
            # nothing - and it stops being reasonable at a threshold nobody
            # can see unless it is printed.
            print()
            print("not restorable by any rebuild:")
            for what, count in store.irreplaceable().items():
                print(f"  {what:<24} {count}")
            # Beside them, because it is the same question asked backwards: those
            # count hand-work that exists, this counts hand-work that has been
            # LOST. An annotation pointing at no transaction is invisible from
            # every other angle - the row just looks uncategorised, which is
            # indistinguishable from one nobody has reached yet.
            #
            # Printed at zero as well. A count that appears only when it is bad
            # leaves the reader unable to tell "nothing is lost" from "nothing
            # looked", and this figure exists precisely to tell those apart.
            #
            # Every entity-keyed table, named where a count is non-zero. The
            # total alone would say how much work was lost without saying what
            # KIND - a lost categorisation and a lost review verdict are
            # recovered differently, and one line that reads "3" sends the
            # reader hunting through six tables for them.
            stranded = store.orphaned_entity_rows()
            # With its denominator: "0" alone cannot distinguish nothing lost
            # from nothing looked at, and this figure exists to tell those apart.
            print(
                f"  {'stranded work':<24} {sum(stranded.values())} "
                f"(across {len(stranded)} entity-keyed columns)"
            )
            for column, count in sorted(stranded.items()):
                if count:
                    print(f"    {column:<22} {count}")
        return 0

    if args.command == "backup":
        try:
            print(take_backup(db_path, Path(args.destination)).describe())
        except BackupRefused as refusal:
            # Loudly, and with the reason: a backup step that fails quietly is
            # indistinguishable from one that never ran, and the difference only
            # becomes interesting on the day it matters.
            print(f"BACKUP REFUSED: {refusal}", file=sys.stderr)
            return 1
        return 0

    if args.command == "verify-backup":
        try:
            counts = verify_copy(db_path, Path(args.backup))
        except BackupRefused as refusal:
            print(f"BACKUP NOT TRUSTWORTHY: {refusal}", file=sys.stderr)
            return 1
        print(f"verified {len(counts)} tables, {sum(counts.values())} rows, against {db_path}")
        return 0

    if args.command == "inspect-backup":
        from .ingest.backup import inspect_backup

        try:
            print(inspect_backup(Path(args.backup)).describe())
        except BackupRefused as refusal:
            # Not "NOT TRUSTWORTHY": this command makes no trust claim either
            # way, so a failure here means the file could not be READ at all.
            print(f"BACKUP UNREADABLE: {refusal}", file=sys.stderr)
            return 1
        return 0

    if args.command == "export-declared":
        from .export.export_declared import export_declared

        with Store(db_path) as store:
            exported = export_declared(store, Path(args.directory))
        print(exported.describe())
        return 0

    if args.command == "restore":
        from .ingest.restore import restore_backup

        # Defaults to the configured store, because restoring somewhere else and
        # then moving the file by hand is where the sidecars get left behind.
        target = Path(args.destination) if args.destination else db_path
        try:
            outcome = restore_backup(Path(args.backup), target, replace=bool(args.replace))
        except BackupRefused as refusal:
            print(f"RESTORE REFUSED: {refusal}", file=sys.stderr)
            return 1
        print(outcome.describe())
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
