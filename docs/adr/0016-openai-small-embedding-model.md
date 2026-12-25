# ADR-0016: `text-embedding-3-small` as the embedding model

- **Status:** Accepted (2026-12-25)
- **Date:** 2026-12-25
- **Deciders:** project owner

## Context
Requirement A-11 set OpenAI's `text-embedding-3-small` (1,536 dimensions) as the default, "to be confirmed in Phase 3". The evaluation step (EV) now gives us numbers to confirm it with.

What matters here: English technical documents, up to 1,000 documents of about 10 pages per batch, a local v1 on the owner's laptop and a public v1 on AWS. The evidence score limit (τ) depends on the model, so the model has to be settled before τ and chunk size are tuned.

## Decision
Use **OpenAI `text-embedding-3-small` with 1,536 dimensions**. No local models. This confirms A-11; no code or data changes.

The owner first chose OpenAI only, accepting the cost, over self-hosted open models. The two OpenAI models were then measured on our own questions, and the owner confirmed the small one.

### Measurement (2026-12-25)
20 tuning questions (16 answerable) against the 1,016 chunks of the five FAA guides (500-token chunks, 50 overlap), exact cosine search, top 5. Each question was embedded three times; the scores were the same each time. The 10 final questions were not used.

| | small, 1,536 | large, 1,536 | large, 3,072 |
|---|---|---|---|
| Recall@5 | **0.875** (14/16) | 0.812 (13/16) | 0.812 (13/16) |
| MRR | **0.674** | 0.637 | 0.656 |
| q013: position of the right page | 4 | 7 | 10 |
| q020 ("OpSpec A025"): position of the right page | 363 | 11 | 7 |
| Embedding one question, median | 0.17 s | 0.18 s | 0.18 s |
| Price per 1M tokens | $0.02 | $0.13 | $0.13 |

A gap of one question is within the noise of 16 questions. The result is "paying 6.5 times more brought no gain here", not "small is the better model".

## Alternatives considered
"English retrieval" is the retrieval score on MTEB (Massive Text Embedding Benchmark) English v2, as published in the Qwen3 Embedding and EmbeddingGemma 2 papers. No local model was measured on our questions.

| Option | Pros | Cons |
|---|---|---|
| `text-embedding-3-large` | Same provider, ranks exact codes higher (q020) | 6.5 times the price, no gain on our questions |
| `qwen3-embedding:0.6b` (Ollama) | English retrieval 61.8; documents stay on the machine; Apache 2.0 | Needs its own server on AWS, a question prefix and a base-URL setting; Ollama in Docker on a Mac reportedly can't use the GPU |
| `qwen3-embedding:4b` (Ollama) | English retrieval 68.5, the best of the candidates | As above, with about 4 times the download |
| `bge-m3` (Ollama) | MIT licence, no question prefix | Lower multilingual retrieval than Qwen 0.6b (54.6 against 64.6) |
| `embeddinggemma-2` 270m (Ollama) | Smallest | English retrieval 51.7, below its predecessor (55.7) |

## Consequences
- The search check, its saved vectors and the baseline stay valid.
- Tuning of chunk size and τ can start, because the model is fixed.
- Exact codes stay a weakness of vector search. Hybrid search (H4) is the planned fix.
- Document text is sent to OpenAI. A customer whose documents may not leave their network can't be served with this choice.
- Changing the model later means a new collection, re-embedding every chunk, new saved vectors and a new τ ([ADR-0003](0003-qdrant-for-vectors-postgres-for-text.md)).

Revisit if a customer needs documents to stay in their network or work offline, if OpenAI announces a shutdown date (none on its deprecations page on 2026-12-25; check again before the public v1), or if a larger golden set shows a gap that hybrid search doesn't close.
