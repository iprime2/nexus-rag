# Glossary

Short forms and terms used in NexusRAG, in plain language. When a new one shows up in a lesson, PR or doc, add it here (see `CLAUDE.md` → "Spell out short forms").

## Project codes (roadmap steps)
See `docs/PROJECT_STATUS.md` and [ADR-0014](../adr/0014-revised-v1-schedule.md) for dates.

| Code | Stands for | Meaning |
|---|---|---|
| W1–W5 | Walking-skeleton steps 1–5 | The thinnest end-to-end RAG path, run from the CLI: W1 extract text, W2 chunk, W3 embed, W4 vector search, W5 cited answer |
| W2a / W2b | W2 parts a and b | W2a: the pure chunker (PR #27). W2b: saving chunks to Postgres + the original file to object storage + CLI `ingest` |
| EV | Evaluation | Golden set + first measured baseline report |
| H1–H5 | Hardening steps 1–5 | H1 upload API, H2 Celery workers, H3 DOCX/HTML extractors (cut), H4 hybrid search (after v1), H5 failure drills (after v1) |
| Q | Query endpoint | `POST /v1/query` with streamed answers (SSE) |
| D1 | Deployment 1 | One AWS deployment over HTTPS + demo video; finishing it is **v1** |
| v1 | Version 1 | The first portfolio-ready release (ADR-0013, dates in ADR-0014) |
| PR A–F | Mentor follow-up PRs | The six PRs (#13–#18) after the 2026-11-25 mentor review |

## RAG and AI terms
| Term | Stands for | Meaning |
|---|---|---|
| RAG | Retrieval-Augmented Generation | Find relevant pieces of your documents first, then let an LLM answer using only those pieces |
| LLM | Large Language Model | A model like GPT or Claude that generates text |
| Token | — | The unit a model reads. Common English words are about 1 token (~4 characters); rare strings such as part numbers split into many tokens |
| Tokenizer | — | The code that turns text into tokens. `tiktoken` is OpenAI's; `cl100k_base` is the tokenizer the `text-embedding-3` models use |
| BPE | Byte Pair Encoding | The tokenizer method behind OpenAI's tokenizers: frequent character pairs are merged into single tokens |
| Chunk | — | A piece of a document (a few hundred tokens) that is embedded, searched and cited on its own |
| Overlap | — | Text repeated at the end of one chunk and the start of the next, so an idea cut at a boundary still appears whole somewhere |
| Recursive splitting | — | Chunking that tries the most natural cut first (headings → paragraphs → sentences → words) and only falls back to a smaller unit when a piece is still too big |
| Chunk step | — | How far each new chunk starts after the previous one: chunk size − overlap (500 − 50 = 450 tokens) |
| LangChain | — | A popular Python/JS library of LLM building blocks; its `RecursiveCharacterTextSplitter` is the best-known recursive splitter. NexusRAG writes its own splitter instead (decision 2026-11-22) |
| Semantic chunking | — | Cutting where the meaning changes, found by comparing embeddings of neighbouring sentences (costs extra embedding calls; not in v1) |
| Context window | — | The maximum number of tokens a model can take in one request (prompt + answer for an LLM) |
| Lost in the middle | — | LLMs tend to use information at the start and end of a long prompt better than information in the middle (Liu et al., 2023). A generation-side problem, not a search problem |
| Embedding | — | A list of numbers (a vector) that represents the meaning of a text; similar meanings give nearby vectors |
| Cosine similarity | — | A score for how close two vectors point in the same direction; used to compare a question with chunks |
| Vector database | — | A database that finds the nearest vectors fast. We use **Qdrant** |
| HNSW | Hierarchical Navigable Small World | The graph index Qdrant uses to find near vectors without comparing against every vector |
| Hybrid search | — | Combining keyword search (exact words) with vector search (meaning) |
| RRF | Reciprocal Rank Fusion | A simple way to merge two ranked result lists into one (used for hybrid search) |
| Grounding | — | Making the LLM answer only from the retrieved chunks, and say so when they don't contain the answer |
| Hallucination | — | An LLM answer that sounds right but isn't supported by the sources |
| Citation | — | The document and page a claim in the answer came from |
| OCR | Optical Character Recognition | Turning an image of text (a scanned page) into real text |
| SSE | Server-Sent Events | A simple HTTP way to stream text to the browser as it is generated |

## Evaluation terms
| Term | Stands for | Meaning |
|---|---|---|
| Golden set | — | Questions with known, human-verified answers and source pages, used to measure quality (`eval/golden_set.jsonl`) |
| Baseline | — | The first measured score; every later change is compared against it |
| Hit@5 | Hit at 5 | Retrieval metric: did the right page appear in the top 5 search results? Measures search, not the answer |
| Faithfulness | — | Generation metric: is every claim in the answer supported by the retrieved chunks? |
| Ragas | — | An open-source library of RAG evaluation metrics |
| Langfuse | — | An open-source tool that records (traces) each LLM call: input, output, time, cost |

## Engineering terms
| Term | Stands for | Meaning |
|---|---|---|
| Protocol | — | Python's interface type (`typing.Protocol`): any class with the right methods fits, like a TypeScript interface. `TokenCounter` is one |
| Pure function | — | Output depends only on its inputs; no database, network, clock or randomness. Easy to test and safe to retry |
| Invariant / property test | — | A rule that must hold for *every* input (e.g. "every chunk ≤ 500 tokens"), tested on varied inputs instead of one exact expected output |
| ADR | Architecture Decision Record | A short doc in `docs/adr/` recording a decision, its alternatives and why |
| API | Application Programming Interface | Here: the HTTP endpoints of the FastAPI app |
| CLI | Command-Line Interface | Commands run in the terminal (`nexus-rag ...`) |
| CI | Continuous Integration | GitHub Actions running lint, types and tests on every PR |
| PR | Pull Request | A proposed change on GitHub, reviewed before merging into `main` |
| CAS | Compare-And-Swap | Update a row only if it still has the value you expect (`UPDATE … WHERE status = 'X'`), so two workers can't both win |
| Celery | — | A Python task-queue library; runs slow work (ingestion) in background workers |
| 202 Accepted | HTTP status 202 | "Received; processing later" — what the upload API returns before ingestion finishes |
| S3 | Simple Storage Service | Amazon's object storage API; locally we run **SeaweedFS**, which speaks the same API |
| SHA-256 | Secure Hash Algorithm, 256-bit | A fingerprint of a file's bytes; same file → same hash (used for dedupe and dataset pinning) |
| HTTPS / TLS | HTTP Secure / Transport Layer Security | Encrypted HTTP; required so API keys aren't sent in plain text |
| JWT | JSON Web Token | A signed login token (deferred; v1 uses API keys) |
| ACL / RLS | Access Control List / Row-Level Security | Per-user permissions / database-enforced row filtering (deferred) |
| Idempotency | — | Running an operation twice gives the same result as running it once. Retries become safe (W2b: delete + insert the version's chunks) |
| Transaction | — | A group of database statements that commit together (`BEGIN` … `COMMIT`) or are all undone (`ROLLBACK`) |
| Atomicity | The "A" in ACID | All or nothing: other readers see the state before the transaction or after it, never half of it |
| ACID | Atomicity, Consistency, Isolation, Durability | The guarantees a database transaction gives |
| Upsert | Update or insert | `INSERT … ON CONFLICT DO UPDATE`: insert a row, or overwrite it if the key exists. Doesn't remove rows a re-run no longer produces |
| uuid5 | UUID version 5 | A UUID computed from a namespace + a name, so the same input always gives the same ID (chunk IDs, D-7). UUIDv7 (`new_id`) is time-based and random instead |
| Source of truth | — | The master copy everything else is rebuilt from. For documents: the original file in object storage; chunks and vectors are derived |
| Presigned URL | — | A short-lived link that lets one client upload or download one S3 object without credentials |
| Orphaned object | — | A stored file no database row points at (e.g. upload succeeded, commit failed). Harmless; cleaned up later |
| Event loop | — | The single thread that runs `async` code. Blocking work on it (file I/O, PDF parsing) stalls every request; `asyncio.to_thread` moves it to a worker thread |
| executemany | — | One SQL statement sent with many parameter sets (one `INSERT` for all chunks) instead of one statement per row |
| FDE | Forward Deployed Engineer | An engineer who builds and deploys solutions directly with customers |

## Aviation terms (FAA dataset)
| Term | Stands for | Meaning |
|---|---|---|
| FAA | Federal Aviation Administration | The US government's aviation regulator |
| AC | Advisory Circular | FAA guidance document: an acceptable way to meet the rules, not a rule itself |
| CFR | Code of Federal Regulations | US federal rules; **Title 14** is aviation ("14 CFR") |
| Part 43 | 14 CFR Part 43 | Rules for aircraft maintenance, repair and alteration |
| CHG | Change | Updated pages added to an AC edition (e.g. "CHG 1") |
| Revision letter | — | The letter at the end of an AC number: original → A → B …; a newer letter cancels the older one |

**Reading an AC number,** e.g. `AC 43.13-1B CHG 1`: Advisory Circular · for 14 CFR section **43.13** · document **-1** on that section · revision **B** · Change **1**. `AC 120-16G`: subject **120** (air carriers) · AC no. **16** · revision **G**.
