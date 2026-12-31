"""Temporal work-session reconstruction and cross-source incident correlation."""

import datetime as dt
import hashlib
from collections import Counter


def _parse_utc(ts):
    return dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))


def reconstruct_sessions(store, gap_minutes=15, limit=20, max_events=500):
    """Cluster recent events into chronological work sessions by inactivity gap."""
    gap_minutes = max(1, min(int(gap_minutes), 240))
    limit = max(1, min(int(limit), 100))
    max_events = max(1, min(int(max_events), 2000))

    with store.lock:
        rows = store.db.execute(
            "SELECT * FROM events ORDER BY timestamp DESC, id DESC LIMIT ?", (max_events,)
        ).fetchall()
    events = [store.public_event(r) for r in reversed(rows)]
    if not events:
        return {"sessions": [], "gap_minutes": gap_minutes}

    gap = dt.timedelta(minutes=gap_minutes)
    raw_groups = []
    current = [events[0]]
    prev_ts = _parse_utc(events[0]["timestamp"])
    for ev in events[1:]:
        ts = _parse_utc(ev["timestamp"])
        if ts - prev_ts > gap:
            raw_groups.append(current)
            current = [ev]
        else:
            current.append(ev)
        prev_ts = ts
    raw_groups.append(current)

    sessions = []
    for group in reversed(raw_groups):
        if len(sessions) >= limit:
            break
        start_ts = _parse_utc(group[0]["timestamp"])
        end_ts = _parse_utc(group[-1]["timestamp"])
        duration = round(max(0.0, (end_ts - start_ts).total_seconds() / 60.0), 1)
        src_counts = Counter(e["event_type"] for e in group)
        app_counts = Counter(e["app"] for e in group if e.get("app"))
        error_count = src_counts.get("error", 0)
        top_sources = [s for s, _ in src_counts.most_common(3)]
        top_apps = [a for a, _ in app_counts.most_common(3)]
        sid = hashlib.sha256(
            f"{group[0]['id']}:{group[-1]['id']}:{len(group)}".encode()
        ).hexdigest()[:12]
        title = " + ".join(top_sources) + (f" ({', '.join(top_apps)})" if top_apps else "")
        sessions.append(
            {
                "session_id": sid,
                "title": title,
                "start": group[0]["timestamp"],
                "end": group[-1]["timestamp"],
                "duration_minutes": duration,
                "event_count": len(group),
                "error_count": error_count,
                "has_errors": error_count > 0,
                "sources": dict(src_counts),
                "top_apps": top_apps,
                "events": group,
            }
        )
    return {"sessions": sessions, "gap_minutes": gap_minutes}


def correlate_incident(store, event_id, window_minutes=20):
    """Build a causal timeline around an error event plus any verified outcomes."""
    window_minutes = max(1, min(int(window_minutes), 180))
    target = store.get_event(int(event_id))
    if not target:
        raise ValueError("Event not found")
    ts = _parse_utc(target["timestamp"])
    lo = (ts - dt.timedelta(minutes=window_minutes)).strftime("%Y-%m-%d %H:%M:%S")
    hi = (ts + dt.timedelta(minutes=window_minutes)).strftime("%Y-%m-%d %H:%M:%S")
    with store.lock:
        rows = store.db.execute(
            "SELECT * FROM events WHERE timestamp>=? AND timestamp<=? ORDER BY timestamp ASC, id ASC LIMIT 60",
            (lo, hi),
        ).fetchall()
    nearby = [store.public_event(r) for r in rows if r["id"] != target["id"]]
    before = [e for e in nearby if _parse_utc(e["timestamp"]) <= ts]
    after = [e for e in nearby if _parse_utc(e["timestamp"]) > ts]
    outcomes = store.list_outcomes(event_id=target["id"])["outcomes"]
    return {
        "incident": target,
        "window_minutes": window_minutes,
        "preceding_events": before[-15:],
        "following_events": after[:15],
        "verified_outcomes": outcomes,
    }
