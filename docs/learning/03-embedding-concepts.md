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
