# Background workers spec (H2)

- **Status:** Approved by the owner (2026-12-27), including the four additions marked **(new)** or listed in sections 5 and 6
- **Authorship:** the **owner chose** the four decisions in section 2 (2026-12-27, all as Claude recommended). Claude wrote the questions, the recommendations, the rules, the test wording and the text. Points marked **(new)** were added by Claude while writing.
- **Lessons:** [02-ingestion-concepts.md](../learning/02-ingestion-concepts.md), section "Hardening H2"
- **Design it follows:** [ingestion-workflow.md](../ingestion-workflow.md), ADR-0002 (Celery with Redis), ADR-0004 (Postgres is the truth), ADR-0010 (two worker stages)

## 1. Purpose
Today `POST /v1/documents` does everything while the user waits: save, read, cut, embed, index. A long guide means a long wait, only two files are read at a time, and if OpenAI is down the user has to upload again.

After this change the API checks the file, saves it and answers `202` with a job number. Workers do the slow part. A crash, a restart or an outage may cost time, never a file.

**Not in this change:** batch uploads, retry and cancel for users, a shared rate limit and circuit breakers across workers, a fair share per tenant, metrics, load tests. No capacity is claimed until the load tests (roadmap Phase 7).

## 2. Decisions
| # | Choice | Why |
|---|---|---|
| H2-1 | **A:** the worker finds out that a file can't be read. Not B: the API reads it before the ticket | Reading is the slow part. Price: the user sees the problem in the job, not in the upload's answer |
| H2-2 | **A:** one new address, `GET /v1/jobs/{id}`; only an operator can retry, with a command. Not B: retry and cancel for users | Enough for local v1 |
| H2-3 | **A:** a worker's lease lasts 5 minutes and is renewed every minute. Not B: 1 minute, renewed every 20 seconds | Four renewals can fail before a living worker loses its job. Price: a dead worker is noticed after about 6 minutes at most |
| H2-4 | **A:** an outage doesn't use up the 3 tries; the job keeps trying for 6 hours. Not B: every failure counts | A ten-minute outage must not dead-letter good files |

## 3. Rules
**The ticket**
1. **Saved before the ticket.** `202` is sent only after the file is in object storage and the document, version and job are committed. If either can't be saved, the answer is an error and no ticket.
2. **No Redis needed for a ticket.** If Redis is down, the upload still gets `202`. The sweeper hands the job over later.
3. **Uploads don't need OpenAI or Qdrant.** Only the worker uses them.
4. **Same file, same ticket.** Uploading a file that is waiting, being worked on or dead-lettered gives `200 duplicate` with the existing document and job. No second job. A file whose job is `FAILED` may be uploaded again and gets a new job.
5. **Own jobs only.** The tenant is part of the query. Another tenant's job and an unknown ID give the same `404`. The worker takes the tenant from the job row, never from the message.
6. **A full line is refused (new).** A tenant with 5,000 unfinished jobs gets `429` with `Retry-After`. Until now the wait itself slowed uploaders down; with quick tickets nothing else would stop an endless queue. 5,000 is the design's number.

**The work**

7. **The message holds only the job number.** The worker reads everything else from Postgres.
8. **One worker per job.** A second message for a job that is taken or finished does nothing.
9. **Two stages.** The *extract* worker reads and cuts the file and saves the passages. The *embed* worker gets the vectors and makes the document searchable. A failure in the second never repeats the first.
10. **Progress and result are saved together.** Passages and `CHUNKED` are one transaction; "searchable" and `COMPLETED` are one transaction. Both carry the attempt number, so an old worker's late write is refused.
11. **A stage may take 15 minutes at most.** Otherwise a hung worker would renew its lease forever.

**When it goes wrong**

12. **Four kinds of failure:**

| Kind | Examples | What happens |
|---|---|---|
| The file is the problem | password, damaged, no text, too many pages | `FAILED` at once, with the reason |
| Unclear | the reader crashed or took over 60 s, the worker died, an unexpected error | uses 1 of 3 tries, then `DEAD_LETTER` |
| Outage | OpenAI, Qdrant or object storage down, too many requests, no credit | uses no try; `DEAD_LETTER` after 6 hours without progress |
| Our setup is wrong | OpenAI refuses the key | `DEAD_LETTER` at once; an operator fixes it and retries |

13. **Waiting between tries:** a random time between 0 and 30 s × 2ⁿ, at most 30 minutes (n = tries used before this one). In an outage no tries are used, so the limit is the time the outage has already lasted, between 30 s and 30 minutes. Random, so many failed jobs don't all come back in the same second.
14. **The sweeper runs every minute** and repairs:

| Finds | Does |
|---|---|
| A job whose message was never sent, older than 30 s | sends it |
| A job whose message was sent but nobody took it for 15 minutes | sends it again |
| A lease that ran out | next try, or `DEAD_LETTER` after the third |
| A retry whose time has come | sends it |

15. **The dead letter keeps the file.** The document stays unsearchable, and `retry-job` starts the job again with 3 new tries. `dead-jobs` lists what is on the shelf.
16. **The command line stays direct.** `ingest` still does all the work itself, without a worker. It refuses a file whose job is still waiting or being worked on.

## 4. Spec tests
| # | Situation | Expected | From |
|---|---|---|---|
| 1 | Upload a good PDF, workers running | `202` and a job; later `COMPLETED`; the search finds it | purpose |
| 2 | Upload a PDF without text | `202`; the job ends `FAILED` with `NO_TEXT_LAYER`; one try | H2-1 |
| 3 | Object storage down during the upload | Error, no ticket, no document | rule 1 |
| 4 | Redis down during the upload, then back | `202`; the sweeper sends the job; it completes | rule 2 |
| 5 | Two identical uploads at the same time | One document, one job, one `duplicate` | rule 4 |
| 6 | Tenant A asks for tenant B's job | `404`, the same as for an unknown ID | rule 5 |
| 7 | Upload number 5,001 of a tenant (limit lowered in the test) | `429` with `Retry-After`; another tenant can still upload | rule 6 |
| 8 | The same message twice at the same moment | Worked on once; no double passages or vectors | rule 8 |
| 9 | Kill the extract worker in the middle of a job | Another try completes it; no double passages; 1 try used | H2-3 |
| 10 | Kill the embed worker between writing vectors and "searchable" | Completes; the file isn't read again; vectors = passages | rules 9, 10 |
| 11 | A worker sleeps past its lease, another takes the job, the first wakes up | The first one's writes are refused | rule 10 |
| 12 | A living worker needs longer than 5 minutes | It keeps the job | H2-3 |
| 13 | Redis loses all its messages while jobs wait | Every job completes | rule 14 |
| 14 | A file that crashes the reader every time | `DEAD_LETTER` after 3 tries; other files complete | rule 12 |
| 15 | OpenAI is down for five tries, then back | `COMPLETED`; 0 of 3 tries used | H2-4 |
| 16 | OpenAI is down for more than 6 hours | `DEAD_LETTER` | H2-4 |
| 17 | `retry-job` on a dead-letter job after the cause is fixed | `COMPLETED`; 3 new tries and 6 new hours | rule 15 |
| 18 | `ingest` on a file whose job is still waiting or being worked on | Refused with a clear message; nothing changed | rule 16 |

Times are shortened by settings or moved in the database, so no test waits for real minutes. Tests 9, 10 and 13 use real worker processes and a real Redis.

## 5. Traps found in today's code
- **`attempt` can't count the tries.** It goes up each time a worker takes the job, and a healthy file is taken twice (extract, embed). With a limit of 3 that leaves one retry. It must also never go down, because it keeps old workers out. So the job needs its own counter, `failed_tries`, and `outage_since` for the 6 hours: two new columns. **`retry_dead_letter`, which the owner designed, changes with it:** it raises the limit above `failed_tries` instead of above `attempt`.
- **`index_version` gives up on the first outage.** It marks the version `FAILED` and deletes the vectors. Right for the command line, wrong for a worker that will try again.
- **The message can be faster than the database.** If it is sent before the job says `QUEUED`, the worker finds the wrong state and drops it. So the change to `QUEUED` and the sending happen while the row is locked: the worker waits a moment, and if sending fails, the job stays `PENDING` and the sweeper takes it.
- **Celery's standard worker can't start our PDF reader.** Tested on 2026-12-27 with Celery 5.7.0: the *prefork* type stops with "daemonic processes are not allowed to have children". The *threads* type works, also when the reader crashes.

## 6. Technical choices (new)
| Choice | Instead of | Why |
|---|---|---|
| Celery 5.7 as a new dependency | writing our own queue | Accepted in ADR-0002. It accepts our Redis library version unchanged (tested) |
| Worker type *threads* | *prefork* (the usual one) | See the trap above. Reading still happens in a separate process that can be killed. Celery's time limits don't work with threads, so rule 11 is our own timer |
| The sweeper is a small program with a one-minute loop | Celery Beat, as in the design | Beat sends a message that a worker must be free to receive. A plain loop needs neither. Two sweepers at once do no harm, because taking a job is safe |

The last two differ from the first design. [ADR-0002, Amendment 1](../adr/0002-celery-with-redis-broker.md) records them.

## 7. Build plan
| Slice | What | Proof |
|---|---|---|
| S1 | Two new columns with a migration; the rule table of rule 12 as a pure function; `retry_dead_letter` adjusted | Unit tests for every kind of failure; migration up, down, up |
| S2 | The two stages as plain functions, without Celery: take the job, renew the lease, work, save | Tests 2, 8, 10, 11, 12, 14, 15, 16 |
| S3 | Celery, the two workers and the handing over | Test 1 with real workers |
| S4 | Upload answers `202`; `GET /v1/jobs/{id}`; the 5,000 limit; `ingest` refuses unfinished files | Tests 3, 5, 6, 7, 18 |
| S5 | The sweeper; commands `retry-job` and `dead-jobs` | Tests 4, 17 |
| S6 | Two workers and the sweeper in Docker Compose; the crash tests; documents | Tests 9, 13 with real processes |

The tests use the fake embedding provider, so the build costs no OpenAI calls.

## 8. How we judge it
| Question | Wanted |
|---|---|
| Lost files in tests 4, 9, 10 and 13 | 0 |
| Double passages or vectors | 0 |
| Answer to an upload of the largest FAA guide | independent of its page count. **Measured 2026-12-27** in Docker Compose on the 4-core development machine, one upload at a time: 21 MB guide 251 to 324 ms, guides of 0.5 to 1 MB 45 to 69 ms (first request 193 ms). Reading and indexing happen behind it, 20 to 42 s for that guide with fake vectors and 15 files in line |
| Search quality on GitHub's check | unchanged |

**Rollback:** the old version of the app runs on the new tables, because the two new columns have default values. Unfinished jobs must be completed or retried with the new version first.

**Known limits:** a document left in `PROCESSING` by the old API, before H2, has no job; running `ingest` on its file repairs it. A dead worker is noticed after up to 6 minutes. The limit of rule 6 is approximate when many uploads arrive at once.
