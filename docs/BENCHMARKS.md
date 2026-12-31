# Benchmarks & Performance Evaluation

All benchmarks below are reproducible locally with zero cloud calls via `make eval` and `go test -run=^$ -bench=. -benchmem ./...`.

Hardware reference: Intel Core i5-6300U @ 2.40 GHz (Linux x86_64), Python 3.14.10, Go 1.27.

---

## 1. Storage & Retrieval Scale (10,000 Events)

Raw artifact: [benchmark-synthetic.json](benchmark-synthetic.json)

```bash
python scripts/evaluate.py --events 10000 --output docs/benchmark-synthetic.json
```

| Metric | Measured Result |
|---|---|
| Events persisted | 10,000 |
| Ingestion time / throughput | **3.20 s** (**3,127 events/s**) |
| Chunk enrichment (1,024 events) | **0.21 s** |
| Retrieval latency (p50 / p95) | **22.89 ms / 28.88 ms** |
| Hit@5 (exact-topic synthetic) | **1.00** |
| Peak RSS | **32.49 MiB** |
| SQLite database size | **6.29 MiB** |

> Retrieval uses a version-checked in-memory `VectorCache` synchronized to SQLite's `PRAGMA data_version` and chunk watermarks, automatically switching to BLAS/NumPy matrix multiplication when `numpy` is installed (`requirements-ml.txt`).

---

## 2. Multi-Source Hybrid Retrieval Ablation

Raw artifact: [benchmark-ablation.json](benchmark-ablation.json)

```bash
python scripts/evaluate.py --ablation --output docs/benchmark-ablation.json
```

Evaluated across 612 multi-source events spanning 4 query classes:
1. Exact lexical flags & error codes (`go test -race`, `SQLite WAL`, `502 Bad Gateway`)
2. Temporal disambiguation (`yesterday docker compose`)
3. Source-scoped cross-app lookup (`gmail`, `whatsapp`, `chatgpt`, `file`)
4. Long-document chunked retrieval (needle buried past word 210 in overlapping 160-word chunks)

| Strategy | Recall@5 | MRR@5 | nDCG@5 | p50 Latency | p95 Latency |
|---|---:|---:|---:|---:|---:|
| `fts_only` (SQLite FTS5 BM25) | 1.000 | 0.939 | 0.955 | 3.93 ms | 6.38 ms |
| `vector_only` (Chunk Cosine) | 1.000 | 1.000 | 1.000 | 22.60 ms | 41.12 ms |
| **`hybrid` (FTS5 + Chunk RRF)** | **1.000** | **1.000** | **1.000** | **22.40 ms** | **27.03 ms** |

*Tradeoff note:* `fts_only` is fastest (~4 ms) and remains available even when the embedding model is offline or enrichment is pending, while `hybrid` RRF improves top-1 ranking (`MRR@5`: `0.939 → 1.000`) and combines lexical precision with chunk-level vector recall. Optional MMR diversity re-ranking (`diversity=0.35`) further prevents near-duplicate error storms from saturating top-`k` evidence.

---

## 3. Go Collector & Math Micro-Benchmarks

```bash
go test -run=^$ -bench=. -benchmem -benchtime=300ms ./...
```

| Benchmark | Time / op | Bytes / op | Allocs / op |
|---|---:|---:|---:|
| `BenchmarkCosineSimilarity384` | **575 ns** | **0 B** | **0** |
| `BenchmarkDecodeEmbeddingBinary` | **2.69 µs** | 3,072 B | **1** |
| `BenchmarkRedactContent` | **53.5 µs** | 10,098 B | 71 |
| `BenchmarkPersistEventSQLite` | **215 µs** (~4,644/s) | 19,257 B | 184 |

---

## Scope & Honest Limitations

- Default CI benchmarks use deterministic hash vectors (`demo-hash-v1`) so runs are fast, offline, and reproducible without downloading PyTorch. Run `python scripts/evaluate.py --ablation --ml` with `requirements-ml.txt` installed to evaluate with `sentence-transformers/all-MiniLM-L6-v2`.
- These benchmarks do **not** measure LLM answer factuality, cloud API latency, or real-world semantic paraphrase recall on private personal datasets.
