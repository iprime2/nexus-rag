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

### Check-question results (honest record)
| # | Question | Result |
|---|---|---|
| Q42 | README, test summary or handover: a) OpenAI was down, upload again? b) tested with 500 users? c) what is it, can I try it? | ✅ all three: handover, test summary, README |
| Q43 | A guide was replaced: upload the new one or cancel the old one first, and what goes wrong otherwise? | ✅ upload first, wait for `COMPLETED`, then cancel. What goes wrong otherwise was added in the feedback |

**Why that order.** Cancel first, and for a while *no* guide answers: technicians get "not enough information". If the new file then fails, that lasts until somebody repairs it. Upload first, and for a few minutes both guides are searchable, so an answer can still cite the old one. That gap is short, and it ends when you cancel.

## Lesson 5: the first weeks at a customer (2026-12-29)
Nobody hands a new washing machine to 150 people on day one. An **adoption plan** goes from few to many, and each step has a rule for going on.

| Step | Who | Question | Go on when |
|---|---|---|---|
| Prepare | Quality + us | Are the right guides in, and the old ones cancelled? | Quality has signed the list |
| Pilot | 3 to 5 technicians | Is it right for *their* questions? | The agreed score is reached |
| Widen | One station | Do people use it without help? | They still use it after two weeks |
| Everyone | All | | |

**The naive plan** is "install it, send an e-mail". Nobody owns the wrong answers, and after two of them nobody uses it.

**Rules before results.** Agree on the numbers before the pilot starts. Afterwards everybody finds a reason why their number is good enough. A **stop rule** is different from a score: it stops the rollout even if everything else is good.

## Lesson 6: a 5-minute demo that survives a failure (2026-12-29)
A demo is a story, not a tour of the features: a technician with a problem, an answer with its page, and an honest "I don't know".

| Minute | Show | Why |
|---|---|---|
| 0 to 1 | The problem: many guides, one of them cancelled | The listener must want the answer |
| 1 to 3 | A question; open the cited page next to the answer | Trust comes from the page, not from the text |
| 3 to 4 | A question the guides can't answer | A refusal is a feature |
| 4 to 5 | What isn't built, and the next step | You say it before they find it |

**Prepare for failure.** Start everything and upload before the meeting. Save one good run beforehand. If something breaks, say what you see, show the saved run, go on. Never repair in front of the customer.

### Check-question results (honest record)
| # | Question | Result |
|---|---|---|
| Q44 | Score, stop rule or not usable: a) "the technicians like it", b) 9 of 10 answers right, checked by Quality, c) an answer relies on a cancelled guide | b ✅ score, c ✅ stop rule. a ❌ said score; it is not usable as it stands, because nobody can measure "like" |
| Q45 | The internet dies during a demo on a laptop: a) a question, b) an upload | a) mostly ✅: no answer without OpenAI and the model. Added: it already fails one step earlier, because the question itself must become a vector. b) ✅ the file is saved, waits at the embedding step, is tried again with growing waits, and finishes when the internet is back |

**Two calls leave the laptop for one question:** OpenAI turns the question into a vector, then Gemini writes the answer. Without the first one, Qdrant can't be searched, although it runs on the same laptop. So the user sees an error (`503`), not passages.

## How the code works (l3-8)
**S1, two lists for the operator.** `list-documents` and `list-api-keys` only read. The customer is part of the query itself, so another customer's rows are never loaded.

**One word from three statuses.** The database knows a status for the document, for the version in use, and for the newest version. An operator wants one word:

| Situation | Word |
|---|---|
| Cancelled by a person | cancelled |
| A finished version is in use, even if a newer one is still processed or failed | used for answers |
| No finished version, and the newest one failed | failed |
| No finished version yet | not ready yet |

The order of the questions matters. Asking "did the newest version fail?" first would call a guide *failed* while technicians still get answers from it.

**A list that was cut must say so.** The query asks for one row more than it shows. If that row comes back, there is more. Without the note, an operator would believe that the guide doesn't exist.

**S2, the handover page.** Every situation that can be caused here was done once with real services (2026-12-29), exactly as written. Not tried: a key that OpenAI refuses, an unpaid account, an outage of more than six hours, going back to an older version, and the steps for people ("an answer is wrong", the pilot). That found four mistakes that reading didn't:

| The page said | What really happened | Now |
|---|---|---|
| A crashing program shows `Restarting` | It mostly shows `Up Less than a second` | "its `Up` time is only some seconds every time you look" |
| Nothing about `EMBEDDING_FAILED` | A wrong model name in `.env` gives exactly this code | In the table, with what to do |
| "Ask a question" without showing how | An operator would have to search in the README | The command is on the page |
| Nothing about the other commands after the emergency stop | They run inside the API container, so they stop too | It says so |

**A runbook that nobody has followed is a guess.** Instructions need a test just like code: do them once, exactly as written.

**What the replaced guide showed:** while both guides were in use, a real answer cited AC 43-9D **and** the old AC 43-9C. After the cancel, only the new one. That's why the page says "upload, wait, cancel", and that answers can use both in between.

**S3, the demo.** One question carries it. Asked while the replaced guide is still in use, the answer is *only in the airframe record*, with a correct source (AC 43-9C, page 7). After the cancel it is *either way* (AC 43-9D, page 8).

**A citation proves where an answer comes from, not that the source is still valid.** Validity is a separate piece of knowledge that a person has to enter. That is why `cancel-document` exists.

**A demo question must work every time.** Each candidate was asked three times. That also ran into Google's free plan: 15 questions a minute for everyone together, then `LLM_UNAVAILABLE`. For a pilot, that is a real limit.

**The log line `answer.failed`.** During the rehearsal the answer model failed, and the log didn't say why. The cause was known inside the program and got lost on the way out. Now the error carries two texts: `message` for the person who asked ("The answer model failed."), and `reason` for the operator ("gemini (…): The model API answered HTTP 429."). A question that breaks the rules (code 422) isn't logged as a failure, because nothing of ours failed.

**The rehearsal took the commands out of the page itself,** from an empty start, once with and once without internet. So the page was tested, and not my memory of it.

## Review questions (l3-8)

Full answers were given on 2026-12-29; to practise.

| # | Question | Answer |
|---|---|---|
| R22 | Version 1 is in use, version 2 failed. Which word does the list show? | *used for answers*. The code asks "is a finished version in use?" before "did the newest version fail?" |
| R23 | The query asks for `limit` rows, and the note appears at `len(documents) == limit`. For how many guides is it false? | Exactly 50. "50 rows came back" can mean "50 exist" or "more exist". Asking for one row more tells the two apart. Tried for real with 49, 50 and 51 |
| R24 | 27 answers given, 25 right; 9 of 36 answerable questions refused. Widen? | No. Right: 25 of 27 = 93%, reached. Refused: 9 of 36 = 25%, more than the allowed 20%, not reached. Both are needed. Look at the 9 refused questions first |

## Defense (l3-8)

Full answers were given on 2026-12-29; to practise.

**D22: `AnswerError(code, f"The answer model failed: {event.message}")`.**
The customer sees "The answer model failed: The model API answered HTTP 429." They can't do anything with it, and it shows how we are built inside. The log falls back to the same text, so it no longer names the provider and the model, which the operator needs. Two readers need two texts. Tried for real: our test turns red.

**D23: "It cites its sources and still gave an outdated rule. What is the citation worth?"**
"It makes the answer checkable: you see the guide and the page, so you can notice that it is the 1998 guide. A chatbot without sources would give the same old rule, and nobody could tell. A citation proves where the answer comes from. It doesn't prove that the source is still valid. That is a decision by Quality, so there is a command for it, and after it the old guide isn't used any more."

**D24: "Skip the pilot, 150 technicians on Monday."**
"I'd start on Monday with three to five technicians instead. First, the answers: we measured 20 questions that we wrote ourselves, not yours. Second, running it: we never measured many users at once, there is no monitoring and no tested backup, and Google's free plan stops at 15 questions a minute. After 40 of your own questions, graded by Quality, we have two numbers and can decide about the first station."
