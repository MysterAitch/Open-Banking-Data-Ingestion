"""The form that gives an account its name, the same on every page that offers it.

An account that turns up under a new reference is very often one already held: a bank that
re-issues its identifiers on a reconnect gave a card held for a year a new reference
(2026-11-16), and binding that reference to the card's existing name is what joins the two.
So the box completes from the accounts already named.

The box starts empty. A browser narrows a list to what the box already holds, so a box that
opened holding an invented name listed that name alone, and the accounts that could be chosen
were invisible until it was cleared. The invented name is offered as the first choice instead,
which costs a new account one more tap than it did.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable

from ..read.account_names import AccountShown

#: Where the form posts. The handler's route of the same name receives it.
BIND_ROUTE = "/bind"


def _list_id(ref: str) -> str:
    """One list per form: a page may hold several, and each offers its own suggested name."""
    return "names-for-" + re.sub(r"[^a-zA-Z0-9]+", "-", ref).strip("-")


def _choices(suggestion: str, names: Iterable[AccountShown]) -> list[tuple[str, str]]:
    """Each name the box offers, with what the browser shows beside it.

    A reference that still carries its provider is not a name: nothing can be bound to it.
    """
    named = sorted(
        ((a.ref, a.label or a.ref) for a in names if ":" not in a.ref),
        key=lambda pair: (pair[1].lower(), pair[0]),
    )
    if suggestion and suggestion not in {ref for ref, _ in named}:
        return [(suggestion, "A new name, suggested"), *named]
    return named


def datalist(identifier: str, choices: Iterable[tuple[str, str]]) -> str:
    """A list a text box completes from: each choice is the value entered and what is shown
    beside it. The browser's own element, so it needs no script and works by keyboard."""
    options = "".join(
        f'<option value="{html.escape(value)}" label="{html.escape(shown)}"></option>'
        for value, shown in choices
    )
    return f'<datalist id="{html.escape(identifier)}">{options}</datalist>'


def bind_form(
    ref: str,
    *,
    suggestion: str,
    names: Iterable[AccountShown],
    asks: str = "The account this is, or a new name for it",
) -> str:
    """The form naming the account at `ref`.

    `suggestion` is a new name worth offering, or empty. `names` is every account a page may
    name; only those already named are offered. `asks` is the box's accessible name.
    """
    choices = _choices(suggestion, names)
    listing, completes = "", ""
    if choices:
        listing = datalist(_list_id(ref), choices)
        completes = f' list="{html.escape(_list_id(ref))}"'
    return (
        f'<form method="post" action="{BIND_ROUTE}" '
        'style="display:flex;gap:.4rem;margin:.4rem 0">'
        f'<input type="hidden" name="account" value="{html.escape(ref)}">'
        f'<input name="canonical"{completes} aria-label="{html.escape(asks)}" '
        'placeholder="an account, or a new name" autocomplete="off" '
        'style="flex:1" required>'
        f"{listing}"
        '<button class="button" style="display:inline-block;padding:.5rem .8rem;border:0;'
        'cursor:pointer" type="submit">Bind</button></form>'
    )
