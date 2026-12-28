# NexusRAG — API Specification (v1)

> Status: **Proposed (Phase 0)**. This is the contract that FastAPI/Pydantic schemas will implement. The generated OpenAPI document becomes the source of truth once code exists.

> **Built or planned? (2026-12-28)** This page was written as a plan. It describes more than the program does today.
>
> **Built:** `GET /v1/me`, `POST /v1/documents`, `GET /v1/documents/{id}`, `GET /v1/jobs/{id}`, `POST /v1/query` (JSON and stream), `/health/live`, `/health/ready`. Login is by API key only.
>
> **Planned:** everything else on this page: users with passwords and roles, batches, listing, download and deletion of documents, `/v1/retrieve`, conversations, evaluation over HTTP, `/metrics`. Retrying a job and creating keys are commands, not addresses. The running program lists its real addresses at `/docs`.

## 1. Conventions

| Topic | Convention |
|---|---|
| Base path | `/v1` (URI versioning: simple and visible in logs) |
| Auth | `Authorization: Bearer <JWT>` for users; `Authorization: ApiKey <key>` for machine clients |
| Tenant | **Derived from the credential.** Never accepted in paths or bodies. Users in several tenants select one when logging in (the token is tenant-scoped). |
| IDs | UUIDv7 strings |
| Time | RFC 3339 UTC |
| Pagination | Cursor-based: `?limit=50&cursor=<opaque>` → `{ "items": [...], "next_cursor": "..." }`. Offsets get slow and inconsistent on large, changing tables. |
| Idempotency | `Idempotency-Key` header accepted on `POST` endpoints that create resources. The same key and body within 24 h returns the original response. |
| Errors | RFC 9457 `application/problem+json` (see §8) |
| Correlation | `X-Request-ID` accepted or generated, echoed in responses, propagated to logs, Celery tasks and traces |
| Rate limits | `429` + `Retry-After`. `RateLimit-*` headers on responses. |
| Async operations | `202 Accepted` + a status resource to poll |

## 2. Authentication & tenants

| Method | Path | Role | Description |
|---|---|---|---|
| `POST` | `/v1/auth/token` | — | Email + password + tenant slug → short-lived access token (15 min) + refresh token |
| `POST` | `/v1/auth/refresh` | — | Rotate refresh token → new access token |
| `GET` | `/v1/me` | any | Current user, tenant, role |
| `POST` | `/v1/api-keys` | admin | Create key (plaintext returned **once**) |
| `GET` | `/v1/api-keys` | admin | List (prefix, scopes, last used) |
| `DELETE` | `/v1/api-keys/{id}` | admin | Revoke |
| `POST` | `/v1/tenants/current/members` | owner/admin | Invite or add a member with a role |

Tenant creation is an operator action (a CLI script) in the initial scope.

## 3. Ingestion

### Batches

| Method | Path | Role | Description |
|---|---|---|---|
| `POST` | `/v1/batches` | member+ | Create a batch → `201 {id, name, created_at}` |
| `POST` | `/v1/batches/{batch_id}/documents` | member+ | Multipart upload of up to N files (default 50) into the batch → `202` |
| `GET` | `/v1/batches/{batch_id}` | viewer+ | Progress (below) |
| `GET` | `/v1/batches/{batch_id}/jobs?status=&cursor=` | viewer+ | Per-document job list, filterable (e.g. `status=FAILED`) |
| `POST` | `/v1/batches/{batch_id}/seal` | member+ | Optional: declare that no more uploads are coming, so "complete" is well-defined |

**Upload request** (`multipart/form-data`): repeated `files` parts, plus an optional JSON `metadata` part:
```json
{ "files": { "<filename>": { "external_id": "hr/travel-policy", "title": "Travel Policy", "tags": ["hr"] } } }
```

**Upload response** `202` (per-file outcome; an upload request partially succeeds):
```json
{
  "batch_id": "0192…",
  "results": [
    { "filename": "travel.pdf", "outcome": "accepted",  "document_id": "…", "version_id": "…", "job_id": "…" },
    { "filename": "travel-copy.pdf", "outcome": "duplicate", "document_id": "…", "existing_version_id": "…" },
    { "filename": "notes.exe", "outcome": "rejected", "error": { "code": "UNSUPPORTED_TYPE", "detail": "Detected application/x-dosexec" } }
  ]
}
```

**Batch progress** `200`:
```json
{
  "id": "…", "name": "Q3 contracts", "sealed": true,
  "state": "completed_with_errors",
  "counts": { "total": 1000, "pending": 0, "queued": 0, "processing": 0, "retry_pending": 0,
              "completed": 991, "failed": 6, "dead_letter": 3, "cancelled": 0, "duplicate": 12 },
  "started_at": "…", "completed_at": "…"
}
```
`state` is derived: `in_progress | completed | completed_with_errors`.

### Documents

| Method | Path | Role | Description |
|---|---|---|---|
| `POST` | `/v1/documents` | member+ | Single upload outside a batch: multipart, one field `file` (PDF or plain text, ≤ 50 MiB). → `202` `{"outcome": "accepted", "detected_type", "document", "job"}` and `Location: /v1/jobs/{id}`; workers do the slow part ([H2 spec](specs/h2-background-workers.md)). `200` `"duplicate"` with the existing document and its job (same tenant and SHA-256); `job` is `null` if the command line ingested the file. `document.status` is `ACTIVE` or `CANCELLED`; uploading a cancelled document's file again leaves it cancelled ([spec](specs/cg-cancelled-guides.md)). |
| `POST` | `/v1/documents/checksum-lookup` | member+ | Body `{ "sha256": ["…", …] }` (≤ 1,000) → which checksums already exist. Lets incremental-sync clients skip uploading unchanged files. |
| `GET` | `/v1/documents?status=&tag=&cursor=` | viewer+ | List |
| `GET` | `/v1/documents/{id}` | viewer+ | Metadata and current version. Another tenant's ID → the same `404` as a missing one |
| `GET` | `/v1/documents/{id}/versions` | viewer+ | Version history |
| `GET` | `/v1/documents/{id}/download` | viewer+ | `302` to a short-lived presigned URL for the current version |
| `POST` | `/v1/documents/{id}/reindex` | admin | New job for the current version → `202` |
| `DELETE` | `/v1/documents/{id}` | admin | `202`. Immediately hidden from retrieval; async cleanup of vectors, chunks and objects. |

### Jobs

| Method | Path | Role | Description |
|---|---|---|---|
| `GET` | `/v1/jobs/{id}` | viewer+ | `id`, `document_id`, `status`, `error` (`code`, `message`), `created_at`, `started_at`, `next_retry_at`, `completed_at`. Finished: `COMPLETED`, `FAILED`, `DEAD_LETTER`, `CANCELLED`. A problem on our side (outage, wrong settings) is shown as `SERVICE_PROBLEM` without the reason. Another tenant's ID → the same `404` as a missing one |
| `GET` | `/v1/jobs/{id}/events` | admin | State-transition timeline |
| `POST` | `/v1/jobs/{id}/retry` | admin | `DEAD_LETTER` → `QUEUED` (`409` from any other state) |
| `POST` | `/v1/jobs/{id}/cancel` | member+ | Cancel (immediate or cooperative, see the ingestion workflow) |

### Upload validation errors (`error.code`)
`MALFORMED_UPLOAD` (400), `UPLOAD_TIMEOUT` (408), `FILE_TOO_LARGE` (413), `UNSUPPORTED_TYPE` (415: the first bytes decide, not the name or `Content-Type`), `EMPTY_FILE` (422), `TYPE_MISMATCH` (not used since H1: the bytes decide and the claimed type is only logged), `TOO_MANY_FILES`, `EMPTY_FILE`, `TENANT_QUOTA_EXCEEDED`. Errors found later by workers (`ENCRYPTED_DOCUMENT`, `CORRUPT_DOCUMENT`, `NO_TEXT_LAYER`, `PAGE_LIMIT_EXCEEDED`, `NO_EXTRACTABLE_TEXT`) appear on the job. So do `EXTRACTION_TIMEOUT`, `DOCUMENT_TOO_COMPLEX` (parser memory cap) and `EXTRACTION_FAILED` (unexpected parser error). `TENANT_QUOTA_EXCEEDED` (429 with `Retry-After`): 5,000 unfinished jobs. `STORAGE_UNAVAILABLE` (503): the file could not be saved, upload it again later.

## 4. Query

| Method | Path | Role | Description |
|---|---|---|---|
| `POST` | `/v1/query` | viewer+ | Question answering. Returns JSON, or SSE when `Accept: text/event-stream`. |
| `POST` | `/v1/retrieve` | viewer+ | Retrieval only (no LLM): ranked chunks with scores per retriever. For debugging and evaluation. |

**Request:**
```json
{
  "question": "What is the per-diem limit for international travel?",
  "conversation_id": "…",
  "filters": { "document_ids": ["…"], "tags": ["hr"], "mime_types": ["application/pdf"],
               "uploaded_after": "2026-01-01T00:00:00Z" },
  "retrieval": { "top_k": 8, "use_reranker": true },
  "generation": { "provider": "anthropic", "model": "<allow-listed model id>" }
}
```
All fields except `question` are optional. Defaults come from configuration. `provider`/`model` must be in the allow-list.

**Built so far (W5, 2026-12):** `question` (1-2,000 characters) and `retrieval.top_k` (1-10). The other fields above are refused with `422 FIELD_NOT_SUPPORTED` until their step builds them, never silently ignored: an ignored filter would answer from documents the caller excluded. `Accept: text/event-stream` streams the answer (W5b, below). The JSON response also has `uncited` and `invalid_citations_removed` (the citation check); `conversation_id`, `message_id`, `quote` and `quote_verified` come with later steps (conversations; quote verification in EV). Errors: `INVALID_QUESTION` 422; `EMBEDDING_UNAVAILABLE`, `VECTOR_STORE_UNAVAILABLE`, `LLM_UNAVAILABLE` 503; `EMBEDDING_FAILED`, `LLM_FAILED`, `LLM_REFUSED` 502.

**JSON response** `200`:
```json
{
  "answer": "International per-diem is capped at … [S1].",
  "insufficient_evidence": false,
  "citations": [
    { "source_id": "S1", "document_id": "…", "version_id": "…", "title": "Travel Policy 2026",
      "pages": [4, 5], "chunk_ids": ["…"], "quote": "…", "quote_verified": true }
  ],
  "conversation_id": "…", "message_id": "…",
  "usage": { "provider": "anthropic", "model": "<allow-listed model id>", "input_tokens": 4120, "output_tokens": 210 },
  "degraded": [],
  "timings_ms": { "retrieval": 142, "rerank": 210, "ttft": 980, "total": 2650 }
}
```

**SSE stream** (`text/event-stream`):
```text
event: meta
data: {"request_id":"…"}

event: sources
data: {"sources":[{"source_id":"S1","document_id":"…","title":"Travel Policy 2026","pages":[4,5]}]}

event: token
data: {"text":"International per-diem is "}

event: token
data: {"text":"capped at … [S1]."}

event: citations
data: {"citations":[…], "insufficient_evidence":false, "uncited":false, "invalid_citations_removed":0}

event: done
data: {"usage":{…},"degraded":[],"timings_ms":{…}}
```
A keep-alive comment (`: ping`) is sent after every 15 s of silence so proxies don't close idle connections. `conversation_id` and `message_id` join `meta` with conversations.

**Rules for clients:**
- **Success ends with `done`, failure with `error`.** A stream that ends with neither was cut off: treat it as failed.
- **Errors before the stream** (401, 422, embedding or search down) are ordinary problem responses with their real status. Once the stream has started the status is already 200, so a failure is `event: error` with the same problem object, then the stream closes. Text already received is incomplete (or, for `LLM_REFUSED`, withdrawn): don't present it as an answer. The object's `status` says whether asking again can work (503) or not (502, 500).
- **Token text is the model's raw text.** A marker that isn't in `sources` can't be taken back once sent; ignore it when rendering. `citations` holds only checked ones. Render the text as text, never as HTML.
- `degraded` is in `done`, not `meta`: a fallback model or a cut-off answer is known only at the end.

**Values of `degraded`** (JSON and stream; empty for a normal answer):

| Value | Meaning |
|---|---|
| `llm_fallback` | A backup model answered |
| `answer_truncated` | The answer hit the length limit |
| `fake_embeddings` | The program runs with fake vectors, so search finds nothing useful. Local and CI only |
| `fake_llm` | The program runs with a scripted model. Local and CI only |

**Why SSE and not WebSockets:** the flow is one-directional (server → client) and runs over plain HTTP, which works through ALBs and proxies, with no connection state on the server. **There is no automatic reconnect:** that belongs to the browser's `EventSource`, which only sends `GET`. This endpoint is a `POST`, so clients read the stream with `fetch`, and a dropped stream means asking again (a new answer, paid for again).

## 5. Conversations

| Method | Path | Role | Description |
|---|---|---|---|
| `POST` | `/v1/conversations` | viewer+ | Create (optional title) |
| `GET` | `/v1/conversations?cursor=` | viewer+ | The caller's own conversations |
| `GET` | `/v1/conversations/{id}/messages?cursor=` | owner of conversation | Messages with citation snapshots |
| `DELETE` | `/v1/conversations/{id}` | owner of conversation | Delete |

Conversations are private to the user who created them, even within a tenant.

## 6. Evaluation (admin)

| Method | Path | Description |
|---|---|---|
| `POST` | `/v1/admin/evaluation-runs` | Start a run: `{dataset, dataset_version, config_overrides}` → `202` |
| `GET` | `/v1/admin/evaluation-runs/{id}` | Summary metrics + config + git SHA |
| `GET` | `/v1/admin/evaluation-runs/{id}/results` | Per-question results |

Evaluation will mainly run from a CLI (`python -m app.evaluation run …`). The endpoints are thin wrappers for convenience.

## 7. Operations

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/health/live` | none | Process is up (no dependency checks, so an unhealthy DB doesn't cause restart storms) |
| `GET` | `/health/ready` | none | Can serve: Postgres reachable, migrations current, Qdrant and object storage usable. Returns per-dependency status. Redis is reported but not required: without it uploads and answers still work, and the sweeper tells the workers later (owner decision, 2026-12-27). Alert on `checks.redis`. |
| `GET` | `/metrics` | internal network only | Prometheus exposition |

Workers have no health address. A worker that hangs or dies is noticed through its jobs: the lease runs out and the sweeper gives the job to another worker. The sweeper logs `sweeper.round` every minute; alert when that line is missing. Metrics for workers are planned (Phase 6).

## 8. Error format

```json
{
  "type": "https://nexusrag.dev/errors/file-too-large",
  "title": "File too large",
  "status": 413,
  "detail": "contract.pdf is 74 MB; the limit is 50 MB.",
  "code": "FILE_TOO_LARGE",
  "request_id": "…"
}
```

| Status | When |
|---|---|
| 400 | Malformed request |
| 401 | Missing or invalid credential |
| 403 | Authenticated but role insufficient |
| 404 | Resource doesn't exist **or belongs to another tenant**. These are never distinguished, so resource IDs from other tenants can't be probed. |
| 409 | Invalid state transition (e.g. retrying a non-dead-lettered job), idempotency key reused with a different body |
| 413 | File or request too large |
| 408 | The request body didn't arrive before the upload deadline |
| 415 | Unsupported media type |
| 422 | Validation error (Pydantic), or a document that can't be processed (`error.code` says why) |
| 429 | Rate limit or tenant quota |
| 503 | Dependency unavailable (fail closed) |
