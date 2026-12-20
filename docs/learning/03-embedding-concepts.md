# Embeddings: concepts and interview prep (W3)

W3 (walking-skeleton step 3) turns every chunk into a vector, in batches, surviving provider rate limits. Lessons in chat on 2026-12-20 (E1–E3, Q11–Q16). The batcher is **core logic**: its spec comes from the owner (`CLAUDE.md` ownership rules).

## Where W3 sits
| Step | What happens | Built in |
|---|---|---|
| Upload → extract → chunk | A PDF becomes chunks of about 500 tokens, each with an exact `token_count` | W1, W2, H1 |
| **Embed** | Each chunk becomes a vector of 1,536 numbers (`text-embedding-3-small`, requirement A-11) | **W3** |
| Index | Vectors go to Qdrant with the tenant | W4 |
| Ask | The question is embedded with the **same model**; nearest chunks → cited answer | W5 |

## Owner decisions (V1–V4, 2026-12-20: the owner took all recommendations)
| # | Question | Decision | Why |
|---|---|---|---|
| V1 | Who retries? | **Only our code**: the OpenAI SDK client gets `max_retries=0` | One retry layer: every retry logged and testable with the fake; no hidden ×3 multiplier (Q16) |
| V2 | Batch limits | **≤ 256 chunks and ≤ 50,000 tokens per batch**, both in config; startup fails unless `batch_max_tokens ≥ chunk_size` | 256 is the approved design (`system-design.md`); 50,000 tokens ≈ 100 default chunks per call (a 270,000-token manual ≈ 6 calls); the startup check is the Q14 rule |
| V3 | Retry numbers | **5 attempts, base 1 s, cap 16 s, 30 s timeout per request**, full jitter; respect `Retry-After` | At most about 15 s of sleeping per batch: rides out a burst, still surfaces a real outage |
| V4 | What to retry | **429, 5xx, timeouts, dropped connections**; fail fast on 400/401/403/404 | Retrying a configuration error only hides it |

Not load-tested: these numbers are starting points, revisited with measurements in Phase 7.

## E1: what an embedding is
- A model maps text to a fixed-length vector; similar meaning → nearby vectors, even with no shared words ("air out of the brakes" ≈ "bleed each hydraulic line"). That is why RAG uses embeddings; keyword search still matters for exact codes and part numbers (hybrid search, H4).
- Opposite of a hash: SHA-256 of two near-identical texts is unrelated; their embeddings are close.
- **Cosine similarity** = `(a · b) / (|a| × |b|)`: the angle, not the length. OpenAI vectors have length 1, so cosine = dot product and gives the same ranking as straight-line distance.
- The axes have no human meaning: the model learned them and spreads concepts over many axes. Compare whole vectors, never single numbers.
- Size: 1,536 × 4 bytes ≈ 6 KB per chunk; 100,000 chunks ≈ 600 MB in Qdrant (W4 sizing).
- **The model is part of the data contract** (Q12): vectors from different models live in different spaces. Guards: one collection per model (`chunks__<model>__v<n>`, ADR-0003), `embedding_model` stored on each version, a model change means a re-embed; W4 will refuse a search whose query model differs from the collection's.

## E2: batching
| Approach | What breaks |
|---|---|
| One call per chunk | 600 chunks × ~200 ms ≈ 2 min per document of mostly HTTP overhead; hits RPM (requests per minute) limits → 429 while TPM (tokens per minute) sits unused |
| All chunks in one call | Over the provider's per-request caps (inputs and total tokens) → rejected every time; one timeout re-sends everything; megabytes of JSON |
| **Greedy batching by items AND tokens** | Walk chunks in order; close the batch when the next chunk would exceed either limit. Exact, because `token_count` was counted at chunking time with the model's tokenizer |

- Two limits because long chunks break an item-only limit and many tiny chunks break a token-only limit.
- **Q14 rule:** a chunk larger than the batch token limit fits nowhere (endless loop, empty batch, or a rejected oversized request that dead-letters the document). Fail fast at startup unless `batch_max_tokens ≥ chunk_size`, and raise a clear error if it ever happens anyway.
- TypeScript equivalent: bulk inserts in batches; DataLoader.

## E3: retries, backoff and the fake provider
- **Thundering herd:** clients that all retry after the same fixed delay collide again and again.
- **Full-jitter exponential backoff:** `sleep = random(0, min(cap, base × 2^retry))`; respect `Retry-After`. (AWS Architecture Blog, "Exponential Backoff And Jitter".)
- **Retry:** 429, 500/502/503/504, timeouts, dropped connections. **Fail fast:** 400, 401/403, 404 (configuration bugs or impossible requests).
- **A cap:** a maximum number of attempts plus an overall time limit, then a clear typed error for the job layer (H2 parks it without burning the document's retry budget).
- Retrying is safe: embedding has no side effects.
- **Layered retries multiply** (Q16): our 5 attempts × the SDK's own 1 + 2 retries = 15 requests per batch in an outage, with sleeps we don't control or log.
- **Fake provider:** deterministic vectors (from a hash of the text, scaled to length 1), scripted failures ("429 twice, then succeed"), a record of every call (batch sizes), and a fake sleep so backoff tests run in milliseconds. TypeScript equivalent: `p-retry` plus a Jest mock.

## How the code works (built 2026-12-20, PR #36)
```mermaid
flowchart TD
    A[embed_chunks: chunks in document order] --> B{any chunk > batch_max_tokens?}
    B -- yes --> E1[CHUNK_TOO_LARGE, no call]
    B -- no --> C[plan_batches: greedy, by items AND tokens]
    C --> D[send one batch: provider.embed]
    D -- ok --> F[match vectors by index, check count and length]
    F -- malformed --> E2[EMBEDDING_BAD_RESPONSE, no retry]
    F -- fine --> G{more batches?}
    G -- yes --> D
    G -- no --> H[one vector per chunk, input order]
    D -- 400/401/403/404 --> E3[EMBEDDING_REJECTED at once]
    D -- 429/5xx/timeout --> R{attempts left?}
    R -- yes --> S[sleep: full jitter, at least Retry-After] --> D
    R -- no --> E4[EMBEDDING_RATE_LIMITED or EMBEDDING_UNAVAILABLE]
```
| File | Role |
|---|---|
| `app/ingestion/embedding/models.py` | `Vector`, `IndexedVector`, `EmbeddingSettings`, `EmbeddingError` (the batcher's codes), `ProviderError` (one failed request, classified retryable or not) |
| `app/ingestion/embedding/provider.py` | `EmbeddingProvider` interface: `embed(texts) → [(index, vector)]`, one request, no retries |
| `app/ingestion/embedding/batcher.py` | `plan_batches` (pure, greedy) and `embed_chunks` (send, retry, check). `sleep` and `jitter` are injectable, so tests run instantly and exactly |
| `app/ingestion/embedding/openai_provider.py` | The real API through the official SDK, with `max_retries=0` (V1) and a 30 s timeout; maps every failure to `ProviderError` (V4) and reads `Retry-After` / `retry-after-ms` |
| `app/ingestion/embedding/fake.py` | Deterministic unit vectors from a SHA-256 seed, scripted failures, a mangle hook, a record of calls |
| `app/core/config.py` | `NEXUS_EMBEDDING_*` settings and the startup check `batch_max_tokens ≥ chunk_size` (Q14) |

**Why the provider returns `(index, vector)` pairs:** the API reports each vector's input position. Keeping it lets the batcher check that nothing is missing or doubled and put vectors back in order, instead of trusting the position.

**New dependency:** `openai` (official SDK). Version 3 runs on **`httpx2`**, the successor of `httpx` by the same author (pydantic organisation); tests inject `openai.DefaultAsyncHttpxClient` with a mock transport, so they use the real SDK without network or key.

### What breaks if it's done wrong (and the test that proves it isn't)
| Mistake | Effect | Test |
|---|---|---|
| `>=` instead of `>` for the token limit | a batch at exactly the limit is split needlessly | `test_q13_greedy_batches_by_items_and_tokens` (caught a planted bug) |
| Trust the answer's order | vector of chunk 3 stored for chunk 1: silently wrong search results | `test_vectors_are_put_back_in_input_order` (caught a planted bug) |
| Ignore `Retry-After` | retries before the provider allows, more 429s | `test_retry_after_is_respected` (caught a planted bug) |
| Leave the SDK's retries on | 5 × 3 = 15 requests per batch (Q16) | `test_the_sdk_never_retries_on_its_own_v1`, `test_each_status_is_classified_v4` (one HTTP request each) |
| Retry a 401 | minutes wasted on a bad key | `test_a_bad_api_key_fails_at_once` |
| Return partial results | some chunks never get vectors | `test_a_batch_that_fails_for_good_gives_no_partial_result` |
| A chunk bigger than any batch | endless loop or a rejected request | `test_a_batch_must_fit_the_largest_chunk` (startup), `test_a_chunk_bigger_than_any_batch_is_rejected_before_any_call` |

## Review gate (PR #36, 2026-12-20)
| Q | Question | Result | The point |
|---|---|---|---|
| R1 | `plan_batches` with ≤ 2 items, ≤ 1,000 tokens on `[600, 300, 50, 700]` | ❌ said `[600]`, `[300, 50]`, `[700]` (the 2-item rule was understood) | `[600, 300]` (900 tokens, 2 items: full), then `[50, 700]` (750). Here the **item** limit closes the first batch, not tokens |
| R2 | `jitter=lambda: 0.0` in production during a 429 storm | ❌ described backoff in general; said jitter "keeps increasing" | `delay = 0 × limit = 0`: all 5 attempts fire at once, from every worker together (a thundering herd). Only `Retry-After`, through `max(delay, retry_after)`, still forces a wait. Jitter picks a random *fraction*; the exponential *limit* is what grows |
| R3 | Which malformed answer slips through without `len(answer) != expected` | Stuck → full answer given | 4 pairs for 3 texts, two with index 2: `dict()` keeps only the last, the keys are still `[0, 1, 2]`, so chunk 2 silently gets one of two vectors. **Finding:** no test covered it; the review added "an extra vector" and proved it fails without the length check |

## Defend the PR (PR #36, 2026-12-20)
| Q | Question | Result | The point |
|---|---|---|---|
| D1 | Code reading: attempts get 503, 503, 503, 503, then 429. Which code is raised? | ✅ `EMBEDDING_RATE_LIMITED`, because the last error is the 429 | Only the **last** error's status picks the code; the four 503s are only logged. The cause chain (`__cause__`) keeps that last error |
| D2 | Why all-or-nothing instead of returning the vectors of batches 1–2? | ❌ thought batches 3–6 failed because a chunk was too large → full answer given | `CHUNK_TOO_LARGE` is checked for **all** chunks before any request, so it can't fail midway. Partial results leave chunks with no vector: they are silently unsearchable. Embedding has no side effects, so retrying the whole document later is safe; the cost is re-paying for batches 1–2, which is small |
| D3 | Ten workers share one rate limit. What goes wrong, what would you do? | ✅ core idea: a shared budget in Redis that each worker checks before a request | Missing: count **tokens** as well as requests (TPM), make check-and-take **atomic** (a Lua script) so two workers can't both take the last slot, and add it only when measurements show many 429s (ADR-0013 defers it) |

## Check-question results (honest record)
| Q | Topic | Result |
|---|---|---|
| Q11 | Which toy vector ranks first for `[0.80, 0.30]` by cosine | ❌ chose A (nearest point); answer C = 2 × q (cosine 1.000) given; explained axes and the query vector on request |
| Q12 | Query embedded with a different model | Mostly ✅ (results lose relevance because the meaning is model-specific); missed why nothing errors (same length passes; top-k always returns confident scores) |
| Q13 | Greedy batches for `[400, 500, 200, 300, 900, 100]` (≤ 3 items, ≤ 1,000 tokens) | Rule understood, question unclear → full answer given: `[400, 500]`, `[200, 300]`, `[900, 100]` (exactly 1,000 is allowed) |
| Q14 | Chunks up to 8,000 tokens, batch limit 4,000 | Partly: compare biggest chunk with the limit ✅; consequences and the fail-fast startup rule given |
| Q15 | Longest sleep with base 1 s, cap 8 s, 5 attempts; what after the last failure | (a) ✅ 15 s (1 + 2 + 4 + 8); (b) partly: "429" is the cause; the batcher raises a typed error carrying it |
| Q16 | Our 5 attempts on top of the SDK's retries | ❌ said 5; answer 15 given |

## Interview questions
- **"How do you embed a large corpus within rate limits?"** Greedy batches capped by item count and exact token totals, full-jitter backoff on 429/5xx with a cap, one retry layer, and (at scale) a shared token bucket across workers.
- **"Why not one request per chunk?"** Per-request overhead dominates and RPM limits trip long before TPM.
- **"What happens if you change the embedding model?"** Old and new vectors are incomparable, and nothing errors. One collection per model, record the model per version, re-embed, switch an alias.
