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
