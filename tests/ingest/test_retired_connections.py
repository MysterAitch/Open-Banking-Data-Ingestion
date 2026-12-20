"""A connection the owner has retired is kept, and is no longer asked or chased.

A bank that merged into another left its old connection behind: its consent lapsed on
2026-10-31, the owner could not renew it because the brand no longer authorises, and for
seven weeks every scheduled cycle reported "1 of 8 connections did not pull" and Today asked
for a renewal that could not be given.
The absence of a renewal was deliberate and nothing could say so.

A retired connection keeps its name, its record, and everything fetched under it.
It has no consent clock, as the bank's own feed has none, so every reader of the clock falls
silent without knowing about retirement.

KNOWN ANSWERS, decided before the first run:

    retired, with consent long lapsed
        not expired, no days remaining, no expiry day, nothing needing attention
    retired, then saved and loaded
        still retired, with its day and note, and its tokens untouched
    the connections in use, of one retired and one not
        the one that is not
    retired, then brought back
        the consent clock reads as it did before
    retired, then authorised again under the same name
        in use: a fresh authorisation is the owner asking the bank again
    retiring a name that is not held
        refused, naming it
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from obdi.ingest.connections import Connection, ConnectionStore, build_connection

GRANTED = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
TOKENS = {"access_token": "access-1", "refresh_token": "refresh-1", "expires_in": 3600}


def granted(name: str) -> Connection:
    return build_connection(
        connection_id=name, provider="uk-ob-" + name, token_response=TOKENS, now=GRANTED
    )


@pytest.fixture
def store(tmp_path) -> ConnectionStore:
    held = ConnectionStore(tmp_path / "connections.json")
    held.put(granted("oldbank"))
    held.put(granted("newbank"))
    return held


class TestARetiredConnectionHasNoConsentClock:
    def test_Consent_WhenTheConnectionIsRetiredAndLongLapsed_IsNotReportedExpired(self, store):
        store.retire("oldbank", on=date(2026, 12, 20), note="replaced by newbank")

        retired = store.load()["oldbank"]

        assert retired.consent_expired(now=NOW) is False
        assert retired.consent_days_remaining(now=NOW) is None
        assert retired.consent_expires_on() is None
        assert retired.consent_needs_attention(now=NOW) is False

    def test_Consent_WhenTheConnectionIsNotRetired_IsStillReportedExpired(self, store):
        store.retire("oldbank", on=date(2026, 12, 20), note="replaced by newbank")

        kept = store.load()["newbank"]

        assert kept.consent_expired(now=NOW) is True
        assert kept.consent_days_remaining(now=NOW) == (GRANTED + timedelta(days=90) - NOW).days


class TestRetiringKeepsTheRecord:
    def test_Retire_WhenSavedAndLoaded_KeepsItsDayNoteAndTokens(self, store):
        store.retire("oldbank", on=date(2026, 12, 20), note="replaced by newbank")

        retired = ConnectionStore(store.path).load()["oldbank"]

        assert (retired.retired, retired.retired_on, retired.retired_note) == (
            True,
            "2026-12-20",
            "replaced by newbank",
        )
        assert retired.refresh_token == "refresh-1"

    def test_InUse_WhenOneOfTwoIsRetired_IsTheOther(self, store):
        store.retire("oldbank", on=date(2026, 12, 20), note="")

        assert sorted(store.in_use()) == ["newbank"]
        assert sorted(store.load()) == ["newbank", "oldbank"]

    def test_Retire_WhenTheNameIsNotHeld_IsRefusedNamingIt(self, store):
        with pytest.raises(KeyError, match="nobank"):
            store.retire("nobank", on=date(2026, 12, 20), note="")

    def test_Store_WhenAFileWrittenBeforeRetirementExistedIsLoaded_NothingIsRetired(
        self, tmp_path
    ):
        path = tmp_path / "connections.json"
        path.write_text(
            '{"oldbank": {"connection_id": "oldbank", "provider": "p", "refresh_token": "r"}}',
            encoding="utf-8",
        )

        assert sorted(ConnectionStore(path).in_use()) == ["oldbank"]


class TestBringingBack:
    def test_BringBack_WhenRetired_TheConsentClockReadsAsItDid(self, store):
        before = store.load()["oldbank"]
        store.retire("oldbank", on=date(2026, 12, 20), note="replaced by newbank")

        store.bring_back("oldbank")

        assert store.load()["oldbank"] == before
        assert store.load()["oldbank"].consent_expired(now=NOW) is True

    def test_BringBack_WhenTheNameIsNotHeld_IsRefusedNamingIt(self, store):
        with pytest.raises(KeyError, match="nobank"):
            store.bring_back("nobank")

    def test_Authorising_WhenTheNameWasRetired_PutsItBackInUse(self, store):
        store.retire("oldbank", on=date(2026, 12, 20), note="replaced by newbank")

        store.put(granted("oldbank"))

        assert sorted(store.in_use()) == ["newbank", "oldbank"]
