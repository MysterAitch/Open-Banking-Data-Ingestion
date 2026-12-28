"""The mobile connection interface.

Most of this is about the `state` parameter. It carries which connection is
being authorised through a redirect this service does not control, and
verifying it on return is what stops a code being redeemed into a connection
nobody chose.
"""

import threading
from datetime import UTC, date, datetime, timedelta
from http.server import HTTPServer

import httpx
import pytest

from obdi.ingest.connections import ConnectionStore, build_connection
from obdi.ingest.spaces import RECOVERY_BOUND
from obdi.pages.web import (
    AuthorisationSession,
    ConnectionHandler,
    WebConfig,
    _spaces_html,
    render_index,
)
from obdi.pages.web_sections import render_connections, render_coverage
from obdi.read.account_names import accounts_shown

TOKENS = {"access_token": "a", "refresh_token": "r", "expires_in": 3600}


class TestAuthorisationState:
    def test_State_WhenBegun_CarriesTheConnectionNameBack(self):
        session = AuthorisationSession()
        state = session.begin("halifax")
        assert session.claim(state) == "halifax"

    def test_State_WhenUnknown_Refused(self):
        # Without this a code could be redeemed into a connection nobody chose.
        with pytest.raises(KeyError):
            AuthorisationSession().claim("made-up-state")

    def test_State_WhenReused_RefusedTheSecondTime(self):
        # Single use, so a code replayed from browser history cannot rebind.
        session = AuthorisationSession()
        state = session.begin("halifax")
        session.claim(state)
        with pytest.raises(KeyError):
            session.claim(state)

    def test_State_WhenStale_Refused(self):
        session = AuthorisationSession()
        long_ago = datetime.now(UTC) - timedelta(hours=2)
        state = session.begin("halifax", now=long_ago)
        with pytest.raises(KeyError, match="expired"):
            session.claim(state)

    def test_State_WhenTwoAuthorisationsInFlight_KeptDistinct(self):
        # Connecting several banks in one sitting is the expected use.
        session = AuthorisationSession()
        first = session.begin("halifax")
        second = session.begin("nationwide")
        assert session.claim(second) == "nationwide"
        assert session.claim(first) == "halifax"

    def test_State_WhenGenerated_NotGuessable(self):
        session = AuthorisationSession()
        states = {session.begin("x") for _ in range(50)}
        assert len(states) == 50
        assert all(len(state) > 20 for state in states)


class TestIndexPage:
    def test_Page_WhenNoConnections_SaysSoRatherThanShowingAnEmptyList(self, tmp_path):
        page = render_connections(ConnectionStore(tmp_path / "c.json")).decode()
        assert "No bank is connected through the aggregator" in page

    def test_Page_WhenConsentHealthy_ShowsDaysRemaining(self, tmp_path):
        store = ConnectionStore(tmp_path / "c.json")
        store.put(build_connection(connection_id="halifax", provider="p", token_response=TOKENS))
        assert "(in 90 days)" in render_connections(store).decode()

    def test_Page_WhenConsentNearlyExpired_FlaggedProminently(self, tmp_path):
        store = ConnectionStore(tmp_path / "c.json")
        old = datetime.now(UTC) - timedelta(days=85)
        store.put(
            build_connection(
                connection_id="halifax", provider="p", token_response=TOKENS, now=old
            )
        )
        page = render_connections(store).decode()
        assert "(in 5 days)" in page and "/connect?name=halifax" in page

    def test_Page_WhenConsentExpired_ShownAsExpired(self, tmp_path):
        store = ConnectionStore(tmp_path / "c.json")
        old = datetime.now(UTC) - timedelta(days=95)
        store.put(
            build_connection(
                connection_id="halifax", provider="p", token_response=TOKENS, now=old
            )
        )
        assert "expired" in render_connections(store).decode()

    def test_Page_WhenRendered_SizedForAPhone(self, tmp_path):
        # It exists to be used from a phone; without a viewport it renders
        # zoomed out and the tap targets become unusable.
        page = render_index(ConnectionStore(tmp_path / "c.json")).decode()
        assert "viewport" in page

    def test_Page_WhenConnectionExists_OffersReconnectUnderTheSameName(self, tmp_path):
        # A new name would silently create a second connection to one bank.
        store = ConnectionStore(tmp_path / "c.json")
        old = datetime.now(UTC) - timedelta(days=85)
        store.put(
            build_connection(
                connection_id="halifax", provider="p", token_response=TOKENS, now=old
            )
        )
        assert "/connect?name=halifax" in render_connections(store).decode()


@pytest.fixture
def server(tmp_path):
    config = WebConfig(
        client_id="client-1",
        client_secret="secret-1",
        redirect_uri="https://obdi.example.com/callback",
        connection_store=ConnectionStore(tmp_path / "c.json"),
    )
    handler = type(
        "TestHandler",
        (ConnectionHandler,),
        {"config": config, "session": AuthorisationSession()},
    )
    httpd = HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}", config, handler.session
    finally:
        httpd.shutdown()
        httpd.server_close()


class TestRouting:
    def test_Index_WhenRequested_Served(self, server):
        base, _, _ = server
        assert httpx.get(f"{base}/").status_code == 200

    def test_Connect_WhenNamed_RedirectsToTheBank(self, server):
        base, _, session = server
        response = httpx.get(f"{base}/connect", params={"name": "halifax"}, follow_redirects=False)
        assert response.status_code == 302
        assert "auth.truelayer.com" in response.headers["location"]
        assert len(session) == 1

    def test_Connect_WhenNameMissing_Refused(self, server):
        base, _, _ = server
        assert httpx.get(f"{base}/connect").status_code == 400

    def test_Callback_WhenStateUnrecognised_Refused(self, server):
        base, _, _ = server
        response = httpx.get(f"{base}/callback", params={"code": "abc", "state": "forged"})
        assert response.status_code == 400
        assert "verify" in response.text.lower()

    def test_Callback_WhenBankReportsFailure_ReasonShown(self, server):
        base, _, _ = server
        response = httpx.get(
            f"{base}/callback",
            params={"error": "access_denied", "error_description": "Cancelled at bank"},
        )
        assert response.status_code == 400
        assert "Cancelled at bank" in response.text

    def test_UnknownPath_WhenRequested_NotFound(self, server):
        base, _, _ = server
        assert httpx.get(f"{base}/no-such-page").status_code == 404


class TestDeepHistoryIsFetchedWhileItIsStillReachable:
    """The backfill must start on authorisation, not on the next schedule.

    Beyond ninety days needs strong customer authentication, and the only moment
    one has just happened is the callback. A scheduler running hours later gets
    the ninety-day cap and the remainder is unrecoverable - so "it will be
    picked up on the next run" is not a substitute, it is data loss deferred.
    """

    def test_Authorisation_WhenItSucceeds_StartsTheBackfillImmediately(
        self, monkeypatch, tmp_path
    ):
        started: list[str] = []
        config = WebConfig(
            client_id="client-1",
            client_secret="secret-1",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            start_backfill=lambda name, psu_ip=None: (started.append(name), True)[1],
        )
        monkeypatch.setattr(
            "obdi.pages.web.exchange_code",
            lambda **_: {"access_token": "a", "refresh_token": "r", "expires_in": 3600},
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{httpd.server_port}"
            state = handler.session.begin("nationwide")
            response = httpx.get(f"{base}/callback", params={"code": "c", "state": state})
        finally:
            httpd.shutdown()

        assert response.status_code == 200
        assert started == ["nationwide"], "authorising must trigger its own backfill"

    def test_Authorisation_WhenNoBackfillRuns_SaysSoRatherThanImplyingSuccess(
        self, monkeypatch, tmp_path
    ):
        config = WebConfig(
            client_id="client-1",
            client_secret="secret-1",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            start_backfill=None,
        )
        monkeypatch.setattr(
            "obdi.pages.web.exchange_code",
            lambda **_: {"access_token": "a", "refresh_token": "r", "expires_in": 3600},
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{httpd.server_port}"
            state = handler.session.begin("halifax")
            response = httpx.get(f"{base}/callback", params={"code": "c", "state": state})
        finally:
            httpd.shutdown()

        # Silence would be the dangerous outcome: the reader assumes history is
        # being fetched, and only discovers otherwise once it is too late.
        assert "obdi pull halifax" in response.text


class TestTheHomepageWarnsAboutAnUnusableSecret:
    """A malformed secret must announce itself where the person is.

    Not by refusing to start - the consent clocks and reconnect links owe
    nothing to an online-only credential - and not by waiting for the next
    authorisation to fail with a burnt single-use code. Checked at render, so
    fixing the file clears the banner on refresh with no restart.
    """

    def test_Index_WhenTheSecretIsMalformed_ShowsTheBanner(self, monkeypatch, tmp_path):
        secret = tmp_path / "client-secret"
        secret.write_text('"quoted-and-wrong"', encoding="utf-8")
        monkeypatch.setenv("TRUELAYER_CLIENT_SECRET_FILE", str(secret))

        page = render_index(ConnectionStore(tmp_path / "c.json")).decode()

        assert "looks malformed" in page
        assert "quoted-and-wrong" not in page, "never show the value, even a broken one"

    def test_Index_WhenTheSecretIsWellFormed_ShowsNoBanner(self, monkeypatch, tmp_path):
        secret = tmp_path / "client-secret"
        secret.write_text("tlcs_live_abcdefghij1234567890", encoding="utf-8")
        monkeypatch.setenv("TRUELAYER_CLIENT_SECRET_FILE", str(secret))

        page = render_index(ConnectionStore(tmp_path / "c.json")).decode()

        assert "malformed" not in page

    def test_Index_AfterTheFileIsFixed_TheBannerClearsOnRefreshWithoutRestart(
        self, monkeypatch, tmp_path
    ):
        secret = tmp_path / "client-secret"
        secret.write_text('"quoted-and-wrong"', encoding="utf-8")
        monkeypatch.setenv("TRUELAYER_CLIENT_SECRET_FILE", str(secret))
        store = ConnectionStore(tmp_path / "c.json")

        assert "malformed" in render_index(store).decode()

        secret.write_text("tlcs_live_abcdefghij1234567890", encoding="utf-8")

        assert "malformed" not in render_index(store).decode()


class TestPreflightBeforeTheBank:
    """Concerns are cheaper before the bank than after it.

    The expensive failure is a completed bank login whose code burns against a
    credential that could never exchange it. A quick check between the connect
    click and the redirect converts that into an immediate page - with a way
    to proceed anyway, because a preflight that cannot be overridden becomes a
    gate whenever the check itself is wrong.
    """

    def _server(self, tmp_path, preflight):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            preflight=preflight,
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, handler, f"http://127.0.0.1:{httpd.server_port}"

    def test_Connect_WhenPreflightRaisesConcerns_StopsBeforeTheBankAndOffersOverride(
        self, tmp_path
    ):
        httpd, handler, base = self._server(
            tmp_path, lambda: ["the secret does not start with tlcs_live_"]
        )
        try:
            response = httpx.get(f"{base}/connect", params={"name": "halifax"})
        finally:
            httpd.shutdown()

        assert response.status_code == 200, "a concern page, not a redirect"
        assert "tlcs_live_" in response.text
        assert "force=1" in response.text, "the override must be offered"
        assert len(handler.session) == 0, "no state minted for a journey not started"

    def test_Connect_WhenForced_ProceedsToTheBankDespiteConcerns(self, tmp_path):
        httpd, handler, base = self._server(tmp_path, lambda: ["definitely broken"])
        try:
            response = httpx.get(
                f"{base}/connect", params={"name": "halifax", "force": "1"}
            )
        finally:
            httpd.shutdown()

        assert response.status_code == 302
        assert "auth.truelayer.com" in response.headers["location"]
        assert len(handler.session) == 1

    def test_Connect_WhenPreflightIsClear_RedirectsExactlyAsBefore(self, tmp_path):
        httpd, handler, base = self._server(tmp_path, lambda: [])
        try:
            response = httpx.get(f"{base}/connect", params={"name": "halifax"})
        finally:
            httpd.shutdown()

        assert response.status_code == 302
        assert len(handler.session) == 1

    def test_Connect_WithNoPreflightConfigured_BehavesAsBefore(self, tmp_path):
        httpd, _handler, base = self._server(tmp_path, None)
        try:
            response = httpx.get(f"{base}/connect", params={"name": "halifax"})
        finally:
            httpd.shutdown()

        assert response.status_code == 302


class TestTheHomepageShowsWhatIsHeld:
    """The answer to "did the backfill work?" belongs on the page, not in a shell.

    The whole interface exists so the quarterly chores happen from a phone;
    sending someone to docker exec to learn what a connection fetched defeats
    that at the moment of greatest curiosity - right after connecting.
    """

    def test_Index_WhenHoldingsAreProvided_ShowsCountAndRangePerAccount(self, tmp_path):
        from obdi.verify.coverage import SourceCoverage

        holdings = [
            SourceCoverage(
                account_id="halifax-current",
                source="truelayer",
                count=1042,
                earliest=date(2024, 8, 2),
                latest=date(2026, 8, 1),
                inflow_minor=100,
                outflow_minor=200,
                with_durable_id=1042,
            )
        ]

        page = render_coverage(holdings=lambda: holdings).decode()

        assert "halifax-current" in page
        assert "1,042" in page
        assert "2024-08-02" in page and "2026-08-01" in page

    def test_Index_WithNoHoldingsHook_RendersExactlyAsBefore(self, tmp_path):
        page = render_coverage().decode()

        assert "Held so far" not in page

    def test_Index_AStaleFeedWarning_RendersAboveTheHoldings(self, tmp_path):
        from obdi.verify.coverage import SourceCoverage

        holdings = [
            SourceCoverage(
                account_id="starling-personal",
                source="starling",
                count=4703,
                earliest=date(2019, 1, 20),
                latest=date(2026, 8, 5),
                inflow_minor=100,
                outflow_minor=200,
                with_durable_id=4703,
            )
        ]
        warning = (
            "starling-personal: the starling feed last delivered a transaction dated "
            "2026-08-05, but truelayer holds transactions to 2026-08-09 - 4 days "
            "behind a live witness; the feed may be stuck"
        )

        page = render_coverage(
            holdings=lambda: holdings,
            feed_warnings=lambda: [warning],
        ).decode()

        # A stuck feed must not hide behind a quiet-looking coverage bar:
        # the warning renders in the holdings section, evidence and all.
        assert "the feed may be stuck" in page
        assert "2026-08-05" in page and "2026-08-09" in page

    def test_Index_WhenTheHoldingsHookFails_ThePageStillRenders(self, tmp_path):
        def boom():
            raise RuntimeError("store locked")

        page = render_coverage(holdings=boom).decode()

        # A reporting extra must never take down the page - the store may
        # legitimately be mid-write during a backfill, which is exactly when
        # someone is refreshing.
        assert "<h1>" in page and "Coverage by source" in page


class TestTheAuthorisersAddressIsTheRealOne:
    """Behind a reverse proxy, the socket peer is the proxy, not the person.

    The TLS-terminating layer proxies from loopback, so the connection's own
    address is 127.0.0.1 - and declaring THAT as the customer's address to a
    regulated counterparty is worse than declaring nothing. The proxy forwards
    the true client address in X-Forwarded-For; use it, and when neither source
    is credible, stay silent rather than assert garbage.
    """

    def _authorise(self, monkeypatch, tmp_path, headers):
        received: list[object] = []
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            start_backfill=lambda name, psu_ip=None: (received.append(psu_ip), True)[1],
        )
        monkeypatch.setattr(
            "obdi.pages.web.exchange_code",
            lambda **_: {"access_token": "a", "refresh_token": "r", "expires_in": 3600},
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{httpd.server_port}"
            state = handler.session.begin("halifax")
            httpx.get(
                f"{base}/callback", params={"code": "c", "state": state}, headers=headers
            )
        finally:
            httpd.shutdown()
        return received

    def test_Backfill_BehindTheProxy_GetsTheForwardedAddress(self, monkeypatch, tmp_path):
        received = self._authorise(
            monkeypatch, tmp_path, {"X-Forwarded-For": "100.96.178.101"}
        )

        assert received == ["100.96.178.101"]

    def test_Backfill_WithOnlyALoopbackPeer_DeclaresNothing(self, monkeypatch, tmp_path):
        received = self._authorise(monkeypatch, tmp_path, {})

        assert received == [None], "silence beats asserting 127.0.0.1 to a bank"


class TestExtendingHistoryFromThePage:
    """Window probing as buttons: verifiably human, one click per window.

    Every extend is a real person pressing a real button on their own device -
    the forwarded address rides along as the attended declaration, and the
    landed artefact carries it as permanent provenance. The CLI stays for
    scripting; the page is where a human belongs.
    """

    def _server(self, tmp_path, extendables, extend_window):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            extendables=extendables,
            extend_window=extend_window,
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_Index_ListsExtendableAccountsWithWindowButtons(self, tmp_path):
        from obdi.pages.web import ExtendableAccount

        httpd, base = self._server(
            tmp_path,
            lambda: [
                ExtendableAccount(
                    connection="halifax",
                    provider_ref="e9f8",
                    display="Current Account",
                    earliest=date(2024, 8, 2),
                )
            ],
            lambda **_: "",
        )
        try:
            page = httpx.get(f"{base}/connections").text
        finally:
            httpd.shutdown()

        assert "Current Account" in page
        assert "2024-08-02" in page
        for days in (1, 7, 30, 90, 365, 730):
            assert f'name="days" value="{days}"' in page

    def test_Extend_CallsTheHookWithTheForwardedAddress(self, tmp_path):
        captured = {}

        def extend(connection, provider_ref, days, psu_ip):
            captured.update(
                connection=connection, ref=provider_ref, days=days, psu_ip=psu_ip
            )
            return "landed 12 transactions; window now reaches 2024-01-01"

        httpd, base = self._server(tmp_path, lambda: [], extend)
        try:
            response = httpx.post(
                f"{base}/extend",
                data={"connection": "halifax", "account": "e9f8", "days": "365"},
                headers={"X-Forwarded-For": "100.96.178.101"},
            )
        finally:
            httpd.shutdown()

        assert captured == {
            "connection": "halifax", "ref": "e9f8", "days": 365,
            "psu_ip": "100.96.178.101",
        }
        assert "2024-01-01" in response.text

    def test_Extend_WhenTheProviderRefuses_ShowsTheReasonAndTheWayHome(self, tmp_path):
        def refuse(**_):
            raise RuntimeError("Transaction fetch failed (HTTP 400): invalid_date_range")

        httpd, base = self._server(tmp_path, lambda: [], refuse)
        try:
            response = httpx.post(
                f"{base}/extend",
                data={"connection": "halifax", "account": "e9f8", "days": "365"},
            )
        finally:
            httpd.shutdown()

        assert response.status_code == 502
        assert "invalid_date_range" in response.text
        assert "Back to overview" in response.text


    def test_Extend_ResultPages_KeepTheButtons_ForRepeatedPressing(self, tmp_path):
        from obdi.pages.web import ExtendableAccount

        accounts = lambda: [  # noqa: E731
            ExtendableAccount(
                connection="halifax",
                provider_ref="e9f8",
                display="Current Account",
                earliest=date(2022, 8, 3),
            )
        ]

        httpd, base = self._server(tmp_path, accounts, lambda **_: "landed 3")
        try:
            success = httpx.post(
                f"{base}/extend",
                data={"connection": "halifax", "account": "e9f8", "days": "365"},
            ).text
        finally:
            httpd.shutdown()

        def refuse(**_):
            raise RuntimeError("Transaction fetch failed (HTTP 400): invalid_date_range")

        httpd, base = self._server(tmp_path, accounts, refuse)
        try:
            failure = httpx.post(
                f"{base}/extend",
                data={"connection": "halifax", "account": "e9f8", "days": "365"},
            ).text
        finally:
            httpd.shutdown()

        # Press, read, press again - on both outcomes, without a round trip.
        for page in (success, failure):
            assert 'name="days" value="365"' in page
            assert 'name="days" value="1"' in page

    def test_Extend_ResultPage_ShowsOnlyThePressedAccount(self, tmp_path):
        from obdi.pages.web import ExtendableAccount

        httpd, base = self._server(
            tmp_path,
            lambda: [
                ExtendableAccount(
                    connection="halifax",
                    provider_ref="e9f8",
                    display="Current Account",
                    earliest=date(2020, 8, 7),
                ),
                ExtendableAccount(
                    connection="halifax",
                    provider_ref="b532",
                    display="Instant Saver",
                    earliest=date(2021, 7, 7),
                ),
            ],
            lambda **_: "landed 3",
        )
        try:
            page = httpx.post(
                f"{base}/extend",
                data={"connection": "halifax", "account": "e9f8", "days": "7"},
            ).text
        finally:
            httpd.shutdown()

        # Mid-probe, the page repeats ONE account's controls - the one just
        # pressed - because a wall of every account's buttons is where the
        # wrong account gets pressed.
        assert "Current Account" in page
        assert "Instant Saver" not in page

    def test_Extend_Refusal_StatesTheWindowThatWasAsked(self, tmp_path):
        from obdi.ingest.providers.truelayer import TrueLayerError

        def refuse(**_):
            exc = TrueLayerError(
                "Transaction fetch failed (HTTP 400): invalid_date_range",
                status=400,
                code="invalid_date_range",
                description="Date range not permitted.",
            )
            exc.asked_window = "since 2011-04-12 until 2013-04-12 (730 day step)"
            raise exc

        httpd, base = self._server(tmp_path, lambda: [], refuse)
        try:
            page = httpx.post(
                f"{base}/extend",
                data={"connection": "halifax", "account": "e9f8", "days": "730"},
            ).text
        finally:
            httpd.shutdown()

        prominent = page.split("<details", 1)[0]
        assert "since 2011-04-12 until 2013-04-12" in prominent
        # The boundary-shaped remedy for a walking-back refusal.
        assert "fixed DATE" in prominent

    def test_ExtendRow_ShowsCoverageFreshness_AndShoutsWhenStale(self, tmp_path):
        from datetime import UTC, datetime, timedelta

        from obdi.pages.web import ExtendableAccount

        today = datetime.now(UTC).date()

        httpd, base = self._server(
            tmp_path,
            lambda: [
                ExtendableAccount(
                    connection="halifax",
                    provider_ref="fresh",
                    display="Fresh Account",
                    earliest=date(2020, 8, 7),
                    covered_to=today,
                    last_landed="2026-08-02T01:27:03+00:00",
                ),
                ExtendableAccount(
                    connection="halifax",
                    provider_ref="stale",
                    display="Stale Account",
                    earliest=date(2020, 8, 7),
                    covered_to=today - timedelta(days=9),
                ),
            ],
            lambda **_: "",
        )
        try:
            page = httpx.get(f"{base}/connections").text
        finally:
            httpd.shutdown()

        # Fresh: stated quietly. Stale: a loud pill with the lag in days -
        # the quietly-stopped-scheduler failure made visible from the page.
        assert f"covered to {today.isoformat()}" in page
        assert "stale: 9 days behind" in page
        assert page.count("stale:") == 1

    def test_ExtendRow_ForAnEmptyAccount_ShowsHowFarProbing_HasAlreadyReached(
        self, tmp_path
    ):
        from obdi.pages.web import ExtendableAccount

        httpd, base = self._server(
            tmp_path,
            lambda: [
                ExtendableAccount(
                    connection="halifax",
                    provider_ref="spare",
                    display="Spare Account",
                    earliest=None,
                    probed_back_to=date(2020, 8, 5),
                )
            ],
            lambda **_: "",
        )
        try:
            page = httpx.get(f"{base}/connections").text
        finally:
            httpd.shutdown()

        assert "probed back to 2020-08-05" in page

    def test_Extend_ProviderErrorParts_AreRenderedSeparately_NotAsOneJsonBlob(self, tmp_path):
        from obdi.ingest.providers.truelayer import TrueLayerError

        def refuse(**_):
            raise TrueLayerError(
                "Transaction fetch failed (HTTP 403): sca_exceeded",
                status=403,
                code="sca_exceeded",
                description="SCA exemption has expired. The PSU should re-authenticate.",
                provider_details="403 access_denied: SCA exemption has expired",
                raw='{"error":"sca_exceeded","error_description":"SCA exemption has expired."}',
            )

        httpd, base = self._server(tmp_path, lambda: [], refuse)
        try:
            response = httpx.post(
                f"{base}/extend",
                data={"connection": "halifax", "account": "e9f8", "days": "365"},
            )
        finally:
            httpd.shutdown()

        page = response.text
        prominent = page.split("<details", 1)[0]
        # The machine code stands alone, the prose stands alone, and the
        # matching remedy is in the prominent part - not lost in a blob.
        assert "<code>sca_exceeded</code>" in prominent
        assert "SCA exemption has expired." in prominent
        assert "Re-authorise" in prominent
        # The acronyms the provider throws around are defined on the page.
        assert "Strong Customer Authentication" in prominent
        assert "Payment Services User" in prominent
        # The raw body is available, but folded away, pretty at display time.
        assert "<details><summary>Full provider response</summary>" in page
        assert "error_description" in page.split("Full provider response", 1)[1]

    def test_Extend_OtherProviderErrors_DoNotClaimTheScaRemedy(self, tmp_path):
        from obdi.ingest.providers.truelayer import TrueLayerError

        def refuse(**_):
            raise TrueLayerError(
                "Transaction fetch failed (HTTP 400): invalid_date_range",
                status=400,
                code="invalid_date_range",
                description="The requested window is not valid.",
            )

        httpd, base = self._server(tmp_path, lambda: [], refuse)
        try:
            response = httpx.post(
                f"{base}/extend",
                data={"connection": "halifax", "account": "e9f8", "days": "365"},
            )
        finally:
            httpd.shutdown()

        page = response.text
        prominent = page.split("<details", 1)[0]
        assert "<code>invalid_date_range</code>" in prominent
        # The SCA remedy exists on the page only inside the folded full list.
        assert "Re-authorise" not in prominent
        assert "Re-authorise" in page


class TestProbingGuidanceOnThePage:
    """The page says what pressing will meet: window freshness and walls.

    Advisory, never gates - the provider is the only authority, and a
    boundary is de-emphasised rather than forbidden.
    """

    def _server(self, tmp_path, extendables, extend_window=None, extend_max=None):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            extendables=extendables,
            extend_window=extend_window or (lambda **_: ""),
            extend_max=extend_max,
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_Row_ShowsTheAuthenticationFreshnessNote(self, tmp_path):
        from obdi.pages.web import ExtendableAccount

        httpd, base = self._server(
            tmp_path,
            lambda: [
                ExtendableAccount(
                    connection="halifax",
                    provider_ref="e9f8",
                    display="Current Account",
                    earliest=date(2024, 8, 2),
                    auth_note="deep-history window likely OPEN: about 3 min left",
                )
            ],
        )
        try:
            page = httpx.get(f"{base}/connections").text
        finally:
            httpd.shutdown()

        assert "likely OPEN" in page

    def test_Row_WithAKnownBoundary_FoldsTheButtonsAwayButKeepsThem(self, tmp_path):
        from obdi.pages.web import ExtendableAccount

        httpd, base = self._server(
            tmp_path,
            lambda: [
                ExtendableAccount(
                    connection="halifax",
                    provider_ref="e9f8",
                    display="Current Account",
                    earliest=date(2013, 4, 12),
                    boundary=date(2013, 4, 12),
                )
            ],
        )
        try:
            page = httpx.get(f"{base}/connections").text
        finally:
            httpd.shutdown()

        assert "Boundary reached" in page and "2013-04-12" in page
        # De-emphasised: inside a fold. Not forbidden: still present.
        folded = page.split("<summary>Probe anyway</summary>", 1)
        assert len(folded) == 2
        assert 'name="days" value="1"' in folded[1]

    def test_ExtendMax_OnePress_RunsTheWalkAndShowsTheTranscript(self, tmp_path):
        calls = []

        def walk(connection, provider_ref, psu_ip):
            calls.append((connection, provider_ref, psu_ip))
            return "+730d: landed\n+1d: refused (invalid_date_range)\nThe boundary is found"

        httpd, base = self._server(tmp_path, lambda: [], extend_max=walk)
        try:
            page = httpx.post(
                f"{base}/extend-max",
                data={"connection": "halifax", "account": "e9f8"},
                headers={"X-Forwarded-For": "100.96.178.101"},
            ).text
        finally:
            httpd.shutdown()

        assert calls == [("halifax", "e9f8", "100.96.178.101")]
        assert "+730d: landed" in page
        assert "The boundary is found" in page
        # Transcript line breaks survive as breaks, not one blurred line.
        assert "<br>" in page


class TestUpdateAwareness:
    """The updater and the humans must not trample each other: starting a
    bank authorisation mid-update risks the five-minute SCA window, so
    the page defers it; a normal connect takes the bank-auth lease so the
    updater defers instead."""

    def _server(self, tmp_path, **hooks):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            **hooks,
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_Connect_WhileStackUpdates_IsDeferredWithAnExplanation(self, tmp_path):
        httpd, base = self._server(tmp_path, update_in_progress=lambda: True)
        try:
            response = httpx.get(f"{base}/connect?name=halifax")
        finally:
            httpd.shutdown()

        assert response.status_code == 503
        assert "SCA" in response.text

    def test_Connect_TakesTheBankAuthLease(self, tmp_path):
        taken = []
        httpd, base = self._server(
            tmp_path,
            update_in_progress=lambda: False,
            auth_lease_take=lambda: taken.append(1),
        )
        try:
            httpx.get(f"{base}/connect?name=halifax", follow_redirects=False)
        finally:
            httpd.shutdown()

        assert taken == [1]

    def test_SchedulerPulse_FreshCycle_ReadsQuietly(self):
        from datetime import UTC, datetime

        from obdi.pages.web import _scheduler_row

        row = _scheduler_row(
            lambda: {"at": "2026-08-02T12:00:00Z", "interval_seconds": 21600},
            now=datetime(2026, 8, 2, 13, 0, 0, tzinfo=UTC),
        )

        assert "12:00" in row
        assert "warn" not in row
        assert "next due" in row

    def test_SchedulerPulse_Overdue_WarnsAndNamesTheContainer(self):
        from datetime import UTC, datetime

        from obdi.pages.web import _scheduler_row

        row = _scheduler_row(
            lambda: {"at": "2026-08-02T00:00:00Z", "interval_seconds": 21600},
            now=datetime(2026, 8, 2, 12, 0, 0, tzinfo=UTC),
        )

        assert "warn" in row
        assert "obdi-pull" in row

    def test_SchedulerPulse_NeverSeen_SaysNothing(self):
        from obdi.pages.web import _scheduler_row

        assert _scheduler_row(lambda: {}) == ""
        assert _scheduler_row(None) == ""


class TestEmptyKnownRefsStayBindable:
    def test_SourceQualifiedEmptyRow_CarriesABindBox(self):
        """After a consolidating rebuild the raw refs hold zero rows -
        and renaming the map edge is exactly the repair such a row needs,
        so losing the bind box with the rows locked the user out of the
        fix. The bind moves nothing; the next rebuild applies the edge."""
        from datetime import date

        from obdi.pages.web_sections import render_coverage
        from obdi.verify.coverage import SourceCoverage

        rendered = render_coverage(
            holdings=lambda: [
                SourceCoverage(
                    account_id="halifax-current-account",
                    source="truelayer",
                    count=6,
                    earliest=date(2021, 7, 7),
                    latest=date(2025, 6, 2),
                    inflow_minor=100,
                    outflow_minor=200,
                    with_durable_id=6,
                )
            ],
            account_timelines=lambda: {
                "starling:b2cec056": {"probed": "2016-08-04"}
            },
        )

        page = rendered.decode()
        assert 'value="starling:b2cec056"' in page
        assert page.count('action="/bind"') == 1


class TestAccountFeeders:
    def test_SeveralAccountsOfOneProviderBoundToOne_AreTheFault(self):
        """The invisible mis-config behind the reassembling blob: three
        provider refs of one provider bound to one Space."""
        from obdi.pages.web_coverage import faulty_providers

        found = faulty_providers(
            ["starling:343fa965-8bb7", "starling:b2cec056-b0d8", "starling:bceb25f1-1fad"]
        )

        assert found == {"starling": ["343fa965-8bb7", "b2cec056-b0d8", "bceb25f1-1fad"]}

    def test_OneAccountFromEachOfSeveralProviders_IsOrdinaryAndNotAFault(self):
        from obdi.pages.web_coverage import faulty_providers

        assert faulty_providers(["truelayer:e9f8", "starling:b2cec056"]) == {}
        assert faulty_providers(["truelayer:e9f8"]) == {}
        assert faulty_providers([]) == {}

    def test_ARefWithNoProvider_IsNeverAFault(self):
        from obdi.pages.web_coverage import faulty_providers

        assert faulty_providers(["halifax", "halifax"]) == {}

    def test_ThreeStarlingRefsOnOneSpace_RenderAWarningBesideTheSpaceNamingEachId(self):
        from datetime import date

        from obdi.pages.web_sections import render_coverage
        from obdi.verify.coverage import SourceCoverage

        ids = ["343fa965-8bb7", "b2cec056-b0d8", "bceb25f1-1fad"]
        rendered = render_coverage(
            holdings=lambda: [
                SourceCoverage(
                    account_id="starling-space-bills", source="starling", count=3,
                    earliest=date(2026, 1, 1), latest=date(2026, 9, 1), inflow_minor=0,
                    outflow_minor=0, with_durable_id=3,
                )
            ],
            account_feeders=lambda: {"starling-space-bills": [f"starling:{i}" for i in ids]},
            today=date(2026, 10, 5),
        ).decode()

        assert '<p class="warn">3 <code>starling</code> accounts are bound to this one' in rendered
        assert all(f"<code>{i}</code>" in rendered for i in ids)


class TestBackfillBanner:
    def test_RunningLadder_AnnouncesItself(self):
        """Its silence read as not-started and sent a human off to race
        the window manually, in parallel with the machine."""
        from datetime import UTC, datetime

        from obdi.pages.web import _backfill_running_banner

        banner = _backfill_running_banner(
            lambda: {
                "state": "running",
                "stage": "ladder",
                "connection": "halifax",
                "targets": 4,
                "target": 2,
                "updated_at": "2026-08-02T19:57:30Z",
            },
            now=datetime(2026, 8, 2, 19, 58, 0, tzinfo=UTC),
        )
        assert "halifax" in banner
        assert "account 2 of 4" in banner
        assert "no need to press anything" in banner

    def test_StaleOrDoneStatus_ShowsNothing(self):
        from datetime import UTC, datetime

        from obdi.pages.web import _backfill_running_banner

        assert _backfill_running_banner(lambda: {"state": "done"}) == ""
        stale = _backfill_running_banner(
            lambda: {
                "state": "running",
                "stage": "ladder",
                "connection": "halifax",
                "updated_at": "2026-08-02T18:00:00Z",
            },
            now=datetime(2026, 8, 2, 19, 0, 0, tzinfo=UTC),
        )
        assert stale == ""
        assert _backfill_running_banner(None) == ""


class TestRebuildBanner:
    def test_RunningRebuild_BannersTheWholePage(self):
        from obdi.pages.web import _rebuild_running_banner

        banner = _rebuild_running_banner(
            lambda: {
                "state": "running",
                "started_at": "2026-08-02T15:00:00Z",
                "done": 12,
                "total": 120,
            }
        )
        assert "12" in banner and "120" in banner

        assert (
            _rebuild_running_banner(lambda: {"state": "done", "ok": True}) == ""
        )
        assert _rebuild_running_banner(None) == ""


class TestReviewReportPage:
    def test_Report_RendersOnItsOwnPage(self, tmp_path):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            review_report_text=lambda masked: "662 open flag(s)\n  amount_mismatch: 419",
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            page = httpx.get(
                f"http://127.0.0.1:{httpd.server_port}/review-report"
            ).text
        finally:
            httpd.shutdown()

        assert "662 open flag(s)" in page
        assert "amount_mismatch: 419" in page


class TestApplierLiveness:
    """A queued push that nobody consumes must diagnose itself: the
    applier stamps a heartbeat every poll, and the page compares it with
    the clock instead of leaving "queued 8 minutes" a mystery."""

    def test_FreshHeartbeat_ReadsAsAQuietFact(self):
        from datetime import UTC, datetime

        from obdi.pages.web import _applier_liveness

        line = _applier_liveness(
            "2026-08-02T13:38:00.000Z",
            queued_count=1,
            now=datetime(2026, 8, 2, 13, 38, 30, tzinfo=UTC),
        )

        assert "13:38:00" in line
        assert "warn" not in line

    def test_StaleHeartbeat_WithWorkQueued_WarnsAndNamesTheContainer(self):
        from datetime import UTC, datetime

        from obdi.pages.web import _applier_liveness

        line = _applier_liveness(
            "2026-08-02T13:30:00.000Z",
            queued_count=1,
            now=datetime(2026, 8, 2, 13, 38, 30, tzinfo=UTC),
        )

        assert "warn" in line
        assert "obdi-applier" in line

    def test_NoHeartbeatEver_WithWorkQueued_Warns(self):
        from datetime import UTC, datetime

        from obdi.pages.web import _applier_liveness

        line = _applier_liveness(
            "", queued_count=1, now=datetime(2026, 8, 2, 13, 38, 30, tzinfo=UTC)
        )

        assert "warn" in line
        assert "never" in line

    def test_NoHeartbeat_NothingQueued_SaysNothing(self):
        from datetime import UTC, datetime

        from obdi.pages.web import _applier_liveness

        assert (
            _applier_liveness(
                "", queued_count=0, now=datetime(2026, 8, 2, 13, 38, 30, tzinfo=UTC)
            )
            == ""
        )


class TestDangerZone:
    """Administrative repairs belong on the page, not in a shell - behind
    an explicit confirmation, with the consequences stated where the
    button is."""

    def _server(self, tmp_path, rebuild=None, forget=None):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            rebuild_derived=rebuild,
            forget_actual=forget,
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_DangerZone_RendersWithConfirmCheckboxes_OnlyWhenWired(self, tmp_path):
        httpd, base = self._server(
            tmp_path, rebuild=lambda: "replayed", forget=lambda: 0
        )
        try:
            page = httpx.get(f"{base}/admin").text
        finally:
            httpd.shutdown()

        assert "Repairs" in page
        assert 'action="/rebuild-derived"' in page
        assert 'action="/forget-actual-bindings"' in page
        assert page.count('name="confirm"') == 2

        httpd, base = self._server(tmp_path)
        try:
            bare = httpx.get(f"{base}/admin").text
        finally:
            httpd.shutdown()
        assert "Repairs" not in bare

    def test_Rebuild_WithoutConfirmation_IsRefused(self, tmp_path):
        calls = []
        httpd, base = self._server(
            tmp_path, rebuild=lambda: calls.append(1) or "done"
        )
        try:
            response = httpx.post(f"{base}/rebuild-derived", data={})
        finally:
            httpd.shutdown()

        assert response.status_code == 400
        assert calls == []

    def test_BackgroundRebuild_RunsToDone_AndTheStatusFollows(self, tmp_path):
        """The browser timing out on a long rebuild read as failure while
        the work completed silently. The button now returns at once and
        the status file carries running -> done with the summary."""
        import time

        from obdi.cli import rebuild_status_for, start_background_rebuild
        from obdi.ingest.store import Store as _Store

        db = tmp_path / "s.sqlite3"
        with _Store(db):
            pass

        message = start_background_rebuild(db)

        assert "background" in message
        for _ in range(100):
            status = rebuild_status_for(db)
            if status.get("state") == "done":
                break
            time.sleep(0.05)
        assert status.get("state") == "done"
        assert status.get("ok") is True
        assert "replayed" in str(status.get("summary", ""))

    def test_RunningRebuild_RefusesASecondStart(self, tmp_path, monkeypatch):
        from obdi.cli import start_background_rebuild
        from obdi.ingest import leases
        from obdi.ingest.store import Store as _Store

        monkeypatch.setenv("OBDI_LOCKS_DIR", str(tmp_path / "locks"))
        db = tmp_path / "s.sqlite3"
        with _Store(db):
            pass
        # The live lease is the mutex - a running rebuild holds it.
        leases.acquire(tmp_path / "locks", "rebuild-derived", "obdi-web", 3600)

        message = start_background_rebuild(db)

        assert "already running" in message

    def test_AbortedRebuild_AllowsTheRestartThatRepairsIt(self, tmp_path, monkeypatch):
        import json as _json

        from obdi.cli import start_background_rebuild
        from obdi.ingest.store import Store as _Store

        monkeypatch.setenv("OBDI_LOCKS_DIR", str(tmp_path / "locks"))
        db = tmp_path / "s.sqlite3"
        with _Store(db):
            pass
        # Status stuck at "running" with no live lease = a rebuild that
        # died mid-replay. Restarting is the recovery path; refusing it
        # would wedge the store behind its own abort marker.
        (tmp_path / "rebuild-status.json").write_text(
            _json.dumps(
                {"state": "running", "started_at": "2026-08-03T10:00:00Z"}
            ),
            encoding="utf-8",
        )

        message = start_background_rebuild(db)

        assert "started in the background" in message

    def _line(self, status, at):
        from datetime import UTC, datetime

        from obdi.pages.web import _rebuild_status_line

        return _rebuild_status_line(
            lambda: status, now=datetime(2026, 8, 2, *at, tzinfo=UTC)
        )

    def test_RebuildLine_WhenRunning_SaysSoAndWhenItStarted(self):
        from obdi.pages.web import _rebuild_status_line

        running = _rebuild_status_line(
            lambda: {"state": "running", "started_at": "2026-08-02T15:00:00Z"}
        )
        assert "warn" in running
        assert "15:00:00" in running

    def test_RebuildLine_WhileWorkingThroughAnArtefact_SaysWhichOneAndHowBig(self):
        """A frozen count is only alarming until you know what it is doing.

        Progress moves at artefact boundaries, so a single large file
        holds the numbers still for minutes. Naming the artefact in
        flight and its size turns an apparent stall into a wait with a
        known end.
        """
        line = self._line(
            {
                "state": "running",
                "started_at": "2026-08-02T15:00:00Z",
                "done": 118,
                "total": 137,
                "current_records": 4087,
                "records_done": 24658,
                "records_total": 37101,
                "transactions": 8032,
            },
            (15, 5, 0),
        )

        assert "118" in line and "137" in line
        assert "4,087" in line
        assert "24,658 of 37,101 records" in line
        assert "8,032 transactions" in line

    def test_RebuildLine_PartWayThroughAnArtefact_ShowsPositionWithinIt(self):
        """The number that distinguishes a slow batch from a hung one.

        Shown apart from the banked total on purpose: a batch commits
        once, at its end, so this much is resolved but not yet durable.
        Presenting one combined figure would promise progress that a
        crash could take back.
        """
        line = self._line(
            {
                "state": "running",
                "started_at": "2026-08-02T15:00:00Z",
                "done": 118,
                "total": 137,
                "current_records": 4087,
                "records_in_flight": 1203,
                "records_done": 24658,
                "records_total": 37101,
                "transactions": 8032,
            },
            (15, 5, 0),
        )

        assert "1,203 of 4,087" in line
        assert "not yet committed" in line
        # The banked figure stays its own statement, and excludes the
        # 1,203 still in flight.
        assert "24,658 of 37,101 records" in line

    def test_RebuildLine_RatesProgressByRecordsConsumed_NotTransactionsProduced(self):
        """The two counts are not interchangeable and must not be mixed.

        Records go in; transactions come out, fewer of them wherever
        sources overlap. Dividing produced-by-expected once made the rate
        and the ETA quietly wrong in the optimistic direction - here
        6,000 records in five minutes is 1,200 a minute regardless of the
        5,200 transactions they folded into.
        """
        line = self._line(
            {
                "state": "running",
                "started_at": "2026-08-02T15:00:00Z",
                "done": 60,
                "total": 71,
                "transactions": 5200,
                "records_done": 6000,
                "records_total": 18000,
            },
            (15, 5, 0),
        )

        assert "1,200 records/min" in line
        assert "10 min remaining" in line
        # 5,200 transactions over five minutes would be 1,040 a minute.
        assert "1,040" not in line

    def test_RebuildLine_WhenTheTotalIsNotYetKnown_ReportsWorkWithoutInventingAnEta(
        self,
    ):
        """An honest silence rather than a guess.

        A status file written by an older build carries no record totals.
        Reporting what is known and omitting the ETA is correct; a rate
        derived from a missing denominator would look authoritative and
        be meaningless.
        """
        line = self._line(
            {
                "state": "running",
                "started_at": "2026-08-02T15:00:00Z",
                "done": 2,
                "total": 71,
                "transactions": 10,
            },
            (15, 0, 10),
        )

        assert "2" in line and "71" in line
        assert "10 transactions so far" in line
        assert "remaining" not in line

    def test_RebuildLine_WhenCountsHaveNotMovedLately_SaysHowLongTheyHaveBeenStill(
        self,
    ):
        line = self._line(
            {
                "state": "running",
                "started_at": "2026-08-02T15:00:00Z",
                "done": 65,
                "total": 71,
                "transactions": 12834,
                "updated_at": "2026-08-02T15:20:00Z",
            },
            (15, 26, 0),
        )

        assert "6 min" in line
        # This status carries no in-artefact position, so it came from a
        # build that reports only at boundaries - where six quiet minutes
        # is a large file, not a fault.
        assert "stuck" not in line
        assert "boundaries" in line

    def test_RebuildLine_WhenAPerRecordBuildGoesQuiet_TreatsItAsASymptom(self):
        """The same silence means opposite things.

        A build reporting every record should refresh about once a
        second, so a minute of quiet is evidence something is wrong. One
        reporting only at artefact boundaries goes quiet for the length
        of a large file as a matter of course. Reading both the same way
        would either cry wolf or hide a hang, so the presence of an
        in-artefact position decides which is said.
        """
        line = self._line(
            {
                "state": "running",
                "started_at": "2026-08-02T15:00:00Z",
                "done": 65,
                "total": 71,
                "records_in_flight": 900,
                "current_records": 4087,
                "records_done": 20000,
                "records_total": 37101,
                "updated_at": "2026-08-02T15:20:00Z",
            },
            (15, 26, 0),
        )

        assert "6 min" in line
        assert "stuck" in line

    def test_RebuildLine_WhenFinished_ReportsTheLastRunRatherThanNothing(self):
        from obdi.pages.web import _rebuild_status_line

        done = _rebuild_status_line(
            lambda: {
                "state": "done",
                "ok": True,
                "finished_at": "2026-08-02T15:02:00Z",
                "summary": "replayed 42 artefact(s)",
            }
        )

        assert "last rebuild" in done
        assert "replayed 42" in done

    def test_Rebuild_Confirmed_RunsAndReportsTheSummary(self, tmp_path):
        httpd, base = self._server(
            tmp_path,
            rebuild=lambda: "replayed 42 artefact(s), 999 transaction(s) resolved",
        )
        try:
            response = httpx.post(
                f"{base}/rebuild-derived", data={"confirm": "yes"}
            )
        finally:
            httpd.shutdown()

        assert response.status_code == 200
        assert "999 transaction(s) resolved" in response.text

    def test_ForgetActual_Confirmed_ReportsTheCount(self, tmp_path):
        httpd, base = self._server(tmp_path, forget=lambda: 3)
        try:
            response = httpx.post(
                f"{base}/forget-actual-bindings", data={"confirm": "yes"}
            )
        finally:
            httpd.shutdown()

        assert response.status_code == 200
        assert "3" in response.text
        assert "re-provision" in response.text


class TestActualRoster:
    """The sync plan, readable on the page.

    "0 bound account(s), 2 to provision" was technically true and completely
    opaque - the roster states, per account, whether it imports, gets
    created on the next push, or is skipped for want of a name, and puts
    the remedy (a bind form pre-filled from the display label) in the row.
    """

    def test_Roster_ShowsEachStateWithItsExplanation(self):
        from obdi.pages.web import _actual_rows

        rendered = _actual_rows(
            lambda: [],
            True,
            lambda: [
                {
                    "ref": "halifax-current-account",
                    "label": "halifax-current-account",
                    "state": "syncing",
                    "count": 947,
                },
                {
                    "ref": "halifax-reward-current-account",
                    "label": "halifax-reward-current-account",
                    "state": "provision",
                    "count": 0,
                },
                {
                    "ref": "starling:b2ce",
                    "label": "Personal (starling)",
                    "state": "unnamed",
                    "count": 4690,
                },
            ],
        )

        assert "bound" in rendered
        assert "syncing" not in rendered
        assert "947" in rendered
        assert "creates on next push" in rendered
        assert "no transactions yet" in rendered
        assert "needs a name" in rendered
        # The remedy lives in the row: a bind form posting the qualified ref,
        # with the canonical name suggested from the display label.
        assert 'value="starling:b2ce"' in rendered
        assert 'value="starling-personal"' in rendered

    def test_QueuedPushes_AreShownAsInFlight_WithPickupExpectation(self):
        """Between the button press and the applier's answer, the push must
        be visible - with a statement of when it gets picked up."""
        from obdi.pages.web import _actual_rows

        rendered = _actual_rows(
            lambda: [],
            True,
            None,
            lambda: [
                {
                    "name": "push-20260802T112545430836.json",
                    "queued_at": "2026-08-02T11:25:45",
                }
            ],
        )

        assert "11:25:45" in rendered
        assert "queued" in rendered
        assert "every 20 seconds" in rendered
        # The scheduled route is stated too, so "when will it sync by
        # itself" needs no shell either.
        assert "every six hours" in rendered

    def test_AuditResults_RenderPerAccount_DifferencesWarned(self):
        """The report the audit exists for: a clean account reads muted,
        an account with orphans or divergence is flagged, and the person's
        own rows appear as a count labelled theirs - never listed."""
        from obdi.pages.web import _actual_rows

        rendered = _actual_rows(
            lambda: [
                {
                    "ok": True,
                    "kind": "audit",
                    "finished_at": "2026-08-02T13:00:00Z",
                    "accounts": [
                        {
                            "account_id": "act-1",
                            "name": "halifax-current-account",
                            "missing_account": False,
                            "expected": 947,
                            "present": 947,
                            "missing": 0,
                            "orphaned": 0,
                            "human": 2,
                            "diverged": 0,
                        },
                        {
                            "account_id": "act-2",
                            "name": "halifax-instant-saver",
                            "missing_account": False,
                            "expected": 6,
                            "present": 4,
                            "missing": 2,
                            "orphaned": 3,
                            "human": 0,
                            "diverged": 1,
                        },
                    ],
                }
            ],
            True,
        )

        rendered_with_stray = _actual_rows(
            lambda: [
                {
                    "ok": True,
                    "kind": "audit",
                    "finished_at": "2026-08-02T13:00:00Z",
                    "accounts": [
                        {
                            "account_id": "act-stray",
                            "name": "Mr Roger Howell (halifax)",
                            "unbound_in_actual": True,
                            "rows": 953,
                        }
                    ],
                }
            ],
            True,
        )
        assert "audit: differences" in rendered_with_stray
        assert "953" in rendered_with_stray

        assert "audit: differences" in rendered
        assert "2 transactions entered by hand in Actual are never compared or touched" in rendered
        assert "Exists in Actual but no" in rendered_with_stray
        assert (
            "3 transactions in Actual carry an imported id this account does not expect" in rendered
        )
        assert 'pill-bad">differs</span> halifax-instant-saver' in rendered
        assert "halifax-current-account: agrees" in rendered

    def test_AuditResults_CleanRun_GetsTheOkPill(self):
        from obdi.pages.web import _actual_rows

        rendered = _actual_rows(
            lambda: [
                {
                    "ok": True,
                    "kind": "audit",
                    "finished_at": "2026-08-02T13:00:00Z",
                    "accounts": [
                        {
                            "account_id": "act-1",
                            "name": "halifax-current-account",
                            "missing_account": False,
                            "expected": 947,
                            "present": 947,
                            "missing": 0,
                            "orphaned": 0,
                            "human": 0,
                            "diverged": 0,
                        }
                    ],
                }
            ],
            True,
        )

        assert "audit clean" in rendered

    def test_AuditButton_RendersOnlyWhenWired(self):
        from obdi.pages.web import _actual_rows

        with_button = _actual_rows(lambda: [], True, audit_available=True)
        without = _actual_rows(lambda: [], True, audit_available=False)

        assert 'action="/audit-actual"' in with_button
        assert 'action="/audit-actual"' not in without

    def test_RequestBeingWorkedOn_ShowsInProgress_NotQueued(self):
        """A long audit read as stuck: the request file stays queued until
        the result lands, so "queued" and "the applier picked this up
        seconds ago" looked identical. The marker tells them apart."""
        from obdi.pages.web import _actual_rows

        rendered = _actual_rows(
            lambda: [],
            True,
            None,
            lambda: [
                {
                    "name": "audit-20260802T133145118098.json",
                    "kind": "audit",
                    "queued_at": "2026-08-02T13:31:45",
                    "in_progress_since": "2026-08-02T13:31:56Z",
                }
            ],
        )

        assert "in progress (audit)" in rendered
        assert "picked this up at 13:31 and is working on it" in rendered
        assert "waiting for the process that applies requests to Actual" not in rendered

    def test_HistoryPage_ListsBeyondTheHomepageHandful(self, tmp_path):
        results = [
            {
                "ok": True,
                "added": n,
                "provisioned": 0,
                "finished_at": f"2026-08-02T{n:02}:00:00Z",
            }
            for n in range(12)
        ]
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            actual_history=lambda: list(reversed(results)),
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            page = httpx.get(
                f"http://127.0.0.1:{httpd.server_port}/actual-history"
            ).text
        finally:
            httpd.shutdown()

        assert "12 results" in page
        assert "11 added" in page
        assert "0 added" in page

    def test_QueuedAudit_IsLabelledDistinctlyFromAPush(self):
        from obdi.pages.web import _actual_rows

        rendered = _actual_rows(
            lambda: [],
            True,
            None,
            lambda: [
                {
                    "name": "audit-20260802T130000000000.json",
                    "kind": "audit",
                    "queued_at": "2026-08-02T13:00:00",
                }
            ],
        )

        assert "queued (audit)" in rendered

    def test_Roster_HookFailure_DoesNotTakeDownTheSection(self):
        from obdi.pages.web import _actual_rows

        def broken():
            raise RuntimeError("map unreadable")

        rendered = _actual_rows(lambda: [], True, broken)

        assert "Push to Actual now" in rendered

    def test_SuggestedName_ComesFromTheDisplayLabel(self):
        from obdi.pages.web import _suggest_slug

        assert _suggest_slug("Personal (starling)", "starling:b2ce") == (
            "starling-personal"
        )
        assert _suggest_slug("mortgage (starling space)", "starling:e6a0") == (
            "starling-space-mortgage"
        )
        # No label worth suggesting: leave the input empty rather than
        # suggesting a slugified uuid.
        assert _suggest_slug("", "starling:e6a0") == ""
        # A label that IS the raw ref (no display name known) offers
        # nothing either - an empty box beats "starling-343fa965-8bb7-...".
        ref = "starling:343fa965-8bb7-470a-a4b8-c84843627be2"
        assert _suggest_slug(ref, ref) == ""
        # Spaces follow the house convention: source-space-name.
        assert _suggest_slug("Bills (starling space)", "starling:bceb") == (
            "starling-space-bills"
        )

    def test_ExtendSuggestions_TitleWhenInformative_TypeWhenColliding(self):
        """Two Halifax accounts both display the holder's name - useless
        as names, and detectable as a collision within the connection.
        The reward account's real title slugs through whole."""
        from obdi.pages.web import ExtendableAccount, _extend_suggestions

        accounts = [
            ExtendableAccount(
                connection="halifax",
                provider_ref="e9f8",
                display="Mr Roger Howell (TRANSACTION)",
                earliest=None,
                canonical="truelayer:e9f8",
                unbound=True,
            ),
            ExtendableAccount(
                connection="halifax",
                provider_ref="b532",
                display="Mr Roger Howell (SAVINGS)",
                earliest=None,
                canonical="truelayer:b532",
                unbound=True,
            ),
            ExtendableAccount(
                connection="halifax",
                provider_ref="4095",
                display="Committed Spends-Reward Current Account (TRANSACTION)",
                earliest=None,
                canonical="truelayer:4095",
                unbound=True,
            ),
        ]

        suggestions = _extend_suggestions(accounts)

        assert suggestions["e9f8"] == "halifax-transaction"
        assert suggestions["b532"] == "halifax-savings"
        # The full title fits: 40 was an arbitrary cap that truncated
        # this very name to a dangling dash the validator then refused.
        assert suggestions["4095"] == (
            "halifax-committed-spends-reward-current-account"
        )


class TestBindingFromThePage:
    """Naming an account should not need a shell.

    The bind form appears exactly where the unnamed account is listed, and a
    successful bind moves the label across every layer - the hook's job -
    then confirms plainly; the home page (one tap away) shows the new name.
    """

    def _server(self, tmp_path, extendables, bind_account):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            extendables=extendables,
            bind_account=bind_account,
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_UnboundAccount_GetsABindFormInItsRow(self, tmp_path):
        from obdi.pages.web import ExtendableAccount

        httpd, base = self._server(
            tmp_path,
            lambda: [
                ExtendableAccount(
                    connection="halifax",
                    provider_ref="e9f8",
                    display="CURRENT ACCOUNT (TRANSACTION)",
                    earliest=date(2020, 8, 7),
                    canonical="truelayer:e9f8",
                    unbound=True,
                ),
                ExtendableAccount(
                    connection="halifax",
                    provider_ref="b532",
                    display="Instant Saver",
                    earliest=date(2021, 7, 7),
                    canonical="halifax-saver",
                    unbound=False,
                ),
            ],
            lambda *_: "",
        )
        try:
            page = httpx.get(f"{base}/connections").text
        finally:
            httpd.shutdown()

        # One form, on the unbound row only.
        assert page.count('action="/bind"') == 1
        assert 'name="account" value="e9f8"' in page

    def test_Bind_CallsTheHook_AndShowsTheResult(self, tmp_path):
        calls = []

        def bind(account, canonical):
            calls.append((account, canonical))
            return "bound e9f8... -> halifax-current: 947 stored row(s) moved"

        httpd, base = self._server(tmp_path, lambda: [], bind)
        try:
            page = httpx.post(
                f"{base}/bind",
                data={"account": "e9f8", "canonical": "halifax-current"},
            ).text
        finally:
            httpd.shutdown()

        assert calls == [("e9f8", "halifax-current")]
        assert "947 stored row(s) moved" in page

    def test_Bind_MovesRowsBeforePersistingTheName(self, tmp_path, land_transaction):
        """A fresh bind: rows keyed by the qualified fallback id move to
        the chosen canonical and the map records the binding."""
        import json as _json

        from obdi.cli import _apply_bind
        from obdi.ingest.accounts import AccountMap
        from obdi.ingest.store import Store as _Store

        db = tmp_path / "s.sqlite3"
        with _Store(db) as store:
            # Landed through the door, so the row carries the id the application
            # mints - which a bind RE-MINTS, because an entity id folds in the
            # account. A hand-written id would hide the one thing this is about.
            land_transaction(
                store,
                description="X",
                amount_minor=-100,
                account="starling:uid-1",
                source="starling",
            )
        map_file = tmp_path / "accounts.json"

        moved = _apply_bind(
            db, map_file, AccountMap(), "starling", "uid-1", "starling-bills"
        )

        assert moved == 1
        stored = _json.loads(map_file.read_text(encoding="utf-8"))
        assert stored["bindings"][0]["canonical_id"] == "starling-bills"
        with _Store(db) as store:
            rows = store.connection.execute(
                "SELECT account_id FROM transactions"
            ).fetchall()
        assert [r[0] for r in rows] == ["starling-bills"]

    def test_Bind_OfASecondReferenceToANameAlreadyInUse_JoinsItToThatAccount(
        self, tmp_path, land_transaction, monkeypatch
    ):
        """What the bind box's list offers: a bank re-issued a card's reference, and the new
        reference is bound to the name the card already has. One row sat under each reference;
        afterwards both sit under the one name, and the map holds both references."""
        import json as _json

        from obdi.cli import bind_to_canonical
        from obdi.ingest.store import Store as _Store

        db = tmp_path / "s.sqlite3"
        with _Store(db) as store:
            land_transaction(
                store, description="Before", amount_minor=-100,
                account="truelayer:old-ref", source="truelayer",
            )
            land_transaction(
                store, description="After", amount_minor=-200,
                account="truelayer:new-ref", source="truelayer",
            )
        map_file = tmp_path / "accounts.json"
        monkeypatch.setenv("OBDI_ACCOUNT_MAP", str(map_file))
        bind_to_canonical(db, "truelayer:old-ref", "example-card")

        said = bind_to_canonical(db, "truelayer:new-ref", "example-card")

        assert "1 stored row moved" in said
        with _Store(db) as store:
            rows = store.connection.execute(
                "SELECT account_id FROM transactions ORDER BY account_id"
            ).fetchall()
        assert [r[0] for r in rows] == ["example-card", "example-card"]
        stored = _json.loads(map_file.read_text(encoding="utf-8"))
        assert sorted(
            (b["provider_account_id"], b["canonical_id"]) for b in stored["bindings"]
        ) == [("new-ref", "example-card"), ("old-ref", "example-card")]

    def test_Bind_AfterEarlierHalfAppliedBind_RescuesTheStrandedRows(
        self, tmp_path, land_transaction
    ):
        """The failure the lock left behind: the map says "starling-bills"
        but the rows still sit under the qualified ref. Re-pressing Bind
        (same name or a new one) must move the stranded rows, not no-op
        because the map already resolves."""
        from obdi.cli import _apply_bind
        from obdi.ingest.accounts import AccountBinding, AccountMap
        from obdi.ingest.store import Store as _Store

        db = tmp_path / "s.sqlite3"
        with _Store(db) as store:
            land_transaction(
                store,
                description="X",
                amount_minor=-100,
                account="starling:uid-1",
                source="starling",
            )
        map_file = tmp_path / "accounts.json"
        half_applied = AccountMap(
            [
                AccountBinding(
                    canonical_id="starling-bills",
                    source="starling",
                    provider_account_id="uid-1",
                )
            ]
        )

        moved = _apply_bind(
            db, map_file, half_applied, "starling", "uid-1", "starling-bills"
        )

        assert moved == 1
        with _Store(db) as store:
            rows = store.connection.execute(
                "SELECT account_id FROM transactions"
            ).fetchall()
        assert [r[0] for r in rows] == ["starling-bills"]

    def test_Bind_OntoADuplicatedTarget_ExplainsTheCureInsteadOfARawConstraint(
        self, tmp_path, land_transaction
    ):
        """Seen live: binding a ref whose rows also exist under the target
        (two label eras) tripped the uniqueness constraint and showed raw
        SQL to a phone. The constraint is right; the message must carry
        the cure - and the map must stay untouched."""
        import pytest

        from obdi.cli import _apply_bind
        from obdi.ingest.accounts import AccountMap
        from obdi.ingest.store import Store as _Store

        db = tmp_path / "s.sqlite3"
        with _Store(db) as store:
            # The same payment under two account names - the two label eras
            # whose collision is the subject. Landed through the door, so the
            # ids are the ones a bind would actually have to reconcile.
            for account in ("starling:uid-1", "starling-space-bills"):
                land_transaction(
                    store,
                    description="X",
                    amount_minor=-100,
                    account=account,
                    source="starling",
                    source_id="feed-1",
                )
        map_file = tmp_path / "accounts.json"

        with pytest.raises(ValueError, match="Rebuild from raw"):
            _apply_bind(
                db,
                map_file,
                AccountMap(),
                "starling",
                "uid-1",
                "starling-space-bills",
            )

        assert not map_file.exists()

    def test_SourceQualifiedRef_BindsUnderItsOwnSource(self):
        """The holdings and roster forms post "starling:uid"; the extend rows
        post bare TrueLayer refs. Both routes must land in the right column
        of the account map."""
        from obdi.cli import _split_bind_ref

        assert _split_bind_ref("starling:abc-def") == ("starling", "abc-def")
        assert _split_bind_ref("e9f8") == ("truelayer", "e9f8")

    def test_Bind_RejectionsFromTheHook_AreShownNotSwallowed(self, tmp_path):
        def bind(account, canonical):
            raise ValueError("canonical name must be 2-64 characters")

        httpd, base = self._server(tmp_path, lambda: [], bind)
        try:
            response = httpx.post(
                f"{base}/bind",
                data={"account": "e9f8", "canonical": "Not A Slug!"},
            )
        finally:
            httpd.shutdown()

        assert response.status_code == 400
        assert "2-64 characters" in response.text


class TestAccountLevelShape:
    """The merged layer, summarised like an artefact payload.

    A dozen overlapping raw artefacts answer "what arrived"; this answers
    "what does the store believe" - one table per account.
    """

    def _server(self, tmp_path, account_shape):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            account_shape=account_shape,
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_AccountPage_RendersTheMergedShapeWithItsSources(self, tmp_path):
        def shape(ref):
            assert ref == "halifax-current"
            return {
                "ref": ref,
                "count": 2,
                "sources": ["halifax-csv", "truelayer"],
                "summary": {
                    "kind": "json",
                    "items": 2,
                    "bytes": 321,
                    "fields": [
                        {
                            "path": "source",
                            "present": 2,
                            "types": ["string"],
                            "distinct": 2,
                            "min": "halifax-csv",
                            "max": "truelayer",
                            "values": [
                                {"value": "halifax-csv", "count": 1},
                                {"value": "truelayer", "count": 1},
                            ],
                        }
                    ],
                    "sign_by": [],
                    "presence_links": [],
                    "by_month": [{"month": "2026-07", "count": 2}],
                },
            }

        httpd, base = self._server(tmp_path, shape)
        try:
            page = httpx.get(f"{base}/account?ref=halifax-current").text
        finally:
            httpd.shutdown()

        assert "merged layer" in page
        assert "<code>halifax-csv</code>, <code>truelayer</code>" in page
        assert (
            "2 distinct: <code>halifax-csv</code> x1, <code>truelayer</code> x1" in page
        )
        assert "Items per month" in page

    def test_AccountPage_WhenNothingHeld_SaysSo(self, tmp_path):
        httpd, base = self._server(tmp_path, lambda ref: None)
        try:
            response = httpx.get(f"{base}/account?ref=unknown")
        finally:
            httpd.shutdown()

        assert response.status_code == 404
        assert "No merged transactions" in response.text


class TestNamesLeadAndDormancySpeaks:
    """The providers told us every name from the first pull; pages use them.

    Ids demote to small print, and an account whose latest transaction is
    over a year old is set apart under a "Quiet accounts" heading - the
    date range matters most exactly when it is old.
    """

    def _server(self, tmp_path, holdings, display_labels):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            holdings=holdings,
            account_names=lambda: accounts_shown(display_labels(), []),
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_Holdings_ShowNamesWithIdsDemoted_AndQuietAccountsSaySo(self, tmp_path):
        from datetime import UTC, datetime, timedelta

        from obdi.verify.coverage import SourceCoverage

        today = datetime.now(UTC).date()
        rows = [
            SourceCoverage(
                account_id="starling:343fa965-8bb7",
                source="starling",
                count=202,
                earliest=today - timedelta(days=2000),
                latest=today - timedelta(days=1400),
                inflow_minor=0,
                outflow_minor=0,
                with_durable_id=202,
            ),
            SourceCoverage(
                account_id="starling:b2cec056-b0d8",
                source="starling",
                count=4690,
                earliest=today - timedelta(days=2000),
                latest=today,
                inflow_minor=0,
                outflow_minor=0,
                with_durable_id=4690,
            ),
        ]
        labels = {
            "starling:343fa965-8bb7": "Holiday Fund (starling space)",
            "starling:b2cec056-b0d8": "Main (starling)",
        }

        httpd, base = self._server(tmp_path, lambda: rows, lambda: labels)
        try:
            page = httpx.get(f"{base}/coverage").text
        finally:
            httpd.shutdown()

        assert "Holiday Fund (starling space)" in page
        assert "Main (starling)" in page
        # The id survives as small print, still the link target's query key.
        assert "starling:343fa965-8bb7" in page
        # The account untouched for years is set apart under its own heading, after the live one.
        assert page.count("Quiet accounts") == 1
        assert page.rindex("Main (starling)") < page.index("Quiet accounts")
        assert page.index("Quiet accounts") < page.rindex("Holiday Fund (starling space)")


class TestUploadingAFileFromThePage:
    """Preview commits nothing; confirm lands through the CLI's machinery.

    A wrong file inspected costs nothing - the parse happens in memory,
    the bytes wait in a stash, and only the confirm click stores anything.
    """

    def _server(self, tmp_path, preview_upload, confirm_upload, labels=None):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            preview_upload=preview_upload,
            confirm_upload=confirm_upload,
            account_names=lambda: accounts_shown(labels or {}, []),
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_Upload_ShowsAPreview_AndStoresNothingUntilConfirmed(self, tmp_path):
        previews = []
        confirms = []

        def preview(payload, filename, account):
            previews.append((payload, filename, account))
            return {
                "parser": "StarlingCsvParser",
                "date_format": "%d/%m/%Y",
                "rows": 42,
                "sample": [
                    {"date": "2026-07-01", "amount": "-12.34", "description": "COFFEE"}
                ],
                "date_ambiguous": False,
                "earliest": "2026-01-01",
                "latest": "2026-07-01",
                "agreement_preview": [
                    "halifax-current: halifax-csv vs truelayer-booked agree",
                    {
                        "sources": "starling vs starling-csv",
                        "window": "2026-02-01 .. 2026-07-31",
                        "verdict": "agree once sibling attribution is counted",
                        "warn": False,
                        "figures": "381 vs 411 transactions; net £1980.11 vs £2480.11",
                        "sides": [
                            {
                                "heading": "starling-csv: 411 rows in the window",
                                "buckets": [
                                    {"label": "324 matched with starling", "items": []},
                                    {
                                        "label": (
                                            "87 matched to rows starling filed "
                                            "under sibling accounts"
                                        ),
                                        "items": ["starling-space-bills: 87"],
                                    },
                                ],
                            }
                        ],
                    },
                ],
            }

        httpd, base = self._server(
            tmp_path,
            preview,
            lambda *a: confirms.append(a) or "done",
            labels={"halifax-current": "Current (halifax)"},
        )
        try:
            index = httpx.get(f"{base}/import").text
            page = httpx.post(
                f"{base}/upload",
                data={"account": "halifax-current"},
                files={"statement": ("statement.csv", b"Date,Amount\n", "text/csv")},
            ).text
        finally:
            httpd.shutdown()

        # The destination is chosen FIRST, on the import page's form.
        assert "Current (halifax)" in index
        assert previews == [(b"Date,Amount\n", "statement.csv", "halifax-current")]
        assert confirms == []  # nothing landed from a preview
        assert "StarlingCsvParser" in page
        assert "42 transactions" in page
        # The sample is masked until "Show values" is pressed (test_import_masking.py): it keeps
        # the row's date and the shape of its amount and description.
        assert "COFFEE" not in page
        assert "-99.99" in page
        assert "XXXXXX" in page
        # The preview shows the pre-import cross-source comparison, and a
        # single confirm button carries the already-chosen account. String
        # entries render as paragraphs; outline dicts render as a heading
        # with each kind of fact in its own nested list - one prose line
        # carrying all of them proved unreadable in live use.
        assert "halifax-csv vs truelayer-booked agree" in page
        assert "agree once sibling attribution is counted" in page
        assert "<strong>starling-csv: 411 rows in the window</strong>" in page
        assert "<li>324 matched with starling</li>" in page
        assert "<li>87 matched to rows starling filed under sibling accounts" in page
        assert "<li>starling-space-bills: 87</li>" in page
        assert 'name="account" value="halifax-current"' in page
        assert 'name="token"' in page

    def test_Upload_WithoutADestination_IsRefusedBeforeParsing(self, tmp_path):
        previews = []
        httpd, base = self._server(
            tmp_path,
            lambda *a: previews.append(a) or {},
            lambda *a: "done",
        )
        try:
            response = httpx.post(
                f"{base}/upload",
                files={"statement": ("statement.csv", b"Date,Amount\n", "text/csv")},
            )
        finally:
            httpd.shutdown()

        assert response.status_code == 400
        assert "destination" in response.text.lower()
        assert previews == []

    def test_Confirm_LandsThePreviewedBytesAgainstTheChosenAccount(self, tmp_path):
        confirms = []

        def confirm(payload, filename, account):
            confirms.append((payload, filename, account))
            return {
                "summary": "statement.csv -> halifax-current: 42 parsed",
                "agreements": [
                    {
                        "sources": "halifax vs halifax-csv",
                        "window": "2026-01-01 .. 2026-01-31",
                        "verdict": "DISAGREE",
                        "warn": True,
                        "figures": "3 vs 4 transactions; net £1.00 vs £2.00",
                        "sides": [
                            {
                                "heading": "halifax-csv: 4 rows in the window",
                                "buckets": [
                                    {"label": "3 matched with halifax", "items": []},
                                    {
                                        "label": (
                                            "1 in halifax-csv ONLY - no counterpart "
                                            "in halifax, its sibling accounts, or "
                                            "the pairing table"
                                        ),
                                        "items": ["2026-01-02 -£1.00 'COFFEE'"],
                                    },
                                ],
                            }
                        ],
                    }
                ],
            }

        httpd, base = self._server(
            tmp_path,
            lambda payload, filename, account: {
                "parser": "QifParser",
                "date_format": "",
                "rows": 1,
                "sample": [],
                "date_ambiguous": False,
                "earliest": None,
                "latest": None,
            },
            confirm,
        )
        try:
            with httpx.Client() as client:
                preview_page = client.post(
                    f"{base}/upload",
                    data={"account": "halifax-current"},
                    files={"statement": ("mine.qif", b"!Type:Bank\n", "text/plain")},
                ).text
                token = preview_page.split('name="token" value="')[1].split('"')[0]
                result = client.post(
                    f"{base}/upload-confirm",
                    data={"token": token, "account": "halifax-current"},
                ).text
        finally:
            httpd.shutdown()

        assert confirms == [(b"!Type:Bank\n", "mine.qif", "halifax-current")]
        assert "42 parsed" in result
        # The post-import comparison renders structured, same as the preview.
        assert "DISAGREE" in result
        assert "<li>1 in halifax-csv ONLY" in result
        assert "COFFEE" in result
        # A chunk session imports many files into ONE account: the result
        # page offers the next upload with the destination pre-filled,
        # still routing through the same preview.
        assert "Import another into halifax-current" in result
        assert 'name="account" value="halifax-current"' in result
        assert 'type="file" name="statement"' in result

    def test_Upload_UnrecognisedFile_IsRefusedWithTheParserVerdict(self, tmp_path):
        def preview(payload, filename, account):
            raise ValueError("No parser recognised this file's header row.")

        httpd, base = self._server(tmp_path, preview, lambda *a: "")
        try:
            response = httpx.post(
                f"{base}/upload",
                data={"account": "halifax-current"},
                files={"statement": ("junk.bin", b"\x00\x01", "application/octet-stream")},
            )
        finally:
            httpd.shutdown()

        assert response.status_code == 400
        assert "No parser recognised" in response.text


class TestReconnectPinsTheBankPicker:
    def test_Reconnect_CarriesThePinnedProvider_InTheAuthLink(self, tmp_path):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            pinned_providers=lambda name: "ob-halifax" if name == "halifax" else None,
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{httpd.server_port}"
            reconnect = httpx.get(f"{base}/connect?name=halifax", follow_redirects=False)
            fresh = httpx.get(f"{base}/connect?name=newbank", follow_redirects=False)
        finally:
            httpd.shutdown()

        # The reconnect shows ONLY the bank this connection already uses;
        # a brand-new name still gets the full picker.
        assert "providers=ob-halifax" in reconnect.headers["location"]
        assert "uk-ob-all" in fresh.headers["location"].replace("+", " ")


class TestBrowsingTheAttemptLedger:
    """Every ask made of a provider, on a page: the quota ledger readable.

    The probing workflow is press, read, decide - and the deciding needs
    "what has already been asked in the last day, and what got refused with
    which code?" answered without a shell.
    """

    def _server(self, tmp_path, attempts_index):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            attempts_index=attempts_index,
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_Ledger_ShowsAttemptsWithOutcomeAndDayCounts(self, tmp_path):
        httpd, base = self._server(
            tmp_path,
            lambda: {
                "rows": [
                    {
                        "attempted_at": "2026-08-02T01:10:00+00:00",
                        "source": "truelayer-booked",
                        "connection_id": "halifax",
                        "account_ref": "halifax-current",
                        "asked": "since=2022-08-03 until=2024-08-03",
                        "request_meta": '{"trigger": "web-extend"}',
                        "outcome": "refused",
                        "http_status": 403,
                        "error_code": "sca_exceeded",
                        "detail": "Transaction fetch failed (HTTP 403): sca_exceeded",
                    },
                    {
                        "attempted_at": "2026-08-02T00:00:00+00:00",
                        "source": "truelayer-booked",
                        "connection_id": "halifax",
                        "account_ref": "halifax-current",
                        "asked": "from=2026-05-04&to=2026-08-02",
                        "request_meta": '{"trigger": "scheduled"}',
                        "outcome": "landed",
                        "http_status": 200,
                        "error_code": "",
                        "detail": "",
                    },
                ],
                "last_day": [
                    {"connection_id": "halifax", "account_ref": "halifax-current", "count": 5}
                ],
            },
        )
        try:
            page = httpx.get(f"{base}/attempts").text
        finally:
            httpd.shutdown()

        assert "sca_exceeded" in page
        assert "refused" in page and "landed" in page
        # The recorded detail is one fold away on refused rows - the page is
        # where a 429's body excerpt gets read, not the database.
        assert "provider detail" in page
        assert "Transaction fetch failed (HTTP 403)" in page
        assert "web-extend" in page and "scheduled" in page
        # The quota view: per-account calls over the last 24 hours.
        assert "halifax-current" in page and ">5<" in page
        # The known under-count is stated, not hidden.
        assert "under-count" in page

    def test_Ledger_WhenNothingRecorded_SaysSoPlainly(self, tmp_path):
        httpd, base = self._server(tmp_path, lambda: {"rows": [], "last_day": []})
        try:
            page = httpx.get(f"{base}/attempts").text
        finally:
            httpd.shutdown()

        assert "No attempts are recorded yet" in page


class TestBrowsingRawArtefactsFromThePage:
    """The store's evidence, browsable where the person already is.

    A listing of what was landed, then per artefact: the static circumstances
    (origin, range asked, trigger, attended declaration) beside the computed
    shape (fields, presence, min and max) - and the payload itself rendered
    pretty at DISPLAY time, never modified at rest.
    """

    def _server(self, tmp_path, artefact_index, artefact_detail):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            artefact_index=artefact_index,
            artefact_detail=artefact_detail,
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_Detail_RendersTalliesSignAgreementPresenceAndMonths(self, tmp_path):
        def detail(_id, with_payload=False):
            return {
                "id": 7,
                "source": "truelayer-booked",
                "account_ref": "halifax-current",
                "fetched_at": "2026-08-02T01:00:00+00:00",
                "origin": "https://api/transactions",
                "request_meta": {"trigger": "web-extend"},
                "summary": {
                    "kind": "json",
                    "items": 3,
                    "bytes": 999,
                    "fields": [
                        {
                            "path": "transaction_type",
                            "present": 3,
                            "types": ["string"],
                            "distinct": 2,
                            "min": "CREDIT",
                            "max": "DEBIT",
                            "values": [
                                {"value": "DEBIT", "count": 2},
                                {"value": "CREDIT", "count": 1},
                            ],
                        },
                        {
                            "path": "ref",
                            "present": 3,
                            "types": ["string"],
                            "distinct": 3,
                            "min": None,
                            "max": None,
                            "length": {"min": 20, "max": 20},
                            "prefix": "txn-",
                            "format": "hex",
                        },
                    ],
                    "sign_by": [
                        {
                            "field": "transaction_type",
                            "value": "DEBIT",
                            "positive": 0,
                            "negative": 2,
                            "zero": 0,
                        }
                    ],
                    "presence_links": [
                        {
                            "field": "provider_reference",
                            "by": "transaction_category",
                            "value": "TRANSFER",
                            "present": 0,
                            "total": 6,
                            "overall_present": 10,
                        }
                    ],
                    "by_month": [
                        {"month": "2026-05", "count": 2},
                        {"month": "2026-07", "count": 1},
                    ],
                },
            }

        httpd, base = self._server(tmp_path, lambda: [], detail)
        try:
            page = httpx.get(f"{base}/artefact?id=7").text
        finally:
            httpd.shutdown()

        # Categories are tallied in full - they describe the record.
        assert "2 distinct: DEBIT x2, CREDIT x1" in page
        # A field nobody has classified keeps its SHAPE and loses its
        # values - fail-closed, so a field a provider adds tomorrow cannot
        # render itself in full because nobody thought about it. The
        # common prefix goes too: over a single-account payload a common
        # prefix IS the identifier.
        assert "may have started sending something new" in page
        assert "length 20-20" in page
        assert "prefix txn-" not in page
        # Cross-field evidence sections.
        assert "Amount sign by category" in page
        assert "Presence patterns" in page
        assert "0 of 6 items where" in page
        assert "Items per month" in page
        assert "2026-05" in page and "2026-07" in page

    def test_Listing_ShowsEachArtefactWithItsCircumstances(self, tmp_path):
        httpd, base = self._server(
            tmp_path,
            lambda: [
                {
                    "id": 7,
                    "source": "truelayer-booked",
                    "account_ref": "halifax-current",
                    "fetched_at": "2026-08-01T22:30:00+00:00",
                    "bytes": 412530,
                    "origin": "https://api/transactions?from=2024-08-02&to=2026-08-01",
                    "trigger": "post-auth-backfill",
                }
            ],
            lambda _id, with_payload=False: None,
        )
        try:
            page = httpx.get(f"{base}/artefacts").text
        finally:
            httpd.shutdown()

        assert "truelayer-booked" in page
        assert "post-auth-backfill" in page
        assert "from=2024-08-02" in page
        assert 'href="/artefact?id=7"' in page

    def test_Detail_ShowsStaticAndComputedMetadata(self, tmp_path):
        detail = {
            "id": 7,
            "source": "truelayer-booked",
            "account_ref": "halifax-current",
            "fetched_at": "2026-08-01T22:30:00+00:00",
            "origin": "https://api/transactions?from=2024-08-02",
            "request_meta": {"trigger": "web-extend", "attended_from": "100.96.178.101"},
            "summary": {
                "kind": "json",
                "items": 660,
                "bytes": 412530,
                "fields": [
                    {
                        "path": "timestamp",
                        "present": 660,
                        "types": ["string"],
                        "min": "2024-08-02T00:00:00Z",
                        "max": "2026-08-01T00:00:00Z",
                    }
                ],
            },
        }
        httpd, base = self._server(tmp_path, lambda: [], lambda _id, with_payload=False: detail)
        try:
            page = httpx.get(f"{base}/artefact", params={"id": "7"}).text
        finally:
            httpd.shutdown()

        assert "web-extend" in page
        assert "100.96.178.101" in page
        assert "660" in page
        assert "2024-08-02T00:00:00Z" in page
        assert 'href="/artefact?id=7&view=payload"' not in page
        assert '<form method="post" action="/artefact">' in page

    def test_Detail_WhenTheSameBytesArrivedUnderSeveralNames_ShowsEveryName(
        self, tmp_path
    ):
        """One document uploaded from a folder and again by the file
        picker is one artefact under two names, and both are evidence
        about it - the folder often says which account it belongs to."""
        detail = {
            "id": 7,
            "source": "statement",
            "account_ref": "santander-credit",
            "fetched_at": "2026-07-11T09:00:00+00:00",
            "origin": "2026.07.11 - Santander CC.pdf",
            "origins": [
                "2026.07.11 - Santander CC.pdf",
                "Bank statements/Santander/2026.07.11 - Santander CC.pdf",
            ],
            "request_meta": {},
            "summary": {"kind": "pdf", "bytes": 1200},
        }
        httpd, base = self._server(tmp_path, lambda: [], lambda _id, with_payload=False: detail)
        try:
            page = httpx.get(f"{base}/artefact", params={"id": "7"}).text
        finally:
            httpd.shutdown()

        assert "Also seen as" in page
        assert "Bank statements/Santander/2026.07.11 - Santander CC.pdf" in page

    def test_Detail_WhenTheOnlyNameIsTheOneOnTheRow_SaysNothingFurther(self, tmp_path):
        """No "also seen as" heading over a repeat of the name already
        shown: a section that always appears stops meaning anything."""
        detail = {
            "id": 7,
            "source": "statement",
            "account_ref": "santander-credit",
            "fetched_at": "2026-07-11T09:00:00+00:00",
            "origin": "2026.07.11 - Santander CC.pdf",
            "origins": ["2026.07.11 - Santander CC.pdf"],
            "request_meta": {},
            "summary": {"kind": "pdf", "bytes": 1200},
        }
        httpd, base = self._server(tmp_path, lambda: [], lambda _id, with_payload=False: detail)
        try:
            page = httpx.get(f"{base}/artefact", params={"id": "7"}).text
        finally:
            httpd.shutdown()

        assert "Also seen as" not in page

    def test_PayloadView_WhenPostedFor_RendersPrettyEscapedAndUnkept(self, tmp_path):
        detail = {
            "id": 7,
            "source": "truelayer-booked",
            "payload_pretty": '{\n  "note": "<script>alert(1)</script>"\n}',
        }
        httpd, base = self._server(tmp_path, lambda: [], lambda _id, with_payload=False: detail)
        try:
            response = httpx.post(f"{base}/artefact", data={"id": "7"})
        finally:
            httpd.shutdown()

        page = response.text
        assert "&lt;script&gt;" in page, "payload content must never execute in the page"
        assert "<script>alert" not in page
        assert response.headers["Cache-Control"] == "no-store"

    def test_Detail_UnknownId_IsANotFoundWithTheWayHome(self, tmp_path):
        httpd, base = self._server(tmp_path, lambda: [], lambda _id, with_payload=False: None)
        try:
            response = httpx.get(f"{base}/artefact", params={"id": "999"})
        finally:
            httpd.shutdown()

        assert response.status_code == 404
        assert "Back to overview" in response.text


class TestAuthorisationFailureIsEvidence:
    def test_RefusedAuthorisation_NamesTheConnection_AndReadsTheCode(self):
        """The provider sends a code, not a diagnosis - the page says what
        the code means as a CLASS without asserting which cause applied."""
        from obdi.pages.web import _auth_failure_body

        body = _auth_failure_body("hsbc", "provider_error", "")

        assert "hsbc" in body
        assert "provider_error" in body
        assert "aggregator" in body
        assert "no description" in body
        assert "No connection was created" in body
        assert "/attempts" in body

    def test_UnknownCode_StillSaysWhatHappened_WithoutInventingAReading(self):
        from obdi.pages.web import _auth_failure_body

        body = _auth_failure_body("", "wat_is_this", "the bank exploded")

        assert "wat_is_this" in body
        assert "the bank exploded" in body
        assert "No connection was created" in body

    def test_PeekingAtAState_DoesNotConsumeIt_SoARetryStillWorks(self):
        """A refused journey must stay attributable without spending the
        state - the person may retry the same link."""
        from obdi.pages.web import AuthorisationSession

        session = AuthorisationSession()
        state = session.begin("hsbc")

        assert session.peek(state) == "hsbc"
        assert session.peek(state) == "hsbc"
        assert session.claim(state) == "hsbc"

    def test_PeekingAtAnUnknownState_IsEmptyRatherThanAnError(self):
        from obdi.pages.web import AuthorisationSession

        assert AuthorisationSession().peek("not-a-state") == ""


class TestFetchTimelineControls:
    """The two axes have two knobs: `days` picks which asks appear,
    `span` picks how far back the chart reaches. They were once one
    control, and every row filter narrower than the fixed clamp drew
    the identical horizontal axis."""

    @staticmethod
    def _attempt() -> dict[str, object]:
        """A year-wide ask, made recently enough to survive the row filter.

        Relative to now rather than a literal date, and that is a fix rather than a
        preference. Written with the day's date in it, this fixture passed for a
        week and then failed one morning in a build of a commit that had passed
        hours earlier on identical content: the attempt had aged past the seven-day
        row filter these tests use, so the row dropped out, the chart drew nothing,
        and the annotation under test went with it.

        What these tests need is a fixed RELATIONSHIP - an ask far wider than the
        chart's span, made inside the row filter - and none of them care which day
        it happened on. A literal date encodes that relationship as a coincidence
        with an expiry date on it.
        """
        attempted = datetime.now(UTC) - timedelta(days=1)
        asked_from = (attempted - timedelta(days=365)).date().isoformat()
        asked_to = attempted.date().isoformat()
        return {
            "attempted_at": attempted.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "asked": f"from={asked_from}&to={asked_to}",
            "source": "truelayer-booked",
            "outcome": "landed",
            "request_meta": "{}",
        }

    def _server(self, tmp_path):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            recent_attempts=lambda: [self._attempt()],
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_SpanFit_UnclipsTheYearWideAsk(self, tmp_path):
        httpd, base = self._server(tmp_path)
        try:
            clamped = httpx.get(f"{base}/fetch-timeline?days=7")
            fitted = httpx.get(f"{base}/fetch-timeline?days=7&span=fit")
        finally:
            httpd.shutdown()

        assert "window extends left of chart" in clamped.text
        assert "window extends left of chart" not in fitted.text

    def test_SpanChoice_SurvivesTheRangeFormAndPanLinks(self, tmp_path):
        # Picking a span then changing the row filter must not silently
        # snap the axis back to the default: the form's span select stays on it,
        # so submitting a new range sends it again, and the pan links carry it.
        httpd, base = self._server(tmp_path)
        try:
            page = httpx.get(f"{base}/fetch-timeline?days=7&span=fit")
        finally:
            httpd.shutdown()

        assert '<option value="fit" selected>' in page.text
        assert "days=7&span=fit&until=" in page.text

    def test_AnUnparseableSpan_FallsBackAndIsNotReflected(self, tmp_path):
        httpd, base = self._server(tmp_path)
        try:
            page = httpx.get(f"{base}/fetch-timeline?days=7&span=bananas")
        finally:
            httpd.shutdown()

        assert page.status_code == 200
        assert "bananas" not in page.text


class TestHealthzAndRenderTiming:
    """The healthcheck must ride a liveness endpoint, not the heaviest
    page in the app - a 40s index against a 10s probe timeout kept a
    container 'unhealthy' for its entire 3-day life. And a slow index
    must publish its own per-hook cost breakdown, because three refuted
    theories proved nobody can guess where 40 seconds lives."""

    def _server(self, tmp_path, **hooks):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            **hooks,
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_Healthz_AnswersFast_WithNoHeavyHooks(self, tmp_path):
        calls = []

        def slow_holdings():
            calls.append(1)
            return []

        httpd, base = self._server(tmp_path, holdings=slow_holdings)
        try:
            response = httpx.get(f"{base}/healthz", timeout=5)
        finally:
            httpd.shutdown()

        assert response.status_code == 200
        assert response.text == "ok"
        assert calls == [], "healthz must not invoke page hooks"

    def test_Healthz_WhenTheStoreIsReadable_IsHealthy(self, tmp_path):
        from obdi.ingest.store import Store
        from obdi.read.store_health import store_fault

        path = tmp_path / "store.sqlite3"
        with Store(path):
            pass
        httpd, base = self._server(tmp_path, store_fault=lambda: store_fault(path))
        try:
            response = httpx.get(f"{base}/healthz", timeout=5)
        finally:
            httpd.shutdown()

        assert (response.status_code, response.text) == (200, "ok")

    def test_Healthz_WhenTheStoreCannotBeRead_IsUnhealthyAndSaysWhy(self, tmp_path):
        from obdi.read.store_health import store_fault

        path = tmp_path / "store.sqlite3"
        path.write_bytes(b"not a database, and long enough to be read as a bad header" * 40)
        httpd, base = self._server(tmp_path, store_fault=lambda: store_fault(path))
        try:
            response = httpx.get(f"{base}/healthz", timeout=5)
        finally:
            httpd.shutdown()

        assert response.status_code == 503
        assert response.text == "the store cannot be read (DatabaseError)"

    def test_ASlowIndexRender_PublishesItsPerHookCosts(
        self, tmp_path, monkeypatch, capsys
    ):
        import time as _time

        monkeypatch.setenv("OBDI_WEB_SLOW_RENDER_SECS", "0.01")

        def slow_holdings():
            _time.sleep(0.05)
            return []

        httpd, base = self._server(tmp_path, holdings=slow_holdings)
        try:
            assert httpx.get(f"{base}/coverage", timeout=10).status_code == 200
        finally:
            httpd.shutdown()

        out = capsys.readouterr().out
        assert "web timing: /coverage rendered in" in out
        assert "holdings" in out

    def test_AFastIndexRender_StaysQuiet(self, tmp_path, capsys):
        httpd, base = self._server(tmp_path)
        try:
            assert httpx.get(f"{base}/", timeout=10).status_code == 200
        finally:
            httpd.shutdown()

        assert "web timing:" not in capsys.readouterr().out

    def test_AnySlowRoute_NamesItselfInTheLog(self, tmp_path, monkeypatch, capsys):
        # Route-level, not just the index: the net that catches the NEXT
        # page that quietly crosses the line.
        monkeypatch.setenv("OBDI_WEB_SLOW_RENDER_SECS", "0.0")
        httpd, base = self._server(tmp_path)
        try:
            assert httpx.get(f"{base}/attempts", timeout=10).status_code == 404 or True
            httpx.get(f"{base}/connect", timeout=10)
        finally:
            httpd.shutdown()

        out = capsys.readouterr().out
        # Fields rather than prose, and stamped with the build. Which code
        # was slow is the first question asked of a timing line, and the
        # answer used to live only in a page footer.
        assert "web.slow" in out
        assert "method=GET" in out
        assert "route=" in out
        assert "obdi " in out, "the running build stamps every line"


class TestAccountPickerOptions:
    """Two accounts can share a provider display name (Starling labels a
    main account's uid AND its defaultCategory identically) - and a
    picker showing identical text for different destinations is a wrong
    import waiting to happen. Colliding labels get their canonical ref
    appended so every option says which destination it actually is."""

    def test_CollidingLabels_ShowTheirRefs(self):
        from obdi.pages.web import account_options

        html_out = account_options(
            {
                "starling-personal": "Personal (starling)",
                "starling:0abc4567deadbeef": "Personal (starling)",
                "halifax-current": "Current Account (halifax)",
            }
        )

        assert "Personal (starling) [starling-personal]" in html_out
        # The provider-qualified ref is UNBOUND - importing there creates
        # a separate account, and the option must say so rather than
        # standing as an innocent-looking twin.
        assert (
            "Personal (starling) [starling:0abc4567deadbeef]"
            " (unbound - imports here land in a separate account)"
        ) in html_out
        # A unique label stays clean - the ref is noise when nothing collides.
        assert "Current Account (halifax) [" not in html_out
        assert "Current Account (halifax)" in html_out

    def test_OptionValues_CarryTheRef_NotTheLabel(self):
        from obdi.pages.web import account_options

        html_out = account_options({"starling-personal": "Personal (starling)"})
        assert 'value="starling-personal"' in html_out


class TestTheStandingAgreementReport:
    """The import-page verdicts, browsable ANY time. Built for the
    bulk-import-then-review workflow: import every statement without
    reading the transient results, then open one page that says where the
    sources disagree, which months a file missed while another source has
    data, and whether any dates transposed."""

    def _server(self, tmp_path, agreement_report):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            agreement_report=agreement_report,
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_Agreements_RenderPerAccount_WithAlarmsLeading(self, tmp_path):
        report = {
            "accounts": [
                {
                    "account": "starling-personal",
                    "entries": [
                        {
                            "sources": "starling vs starling-csv",
                            "window": "2019-01-20 .. 2026-08-08",
                            "verdict": "DISAGREE",
                            "warn": True,
                            "figures": "4705 vs 759 transactions; net £1555.51 vs -£1320.27",
                            "sides": [
                                {
                                    "heading": "starling: 4705 rows in the window",
                                    "buckets": [
                                        {"label": "661 matched with starling-csv", "items": []},
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ],
            "missing": [
                "starling-personal / starling-csv: 2023-04 missing - "
                "starling, truelayer has data for it"
            ],
            "transposed": [],
        }

        httpd, base = self._server(tmp_path, lambda: report)
        try:
            page = httpx.get(f"{base}/agreements").text
        finally:
            httpd.shutdown()

        assert "Do my sources match?" in page
        assert "<h2>starling-personal</h2>" in page
        assert "<li>661 matched with starling-csv</li>" in page
        assert "Missing - another source has data" in page
        assert "2023-04 missing" in page

    def test_Agreements_WithNothingToCompare_SaysSoQuietly(self, tmp_path):
        httpd, base = self._server(
            tmp_path,
            lambda: {"accounts": [], "missing": [], "transposed": []},
        )
        try:
            page = httpx.get(f"{base}/agreements").text
        finally:
            httpd.shutdown()

        assert "nothing to compare" in page


class TestRefilingFromThePage:
    """The mis-tapped destination remedy: the artefact page names the fix,
    the POST requires confirmation, and the result says what moved where
    and what to run next."""

    def _server(self, tmp_path, refile_artefact):
        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            refile_artefact=refile_artefact,
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_Refile_Confirmed_MovesAndSaysWhatToRunNext(self, tmp_path):
        calls = []

        def refile(artefact_id, account):
            calls.append((artefact_id, account))
            return "starling-space-money"

        httpd, base = self._server(tmp_path, refile)
        try:
            page = httpx.post(
                f"{base}/refile-artefact",
                data={
                    "id": "42",
                    "account": "",
                    "account_other": "starling-personal",
                    "confirm": "yes",
                },
            ).text
        finally:
            httpd.shutdown()

        assert calls == [(42, "starling-personal")]
        assert "starling-space-money" in page
        assert "starling-personal" in page
        assert "Rebuild from raw" in page

    def test_Refile_WithoutConfirmation_IsRefused(self, tmp_path):
        calls = []
        httpd, base = self._server(
            tmp_path, lambda *a: calls.append(a) or "x"
        )
        try:
            response = httpx.post(
                f"{base}/refile-artefact",
                data={"id": "42", "account": "starling-personal"},
            )
        finally:
            httpd.shutdown()

        assert response.status_code == 400
        assert calls == []


class TestTheWrongDestinationGuard:
    """Prevention half of the Money misfile: when the preview's own
    reconciliation says most of the file's rows match rows another witness
    filed under a DIFFERENT account, the confirm requires an explicit
    override - enforced server-side via the stash, because a checkbox the
    browser merely requires is decoration on a phone at 22:51."""

    def _server(self, tmp_path, confirms):
        def preview(payload, filename, account):
            return {
                "parser": "StarlingCsvParser",
                "date_format": "%d/%m/%Y",
                "rows": 3,
                "sample": [],
                "date_ambiguous": False,
                "earliest": "2020-01-01",
                "latest": "2020-12-31",
                "agreement_preview": [],
                "destination_doubt": {
                    "message": (
                        "3 of 3 of this file's rows match rows starling filed "
                        "under OTHER accounts: starling-personal (3). Is "
                        "starling-personal the intended destination?"
                    )
                },
            }

        config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c.json"),
            preview_upload=preview,
            confirm_upload=lambda payload, filename, account: (
                confirms.append(account) or "landed"
            ),
        )
        handler = type(
            "H", (ConnectionHandler,), {"config": config, "session": AuthorisationSession()}
        )
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def test_ADoubtedDestination_RefusesConfirmWithoutTheOverride(self, tmp_path):
        confirms: list[str] = []
        httpd, base = self._server(tmp_path, confirms)
        try:
            with httpx.Client() as client:
                page = client.post(
                    f"{base}/upload",
                    data={"account": "starling-space-money"},
                    files={"statement": ("chunk.csv", b"a,b\n", "text/csv")},
                ).text
                assert "Wrong destination?" in page
                assert 'name="override"' in page
                token = page.split('name="token" value="')[1].split('"')[0]

                refused = client.post(
                    f"{base}/upload-confirm",
                    data={"token": token, "account": "starling-space-money"},
                )
                assert refused.status_code == 409
                assert confirms == []

                # The refusal hands back a fresh token: the upload survives.
                fresh = refused.text.split('name="token" value="')[1].split('"')[0]
                landed = client.post(
                    f"{base}/upload-confirm",
                    data={
                        "token": fresh,
                        "account": "starling-space-money",
                        "override": "yes",
                    },
                )
        finally:
            httpd.shutdown()

        assert landed.status_code == 200
        assert confirms == ["starling-space-money"]

    def test_AnUndoubtedUpload_ConfirmsWithoutCeremony(self, tmp_path):
        confirms: list[str] = []
        httpd, base = self._server(tmp_path, confirms)
        # Re-wire preview to raise no doubt.
        httpd.RequestHandlerClass.config = WebConfig(
            client_id="client-1",
            client_secret="tlcs_live_abcdefghij1234567890",
            redirect_uri="https://obdi.example.com/callback",
            connection_store=ConnectionStore(tmp_path / "c2.json"),
            preview_upload=lambda payload, filename, account: {
                "parser": "StarlingCsvParser",
                "date_format": "%d/%m/%Y",
                "rows": 1,
                "sample": [],
                "date_ambiguous": False,
                "earliest": None,
                "latest": None,
                "agreement_preview": [],
                "destination_doubt": None,
            },
            confirm_upload=lambda payload, filename, account: (
                confirms.append(account) or "landed"
            ),
        )
        try:
            with httpx.Client() as client:
                page = client.post(
                    f"{base}/upload",
                    data={"account": "starling-personal"},
                    files={"statement": ("chunk.csv", b"a,b\n", "text/csv")},
                ).text
                assert "Wrong destination?" not in page
                token = page.split('name="token" value="')[1].split('"')[0]
                landed = client.post(
                    f"{base}/upload-confirm",
                    data={"token": token, "account": "starling-personal"},
                )
        finally:
            httpd.shutdown()

        assert landed.status_code == 200
        assert confirms == ["starling-personal"]


class TestTheSharedAccountPicker:
    """One chooser wherever an account is chosen: the refile form shipped
    as a bare text input, and typing a canonical name by hand to CORRECT
    a mis-pick is exactly where a second typo compounds the first."""

    def test_Picker_RendersDropdownPlusFreeTextEscapeHatch(self):
        from obdi.pages.web import account_picker

        markup = account_picker(
            {"starling-personal": "Personal (starling)"},
            other_placeholder="or type the correct canonical",
        )

        assert '<select name="account"' in markup
        assert "Personal (starling)" in markup
        assert 'name="account_other"' in markup
        assert "or type the correct canonical" in markup


class TestTheRecoveredSpacesPage:
    """Spaces that existed once, shown before anything is declared.

    The command could already do this, and deliberately would not have been
    enough. Declaring writes accounts into a store of real financial history,
    and the recovery's first live run offered the current account as a deleted
    Space - so the decision belongs on a page that shows the evidence, not
    behind a flag typed into a shell.
    """

    def _space(self, **overrides) -> dict:
        space: dict = {
            "ref": "starling-space-rent-20336886",
            "name": "Rent",
            "first_seen": "2019-02-04",
            "last_seen": "2022-02-10",
            "transfers": 522,
            "also_known_as": [],
            "declared": False,
            "state": "not declared",
            "unfinished": True,
        }
        space.update(overrides)
        return space

    def _finished(self) -> dict:
        return self._space(
            declared=True,
            state="declared and bound; its own feed has not been asked for yet",
            unfinished=False,
        )

    def test_SpacesPage_WhenSpacesFound_ShowsEachWithTheEvidenceBehindIt(self):
        # A count on its own is a claim. The transfer count and the span are
        # what let somebody judge whether to accept it: twenty transfers over
        # four years and a single transfer are the same SHAPE of evidence at
        # very different confidences.
        markup = _spaces_html([self._space()])

        assert "Rent" in markup
        assert "starling-space-rent-20336886" in markup
        assert "2019-02-04" in markup
        assert "2022-02-10" in markup
        assert "522" in markup

    def test_SpacesPage_Always_SaysWhatTheMethodCannotSee(self):
        # Two of the four archived Spaces on the live account never moved
        # money and are permanently invisible here. A page reporting "2 found"
        # without saying so implies a completeness it does not have.
        assert RECOVERY_BOUND in _spaces_html([self._space()])
        assert RECOVERY_BOUND in _spaces_html([])

    def test_SpacesPage_WhenDatesShown_MarksThemInferred(self):
        # These bound the Space's life rather than dating it, and no statement
        # will ever corroborate them - the reason date_basis exists at all.
        markup = _spaces_html([self._space()])

        assert "inferred" in markup.lower()

    def test_SpacesPage_WhenNothingFound_SaysSoAndOffersNoAction(self):
        markup = _spaces_html([])

        assert "no historical Spaces" in markup
        assert "<form" not in markup

    def test_SpacesPage_WhenEverythingIsDeclaredAndBound_OffersNoAction(self):
        # Split by the behaviour seam rather than showing a button that would
        # do nothing: a control that is present but inert is worse than absent,
        # because pressing it teaches the reader the wrong thing.
        markup = _spaces_html([self._finished()])

        assert "<form" not in markup
        assert "declared and bound" in markup

    def test_SpacesPage_WhenSomeAreUnfinished_ActionSaysHowManyItWillFinish(self):
        markup = _spaces_html([self._space(), self._finished()])

        assert "<form" in markup
        assert "Declare and bind 1 Space<" in markup

    def test_SpacesPage_WhenSpaceWasRenamed_ShowsWhatItUsedToBeCalled(self):
        markup = _spaces_html([self._space(also_known_as=["Rent 2021"])])

        assert "Rent 2021" in markup
        assert "previously" in markup

    def test_SpacesPage_WhenNameCarriesMarkup_IsEscaped(self):
        # The name comes from the bank, so it is somebody else's input on a
        # page rendered in the browser holding the session.
        markup = _spaces_html([self._space(name="<script>x</script>")])

        assert "<script>x</script>" not in markup
        assert "&lt;script&gt;" in markup
