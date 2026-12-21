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

### Build decisions E1–E3 (S5, 2026-12-21: the owner took all recommendations)
Asked during the build of S5 (indexing inside ingest), because there is no job system until H2.

| # | Decision | Chosen | Why | Rejected alternative |
|---|---|---|---|---|
| E1 | Transaction shape | **Two transactions**: chunks commit as `PROCESSING` → embed and upsert with no transaction open → a short completion transaction (`ACTIVE`, old version `SUPERSEDED`, `current_version_id` switched) | Embedding can take tens of seconds; holding a pooled connection that long repeats finding F1, and an open INSERT holds the duplicate-check lock | One transaction around everything: simpler, but blocks the pool and racing uploads |
| E2 | What a failure leaves | Version **`FAILED`**, its points deleted best effort, 503 when a later retry can work (500 when it needs a fix). `FAILED` is not "already uploaded", so **uploading again is the retry**. A re-index of an `ACTIVE` version that fails leaves it `ACTIVE` | Nothing stuck half-done; the user has a retry path | Leave it `PROCESSING`: a re-upload answers "duplicate", so a separate reindex command is needed |
| E3 | Embedding provider choice | Setting `NEXUS_EMBEDDING_PROVIDER=openai\|fake`, default `openai`; production refuses `fake` and refuses to start without the key | A missing key must be loud, never quietly useless vectors | Infer from the key: a missing key in production would silently switch to fake vectors |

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
