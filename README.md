# Qareen

[![CI](https://github.com/AbdullahZulfiqar2005/Qareen/actions/workflows/ci.yml/badge.svg)](https://github.com/AbdullahZulfiqar2005/Qareen/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Go](https://img.shields.io/badge/Go-Collectors_%26_CLI-00ADD8?logo=go&logoColor=white)](go.mod)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![SQLite](https://img.shields.io/badge/SQLite-WAL_%2B_FTS5_%2B_Vectors-003B57?logo=sqlite&logoColor=white)](qareen_core/store.py)

**Local-first desktop activity memory and proposal-only AI assistant for Linux developers.**

Qareen captures selected desktop events with a Go daemon, indexes them in a single-source-of-truth SQLite database (WAL + FTS5 + chunked embeddings), retrieves grounded evidence via hybrid Reciprocal Rank Fusion (RRF), and drafts replies or incident advice for human review. **It never executes shell commands or sends messages** — every external action requires reviewing an exact proposal revision, and Gmail export creates a **Draft** only.

---

## Architecture

```mermaid
flowchart LR
  subgraph Capture["Desktop & Browser Capture"]
    G["Go Collectors<br/>(Zsh/Bash, Firefox, inotify,<br/>journald, Hyprland)"]
    EXT["Firefox Extension<br/>(Bounded Retry Queue)"]
    GM["Gmail API Sync<br/>(History Cursor)"]
  end

  subgraph Core["Authenticated Local Service (127.0.0.1:2846)"]
    API["Capability-Auth HTTP API<br/>(admin / ingest tokens, Host/Origin)"]
    DB[("SQLite WAL<br/>events · FTS5 · event_chunks<br/>proposals · jobs · audit_events")]
    EMB["Embedding Worker<br/>(Warm CPU MiniLM-L6-v2)"]
    RET["Hybrid Retrieval<br/>(FTS5 BM25 + Cosine RRF<br/>+ Temporal Bounds)"]
    LLM["Bounded LLM Provider<br/>(Local Ollama / OpenAI-Compat /<br/>Opt-in Groq Cloud)"]
  end

  subgraph Review["Human-in-the-Loop"]
    UI["Zero-XSS Dashboard<br/>(Search · Proposals · Insights · Audit)"]
    DRAFT["Gmail Draft Export<br/>(Idempotent Reconciliation)"]
  end

  G --> DB
  EXT --> API
  GM --> API
  API --> DB
  DB <--> EMB
  DB --> RET --> LLM --> DB
  DB <--> UI --> DRAFT
```

---

## Engineering Highlights & Design Tradeoffs

| Area | Design Choice & Why |
|---|---|
| **Single-Source-of-Truth Storage & Vector Cache** | SQLite WAL + FTS5 + `event_chunks` (`ON DELETE CASCADE` + hashed replay tombstones) paired with a version-checked in-memory `VectorCache` synchronized via `PRAGMA data_version` (optional NumPy acceleration). Eliminates index/DB desync and ghost deletes while cutting repeated vector scan latency. |
| **Hybrid Retrieval (BM25 + Vectors + RRF + MMR)** | Combines FTS5 lexical ranking with overlapping 160-word chunk embeddings via Reciprocal Rank Fusion (`1/(40 + rank)`), optional **Maximal Marginal Relevance (MMR)** diversity re-ranking, timezone-aware calendar/daypart bounds, and deterministic source-filter fallback. |
| **Session Reconstruction & Outcome Loop** | Clusters chronological activity into work sessions by inactivity gap (`/api/sessions`), reconstructs causal ±20 min incident timelines around errors (`/api/incident`), and tracks **user-verified Problem → Action → Outcome resolutions** (`/api/outcomes`). |
| **Provider-Agnostic & Local-First LLM** | Supports **100% local generation** via Ollama (`QAREEN_LLM_PROVIDER=ollama`) or any OpenAI-compatible loopback server with zero cloud egress, or opt-in remote Groq/HTTPS endpoints. All providers enforce redaction, daily call budgets, and strict JSON citation schema validation (`[event:N]`). |
| **Human-in-the-Loop Safety & Live SSE** | Durable leased background jobs, revision-bound proposal approvals, stale-context invalidation, idempotent Gmail draft export reconciliation, and a **bounded SSE event bus** (`/api/stream`, max 4 streams, drop-oldest backpressure) so live dashboard updates never starve the HTTP worker pool. |
| **Security, Encrypted Vault & Zero-XSS UI** | Separate `admin`/`ingest` bearer tokens (`0600`), strict `Host`/`Origin` checks, **AES-256-GCM + scrypt encrypted backup/restore vault** (`/api/backup/export`, `/api/backup/restore`), secret redaction, restrictive CSP, and `textContent`-only DOM rendering (enforced in CI). |
| **Modular Go Collectors** | Race-tested (`go test -race`) modular Go collectors (`collectors_firefox.go`, `collectors_watchers.go`, `collectors_keybind.go`, `collector_storage.go`) with persistent shell-history offsets/inode rotation, shallow `inotify` debouncing, read-only Firefox SQLite reads, journald cursors, and bounded disk outbox. |

---

## Try It in One Command (No Personal Data or API Keys)

Requirements: Linux, Python 3.12+, and a browser.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
make demo
```

Or with Docker:

```bash
docker build -t qareen-demo .
docker run --rm -p 127.0.0.1:2846:2846 qareen-demo
```

Open `http://127.0.0.1:2846/`, paste the printed one-time admin token, search `"SQLite"` or `"yesterday"`, review and edit the synthetic WhatsApp proposal in **Proposals**, and inspect activity charts + the audit trail in **Privacy & health**.

> Demo mode uses deterministic hash vectors (not semantic embeddings) and synthetic fixture data only.

---

## Benchmarks & Retrieval Ablation

All benchmarks are reproducible locally via `make eval` (no cloud calls):

### 1. Storage & Retrieval Scale (`scripts/evaluate.py --events 10000`)
Measured on 10,000 persisted events (1,024 enriched with demo hash vectors, 20 exact-topic queries; full breakdown in [docs/BENCHMARKS.md](docs/BENCHMARKS.md)):

| Metric | Result |
|---|---|
| Ingestion throughput | **~3,127 events/s** (10,000 events in 3.20s) |
| Retrieval latency (p50 / p95) | **22.9 ms / 28.9 ms** |
| Peak RSS | **32.5 MiB** |
| SQLite database size | **6.29 MiB** |
| Go cosine similarity (384-d) | **575 ns/op · 0 allocs** |

### 2. Multi-Source Retrieval Ablation (`scripts/evaluate.py --ablation`)
Measured across 612 multi-source events (lexical flags, temporal disambiguation, source-scoped queries, and 400+ word chunked logs; raw data in [docs/benchmark-ablation.json](docs/benchmark-ablation.json)):

| Strategy | Recall@5 | MRR@5 | nDCG@5 | p50 Latency | p95 Latency |
|---|---:|---:|---:|---:|---:|
| `fts_only` (SQLite FTS5 BM25) | 1.000 | 0.939 | 0.955 | 3.93 ms | 6.38 ms |
| `vector_only` (Chunk Cosine) | 1.000 | 1.000 | 1.000 | 22.60 ms | 41.12 ms |
| **`hybrid` (FTS5 + Chunk RRF)** | **1.000** | **1.000** | **1.000** | **22.40 ms** | **27.03 ms** |

*Note: These benchmarks measure synthetic corpora with hash demo vectors to keep CI fast and deterministic; run `python scripts/evaluate.py --ablation --ml` with `requirements-ml.txt` installed to benchmark with `all-MiniLM-L6-v2`. They do not measure LLM answer factuality.*

---

## Install on Your Linux Desktop

Back up any existing database and stop older Qareen processes first (see [docs/MIGRATION.md](docs/MIGRATION.md)).

```bash
scripts/install.sh --ml    # or --demo for lightweight hash vectors
~/.local/bin/qareen start
~/.local/bin/qareen doctor
~/.local/bin/qareen token admin
```

### LLM Configuration (Local Ollama or Cloud Groq)

Edit `~/.config/qareen/environment` (see [.env.example](.env.example)), then restart `qareen-embedding.service`:

- **100% Local (Ollama — zero cloud egress, no API key required):**
  ```bash
  QAREEN_LLM_PROVIDER=ollama
  QAREEN_LLM_MODEL=llama3.2
  ```
- **Cloud (Groq — requires explicit per-source opt-in in Dashboard → Privacy & health):**
  ```bash
  QAREEN_LLM_PROVIDER=groq
  GROQ_API_KEY=gsk_...
  ```
- **Custom OpenAI-Compatible Server (vLLM, llama.cpp, OpenRouter, etc.):**
  ```bash
  QAREEN_LLM_PROVIDER=openai_compatible
  QAREEN_LLM_BASE_URL=http://127.0.0.1:8080/v1
  QAREEN_LLM_MODEL=my-local-model
  ```
  *(Remote non-loopback endpoints strictly require `https://`, `QAREEN_LLM_API_KEY`, and per-source `cloud_sources` opt-in.)*

### Optional Connectors
- **Gmail Drafts:** Install `requirements-gmail.txt` and follow [docs/GMAIL.md](docs/GMAIL.md).
- **Firefox Extension:** Load `extension/manifest.json` via `about:debugging`, enter `qareen token ingest` in extension options, and opt in to sources. Package with `./package_extension.sh`.

---

## Development & Validation

```bash
.venv/bin/pip install -r requirements.txt -r dev-requirements.txt
make test      # Go (-race), Python (pytest), Node extension + XSS checks
make lint      # go vet, ruff check/format, JS syntax checks
make build     # Compile Go binary (./qareen)
make eval      # Run 10k scale + hybrid retrieval ablation benchmarks

# Optional real-browser Playwright dashboard smoke test:
npm ci && npx playwright install chromium --only-shell
make test-ui
```

---

## Documentation & Limits

- [Architecture](docs/ARCHITECTURE.md) · [Benchmarks](docs/BENCHMARKS.md) · [Privacy & Data Boundaries](docs/PRIVACY.md) · [Implementation & Review Map](docs/IMPLEMENTATION.md) · [Validation Record](docs/VALIDATION.md) · [Gmail Setup](docs/GMAIL.md) · [Migration](docs/MIGRATION.md)

**Explicit boundaries:** Qareen is not complete system-wide recording (shell history may be unflushed, DOM selectors can drift). Local SQLite storage is plaintext protected by `0600` filesystem permissions (full-disk encryption is recommended; application-level encryption is not implemented). Secret redaction is best effort. Semantic vector search bounds candidates to the 5,000 most recent matching events while FTS5 covers the full retained history.

## License

Licensed under the [MIT License](LICENSE).
