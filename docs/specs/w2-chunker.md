# W2 chunker spec

- **Status:** Approved by the owner (2026-12-17)
- **Authorship:** the decisions were **chosen by the owner** from Claude's recommendations, which an independent reviewer agent also checked. Claude wrote this text. See [ownership.md](../learning/ownership.md).
- **Code:** `app/ingestion/chunking/` · **Tests:** `tests/unit/test_chunker.py`
- **Lesson:** [02-ingestion-concepts.md → W2](../learning/02-ingestion-concepts.md#walking-skeleton-w2-chunking)

## 1. Purpose
Turn the pages W1 extracted into chunks that are ready to embed (W3), search (W4) and cite (W5).

**These must always hold:**
1. Every chunk has text and is at most `chunk_size` tokens.
2. No text is lost.
3. Order is kept.
4. Every chunk adds new text: no chunk is made only of overlap.
5. The same input gives the same chunks. Chunk IDs are `uuid5(version_id:chunk_index)` ([database-design D-7](../database-design.md)), so a retry must reproduce them.

## 2. Signature
```python
chunk_pages(pages: Sequence[PageText], settings: ChunkingSettings, counter: TokenCounter) -> list[Chunk]
```
`chunk_pages` is a pure function: no database, network or clock. Loading pages and saving chunks belongs to a thin wrapper (PR W2b). Embedding stays in W3, so W2b or H2 can retry one stage on its own.

## 3. Input
- W1's pages: a 1-based `page_number` plus cleaned `text`.
- Pages that contain only whitespace are skipped.
- Pages with low-quality (garbled) text are chunked as given. Detecting them is a follow-up item in W1 (see `PROJECT_STATUS.md`); OCR comes after v1 (ADR-0013, ADR-0014).
- An empty document never reaches the chunker in production, because W1 raises `NO_TEXT_LAYER`. Given no pages, the chunker returns `[]`.

## 4. Output: `Chunk`
| Field | Needed by |
|---|---|
| `chunk_index` (0-based position) | The deterministic chunk ID (D-7); ordering; finding neighbouring chunks |
| `content` | W3 embedding, W5 prompt |
| `token_count` | W3 batching and rate limiting |
| `page_start`, `page_end` | W5 citations ("AC 43-9D, p. 7") |
| `section_path` | Heading path. Always `None` in v1 (headings are not detected yet) |

## 5. Settings
| Setting | Default | Rule |
|---|---|---|
| `NEXUS_CHUNK_SIZE` | 500 | At least 8; at most 8,000 (the embedding model's limit is 8,191 tokens) |
| `NEXUS_CHUNK_OVERLAP` | 50 | 0 ≤ overlap < size |
| `NEXUS_TOKENIZER_ENCODING` | `cl100k_base` | Must be the embedding model's tokenizer (`text-embedding-3-small`). Changing the model means changing this and re-indexing (requirements A-11). |

## 6. Splitting rules
- **Separator ladder.** Try the most natural cut first, and go one rung down only for a piece that is still too big:
  1. blank line (paragraph)
  2. single new line
  3. sentence end (`. ` `? ` `! `)
  4. space (word)
  5. hard cut by characters (last resort, for one "word" longer than a chunk)
- **Pages.** A chunk may span pages. A page break counts as a paragraph break. `page_start` and `page_end` record the range.
- **Overlap.** A new chunk starts with the last whole words of the previous chunk, at most `chunk_overlap` tokens. A word is never cut in half. The overlap shrinks, even to nothing, if it would not fit together with the next piece.
- **Packing.** Pieces are added in order while the joined text still fits. The token count is measured on the joined text, because token counts don't simply add up.

## 7. Edge cases
| # | Case | Behaviour |
|---|---|---|
| E1 | No pages | `[]` |
| E2 | Document shorter than one chunk | One chunk |
| E3 | Tail made only of overlap | Not emitted. A 950-token document gives 2 chunks. A small tail with new text is kept. |
| E4 | One sentence over the limit | Split at words; if a single word is over the limit, hard cut. Never over the limit, never drops text. |
| E5 | Page of part numbers | Counted in tokens, cut at spaces, so `MS20470AD4-5` is never split |
| E6 | No new lines or full stops | Split at spaces; hard cut only if there are no spaces |
| E7 | Exactly `chunk_size` tokens | One chunk (`chunk_size` + 1 gives two) |

## 8. Spec tests
These use a fake tokenizer where 1 word is 1 token, with `chunk_size=10` and `chunk_overlap=2`.

| Test | Input | Expected |
|---|---|---|
| T1 | One page of 8 words | 1 chunk, 8 tokens, pages 1–1 |
| T2 | Page 1 has 6 words, page 2 has 3 words | 1 chunk of 9 tokens, `page_start=1`, `page_end=2` |
| T3 | One page of 25 words, no punctuation | 3 chunks: words 1–10, 9–18, 17–25 |

## 9. Known limits (v1)
- Sentence detection is a regular expression, so abbreviations like "e.g. " or "Fig. 4" can end a piece early. The cut is still at a space, so no text is lost.
- Headings are not detected, so `section_path` is empty.
- Exact codes such as part numbers are weak in vector search. H4 (hybrid search) addresses this after v1.
- tiktoken downloads its data file on first use (from `openaipublic.blob.core.windows.net`). The D1 deployment image must include that file or allow the host.
