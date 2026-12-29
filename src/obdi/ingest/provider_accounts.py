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

#: What is said of an account: the heading a page gives it, and the fields it is read from, the
#: first one stated being the one used. A dotted name reaches into a nested record.
_STATED = (
    ("Bank", ("provider.display_name",)),
    ("Name", ("display_name", "name")),
    ("Type", ("account_type", "card_type", "accountType")),
    ("Card network", ("card_network",)),
    ("Card number", ("partial_card_number",)),
    ("Currency", ("currency", "target.currency")),
)


@dataclass(frozen=True)
class ProviderStatement:
    """One thing a provider says of an account, in its own words: what it is, the words, the
    connection it came through, and the day it was first seen saying so."""

    what: str
    value: str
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
    """What each account's providers say of it, by its canonical name, in the order of `_STATED`
    and then of the day first seen. One select over every list landed, so a page holds the answer
    and does not ask per view.

    A list that does not read is passed over: it is evidence beside the account and never what the
    account is made from, and the pull that landed it has already said so."""
    first: dict[tuple[str, str, str, str], date] = {}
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
            for what, paths in _STATED:
                value = next((v for v in (_at(record, p) for p in paths) if v), "")
                if value:
                    first.setdefault((ref, what, value, through), day)
    order = {what: index for index, (what, _paths) in enumerate(_STATED)}
    said: dict[str, list[ProviderStatement]] = {}
    for (ref, what, value, through), day in first.items():
        said.setdefault(ref, []).append(ProviderStatement(what, value, through, day))
    return {
        ref: tuple(sorted(items, key=lambda s: (order[s.what], s.day, s.value)))
        for ref, items in said.items()
    }
