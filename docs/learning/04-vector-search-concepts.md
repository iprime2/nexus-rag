# Phase 3: vector search and Qdrant (W4, tracker l3-3)

Notes for revision. The lessons happen in chat first; this file keeps what was taught and the honest results of the check questions.

## Where W4 sits
- **Ingest:** extract (W1) → chunk (W2) → embed (W3) → **store vectors in Qdrant (W4)**
- **Query:** embed the question → **search with the tenant filter (W4)** → fetch text from Postgres → prompt (W5)

Design: [ADR-0003](../adr/0003-qdrant-for-vectors-postgres-for-text.md) (Qdrant for vectors, Postgres for text), [ADR-0008](../adr/0008-tenant-isolation-strategy.md) (shared collection + mandatory tenant filter).

## Owner decisions (VD1–VD4, 2026-12-21: the owner took all recommendations)
| # | Decision | Chosen | Why | Rejected alternative |
|---|---|---|---|---|
| VD1 | Qdrant client | Official `qdrant-client` 1.20.1 (matches server 1.20.2) | Typed, async, maintained; the expected tool. Cost: a new dependency with `grpcio`, `protobuf`, `numpy`, `portalocker`, `urllib3` | Own thin client over `httpx`: no new dependency, but we own ~5 calls and their models |
| VD2 | Where indexing runs | Inside the ingest job after chunking: `CHUNKED → EMBEDDING → INDEXING → COMPLETED` | The states exist; H2 later moves the same stages to workers unchanged | A separate manual `index` command: documents unsearchable until someone runs it |
| VD3 | Collection, tenant index and alias setup | An idempotent setup command, run like a migration; readiness fails if the alias is missing | Explicit and repeatable | Create on first write: races, and a typo silently creates an empty collection |
| VD4 | Old version's points | Search always drops non-current versions, **and** V1's points are deleted right after the switch (failure logged, left for a later cleanup) | Correct search either way, and no build-up of dead points | Only drop at search time, clean up in a later job |

### Build decisions VD5–VD7 (S5, 2026-12-21: the owner took all recommendations)
Asked during the build of S5 (indexing inside ingest), because there is no job system until H2. In chat they were labelled E1–E3; renamed VD5–VD7 in the docs because E1–E3 already names the W3 lessons.

| # | Decision | Chosen | Why | Rejected alternative |
|---|---|---|---|---|
| VD5 | Transaction shape | **Two transactions**: chunks commit as `PROCESSING` → embed and upsert with no transaction open → a short completion transaction (`ACTIVE`, old version `SUPERSEDED`, `current_version_id` switched) | Embedding can take tens of seconds; holding a pooled connection that long repeats finding F1, and an open INSERT holds the duplicate-check lock | One transaction around everything: simpler, but blocks the pool and racing uploads |
| VD6 | What a failure leaves | Version **`FAILED`**, its points deleted best effort, 503 when a later retry can work (500 when it needs a fix). `FAILED` is not "already uploaded", so **uploading again is the retry**. A re-index of an `ACTIVE` version that fails leaves it `ACTIVE` | Nothing stuck half-done; the user has a retry path | Leave it `PROCESSING`: a re-upload answers "duplicate", so a separate reindex command is needed |
| VD7 | Embedding provider choice | Setting `NEXUS_EMBEDDING_PROVIDER=openai\|fake`, default `openai`; production refuses `fake` and refuses to start without the key | A missing key must be loud, never quietly useless vectors | Infer from the key: a missing key in production would silently switch to fake vectors |

## VS1: why a vector database, and what it stores
**Exact search** compares the question with every chunk: 1,000,000 chunks × 1,536 numbers ≈ 1.5 billion multiply-adds per question. Work grows in step with the corpus.

**ANN (approximate nearest neighbour) with HNSW** (Hierarchical Navigable Small World): a layered graph where each vector links to about `m` (16) neighbours. Search starts at the top layer, hops greedily towards the question, drops a layer, and at the bottom keeps the best `ef` candidates. A few hundred comparisons instead of a million.

The trade: it is **approximate**. It sometimes misses a true top-k chunk. Higher `ef` → better recall, slower search.

| Qdrant term | Like… | NexusRAG |
|---|---|---|
| Collection | a table with a fixed vector size | `chunks__text-embedding-3-small__v1`, 1,536 numbers, cosine distance |
| Point `id` | primary key | chunk ID `uuid5(version_id:chunk_index)` from W2: a retry overwrites, never duplicates |
| Point `vector` | the indexed column | the 1,536 numbers from W3 |
| Point `payload` | JSON fields to filter on | `tenant_id`, `document_id`, `document_version_id`, `chunk_index`, … |
| (not in Qdrant) | — | chunk text: Postgres only, fetched by ID after the search |

Alternatives: pgvector (one database, but weaker filtered search and vector load shared with the app database), Weaviate or Milvus (heavier than needed).

## VS2: the tenant filter (ADR-0008)
One shared collection for all tenants. Three naive approaches and why they break:

| Naive approach | Why it breaks |
|---|---|
| Filter after searching (global top 5, then drop other tenants) | A big tenant fills the top 5; a small tenant gets nothing even though its answer exists |
| `tenant_id` from the request body or prompt | Anyone can type another tenant's ID: a cross-tenant leak |
| Every caller remembers to add the filter | One forgotten call is a leak, and no test fails |

The fix, four layers: (1) the filter runs **inside** the search (payload index on `tenant_id` marked as the tenant key, so the graph walk only visits that tenant's points); (2) the tenant comes from the API key (`TenantContext`), never from input or the model; (3) `VectorStore.search(tenant, …)` requires the tenant and builds the filter itself; (4) Postgres re-checks tenant, current version and deletion when it fetches the text.

Alternatives: a collection per tenant (strong isolation, heavy with thousands of tenants), an instance per tenant (enterprise only).

## VS3: idempotent indexing and two-store consistency (ADR-0003)
Postgres and Qdrant can't share one transaction. Rule: **Postgres is the authority**; Qdrant is a derived index that can be rebuilt.

| Story | Naive approach | What breaks | Fix |
|---|---|---|---|
| Crash after 60 of 100 points, retry | Random point IDs (`uuid4()`) | Duplicates: the same chunk twice in the top 5 | Fixed IDs `uuid5(version:index)`: a retry overwrites |
| V2 replaces V1 | Delete V1's points, then write V2's | A crash in between and the document vanishes from search | Write V2, then mark it current in Postgres; search drops non-current versions; clean V1 up later |
| Qdrant down during search | Return `[]` | Looks like "no relevant information": the outage is hidden | Raise → 503, log, readiness fails; indexing fails with a retryable error |

Pattern: idempotent write + one authority + a check on every read.

## How the code works (built 2026-12-21, PR #40)

### Indexing: a version becomes searchable (S5)
```mermaid
flowchart TD
    A[ingest: extract, chunk, save chunks, version PROCESSING] --> B[transaction 1: commit]
    B --> C{transaction still open?}
    C -- yes --> X[RuntimeError: commit first, VD5]
    C -- no --> D[embed_chunks: W3 batcher, no connection held]
    D -- EmbeddingError --> F[version FAILED, points deleted best effort, VD6]
    D --> E[upsert one point per chunk, id = chunk id]
    E -- Qdrant down --> F
    E --> G[transaction 2: lock document, then version]
    G -- document deleted or version FAILED --> F
    G --> H[version ACTIVE, old version SUPERSEDED, current_version_id switched]
    H --> I[delete old version's points: failure only logged, VD4]
    F --> J[IndexingError: 503 if retryable, else 500]
```

### Search: a question vector becomes this tenant's chunks (S4)
```mermaid
flowchart TD
    Q[search: tenant from the API key, vector, top_k] --> V{1 <= top_k <= 10 and right length?}
    V -- no --> R[INVALID_TOP_K 422 / ValueError]
    V -- yes --> S[store.query: tenant filter built inside, limit top_k]
    S -- Qdrant down --> U[VECTOR_STORE_UNAVAILABLE 503, never an empty list]
    S -- no hits --> N[return an empty list, Postgres not asked]
    S --> P[one SELECT: rows for these IDs AND this tenant]
    P --> L[keep score order; drop not_found, document_inactive, not_current, version_inactive]
    L --> O[log search.dropped counts; return results, no refill]
```

| File | Role |
|---|---|
| `app/vectorstore/models.py`, `store.py` | `VectorPoint`, `ScoredPoint`, settings, `VectorStoreUnavailableError`; the `VectorStore` interface. `query(tenant, vector, limit)` has no filter argument: the tenant filter can only be built inside |
| `app/vectorstore/qdrant.py` | Qdrant through the alias: upsert (`wait=True`), scoped delete, filtered query; maps outages (5xx, 404, 408, 429, timeouts) to `VectorStoreUnavailableError`, re-raises other 4xx (bugs). `ensure_collection`: idempotent setup with the `is_tenant` payload index (VD3) |
| `app/vectorstore/fake.py` | In-memory store with exact cosine and an `unavailable` switch, for unit tests |
| `app/vectorstore/bootstrap.py` | `python -m app.vectorstore.bootstrap`: the setup job (Compose service `vector-init`) |
| `app/core/readiness.py` | Qdrant is "ready" only if the alias exists |
| `app/retrieval/search.py` | The owner's spec: validate, query, Postgres check, drop and count, keep order |
| `app/retrieval/chunks.py` | `PostgresChunkReader`: one SELECT with the tenant in the WHERE clause, returns visibility facts |
| `app/ingestion/indexing.py` | `index_version`: embed → upsert → activate → clean up, or mark FAILED (VD5, VD6) |
| `app/ingestion/embedding/factory.py`, `core/config.py` | `NEXUS_EMBEDDING_PROVIDER`; production refuses `fake` and needs the key (VD7) |
| `app/api/routes/documents.py`, `app/cli.py` | Upload and `ingest` call `index_version` after their commit; `search` CLI takes the tenant from an API key typed at a hidden prompt |

**Why the two stores can disagree safely:** Postgres is the only authority. Qdrant may hold points of a FAILED, SUPERSEDED or half-written version, but search re-checks every hit against Postgres (tenant, current version, ACTIVE), so those points are never returned. Point IDs are chunk IDs, so any retry overwrites instead of adding.

**New dependency:** `qdrant-client` 1.20.1 (VD1), with `grpcio`, `protobuf`, `numpy`, `portalocker` and `h2`.

### What breaks if it's done wrong (and the test that proves it isn't)
| Mistake | Effect | Test |
|---|---|---|
| Filter after the search, or filter missing | tenant B sees A's chunks, or gets fewer than top_k | `test_query_returns_only_the_tenants_points_best_first`, `test_tenant_b_never_gets_tenant_a_points`, spec test 1 (unit and real Qdrant); planted bug caught |
| Outage swallowed as `[]` | "no answer found" while Qdrant is down; nobody is alerted | spec test 3 (unit and real Qdrant); planted bug caught |
| Postgres check skipped | old, deleted or failed versions show up in answers | spec tests 2 and 5, drop-reason tests; planted bug caught (5 failures) |
| Tenant missing from the Postgres query | a guessed chunk ID would read another tenant's row | `test_reader_never_returns_another_tenants_row` |
| Random point IDs | every retry adds duplicate points (160 instead of 100, Q21) | `test_writing_a_point_again_overwrites_it`, `test_retry_overwrites_and_delete_version_is_scoped`, `test_indexing_twice_writes_the_same_points` |
| Embedding inside an open transaction | connection pool starved, racing uploads blocked (VD5) | `test_index_version_refuses_an_open_transaction`; planted bug caught |
| Failure marks a live version FAILED | a working document disappears from search | `test_a_failed_reindex_keeps_an_active_version_searchable`; planted bug caught |
| Old version never SUPERSEDED | two versions look live | `test_a_new_version_supersedes_the_old_one_and_removes_its_points`; planted bug caught |
| Cleanup failure aborts the switch | a good new version stays unsearchable | `test_old_points_left_by_a_failed_cleanup_are_never_returned`; planted bug caught |
| Bad key reported as "try later" | clients retry forever on a config error | `test_an_embedding_failure_marks_failed_and_writes_no_points`; planted bug caught |
| Deleted document activated | a deleted document comes back | `test_a_deleted_document_is_not_activated`; planted bug caught |
| Fake vectors in production | search silently useless | `test_the_fake_embedding_provider_is_refused_in_production` |

## Review gate (PR #40, 2026-12-21)
| # | Question | Owner's answer | Result |
|---|---|---|---|
| R1 | Predict: hits c1 0.9, c2 0.8 (version SUPERSEDED), c3 0.7, top_k 3 | Found the validation loop; reason "version_inactive" | **Partly.** Returns `[c1, c3]` in that order, logs `search.dropped not_current=1` (counts only), no refill. `_drop_reason` checks `document_inactive`, then `not_current`, then `version_inactive`; a SUPERSEDED version is no longer current, so the first matching reason is `not_current` |
| R2 | What if Postgres fails in transaction 2 after the points are written? | "index.cleanup_failed"; "it retries itself" | ❌ **answer given.** The database error is not caught (`index_version` catches only `EmbeddingError` and `VectorStoreUnavailableError`), so the API answers 500 and `_mark_failed` never runs. The version stays `PROCESSING`; its points stay in Qdrant but are never returned (not current, not ACTIVE). A re-upload answers "duplicate" because `PROCESSING` counts as live: the version is stuck. Nothing retries by itself yet: that is H2's sweeper (the owner's instinct matches the production design) |
| R3 | Code reading: drop `tenant_id == …` from `PostgresChunkReader.fetch`; does spec test 1 still pass? | "you will get the data for other users" | **Partly.** The reader *would* return another tenant's row if given its ID, but spec test 1 **still passes**: Qdrant's tenant filter means B's search never produces A's IDs. Only `test_reader_never_returns_another_tenants_row` (B's tenant, A's chunk ID, straight to the reader) catches it. Lesson: an end-to-end test can't see a broken inner layer while another layer covers it, so each isolation layer needs its own test |

**Follow-up decision (R2), 2026-12-21:** the owner chose **option A**: keep the stuck-`PROCESSING` case as a documented known limit with an operator fix (spec §8), because no inline fix can mark the version `FAILED` while Postgres itself is down, and H2's sweeper replaces inline indexing two steps later. Rejected: B (best-effort `_mark_failed` on any error: rarely helps during a real outage) and C (treat old `PROCESSING` versions as stale: changes H1's duplicate rule, overlaps with H2).

## Defend the PR (PR #40, 2026-12-21)
| # | Question | Owner's answer | Result |
|---|---|---|---|
| D1 | Code reading: `_activate` when the CLI re-indexes V1, already ACTIVE and current | `_activate` returns the previous version ID; it compares `previous` with the incoming `version_id` | **Partly.** Right that it returns the previous ID (here V1 itself). Missing the consequences: `previous == version_id`, so **no version is SUPERSEDED**, `superseded` is `None` and **no points are deleted**. V1 stays ACTIVE and current with freshly overwritten points |
| D2 | "Qdrant and Postgres share no transaction: how do you keep them consistent?" | Asked for the answer | ❌ **answer given** (below) |
| D3 | "Uploads wait for embedding: what breaks at 1,000 at once, and your plan?" | Batching, plus background jobs with Celery | **Partly.** Background jobs are the core of the plan. Missing: what breaks (held workers, HTTP timeouts, the provider's tokens-per-minute limit) and the controls around the queue (below) |

### D2 answer: consistency without a shared transaction
**Definition.** Postgres is the **single source of truth**; Qdrant is a **derived index** that may briefly lag or hold extra points. Consistency comes from four rules, with no distributed transaction (two-phase commit):
1. **Write order:** chunks commit in Postgres first; points are written next; the version becomes ACTIVE (searchable) only after its points exist.
2. **Idempotent writes:** point ID = chunk ID = `uuid5(version_id:chunk_index)`, so any retry overwrites instead of adding.
3. **Check on every read:** each Qdrant hit is checked in Postgres (this tenant, current version, ACTIVE); anything else is dropped. Extra or stale points are therefore harmless.
4. **Cleanup is best effort:** deleting old points may fail without harm (rule 3 hides them); a failed version is marked FAILED and rebuilt by uploading again.

**In simple words:** Qdrant is a library's card index, built for finding books fast. Postgres is the register of which books are really on the shelf. The card index may still hold a card for a book that was removed, but the librarian checks the register before handing anything out, so no one ever gets a removed book. Writing a card again with the same number replaces the old card instead of adding a second one.

**Interview one-liner:** "Postgres is the authority, Qdrant is a rebuildable index: writes are ordered and idempotent, and every read is verified against Postgres, so the two may disagree for a moment but users never see the difference."

### D3 answer: 1,000 uploads while uploads wait for embedding
| What breaks | Why |
|---|---|
| The API stops answering | each upload holds an API worker for seconds to minutes; searches and health checks queue behind them |
| Clients time out and retry | a load balancer cuts requests at ~60 s; the server keeps working, the client retries (deduplicated by checksum, but the stuck-`PROCESSING` gap from R2 grows) |
| 429 storms from the provider | ~7.5 M tokens at, say, 1 M tokens/minute need ≥ 7.5 minutes whatever we do; 1,000 requests retrying on their own make it worse (thundering herd) |

**Plan (H2, `ingestion-workflow.md` §6):** the upload stores the file and answers **202** with a job ID at once → **Celery workers** pull jobs at a fixed concurrency → a **shared Redis token bucket** (tokens and requests per minute) plus a shared cooldown after a 429 → **admission control** (per-tenant cap on jobs in flight → 429 with `Retry-After`) → a **sweeper** retries stuck or `RETRY_PENDING` jobs (closes the R2 gap). Batching (W3) still helps by cutting requests, but not total tokens: the provider limit is the expected bottleneck, to be measured in Phase 7, not claimed.

## Check-question results (honest record)
| Q | Topic | Result |
|---|---|---|
| Q17 | Where do (a) the vector, (b) `tenant_id`, (c) chunk text, (d) `uuid5("V:3")` go? | ❌ restated the data model correctly but put all four in the payload; answer given: (a) vector, (b) payload, (c) not in Qdrant (Postgres), (d) point id |
| Q18 | HNSW misses a true #3: bug? what to change? | Mostly ✅: approximate by design, higher `ef` gives better recall. Added: it costs speed, and "often" must be measured as recall@k against exact search |
| Q19 | B has 3 relevant chunks, A has 1,000 closer ones, top 5: filter after vs inside the search | ✅ (a) 0, (b) B's 3 (plus up to 2 less relevant B chunks if B has more) |
| Q20 | Find the bugs in `store.search(vector, filter={"tenant_id": body["tenant_id"]})` | Partly: saw that the tenant comes from the request body, but didn't name the risk; answer given: (1) a caller can send another tenant's ID (leak), (2) the filter is optional, so a call without it searches every tenant. Fix: `search(tenant: TenantContext, …)` builds the filter itself |
| Q21 | 100-chunk version crashes after 60 points; retry writes all 100: points with fixed IDs / with `uuid4()` | ❌ mixed up a retry of the same version with a new version; answer given: 100 (60 overwritten + 40 new) / 160 (60 + 100) |
| Q22 | Qdrant down: X returns `[]`, Y raises → 503. What does the user see; why is X dangerous? | Partly: described Y's fix; answer given: X shows a normal-looking "couldn't find it" answer, no error, no alert, so the outage is invisible to operations; Y shows "search unavailable, try again" and fires alerts |

## Interview questions
- **"Why a vector database instead of a loop over vectors?"** Exact search grows with the corpus; HNSW makes search a few hundred comparisons, trading a little recall for speed.
- **"Why is the chunk text not in Qdrant?"** One source of truth: Postgres holds the text and decides visibility, so every search result is re-checked when the text is fetched.
- **"How do you know your ANN index is good enough?"** Run the eval questions with exact search and with HNSW, and compare recall@k; tune `ef` until the gap is acceptable at the latency target.

More interview questions from outside sources: [rag-interview-questions.md](rag-interview-questions.md).
