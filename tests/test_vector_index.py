import pytest

from qareen_core.retrieval import Embeddings, enrich_once, search
from qareen_core.vector_index import cache_for


def test_vector_cache_hits_and_invalidates_on_delete(store):
    model = Embeddings(demo=True)
    e1 = store.ingest(
        {"event_type": "command", "source_event_id": "v1", "content": "sqlite WAL mode checkpoint"}
    )["id"]
    e2 = store.ingest(
        {"event_type": "command", "source_event_id": "v2", "content": "docker compose build worker"}
    )["id"]
    enrich_once(store, model)

    vc = cache_for(store)
    r1 = search(store, model, "sqlite WAL checkpoint", k=5)
    assert r1["results"][0]["id"] == e1
    assert vc.misses == 1 and vc.hits == 0

    r2 = search(store, model, "docker compose worker", k=5)
    assert r2["results"][0]["id"] == e2
    assert vc.hits == 1

    # Deleting an event must immediately invalidate the cache so it never resurrects.
    store.delete([e1])
    r3 = search(store, model, "sqlite WAL checkpoint", k=5)
    assert all(ev["id"] != e1 for ev in r3["results"])
    assert vc.misses == 2


def test_mmr_diversity_reduces_near_duplicates(store):
    model = Embeddings(demo=True)
    # 5 near-identical error events + 1 distinct resolution command on the same topic
    for i in range(5):
        store.ingest(
            {
                "event_type": "error",
                "source_event_id": f"dup-{i}",
                "content": f"sqlite3 OperationalError database is locked during batch write #{i}",
            }
        )
    fix_id = store.ingest(
        {
            "event_type": "command",
            "source_event_id": "fix-1",
            "content": "sqlite3 PRAGMA busy_timeout=10000 fixed database locked error in WAL mode",
        }
    )["id"]
    enrich_once(store, model)

    # Without MMR, top-3 may be dominated by near-identical errors.
    # With MMR diversity=0.45, the distinct command is promoted into top-3.
    diverse = search(store, model, "sqlite3 database locked", k=3, diversity=0.45)
    ids = [e["id"] for e in diverse["results"]]
    assert fix_id in ids
    assert diverse["coverage"]["diversity"] == 0.45


def test_invalid_diversity_rejected(store):
    model = Embeddings(demo=True)
    with pytest.raises(ValueError, match="Diversity"):
        search(store, model, "sqlite", diversity=1.5)
