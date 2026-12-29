# Glossary

Short forms and terms used in NexusRAG, in plain language. When a new one shows up in a lesson, PR or doc, add it here (see `CLAUDE.md` → "Spell out short forms").

## Project codes (roadmap steps)
See `docs/PROJECT_STATUS.md` and [ADR-0014](../adr/0014-revised-v1-schedule.md) for dates.

| Code | Stands for | Meaning |
|---|---|---|
| W1–W5 | Walking-skeleton steps 1–5 | The thinnest end-to-end RAG path, run from the CLI: W1 extract text, W2 chunk, W3 embed, W4 vector search, W5 cited answer |
| W2a / W2b | W2 parts a and b | W2a: the pure chunker (PR #27). W2b: saving chunks to Postgres + the original file to object storage + CLI `ingest` |
| EV | Evaluation | Golden set + first measured baseline report |
| WA | Web admin panel | WA1 to WA6 are its decisions (ADR-0017); WA-a, WA-b, WA-c are its steps: move the code, login and rights, the page |
| LG | Login | LG1 to LG4: decisions about login and rights |
| H1–H5 | Hardening steps 1–5 | H1 upload API, H2 Celery workers, H3 DOCX/HTML extractors (cut), H4 hybrid search (after v1), H5 failure drills (after v1) |
| Q | Query endpoint | `POST /v1/query` with streamed answers (SSE) |
| D1 | Deployment 1 | One AWS deployment over HTTPS + demo video; finishing it is **v1** |
| v1 | Version 1 | The first portfolio-ready release (ADR-0013, dates in ADR-0014) |
| L1–L5 | H1 lessons 1–5 | L1 streaming and the size limit, L2 real file type (magic bytes), L3 two identical uploads at once, L4 404 vs 403 for another tenant, L5 poison PDF fails safely |
| V1–V4 | W3 decisions 1–4 | Who retries, batch limits, retry numbers, what to retry (see `03-embedding-concepts.md`) |
| E1–E3 | W3 lessons 1–3 | E1 what an embedding is, E2 batching, E3 retries with backoff and the fake provider |
| VS1–VS3 | W4 lessons 1–3 (vector search) | VS1 why a vector database and what Qdrant stores, VS2 the tenant filter, VS3 idempotent indexing and two-store consistency (see `04-vector-search-concepts.md`) |
| H2-1 to H2-4 | H2 decisions 1–4 | Who finds an unreadable file, how a ticket is checked, how long a lease lasts, whether an outage uses up tries (see `docs/specs/h2-background-workers.md`) |
| CA1–CA3 | W5 lessons 1–3 (cited answers) | CA1 grounded prompts and citations, CA2 the LLM provider and the fake LLM, CA3 streaming (SSE) and tracing (Langfuse) (see `05-cited-answers-concepts.md`) |
| GD1… | W5 generation decisions | Decisions about the answer LLM: GD1 which provider and model, GD1a switchable provider, GD2 two adapters (`anthropic`, `openai_compatible`) plus the fake, GD3 Gemini preset, fallback chain of at most 3 within 30 s, fake for automated tests, GD4 Langfuse Cloud in dev and production, GD4a on/off and capture-text switches (see `05-cited-answers-concepts.md`) |
| Evidence gate | — | A check before the LLM call: if the best search score is too low, answer "insufficient evidence" without calling the model |
| Source label (`S#`) | — | Short ID (`S1`, `S2`…) given to each passage in the prompt; the server maps it back to document, version, chunks and pages. Model-written IDs are never trusted |
| Uncited answer | — | An answer with no valid `[S#]` citation left after the check; returned, but flagged (`uncited: true`) and logged |
| C4 model, level 2 | Context, containers, components, code | A way to draw software in four zoom levels (context, containers, components, code). Level 2 shows the programs and stores that run, and what they send each other. "Container" here means a running program or store, not a Docker container |
| Degraded | — | The answer succeeded in a weaker way, listed in `degraded`: `llm_fallback` (a backup model answered) or `answer_truncated` (hit the output token limit). `fake_embeddings` and `fake_llm` mean the program runs with stand-ins, so the answer isn't real |
| Fallback chain | — | Primary model, then up to two backups (Gemini → Claude → DeepSeek), tried only before the first token and only on retryable errors |
| VD1–VD7 | W4 decisions 1–7 | Qdrant client, where indexing runs, collection setup, old-version cleanup (VD1–VD4); then, during the S5 build: two transactions around embedding, `FAILED` on error so re-uploading retries, provider chosen by `NEXUS_EMBEDDING_PROVIDER` (VD5–VD7, asked in chat as E1–E3). See `04-vector-search-concepts.md` |
| U1–U6 | H1 upload decisions 1–6 | Upload format, type mismatch, duplicate response, 404 for other tenants, failed upload → 422, parsing in a child process (see `02-ingestion-concepts.md` → H1) |
| P1–P3 | H1 plan decisions 1–3 | No re-processing of duplicates, the limit numbers, pinned SeaweedFS for local tests |
| S1–S5 | H1 build slices 1–5 | S1 streaming receive + sniff, S2 child-process extraction, S3 `ingest_upload`, S4 API routes, S5 docs |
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
| ANN | Approximate Nearest Neighbour | Finding *almost* the closest vectors fast, instead of comparing against every vector (exact search) |
| `ef` | — | HNSW search width: how many candidates to keep. Higher = better recall, slower |
| Collection / point / payload | — | Qdrant's table / row (id + vector) / filterable JSON fields on a row |
| BM25 | Best Match 25 | A keyword-ranking formula (term frequency + rarity); Postgres full-text search is similar but not BM25 |
| Cross-encoder reranker | — | A model that reads the question and a chunk together and re-scores the top results; slower, more accurate |
| RBAC | Role-Based Access Control | Permissions given by role (e.g. "HR can read salary docs") |
| Groundedness / faithfulness | — | Whether every claim in an answer is supported by the retrieved text |
| Semantic cache | — | Reusing a stored answer for a question that is *similar*, not identical; must be keyed by tenant and permissions |
| Model routing | — | Sending easy questions to a smaller, cheaper model |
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
| Recall@5 | Recall at 5 | Share of the needed pages that are in the top 5 search results. With one needed page per question it equals Hit@5 |
| MRR | Mean reciprocal rank | Average of 1 ÷ position of the first right page (not found = 0). Shows how near the top the right page is |
| CG | Cancelled guides | The step that keeps cancelled documents out of the answers. CG1 and CG2 are its two design choices |
| SR | Sentence recall | The step that scores search by the sentence with the answer, not only by its page |
| Superseded | — | Replaced by a newer document or version. It may still exist, but must not be used for answers |
| MTEB | Massive Text Embedding Benchmark | A public test set for comparing embedding models. Useful for a shortlist; our own questions decide |
| Overfitting | — | Settings that fit the test questions so closely that they do worse on new ones |
| Snapshot (retrieval) | — | Saved vectors that make the search check give the same result every time |
| Floor | — | The lowest score the search check accepts |
| Faithfulness | — | Generation metric: is every claim in the answer supported by the retrieved chunks? |
| Ragas | — | An open-source library of RAG evaluation metrics |
| Langfuse | — | An open-source tool that records (traces) each LLM call: input, output, time, cost |
| Trace / span | — | A trace is the record of one request; a span is one timed step inside it (search, model call) |
| OTel | OpenTelemetry | The open standard and library for traces that the Langfuse SDK is built on |
| Fail open | — | If a helper system (tracing) fails, the main work continues without it. The opposite, fail closed, is right for authorization |
| Smoke test | — | A quick check that the whole path works at all, not that every detail is right |
| Thinking tokens | — | Hidden tokens a model generates before its visible answer; billed as output and counted in the output limit |
| TTFT | Time to first token | How long the user waits before the first word appears |

## Engineering terms
| Term | Stands for | Meaning |
|---|---|---|
| `aclosing` | async close | `contextlib.aclosing`: closes an async generator when a loop exits early, so a provider's HTTP stream is cancelled at once, not left to the garbage collector |
| Retryable (error) | — | A failure where the same request can work later (429, 5xx, timeout, dropped connection) → 503; a non-retryable one (400) → 502 |
| R1–R3 / D1–D3 | Review / Defense questions | The review-gate and "Defend the PR" questions asked for each step |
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
| Broker / queue | — | The waiting line for messages between programs (Redis for us). Not a cache: a lost cache entry is read again, a lost message means the work never happens until someone notices |
| Lease | — | A worker's promise with an end time: "this job is mine until 10:05". When it runs out, another worker may take the job |
| Heartbeat | — | A worker moving its lease forward while it works: "I'm still alive" |
| Fencing token | — | A number that goes up each time a job is taken. Only the newest number may write, so a worker that slept can't overwrite the new owner's work (our `attempt`) |
| Checkpoint | — | The last saved step of a job. The next worker continues from there |
| Sweeper / reconciler | — | A small program that regularly compares the job table with reality and repairs jobs that got stuck |
| Dead letter | — | The shelf for jobs that failed too often. A person looks at them; they are never retried forever |
| Graceful stop | SIGTERM, then SIGKILL | SIGTERM asks a program to finish its work and end; SIGKILL ends it at once. Docker sends the first, waits, then sends the second |
| 202 Accepted | HTTP status 202 | "Received; processing later" — what the upload API returns before ingestion finishes |
| S3 | Simple Storage Service | Amazon's object storage API; locally we run **SeaweedFS**, which speaks the same API |
| SHA-256 | Secure Hash Algorithm, 256-bit | A fingerprint of a file's bytes; same file → same hash (used for dedupe and dataset pinning) |
| HTTPS / TLS | HTTP Secure / Transport Layer Security | Encrypted HTTP; required so API keys aren't sent in plain text |
| JWT | JSON Web Token | A signed login token that is valid until it expires. Not used here: people get a session (ADR-0017) |
| CSRF | Cross-site request forgery | A foreign page makes your browser send a request with your login cookie |
| OWASP | Open Worldwide Application Security Project | Publishes free advice on secure web applications |
| NIST | National Institute of Standards and Technology | US agency; its password rules (SP 800-63B) are widely followed |
| Argon2id | – | A slow hash for passwords that needs much memory, so guessing is expensive |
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
| ASGI | Asynchronous Server Gateway Interface | The contract between a Python async server (uvicorn) and an app (Starlette/FastAPI): the request arrives as messages via `receive()` |
| OOM | Out Of Memory | The kernel kills a process that uses too much RAM; every request on it dies |
| Content-Length | HTTP header | The body size the **client** claims. Can be missing (chunked uploads), so never the only size guard |
| Chunked transfer | `Transfer-Encoding: chunked` | The body is sent in pieces without a total size up front |
| 413 / 415 | HTTP statuses | `413 Content Too Large` (over the size limit) / `415 Unsupported Media Type` (type not allowed) |
| Streaming | — | Handling a body piece by piece as it arrives instead of loading it whole (`request.stream()`) |
| Backpressure | — | A slow consumer makes the producer slow down: uvicorn stops reading the socket, TCP slows the client, memory stays bounded |
| Slowloris | — | An attack that holds connections open by sending bytes very slowly; defeated by a read deadline |
| multipart/form-data | — | The HTML form upload format: parts separated by a `boundary` string, each with its own headers. Parsed by `python-multipart` |
| Magic bytes | File signature | Fixed bytes at the start of a file that identify its format (PDF: `%PDF-`) |
| Allowlist / denylist | — | Accept only known-good values / block known-bad ones. Allowlists fail safe; denylists always miss something |
| Stored XSS | Stored Cross-Site Scripting | Uploaded content later rendered by a browser as HTML, running the attacker's script |
| TOCTOU | Time Of Check To Time Of Use | A race where a check ("does it exist?") is stale by the time you act on it. Also called check-then-act |
| Partial unique index | — | A Postgres unique index with a `WHERE` (e.g. only live versions), so the rule applies to some rows only |
| Unique violation | SQLSTATE 23505 | Postgres refusing a duplicate key; arrives in SQLAlchemy as `IntegrityError` |
| Flush | SQLAlchemy | Sending pending INSERT/UPDATE statements to the database inside the transaction, before `COMMIT` |
| Idempotent create | — | Creating the same thing twice returns the existing one instead of an error or a copy (H1 duplicate → `200`) |
| IDOR / BOLA | Insecure Direct Object Reference / Broken Object Level Authorization | Fetching a resource by ID without checking it belongs to the caller. OWASP API Top 10 #1 |
| OWASP | Open Worldwide Application Security Project | Publishes the Top 10 lists of common web and API security risks |
| Oracle (security) | — | A response difference that leaks a secret, e.g. 403 vs 404 revealing which IDs exist |
| GIL | Global Interpreter Lock | Lets only one thread run Python code at a time. Threads help with I/O waits, not with CPU-heavy Python work |
| Thread pool | `ThreadPoolExecutor` | A fixed set of worker threads; `asyncio.to_thread` uses the default one (`min(32, cpus + 4)` threads) |
| contextvars | — | Per-request variables (like the request ID) that follow async code and are copied into `to_thread` calls |
| Cooperative cancellation | — | A task is stopped only at its next `await`. Code with no `await` (a thread, a busy loop) can't be cancelled this way |
| RLIMIT_AS | Resource limit: address space | An operating-system cap on a process's memory; allocations past it fail with `MemoryError` (Linux) |
| Generator | — | A function with `yield`. Calling it runs nothing; its body (and its errors) run when it is iterated |
| F1 | Finding 1 (H1 defense) | Each upload held a pooled database connection while streaming and parsing; fixed by ending read-only transactions early |
| Idle in transaction | — | A connection whose transaction is open but doing nothing; it can't return to the pool and may hold locks |
| Problem details | RFC 9457 (Request for Comments 9457) | A standard JSON error body (`type`, `title`, `status`, `detail`) served as `application/problem+json`; we add `code` and `request_id` |
| Savepoint | — | A marker inside a transaction (`SAVEPOINT`, SQLAlchemy `begin_nested()`); rolling back to it undoes only the work after it, so the transaction stays usable |
| Forkserver | — | A `multiprocessing` start method: a small server process, started once with modules preloaded, forks each new child. Faster than spawn, safer than forking a threaded parent |
| Temp file | Temporary file | A file created for one request (`tempfile.mkstemp`) and always deleted afterwards |
| RPM / TPM | Requests per minute / tokens per minute | The two rate limits an embedding or LLM provider enforces per account |
| Thundering herd | — | Many clients retrying at the same moment, so the overload never clears |
| Full jitter | — | Backoff that sleeps a random time between 0 and the current exponential limit, spreading retries out |
| Retry-After | HTTP header | The server's "wait this long before retrying"; never retry sooner |
| httpx2 | — | The HTTP client the OpenAI SDK v3 runs on; the successor of `httpx` by the same author |
| Fake provider | — | A test double for the embedding API: deterministic vectors, scripted failures, a record of calls, fake sleep |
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
