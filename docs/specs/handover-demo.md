# Local v1 spec, part 2: handover and demo (l3-8)

- **Status:** Waiting for the owner's approval (2026-12-29)
- **Authorship:** the **owner chose** HD1 to HD4 (2026-12-29, all as Claude recommended). Claude wrote the lessons, the rules and this text. This is mostly documentation work, so it isn't on the list of core logic whose spec the owner writes
- **Lessons:** [07-local-v1-concepts.md](../learning/07-local-v1-concepts.md), lessons 4 to 6

## 1. Purpose
The team at SkyBridge (our fictional customer) can run NexusRAG from Monday without calling us, and the owner can show it in five minutes, even if the internet dies.

**Not in this part:** backups, monitoring (Phase 5), running on AWS (Phase 6), new search features.

## 2. Decisions
| # | Choice | Why |
|---|---|---|
| HD1 | **A:** one page, sorted by situation. Not B: a long manual | Nobody reads a manual when something is broken |
| HD2 | **A:** a command `list-documents`. Not B: describe the trick of uploading the same file again | A trick is forgotten when it matters |
| HD3 | **A:** two scores and a stop rule. Not B: one score | A wrong answer and a refusal are different problems |
| HD4 | **A:** a live demo with one saved run as a safety net. Not B: only a video | People can ask their own question |
| HD5 | *Open, recommended:* **A:** also a command `list-api-keys`. Not B: "write the number down when you create the key" | Someone leaves, and nobody knows which key to block |

## 3. Rules
**The two commands**
1. **`list-documents --tenant <name>`** shows each document of this customer: number, title, date, and one state in plain words: *used for answers*, *not ready yet*, *cancelled*, *failed*. Newest first, at most 50; `--limit` changes that, and a cut list says so.
2. **`list-api-keys --tenant <name>`** (HD5) shows number, label, date, and *active* or *revoked*. Never the key or any part of its hash.
3. **Both only read, and only this one customer.** An unknown customer is an error, not an empty list.

**The handover, `docs/handover.md`**

4. **Every situation has three parts:** you see this, do this, you know it worked when.
5. **The normal week:** a new customer, a new guide, a replaced guide (upload, wait for `COMPLETED`, then cancel), a guide cancelled by mistake, someone leaves.
6. **Alarms:** a job isn't finished, `DEAD_LETTER`, questions fail with an error, too many refusals, a wrong answer, a restart or a new version.
7. **Limits, said openly:** no backups, no monitoring, no permissions inside a company, no load test, no deleting. What to do meanwhile: keep the original files.
8. **Names:** which role decides what. Quality decides that a guide is cancelled, and grades answers.
9. **Adoption plan:** prepare, pilot (3 to 5 technicians), widen (one station), everyone. To go on after the pilot: at least 40 of their own questions, graded by Quality; **at least 9 of 10 given answers are right**, and **at most 2 of 10 answerable questions are refused**. **Stop at once** if an answer relies on a cancelled guide or a customer sees another customer's document.
10. **Every command was run once** exactly as written, with the result it promises.

**The demo, `docs/demo-script.md`**

11. **Five minutes, one story:** the problem, a cited answer next to its page, an honest refusal, a cancelled guide, what isn't built. For each step: what to click or type, and what to say.
12. **Before the demo:** a checklist (start, upload, wait, one test question).
13. **If something fails:** one sentence to say, and the saved run (`docs/demo-saved-run.md`), which is a real run and says when it was made.
14. **Nothing is claimed** that the README or the test summary doesn't prove.

**Staying true**

15. **The guard test covers the new pages:** links work, and every `app.cli` command named in them exists.

## 4. Tests
| # | Test | Expected | Rule |
|---|---|---|---|
| 1 | List a customer with a searchable, a waiting, a cancelled and a failed document | four lines with the right state | 1 |
| 2 | Customer B lists, while A has documents and keys | nothing of A | 3 |
| 3 | Unknown customer | an error and exit code 1 | 3 |
| 4 | More documents than the limit | the newest, and a note that the list is cut | 1 |
| 5 | List the keys, one of them revoked | both states; no key and no hash in the output | 2 |
| 6 | A page names a command that doesn't exist | the guard test fails | 15 |
| 7 | **Handover test:** every situation that can be caused here, done with real services | the promised result | 10 |
| 8 | **Rehearsal:** the whole script with real services, once also without internet | under five minutes; the saved run covers the failure | 11, 13 |

## 5. Plan
| Slice | What | Shown by |
|---|---|---|
| S1 | The two commands | Tests 1 to 5 |
| S2 | The handover page with the adoption plan | Tests 6, 7 |
| S3 | The demo script, the rehearsal and the saved run | Test 8 |

After S3: review questions, defense, merge on the owner's word. Target: Wed 2026-12-30.

**Cost:** S2 and S3 make a few paid calls (three guides and about 20 questions). No new dependency, no database change.

**Known limits:** the time of the rehearsal is measured without a speaking person, so the owner rehearses once aloud. A key that OpenAI refuses can't be tried here.
