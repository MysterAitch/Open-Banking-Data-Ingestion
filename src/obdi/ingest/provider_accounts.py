"""What each provider says an account IS, from the account lists its pulls have landed.

A pull lands the provider's list of accounts, cards, or Spaces whole, and obdi reads the ids out of
it. The rest - the name the bank gives the account, its type, its currency, the brand - was kept in
the payload and on no page but the raw explorer.

EVERY DIFFERENT THING SAID IS KEPT, WITH THE DAY IT WAS FIRST SEEN, and none is called the current
one. Identical bytes are stored once, under their first fetch (`Store.land_artefact`), so a name
that changed and then changed back leaves the changed list as the newest held: "the latest name"
would be the wrong one, and "first seen" is true of each.

NOT READ: the name printed on a card, which is a person's, and the account's numbers, which
`verify.identifiers` owns.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date

from .accounts import AccountMap
from .store import Store

#: Each kind of list: the key its records sit under, the provider whose ids they carry, and the
#: field that holds the id.
_LISTS = {
    "truelayer-accounts": ("results", "truelayer", "account_id"),
    "truelayer-cards": ("results", "truelayer", "account_id"),
    "starling-accounts": ("accounts", "starling", "accountUid"),
    "starling-spaces": ("savingsGoals", "starling", "savingsGoalUid"),
}

#: What is said of an account, in the order it is said: how the words are put (the bank, its name
#: for the account, the type, a card's network and last digits, the currency), and the fields they
#: are read from, the first one stated being the one used. A dotted name reaches into a nested
#: record.
_STATED = (
    ("{}", ("provider.display_name",)),
    ("{}", ("display_name", "name")),
    ("{}", ("account_type", "card_type", "accountType")),
    ("{}", ("card_network",)),
    ("ending {}", ("partial_card_number",)),
    ("{}", ("currency", "target.currency")),
)


@dataclass(frozen=True)
class ProviderStatement:
    """What one list says of an account that no earlier list of its connection had said: the
    provider's own words, the connection they came through, and the day they were first seen."""

    words: tuple[str, ...]
    source: str
    day: date


def _at(record: Mapping[str, object], path: str) -> str:
    found: object = record
    for part in path.split("."):
        found = found.get(part) if isinstance(found, dict) else None
    return found.strip() if isinstance(found, str) else ""


def _records(payload: object, key: str) -> Iterator[dict[str, object]]:
    try:
        decoded = json.loads(payload) if isinstance(payload, str | bytes) else None
    except ValueError:
        return
    listed = decoded.get(key) if isinstance(decoded, dict) else None
    for record in listed if isinstance(listed, list) else []:
        if isinstance(record, dict):
            yield record


def provider_statements(
    store: Store, account_map: AccountMap
) -> dict[str, tuple[ProviderStatement, ...]]:
    """What each account's providers say of it, by its canonical name, oldest first. One select
    over every list landed, so a page holds the answer and does not ask per view.

    A list that does not read is passed over: it is evidence beside the account and never what the
    account is made from, and the pull that landed it has already said so."""
    seen: set[tuple[str, str, int, str]] = set()
    said: dict[str, list[ProviderStatement]] = {}
    marks = ",".join("?" for _ in _LISTS)
    for row in store.connection.execute(
        "SELECT source, account_ref, payload, fetched_at FROM raw_artefacts "  # noqa: S608
        f"WHERE source IN ({marks}) ORDER BY fetched_at",
        tuple(_LISTS),
    ):
        key, provider, ident = _LISTS[str(row["source"])]
        through = str(row["account_ref"]) if provider == "truelayer" else provider
        day = date.fromisoformat(str(row["fetched_at"])[:10])
        for record in _records(row["payload"], key):
            reference = _at(record, ident)
            if not reference:
                continue
            ref = str(account_map.resolve(provider, reference))
            fresh = []
            for place, (put, paths) in enumerate(_STATED):
                value = next((v for v in (_at(record, p) for p in paths) if v), "")
                if value and (ref, through, place, value) not in seen:
                    seen.add((ref, through, place, value))
                    fresh.append(put.format(value))
            if fresh:
                said.setdefault(ref, []).append(ProviderStatement(tuple(fresh), through, day))
    return {ref: tuple(items) for ref, items in said.items()}
