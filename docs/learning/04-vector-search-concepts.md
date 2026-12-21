# Phase 3: vector search and Qdrant (W4, tracker l3-3)

Notes for revision. The lessons happen in chat first; this file keeps what was taught and the honest results of the check questions.

## Where W4 sits
- **Ingest:** extract (W1) → chunk (W2) → embed (W3) → **store vectors in Qdrant (W4)**
- **Query:** embed the question → **search with the tenant filter (W4)** → fetch text from Postgres → prompt (W5)

Design: [ADR-0003](../adr/0003-qdrant-for-vectors-postgres-for-text.md) (Qdrant for vectors, Postgres for text), [ADR-0008](../adr/0008-tenant-isolation-strategy.md) (shared collection + mandatory tenant filter).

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

## Check-question results (honest record)
| Q | Topic | Result |
|---|---|---|
| Q17 | Where do (a) the vector, (b) `tenant_id`, (c) chunk text, (d) `uuid5("V:3")` go? | ❌ restated the data model correctly but put all four in the payload; answer given: (a) vector, (b) payload, (c) not in Qdrant (Postgres), (d) point id |
| Q18 | HNSW misses a true #3: bug? what to change? | Mostly ✅: approximate by design, higher `ef` gives better recall. Added: it costs speed, and "often" must be measured as recall@k against exact search |

## Interview questions
- **"Why a vector database instead of a loop over vectors?"** Exact search grows with the corpus; HNSW makes search a few hundred comparisons, trading a little recall for speed.
- **"Why is the chunk text not in Qdrant?"** One source of truth: Postgres holds the text and decides visibility, so every search result is re-checked when the text is fetched.
- **"How do you know your ANN index is good enough?"** Run the eval questions with exact search and with HNSW, and compare recall@k; tune `ef` until the gap is acceptable at the latency target.

More interview questions from outside sources: [rag-interview-questions.md](rag-interview-questions.md).
