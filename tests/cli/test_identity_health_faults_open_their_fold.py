"""The Identity health page, through the application's own wiring, opens the fold a fault is in.

The page folds each report closed (`tests/pages/test_identity_health_scale.py`).
A fault found by a report must not wait behind a closed fold, so the wiring hands the page each
report's own count of faults beside its text.

Scenarios, each decided before the first run:

  1  A store where two payments share one identity: the first report counts 1 fault, and the
     page serves its fold open, named "... - 1 to look at".
  2  A store with one ordinary payment: every report that counts faults counts 0, and no fold
     is open.
"""

from __future__ import annotations

import httpx

from obdi.ingest.store import Store
from obdi.pages.web import Report
from page_dom import elements, parse
from section_harness import config, environment, serve_config
from test_alert_wiring import _duplicate_identities, _row

COUNTS = "Each source's count against the transactions held"


def page_over(db, tmp_path, monkeypatch) -> tuple[object, object, str]:
    environment(monkeypatch, tmp_path)
    wired = config(db)
    base, stop = serve_config(wired)
    try:
        body = httpx.get(f"{base}/identity-health", timeout=60).text
    finally:
        stop()
    assert wired.identity_health_text is not None
    assert wired.movement_completeness_text is not None
    return wired.identity_health_text(), wired.movement_completeness_text(), body


class TestTheWiringCountsFaults:
    def test_Page_WhenTwoPaymentsShareAnIdentity_OpensTheCountsFoldAndSaysOneToLookAt(
        self, tmp_path, monkeypatch, land_transaction
    ):
        db = tmp_path / "store.sqlite3"
        with Store(db) as store:
            _duplicate_identities(store, land_transaction, "halifax-current")

        identity, _, body = page_over(db, tmp_path, monkeypatch)
        folds = list(elements(parse(body), "details"))

        assert isinstance(identity, Report) and identity.faults == 1
        assert "open" in folds[0].attrs
        assert next(elements(folds[0], "summary")).text() == f"{COUNTS} - 1 to look at"

    def test_Page_WhenNothingIsWrong_CountsNoFaultAndOpensNoFold(
        self, tmp_path, monkeypatch, land_transaction
    ):
        db = tmp_path / "store.sqlite3"
        with Store(db) as store:
            _row(store, land_transaction, "halifax-current")

        identity, movement, body = page_over(db, tmp_path, monkeypatch)

        assert isinstance(identity, Report) and identity.faults == 0
        assert isinstance(movement, Report) and movement.faults == 0
        assert not any("open" in fold.attrs for fold in elements(parse(body), "details"))
