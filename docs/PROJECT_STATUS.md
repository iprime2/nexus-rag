# NexusRAG — Project Status

_Last updated: 2026-12-18_

## Current phase
**Walking skeleton W2–W5 (target 2026-12-22).** Mentor follow-up (PRs A–F) done; steps 2.1–2.2 and W1 done. Goal: ask questions about your own documents end to end, *then* harden ingestion. The v1 schedule was revised on 2026-12-16 (ADR-0014, accepted): v1 stays on 2027-01-17, H3 and H4 move after v1.

## Mentor review (2026-11-25) and follow-up plan
A senior-FDE mentor reviewed the foundation. Strengths: typed config, structured logging, async DB + Alembic, API-key tenant auth, CAS state machine with fencing, CI, ADRs, docs. Problems, in priority order: (1) ownership gap: all code is AI-written; (2) no AI functionality yet; (3) no evaluation set; (4) no believable customer scenario or real dataset; (5) scope risk against the 15 Feb 2027 portfolio milestone (two more projects follow).

**Owner decisions (2026-11-25):** ~10 hours/week on NexusRAG. Working model: **specify → Claude implements → owner reviews and defends** (the owner doesn't hand-write code); see `CLAUDE.md` → Ownership rules. Hint ladder accepted. The owner reviews in a local editor. Demo dataset: **FAA Advisory Circulars** (US federal works), chosen over the CMS and EU options.

| PR | Scope | Status |
|---|---|---|
| A | Ownership rules in `CLAUDE.md`; `docs/learning/ownership.md` baseline | ✅ #13 |
| B | `docs/learning/defense-questions.md`: 57 questions for PRs #3–#12 + design (ADR) questions | ✅ #14 |
| C | Customer scenario (SkyBridge Regional, fictional) + FAA Advisory Circular dataset: `docs/customer-scenario.md`, `datasets/faa/manifest.csv`, `scripts/fetch_faa_dataset.py` | ✅ #15 |
| D | Portfolio v1 cut line + target dates: ADR-0013 (W2–W3 by 2026-12-06, W4–W5 by 2026-12-13, v1 by 2027-01-17) | ✅ #16 |
| E | `docs/evaluation-plan.md`, `eval/` + golden-set format checker (`check-golden-set`); fetcher `--offline` mode | ✅ #17 |
| F | Housekeeping: W1 learning notes completed, evaluation lessons (`06-evaluation-concepts.md`), review questions R1–R3, FAA checksums pinned, fetcher usability (browser file names, any folder) | ✅ #18 |

## Phase overview
| Phase | Name | Status |
|---|---|---|
| 0 | System design & architecture | ✅ Complete (approved 2026-11-20, PRs #1, #2) |
| 1 | Project foundation | ✅ Complete (PRs #3–#9) |
| 2 | Document ingestion | 🟡 In progress (2/8 steps) |
| 3 | Embeddings & vector storage | ⚪ |
| 4 | Retrieval & generation | ⚪ |
| 5 | Reliability & multi-tenancy | ⚪ |
| 6 | Evaluation & observability | ⚪ |
| 7 | Performance & scalability | ⚪ |
| 8 | AWS deployment | ⚪ |
| 9 | Portfolio readiness | ⚪ |

## Phase 0: outcome
- All design documents and ADRs 0001–0010 were approved by the owner and are now marked **Accepted**.
- Open question 3 (document-level access control) has no explicit answer yet. It is treated as a **Phase 5 stretch goal** after tenant isolation, as proposed.
- Open question 5 (reranker choice) is deferred to Phase 4, to be decided with evaluation data.

## Phase 1: steps (one PR per step, each with teaching notes and tests)
Decisions: Python 3.13 runtime with `requires-python >= 3.12`; S3-compatible store: SeaweedFS (ADR-0011, MinIO is archived); one PR per step; Compose verified on the owner's machine.

- [x] 1.1 Python project skeleton: uv, `pyproject.toml`, ruff, mypy, pytest, pre-commit, minimal FastAPI app + `/health/live`
- [x] 1.2 Configuration: typed settings with pydantic-settings, `.env.example`, fail-fast validation
- [x] 1.3 Structured logging: structlog JSON logs, request-ID middleware, context propagation
- [x] 1.4 Docker: Dockerfile (multi-stage, non-root) + Compose (Postgres, Redis, Qdrant, S3-compatible store, API)
- [x] 1.5 Database: SQLAlchemy 2 async engine (psycopg 3), session dependency, Alembic with a first `tenants` migration
- [x] 1.6 Readiness: `/health/ready` checking Postgres, Redis, Qdrant and object storage with timeouts
- [x] 1.7 CI: GitHub Actions running lint, type checks, unit tests and integration tests (service containers)
- [x] Learning notes: `docs/learning/01-foundation-concepts.md` (all steps + recap)

## Phase 2: steps (one PR per step)
Decisions (2026-11-22): minimal API-key auth now (users/JWT in Phase 5); `pypdf` for PDFs (license; benchmark in Phase 7); own magic-byte detection and own chunk splitter.

- [x] 2.1 Tenant authentication with API keys (`api_keys`, CLI, `CurrentTenant` dependency, `GET /v1/me`)
- [x] 2.2 Ingestion schema + job state machine (documents, versions, batches, jobs, job events; CAS transitions) + owner exercise: `retry_dead_letter`

### Roadmap change (owner decision, 2026-11-24): walking skeleton first
Build a thin end-to-end RAG path early (synchronous, driven from the CLI), so the AI parts are visible and testable sooner, then harden it with the upload API, Celery and failure drills. Interfaces from the design are kept, so little is rewritten. OpenAI is the first provider for embeddings and answers (owner has a key); the provider abstraction stays.

Cut line: [ADR-0013](adr/0013-portfolio-v1-cut-line.md); dates revised by [ADR-0014](adr/0014-revised-v1-schedule.md) (accepted 2026-12-16), because W2–W5 missed their 2026-12-06 and 2026-12-13 targets. Order: W2–W5 → evaluation baseline → H1, H2, then tracing → Q streaming → AWS + demo (v1). After v1: H4, then H5. H3 only if a customer corpus needs DOCX or HTML. If W2–W5 miss 2026-12-22, Q streaming moves after v1 too.

| Step | What | AI / architecture lesson | Target |
|---|---|---|---|
| W1 ✅ | Text extraction + cleaning (PDF, TXT) as pure pipeline stages; ADR-0012 | Why extraction quality bounds answer quality | done |
| W2 🟡 | Token-aware chunking → `document_chunks` (CLI `ingest`). **W2a** pure chunker ✅ (#27). **W2b** in review: `document_chunks` table, idempotent + atomic `save_chunks`, checksum dedupe, original file to object storage (decisions K1–K4, 2026-12-18). Spec: `docs/specs/w2-chunker.md` | Chunk size trade-offs, tokens, overlap | 2026-12-22 (was 12-06) |
| W3 | Embeddings: `EmbeddingProvider` + OpenAI, batching | What embeddings are; cosine similarity | 2026-12-22 (was 12-06) |
| W4 | Qdrant indexing + semantic search (CLI `search`) | Vector databases, HNSW, tenant filters | 2026-12-22 (was 12-13) |
| W5 | Grounded answers with citations (CLI `ask`) | Prompting, grounding, hallucination control | 2026-12-22 (was 12-13) |
| EV | Evaluation set (30–50 owner-verified questions) + baseline report | Measuring RAG quality | 2026-12-29 (was 12-20) |
| H1 | Object storage + upload API (202, dedupe) | Streaming uploads, idempotent registration | 2027-01-05 (was 01-03) |
| H2 | Celery workers, leases, sweeper | At-least-once delivery in practice | 2027-01-05 (was 01-03) |
| TR | Langfuse tracing for retrieval and generation (after H2, ADR-0013's 12-13 checkpoint) | Tracing LLM calls | 2027-01-05 (was 12-20) |
| H3 | DOCX/HTML extractors, deep validation | Untrusted input handling | after v1, only if needed (cut, ADR-0014) |
| H4 | Keyword search + RRF hybrid (reranker deferred, ADR-0013) | Hybrid retrieval, measured against the baseline | first after v1 (was 01-10, ADR-0014) |
| Q | `POST /v1/query` with streamed answers (SSE) | Streaming LLM output; citations at the end of the stream | 2027-01-12 (was 01-10) |
| D1 | One AWS deployment over HTTPS + demo video + README results | Deploying to a customer-like environment; TLS | 2027-01-17 (**v1**) |
| H5 | Failure drills (F1–F3, F5, F9, F12) | Proving reliability | after v1, after H4 |

- [ ] Learning notes: `docs/learning/02-ingestion-concepts.md` (steps 2.1–2.2, W1 complete; later steps as they land)

## Known issues
- tiktoken downloads its `cl100k_base` data file on first use from `openaipublic.blob.core.windows.net` (allowed in the cloud dev environment on 2026-12-17). The D1 image must bake the file in (`TIKTOKEN_CACHE_DIR`) or allow the host.
- The cloud development container can run Docker (started manually), but image builds there need the sandbox proxy's CA mounted as a build secret. This is a sandbox-only workaround, not part of the committed Dockerfile.

## Next recommended steps
1. W2b: review gate → defend → merge. Then W3 (owner writes the embedding batcher spec), W4, W5, aiming for 2026-12-22.
2. Follow-up (not scheduled, owner decision 2026-12-17): detect low-quality (garbled) text pages in W1 and flag them; re-OCR after v1.
3. Still open from 2026-11-25: verify each AC's active/cancelled status on the FAA AC index; protect `main` (require both CI checks); keep answering ⭐ defense questions (2–3 per session).
