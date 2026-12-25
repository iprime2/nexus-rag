# W3 embedding batcher spec

- **Status:** Approved by the owner (2026-12-20)
- **Authorship:** the decisions V1–V4 were **chosen by the owner** from Claude's recommendations. After one hint round, the owner asked for the answer (speed rule, hint-ladder step 4), so **Claude wrote this text**. See [ownership.md](../learning/ownership.md).
- **Code (planned):** `app/ingestion/embedding/` · **Tests:** `tests/unit/embedding/`
- **Lessons:** [03-embedding-concepts.md](../learning/03-embedding-concepts.md) (E1–E3, Q11–Q16)

## 1. Purpose
Turn W2's chunks into vectors, in as few provider calls as the limits allow, and survive rate limits and brief outages. Storing vectors (W4), searching (W4/W5) and checking the PDF (H1) are **not** the batcher's job: by the time chunks arrive, the file was already accepted and chunked.

**These must always hold:**
1. One vector per chunk, in the **same order** as the input: vector `i` belongs to chunk `i`.
2. **All or nothing:** the batcher returns every vector or raises. It never returns a partial list.
3. No batch ever breaks a limit: at most `embedding_batch_max_items` chunks and at most `embedding_batch_max_tokens` tokens.
4. Only one retry layer: ours (V1).

## 2. Signature
```python
async def embed_chunks(
    chunks: Sequence[Chunk],
    provider: EmbeddingProvider,
    settings: EmbeddingSettings,
) -> list[Vector]          # Vector = list[float], length = settings.dimensions
```
`EmbeddingProvider` is a small interface with one method, `embed(texts) -> list[Vector]`, which sends **one** request (no retries inside). Two implementations: `OpenAIEmbeddingProvider` (the real API, SDK `max_retries=0`) and `FakeEmbeddingProvider` (tests). Sleeping and randomness are injectable, so backoff tests run instantly and repeatably.

## 3. Input
- W2's `Chunk`s, in document order. The batcher uses `content` and `token_count` (exact, counted with `cl100k_base`, the model's tokenizer).
- `token_count > 0` is guaranteed by W2 and a database CHECK.

## 4. Output
- `list[Vector]` with exactly `len(chunks)` vectors, each of length `settings.dimensions` (1,536 for `text-embedding-3-small`).
- The provider's answer is matched to its texts by the response's `index` field, never by assuming the order.

## 5. Settings (V2, V3)
| Setting | Default | Rule |
|---|---|---|
| `embedding_model` | `text-embedding-3-small` | requirement A-11 |
| `embedding_dimensions` | 1536 | must match the model |
| `embedding_batch_max_items` | 256 | 1–2,048 (the provider's input cap) |
| `embedding_batch_max_tokens` | 50,000 | **startup fails unless ≥ `chunk_size`** (Q14) |
| `embedding_max_attempts` | 5 | 1 try + 4 retries |
| `embedding_backoff_base_seconds` | 1 | |
| `embedding_backoff_cap_seconds` | 16 | |
| `embedding_request_timeout_seconds` | 30 | per request |

## 6. Rules
1. **Greedy batching:** walk the chunks in order; a chunk joins the current batch unless that would make it exceed `max_items` or `max_tokens` (`>`: exactly the limit is allowed); otherwise the batch is closed and a new one starts.
2. Batches are sent **one after another** (concurrency belongs to H2's workers and the rate limiter, not here).
3. **Retry** (V4): 429, 500/502/503/504, timeouts, dropped connections; also 408 and 409, which OpenAI uses for temporary conditions (added while building, from the SDK's own retry list). **Fail fast:** 400, 401, 403, 404.
4. **Backoff** (V3): before retry `r` (0-based), sleep `random(0, min(cap, base × 2^r))`; if the provider sent `Retry-After`, sleep at least that long.
5. Every retry is logged (`embedding.retry`: batch index, attempt, status, sleep).

## 7. Edge cases
| Case | Result |
|---|---|
| Empty chunk list | `[]`, **no** provider call |
| A batch exactly at a limit (e.g. 1,000 of 1,000 tokens) | allowed in that batch |
| One chunk larger than `max_tokens` | `CHUNK_TOO_LARGE` before any provider call (startup validation normally makes this impossible) |
| Batch 3 of 6 fails for good | raise; vectors from batches 1–2 are dropped. Safe: embedding has no side effects, so the whole document is retried later |
| Provider returns vectors out of order | reordered by `index`; result still matches the input order |
| Provider returns the wrong number of vectors, or the wrong length | `EMBEDDING_BAD_RESPONSE`, not retried (a bug or a model mismatch, Q12) |
| `Retry-After` longer than the backoff | wait the `Retry-After` time |

## 8. Errors
`EmbeddingError(code, message)`, like `ExtractionError`. The message never contains chunk text or the API key.
| Code | When |
|---|---|
| `EMBEDDING_RATE_LIMITED` | still 429 after `max_attempts` |
| `EMBEDDING_UNAVAILABLE` | still 5xx, timeout or connection errors after `max_attempts` |
| `EMBEDDING_REJECTED` | 400/401/403/404: at once, no retry |
| `EMBEDDING_OUT_OF_CREDIT` | 429 because the account has no credit left: at once, no retry (added in EV S3) |
| `EMBEDDING_BAD_RESPONSE` | wrong vector count or length |
| `CHUNK_TOO_LARGE` | one chunk exceeds `max_tokens` |
| `EMBEDDING_NOT_CONFIGURED` | the OpenAI provider is built without `NEXUS_OPENAI_API_KEY` (added while building) |

## 9. Spec tests (fake provider, fake sleep)
1. Limits 3 items / 1,000 tokens, token counts `[400, 500, 200, 300, 900, 100]` → **3 calls** with batches `[400, 500]`, `[200, 300]`, `[900, 100]`; 6 vectors in input order (Q13).
2. Empty list → `[]` and **0** calls.
3. 256 chunks of 10 tokens with `max_items` 256 → 1 call; 257 → 2 calls (item limit, not tokens).
4. "429 twice, then success" → all vectors returned; 3 calls for that batch; sleeps within `[0, 1]` and `[0, 2]`.
5. Always 429 → `EMBEDDING_RATE_LIMITED` after **exactly 5** calls; total sleep ≤ 15 s (Q15).
6. 401 → `EMBEDDING_REJECTED` after **exactly 1** call.
7. 503 with `Retry-After: 20` → the next sleep is ≥ 20 s.
8. Batch 2 of 3 always fails → raises; no partial result.
9. Provider returns its vectors shuffled → output still matches input order; one vector short → `EMBEDDING_BAD_RESPONSE`.
10. A 6,000-token chunk with `max_tokens` 4,000 → `CHUNK_TOO_LARGE` and 0 calls.
11. Settings with `embedding_batch_max_tokens < chunk_size` → the app refuses to start.
12. The OpenAI provider is built with `max_retries=0` (V1, Q16).
13. The fake gives the same vector for the same text, with length 1.

## 10. Known limits (v1)
- No shared rate limiter across workers (Redis token bucket): ADR-0013 defers it until measured 429s show the need.
- A failed document re-embeds its earlier batches on retry (no cache). Cheap at v1 volumes.
- One batch at a time per document.
