"""Version-checked in-memory chunk vector cache and MMR diversity re-ranking.

SQLite remains the single source of truth. This cache only accelerates repeated
cosine scans over recent chunks and automatically invalidates whenever SQLite's
`PRAGMA data_version` or chunk table watermark changes (including writes from
other processes such as the Go collector daemon).
"""

import heapq
import re
import threading
import weakref

from .store import unpack_embedding

try:
    import numpy as _np
except ImportError:  # pragma: no cover - optional dependency
    _np = None


class VectorCache:
    """Bounded, thread-safe chunk vector cache synchronized to SQLite state."""

    def __init__(self, max_events=5000):
        self.max_events = max_events
        self._lock = threading.RLock()
        self._version = None
        self._fingerprint = None
        self._event_ids = []
        self._vectors = []
        self._matrix = None
        self._event_vec = {}
        self.hits = 0
        self.misses = 0

    def invalidate(self):
        with self._lock:
            self._fingerprint = None
            self._event_ids = []
            self._vectors = []
            self._matrix = None
            self._event_vec = {}

    def _compute_fingerprint(self, store, model_version):
        with store.lock:
            data_ver = store.db.execute("PRAGMA data_version").fetchone()[0]
            stats = store.db.execute(
                "SELECT count(*), coalesce(max(event_id), 0), coalesce(sum(event_id), 0) "
                "FROM event_chunks WHERE version=?",
                (model_version,),
            ).fetchone()
            return (data_ver, stats[0], stats[1], stats[2])

    def _ensure_loaded(self, store, model_version):
        fp = self._compute_fingerprint(store, model_version)
        if self._version == model_version and self._fingerprint == fp:
            self.hits += 1
            return
        self.misses += 1
        with store.lock:
            rows = store.db.execute(
                "SELECT c.event_id, c.embedding FROM event_chunks c "
                "WHERE c.version=? AND c.event_id IN ("
                "  SELECT id FROM events ORDER BY id DESC LIMIT ?"
                ") ORDER BY c.event_id DESC, c.chunk_index ASC",
                (model_version, self.max_events),
            ).fetchall()
        event_ids = []
        vectors = []
        event_vec = {}
        for eid, blob in rows:
            vec = unpack_embedding(blob)
            if not vec:
                continue
            event_ids.append(eid)
            vectors.append(vec)
            if eid not in event_vec:
                event_vec[eid] = vec
        self._version = model_version
        self._fingerprint = fp
        self._event_ids = event_ids
        self._vectors = vectors
        self._event_vec = event_vec
        if _np is not None and vectors:
            self._matrix = _np.asarray(vectors, dtype=_np.float32)
        else:
            self._matrix = None

    def score(self, store, model_version, qvec, allowed_ids=None, threshold=0.15, top_k=200):
        """Return list of (event_id, max_chunk_cosine) sorted descending."""
        with self._lock:
            self._ensure_loaded(store, model_version)
            if not self._vectors:
                return []
            best = {}
            if self._matrix is not None and self._matrix.shape[1] == len(qvec):
                q = _np.asarray(qvec, dtype=_np.float32)
                dots = self._matrix @ q
                for idx, s in enumerate(dots.tolist()):
                    if s < threshold:
                        continue
                    eid = self._event_ids[idx]
                    if allowed_ids is not None and eid not in allowed_ids:
                        continue
                    if s > best.get(eid, -1.0):
                        best[eid] = s
            else:
                qlen = len(qvec)
                for eid, vec in zip(self._event_ids, self._vectors):
                    if allowed_ids is not None and eid not in allowed_ids:
                        continue
                    if len(vec) != qlen:
                        continue
                    s = sum(a * b for a, b in zip(vec, qvec))
                    if s >= threshold and s > best.get(eid, -1.0):
                        best[eid] = s
            return heapq.nlargest(top_k, best.items(), key=lambda x: x[1])

    def vector_for(self, event_id):
        with self._lock:
            return self._event_vec.get(event_id)

    def stats(self):
        with self._lock:
            return {
                "cached_chunks": len(self._vectors),
                "cached_events": len(self._event_vec),
                "numpy_accelerated": self._matrix is not None,
                "hits": self.hits,
                "misses": self.misses,
            }


_STORE_CACHES = weakref.WeakKeyDictionary()
_CACHE_LOCK = threading.Lock()


def cache_for(store):
    with _CACHE_LOCK:
        cache = _STORE_CACHES.get(store)
        if cache is None:
            cache = VectorCache()
            _STORE_CACHES[store] = cache
        return cache


def _text_similarity(a_text, b_text):
    a_tokens = set(re.findall(r"\w+", (a_text or "").lower()))
    b_tokens = set(re.findall(r"\w+", (b_text or "").lower()))
    if not a_tokens or not b_tokens:
        return 0.0
    return len(a_tokens & b_tokens) / len(a_tokens | b_tokens)


def mmr_rerank(ordered_ids, scores, candidates, cache, k, diversity=0.35):
    """Maximal Marginal Relevance re-ranking to reduce near-duplicate evidence.

    diversity in (0, 0.9]: lambda = 1 - diversity trades off relevance vs novelty.
    """
    if diversity <= 0 or len(ordered_ids) <= 1:
        return ordered_ids[:k]
    lam = max(0.1, min(1.0, 1.0 - float(diversity)))
    pool = list(ordered_ids[: max(k * 4, 40)])
    max_score = max((scores.get(eid, 0.0) for eid in pool), default=1.0) or 1.0
    selected = []
    selected_vecs = []
    selected_texts = []

    while pool and len(selected) < k:
        best_idx = 0
        best_mmr = -1e9
        for idx, eid in enumerate(pool):
            rel = scores.get(eid, 0.0) / max_score
            if not selected:
                mmr = rel
            else:
                vec = cache.vector_for(eid)
                text = candidates[eid]["content"] if eid in candidates else ""
                max_sim = 0.0
                for s_vec, s_text in zip(selected_vecs, selected_texts):
                    if vec is not None and s_vec is not None and len(vec) == len(s_vec):
                        sim = sum(a * b for a, b in zip(vec, s_vec))
                    else:
                        sim = _text_similarity(text, s_text)
                    if sim > max_sim:
                        max_sim = sim
                mmr = lam * rel - (1.0 - lam) * max_sim
            if mmr > best_mmr:
                best_mmr = mmr
                best_idx = idx
        chosen = pool.pop(best_idx)
        selected.append(chosen)
        selected_vecs.append(cache.vector_for(chosen))
        selected_texts.append(candidates[chosen]["content"] if chosen in candidates else "")
    return selected
