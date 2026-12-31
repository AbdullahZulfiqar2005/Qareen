import datetime as dt

import pytest

from qareen_core.sessions import correlate_incident, reconstruct_sessions


def test_reconstruct_sessions_clusters_by_inactivity_gap(store):
    t0 = dt.datetime(2026, 11, 1, 9, 0, tzinfo=dt.timezone.utc)
    # Session 1 (09:00 -> 09:08)
    store.ingest(
        {
            "event_type": "file",
            "source_event_id": "s1-1",
            "app": "nvim",
            "content": "Edited store.py",
            "occurred_at": t0.isoformat(),
        }
    )
    store.ingest(
        {
            "event_type": "command",
            "source_event_id": "s1-2",
            "app": "zsh",
            "content": "pytest -q",
            "occurred_at": (t0 + dt.timedelta(minutes=8)).isoformat(),
        }
    )
    # 45-minute gap -> Session 2 (09:53 -> 09:58)
    store.ingest(
        {
            "event_type": "error",
            "source_event_id": "s2-1",
            "app": "nginx.service",
            "content": "502 Bad Gateway",
            "occurred_at": (t0 + dt.timedelta(minutes=53)).isoformat(),
        }
    )
    store.ingest(
        {
            "event_type": "command",
            "source_event_id": "s2-2",
            "app": "zsh",
            "content": "systemctl reload nginx",
            "occurred_at": (t0 + dt.timedelta(minutes=58)).isoformat(),
        }
    )

    result = reconstruct_sessions(store, gap_minutes=15)
    assert len(result["sessions"]) == 2
    # Most recent session first
    latest = result["sessions"][0]
    assert latest["has_errors"] is True
    assert latest["error_count"] == 1
    assert latest["event_count"] == 2
    assert latest["duration_minutes"] == 5.0

    older = result["sessions"][1]
    assert older["has_errors"] is False
    assert older["event_count"] == 2
    assert older["duration_minutes"] == 8.0


def test_incident_correlation_and_outcome_verification(store):
    t0 = dt.datetime(2026, 11, 1, 12, 0, tzinfo=dt.timezone.utc)
    c_before = store.ingest(
        {
            "event_type": "command",
            "source_event_id": "inc-1",
            "app": "zsh",
            "content": "python migrate.py",
            "occurred_at": (t0 - dt.timedelta(minutes=5)).isoformat(),
        }
    )["id"]
    err_id = store.ingest(
        {
            "event_type": "error",
            "source_event_id": "inc-2",
            "app": "qareen",
            "content": "database is locked",
            "occurred_at": t0.isoformat(),
        }
    )["id"]
    c_after = store.ingest(
        {
            "event_type": "command",
            "source_event_id": "inc-3",
            "app": "zsh",
            "content": "sqlite3 PRAGMA busy_timeout=10000",
            "occurred_at": (t0 + dt.timedelta(minutes=4)).isoformat(),
        }
    )["id"]

    # Record verified outcome (redacts secrets automatically)
    outcome = store.record_outcome(
        err_id, "resolved", "Increased busy_timeout; api_key=secret123456"
    )
    assert outcome["status"] == "resolved"
    assert "secret123456" not in outcome["resolution_note"]

    trace = correlate_incident(store, err_id, window_minutes=15)
    assert trace["incident"]["id"] == err_id
    assert [e["id"] for e in trace["preceding_events"]] == [c_before]
    assert [e["id"] for e in trace["following_events"]] == [c_after]
    assert len(trace["verified_outcomes"]) == 1
    assert trace["verified_outcomes"][0]["status"] == "resolved"

    # Deleting the error event cascades to outcomes
    store.delete([err_id])
    assert store.list_outcomes()["outcomes"] == []


def test_invalid_outcome_status_rejected(store):
    eid = store.ingest({"event_type": "error", "source_event_id": "e1", "content": "boom"})["id"]
    with pytest.raises(ValueError, match="Outcome status"):
        store.record_outcome(eid, "magic", "fixed")
