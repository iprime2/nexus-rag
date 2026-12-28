# Local v1 spec, part 1: documents a stranger can trust (l3-7)

- **Status:** Draft, waiting for the owner's approval
- **Authorship:** the **owner chose** LV1 to LV4 (2026-12-28, all as Claude recommended). Claude wrote the lessons, the rules and this text. This is documentation work, so it isn't on the list of core logic whose spec the owner writes
- **Lessons:** [07-local-v1-concepts.md](../learning/07-local-v1-concepts.md)

## 1. Purpose
A person who has never seen NexusRAG can understand it in about two minutes, start it with only the README, and check every claim. Today the README promises parts that don't exist, and with the example settings every question gets "not enough information" without a reason.

**Not in this part:** the handover document and the demo script (l3-8), a demo mode without keys (LV1 B), new search features.

## 2. Decisions
| # | Choice | Why |
|---|---|---|
| LV1 | **A:** the README asks for the OpenAI and Gemini keys before the start, and the program warns when it runs with fake parts. Not B: a demo mode with stored vectors | Little work, and nobody is misled |
| LV2 | **A:** a short README; details stay in `docs/`. Not B: everything on one page | Interviewers read little |
| LV3 | **A:** the C4 picture as Mermaid text in the README. Not B: an image from a drawing tool | It changes with the code, and a review shows every change |
| LV4 | **A:** one page `docs/test-summary.md`, sorted by risk; each older design document gets a note "built / planned". Not B: rewrite the design documents | The original design stays readable |

## 3. Rules
**The program**
1. **An answer made with fake parts says so.** `degraded` contains `fake_embeddings` and/or `fake_llm`, in the JSON answer, in the stream's last event and in the CLI `ask`. Also when the answer is "not enough information".
2. **The API and the embed worker log one warning at the start** when a part is fake. Nothing else changes; production still refuses fake parts.

**The README**

3. **Every claim is proven or planned.** Proven: with a link to the test, report or document. Planned: with a date. Anything else is deleted.
4. **Contents, in this order:** what it is and for whom; the picture; results; start it yourself; what isn't built yet; where to read more.
5. **Every number names its report and its limits.** The answers were graded 13 correct, 1 partial and 2 wrong of 16; the questions were written by an LLM (large language model) and checked by the owner; there are 20 of them; one user at a time.
6. **"Not built yet" is complete.** At least: keyword search, permissions inside one company, load test, AWS, metrics, deleting documents, tested backups.
7. **The start works from a fresh copy**, with every command needed: keys, start, customer and API key, upload, wait, question. No step is only in someone's head.

**The picture**

8. **C4 level 2 only:** programs and data stores that run today, every arrow says what it does, planned parts aren't drawn.

**The test summary**

9. **Sorted by risk, not by number of tests.** Each row: what could go wrong, how it is checked (with the test's name), the result, and what is not checked.

**Staying true**

10. **A test guards the documents:** every long-running program in `docker-compose.yml` is in the picture, and every link from the README and the test summary to a file in this repository works.

## 4. Tests
| # | Test | Expected | Rule |
|---|---|---|---|
| 1 | Ask with fake vectors and a fake model | `degraded` names both, also for "not enough information" | 1 |
| 2 | Ask with real providers (replaced in the test) | `degraded` is empty | 1 |
| 3 | The same as 1 over the stream | the last event names both | 1 |
| 4 | Start with a fake part, and without | one warning; none | 2 |
| 5 | Remove `sweeper` from the picture | the document test fails | 10 |
| 6 | A link to a file that doesn't exist | the document test fails | 10 |
| 7 | **Stranger's test:** a fresh copy, only the README, real keys, one FAA guide | a cited answer; the minutes are measured and written down | 7 |

## 5. Plan
| Slice | What | Shown by |
|---|---|---|
| S1 | The warning for fake parts | Tests 1 to 4 |
| S2 | README with the C4 picture, and the test that guards it | Tests 5, 6 |
| S3 | `docs/test-summary.md`; notes on the older design documents | Every named test exists; a look at each document |
| S4 | Stranger's test, then repair what confused | Test 7 |

After S4: review questions, defense, merge on the owner's word.

**Cost:** S4 makes a few paid calls (one guide of about 30 passages and a handful of questions). No new dependency.

**Known limits:** test 10 checks that links and program names are there, not that a sentence is true; that stays a review task. The FAA blocks automatic downloads, so a stranger downloads the guide in a browser.
