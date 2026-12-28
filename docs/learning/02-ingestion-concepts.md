# Phase 2: Ingestion Concepts

One section per step. Each has the concepts, how the code works, what breaks if it is done wrong, exercises, and interview questions.

---

## Step 2.1: Tenant authentication with API keys

### Why authentication comes before ingestion
Every document belongs to a tenant. If the tenant came from the request (`X-Tenant-ID: acme`), anyone could upload to, or later read, any tenant's data by changing one header. **The tenant must come from a credential the server verifies** (ADR-0008, layer 1). Users and logins (JWT) arrive in Phase 5; machine API keys are enough to enforce the rule now.

### How it works
| Piece | File | Role |
|---|---|---|
| Key format + hashing | `app/auth/api_keys.py` | `nxr_` + 256 random bits; store only SHA-256; parse `Authorization: ApiKey <key>` |
| `api_keys` table | `app/db/models/api_key.py`, migration | `key_hash` UNIQUE (also the lookup index); `revoked_at`; cascade delete with the tenant |
| Service | `app/auth/service.py` | create tenant, issue / revoke / look up keys. No HTTP, no commits. |
| Dependency | `app/api/dependencies/auth.py` | header → key → tenant → `TenantContext`; binds `tenant_id` into the logs |
| `TenantContext` | `app/core/tenancy.py` | The only way tenant-scoped code learns the tenant |
| CLI | `app/cli.py` | `create-tenant`, `create-api-key` (shown once), `revoke-api-key` |

Request flow: `Authorization` header → format check (no DB hit for garbage) → `SHA-256` → one indexed lookup joined with `tenants` → 401 / 403 / `TenantContext`.

### Key decisions
| Decision | Why |
|---|---|
| Store only `SHA-256(key)` | A database leak doesn't leak usable keys (tested: the key never appears in the row) |
| SHA-256, not argon2/bcrypt | Slow hashes protect *guessable* passwords. 256 random bits can't be guessed, and a fast hash keeps every request cheap. |
| One identical 401 for missing, malformed, unknown and revoked keys | Callers can't probe which keys exist |
| 403 only for a suspended tenant | The key is valid, so telling its holder why is safe |
| `nxr_` prefix | Secret scanners and humans recognise a leaked key |
| Format check before the DB lookup | Junk requests cost nothing |
| Keys shown once, revocable, never recoverable | Standard practice (GitHub, Stripe, AWS) |
| `NestJS` comparison | The dependency is a `Guard` + a custom `@CurrentTenant()` param decorator in one |

### What breaks if done wrong
| Mistake | Consequence | Test |
|---|---|---|
| Tenant from a header or body | Cross-tenant data access by editing a request | design rule; `test_each_key_only_sees_its_own_tenant` |
| Storing plaintext keys | DB leak = every client compromised | `test_only_the_hash_is_stored` |
| Different errors for unknown vs revoked keys | Key enumeration | `test_missing_malformed_or_unknown_keys_get_the_same_401` |
| No revocation | A leaked key works forever | `test_revoked_key_is_rejected` |
| Logging the header | Keys in log storage | real-server check: 0 occurrences |

A test-infrastructure lesson: adding a foreign key to `tenants` broke the test cleanup (`TRUNCATE tenants` is refused while another table references it). Cleanup now truncates every model table in one statement.

### Exercises
1. Create a tenant and key with the CLI, call `/v1/me` with `curl`, revoke the key, and call it again.
2. In `/docs`, click **Authorize**, paste `ApiKey <your key>`, and try `/v1/me`.

### Interview questions
- **"How do you store API keys?"** Hash them (a fast hash is fine for high-entropy keys), show the plaintext once, keep a non-secret prefix for display, support revocation and rotation.
- **"How do you enforce multi-tenancy in an API?"** Derive the tenant from the credential, pass a tenant context explicitly into every data access, and enforce it again in the database (composite foreign keys, possibly row-level security).

---

## Step 2.2: Ingestion schema and the job state machine

### The tables
| Table | One row is… | Key rule enforced **by the database** |
|---|---|---|
| `ingestion_batches` | an upload session ("Q3 contracts") | belongs to one tenant |
| `documents` | the logical document ("Travel Policy") | `external_id` unique per tenant among live docs (partial unique index) |
| `document_versions` | one immutable upload of its bytes | same checksum can't be live twice in a tenant (dedupe) |
| `ingestion_jobs` | one processing run of a version | at most **one active job per version** (partial unique index) |
| `ingestion_job_events` | one state transition | append-only audit trail |

**Composite foreign keys** (`(tenant_id, document_id) → documents(tenant_id, id)`) make a cross-tenant link *impossible to store*: four tests try and the database refuses every one.

**Circular reference:** `documents.current_version_id → document_versions` and `document_versions.document_id → documents`. Neither table can be created first with both keys, so the migration creates both tables, then adds one key with `ALTER TABLE`. Alembic's autogenerate got this wrong (it put the key inside `CREATE TABLE`), which is why **generated migrations are always reviewed**.

**Gotcha:** `ON DELETE SET NULL` on a composite key would null `tenant_id` too, so the job→batch key has no delete action.

### The state machine (`app/ingestion/state.py`)
A pure dictionary `ALLOWED[current] → {next states}`, checked before any SQL. Unit tests verify properties of the whole graph (BFS reachability), not just a few examples:
- every state is reachable from `PENDING`;
- every state can reach a terminal state, so a job can never get stuck forever;
- no self-loops; terminal states have no exits (except a manual retry of `DEAD_LETTER`).

### Compare-and-set in one statement (`app/ingestion/jobs.py`)
```sql
WITH prev  AS (SELECT id, status FROM ingestion_jobs WHERE id = :id FOR UPDATE),
     moved AS (UPDATE ingestion_jobs j SET status = :target, …
               FROM prev WHERE j.id = prev.id
                 AND prev.status = ANY(:expected)      -- compare
                 AND j.attempt = :fence_attempt        -- fence (worker writes)
               RETURNING …, prev.status AS from_status)
INSERT INTO ingestion_job_events (…) SELECT … FROM moved   -- audit, same statement
RETURNING …;
```
| Part | Why |
|---|---|
| `FOR UPDATE` in `prev` | Concurrent callers queue up on the row; the loser re-reads the *new* status and matches nothing |
| `status = ANY(:expected)` | The compare in compare-and-set. Zero rows means someone else already moved the job. |
| `attempt = :fence_attempt` | Fencing token: a worker that lost its lease can't write anymore |
| Event insert in the same statement | The audit row exists if and only if the transition happened |
| Commit right after each transition | Row locks last milliseconds, never a whole task |

### Proving it, not claiming it
| Mutation (deliberately broken code) | Tests that failed |
|---|---|
| Removed the status check from the CAS | 7/9, including "10 concurrent claims → exactly one winner" |
| Removed the fencing check | exactly the stale-worker test |

Both mutations were reverted. This is mutation testing done by hand: if breaking the code doesn't break a test, the test isn't protecting anything.

### Security lint note
ruff's bandit rule S608 flags SQL built with f-strings. Here only fixed fragments from the same module are interpolated, and every *value* is a bound parameter, so the finding is suppressed with a reason. Never suppress it for anything derived from user input.

### Exercises
1. In `test_concurrent_claims_have_exactly_one_winner`, remove `FOR UPDATE` from the CTE and run it 20 times. Does it still pass? Why does the `UPDATE`'s own row lock still protect you, and what would break in the event log?
2. Draw the state graph from `ALLOWED` on paper. Find the path a job takes when the embedding provider is down for 10 minutes.

### Interview questions
- **"Two workers receive the same message. How do you make sure only one processes it?"** An atomic compare-and-set on the job's state in the database. The broker isn't trusted for exactly-once.
- **"What's a fencing token?"** A monotonically increasing number handed out with a lease. Every write must present it, so a worker whose lease expired (GC pause, network partition) can't clobber the new owner's work.
- **"Why enforce invariants with partial unique indexes instead of application checks?"** Under concurrency, check-then-insert races. The index makes the rule atomic and also protects against other writers (scripts, workers).

---

## Walking skeleton W1: text extraction and cleaning

### Why it matters
Every later stage (chunks, embeddings, retrieval, the LLM's answer) sees only this text. **Garbage in, garbage out.** A PDF stores *positioned glyphs*, not paragraphs, so extraction has to rebuild text and gets predictable things wrong.

| Raw artifact | Damage to RAG | Our fix |
|---|---|---|
| Repeated header/footer | Every chunk looks alike → retrieval can't discriminate | Owner's detector: normalized lines at page edges on ≥ 60% of pages |
| `informa-` ⏎ `tion` | Keyword search misses "information" | Re-join when the next line starts lowercase |
| `ﬁ` ligature, non-breaking spaces | Text doesn't match queries | Unicode NFKC normalization |
| Scanned page (no text) | Silent empty answers | Guard: `NO_TEXT_LAYER` (permanent error; OCR in H3) |
| One page in a PDF fails to parse | Losing the whole document | Log it and continue; the guard decides |

### Pure stages
`extract_pdf` / `extract_txt` → `clean_pages` → `guard_has_text`, composed in `extract_document`. File in, text out, no DB or network: 25 unit tests run in 0.2 s. Try it: `uv run python -m app.cli extract your.pdf`.

### Bugs the tests caught (the review lesson)
| Bug | Root cause | Lesson |
|---|---|---|
| Password-protected PDF reported as "corrupt" | Assumed `decrypt()` *raises* on a wrong password. It *returns* `NOT_DECRYPTED`. | Read the library's contract; don't assume |
| Real content deleted as boilerplate on short pages | "First 3 + last 3 lines" covered the whole page | Cap edges at half the page; ignore long lines |
| Tests failing on correct code | Test data varied only by numbers, which *is* a footer after normalization | Test data must look like real documents |

### Key decisions (ADR-0012)
| Decision | Why | Alternative and when to switch |
|---|---|---|
| **pypdf**, page by page | BSD licence, pure Python, light; per-page text gives page citations | Docling (layout, tables) if the evaluation shows table or reading-order failures |
| **Own cleaning code** | Small, testable, and the owner designed the header/footer rule | Unstructured / Docling cleaning when formats multiply (H3) |
| **Guard, not repair**, for scanned pages | Rejecting with `NO_TEXT_LAYER` is honest; OCR is slow and a separate concern | Tesseract + OCRmyPDF (planned), cloud OCR (Textract) on AWS |
| **Permanent** error for no text | Retrying an image-only PDF gives the same result every time | — |

### What breaks if it's done wrong
| Mistake | Symptom you'd see | What protects us |
|---|---|---|
| One string per document | No page numbers → citations impossible | `PageText` per page (test: page numbers survive) |
| Boilerplate detector too greedy | Real sentences vanish on short pages | Edge cap + max line length (tests with 1-, 2-, 7-line pages) |
| Treat a scan as an empty success | The document is "ingested" but never retrieved: a silent hole | Guard + `NO_TEXT_LAYER` (test with an image-only PDF) |
| Treat an encrypted PDF as corrupt | Wrong error message; operator can't act | Explicit `ENCRYPTED_DOCUMENT` (test with a password PDF) |

### Garbled text layers (owner's question, 2026-11-25)
Some old PDFs (likely AC 43-9C, from 1998) are scans with a **bad OCR text layer**: the title reads "U.S. Defxlmmt of Wanspoctation". Our guard only rejects pages with *no* text, so this passes.

| Approach | Problem |
|---|---|
| Keep it | Garbage gets embedded. It is never retrieved (a silent gap), or is retrieved and quoted. |
| Silently delete it | Also a silent gap: the answer was on that page, and nobody knows why the system says "I don't know". |
| ✅ **Detect, flag, re-OCR** | Score each page (e.g. the share of words found in a dictionary), mark low scores as `LOW_QUALITY_TEXT`, log them, and re-run OCR on the page image later. |

**Owner's answer:** "remove the garbled text". Right instinct (don't embed garbage), but removal must be *visible* (flagged and logged), and needs a detector first.

### OCR options (summary; full catalogue in ADR-0012)
| Tool | Type | Trade-off |
|---|---|---|
| Tesseract + OCRmyPDF (planned) | Local, free | Seconds per page on CPU |
| docTR, PaddleOCR | Local deep learning | More accurate, heavier |
| AWS Textract | Cloud, per page | Fits the AWS deployment; tables and forms |
| Vision LLMs | Any LLM API | Great on messy layouts, but **can invent text**: dangerous when answers must quote sources |

### Exercises
1. Run `extract` on a real PDF of yours. Which headers were removed? Anything wrongly removed?
2. Find a word that the hyphenation rule joins incorrectly. *(Hint: compound words.)*
3. Run `uv run python -m app.cli extract data/raw/faa/AC43-9C.pdf`. Is the text readable? Would our guard accept it? What would a "dictionary word ratio" be for its first page?

### Interview questions
- **"How do you handle PDFs in a RAG pipeline?"** Per-page extraction (for citations), cleaning (boilerplate, hyphenation, Unicode), guards for scanned documents, OCR as a separate slow path, and evaluation-driven choice of extractor.
- **"Build or buy document parsing?"** Start simple and permissive-licensed behind an interface; evaluate heavier tools (Docling, Textract) against your own eval set; watch AGPL/GPL licenses for hosted services.
- **"What do you do with a scanned PDF that has a bad OCR layer?"** Don't trust "has text" as "has good text": score text quality per page, flag low-quality pages visibly, and re-OCR them. Never drop content silently.
- **"Why is 'no text layer' a permanent error?"** Retrying is deterministic: the same file gives the same result. Retries are for transient failures (timeouts, 429s); permanent ones go straight to a clear error an operator can act on.

## Walking skeleton W2: chunking

Spec: [docs/specs/w2-chunker.md](../specs/w2-chunker.md) · Code: `app/ingestion/chunking/` · Lesson in chat 2026-12-16/17 (Q5–Q8).

### Why chunk at all (Q5)
- **One embedding per document averages the meaning.** AC 43.13-1B covers dozens of topics. Its single vector is a blend, so "minimum rivet spacing" doesn't land near it.
- **Whole documents don't fit.** `text-embedding-3-small` accepts about 8,191 tokens per input.
- **Citations need small units.** A chunk carries its page range; "somewhere in 300 pages" is not a citation.
- *Don't confuse this with* **lost in the middle**. That is an LLM effect on the generation side: facts in the middle of a long prompt are used less. It matters again in W5.

### Tokens, not characters (Q6)
- A tokenizer learns frequent pieces. Plain English averages about 4 characters per token. Part numbers like `MS20470AD4-5` split into many small tokens.
- Count in **the embedding model's own tokenizer** (`cl100k_base` for `text-embedding-3-small`). The model enforces its limit in those tokens, cost is per token, and W3's batcher sums token counts.
- A character-based cutter breaks twice on technical text. It makes chunks of uneven token size, and it can cut a part number in half.

### Where to cut and why overlap (Q7, Q8)
- **Recursive splitting:** blank line → new line → sentence end → space → hard cut, going down only for pieces that are still too big. A 1,200-token paragraph with no breaks is cut **between sentences**, not at exactly token 500.
- **Overlap** repeats the last ~10% so a list or rule cut at a boundary appears whole in some chunk. It costs storage and embedding calls, and can put near-duplicates in the top 5.
- **Chunk step** = size − overlap. With 500/50 and 1,000 tokens, a naive sliding window gives 0–499, 450–949 and 900–999. The last window holds only 50 new tokens; with 950 tokens it would be *pure overlap*. Our packer never emits a chunk without new text.

### Recursive vs. semantic chunking
| | Recursive + token-aware (chosen) | Semantic |
|---|---|---|
| Cuts at | Structure (paragraphs, sentences, spaces) | Where the meaning of neighbouring sentences changes |
| Cost | No API calls | One embedding per sentence just to decide the cuts |
| Evidence | Competitive when tuned (Chroma, *Evaluating Chunking Strategies for Retrieval*) | Gains inconsistent, not worth the compute vs. fixed-size (Qu, Tu & Bao, NAACL Findings 2025, arXiv 2410.13070) |

Our rule: no claim either way until the EV baseline measures it on the FAA golden set.

### How the code works

```mermaid
flowchart TD
    A["W1 pages (page number + text)"] --> B{"Only whitespace?"}
    B -- yes --> SKIP["Skip the page"]
    B -- no --> C["1. SPLIT the page"]
    C --> D{"Piece fits in 500 tokens?"}
    D -- yes --> P["Pieces, in order"]
    D -- no --> E["Cut at the next rung:<br/>blank line, new line, sentence end,<br/>space, hard cut"]
    E --> D
    P --> F["2. PACK: take the next piece"]
    F --> G{"Chunk + piece fits in 500 tokens?"}
    G -- yes --> H["Add the piece to the chunk"]
    G -- no --> I["Close the chunk (output)"]
    I --> J["New chunk starts with overlap:<br/>last whole words, up to 50 tokens"]
    J --> H
    H --> K{"More pieces?"}
    K -- yes --> F
    K -- no --> L["Close the last chunk (output)"]
```

**Worked example** (chunk size 10, overlap 2, 1 word = 1 token). One page with two paragraphs: `p1 … p7.` (7 words), a blank line, `q1 … q6.` (6 words).

| Step | What happens | Result |
|---|---|---|
| Split | 13 words > 10, so cut at the first rung that occurs: the blank line | Pieces: A = 7 words, B = 6 words |
| Pack A | Empty chunk + A = 7 ≤ 10 | Chunk 1 = A |
| Pack B | 7 + 6 = 13 > 10 | Close chunk 1 = `p1 … p7.` |
| Overlap | Last whole words of chunk 1, up to 2 tokens: `p6 p7.`; 2 + 6 = 8 ≤ 10 | Chunk 2 starts with `p6 p7.` |
| Pack B | Add B | Chunk 2 = `p6 p7. q1 … q6.` (8 words), the last chunk |

1. **Split** each page into pieces that fit (`_split` walks the ladder; `_hard_cut` uses a binary search for the longest prefix that fits, so text is only divided, never changed).
2. **Pack** pieces in order (`chunk_pages`). Before adding a piece, count the *joined* text, because BPE token counts don't simply add up. When it won't fit, close the chunk and start the next with `_overlap`: the last whole words, at most 50 tokens, shrunk if overlap + next piece wouldn't fit.
3. Pages are joined with a paragraph break, so a chunk can span pages and records `page_start`/`page_end`.
4. The chunker depends on a one-method `TokenCounter` protocol, not on tiktoken. Tests use a 1-word-1-token fake, so expected results can be checked by counting words. It's like injecting an interface in NestJS.

### What breaks if it's done wrong
| Mistake | Symptom | Test that guards it |
|---|---|---|
| Counting characters | Chunks over the model limit → 400 errors in W3 | `test_every_chunk_is_within_the_limit_and_not_empty`, real-tokenizer test |
| `<` vs `<=` at the limit | 500 tokens becomes 2 chunks, or 501 becomes 1 oversized chunk | `test_e7_*` |
| Sliding window without a tail rule | Duplicate "pure overlap" chunks in the top 5 | `test_e3_tail_made_only_of_overlap_is_not_emitted` |
| Non-deterministic output | A retry gets different chunk IDs; old vectors are left behind | `test_same_input_gives_the_same_chunks` |
| Gluing pages without a separator | "…rivet" + "spacing…" becomes "rivetspacing" | `test_t2_chunk_spans_a_page_break` |
| tiktoken's default on `<|endoftext|>` | It raises, and ingestion of that document fails | real-tokenizer test (`disallowed_special=()`) |

### Exercises
1. In `test_t3_*`, change the overlap to 0 and predict the chunks before running the test.
2. Run `ingest` (W2b) on one FAA PDF and look at the min/avg/max token line. Which chunk has the fewest tokens, and why?

### Interview questions
- **"Why 500 tokens with 50 overlap?"** A common starting point that sits far below the 8,191-token limit and balances focus against context. I tune it with the evaluation set (Hit@5), and claim nothing until it's measured.
- **"A retry re-runs chunking. Why no duplicate vectors?"** The chunker is deterministic, IDs are `uuid5(version_id:chunk_index)`, and the database write and Qdrant upsert overwrite by ID.
- **"Why not semantic chunking?"** It costs an embedding per sentence, and published comparisons show inconsistent gains. Start with structure-aware recursive splitting and measure.

## Walking skeleton W2b: saving chunks (idempotent and atomic)

Code: `app/ingestion/chunk_store.py`, `app/ingestion/ingest.py`, CLI `ingest`, migration `08c2872510bc` · Lesson in chat 2026-12-17/18 (Q9, Q10, K1–K4).

### Owner decisions (K1–K4, 2026-12-18)
| # | Question | Decision |
|---|---|---|
| K1 | Where the original file goes | **Object storage** (SeaweedFS locally, S3 on AWS), like the upload API will. The raw file is the *source of truth*: chunks and vectors are derived data that can always be rebuilt from it |
| K2 | The same file ingested twice | **Reuse** its version (found by SHA-256 checksum) and rebuild its chunks |
| K3 | Job rows now? | **No.** Version status only; the job state machine comes with H2 (Celery) |
| K4 | Keyword-search column now? | **No.** `search_vector` + GIN index come with H4 (hybrid search) |

### Idempotency (Q9): the same run twice gives the same result
Naive "just INSERT" adds 40 more rows on a retry. Upsert by ID (`INSERT … ON CONFLICT (id) DO UPDATE`) fixes duplicates but not **leftovers**:

| `chunk_index` | Run 1 (40 chunks) | Run 2 (25 chunks, upsert only) | Result |
|---|---|---|---|
| 0–24 | old text | overwritten | fresh |
| 25–39 | old text | never touched | **15 stale rows** returned by search, cut at the old boundaries |

Fix: **delete the version's chunks, then insert the new ones.** Plus deterministic IDs `uuid5(version_id:chunk_index)` (D-7), so W4's Qdrant upsert overwrites the same points.

### Atomicity (Q10): delete and insert in ONE transaction
If they commit separately, a crash between them leaves the version with **zero** chunks: the document silently disappears from search. In one transaction, a crash means Postgres rolls back and readers still see the old chunks; a commit swaps them all at once. `save_chunks` therefore never commits; its caller commits once.

```mermaid
sequenceDiagram
    participant CLI as CLI ingest
    participant W as ingest_file
    participant S3 as Object storage
    participant PG as Postgres
    CLI->>W: path, tenant
    W->>W: read + SHA-256 + extract + chunk (worker thread)
    W->>PG: SELECT live version by (tenant, checksum)
    alt new file
        W->>S3: PUT tenants/{t}/documents/{d}/{v}
        W->>PG: INSERT document, version (PROCESSING)
    else already ingested (K2)
        W->>W: reuse the version
    end
    W->>PG: DELETE chunks of the version
    W->>PG: INSERT all chunks (one executemany)
    CLI->>PG: COMMIT (everything above, or nothing)
```

### How the code works
1. **Pure steps first.** Reading, hashing, extracting and chunking happen before any write, so a file without text (`NO_TEXT_LAYER`) leaves nothing behind. They run in `asyncio.to_thread`: they block (file I/O, PDF parsing, tokenizing), and on the event loop they would stall every other request once H1 calls this from the API.
2. **Dedupe by checksum.** The same bytes in the same tenant find the existing version (K2). Another tenant's identical file is a separate document: dedupe never crosses tenants.
3. **Upload before the rows exist.** If the upload fails, no row points at a missing object. If the commit fails afterwards, an unreferenced object is left over: harmless and cleanable. The reverse order could leave a row pointing at nothing.
4. **Storage key from IDs only:** `tenants/{tenant_id}/documents/{document_id}/{version_id}`. The user's filename never becomes a path (path traversal, odd characters).
5. **`save_chunks`**: `DELETE … WHERE tenant_id AND document_version_id`, then one `INSERT` with many parameter sets. Postgres enforces the rest: composite tenant foreign keys, `UNIQUE (document_version_id, chunk_index)`, and CHECKs (`token_count > 0`, `chunk_index >= 0`, `1 <= page_start <= page_end`).
6. The version stays `PROCESSING`. It becomes `ACTIVE` (searchable) only in W4, after its vectors are indexed. `pipeline_version` records how it was chunked (`w2/cl100k_base/500-50`) so a later chunker change can find what to re-index.

**Production order differs** (docs/ingestion-workflow.md §1): the API uploads and registers first, returns `202`, and a Celery worker extracts and chunks later (H1/H2). The pieces stay the same; only who calls them changes.

### What breaks if it's done wrong
| Mistake | Symptom | Test that guards it |
|---|---|---|
| Insert without delete | Duplicate chunks on every retry | `test_saving_twice_gives_the_same_rows` |
| Upsert by ID only | Stale chunks when a re-run produces fewer | `test_fewer_chunks_on_rerun_leave_no_stale_rows` |
| Delete and insert in separate transactions | A crash leaves zero chunks | `test_a_failed_save_keeps_the_old_chunks` |
| Random chunk IDs | Duplicate vectors on every retry (W4) | `test_same_version_and_index_give_the_same_id` |
| Changing the ID namespace | Every stored ID changes; old Qdrant points orphaned | `test_namespace_never_changes` |
| Plain FK on `document_version_id` instead of the composite `(tenant_id, document_version_id)` | A chunk can point at another tenant's version | `test_chunk_cannot_point_at_another_tenants_version` |
| Dedupe without `tenant_id` | Tenant B's upload "reuses" tenant A's document | `test_same_file_in_another_tenant_is_a_separate_document` |
| Writing before extracting | Half-registered documents for unreadable files | `test_file_without_text_writes_nothing` |

### Exercises
1. Run `docker compose up -d`, create a tenant, then `uv run python -m app.cli ingest <an FAA PDF> --tenant <slug>` twice. Predict the second output's `status:` line before running it. Then check `SELECT count(*) FROM document_chunks`.
2. In `chunk_store.py`, move the `DELETE` after the `INSERT`. Which test fails, and why?

### Interview questions
- **"A worker retries chunking after a crash. Why no duplicates and no stale chunks?"** Delete the version's chunks and insert the new ones in one transaction, with IDs derived from version and position. Retrying replaces; it never appends.
- **"Why keep the original file once it's chunked?"** It's the source of truth. A chunker fix or a new embedding model means re-processing, and citations need a download link. Without it you'd ask the customer to upload everything again.
- **"Why upload to object storage before writing the database rows?"** The failure that's left over is an orphaned object (harmless and cleanable), never a row pointing at a missing file.

## Hardening H1: the upload API (done, PR #33, 2026-12-20)

Scope ([ADR-0015](../adr/0015-roadmap-aligned-local-and-public-v1.md), tracker l3-1, target 2026-12-22): `POST /v1/documents` + `GET /v1/documents/{id}`, store the file, dedupe, size and type limits, process **inline** (until H2 adds the worker queue). Code: built 2026-12-20 in slices S1–S4 (see "How the code works") · Lessons in chat 2026-12-19/20 (L1–L5, Q1–Q10).

### Owner decisions so far
| # | Question | Decision | Why |
|---|---|---|---|
| U1 | Upload format | **Streaming multipart**: feed `request.stream()` into `python-multipart`'s low-level parser and count, hash and sniff each file part as it arrives | Matches the approved design (`api-specification.md` multipart; `ingestion-workflow.md` stage 1 "streamed, never fully in memory"), so no ADR. Enforces the limit mid-stream. Rejected: raw body (changes the API spec, needs an ADR), FastAPI `UploadFile` (parses the whole form to disk before the handler can check the size) |
| U2 | Filename / Content-Type disagree with the bytes | **The bytes decide.** The claimed type is logged next to the detected one, and the response carries `detected_type` | The bytes are the only signal we can check. Rejecting on client claims blocks honest users (`report.PDF`, `application/octet-stream`) and stops no attacker |
| U3 | Response for a duplicate upload | **`200` with the existing document** (`"outcome": "duplicate"`); a new document gets **`201`** (`"outcome": "created"`) | Idempotent create: a double-click or a retry after a timeout is harmless. Matches the batch spec's `duplicate` outcome. Rejected: `409` (every client needs special code for a non-error) |
| U4 | Another tenant's document | **Keep `404`** ([ADR-0008](../adr/0008-tenant-isolation-strategy.md)) | The owner first argued for `403` with a clear message; after the oracle argument (only a prober ever sees it; GitHub returns `404` for private repos) the owner chose to keep `404`. `403` stays right for role failures *inside* a tenant |
| U5 | What a failed upload leaves behind (poison PDF) | **`422` with the error code, no row stored** | Matches `ingest_file`'s "pure steps first"; no migration; no poison file kept in S3. Inline processing tells the client at once. From H2, the job row's existing `error_code` records failures. Rejected: a stored `FAILED` version (needs a migration or job rows now, against K3) |
| U6 | Containing hangs and memory bombs | **A fresh child process per parse**, killed after a timeout and capped in memory (`RLIMIT_AS`); numbers set in config | Python can't kill a thread (Q9), so `wait_for` around `to_thread` only stops the waiting. A process can be killed and its memory capped. Rejected: thread + `wait_for` (leaks threads); waiting for H2 (fails the production bar) |

Already decided elsewhere: **50 MB per file**, configurable (requirement A-5) · inline processing until H2 (ADR-0015).

**Implementation plan decisions (owner chose the recommendations, 2026-12-20):**
| # | Question | Decision | Why |
|---|---|---|---|
| P1 | Does a duplicate upload re-process the file? | **No.** The API looks for a live duplicate *before* parsing and returns it at once | Otherwise anyone can burn CPU by re-uploading one file. The CLI keeps K2 (re-chunk) |
| P2 | Numbers (all in config, `NEXUS_*`) | **50 MiB** per file · **120 s** upload deadline · **60 s** extraction timeout · **1 GiB** child memory cap · **2** parses at once per API process | 50 MiB is requirement A-5; 120 s fits 50 MiB at about 4 Mbit/s; worst case 2 × 1 GiB fits a small VM. **Not load-tested yet** (Phase 7), so no capacity claim |
| P3 | S3 for local integration tests (no Docker in the cloud container) | The **pinned SeaweedFS 4.54 binary** (the `docker-compose.yml` version) next to a local Postgres | Same server as CI and compose, so the tests mean the same thing |

### L1: streaming and the size limit
- **Naive:** `body = await request.body()` then `if len(body) > LIMIT`. The whole body is in RAM (briefly about 2×, because Starlette joins the pieces) before the check runs, and the server waits for every byte. Size × concurrency → OOM kill → every tenant's requests on that process die.
- **`Content-Length` can't be the guard:** chunked uploads don't send it, the client writes it, and it measures the whole multipart body, not the file. Use it only as a cheap early reject.
- **Fix:** count bytes while streaming to a temp file and stop at the first piece past the limit → `413 Content Too Large`. Memory stays at about one piece per request.
- **Boundary:** `if total > LIMIT` accepts a file of exactly `LIMIT` bytes; `>=` would reject it (off-by-one). Test both `LIMIT` (accepted) and `LIMIT + 1` (413).
- Layers: early reject on `Content-Length` → byte count in the app → reverse-proxy limit (nginx / ALB) in Phase 6.

**How `request.stream()` works:** pull-based. uvicorn reads the socket (up to about 64 KiB at a time) and passes ASGI messages `{"body": …, "more_body": …}`; Starlette's async generator yields each `body`. Piece sizes depend on the network (1 byte to about 64 KiB). If the app is slow, uvicorn stops reading the socket (backpressure), so memory stays bounded. The stream can be read once. There is no read deadline by default (slowloris), so H1 needs one. Our only middleware (`request_context.py`) is pure ASGI and doesn't read the body.

**How `python-multipart` fits:** a state machine. `parser.write(piece)` takes pieces of any size and fires callbacks (`on_part_begin`, `on_header_*`, `on_part_data`, `on_part_end`, `on_end`). It handles a boundary split across two pieces, which is why we don't write our own. Callbacks are synchronous. Starlette's own parser only records events in them and handles the events in the async loop; **ours does the work inside the callbacks** (count, hash, sniff, write to the temp file), because all of it is fast, synchronous and bounded by the piece size. A limit breach raises `UploadError` inside the callback, and the exception comes out of `parser.write(...)`.

TypeScript equivalent: `for await (const chunk of req)` with busboy / Multer `limits.fileSize`.

### L2: the real file type (magic bytes)
- Extension and `Content-Type` are written by the client (browsers guess from the extension). `MIME_TYPES_BY_SUFFIX` is fine for the CLI, not for uploads.
- **Magic bytes:** PDF starts with `%PDF-` (`25 50 44 46 2D`). Plain text has no signature: we accept it when the first 8 KiB contain **no binary control bytes** (anything below `0x20` except tab, LF, FF, CR). As built, there is **no UTF-8 check**: the text extractor falls back to cp1252, so a Windows-1252 file is still readable text.
- **Allowlist** (PDF, TXT), not a denylist → `415 Unsupported Media Type`, code `UNSUPPORTED_TYPE`.
- **Buffer before deciding:** pieces can be tiny (`b"%PD"`), so collect the first 8 KiB, or the whole file if it is smaller, then sniff once.
- **Magic bytes are a type gate, not a security check.** An attacker can start any file with `%PDF-`. Safety comes from strict parsing (`extract_pdf` turns `PdfReadError` into `CORRUPT_DOCUMENT`), never executing content, parser limits, and safe serving headers later (`X-Content-Type-Options: nosniff`, `Content-Disposition: attachment`). A valid PDF is not automatically a safe one.

### L3: two identical uploads at once
Already in the repo: `find_live_version` (`ingest.py:70`) and the partial unique index `uq_document_versions_tenant_checksum_live` on `(tenant_id, checksum_sha256)` for live versions (`models/ingestion.py:149`). Missing: turning the index's refusal into a "duplicate" answer (today the loser gets a 500).

```mermaid
sequenceDiagram
    participant A as Request A
    participant B as Request B
    participant PG as Postgres
    A->>PG: SELECT live version (tenant, checksum) → none
    B->>PG: SELECT live version (tenant, checksum) → none
    A->>PG: INSERT version (flush, not committed)
    B->>PG: INSERT version → waits for A
    A->>PG: COMMIT
    PG-->>B: unique_violation (IntegrityError)
    B->>PG: ROLLBACK, re-read the winner
    B-->>B: 200 "duplicate" with A's document_id
```

- **Check-then-act (TOCTOU):** the "does it exist?" answer is stale by the time you act on it.
- **Why not `asyncio.Lock`:** it only works inside one process. The unique index works across any number of API containers.
- **Postgres waits:** an INSERT that clashes with an uncommitted row blocks until that transaction ends. If A commits, B gets `unique_violation`. If A rolls back, B's INSERT succeeds.
- **Three bugs to avoid:** (1) treating every `IntegrityError` as a duplicate. Check `error.orig.diag.constraint_name` (psycopg 3) and re-raise anything else. (2) Assuming the re-read finds a row (`existing` can be `None`). (3) Wrapping only `commit()`: SQLAlchemy sends the INSERT at `flush()` (`ingest.py:152`), so the error comes from inside `ingest_file`.
- The loser leaves an orphaned S3 object (accepted in W2b, cleanable).

### L4: 404, not 403, for another tenant
- **IDOR / BOLA:** fetching by ID alone (`session.get(Document, id)`) returns another tenant's document. OWASP API Top 10, number 1.
- **403 is an oracle:** it confirms the ID exists. UUIDv7 IDs start with a timestamp, so an unguessable ID is never the security; the check is.
- **Fix:** put the tenant in the query (`WHERE id = :id AND tenant_id = :tenant`), and `None` → one identical 404. `tenant_id` comes from the API key (`CurrentTenant`), never from the request.
- The test compares the **bodies** of "other tenant's ID" and "random ID", not just the status codes.
- **Why the tenant goes in the `WHERE` clause (Q7):** another tenant's row never enters memory, so nothing added between a fetch and a check (a log line, an error message, a `DELETE`) can touch it; "missing" and "not yours" share one code path; and the safe pattern is the one that gets copied. *What you never load, you can never leak.*
- **Dedupe is tenant-scoped too (Q8):** the same PDF uploaded by tenant B is a new document (`201`), because the index is `(tenant_id, checksum)` and `find_live_version` filters by tenant. A global `checksum` index would tell B that another tenant holds this exact file, hand B tenant A's `document_id`, and leave B's own copy unsearchable.

### L5: a poison PDF fails safely
| Kind of poison | Today | H1 |
|---|---|---|
| Known bad file (encrypted, corrupt, no text, too many pages) | `ExtractionError` with a code, nothing written | `422` with that code (U5) |
| Unexpected exception inside pypdf | `500` (only `PdfReadError`, `ValueError`, `OSError` are caught) | Caught at the process boundary → `422` with a generic code; stack trace logged |
| Hang (endless loop) | the request never ends; a thread is stuck forever | Child process killed after the timeout → `422` |
| Memory bomb | OOM kill of the whole API process | `RLIMIT_AS` makes the child fail alone → `422` |

**`asyncio.to_thread`** runs a blocking function in the loop's default `ThreadPoolExecutor` (`min(32, cpus + 4)` threads, 8 in the dev container), copying contextvars so log lines keep the request ID. It keeps the event loop responsive for I/O, but gives no CPU parallelism (the GIL) and can't be stopped.
**`asyncio.wait_for` / `asyncio.timeout`** cancel cooperatively: `CancelledError` is raised at the task's next `await`. Around `to_thread` that only stops the *waiting*: a demo (2-second timeout on a 6-second function) showed the thread printing until 6 s, and `asyncio.run` waiting for it at shutdown. TypeScript equivalent: `Promise.race([work, timeout])`.
**Generators are lazy (Q10):** calling `extract_pdf(path)` runs nothing; its errors appear where it is iterated. Wrap the iteration (or `list(...)` it) inside the `try`.

### How the code works
```mermaid
flowchart TD
    A[POST /v1/documents] --> B{Content-Length far over the limit?}
    B -- yes --> E413[413 FILE_TOO_LARGE]
    B -- no --> C[receive_upload: stream multipart under the 120 s deadline]
    C -- byte count over the limit --> E413
    C -- first 8 KiB not PDF or text --> E415[415 UNSUPPORTED_TYPE]
    C -- too slow --> E408[408 UPLOAD_TIMEOUT]
    C -- body received, temp file + SHA-256 --> D{live duplicate in this tenant?}
    D -- yes --> R200[200 duplicate]
    D -- no --> F[IsolatedExtractor: parse in a child process]
    F -- bad file, hang, memory bomb, crash --> E422[422 with the error code, nothing stored]
    F -- pages --> G[chunk, upload to S3, register inside a savepoint]
    G -- lost the race: live-checksum constraint --> R200
    G -- registered --> R201[201 created]
```
| File | Role |
|---|---|
| `app/ingestion/upload.py` | `receive_upload`: an async context manager. Feeds `request.stream()` into `MultipartParser`; the callbacks count (`>` limit → 413), hash, sniff after 8 KiB and write the temp file. The temp file is always deleted on exit, success or error |
| `app/ingestion/extraction/sniff.py` | `sniff_mime_type(head)`: `%PDF-` at offset 0, or no binary control bytes → text; otherwise `None` (415) |
| `app/ingestion/extraction/isolated.py` | `IsolatedExtractor.extract`: a semaphore slot, then a child process (forkserver, parser preloaded) with `RLIMIT_AS`; the answer comes back over a one-way pipe. Timeout, crash or no answer → kill + `ExtractionError`. Also kills the child if the caller is cancelled |
| `app/ingestion/ingest.py` (**H2 replaced this** with `submission.py`, see "Hardening H2") | `ingest_upload`: duplicate check first (P1) → extract → chunk → S3 → register in `begin_nested()`. Catches only the `uq_document_versions_tenant_checksum_live` violation and re-reads the winner. Does not commit: the route does |
| `app/ingestion/documents.py` | `get_document(session, tenant_id, id)`: the tenant is in the `WHERE` clause (L4) |
| `app/api/routes/documents.py` | The two routes; `asyncio.timeout` around receiving only (`reschedule(None)` once the body is in); the token counter is built on first use |
| `app/api/errors.py` | Problem-details (RFC 9457) responses: `type`, `title`, `status`, `detail`, `code`, `request_id`, media type `application/problem+json` |

**Why a savepoint:** a failed INSERT aborts the whole Postgres transaction. `session.begin_nested()` (a `SAVEPOINT`) rolls back only the registration, so the same session can still re-read the winner after a lost race.

### What breaks if it's done wrong (and the test that proves it isn't)
| Mistake | Effect | Test |
|---|---|---|
| `>=` instead of `>` | a file of exactly the limit gets 413 | `test_a_file_of_exactly_the_limit_is_accepted` (unit + API) |
| Sniff the first piece only | a valid PDF sent in 1-byte pieces gets 415 | `test_one_byte_pieces_give_the_same_result` |
| No deadline on the body | slowloris holds a connection forever | `test_a_slow_upload_hits_the_deadline` |
| `wait_for` around a thread | a hung parse keeps a thread for ever | `test_a_hanging_parse_is_killed_at_the_timeout` (pid gone in under 4 s) |
| No memory cap | a memory bomb OOM-kills the API process | `test_a_memory_bomb_fails_in_the_child_only` |
| Catch every `IntegrityError` | a real bug (missing tenant) reads as "duplicate" | `test_other_integrity_errors_are_not_reported_as_duplicates` |
| No savepoint | the loser's session is unusable; 500 | `test_two_identical_uploads_at_once_make_one_document` |
| Fetch by ID, then check the tenant | another tenant's document leaks | `test_another_tenants_document_looks_exactly_like_a_missing_one` |
| Keep the request's read transaction open during slow work (F1) | each upload holds a pooled connection for minutes; about 10 slow uploads exhaust the pool (5 + 5) and every other request times out | `test_a_slow_upload_does_not_hold_a_connection_while_streaming`, `test_a_parse_in_progress_does_not_hold_a_connection` (pool of one) |

### Planned tests (to write first)
Exactly `LIMIT` accepted, `LIMIT + 1` → 413 with no `Content-Length` and no temp file left · a valid PDF fed in 1-byte pieces is accepted · wrong type → 415 · a renamed file is typed by its bytes · duplicate → 200 with the same `document_id` · two uploads at once → one document, one `created`, one `duplicate` (real Postgres) · a non-checksum `IntegrityError` is not reported as a duplicate · other tenant → 404 with a body identical to a random ID's · poison PDF ends failed with no crash (L5).

All written first and passing (2026-12-20): unit `test_sniff.py`, `test_upload.py`, `test_isolated.py`; integration `test_ingest_upload.py`, `test_documents_api.py`.

### Check-question results (honest record)
| Q | Topic | Result |
|---|---|---|
| Q1 | Naive `request.body()` with 200 MB | (a) ✅; (b) memory ✅, time cost missed |
| Q2 | `>` vs `>=` at exactly the limit | ❌ reversed; full answer given |
| Q3 | Detector on a 3-byte first piece | (a) ✅; (b) ❌ (proposed the NUL check); answer given; restated as "if smaller than 8 KB", partly right, corrected |
| Q4 | What magic bytes protect | stuck → full answer given; restatement ("pypdf validates") mostly right, corrected: valid ≠ safe |
| Q5 | INSERT against an uncommitted duplicate | (a) partly right ("might wait": it always waits); (b) ✅ |
| Q6 | Bug in the duplicate handler | `existing` may be `None` ✅; catch-all `IntegrityError` → answer given |
| Q7 | Tenant in `WHERE` vs fetch-then-check | ❌ argued for `403` instead; full answer given; kept `404` (U4) |
| Q8 | Same file in another tenant | (a) ❌ (said `200 duplicate`; it is `201`); (b) partly ("checksum leaks": the leak is that the file exists in another tenant, plus its ID); full answer given |
| Q9 | `wait_for` around `to_thread` on an endless loop | (a) ✅ (a 5xx); (b) ❌ (said the thread is terminated); full answer given, plus a demo |
| Q10 | `try` around a generator call | ❌ for the reason; "move the join into the `try`" would fix it; full answer given |

### Review gate (PR #33, 2026-12-20)
| Q | Question | Result | The point |
|---|---|---|---|
| R1 | 2 s upload deadline; body in 1 s, parse takes 5 s: what status? | Partly right: the status comes from processing, not a timeout; the mechanism was missed | `deadline.reschedule(None)` switches the deadline off once the body is in, so the deadline covers *receiving* only → `201`. Parsing has its own 60 s limit in the child process |
| R2 | Register without `begin_nested()`, lose the race: what does the client get? | ❌ (said "421", and that the other upload then goes in); answer given | The failed INSERT puts the whole Postgres transaction in the *aborted* state: every later statement fails ("current transaction is aborted") until a rollback, and SQLAlchemy's session refuses queries too. The re-read of the winner fails → `500`. The savepoint rolls back only the registration, so the re-read works → `200 duplicate` |
| R3 | Drop `+ FORM_OVERHEAD_BYTES` from the early check | ✅ "Content-Length is the request length" | It measures the whole multipart body: file + boundary lines + part headers. A file of exactly 50 MiB has a body a few hundred bytes larger, so it would get a wrong `413` (the Q2 off-by-one in a new form). The exact file limit is still enforced while streaming |

### Defense (PR #33, 2026-12-20): defended ✅
| Q | Question | Result | The point |
|---|---|---|---|
| D1 | (code-reading) the client disconnects mid-parse: what happens to the child? | ✅ The owner said the work goes on and `finally` always runs. **Claude's premise was wrong**: a test on uvicorn 0.56 / Starlette 1.10 showed a disconnect does *not* cancel the handler | Mid-body: `ClientDisconnect` → `400`, temp file deleted. Mid-parse: the parse finishes and is stored; a retry gets `200 duplicate`. The kill in `finally` runs on shutdown, on a caller's own timeout and on any exception |
| D2 | Why a child process, not a thread with `wait_for`? | ✅ can be killed; own address space | Add: `RLIMIT_AS` caps the child alone; a C-level crash kills only the child. Cost: process start (forkserver preload) and pickling the result |
| D3 | 10× uploads: what breaks first? | Partly: queueing ✅; "OOM" ❌ (parsing is capped at 2 × 1 GiB and waiting uploads are on disk) | What broke first was the **database pool** → finding F1, fixed in the PR. H2 then answers `202` in under a second and parses in separately scaled workers |

**F1 (finding 1):** the API-key lookup and the duplicate check left their read-only transaction open, so each upload held a pooled connection (*idle in transaction*) through streaming and parsing. Fix (owner chose option A): end the read-only transaction after the key lookup (in the auth dependency, so every route benefits) and after the duplicate check. Rejected: B, short sessions inside `ingest_upload` (bigger change H2 rewrites anyway); C, defer to H2 (fails the production bar).

### Interview questions
- **"How do you enforce an upload size limit?"** Count bytes while streaming and stop at the first piece past the limit; `Content-Length` is only an early reject because it can be missing and the client writes it. Add a proxy limit in front.
- **"How do you know a file's real type?"** Magic bytes against an allowlist, buffered so piece boundaries don't matter. It's a routing gate, not malware detection; strict parsing and never executing or rendering the content give the safety.
- **"Two identical uploads arrive at the same moment. What happens?"** Both pass the lookup; the partial unique index lets one win. The loser waits, gets `unique_violation` for that named constraint, rolls back, re-reads the winner and answers `200 duplicate`.
- **"Why 404 instead of 403 for another tenant's document?"** 403 confirms the ID exists. With the tenant in the `WHERE` clause, "missing" and "not yours" are the same code path and the same response.

### Exercises
1. In a Python shell: `b"%PD".startswith(b"%PDF-")`. Then write the 3-line buffer loop that fixes it.
2. Open two `psql` sessions. In session 1, `BEGIN;` and insert a version; in session 2, insert the same `(tenant_id, checksum)`. Watch session 2 wait, then `COMMIT` or `ROLLBACK` session 1 and predict what session 2 prints each time.

## Hardening H2: background workers (started 2026-12-27)

Scope: tracker l3-6, target 2027-01-06. Spec: [h2-background-workers.md](../specs/h2-background-workers.md). Four lessons in chat on 2026-12-27, told as the story of a laundry.

### Lesson 1: the ticket
| | |
|---|---|
| Naive way | The customer waits at the counter until the washing is done. Our upload does this today |
| Why it breaks | Long waits, a line at the counter (two files at a time), and an OpenAI outage means uploading again |
| Better way | Check the file, save it, hand out a ticket (`202 Accepted` + job number). Everything slow comes later, in a worker |

A ticket is a promise, so the file must be **saved before** it is handed out.

### Lesson 2: the notebook and the bell
The **notebook** is the job table in Postgres, the **bell** is a message in Redis. Only ringing the bell leaves no record. So: write in the notebook first, then ring. After a crash between the two steps, the job is still in the notebook.

**Queue, not cache.** The order "database first, then Redis" looks like caching, but a lost cache entry is read again, while a lost message means the work never happens until someone notices.

NestJS comparison: Celery + Redis is what BullMQ + Redis is in Node.

### Lesson 3: the washer who faints, or only sleeps
- **Faints:** he wrote "mine until 10:07" (a **lease**) and keeps moving it forward while he works (a **heartbeat**). When it runs out, someone else may take the job and continues from the last saved step (the **checkpoint**).
- **Sleeps and wakes up:** he doesn't know that he slept. Every attempt has a number, and the notebook accepts only the newest (a **fencing token**).

### Lesson 4: the evening check
A **sweeper** walks through the notebook every minute. A job that waits too long: ring again. A lease that ran out: back in the line. Ringing twice is harmless, because only one worker can take the job. A lost message costs time, never the work. A job that fails three times goes to the **dead letter** shelf.

### How the code works (S1 to S6)
| File | What it does |
|---|---|
| `failures.py` | Pure rules: which kind of failure is it, and what happens next |
| `job_runner.py` | Takes a job, keeps its lease alive next to the work, stops when the job is lost, records failures. Knows nothing about PDFs |
| `stages.py` | The work itself: `run_extract` and `run_embed` |
| `job_queue.py` | `put_in_line`: notes in Postgres that a job was sent, and sends the message |
| `submission.py` | The upload's part: duplicate? room in the line? save the file, then document + version + job in one transaction |
| `api/routes/jobs.py` | `GET /v1/jobs/{id}`, the ticket's status |
| `sweeper.py` | Once a minute: finds stuck jobs in Postgres and moves them on |
| `dead_letter.py` | The shelf: `dead-jobs` lists it, `retry-job` gives a job three new tries |
| `app/worker/` | The programs: `python -m app.worker extract`, `embed` or `sweep`. The only place that knows Celery |

```mermaid
flowchart LR
    Q[QUEUED] -->|take| X[read the file] --> C[cut] -->|passages + CHUNKED, one transaction| K[CHUNKED]
    K -->|take| E[get vectors] --> V[write to Qdrant] -->|searchable + COMPLETED, one transaction| D[COMPLETED]
```

**Notebook and bell can't be changed in one step**, because Postgres and Redis share no transaction. So `put_in_line` locks the job, writes "sent", sends the message, and then commits:

| What goes wrong | What happens |
|---|---|
| The worker is faster than our commit | It waits for the lock, then takes the job |
| Redis is down | Everything is undone; the job still says "never sent", and the sweeper finds it |
| We crash after sending | The worker finds an unchanged job and does nothing; the sweeper sends again |

**What an upload does now, in order.** The order is the point: whatever breaks, the user never holds a ticket for a file we don't have.

| Step | If it fails |
|---|---|
| 1. Same file already here? → `200` with the old ticket | |
| 2. Fewer than 5,000 unfinished jobs? | `429`, nothing saved |
| 3. Save the file in object storage | `503`, no ticket |
| 4. Document + version + job, one transaction | Error, no ticket; an unused file stays in storage |
| 5. Ring the bell (Redis) | Nothing: `202` anyway, the sweeper rings later |

**A slow Redis is worse than a dead one.** A dead Redis refuses at once. A hanging one keeps each upload waiting for 5 seconds, and each holds a database connection meanwhile. A process has ten, so ten uploads would block everybody, also people who only search. `JobSender` lets two uploads send at a time; the others leave their job to the sweeper after half a second.

**One round of the sweeper.** It remembers nothing; it only asks Postgres. So it may crash, start late or run twice.

| It looks for | It means | It does |
|---|---|---|
| A lease that ran out | The worker died | Counts one failed try; next try or dead letter |
| Never sent, 30 seconds old | Redis was down, or the API died | Sends |
| Sent 15 minutes ago, nobody took it | Redis lost the message | Sends again |
| A retry whose time has come | Normal | Sends |

**Look again under the lock.** The sweeper first makes a list, then repairs job by job. In between, a slow worker may renew its lease. So before it takes a job away, it locks the row and checks the lease again.

**Three rules that keep it alive.** Redis is down: stop sending for this round, or 500 jobs would each wait for it. One job causes an error: log it and go on with the next. The whole round fails: log it and try again in a minute.

**Who may be "not ready"?** `/health/ready` tells a load balancer whether to send users to this copy of the API. It used to say "no" when Redis was down. But then *every* copy says "no" at the same moment, although uploads and answers still work. So Redis is shown but doesn't count.

**One event loop per worker process.** Celery runs plain functions in threads, our code is async, and an async database engine belongs to one event loop. So the worker keeps one loop in its own thread, and each Celery thread hands its job to that loop and waits.

**Stopping politely.** Docker says "stop" (SIGTERM), waits, then pulls the plug (SIGKILL). The worker uses the wait (120 seconds) to finish its running job and takes no new one. So a new release costs no job a try. Without the wait, Docker pulls the plug after 10 seconds.

**Two old problems that only the real containers showed.**

| Problem | Why no test saw it | Fix |
|---|---|---|
| A document with more than about 1,000 passages could never be indexed: all vectors went to Qdrant in one request, and it refuses more than 32 MB | Our largest guide has 838 passages, just under the limit | Write 256 at a time. A half-written document is invisible, and the next try overwrites it |
| `docker compose up --build` could run the **old** code after a change | GitHub starts with an empty cache each time | uv rebuilds our package on every build |

**A test gap found by planting mistakes.** With the attempt check removed, the first version of the "sleeping worker" test still passed: by the time the old worker woke up, the job had moved on, so the *status* alone refused it. The attempt number matters when both workers are at the **same step**. `test_11d_two_readers_at_the_same_step` covers that.

### Check-question results (honest record)
| Lesson | Question | Result |
|---|---|---|
| 1 | What comes before the ticket: check, vectors, saving the file? | Check ✅; saving the file was missed, answer given |
| 2 | Which order survives a crash? | ✅ database first, and named reconciling unprompted. Corrected: Redis is a queue here, not a cache |
| 3 | From when may Sara take the job? | ✅ 10:07. Corrected: she assumes the worker is gone, not that the job is done |
| 3 | Which write is accepted? | ✅ the one with the newest attempt number |
| 4 | Which jobs does the sweeper repair? | Partly: the waiting job ✅; the job with the expired lease was missed, answer given |

### Review gate R16–R18 (PR #51, 2026-12-28)
The owner asked for the full answers; all three were **given**, not answered.

| # | Question | Answer (given) |
|---|---|---|
| R16 | In the embed stage: worker killed, OpenAI down five times within an hour, worker killed, OpenAI down once more, worker killed. How many tries are used? | 1, 1, 2, 2, 3 → `DEAD_LETTER`. An outage says nothing about the file, so it costs no try. A dead worker might be the file's fault, so it does |
| R17 | "Sent" is saved in Postgres first, then the message is sent, and an error is only logged. Redis is down for a minute during an upload. When does the job start? | After about 15 minutes. The notebook says "sent" although nothing was, so only the "sent, but nobody came" rule fits. Our code sends inside the transaction: a failed send undoes the note, the job still says "never sent", and the sweeper sends it in the first round after Redis is back |
| R18 | The embed worker is killed after writing 838 vectors, before the guide is marked searchable | a) Not visible: Postgres decides, and the version isn't `ACTIVE`. b) 838: same IDs, overwritten. c) The PDF isn't read again, because the passages were saved by the first stage. The vectors are paid for again |

### Defense D16–D18 (PR #51, 2026-12-28)
| # | Question | Owner's answer | Full answer |
|---|---|---|---|
| D16 | Why Redis *and* Postgres for jobs? | ✅ Postgres keeps the data when Redis crashes, and the two are reconciled | Added: Redis is there for speed (it wakes a worker at once). The job is saved in the same transaction as its document, so there is never one without the other |
| D17 | Code reading: which line ends `_work_while_owner` when the work finishes, the job is taken, the work hangs? Why a time limit next to a lease? | Only "a"; the rest was given | `return working.result()`; `raise LostJobError`; `raise StageError("STAGE_TIMEOUT")`. The heartbeat runs next to the work, so it would renew the lease of a hanging job forever and the sweeper would never see it |
| D18 | How do you know that a crash loses no file, and what isn't proven? | "A crash may lose the file, but the design is robust". Evidence was given | From the `202` on, file and job are saved: shown by killing a real worker and Redis. A crash *before* the `202` loses the upload, and the user has no ticket. Not proven: many users at once, and losing Postgres or the object storage (no tested backups yet) |

### Interview questions
- **"The upload is saved but your queue is down. What does the user get?"** `202`. The job is in Postgres, so the ticket is true; only the start is delayed.
- **"How do you deploy a new version while jobs are running?"** Send SIGTERM and wait. The worker finishes its job and takes no new one. A job that needs longer than the wait is cut off, and its lease brings it back.
- **"What if the sweeper itself dies?"** Nothing is lost: the jobs are in Postgres and the next start finds them all. It logs one line per minute, so a missing line is the alarm.
- **"Why answer 202 instead of doing the work in the request?"** The work is slow and can fail for reasons the user can't fix. Save the input, answer at once, and retry without the user.
- **"Your queue loses its messages. What happens?"** Nothing is lost, only delayed: Postgres holds every job, and a sweeper sends the missing messages again.
- **"Can a job run twice?"** A message can arrive twice, but only one worker can take the job, and an old worker's late write is refused by its attempt number.
