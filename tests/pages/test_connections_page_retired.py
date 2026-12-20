"""The Connections page, when a bank has been retired on purpose.

The day is 2026-12-20 12:00 UTC.

    oldbank    consent ended 2026-10-31, last answered 2026-10-31, feeds Old Card
               retired 2026-12-20, "replaced by newbank"
    newbank    consent ends 2027-02-14, answered 2026-12-20, feeds New Current

KNOWN ANSWERS, decided before the page was built:

    nothing asks for oldbank's consent to be renewed, and it has no Reconnect link
    oldbank is still on the page, inside a closed fold, saying when it was retired and why,
        what it fed, and when it last answered
    newbank's line is as it always was
    oldbank can be brought back with one press; newbank can be retired with one
    Fetch now is offered for newbank and not for oldbank
    the same page before retiring asks for the renewal (the opposite case)
    a note is the owner's words and is escaped
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from obdi.ingest.connections import Connection, ConnectionStore
from obdi.pages.web_sections import render_connections
from obdi.read.account_names import AccountShown, AccountsShown
from page_dom import Node, elements, parse

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

ACCOUNTS = AccountsShown(
    [
        AccountShown.named("old-card", "Old Card"),
        AccountShown.named("new-current", "New Current"),
    ]
)
FED = {("old-card", "truelayer"): ["oldbank"], ("new-current", "truelayer"): ["newbank"]}
ANSWERED = {"oldbank": "2026-10-31T11:42:00+00:00", "newbank": "2026-12-20T07:44:00+00:00"}


def store_of(tmp_path, *, retired: bool, note: str = "replaced by newbank") -> ConnectionStore:
    store = ConnectionStore(tmp_path / "c.json")
    store.put(
        Connection(
            connection_id="oldbank",
            provider="p",
            refresh_token="r",
            consent_expires_at=datetime(2026, 10, 31, 12, 0, tzinfo=UTC).isoformat(),
        )
    )
    store.put(
        Connection(
            connection_id="newbank",
            provider="p",
            refresh_token="r",
            consent_expires_at=datetime(2027, 2, 14, 12, 0, tzinfo=UTC).isoformat(),
        )
    )
    if retired:
        store.retire("oldbank", on=date(2026, 12, 20), note=note)
    return store


def page_of(store: ConnectionStore, **hooks) -> Node:
    hooks.setdefault("connection_last_answered", lambda: ANSWERED)
    hooks.setdefault("source_connections", lambda: FED)
    hooks.setdefault("account_names", lambda: ACCOUNTS)
    hooks.setdefault("retire_available", True)
    hooks.setdefault("fetch_now_available", True)
    hooks.setdefault("now", NOW)
    return parse(render_connections(store, **hooks).decode())


def reconnects(root: Node) -> list[str]:
    return sorted(
        a.attrs["href"]
        for a in elements(root, "a")
        if a.attrs.get("href", "").startswith("/connect?")
    )


def forms(root: Node, action: str) -> list[str]:
    """The connection each form of one action names."""
    return sorted(
        next(i.attrs["value"] for i in elements(f, "input") if i.attrs.get("name") == "name")
        for f in elements(root, "form")
        if f.attrs.get("action") == action
    )


def retired_fold(root: Node) -> Node:
    return next(d for d in elements(root, "details") if "retired" in d.classes)


class TestARetiredBank:
    def test_Connections_WhenABankIsRetired_NothingAsksForItsConsentOrOffersToReconnectIt(
        self, tmp_path
    ):
        root = page_of(store_of(tmp_path, retired=True))

        assert reconnects(root) == ["/connect?name=newbank"]
        assert not [n for n in elements(root, "ul", "ol") if "todos" in n.classes]
        assert "expired" not in root.text()

    def test_Connections_WhenABankIsRetired_ItIsKeptInAClosedFoldSayingWhenAndWhy(self, tmp_path):
        fold = retired_fold(page_of(store_of(tmp_path, retired=True)))

        assert "open" not in fold.attrs
        assert next(iter(elements(fold, "summary"))).text() == "1 retired connection"
        said = fold.text()
        assert "oldbank" in said
        assert "retired 2026-12-20" in said
        assert "replaced by newbank" in said
        assert "Old Card" in said
        assert "last answered 2026-10-31" in said

    def test_Connections_WhenABankIsRetired_TheBankInUseIsNotInTheFold(self, tmp_path):
        root = page_of(store_of(tmp_path, retired=True))

        folded = [li for li in elements(retired_fold(root), "li") if "source" in li.classes]
        assert len(folded) == 1
        assert "consent expires" not in retired_fold(root).text()
        assert "consent expires 2027-02-14" in root.text()

    def test_Connections_WhenABankIsRetired_ItCanBeBroughtBackAndTheOtherRetired(self, tmp_path):
        root = page_of(store_of(tmp_path, retired=True))

        assert forms(root, "/bring-back-connection") == ["oldbank"]
        assert forms(root, "/retire-connection") == ["newbank"]

    def test_Connections_WhenABankIsRetired_FetchNowIsOfferedOnlyForTheBankInUse(self, tmp_path):
        root = page_of(store_of(tmp_path, retired=True))

        fetches = sorted(
            i.attrs["value"]
            for f in elements(root, "form")
            if f.attrs.get("action") == "/fetch-now"
            for i in elements(f, "input")
            if i.attrs.get("name") == "connection"
        )
        assert fetches == ["newbank"]

    def test_Connections_WhenTheNoteHoldsMarkup_ItIsShownAsText(self, tmp_path):
        root = page_of(store_of(tmp_path, retired=True, note="merged <b>into</b> newbank"))

        assert "merged <b>into</b> newbank" in retired_fold(root).text()
        assert not list(elements(retired_fold(root), "b"))

    def test_Connections_WhenRetiredWithNoNote_SaysTheDayAlone(self, tmp_path):
        said = retired_fold(page_of(store_of(tmp_path, retired=True, note=""))).text()

        assert "retired 2026-12-20." in said


class TestBeforeRetiring:
    def test_Connections_WhenTheLapsedBankIsNotRetired_ItsRenewalIsAskedFor(self, tmp_path):
        root = page_of(store_of(tmp_path, retired=False))

        assert reconnects(root).count("/connect?name=oldbank") == 2
        assert [n for n in elements(root, "ul", "ol") if "todos" in n.classes]
        assert not [d for d in elements(root, "details") if "retired" in d.classes]
        assert forms(root, "/retire-connection") == ["newbank", "oldbank"]

    def test_Connections_WhenRetiringIsNotWired_NoPressIsOffered(self, tmp_path):
        root = page_of(store_of(tmp_path, retired=True), retire_available=False)

        assert forms(root, "/retire-connection") == []
        assert forms(root, "/bring-back-connection") == []
        assert "retired 2026-12-20" in retired_fold(root).text()
