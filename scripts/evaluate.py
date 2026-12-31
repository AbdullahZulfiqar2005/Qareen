"""Reproducible synthetic scale & hybrid-retrieval ablation benchmarks; no cloud calls."""

import argparse
import datetime as dt
import json
import math
import platform
import resource
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from qareen_core.retrieval import Embeddings, enrich_once, initialize_chunks, search
from qareen_core.store import Store


def _ndcg_at_k(ranked_ids, relevant_id, k=5):
    for idx, eid in enumerate(ranked_ids[:k], start=1):
        if eid == relevant_id:
            return 1.0 / math.log2(idx + 1)
    return 0.0


def _mrr_at_k(ranked_ids, relevant_id, k=5):
    for idx, eid in enumerate(ranked_ids[:k], start=1):
        if eid == relevant_id:
            return 1.0 / idx
    return 0.0


def run_scale_benchmark(events, demo=True):
    with tempfile.TemporaryDirectory(prefix="qareen-evaluation-") as directory:
        store = Store(Path(directory) / "events.db")
        initialize_chunks(store)
        model = Embeddings(demo=demo)
        targets = {}
        started = time.perf_counter()
        for i in range(events):
            key = f"uniquetopic{i}" if i % 100 == 0 else "routine activity"
            result = store.ingest(
                {
                    "event_type": "command",
                    "source_event_id": str(i),
                    "content": f"{key}: inspected a synthetic development task",
                }
            )
            if i % 100 == 0:
                targets[key] = result["id"]
        ingest = time.perf_counter() - started
        started = time.perf_counter()
        for _ in range(min(64, (events + 15) // 16)):
            enrich_once(store, model)
        enrichment = time.perf_counter() - started
        latencies = []
        hits = 0
        for key, eid in list(targets.items())[:20]:
            started = time.perf_counter()
            result = search(store, model, key, k=5)
            latencies.append((time.perf_counter() - started) * 1000)
            hits += eid in [e["id"] for e in result["results"]]
        sorted_times = sorted(latencies)
        output = {
            "fixture": (
                "synthetic exact-topic retrieval; hash demo vectors, not an LLM/semantic quality evaluation"
                if demo
                else "synthetic exact-topic retrieval with MiniLM embeddings"
            ),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "events": events,
            "ingest_seconds": round(ingest, 3),
            "events_per_second": round(events / ingest, 1),
            "enrichment_seconds": round(enrichment, 3),
            "embedded_events": events - store.stats()["embedding_pending"],
            "retrieval_cases": len(latencies),
            "hit_at_5": hits / len(latencies),
            "retrieval_p50_ms": round(sorted_times[len(latencies) // 2], 2),
            "retrieval_p95_ms": round(
                sorted_times[min(len(latencies) - 1, int(len(latencies) * 0.95))], 2
            ),
            "peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2),
            "sqlite_bytes": store.path.stat().st_size,
        }
        store.close()
        return output


def run_ablation_benchmark(noise_events=600, demo=True):
    """Compare fts_only, vector_only, and hybrid RRF on a realistic multi-source corpus."""
    now = dt.datetime.now(dt.timezone.utc)
    yesterday = now - dt.timedelta(days=1)
    three_days_ago = now - dt.timedelta(days=3)

    long_filler = " ".join(f"routine_log_token_{i}" for i in range(210))
    corpus = [
        # Exact technical flags / error codes
        (
            "exact_go_race",
            "command",
            "zsh",
            now - dt.timedelta(hours=3),
            "go test -race -count=1 ./collector_storage_test.go",
        ),
        (
            "exact_sqlite_wal",
            "error",
            "qareen-embedding.service",
            now - dt.timedelta(hours=2),
            "sqlite3.OperationalError: database is locked during WAL checkpoint busy_timeout=10000",
        ),
        (
            "exact_systemd_unit",
            "command",
            "zsh",
            yesterday,
            "systemctl --user daemon-reload && systemctl --user restart qareen-embedding.service",
        ),
        (
            "exact_nginx_502",
            "error",
            "nginx.service",
            yesterday,
            "upstream prematurely closed connection while reading response header 502 Bad Gateway",
        ),
        # Temporal disambiguation (same topic across days)
        (
            "temporal_docker_old",
            "command",
            "zsh",
            three_days_ago,
            "docker compose up --build api-worker",
        ),
        (
            "temporal_docker_yesterday",
            "command",
            "zsh",
            yesterday,
            "docker compose logs --tail=200 api-worker",
        ),
        # Multi-source / cross-app context
        (
            "source_gmail_budget",
            "gmail",
            "gmail",
            now - dt.timedelta(hours=4),
            "Subject: API Budget Review — please confirm the 20 calls/day Groq limit before release",
        ),
        (
            "source_whatsapp_demo",
            "whatsapp",
            "demo-contact",
            now - dt.timedelta(hours=1),
            "Can you send the link to the Qareen architecture diagram before the capstone demo?",
        ),
        (
            "source_chatgpt_rrf",
            "chatgpt",
            "firefox",
            yesterday,
            "Reciprocal Rank Fusion combines BM25 lexical ranks with cosine vector ranks using 1/(k+rank)",
        ),
        (
            "source_file_migration",
            "file",
            "nvim",
            now - dt.timedelta(hours=5),
            "Modified qareen_core/store.py schema migration adding event_tombstones and FTS5 triggers",
        ),
        # Long chunked document (needle in second chunk > 160 words)
        (
            "chunked_oom_postmortem",
            "chatgpt",
            "firefox",
            now - dt.timedelta(hours=6),
            f"Incident notes start: {long_filler} root cause identified as PyTorch OMP_NUM_THREADS thread explosion causing RSS spike on 8GB laptop",
        ),
        (
            "chunked_oauth_reconcile",
            "file",
            "nvim",
            yesterday,
            f"Design draft intro: {long_filler} Gmail draft export timeout reconciliation matches RFC Message-ID header to prevent duplicate drafts",
        ),
    ]

    queries = [
        ("go test -race collector_storage_test", "exact_go_race", "lexical"),
        ("sqlite3 OperationalError busy_timeout WAL", "exact_sqlite_wal", "lexical"),
        ("systemctl daemon-reload qareen-embedding", "exact_systemd_unit", "lexical"),
        ("502 Bad Gateway upstream closed connection", "exact_nginx_502", "lexical"),
        ("yesterday docker compose api-worker", "temporal_docker_yesterday", "temporal"),
        ("gmail API budget 20 calls Groq limit", "source_gmail_budget", "source_scoped"),
        ("whatsapp capstone demo architecture diagram", "source_whatsapp_demo", "source_scoped"),
        ("chatgpt reciprocal rank fusion BM25 cosine", "source_chatgpt_rrf", "source_scoped"),
        ("file store.py event_tombstones FTS5 triggers", "source_file_migration", "source_scoped"),
        ("PyTorch OMP_NUM_THREADS RSS spike 8GB laptop", "chunked_oom_postmortem", "chunked"),
        (
            "Gmail draft export timeout reconciliation Message-ID duplicate",
            "chunked_oauth_reconcile",
            "chunked",
        ),
    ]

    with tempfile.TemporaryDirectory(prefix="qareen-ablation-") as directory:
        store = Store(Path(directory) / "events.db")
        initialize_chunks(store)
        model = Embeddings(demo=demo)

        # Ingest background distractor noise
        for i in range(noise_events):
            store.ingest(
                {
                    "event_type": ["command", "file", "window", "error"][i % 4],
                    "source_event_id": f"noise-{i}",
                    "app": ["zsh", "nvim", "firefox", "systemd"][i % 4],
                    "content": f"Background developer activity #{i}: checked git status, edited notes, browsed docs",
                    "occurred_at": (now - dt.timedelta(hours=(i % 72))).isoformat(),
                }
            )

        target_ids = {}
        for key, etype, app, ts, content in corpus:
            res = store.ingest(
                {
                    "event_type": etype,
                    "source_event_id": key,
                    "app": app,
                    "content": content,
                    "occurred_at": ts.isoformat(),
                }
            )
            target_ids[key] = res["id"]

        while enrich_once(store, model, limit=64):
            pass

        strategies = {}
        for strategy in ("fts_only", "vector_only", "hybrid"):
            recalls, mrrs, ndcgs, latencies = [], [], [], []
            for q_text, target_key, _category in queries:
                started = time.perf_counter()
                res = search(store, model, q_text, k=5, strategy=strategy)
                latencies.append((time.perf_counter() - started) * 1000)
                ranked = [e["id"] for e in res["results"]]
                tid = target_ids[target_key]
                recalls.append(1.0 if tid in ranked else 0.0)
                mrrs.append(_mrr_at_k(ranked, tid, k=5))
                ndcgs.append(_ndcg_at_k(ranked, tid, k=5))
            sorted_lat = sorted(latencies)
            strategies[strategy] = {
                "recall_at_5": round(sum(recalls) / len(recalls), 4),
                "mrr_at_5": round(sum(mrrs) / len(mrrs), 4),
                "ndcg_at_5": round(sum(ndcgs) / len(ndcgs), 4),
                "p50_ms": round(sorted_lat[len(sorted_lat) // 2], 2),
                "p95_ms": round(
                    sorted_lat[min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))], 2
                ),
            }

        store.close()
        return {
            "fixture": (
                "multi-source ablation (lexical, temporal, source-scoped, chunked) with hash demo vectors"
                if demo
                else "multi-source ablation (lexical, temporal, source-scoped, chunked) with MiniLM embeddings"
            ),
            "corpus_events": noise_events + len(corpus),
            "queries": len(queries),
            "embeddings": model.version,
            "strategies": strategies,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=int, default=10000)
    parser.add_argument(
        "--ablation", action="store_true", help="Run FTS5 vs Vector vs Hybrid RRF ablation"
    )
    parser.add_argument(
        "--ml", action="store_true", help="Use real MiniLM embeddings instead of demo hash vectors"
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 100 <= args.events <= 100000:
        parser.error("events must be 100–100000")
    output = (
        run_ablation_benchmark(demo=not args.ml)
        if args.ablation
        else run_scale_benchmark(args.events, demo=not args.ml)
    )
    text = json.dumps(output, indent=2) + "\n"
    if args.output:
        args.output.write_text(text)
    print(text)


if __name__ == "__main__":
    main()
