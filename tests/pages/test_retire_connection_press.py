"""Retiring a bank and bringing it back, pressed on a running instance.

KNOWN ANSWERS, decided before the first run:

    Retire oldbank, with a note
        the browser lands back on Connections; oldbank is in the retired fold with the note;
        the page no longer asks for its renewal
    Bring back oldbank
        the page asks for its renewal again
    Retire a name that is not held, or no name at all
        refused with a 400 and the way back to Connections; nothing is changed
    The same presses without a session's worth of state
        each is a POST: a GET of either address changes nothing
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from obdi.ingest.connections import Connection
from test_section_pages import serve  # noqa: F401

LAPSED = Connection(
    connection_id="oldbank",
    provider="p",
    refresh_token="r",
    consent_expires_at=datetime(2026, 10, 31, 12, 0, tzinfo=UTC).isoformat(),
)


@pytest.fixture
def base(serve):  # noqa: F811
    return serve((LAPSED,))


def connections_page(base: str) -> str:
    return httpx.get(f"{base}/connections", timeout=20).text


def test_Retire_WhenPressedWithANote_LandsOnConnectionsWithTheBankFoldedAndNothingAsked(base):
    assert "Renew the consent for oldbank" in connections_page(base)

    response = httpx.post(
        f"{base}/retire-connection",
        data={"name": "oldbank", "note": "merged into newbank"},
        timeout=20,
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert response.url.path == "/connections"
    assert "1 retired connection" in response.text
    assert "merged into newbank" in response.text
    assert "Renew the consent for oldbank" not in response.text


def test_BringBack_WhenPressed_TheRenewalIsAskedForAgain(base):
    httpx.post(f"{base}/retire-connection", data={"name": "oldbank"}, timeout=20)

    response = httpx.post(
        f"{base}/bring-back-connection",
        data={"name": "oldbank"},
        timeout=20,
        follow_redirects=True,
    )

    assert response.url.path == "/connections"
    assert "Renew the consent for oldbank" in response.text
    assert "retired connection" not in response.text


@pytest.mark.parametrize("route", ["/retire-connection", "/bring-back-connection"])
@pytest.mark.parametrize("data", [{"name": "nobank"}, {}], ids=["unknown", "no-name"])
def test_Press_WhenTheNameIsNotHeldOrMissing_IsRefusedWithTheWayBack(base, route, data):
    response = httpx.post(f"{base}{route}", data=data, timeout=20)

    assert response.status_code == 400
    assert 'href="/connections"' in response.text
    assert "retired connection" not in connections_page(base)


@pytest.mark.parametrize("route", ["/retire-connection", "/bring-back-connection"])
def test_Press_WhenFetchedAsAGet_ChangesNothing(base, route):
    httpx.get(f"{base}{route}?name=oldbank", timeout=20)

    assert "Renew the consent for oldbank" in connections_page(base)
    assert "retired connection" not in connections_page(base)
