"""Projecting the layer nobody can fetch again onto the filesystem.

Layer 0 already has an export: every raw artefact written out with a sidecar
carrying its provenance. That is the RECOVERABLE layer - the bank still holds it
and the statements are still in the inbox. The layer that no amount of fetching
recreates is the human one: categories somebody typed, accounts somebody
declared, review decisions somebody made after looking at evidence that could not
settle itself. It had no export at all, which is the wrong way round.

KEYED ON CONTENT IDENTITY, NOT ENTITY ID. An entity id folds in the account and
the artefact that first carried the row, so it is re-minted whenever the store is
rebuilt or a filing is corrected - this project's own documentation says as much
where it explains why entity ids are unfit for export. The annotation layer is
keyed on exactly that internally, which is the root of the two detachment defects
found in the durability review. An export keyed on content plus occurrence
survives a rebuild, and can be read by a fresh installation or by something that
is not this application.

A PROJECTION, NEVER A SECOND SOURCE OF TRUTH - the same doctrine the raw export
follows. Re-running overwrites in place, the tree can be deleted at will, and
nothing here is read back automatically. What it buys is that the irreplaceable
half of the store exists somewhere a person can read, grep, diff and copy.

ORPHANED WORK IS EXPORTED, AND MARKED. An annotation whose transaction has gone
is the most at-risk thing in the store: invisible from every other angle, because
the row simply reads as uncategorised. An export that quietly dropped it would be
discarding precisely what it exists to preserve, so it goes out with its content
identity recorded as absent - which is the honest answer, and the thing a person
recovering it needs to know first.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..core.buildinfo import describe as build_identifier
from ..core.namespaces import ENTITY_KEYED_TABLES, MANUAL_SOURCE

if TYPE_CHECKING:  # pragma: no cover - import cycle at runtime, types only
    from ..ingest.store import Store


#: The tables of the owner's decisions written out row for row, each to a file of its own name,
#: with what was later removed or closed: the history is part of what was decided.
WRITTEN_WHOLE = (
    "account_identifiers",
    "account_owners",
    "commitment_legs",
    "commitment_windows",
    "commitments",
    "declared_account_limits",
    "declared_account_rates",
    "disregarded_balances",
    "entities",
    "entity_exclusions",
    "entity_identifiers",
    "entity_rules",
    "fetch_marks",
    "goals",
    "preferences",
    "protection_history",
    "protections",
    "receivables",
    "record_scopes",
    "removed_stated_balances",
    "series_dismissals",
)

#: The tables written by a function of their own below, in the shape a person reads.
WRITTEN_SHAPED = (
    "annotations",
    "declared_accounts",
    "payment_labels",
    "review_queue",
    "splits",
    "statement_sections",
    "valuations",
)

#: Every other table, and why leaving it out loses no decision. A test reads the schema and fails
#: for a table in none of the three lists: goals, commitments, and entities each arrived without
#: anybody remembering this export.
NOT_WRITTEN: dict[str, str] = {
    "artefact_origins": "in the raw export's sidecars",
    "events": "the outbox of changes, written after the change it describes",
    "fetch_attempts": "what was asked of a provider and when, which decides nothing",
    "inferred_links": "a measurement of the learned rule",
    "obdi_meta": "describes the database file",
    "provider_facts": "found out by asking the provider, which can be asked again",
    "raw_artefacts": "the raw export",
    "rebuild_runs": "a record of rebuilds",
    "same_money_outcomes": "derived",
    "sighting_times": "derived",
    "sighting_words": "derived",
    "standing_epoch": "a counter",
    "statement_extractions": "derived from the statements",
    "statement_readings": "derived from the statements",
    "transaction_sources": "derived",
    "transactions": "derived; those a person typed are written from their artefacts",
    "transfer_pairs": "derived",
}


@dataclass(frozen=True)
class ExportResult:
    """What was written, per kind, so the caller reports evidence not success."""

    directory: Path
    counts: dict[str, int]
    orphaned: int

    def describe(self) -> str:
        lines = [f"exported to {self.directory}"]
        for kind, count in sorted(self.counts.items()):
            lines.append(f"  {kind.replace('_', ' '):<20} {count}")
        # Named rather than folded into the total: work that has lost its
        # transaction is the reason somebody would read this export at all.
        lines.append(
            f"  {'of which orphaned':<20} {self.orphaned}"
            + (" - annotations whose transaction no longer exists" if self.orphaned else "")
        )
        return "\n".join(lines)


def _annotations(store: Store) -> tuple[list[dict[str, object]], int]:
    """Every annotation, carried on content identity where one exists."""
    rows = store.connection.execute(
        """
        SELECT a.entity_id, a.kind, a.value, a.provenance, a.annotated_at,
               t.content_key, t.occurrence, t.account_id, t.value_date,
               t.amount_minor, t.description
        FROM annotations a
        LEFT JOIN transactions t ON t.entity_id = a.entity_id
        ORDER BY a.kind, a.annotated_at
        """
    ).fetchall()
    exported: list[dict[str, object]] = []
    orphaned = 0
    for row in rows:
        missing = row["content_key"] is None
        if missing:
            orphaned += 1
        exported.append(
            {
                "kind": str(row["kind"]),
                "value": str(row["value"]),
                "provenance": str(row["provenance"]),
                "annotated_at": str(row["annotated_at"]),
                # The identity that survives a rebuild. None when the row it
                # described has gone, which is a fact worth carrying rather than
                # a reason to drop the entry.
                "content_key": None if missing else str(row["content_key"]),
                "occurrence": None if missing else int(row["occurrence"] or 0),
                "orphaned": missing,
                # Context for a human reading the file, and for anyone trying to
                # match this against a store by hand.
                "account_id": None if missing else str(row["account_id"]),
                "value_date": None if missing else str(row["value_date"]),
                "amount_minor": None if missing else int(row["amount_minor"]),
                "description": None if missing else str(row["description"]),
                # Recorded last and named for what it is: useful for tracing
                # within THIS store, meaningless once it is rebuilt.
                "entity_id_at_export": str(row["entity_id"]),
            }
        )
    return exported, orphaned


def _declared_accounts(store: Store) -> list[dict[str, object]]:
    return [
        {
            "ref": record.ref,
            "kind": record.kind,
            "label": record.label,
            "parent": str(record.parent) if record.parent else "",
            "opened_on": record.opened.isoformat() if record.opened else "",
            "closed_on": record.closed.isoformat() if record.closed else "",
            "date_basis": record.date_basis,
        }
        for record in store.declared_accounts()
    ]


def _stated_balances(store: Store) -> list[dict[str, object]]:
    """The balances a person stated for an account, which no artefact can replay.

    Keyed by the account's reference as it is NOW, the name a person recovering
    the export reads. `balance_minor` is signed in the store's own convention,
    so money owed is negative.
    """
    from ..ingest.store import ACCOUNT_BALANCE_ASSET_PREFIX, ACCOUNT_BALANCE_KIND

    rows = store.connection.execute(
        "SELECT asset_id, observed_at, value_minor, currency FROM valuations "
        "WHERE kind = ? AND value_minor IS NOT NULL ORDER BY asset_id, observed_at",
        (ACCOUNT_BALANCE_KIND,),
    ).fetchall()
    return [
        {
            "account": str(row["asset_id"]).removeprefix(ACCOUNT_BALANCE_ASSET_PREFIX),
            "end_of_day": str(row["observed_at"]),
            "balance_minor": int(row["value_minor"]),
            "currency": str(row["currency"]),
        }
        for row in rows
    ]


def _typed_transactions(store: Store) -> list[dict[str, object]]:
    """What a person typed into an account, and whether it was later withdrawn.

    The entries are also layer-0 artefacts, so the raw export holds their bytes;
    this lists them as a person reads them. Keyed by the entry id, which is
    minted at entry and survives a rebuild, because they have no content
    identity of their own to be matched by.
    """
    from ..ingest.typed_transactions import typed_entries

    refs = [
        str(row[0])
        for row in store.connection.execute(
            "SELECT DISTINCT account_ref FROM raw_artefacts WHERE source = ? "
            "ORDER BY account_ref",
            (MANUAL_SOURCE,),
        )
    ]
    return [
        {
            "account": entry.account,
            "entry_id": entry.entry_id,
            "date": entry.day.isoformat(),
            "amount_minor": entry.amount_minor,
            "currency": "GBP",
            "description": entry.description,
            "withdrawn": entry.withdrawn,
        }
        for ref in refs
        for entry in typed_entries(store, ref)
    ]


def _statement_sections(store: Store) -> list[dict[str, object]]:
    """Which account a person gave each account of an "all accounts" statement.

    Keyed by the statement's digest (the hash of its bytes, which the raw
    export's sidecars carry) and the section's key, so the choice can be
    matched to its document by something other than this store's row ids.
    The account is as it is NOW.
    """
    return [
        {
            "digest": assignment.digest,
            "section": assignment.section_key,
            "label": assignment.label,
            "account": assignment.account_ref,
            "assigned_at": assignment.assigned_at,
        }
        for assignment in store.statement_section_assignments()
    ]


def _review_decisions(store: Store) -> list[dict[str, object]]:
    """Only the RESOLVED ones. An unresolved flag is a claim the current rules
    make about the current evidence - the rules will make it again, so it is not
    somebody's work and does not need preserving."""
    rows = store.connection.execute(
        """
        SELECT r.entity_id, r.reason, r.created_at, r.resolved_at,
               t.content_key, t.occurrence, t.account_id, t.description
        FROM review_queue r
        LEFT JOIN transactions t ON t.entity_id = r.entity_id
        WHERE r.resolved_at IS NOT NULL
        ORDER BY r.resolved_at
        """
    ).fetchall()
    return [
        {
            "reason": str(row["reason"]),
            "created_at": str(row["created_at"]),
            "resolved_at": str(row["resolved_at"]),
            "content_key": None if row["content_key"] is None else str(row["content_key"]),
            "occurrence": None if row["content_key"] is None else int(row["occurrence"] or 0),
            "orphaned": row["content_key"] is None,
            "account_id": None if row["content_key"] is None else str(row["account_id"]),
            "description": None if row["content_key"] is None else str(row["description"]),
        }
        for row in rows
    ]


def _splits(store: Store) -> list[dict[str, object]]:
    """Every split payment with its parts, by the identity that survives a rebuild. One whose
    payment has gone still says the day and the amount it was made against."""
    held = {
        str(row["entity_id"]): row
        for row in store.connection.execute(
            "SELECT entity_id, content_key, occurrence, account_id FROM transactions "
            "WHERE entity_id IN (SELECT entity_id FROM splits)"
        )
    }
    exported: list[dict[str, object]] = []
    for split in store.splits().values():
        row = held.get(split.row_ref)
        exported.append(
            {
                "content_key": None if row is None else str(row["content_key"]),
                "occurrence": None if row is None else int(row["occurrence"] or 0),
                "orphaned": row is None,
                "account_id": None if row is None else str(row["account_id"]),
                "value_date": split.day.isoformat(),
                "amount_minor": split.whole_minor,
                "parts": [
                    {"amount_minor": p.amount_minor, "category": p.category, "note": p.note}
                    for p in split.parts
                ],
                "declared_at": split.declared_at,
            }
        )
    return exported


def _whole_table(store: Store, table: str) -> list[dict[str, object]]:
    """Every row of one table as it is held. Ids that one of these tables gives another (a
    commitment's, an entity's) are kept, since they are what joins the files; a row about one
    transaction also carries the identity of it that survives a rebuild."""
    if not table.isidentifier():
        raise ValueError(f"unsafe identifier: {table}")
    keyed = ENTITY_KEYED_TABLES.get(table, ())
    exported: list[dict[str, object]] = []
    for row in store.connection.execute(f"SELECT * FROM {table} ORDER BY rowid"):  # noqa: S608
        entry: dict[str, object] = {name: row[name] for name in row.keys()}  # noqa: SIM118
        for column in keyed:
            found = store.connection.execute(
                "SELECT content_key, occurrence FROM transactions WHERE entity_id = ?",
                (row[column],),
            ).fetchone()
            entry["content_key"] = None if found is None else str(found["content_key"])
            entry["occurrence"] = None if found is None else int(found["occurrence"] or 0)
            entry["orphaned"] = found is None
        exported.append(entry)
    return exported


def _labels(store: Store) -> list[dict[str, object]]:
    """Every labelled payment, by the identity that survives a rebuild, as `_splits` gives them."""
    held = {
        str(row["entity_id"]): row
        for row in store.connection.execute(
            "SELECT entity_id, content_key, occurrence, account_id FROM transactions "
            "WHERE entity_id IN (SELECT entity_id FROM payment_labels)"
        )
    }
    exported: list[dict[str, object]] = []
    for ref, (day, labels) in store.payment_labels().items():
        row = held.get(ref)
        exported.append(
            {
                "content_key": None if row is None else str(row["content_key"]),
                "occurrence": None if row is None else int(row["occurrence"] or 0),
                "orphaned": row is None,
                "account_id": None if row is None else str(row["account_id"]),
                "value_date": day.isoformat(),
                "labels": list(labels),
            }
        )
    return exported


def export_declared(store: Store, out_dir: Path) -> ExportResult:
    """Write the irreplaceable layer to `out_dir`, overwriting in place."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    annotations, orphaned = _annotations(store)
    accounts = _declared_accounts(store)
    decisions = _review_decisions(store)
    balances = _stated_balances(store)
    sections = _statement_sections(store)
    typed = _typed_transactions(store)
    splits = _splits(store)
    labels = _labels(store)

    def write(name: str, payload: object) -> None:
        (out_dir / name).write_text(
            json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8"
        )

    write("annotations.json", annotations)
    write("declared-accounts.json", accounts)
    write("review-decisions.json", decisions)
    write("stated-balances.json", balances)
    write("statement-sections.json", sections)
    write("typed-transactions.json", typed)
    write("splits.json", splits)
    write("labels.json", labels)

    counts = {
        "annotations": len(annotations),
        "declared_accounts": len(accounts),
        "review_decisions": len(decisions),
        "stated_balances": len(balances),
        "statement_sections": len(sections),
        "typed_transactions": len(typed),
        "splits": len(splits),
        "labels": len(labels),
    }
    for table in WRITTEN_WHOLE:
        rows = _whole_table(store, table)
        write(f"{table.replace('_', '-')}.json", rows)
        counts[table] = len(rows)
    write(
        "manifest.json",
        {
            "counts": counts,
            "orphaned_annotations": orphaned,
            # Which code wrote it. An export read a year later is read by
            # different code, and the first question is what produced it.
            "build": build_identifier(),
            "keyed_on": "content_key + occurrence, which survive a rebuild",
        },
    )
    return ExportResult(directory=out_dir, counts=counts, orphaned=orphaned)
