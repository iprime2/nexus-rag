# ADR-0015: Roadmap-aligned plan: local v1 in Phase 3, public v1 in Phase 6

- **Status:** Accepted (2026-12-19)
- **Date:** 2026-12-19
- **Deciders:** project owner, with the owner's FDE mentor (agreed 2026-12-19)
- **Supersedes:** the order and dates of [ADR-0014](0014-revised-v1-schedule.md); splits the v1 of [ADR-0013](0013-portfolio-v1-cut-line.md) into a local v1 and a public v1, and moves observability to Phase 5

## Context
The owner's learning roadmap (the FDE Journey) changed. The owner now finishes one roadmap phase before starting the next, and each project is built in its own roadmap phase using only what earlier phases taught. Later phases come back to NexusRAG with what they teach:

- **Phase 3** (NexusRAG, 16 Dec 2026 – 9 Jan 2027) builds a **local v1**: everything runs on the owner's machine with Docker Compose.
- **Phase 5** (21 Jan – 3 Feb) adds metrics, because that phase teaches Prometheus (the owner's AI SRE agent monitors NexusRAG).
- **Phase 6** (4 – 17 Feb) teaches AWS and does the **public v1** deploy, in its first week.
- **Phase 7** (11 – 31 Mar) teaches evaluation, security and load testing, and does those on NexusRAG.

ADR-0014 ran NexusRAG as a second track at about 10 hours a week, with a public v1 on 2027-01-17. NexusRAG now gets the owner's **full time during Phase 3** (no second track), so the order also changes: real answers and the evaluation baseline come **before** Celery, because retrieval quality is the biggest unknown, and the job state machine (leases, fencing) is already built and tested.

## Decision

### Phase 3: local v1 (by 2027-01-09)

| # | Step | Target | Tracker item |
|---|---|---|---|
| 1 | **H1** `POST /v1/documents` + `GET /v1/documents/{id}`: store the file, dedupe, size and type limits, process **inline** with the existing ingest pipeline. Tests: duplicate (also two at once), too large, wrong type, other tenant gets 404, poison PDF ends failed with no crash | Tue 2026-12-22 | l3-1 |
| 2 | **W3** embedding batcher (owner's spec): `EmbeddingProvider` + OpenAI + a deterministic fake that can inject 429s | Sat 2026-12-26 | l3-2 |
| 3 | **W4** Qdrant indexing + tenant-filtered search (owner's spec), CLI `search`. Tests: tenant A never sees B; Qdrant down gives a clear error and readiness fails | Tue 2026-12-29 | l3-3 |
| 4 | **W5** cited answers (owner's spec: prompt assembly + citation parser), CLI `ask` + `POST /v1/query`, Langfuse traces for embedding and generation, then SSE streaming with citations at the end of the stream. A fake LLM (latency, 429s, timeouts) for tests | Sat 2027-01-02 | l3-4 |
| 5 | **EV**: 30 owner-verified questions in `eval/golden_set.jsonl` (empty today), metric functions (owner's spec: recall@k, MRR), a real baseline report, and a CI check running retrieval-only metrics on question embeddings cached as fixtures (no API cost per run) | Mon 2027-01-04 | l3-5 |
| 6 | **H2** Celery: upload returns 202, workers run jobs through the existing state machine, a reconciler re-queues stuck jobs. Tests: worker killed mid-job (lease, fencing, no duplicate chunks), broker restart loses no job, poison document dead-lettered | Wed 2027-01-06 | l3-6 |
| 7 | One-command Docker Compose run, README (local results, real eval numbers), C4 container diagram, test summary; handover doc with a short adoption plan and a 5-minute demo script, on the local version | Fri 2027-01-08 | l3-7, l3-8 |
| – | Buffer | Sat 2027-01-09 | – |

Tracker items follow the FDE Journey tracker as renumbered on 2026-12-21 (W3 got its own item, l3-2; the retired public-deploy item was l3-7) and on 2026-12-27 (that gap was closed: l3-8 and l3-9 became l3-7 and l3-8). Only the IDs changed, not the order or dates above.

Added on 2026-12-25 (owner's decision): l3-5 has three required parts: EV, **CG** (cancelled guides) and **SR** (recall by sentence). The baseline showed the need for both. No IDs or later dates change.

Dates revised on 2026-12-29 (owner's decision): the work ran ahead of plan, so Phase 3 ends on **2026-12-30** instead of 2027-01-09, and every later phase moves 10 days earlier: Phase 4 31 Dec – 10 Jan, Phase 5 11 – 24 Jan, Phase 6 25 Jan – 7 Feb with the public v1 by **2027-01-31**, Phase 7 1 – 21 Mar. The dates elsewhere in this ADR are the original ones. The order, the scope and the latest date for the public v1 (2027-02-15) don't change.

### After Phase 3

| Roadmap phase | NexusRAG work |
|---|---|
| Phase 4 (10 – 20 Jan) | Swap an open-weight model in behind the same interface and compare quality, speed and cost |
| Phase 5 (21 Jan – 3 Feb) | A Prometheus `/metrics` endpoint (HTTP latency and errors by route, jobs by state, queue depth and oldest-job age, OpenAI latency, 429s and tokens, Qdrant search latency); `request_id`, `tenant_id`, `job_id` on every log line, workers too |
| Phase 6 (4 – 17 Feb) | **Public v1 by 2027-02-10**: AWS deploy over HTTPS (ECR + ECS), secrets, tiktoken file baked into the image, AWS budget alarm, CloudWatch, a one-page customer security note, 2-minute demo |
| Phase 7 (11 – 31 Mar) | Load and soak test with a fake-LLM mode and an app-side daily token budget (step test to find the knee, soak at ~50% of it, 5 tenants with one noisy, 0 cross-tenant hits asserted by the load script, 1/2/4-worker scaling plot); live failure drills (duplicate upload, poison document, worker kill, broker restart, Qdrant down, OpenAI 429s); document deletion + tenant-isolation tests; H4 hybrid search + RRF as a measured experiment against the baseline (timeboxed); Grafana board + 4 alerts; a "what broke and how I fixed it" report |

### Unchanged and fixed points
- **H3** (DOCX/HTML extractors) is unchanged: only if a corpus needs it.
- **2027-02-15 stays the latest date** for the public v1.
- Claims about scale only with the Phase 7 numbers ("On [instance], with [N] workers and the fake LLM: X req/s at p95 Y ms …"), never "scalable" on its own.

### Checkpoints and cut order
Every Sunday, if more than one step behind, cut in this order:
1. The CI eval check becomes a manual run.
2. Streaming moves to Phase 6.
3. Docs shrink to the README.

**Never cut:** cited answers, eval numbers, the local demo.

Named checkpoints: **2027-01-04** (W5 + EV done), **2027-01-09** (local v1), **2027-02-10** (public v1).

### Learning and ownership rules: unchanged
`CLAUDE.md`'s ownership rules and workflow stay exactly as they are (lesson, owner's spec for core logic, review gate, defense, hint ladder, speed rule). One addition to how lessons are taught, not a rule change: each step belongs to a roadmap item (the "Tracker item" column). The owner studies that item's learning resources in the FDE Journey app before the step, so each lesson starts by checking what the owner took from them, then teaches what is actually built in that step.

## Alternatives considered
| Option | Pros | Cons |
|---|---|---|
| Keep ADR-0014's order and the 2027-01-17 public v1 as a second track | No re-planning; the AI path came first | Study and build out of sync with the roadmap (FastAPI and Celery studied, embeddings and search built); AWS deploy before the roadmap phase that teaches AWS |
| Build and deploy everything in Phase 3 | One phase finishes the whole project | Uses AWS, Prometheus and load testing before the phases that teach them; does not fit the Phase 3 dates |
| **Local v1 in Phase 3, later phases return to NexusRAG (chosen)** | Each step uses what the roadmap just taught; full Phase 3 time on the AI path and the eval baseline; public deploy, metrics and load tests each come with the phase that teaches them | The public demo moves from 2027-01-17 to 2027-02-10; scale and reliability claims wait for Phase 7 |

## Consequences
- `PROJECT_STATUS.md` shows every step with its target date and tracker item; slips are recorded there, not hidden.
- Until Phase 7 numbers exist, the README makes no scalability or reliability claims beyond what the tests show.
- Until Phase 5, observability is structured logs plus Langfuse traces (from W5); Prometheus metrics come in Phase 5, and Grafana and alerts in Phase 7.
- H2 comes after the evaluation baseline, so H1 processes uploads inline until then.
- Revisit this ADR at the named checkpoints, or if the roadmap phases change again.
