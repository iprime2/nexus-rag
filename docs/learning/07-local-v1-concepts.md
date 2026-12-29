# Local v1: presenting the project (l3-7, l3-8)

Lessons in simple words, for revision. Work: [PR #52](https://github.com/iprime2/nexus-rag/pull/52).

## Lesson 1: a README is a promise (2026-12-28)
A README is the sign outside the laundry. If it promises ironing and there is none, the customer doubts the washing too. An interviewer picks one sentence and says: "Show me that."

Every sentence goes into one of three boxes:

| Box | Rule |
|---|---|
| Proven | Say it, and link the test or report |
| Planned | Say that it is planned, and when |
| Neither | Delete it |

**How our README drifted.** It was written as a plan: Bedrock, AWS, hybrid search, "horizontally scalable". Nobody lied; the project moved on and the text didn't.

**What a stranger gets today.** We tried it on 2026-12-28 with only `.env.example`: the FAA guide was accepted and processed (`COMPLETED`), and then *every* question was answered with "The available documents don't contain enough information". The example settings use fake vectors, which are random numbers, so nothing is ever similar enough (score limit 0.30). The model isn't even asked.

### Check-question results (honest record)
| # | Question | Result |
|---|---|---|
| Q36 | Proven, planned or neither: a) hybrid search, b) a killed worker loses no accepted file, c) more workers give more speed | b ✅, c ✅ planned. a ❌ said proven; there is no keyword search in the code, it is a planned experiment (Phase 7) |
| Q37 | What answer does a stranger get with the example settings? | Described the behaviour with real keys (✅ for that case). Missed that the example settings are fake; answer given |

## Lesson 2: C4, the right zoom level (2026-12-28)
C4 draws software at four zoom levels, like an online map: **1 Context** (the system as one box, its users, other systems), **2 Container** (programs and data stores that run, and who talks to whom), **3 Component** (the inside of one program), **4 Code**. "Container" doesn't mean a Docker container: it is anything that runs or stores data on its own.

We draw level 2, because it answers "walk me through your system". Rules: one zoom level per picture, every arrow says what it does, only what runs today.

**What the old README picture got wrong:** the sweeper is missing; Bedrock and keyword search (FTS) don't exist; Gemini, today's answer model, isn't named; missing arrows: the extract worker reads the file from object storage, and the API asks the embedding provider for the question's vector.

### Check-question results (honest record)
| # | Question | Result |
|---|---|---|
| Q38 | Which level: a) the sweeper reads Postgres and rings through Redis, b) a technician asks NexusRAG, which uses OpenAI and Gemini, c) inside the extract worker, text is cleaned, then cut | b ✅, c ✅. a ❌ said 3; it is 2, because separate programs and stores talk to each other |
| Q39 | Two things wrong or missing in the README picture | Named Celery and Redis: the right area, but both are in the picture. Answer given: the sweeper is missing, Bedrock is wrong |

## Lesson 3: a test summary people can trust (2026-12-28)
"594 tests pass" says nothing about what was checked. Start with what the reader is afraid of: the risk, how it is checked, the result, and **what is not checked**. The last column makes people trust the rest.

**A test without a battery.** A test that can't fail looks the same as a passing one. Ask: "If I delete the code it protects, does it turn red?" A search for customer B in an empty database finds nothing with or without the customer filter, so it proves nothing. Our real test gives A the best match and B a worse one, and expects B to get only its own.

**Two kinds of permission.** Between companies (customer A never sees B): built and tested. Inside one company (an intern must not read the salary file): not built. Today every key of a customer sees all documents of that customer.

### Check-question results (honest record)
| # | Question | Result |
|---|---|---|
| Q40 | What does the empty-database test prove, and what would you change? | Explained why permissions matter, with a good example (intern and CFO salary) that shows a missing feature. The question about the test itself wasn't answered; answer given |
| Q41 | What do we say about 1,000 users at once? | ❌ "Our code is scalable". We have no load test, so the honest text is "not tested, planned for March 2027"; answer given |

## How the code works
**S1, the warning.** `Settings.fake_parts` is the one place that decides what is fake. Two readers use it:

| Where | What happens |
|---|---|
| `AnswerService` | Puts the names into `degraded` of **every** answer, also "not enough information" |
| Start of the API and the embed worker | One log line, `config.fake_parts` |

**Why in the answer and not only in the log?** The person who asks the question sees the answer. The log is read by someone else, or by nobody.

**What the planted mistakes showed.** The rule itself was tested, but three of six planted mistakes slipped through, all in the *wiring*: the command line, the API's start and the worker's start could each forget to use the rule. A correct function that nobody calls protects nobody.

**S2, the README and the picture.** Every sentence in the old README was sorted into *proven*, *planned* or *neither*.

| Old claim | Box | Now |
|---|---|---|
| Hybrid search | planned | In "Not built yet", March 2027 |
| "Horizontally scalable" | neither | Gone; the README says there is no load test |
| Bedrock | neither | Gone |

**My own first draft had the same illness.** It said "finishes every accepted file". The code sets a file aside after three failed tries. It now says that. The lesson: a claim becomes too strong while you write it, not only while it gets old.

**The guard test** (`tests/unit/test_documents.py`) compares two lists: the programs in `docker-compose.yml` that keep running, and the boxes in the picture. They must be *equal*, so it finds a missing program and an invented one. It also follows every link to a file.

**What it can't do:** it can't tell whether a sentence is true, or whether an arrow is right. A person has to read those. It happened at once: the first picture let the command line talk to the API, the test was green, and only comparing each arrow with the code showed that the command line goes to the stores directly.

**S3, the test summary.** `docs/test-summary.md` is sorted by *risk*, not by folder. A folder list answers "what did you write?". A risk list answers "what can go wrong, and how do you know it doesn't?", which is what a customer asks.

**The "not checked" column** is the honest part. It says, for example, that load, a failing PostgreSQL and a document that gives orders to the model are not tested.

**A test's name is not its content.** `test_10_an_embed_worker_killed_before_searchable` sounds like a real kill. Its body only cancels a task inside the test. The page now says "simulated".

**Notes on nine older designs.** Each starts with "Built" and "Planned". The designs stay as they were: they show how the thinking went. The guard test checks that the notes are there and that every test named in the summary exists. It can't check that a "Built" list is right.

**S4, the stranger's test.** A fresh copy, an empty database, only the README's commands.

| Found | What we did |
|---|---|
| With a forgotten OpenAI key, `docker compose up --wait` still reports success. The embed worker restarts again and again, and an uploaded file waits forever without a hint | "If it doesn't work" in the README |
| The commands don't fit Windows | The README says macOS, Linux, or WSL |

**An accident that helped:** in the build container, the program couldn't reach OpenAI at first (a certificate for that container's proxy was missing). So the job really met an outage: it kept the file, waited, tried again, and finished alone after the repair.

**Why "healthy" isn't "works":** a health check asks one program one question. The API was fine. The worker that nobody asked was not. The lesson for later: metrics for waiting jobs (Phase 5).

## Review gate (2026-12-28)
The owner asked for the full answers to all three, so none counts as answered by the owner.

| # | Question | Answer given |
|---|---|---|
| R19 | Real OpenAI key, model still `fake`: what is in `degraded`, and who warns? | `["fake_llm"]`. Only the API warns: the embed worker makes vectors, and those are real |
| R20 | Is the guard test green or red? a) undrawn one-off job, b) box `redis` deleted, c) an arrow turned around | a) green, one-off jobs are skipped on purpose; b) red; c) **green**: the test reads names, not arrows. All three were tried for real |
| R21 | Forgotten key: a hint in the README (A), or should the API refuse to start (B)? | Recommended: A. Production already refuses; a number for the oldest waiting job (Phase 5) also catches other causes. A stays as it is |

## Defense (2026-12-28)
The owner asked for the full answers to all three. They are recorded as **answer given**, for practice before an interview.

**D19: "852 tests pass, so 500 people tomorrow?"**
"No, not yet. The tests prove that the program does the right thing: customers stay apart, and a crash loses no accepted file in our tests. They say nothing about 500 people at once, because we haven't run a load test. I would first measure: raise the load step by step until answers get slow, and then start with a small group well below that point."

**D20: the guard for the test summary.**
a) Renamed test: **red**. The old name is on the page but no longer in the code, so `named - existing` holds one name.
b) Emptied test: **green**. The name still exists, and the guard never looks inside. Only a person who reads the change notices. Both were tried for real.

**D21: "Prometheus and a reranker are on your page, but not in the code."**
"That page is the plan from before the first line of code, and its first lines say what is built and what isn't. We kept the plan because it shows how we decided. A reranker comes only if measuring shows that it helps. The README shows today's program, and a test compares its picture with what really runs."

# Part 2: handover and demo (l3-8)

## Lesson 4: a handover is for the day you're not there (2026-12-29)
You ran the laundry for a year and now leave for good. Sara takes over. She can wash; what she can't know is what is only in your head.

| Document | Reader | Question it answers |
|---|---|---|
| README | A stranger, for ten minutes | What is this, and how do I try it? |
| Test summary | A customer who has doubts | What was checked, and what wasn't? |
| **Handover** | The team that runs it from Monday | What do I do when …? |

**The naive handover** explains how the code works. At nine on Monday nobody needs that. They need: "This happened. Do this. You'll know it worked when you see that."

**Four parts:** the normal week (new customer, new guide, replaced guide, someone leaves), alarms (what you see, what you do, how you know it's fixed), limits (what it can't do, so nobody promises it), and names (who decides what).

**Writing it finds gaps.** "Mark the old guide as cancelled" needs the document's number, and no command shows a customer's documents with their numbers. We knew the trick (upload the same file again, and the answer names it). A new team doesn't.
