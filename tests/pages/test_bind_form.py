"""The form that names an account offers the accounts already named.

An account that arrives under a new reference is very often an account already held: a bank
that re-issues its identifiers on a reconnect gave a card held for a year a new reference
(2026-11-16), and the form then offered a text box holding an invented name and no way to see,
let alone choose, the name the card already had. The box now completes from the named
accounts, and the invented name is one of the choices and no longer what the box holds.

Known answers, fixed before the component existed:

- two named accounts and one unnamed are held; the list offers the two, by reference, each
  labelled as its page name, and never the unnamed one (a provider-qualified reference is
  not a name anything can be bound to);
- the suggested new name is offered first and marked as new;
- the box starts empty and is required, so the list is not filtered down to the suggestion
  before a key is pressed, and an empty press is refused by the browser;
- a label is escaped;
- with nothing named and nothing suggested the box is a plain box that lists nothing.
"""

from __future__ import annotations

from datetime import date

from obdi.pages.bind_form import bind_form
from obdi.read.account_names import AccountShown, AccountsShown
from page_dom import Node, elements, parse

NEW_CARD = "truelayer:d5b8"
NAMES = AccountsShown(
    [
        AccountShown("halifax-cc", "Halifax CC"),
        AccountShown("starling-personal", "Personal"),
        AccountShown("truelayer:fbd1", "Some card"),
        AccountShown(NEW_CARD, "CREDIT card"),
    ]
)


def _form(**overrides: object) -> Node:
    given: dict[str, object] = {"suggestion": "lloyds-credit-card", "names": NAMES}
    given.update(overrides)
    return parse(bind_form(NEW_CARD, **given))  # type: ignore[arg-type]


def _box(page: Node) -> Node:
    return next(i for i in elements(page, "input") if i.attrs.get("name") == "canonical")


def _offered(page: Node) -> list[tuple[str, str]]:
    listing = next(iter(elements(page, "datalist")), None)
    if listing is None:
        return []
    options = elements(listing, "option")
    return [(o.attrs.get("value", ""), o.attrs.get("label", "")) for o in options]


class TestWhatTheBoxOffers:
    def test_BindForm_WithAccountsAlreadyNamed_OffersEachByItsReferenceUnderItsName(self):
        offered = _offered(_form())

        assert ("halifax-cc", "Halifax CC") in offered
        assert ("starling-personal", "Personal") in offered

    def test_BindForm_WithAnAccountNotYetNamed_DoesNotOfferItAsAName(self):
        values = [value for value, _ in _offered(_form())]

        assert "truelayer:fbd1" not in values
        assert NEW_CARD not in values

    def test_BindForm_WithAnAccountWhoseReferenceTheBindWouldRefuse_DoesNotOfferIt(self):
        """A choice must not end in an error page: the bind lower-cases what it is given and
        refuses a name outside its rule, so `Old Card` would be refused and `Joint` would
        be bound as `joint`, a different account."""
        names = AccountsShown(
            [
                AccountShown("Old Card", "An older card"),
                AccountShown("Joint", "Joint"),
                AccountShown("starling", "Named as a provider"),
                AccountShown("halifax-cc", "Halifax CC"),
            ]
        )

        offered = _offered(parse(bind_form(NEW_CARD, suggestion="", names=names)))

        assert offered == [("halifax-cc", "Halifax CC")]

    def test_BindForm_WithASuggestedName_OffersItFirstAndSaysItIsNew(self):
        first_value, first_label = _offered(_form())[0]

        assert first_value == "lloyds-credit-card"
        assert "new" in first_label.lower()

    def test_BindForm_WithASuggestionThatIsAlreadyAnAccount_OffersItOnceAsThatAccount(self):
        offered = _offered(_form(suggestion="halifax-cc"))

        assert [pair for pair in offered if pair[0] == "halifax-cc"] == [
            ("halifax-cc", "Halifax CC")
        ]

    def test_BindForm_WithNoSuggestion_OffersTheNamedAccountsAlone(self):
        assert sorted(_offered(_form(suggestion=""))) == [
            ("halifax-cc", "Halifax CC"),
            ("starling-personal", "Personal"),
        ]

    def test_BindForm_WithALabelCarryingMarkup_OffersItAsText(self):
        names = AccountsShown([AccountShown("odd", 'Joint <b>"ours"</b>')])

        html = bind_form(NEW_CARD, suggestion="", names=names)

        assert "<b>" not in html
        assert ("odd", 'Joint <b>"ours"</b>') in _offered(parse(html))


class TestTheBoxItself:
    def test_BindForm_Always_StartsEmptySoTheListIsNotNarrowedToOneName(self):
        assert _box(_form()).attrs.get("value", "") == ""

    def test_BindForm_Always_RequiresAName(self):
        assert "required" in _box(_form()).attrs

    def test_BindForm_WithSomethingToOffer_CompletesFromItsOwnList(self):
        page = _form()

        listing = next(iter(elements(page, "datalist")))
        assert listing.attrs.get("id")
        assert _box(page).attrs.get("list") == listing.attrs["id"]

    def test_BindForm_WithNothingNamedAndNothingSuggested_IsAPlainBoxListingNothing(self):
        page = _form(suggestion="", names=AccountsShown())

        assert not list(elements(page, "datalist"))
        assert "list" not in _box(page).attrs

    def test_BindForm_Always_PostsTheAccountItNames(self):
        page = _form()

        form = next(iter(elements(page, "form")))
        hidden = next(i for i in elements(page, "input") if i.attrs.get("name") == "account")
        assert (form.attrs.get("method"), form.attrs.get("action")) == ("post", "/bind")
        assert hidden.attrs.get("value") == NEW_CARD

    def test_BindForm_ForTwoAccountsOnOnePage_GivesEachItsOwnList(self):
        first = _form()
        second = parse(bind_form("truelayer:fbd1", suggestion="", names=NAMES))

        ids = {next(iter(elements(page, "datalist"))).attrs["id"] for page in (first, second)}
        assert len(ids) == 2


def _bind_forms(page: Node) -> list[Node]:
    return [f for f in elements(page, "form") if f.attrs.get("action") == "/bind"]


class TestEveryPageThatNamesAnAccount:
    """The three places the form sits. Each holds one unnamed account and two named ones, and
    each must offer the two."""

    HELD = AccountsShown(
        [AccountShown("halifax-cc", "Halifax CC"), AccountShown("starling-personal", "Personal")]
    )
    EXPECTED = frozenset({("halifax-cc", "Halifax CC"), ("starling-personal", "Personal")})

    def _unnamed(self):
        from obdi.pages.web import ExtendableAccount

        return ExtendableAccount(
            connection="lloyds",
            provider_ref="d5b8",
            display="CREDIT CARD",
            earliest=date(2026, 11, 16),
            canonical="truelayer:d5b8",
            unbound=True,
        )

    def test_CoveragePage_ForAnAccountNobodyHasNamed_OffersTheAccountsAlreadyNamed(self):
        from obdi.pages.web_sections import render_coverage

        page = parse(
            render_coverage(
                today=date(2026, 12, 20),
                holdings=lambda: [],
                account_timelines=lambda: {"truelayer:d5b8": {}},
                account_names=lambda: self.HELD,
            ).decode()
        )

        (form,) = _bind_forms(page)
        assert set(_offered(form)) >= self.EXPECTED

    def test_ActualPage_ForAnAccountWaitingForAName_OffersTheAccountsAPushAlreadyKnows(self):
        from obdi.pages import web

        roster: list[dict[str, object]] = [
            {"ref": "halifax-cc", "label": "Halifax CC", "state": "syncing", "count": 947},
            {"ref": "starling-personal", "label": "Personal", "state": "provision", "count": 0},
            {"ref": "truelayer:d5b8", "label": "CREDIT CARD", "state": "unnamed", "count": 5},
        ]

        page = parse(web._actual_rows(lambda: [], True, lambda: roster))

        (form,) = _bind_forms(page)
        assert set(_offered(form)) >= self.EXPECTED
        assert "truelayer:d5b8" not in {value for value, _ in _offered(form)}

    def test_ExtendHistory_ForAnUnnamedAccount_OffersTheAccountsAlreadyNamed(self):
        from obdi.pages import web

        page = parse(web._extend_rows(lambda: [self._unnamed()], names=lambda: self.HELD))

        (form,) = _bind_forms(page)
        assert set(_offered(form)) >= self.EXPECTED

    def test_ExtendHistory_WhenTheNamesCannotBeRead_StillOffersTheFormWithItsSuggestion(self):
        from obdi.pages import web

        def broken() -> AccountsShown:
            raise RuntimeError("the store is locked")

        page = parse(web._extend_rows(lambda: [self._unnamed()], names=broken))

        (form,) = _bind_forms(page)
        assert [label for _, label in _offered(form)] == ["A new name, suggested"]

    def test_ExtendHistory_WhenEveryAccountIsNamed_NeverAsksForTheNames(self):
        from dataclasses import replace

        from obdi.pages import web

        asked: list[int] = []

        def names() -> AccountsShown:
            asked.append(1)
            return self.HELD

        named = replace(self._unnamed(), canonical="halifax-cc", unbound=False)

        page = parse(web._extend_rows(lambda: [named], names=names))

        assert _bind_forms(page) == []
        assert asked == []
