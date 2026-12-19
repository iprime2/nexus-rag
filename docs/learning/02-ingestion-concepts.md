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
