# NexusRAG — Project Status

_Last updated: 2026-12-29_

## Current phase
**Roadmap Phase 3: local v1 (16 – 30 Dec 2026).** Mentor follow-up (PRs A–F), steps 2.1–2.2, W1, W2, H1, W3 and W4 are done. The plan now follows the owner's FDE Journey roadmap ([ADR-0015](adr/0015-roadmap-aligned-local-and-public-v1.md), accepted 2026-12-19): Phase 3 builds a **local v1** on Docker Compose with NexusRAG getting full time; later roadmap phases come back to NexusRAG for metrics (Phase 5), the **public v1** on AWS (Phase 6, by 2027-01-31) and load testing, failure drills and hybrid search (Phase 7). W5, EV, CG, SR and H2 are done too. So is the first part of the local v1 (l3-7, documents). Now: l3-8, handover and demo.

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

Cut line: [ADR-0013](adr/0013-portfolio-v1-cut-line.md); dates revised by [ADR-0014](adr/0014-revised-v1-schedule.md); order and dates now set by [ADR-0015](adr/0015-roadmap-aligned-local-and-public-v1.md) (accepted 2026-12-19), aligned with the FDE Journey roadmap. Order (Phase 3, local v1): H1 (inline processing) → W3 → W4 → W5 with Langfuse tracing and SSE streaming → EV with a CI check → H2 Celery → Compose run, README, diagram, handover. Real answers and the eval baseline come before Celery because retrieval quality is the biggest unknown and the job state machine is already built and tested. Then: Phase 4 open-weight model comparison, Phase 5 Prometheus metrics, Phase 6 public v1 on AWS, Phase 7 load/soak tests, failure drills, H4 and alerts. H3 only if a customer corpus needs DOCX or HTML. **2027-02-15** stays the latest date for the public v1. No scale claims without Phase 7 numbers.

### Phase 3: local v1 (by 2026-12-30)

| Step | What | Tracker item | Target |
|---|---|---|---|
| W1 ✅ | Text extraction + cleaning (PDF, TXT) as pure pipeline stages; ADR-0012 | – | done |
| W2 ✅ | Token-aware chunking (W2a, #27) → `document_chunks`, idempotent + atomic `save_chunks`, checksum dedupe, original file to object storage, CLI `ingest` (W2b, #28) | – | done 2026-12-19 |
| H1 ✅ | `POST /v1/documents` + `GET /v1/documents/{id}`: store the file, dedupe, size and type limits, process **inline** with the existing ingest pipeline. Tests: duplicate (also two at once), too large, wrong type, other tenant gets 404, poison PDF ends failed with no crash. **Built 2026-12-20** (slices S1–S5), review gate done, **defended** (finding F1 fixed), merged in #33 | l3-1 | done 2026-12-20 |
| W3 ✅ | Embedding batcher (owner's spec): `EmbeddingProvider` + OpenAI + a deterministic fake that can inject 429s. **Built 2026-12-20** ([spec](specs/w3-embedding-batcher.md), slices S1–S5), review gate done (a missing test found and added), **defended**, merged in #36 | l3-2 | done 2026-12-20 |
| W4 ✅ | Qdrant indexing + tenant-filtered search (owner's spec), CLI `search`; uploads and CLI `ingest` now index each version. **Built 2026-12-21** ([spec](specs/w4-vector-search.md), slices S1–S6, decisions VD1–VD7), review gate done (found the stuck-`PROCESSING` gap: a known limit until H2's sweeper), **defended**, merged in #40 | l3-3 | done 2026-12-21 |
| W5 | Cited answers (owner's spec: prompt assembly + citation parser), CLI `ask` + `POST /v1/query`, Langfuse traces for embedding and generation, then SSE streaming with citations at the end of the stream. A fake LLM (latency, 429s, timeouts) for tests. **W5a built 2026-12-23** ([spec](specs/w5-cited-answers.md), slices S1–S5: assembly, citations, LLM chain with Gemini → Claude → DeepSeek fallback, service, JSON API and CLI `ask`); review gate done (R3 found a mid-answer 502, fixed to a retryable 503); defense answers given; merged in #42. **W5b in progress:** SSE (S6) built 2026-12-23; next Langfuse (S7), live smoke test (S8) | l3-4 | Sat 2027-01-02 |
| EV ✅ | 30 owner-verified questions in `eval/golden_set.jsonl` (drafted by Claude and checked by the owner on 2026-12-24; [spec](specs/ev-retrieval-metrics.md) approved, all five slices built, review gate and defense done (answers given at the owner's request), merged in #46 on 2026-12-25; [baseline](../backend/eval/reports/2026-12-24-baseline.md) on the 20 tuning questions: recall@5 0.88, MRR 0.67, but 3 of 4 superseded answers cite a cancelled guide; embedding model confirmed by measurement, [ADR-0016](adr/0016-openai-small-embedding-model.md)), metric functions (owner's spec: recall@k, MRR), a real baseline report, and a CI check running retrieval-only metrics on question embeddings cached as fixtures (no API cost per run) | l3-5 | Mon 2027-01-04 |
| CG ✅ | Cancelled guides: `cancel-document` and `restore-document`; a cancelled document leaves the search ([spec](specs/cg-cancelled-guides.md)). Superseded answers without a cancelled source 1 of 4 → 4 of 4. Defended, merged in #47 | l3-5 (part 2) | done 2026-12-25 |
| SR ✅ | Sentence recall: score search by the golden quote, not only by its page ([owner's spec](specs/sr-sentence-recall.md), S1 to S4 built in #48; review gate and defense done). 15 of 16 by page, 13 of 16 by sentence; the 3 misses are exactly the 3 weak answers | l3-5 (part 3) | Sat 2026-12-26 |
| H2 ✅ | **Done 2026-12-28, merged in #51.** Started 2026-12-27: four lessons done, decisions H2-1 to H2-4 made, [spec](specs/h2-background-workers.md) approved. **All 6 slices built** (#51), review gate and defense done 2026-12-28 (R16–R18 given; D16 answered, D17 and D18 mostly given): the failure rules, the two work stages, Celery workers that run them, uploads that answer `202` with a job, the sweeper with the commands `dead-jobs` and `retry-job`, and everything in Docker Compose with crash tests. Celery: upload returns 202, workers run jobs through the existing state machine, a reconciler re-queues stuck jobs. Tests: worker killed mid-job (lease, fencing, no duplicate chunks), broker restart loses no job, poison document dead-lettered | l3-6 | Wed 2027-01-06 |
| Local v1, part 1 ✅ | **Done 2026-12-28, merged in #52** ([spec](specs/local-v1.md), slices S1 to S4, decisions LV1 to LV4): answers made with fake parts say so; new README with C4 picture, guarded by a test; [test summary](test-summary.md) by risk; built/planned notes on nine design pages; the README's steps tried from a fresh copy with real services. Review gate and defense done (answers given). Open: the owner's own run of the README | l3-7 | done 2026-12-28 |
| Local v1, part 2 ✅ | **Done 2026-12-29, merged in #54** ([spec](specs/handover-demo.md), slices S1 to S3, decisions HD1 to HD5): `list-documents` and `list-api-keys`; the [handover page](handover.md), tried with real services; the [demo script](demo-script.md) with a [saved run](demo-saved-run.md). A failed answer now leaves its reason in the log. Review gate and defense done (answers given). The owner ran the local version on their own laptop the same day; that led to `scripts/ask.py` (one question, structured answer) and an easier key step in the README. Open: the owner's own rehearsal, aloud | l3-8 | done 2026-12-29 |
| H3 | DOCX/HTML extractors, deep validation | – | only if a corpus needs it |

### Admin panel (before Phase 4, owner's decision 2026-12-29)
[ADR-0017](adr/0017-admin-panel-backend-and-web-folders.md), decisions WA1 to WA6.

| Step | What | State |
|---|---|---|
| WA-a | Python code moves to `backend/`, no new behaviour | ✅ 2026-12-29 (#57) |
| WA-b | Users, login, and the missing API addresses (list, cancel, restore, jobs, retry) | [spec](specs/login-and-rights.md) approved 2026-12-30. S1 (people, password hash, commands) built; next S2 (login and logout) |
| WA-c | The panel in `web/` (Vite, React, TypeScript) | after WA-b |
| later | A chatbot for normal users | not planned yet |

### After Phase 3
| Roadmap phase | NexusRAG work |
|---|---|
| Phase 4 (was 31 Dec – 10 Jan; moves behind the admin panel, new dates open) | Swap an open-weight model in behind the same interface and compare quality, speed and cost |
| Phase 5 (11 – 24 Jan) | A Prometheus `/metrics` endpoint (HTTP latency and errors by route, jobs by state, queue depth and oldest-job age, OpenAI latency, 429s and tokens, Qdrant search latency); `request_id`, `tenant_id`, `job_id` on every log line, workers too |
| Phase 6 (25 Jan – 7 Feb) | **Public v1 by 2027-01-31**: AWS deploy over HTTPS (ECR + ECS), secrets, AWS budget alarm, CloudWatch, a one-page customer security note, 2-minute demo |
| Phase 7 (1 – 21 Mar) | Load and soak test with a fake-LLM mode and an app-side daily token budget (step test to find the knee, soak at ~50% of it, 5 tenants with one noisy, 0 cross-tenant hits asserted by the load script, 1/2/4-worker scaling plot); live failure drills (duplicate upload, poison document, worker kill, broker restart, Qdrant down, OpenAI 429s); document deletion + tenant-isolation tests; H4 hybrid search + RRF as a measured experiment against the baseline (timeboxed); Grafana board + 4 alerts; a "what broke and how I fixed it" report |

### Checkpoints (ADR-0015)
- **Every Sunday:** if more than one step behind, cut in this order: (1) the CI eval check becomes a manual run, (2) streaming moves to Phase 6, (3) docs shrink to the README. Never cut: cited answers, eval numbers, the local demo.
- **2027-01-04:** W5 + EV done.
- **2026-12-30:** local v1.
- **2027-01-31:** public v1 (latest 2027-02-15).

- [ ] Learning notes: `docs/learning/02-ingestion-concepts.md` (steps 2.1–2.2, W1 complete; later steps as they land)

## Known issues
- tiktoken downloads its `cl100k_base` data file on first use from `openaipublic.blob.core.windows.net` (allowed in the cloud dev environment on 2026-12-17). Since H2 (S6) the Docker image contains the file (`TIKTOKEN_CACHE_DIR`).
- The cloud development container can run Docker (started manually), but image builds there need the sandbox proxy's CA mounted as a build secret. This is a sandbox-only workaround, not part of the committed Dockerfile.

- Uploads and workers have limits (50 MiB, 120 s upload, 60 s and 1 GiB per parse, 2 files at once per extract worker, 5,000 unfinished jobs per tenant) but they are **not load-tested** (Phase 7), so no capacity claim.
- The output limit (4,096 tokens since 2026-12-23) includes hidden thinking. EV should compare `NEXUS_LLM_THINKING_LEVEL` values on the golden set; a level the model lacks fails with `LLM_FAILED` at the first question, not at startup (except `minimal` on Claude).
- A burst of about 20 quick Gemini calls hit its rate limit (429) on 2026-12-23. Without a fallback configured, users would get a 503 until it clears.
- W5b tracing: traces are lost, not retried later, if Langfuse is down or the 2,048-span queue is full. Failed fallback attempts and document-indexing embeddings are in the logs only. Deleting a tenant must also delete its Langfuse traces (Q31; no tenant deletion exists yet).
- W5b: the question's embedding and search run **before** the stream opens, so their errors keep a real HTTP status. No `: ping` covers that part: with the 30 s embedding timeout, a proxy that cuts connections idle for less than that could close a slow one.
- **The evidence threshold (τ = 0.30) refused a question the document answers** (real run, 2026-12-23: score 0.275). The document was one chunk covering five topics. EV must measure τ and chunk size together on the golden set before either changes.
- H1: the loser of two identical uploads at once leaves an orphaned object in S3 (accepted in W2b, cleanable later).

## Next recommended steps
1. **EV** (evaluation) is complete, merged in #46 on 2026-12-25, 10 days early. **CG** is complete too, merged in #47 the same day: keeping cancelled guides out of the answers ([spec](specs/cg-cancelled-guides.md)). Result: superseded answers without a cancelled source 1 of 4 → 4 of 4, recall@5 0.88 → 0.94; q011 is now refused, which showed that recall@5 by page overstates what the model sees (13 of 16 by sentence). **SR**, a score by sentence, is complete, merged in #48 on 2026-12-26. **H2**, background workers ([spec](specs/h2-background-workers.md)), is complete, merged in #51 on 2026-12-28, 9 days early. Now: the **local v1** (l3-7, l3-8). CG and SR aren't in ADR-0015's first plan; the owner made both a required part of l3-5, before **H2** (background workers, target Wed 2027-01-06). W5 is complete: W5a merged in #42, W5b (SSE streaming, Langfuse tracing, live smoke test) in #43 on 2026-12-23, both defended. The answer model for now is `gemini-3.5-flash-lite`. The whole path also ran with real services the same day (OpenAI embeddings, Qdrant, Postgres, Gemini, Langfuse; see `docs/learning/05-cited-answers-concepts.md`).
2. Follow-up (not scheduled, owner decision 2026-12-17): detect low-quality (garbled) text pages in W1 and flag them; re-OCR after v1.
3. Evidence-gated ideas (owner decision 2026-12-21, from an interview reel; see `docs/learning/rag-interview-questions.md`): a semantic answer cache keyed by tenant and permissions, routing simple questions to a smaller model (data from Phase 4), and a claim-level groundedness check (if EV faithfulness shows a need). Not scheduled; no change to Phase 3 dates. Also (owner idea, 2026-12-23): show a "thinking…" state or short thinking summaries while a model reasons; worth it only with a model that thinks for several seconds, and summaries are not checked against the sources.
4. The status of the FAA guides was checked on 2026-12-31 from the FAA's own pages, read as search results ([details](customer-scenario.md)). Still open from 2026-11-25: protect `main` (require both CI checks); keep answering ⭐ defense questions (2–3 per session).
