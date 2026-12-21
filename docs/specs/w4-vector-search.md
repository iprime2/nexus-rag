# W4 vector search spec (search query and tenant filter)

- **Status:** Approved by the owner (2026-12-21)
- **Authorship:** the **owner** specified the inputs, the default and maximum result count, the filter inside the search, the output fields, the empty-result edge case and test 1; the owner **chose** C1, C3, C4 and C5 and decisions VD1–VD4 from Claude's recommendations. Claude gave the answers to C2a/C2b (score, order), which results the Postgres check drops (C4 a–d) and tests 2–3 after two hint rounds (speed rule). Claude wrote the text. See [ownership.md](../learning/ownership.md).
- **Code:** `app/retrieval/` (search), `app/vectorstore/` (Qdrant), `app/ingestion/indexing.py` (S5) · **Tests:** `tests/unit/retrieval/`, `tests/unit/vectorstore/`, `tests/integration/test_search.py`, `tests/integration/test_qdrant_store.py`, `tests/integration/test_indexing.py`
- **Lessons:** [04-vector-search-concepts.md](../learning/04-vector-search-concepts.md) (VS1–VS3, Q17–Q22)

## 1. Purpose
Turn a question's vector into the chunks **this tenant** may see, best match first, with everything W5 needs to cite them. Embedding the question (W3), writing the answer (W5) and keyword search (H4) are **not** this function's job.

**These must always hold:**
1. A result never belongs to another tenant, whatever the caller passes.
2. Only chunks of a document's **current, active** version are returned.
3. An outage is an **error**, never an empty list.
4. Search never writes: no deletes, no updates.

## 2. Signature
```python
async def search(
    tenant: TenantContext,          # required; from the API key, never from request input
    vector: Sequence[float],        # the question's embedding, length = embedding_dimensions
    *,
    top_k: int = 5,                 # 1..10
) -> list[SearchResult]
```
`search` uses a `VectorStore` (Qdrant in production, an in-memory fake in unit tests) and a Postgres session. The tenant filter is built **inside** `VectorStore.query(tenant, vector, limit)`; the method has no other way to pass a filter (C3).

## 3. Output
`list[SearchResult]`, **highest score first** (C2b), at most `top_k` items. Each result (C2, C2a):

| Field | From |
|---|---|
| `chunk_id` (`id`), `document_id`, `document_version_id`, `chunk_index` | Postgres `document_chunks` |
| `content` (the chunk text), `page_start`, `page_end`, `section_path` | Postgres `document_chunks` |
| `title` | Postgres `documents` |
| `score` | Qdrant: cosine similarity, higher = closer (W5 uses it for "insufficient evidence") |

No `tenant_id`: the caller already knows its own tenant.

## 4. Rules
1. **Validate first.** `top_k` outside 1–10 → `SearchError("INVALID_TOP_K")` (→ 422). `len(vector) != embedding_dimensions` → `ValueError` (a bug in our own code → 500). Neither calls Qdrant.
2. **Tenant filter inside the search.** Qdrant gets `must: tenant_id == tenant.tenant_id` and `limit = top_k`; the payload index on `tenant_id` is the tenant key (VD3), so HNSW only walks that tenant's points.
3. **Postgres check (hydration).** Fetch the returned IDs in one query and keep a chunk only if: same tenant, its version is the document's `current_version_id` and `ACTIVE`, and the document is `ACTIVE` and not deleted. **Drop** everything else (C4 a–d): another tenant, an old version, a deleted document, an ID Postgres doesn't have.
4. **Dropped results** are counted by reason and logged (`search.dropped`, with counts only, no text). Search does **not** delete them from Qdrant and does **not** search again to fill the gap (C4): it returns fewer results.
5. **Order** is Qdrant's score order, kept after the check.

## 5. Edge cases
| Case | Result |
|---|---|
| Tenant has no documents, or no indexed ones | `[]` (a real "nothing found", not an error) |
| Fewer matches than `top_k` | Fewer results |
| Every returned point is dropped by the check | `[]`, with the drops logged |
| Two results with the same score | Both kept; order between them is whatever Qdrant returned |

## 6. Errors (C5)
| Case | Raised | HTTP (W5 API) |
|---|---|---|
| Qdrant unreachable, timed out or 5xx | `SearchError("VECTOR_STORE_UNAVAILABLE")` | 503 |
| Postgres unreachable during the check | the database error propagates; nothing is returned (fail closed) | 503 |
| `top_k` outside 1–10 | `SearchError("INVALID_TOP_K")` | 422 |
| Vector of the wrong length | `ValueError` | 500 (a bug) |

## 7. Spec tests
| # | Given | When | Then |
|---|---|---|---|
| 1 | Tenant A has a chunk about "engine oil", tenant B a chunk about "tyre pressure" | **B** searches with a vector close to "engine oil" | No result belongs to A (B may get its own "tyre pressure" chunk, with a low score) *(owner: "returns 0 because the engine-oil vector belongs to A"; corrected: B's own chunks can still come back)* |
| 2 | Document D has V1 and V2 points in Qdrant, V2 is current | The tenant searches with a vector close to both | Only V2's chunks come back; V1's are dropped by the Postgres check, even though their points still exist *(owner: "V1 data is deleted"; corrected: search drops, never deletes)* |
| 3 | Qdrant is unreachable | The tenant searches | `SearchError("VECTOR_STORE_UNAVAILABLE")`, not `[]`; Postgres is not queried *(answer given)* |
| 4 | Any tenant | `top_k = 0` or `11` | `INVALID_TOP_K`, Qdrant not called |
| 5 | Qdrant returns an ID Postgres doesn't have | The tenant searches | The ID is dropped and counted; the point is **not** deleted |
| 6 | Three matching chunks with scores 0.9, 0.7, 0.8 | The tenant searches | Results in order 0.9, 0.8, 0.7, each with title, pages and score |
| 7 | A tenant with no documents | It searches | `[]`, no error |

Tests 1–3 run against **real Qdrant and Postgres** as integration tests too (they prove the filter and the check in the real stores, not just in the fake).

## 8. Known limits (v1)
- ANN is approximate: a true top-k chunk is occasionally missed (measured later as recall@k in EV).
- No refill after drops; drops should be rare (old versions are deleted after a switch, VD4).
- Dense search only: keyword search and fusion come in H4.
- Isolation is per **tenant**; per-user document permissions (ACL) are deferred to Phase 5 (ADR-0013).
- Indexing runs inline (S5, decisions VD5–VD7) until H2 moves it to workers: an upload's answer waits for embedding, which with retries can take minutes in the worst case.
- **Stuck `PROCESSING` version** (review gate R2, owner chose "known limit until H2", 2026-12-21). A process killed between the two transactions, or a Postgres error in transaction 2 after the points are written, leaves the version `PROCESSING`: its points are never returned (not current), but re-uploading the file answers "duplicate". H2's job rows and sweeper retry it automatically. Until then an operator marks it `FAILED`, then the file can be uploaded again:
  ```sql
  UPDATE document_versions SET status = 'FAILED'
  WHERE tenant_id = :tenant_id AND id = :version_id AND status = 'PROCESSING';
  ```
- If a re-index produces fewer chunks, points with a higher `chunk_index` stay in Qdrant. Search drops them (no Postgres row), but they can take top-k slots. The planned fix is "delete points with `chunk_index >= chunk_count`" (ingestion-workflow §5).
