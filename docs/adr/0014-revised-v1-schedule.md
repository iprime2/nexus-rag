# ADR-0014: Revised portfolio v1 schedule after the W2–W5 slip

- **Status:** Accepted (2026-12-16); order and dates superseded by [ADR-0015](0015-roadmap-aligned-local-and-public-v1.md)
- **Date:** 2026-12-16
- **Deciders:** project owner
- **Revises:** [ADR-0013](0013-portfolio-v1-cut-line.md) (its dates and the place of H3 and H4; everything else in ADR-0013 stands)

## Context
ADR-0013 set W2–W3 for 2026-12-06, W4–W5 for 2026-12-13 and v1 for 2027-01-17. On 2026-12-16 none of W2–W5 has started: the mentor follow-up (PRs A–F, #13–#18) and the docs alignment (#24) took the time. ADR-0013's own 2026-12-13 checkpoint applies: W4–W5 slipped by more than a week.

The owner's wider learning plan also changed on 2026-12-16. Its "Project 1 — NexusRAG" week (16–22 Dec) cannot hold the whole v1, so NexusRAG now runs as a second track at about 10 hours a week alongside the next learning phases, and v1 stays on **2027-01-17**. The AWS deployment step of the learning plan (13–26 Jan) is the same work as D1 here, so it is done once.

The hours did not change (~10 h/week, more in the 16–22 Dec week, which is set aside for NexusRAG). Each step still carries its lesson, owner spec, review gate and defense (`CLAUDE.md`), so the schedule must keep budgeting for that.

## Decision

### v1 (target still 2027-01-17)

| Item | Change from ADR-0013 | New target |
|---|---|---|
| W2 chunking, W3 embeddings, W4 vector search, W5 cited answers | Dates only | 2026-12-22 |
| Evaluation set + baseline report | Dates only | 2026-12-29 |
| H1 upload API, H2 Celery workers | Dates only | 2027-01-05 |
| Langfuse tracing | After H2, as ADR-0013's 2026-12-13 checkpoint says when W4–W5 slip | 2027-01-05 |
| `POST /v1/query` with streamed answers (SSE) | Dates only | 2027-01-12 |
| D1: one AWS deployment over HTTPS, demo video, README results | Unchanged | 2027-01-17 |

### Moved out of v1
| Item | Why | When |
|---|---|---|
| H4 hybrid retrieval (keyword + RRF) | It only stays with evidence from the baseline report, and there is no week left to measure it before D1 | First item after v1, before H5 |
| H3 DOCX/HTML extractors | ADR-0013 makes it the first cut if the 2026-12-20 checkpoint slips; it has | After v1, only if a customer corpus needs those formats (the FAA corpus is all PDF) |

### If 2026-12-22 slips
W2–W5 in one week is the riskiest step (ADR-0013 estimated about 15 hours for the four steps with their defenses). If W5 is not done by 2026-12-22, the next cut is **Q streaming**: the demo answers over HTTPS without SSE and streaming moves after v1. D1 on 2027-01-17 does not move. **2027-02-15** stays the latest date, not a second plan.

### Checkpoints
- **2026-12-22:** W2–W5 done, or apply the cut above.
- **2027-01-05:** H1, H2 and tracing done, or tracing moves after v1.
- **2027-01-17:** v1 done.

## Alternatives considered
| Option | Pros | Cons |
|---|---|---|
| Keep every ADR-0013 item and move v1 to 2027-02-15 | Nothing cut | Uses up the latest date as the plan; the AI SRE project (next portfolio project) starts with no buffer |
| Build v1 within the 16–22 Dec week | Matches the learning plan's week | Not possible at these hours with lesson, spec, review and defense per step |
| **Keep 2027-01-17, move H3 and H4 after v1 (chosen)** | AI path, measured quality, upload API, workers, streaming and one HTTPS deployment still ship | Hybrid retrieval, the strongest retrieval-quality story, comes after v1 |

## Consequences
- `PROJECT_STATUS.md` shows these dates. ADR-0013 is marked "Dates superseded by ADR-0014".
- The v1 README describes semantic (vector) retrieval only. Hybrid retrieval is listed as next work, with no claim that it helps until it is measured against the baseline.
- After v1 the order is H4, then H5 (failure drills), then the rest of ADR-0013's deferred list.
- Revisit at each checkpoint above, or if the weekly hours change.
