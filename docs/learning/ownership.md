# Ownership tracker

**Goal:** the owner can defend every module in an interview (`CLAUDE.md` → Ownership rules).

How to read and update this file:
- **Implemented by** comes from git history. Every module so far was written by Claude (AI). No row is overstated.
- **Owner's role** records what the owner did: *spec* (wrote the behaviour/test cases), *design* (decided the approach), *review* (passed the review gate), *defended* (answered the "Defend the PR" questions).
- **Can explain** starts at `not yet`. It moves to `partly` or `yes` only after the owner answers that module's questions in [defense-questions.md](defense-questions.md) (or a "Defend the PR" check) without hints. Claude updates it after the check; the owner can always downgrade it.

_Baseline set 2026-11-25 (mentor review): 32 modules, 0 owner-written. Owner contributions so far are two designs, both typed by Claude._

## API layer (`app/api/`)

| Module | What it does | Introduced | Implemented by | Owner's role | Can explain |
|---|---|---|---|---|---|
| `api/routes/health.py` | `/health/live` and `/health/ready` | #3 (1.1), #8 (1.6) | Claude | — | not yet |
| `api/schemas/health.py` | Liveness and readiness response models | #3 (1.1) | Claude | — | not yet |
| `api/routes/me.py` | `GET /v1/me` | #10 (2.1) | Claude | — | not yet |
| `api/schemas/me.py` | `/v1/me` response model | #10 (2.1) | Claude | — | not yet |
| `api/dependencies/auth.py` | `ApiKey` header → `TenantContext`; 401/403; ends the lookup's read transaction (F1, H1) | #10 (2.1), H1 | Claude | F1 fix option chosen (H1 defense) | not yet |
| `api/dependencies/db.py` | One database session per request | #7 (1.5) | Claude | — | not yet |
| `api/routes/documents.py` | `POST /v1/documents` (deadline, 201/200) and `GET /v1/documents/{id}` | H1 | Claude | **decisions** U1–U6 (lessons L1–L5, 2026-12-19/20) and plan P1–P3 (2026-12-20) chosen, U4 after arguing for `403`; lesson Q1–Q10 recorded honestly in `02-ingestion-concepts.md` (several answers given); plan, tests and code by Claude; review gate 2026-12-20: R1 partly right, R2 ❌ (answer given), R3 ✅ (consequence added); **defended** 2026-12-20: D1 ✅ (code-reading; the owner was right where Claude's premise was wrong), D2 ✅, D3 partly (led to finding F1, fix option A chosen) | partly (R2 answer given) |
| `api/schemas/documents.py` | Upload and document response models | H1 | Claude | as above | not yet |
| `api/errors.py` | Problem-details (RFC 9457) responses and handlers | H1 | Claude | as above | not yet |
| `api/middleware/request_context.py` | Request ID, contextvars, access log | #5 (1.3) | Claude | — | not yet |

## Core (`app/core/`, `app/main.py`, `app/cli.py`)

| Module | What it does | Introduced | Implemented by | Owner's role | Can explain |
|---|---|---|---|---|---|
| `main.py` | App factory, clients, lifespan | #3 (1.1) | Claude | — | not yet |
| `core/config.py` | Typed fail-fast settings (`NEXUS_*`) | #4 (1.2) | Claude | — | not yet |
| `core/logging.py` | structlog pipeline, redaction | #5 (1.3) | Claude | — | not yet |
| `core/ids.py` | UUIDv7 generation | #7 (1.5) | Claude | — | not yet |
| `core/readiness.py` | Concurrent dependency checks with timeouts; Qdrant ready only if the alias exists (W4) | #8 (1.6), W4 | Claude | — | not yet |
| `core/redis.py` | Redis client factory | #8 (1.6) | Claude | — | not yet |
| `core/tenancy.py` | `TenantContext` | #10 (2.1) | Claude | — | not yet |
| `cli.py` | Operator CLI: tenants, keys, `extract`, `ingest` (now indexes, W4), `search` (tenant from an API key at a hidden prompt, W4), `ask` (W5), `check-golden-set` | #10 (2.1), #12 (W1), #17, W2b, W4, W5 | Claude | — | not yet |

## Auth (`app/auth/`)

| Module | What it does | Introduced | Implemented by | Owner's role | Can explain |
|---|---|---|---|---|---|
| `auth/api_keys.py` | Key format, SHA-256 hashing, header parsing | #10 (2.1) | Claude | — | not yet |
| `auth/service.py` | Create tenant; issue / revoke / look up keys | #10 (2.1) | Claude | — | not yet |
| `auth/passwords.py`, `auth/users.py`, `cli_users.py` | Password rule and hash; people; the four commands | #59 (WA-b S1) | Claude | Chose the decisions (as recommended) | not yet |

## Database (`app/db/`)

| Module | What it does | Introduced | Implemented by | Owner's role | Can explain |
|---|---|---|---|---|---|
| `db/base.py` | Declarative base, constraint naming convention | #7 (1.5) | Claude | — | not yet |
| `db/session.py` | Engine (pool) and session factories | #7 (1.5) | Claude | — | not yet |
| `db/migrations.py` | Expected Alembic head for readiness | #8 (1.6) | Claude | — | not yet |
| `db/models/tenant.py` | `tenants` table | #7 (1.5) | Claude | — | not yet |
| `db/models/api_key.py` | `api_keys` table | #10 (2.1) | Claude | — | not yet |
| `db/models/ingestion.py` | Batches, documents, versions, jobs, job events; composite FKs; partial unique indexes | #11 (2.2) | Claude | — | not yet |
| ↳ `DocumentChunk` + migration `08c2872510bc` | `document_chunks`: tenant FKs, `UNIQUE (version, chunk_index)`, CHECKs | W2b | Claude | **decisions** K1–K4 chosen (K1 after asking what production does; K2–K4 from recommendations, 2026-12-18); lesson Q9 ✅ (with correction), Q10 ❌ then corrected; plan and tests by Claude; review gate R1 ✅, R2 and R3 partly right with corrections (2026-12-18); **defended** 2026-12-19: D2 (uuid5 IDs) and D3 (write order across S3 and Postgres) restated in own words after the answers were given; D1 (tenant filter in the dedupe query, code-reading) answer given at hint-ladder step 4 | not yet (answers were given) |

## Ingestion (`app/ingestion/`)

| Module | What it does | Introduced | Implemented by | Owner's role | Can explain |
|---|---|---|---|---|---|
| `ingestion/state.py` | Job state machine (allowed transitions) | #11 (2.2) | Claude | — | not yet |
| `ingestion/jobs.py` (except below) | CAS transitions, claims, leases, fencing | #11 (2.2) | Claude | Lesson only (2.2a–c) | not yet |
| ↳ `retry_dead_letter()` | Operator requeue of dead-lettered jobs | #11 (2.2) | Claude (typed) | **design**: expected `DEAD_LETTER` → `QUEUED`, no attempt fence | **yes** |
| `ingestion/extraction/models.py` | `PageText`, `ExtractedDocument`, `ExtractionError` | #12 (W1) | Claude | — | not yet |
| `ingestion/extraction/pdf.py` | pypdf extraction, encrypted/corrupt handling | #12 (W1) | Claude | — | not yet |
| `ingestion/extraction/text.py` | TXT decoding, form feeds as pages | #12 (W1) | Claude | — | not yet |
| `ingestion/extraction/cleaning.py` (except below) | Unicode, hyphenation, whitespace | #12 (W1) | Claude | — | not yet |
| ↳ `find_repeated_lines()` | Header/footer detection | #12 (W1) | Claude (typed) | **spec**: repetition across pages + 4 test cases (refinements by Claude) | not yet |
| `ingestion/extraction/pipeline.py` | Extract → clean → guard; `NO_TEXT_LAYER` | #12 (W1) | Claude | — | not yet |
| `ingestion/chunking/chunker.py` | Recursive, token-aware chunking; overlap; tail rule | W2a | Claude | **spec decisions chosen** from Claude's recommendations (2026-12-17); spec text and tests written by Claude; review gate R1–R3 answered **by Claude** at the owner's request (hint-ladder step 4); **defended** 2026-12-17 (D1, D3 with up-front hints; D2 after a worked example) | not yet (hints were used) |
| `ingestion/chunking/models.py` | `Chunk`, `ChunkingSettings` (validated) | W2a | Claude | as above | not yet |
| `ingestion/chunking/tokenizer.py` | `TokenCounter` protocol, tiktoken `cl100k_base` | W2a | Claude | as above | not yet |
| `ingestion/chunk_store.py` | `chunk_id` (uuid5, D-7); `save_chunks`: delete + insert in the caller's transaction | W2b | Claude | **decisions** K1–K4 chosen (K1 after asking what production does; K2–K4 from recommendations, 2026-12-18); lesson Q9 ✅ (with correction), Q10 ❌ then corrected; plan and tests by Claude; review gate R1 ✅, R2 and R3 partly right with corrections (2026-12-18); **defended** 2026-12-19: D2 (uuid5 IDs) and D3 (write order across S3 and Postgres) restated in own words after the answers were given; D1 (tenant filter in the dedupe query, code-reading) answer given at hint-ladder step 4 | not yet (answers were given) |
| `ingestion/ingest.py` | Checksum dedupe (K2), upload to object storage (K1), extract → chunk → save | W2b | Claude | as above | not yet |
| ↳ `ingest_upload()` (replaced by `ingestion/submission.py` in H2) | API path: duplicate check first (P1), isolated extraction, register in a savepoint, lost race → duplicate | H1 | Claude | **decisions** U1–U6 (lessons L1–L5, 2026-12-19/20) and plan P1–P3 (2026-12-20) chosen, U4 after arguing for `403`; lesson Q1–Q10 recorded honestly in `02-ingestion-concepts.md` (several answers given); plan, tests and code by Claude; review gate 2026-12-20: R1 partly right, R2 ❌ (answer given), R3 ✅ (consequence added); **defended** 2026-12-20: D1 ✅ (code-reading; the owner was right where Claude's premise was wrong), D2 ✅, D3 partly (led to finding F1, fix option A chosen) | partly (R2 answer given) |
| `ingestion/upload.py` | Streaming multipart: byte limit, SHA-256, sniff, temp file always deleted | H1 | Claude | as above | not yet |
| `ingestion/extraction/sniff.py` | Magic-byte type gate (PDF, plain text) | H1 | Claude | as above | not yet |
| `ingestion/extraction/isolated.py` | Parse in a killable, memory-capped child process | H1 | Claude | as above | not yet |
| `ingestion/documents.py` | Tenant-scoped document read (tenant in the `WHERE` clause) | H1 | Claude | as above | not yet |
| `ingestion/embedding/batcher.py` | Greedy batches (items + tokens), full-jitter retries, all-or-nothing, vectors matched by index | W3 | Claude | **decisions** V1–V4 chosen (all recommendations, 2026-12-20); lessons E1–E3 with Q11–Q16 recorded honestly; spec text by Claude at the owner's request after one hint round (hint-ladder step 4), approved by the owner; code and tests by Claude; review gate 2026-12-20: R1 ❌, R2 ❌, R3 answer given (found a missing test, added); defense 2026-12-20: D1 ✅ (code reading), D2 ❌ answer given, D3 ✅ (shared Redis budget; atomicity and token counting added) | partly |
| `ingestion/embedding/openai_provider.py` | OpenAI SDK with retries off (V1), failures classified (V4), `Retry-After` | W3 | Claude | as above | partly |
| `ingestion/embedding/models.py`, `provider.py`, `fake.py` | Types and errors, the provider interface, the deterministic fake | W3 | Claude | as above | partly |
| `ingestion/indexing.py` | `index_version`: embed → upsert → transaction 2 (ACTIVE, SUPERSEDED, current switch) → old points cleaned up; FAILED on error | W4 (S5) | Claude | **decisions** VD2, VD4 and VD5–VD7 (two transactions, FAILED on error, provider setting) chosen from recommendations, 2026-12-21; code and tests by Claude; review gate 2026-12-21: R2 ❌ answer given (found the stuck-`PROCESSING` gap; owner chose to keep it as a known limit until H2); **defended** 2026-12-21: D1 partly (code reading of `_activate`), D2 ❌ answer given (two-store consistency), D3 partly (Celery named; failure modes and controls given) | not yet (answers were given) |
| `ingestion/embedding/factory.py` | `NEXUS_EMBEDDING_PROVIDER` → OpenAI or fake (VD7) | W4 (S5) | Claude | as above | not yet |
| `ingestion/cancellation.py`, CLI `cancel-document` and `restore-document` | Hides a cancelled guide at once, then removes its vectors; restore puts the vectors back before showing it | CG | Claude | **decisions** CG1 (remove before the search) and CG2 (a person marks it) and rules S1 to S4 chosen, all as recommended; lesson count 2 and 5 ✅; review gate R10–R12 answers given; **defended** 2026-12-25: D10 ✅ (small correction), D11 ✅ (two points added), D12 answer given | partly |

## Vector store (`app/vectorstore/`)

| Module | What it does | Introduced | Implemented by | Owner's role | Can explain |
|---|---|---|---|---|---|
| `vectorstore/store.py`, `models.py` | `VectorStore` interface (`query(tenant, …)` builds the filter inside), point and settings types, `VectorStoreUnavailableError` | W4 | Claude | **spec written by the owner** (2026-12-21): inputs, default 5 / max 10, filter inside the search, output fields, empty-result case, test 1; C1, C3–C5 and VD1–VD4 chosen from recommendations; Claude gave C2a/C2b, which results are dropped (C4 a–d) and tests 2–3 (speed rule); lessons VS1–VS3 with Q17–Q22 recorded honestly (Q17 ❌, Q18 mostly, Q19 ✅, Q20 partly, Q21 ❌, Q22 partly); spec text, code and tests by Claude; review gate 2026-12-21: R1 partly (`not_current`, not `version_inactive`), R3 partly (spec test 1 still passes; only the reader test catches it); **defended** 2026-12-21: D1 partly, D2 ❌ answer given, D3 partly | not yet |
| `vectorstore/qdrant.py` | Qdrant via the alias: upsert, scoped delete, tenant-filtered query; outage mapping; idempotent `ensure_collection` (`is_tenant` index) | W4 | Claude | as above (VD1, VD3) | not yet |
| `vectorstore/fake.py` | In-memory store with exact cosine and an outage switch | W4 | Claude | as above | not yet |
| `vectorstore/bootstrap.py` | Setup job (Compose `vector-init`) | W4 | Claude | as above (VD3) | not yet |

## Retrieval (`app/retrieval/`)

| Module | What it does | Introduced | Implemented by | Owner's role | Can explain |
|---|---|---|---|---|---|
| `retrieval/search.py` | Validate → tenant-filtered query → Postgres check → drop and count → keep order | W4 | Claude | **spec written by the owner** (2026-12-21): inputs, default 5 / max 10, filter inside the search, output fields, empty-result case, test 1; C1, C3–C5 and VD1–VD4 chosen from recommendations; Claude gave C2a/C2b, which results are dropped (C4 a–d) and tests 2–3 (speed rule); lessons VS1–VS3 with Q17–Q22 recorded honestly (Q17 ❌, Q18 mostly, Q19 ✅, Q20 partly, Q21 ❌, Q22 partly); spec text, code and tests by Claude; review gate 2026-12-21: R1 partly (`not_current`, not `version_inactive`), R3 partly (spec test 1 still passes; only the reader test catches it); **defended** 2026-12-21: D1 partly, D2 ❌ answer given, D3 partly | partly (owner wrote the spec; R1 and R3 partly) |
| `retrieval/chunks.py` | `PostgresChunkReader`: one SELECT, tenant in the `WHERE` clause, visibility facts | W4 | Claude | as above | not yet |
| `retrieval/models.py` | `SearchResult`, `ChunkRow`, `ChunkReader`, `SearchError`, `MAX_TOP_K` | W4 | Claude | as above | not yet |

## Generation and LLM (`app/generation/`, `app/llm/`, W5a)

| Module | What it does | Introduced | Implemented by | Owner's role | Can explain |
|---|---|---|---|---|---|
| `generation/assembly.py` | Evidence gate → dedupe (SHA-256) → merge neighbours → sort → token budget → `S#` labels; `</source>` neutralised | W5 (S1) | Claude | **spec partly written by the owner** (2026-12-22): evidence threshold τ (A2), the A3 rule, part of A7, B2, B4 and B6; Claude gave the full answers for the rest at the owner's request (speed rule); decisions GD1–GD4a chosen; lessons CA1–CA3 with Q23–Q31 recorded in `05-cited-answers-concepts.md`; spec text, code and tests by Claude; review gate 2026-12-23: R1–R3 ❌ answers given (R3 found the mid-answer 502, owner chose option B: a retryable 503); **defense** 2026-12-23: D1–D3 ❌ answers given at the owner's request | not yet (answers were given) |
| `generation/citations.py` | Parse `[S#]` markers against this request's source map; drop unknown IDs; dedupe the list; `uncited` flag | W5 (S2) | Claude | as above | not yet |
| `generation/models.py` | Assembly settings, `SourceRef`, `AssembledPrompt`, `Citation`, `ParsedAnswer` | W5 (S1–S2) | Claude | as above | not yet |
| `generation/service.py` | `prepare` (validate, embed, search, assemble) and `complete` (model, citation check, degraded flags, timings); error codes | W5 (S4–S5) | Claude | as above | not yet |
| `llm/prompts.py` | System prompt (4 rules), `INSUFFICIENT_EVIDENCE` signal, prompt version | W5 (S1) | Claude | as above | not yet |
| `llm/chain.py` | Fallback chain: before the first token, retryable errors only, 30 s budget, per-event deadlines, closes the provider stream | W5 (S3), R3 | Claude | as above; R3 option B chosen by the owner | not yet |
| `llm/models.py`, `provider.py`, `errors.py` | Events, capabilities, `LLMProvider` interface, HTTP-status → retryable | W5 (S3) | Claude | as above (GD2) | not yet |
| `llm/openai_compatible.py`, `anthropic_provider.py` | Gemini / DeepSeek / OpenAI presets; Claude adapter with server-side refusal fallback | W5 (S3) | Claude | as above (GD1, GD3) | not yet |
| `llm/fake.py`, `factory.py` | Scriptable fake model; settings → provider chain | W5 (S3) | Claude | as above | not yet |
| `api/routes/query.py`, `api/schemas/query.py` | `POST /v1/query` (JSON): refuses unbuilt fields (422), releases the DB connection before the model | W5 (S5) | Claude | as above | not yet |
| `api/dependencies/providers.py` | Lazy token counter, embedding provider and LLM client; the answer service per request | W5 (S5) | Claude | as above | not yet |
| `generation/service.py` `stream()`, `api/sse.py`, SSE part of `api/routes/query.py` | Streamed answers: hold back the insufficient-evidence signal, pings, cancel the model call when the client leaves | W5 (S6) | Claude | build plan approved; review gate 2026-12-23: R4 answer given, R5 partly right; **defended** 2026-12-23: D4 answer given, D5 ✅ | partly: streaming errors yes; heartbeat and hold-back not yet |
| `core/tracing.py` | Langfuse traces: fails open, customer text opt-in, tenant tag on every span | W5 (S7) | Claude | decisions GD4 and GD4a chosen; **defended** 2026-12-23: D6 ✅ | partly: the two switches and what stays visible |
| `tests/live/` | Hand-run smoke test against a real model | W5 (S8) | Claude | model chosen by the owner (`gemini-3.5-flash-lite`) | not yet |

## Evaluation (`app/evaluation/`)

| Module | What it does | Introduced | Implemented by | Owner's role | Can explain |
|---|---|---|---|---|---|
| `evaluation/golden_set.py` | Golden-set format (pydantic) and checker: line-numbered errors, duplicates, unknown or cancelled documents | #17 | Claude | **design decisions**: Claude drafts / owner verifies (E1; the owner-written third was dropped by the owner on 2026-12-24); checker now (E2); starting metrics (E3) | not yet |
| `evaluation/metrics.py` | Recall@k and reciprocal rank for one question, plus the average | EV | Claude | **spec** (owner): MRR position scores and not-found rule, page ranges are hits, unanswerable questions left out; 20/10 split chosen (EV1). Answers given: recall ignores the position, best position counts | not yet |
| `evaluation/corpus.py`, `runner.py`, `scores.py`, `report.py`, CLI `evaluate` | Checks the tenant holds the dataset, asks the questions through the real answer service, counts the scores, writes the report | EV | Claude | glue; score definitions from the evaluation plan (E3) | not yet |
| `evaluation/snapshot.py`, `scripts/build_retrieval_snapshot.py`, `test_retrieval_floor.py` | Saved vectors, and the check that fails when search gets worse | EV | Claude | chose where the vectors live (EV2) and when the check fails (EV3), both as recommended | not yet |
| `evaluation/metrics.py` (`Quote`, `RetrievedText`, `letters_and_digits`), sentence scores in `scores.py` and `report.py` | Scores search by the sentence with the answer, next to the page scores | SR | Claude | **spec**: relaxed matching rule picked by the owner; S1 to S4 chosen, all as recommended; tests 1 to 3 answers given; review gate R13 ❌ then explained, R14 partly right, R15 answer given plus a good point of the owner's own; **defense** D13–D15 answers given (2026-12-26) | not yet |
| `ingestion/failures.py`, migration `b7d2f0c4e816`, `retry_dead_letter` adjusted | Decides what happens after a failure: retry, dead letter or failed | H2 (S1) | Claude | **decisions** H2-1 to H2-4 chosen, all as recommended; approved the separate counter for failed tries, which changes the owner's own `retry_dead_letter` | not yet (R16–R18 given; D16 answered, D17 and D18 mostly given) |
| `ingestion/job_runner.py`, `ingestion/stages.py` | Takes a job, renews the lease, runs one stage (read and cut; embed and index), saves result and progress together | H2 (S2) | Claude | **decisions** H2-1 to H2-4; spec approved | not yet (R16–R18 given; D16 answered, D17 and D18 mostly given) |
| `ingestion/job_queue.py`, `worker/` | Sends a job number to a worker; the worker program with Celery | H2 (S3) | Claude | spec approved, including the *threads* worker type | not yet (R16–R18 given; D16 answered, D17 and D18 mostly given) |
| `ingestion/submission.py`, `api/routes/jobs.py`, `JobSender` | The upload's ticket: save, register, one job; job status; limit of unfinished jobs | H2 (S4) | Claude | spec approved (rules 1–6 and 16 are Claude's text) | not yet (R16–R18 given; D16 answered, D17 and D18 mostly given) |
| `ingestion/sweeper.py`, `ingestion/dead_letter.py`, CLI `dead-jobs` and `retry-job` | Repairs stuck jobs every minute; the dead-letter shelf for operators | H2 (S5) | Claude | spec approved (rules 14 and 15 are Claude's text); **decision** that Redis doesn't count for readiness (2026-12-27, as recommended) | not yet (R16–R18 given; D16 answered, D17 and D18 mostly given) |
| `docker-compose.yml` (two workers, sweeper), `Dockerfile` (tokenizer file, fresh code), Qdrant writes in parts, `test_worker_crashes.py`, upload check on GitHub | Runs everything in containers and proves that crashes lose no file | H2 (S6) | Claude | spec approved (tests 9 and 13) | not yet (R16–R18 given; D16 answered, D17 and D18 mostly given) |
| `Settings.fake_parts`, `warn_about_fake_parts`, new `degraded` values | Every answer made with stand-ins says so | Local v1 (S1) | Claude | **decision** LV1 A (2026-12-28, as recommended); approved the spec | answers given for R19-R21 and D19-D21 (2026-12-28); to practise |
| `README.md`, `docs/development.md`, `tests/unit/test_documents.py` | Short README with proven claims only, C4 picture, and the test that guards names and links | Local v1 (S2) | Claude | **decisions** LV2 A, LV3 A (2026-12-28, as recommended); sorted claims into proven/planned (Q36) | answers given for R19-R21 and D19-D21 (2026-12-28); to practise |
| `docs/test-summary.md`, "Built or planned?" notes on nine design pages | Tests by risk with a "not checked" column; old plans marked as plans | Local v1 (S3) | Claude | **decision** LV4 A (2026-12-28, as recommended) | answers given for R19-R21 and D19-D21 (2026-12-28); to practise |
| README "Try it" and "If it doesn't work" | Tried from a fresh copy with real services | Local v1 (S4) | Claude (first run); owner's own run open | **decision** LV1 A (2026-12-28, as recommended) | answers given for R19-R21 and D19-D21 (2026-12-28); to practise |
| `list_documents`, `list_api_keys` and their commands | Show an operator the numbers needed to cancel a guide or block a key | l3-8 (S1) | Claude | **decisions** HD2 A, HD5 A (2026-12-29, as recommended); approved the spec | answers given for R22-R24 and D22-D24 (2026-12-29); to practise |
| [Handover page](../handover.md) | What an operator sees, does, and how they know that it worked; limits; pilot plan with two scores and a stop rule | l3-8 (S2) | Claude (text and rehearsal) | **decisions** HD1 A, HD3 A (2026-12-29, as recommended); approved the spec | answers given for R22-R24 and D22-D24 (2026-12-29); to practise |
| [Demo script](../demo-script.md) and [saved run](../demo-saved-run.md) | Five minutes with two real guides; what to do when it fails | l3-8 (S3) | Claude (text and technical rehearsal); owner's rehearsal open | **decision** HD4 A (2026-12-29, as recommended); approved the spec | answers given for R22-R24 and D22-D24 (2026-12-29); to practise |
| `log_answer_failure`, `AnswerError.reason` | The operator's log says why an answer failed; the customer sees only the code | l3-8 | Claude | **decision** "Add the log line" (2026-12-29, as recommended) | answer given for D22 (2026-12-29); to practise |
| `scripts/ask.py` | One question from the terminal, a structured answer; the key comes from the environment | after l3-8 | Claude | **asked for it** and set the behaviour (2026-12-29): question as argument, key from the environment, structured answer | not yet |

## Scripts and datasets

| Module | What it does | Introduced | Implemented by | Owner's role | Can explain |
|---|---|---|---|---|---|
| `scripts/fetch_faa_dataset.py` | Download or (`--offline`) check the FAA PDFs; pin and verify SHA-256 | #15, #17, PR F | Claude | **decisions**: FAA dataset; browser download + offline mode instead of disguising the script; browser file names + any-folder paths (PR F). **Ran it** on the real files (5/5 pinned). | not yet |

## Storage (`app/storage/`)

| Module | What it does | Introduced | Implemented by | Owner's role | Can explain |
|---|---|---|---|---|---|
| `storage/s3.py` | boto3 client, `ensure_bucket` | #8 (1.6) | Claude | — | not yet |
| `storage/bootstrap.py` | One-off bucket creation job | #8 (1.6) | Claude | — | not yet |

## Summary

| Status | Modules |
|---|---|
| Owner can explain (`yes`) | 1 function (`retry_dead_letter`) |
| `partly` | 6 rows (H1 upload route and `ingest_upload`; W3 batcher, provider and types; W4 `retrieval/search.py`) |
| `not yet` | 67 rows |
| Owner-specified or owner-designed | 2 functions; W5 spec **partly written by the owner** (τ, A3, part of A7, B2, B4, B6; the rest given by Claude); W4 search spec **written by the owner** (with C2 and C4 answers and tests 2–3 given by Claude); W2 chunker spec *decisions chosen* by the owner from recommendations (not owner-written) |
