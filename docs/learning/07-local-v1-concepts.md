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
