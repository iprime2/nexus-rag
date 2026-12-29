# Phase 6 (started early): data and evaluation concepts

These lessons came up during the mentor-review follow-up (PRs C–F, 2026-11-25), before any evaluation code exists. ADR-0013 puts the evaluation baseline *before* hybrid search, so these ideas are needed early. The plan itself is in [docs/evaluation-plan.md](../evaluation-plan.md).

## 1. Revisions are metadata, not text (Q1)

**Scenario:** AC 43-9C (cancelled, 1998) and AC 43-9D (active, 2025) both explain maintenance records, in almost the same words. Both are indexed. A technician asks what a record entry must contain.

| Approach | What happens |
|---|---|
| Naive: top-k by similarity | Both revisions score almost the same, so the answer may come from 9C. For the customer that's an **audit finding**. |
| "Only answer above a similarity threshold" | Doesn't help: the threshold measures "is this text *about* the question", not "is this text *still valid*" |
| "Prefer the newest date" | Better instinct, wrong field: a document can be cancelled without replacement, and editorial updates change dates without changing rules |
| ✅ Store `status` (active / cancelled) on every chunk and **filter** before ranking | The FAA's own status decides, like the tenant filter decides ownership |

**Owner's answer:** use the revision date. The direction (decide on *information about* the document, not its text) was right; the reliable field is the status.

## 2. Measure before you change anything (Q3)

**Scenario:** hybrid search is added; five hand-picked questions "feel better". An interviewer asks: *by how much?*

- Without a "before" number there is no honest answer. Guessing ("50%, because we combine two methods") is the trap: combining methods doesn't add their benefits, and hybrid search can make some results worse.
- ✅ Run the **same fixed question set** before and after, and compare one metric.
- NestJS analogy: you benchmark an endpoint before adding a cache (p95 = 400 ms) and after (p95 = 120 ms). Without the first number, "faster" is a feeling.

## 3. Two layers, and what Hit@5 means (Q4)

- Search returns chunks ranked 1, 2, 3, … Only the **top 5** go to the LLM. If the right page isn't in them, the LLM never sees it.
- **Hit@5** = the share of questions whose correct page (from the golden set's `evidence`) is in the top 5.

| Question | Correct page ranked | Hit? |
|---|---|---|
| q001 | 2 | ✅ |
| q002 | 7 | ❌ |
| q003 | 1 | ✅ |
| q004 | not found | ❌ |

Hit@5 = 2 / 4 = **50%**.

**Debugging rule:** check the retrieval metric first. Hit@5 = 90% but only 50% correct answers means *search works and the LLM step fails*. Look at questions that hit but answered wrong: a chunk that cuts the answer in half, a prompt that doesn't force "answer only from the context", noisy context, or a cancelled revision in the context.

**Owner's answer:** "the search part". Corrected: high Hit@5 points at generation, not retrieval.

## 4. The golden set

A fixed list of questions with known answers and **source pages**, each checked by a person. Four types map to the customer's requirements: `factual`, `superseded` (trap), `unanswerable` (must refuse), `exact_term` (where keyword search should help). LLM-drafted questions tend to be easy for LLMs, so the first plan had the owner write at least a third. Since 2026-12-24 Claude writes all of them and the owner checks each one; the plan records what that costs.

## 5. Data provenance: pinning checksums

The FAA can replace a PDF behind the same URL. A SHA-256 per file in `datasets/faa/manifest.csv` makes every evaluation run traceable to exact files: a changed file shows up as `checksum mismatch` instead of silently shifting scores. The owner pinned all five files on 2026-11-25.

## 6. Make the mistake impossible (tool usability)

The owner hit two problems running the fetch script: browser file names didn't match the expected names, and running from another folder broke relative paths. Instead of documenting "rename the files" and "run from the root", the script now expects the browser's name and resolves paths from the repository root. **In FDE work customers run your tools without you: first ask whether the tool could have prevented the mistake; good error messages are second best.**

## 7. Scoring a search: recall@k and MRR (EV lesson 1, 2026-12-24)

**Picture a library.** You ask the librarian for the one book that answers your question. They bring five books, best guess on top.

| Score | Plain question | How |
|---|---|---|
| **Recall@5** | Was the right book among the five? | needed pages found in the top 5 ÷ pages needed, averaged over the questions |
| **MRR** (mean reciprocal rank) | How near the top was it? | 1 ÷ position of the first right page, averaged; not found = 0 |

Example with three questions, right page at position 1, at position 2, and not found:

| Question | Position | Recall@5 | 1 ÷ position |
|---|---|---|---|
| A | 1 | 1 | 1 |
| B | 2 | 1 | 0.5 |
| C | not found | 0 | 0 |
| **Average** | | **2/3 = 0.67** | **1.5/3 = 0.5** |

- Not found is set to 0 by rule. Computing "1 ÷ 0" would crash.
- Both scores look only at the **position**, never at the similarity number.
- With one right page per question, recall@5 equals Hit@5 (section 3).

**Owner's answers:** the position scores 1, 0.5 and 0 were right; recall was written upside down (3/2, corrected to 2/3), and the final MRR average was given.

**Real example:** a question the page did answer was refused, because its best score was 0.275 and the limit is 0.30. The low score came from one chunk covering five topics; the refusal came from the limit check *after* search. Two places to look, one symptom.

## 8. Good test questions (EV lesson 2, 2026-12-24)

**Picture a school exam.** If every question is copied from the textbook, everyone passes and you learn nothing.

| Type | Checks | Example from the set |
|---|---|---|
| Factual | Can it find a plain fact? | How often should I get my torque wrench calibrated? |
| Superseded | Does it use the **current** guide when the old one says something else? | Where does the annual inspection get written up? |
| Exact term | Does it handle codes and form numbers? | What do I put in block 6 of Form 8130-3? |
| Unanswerable | Does it say "I don't know"? | What tire pressure should I use on a Boeing 737? |

**Superseded** means *replaced by a newer one*, like last year's exam timetable: it still exists, but following it is a mistake.

**Owner's answers:** all four types matched correctly; "superseded" was explained.

## 9. Improve without fooling yourself (EV lesson 3, 2026-12-24)

| Idea | Picture | In NexusRAG |
|---|---|---|
| **Baseline** | Step on the scale before the diet | The first measured run, before any setting changes |
| **One change at a time** | Diet *and* running in one week: which one worked? | Chunk size and score limit are tried separately |
| **Overfitting** | Memorising the exam paper, then failing a new one | Settings that fit our 30 questions but not real users |
| **Split** | Practice papers and a sealed exam | 20 tuning questions, 10 final check questions (EV1) |
| **CI check** | A smoke alarm | GitHub fails the pull request when search scores drop |

**Where each setting acts:** the score limit runs *after* the search, so it can't change recall@5, only how often the system refuses. Chunk size changes both.

**Owner's answers.** Q34 (two settings changed at once) correct: neither change can take the credit, so try them one by one. Q35 partly: the owner picked the final check column as closest to real users; which setting to ship (A: 14/20 and 8/10, over B: 19/20 and 5/10, which overfitted) was given. For the spec, recall was first scored by position (3/5); it is 1 when the page is in the top 5 and 0 when it isn't.

## 10. The evaluation run (EV S3)

```mermaid
flowchart LR
    Q[Golden questions<br/>tuning split] --> C{Tenant holds exactly<br/>the 5 guides?}
    C -- no --> X[Stop, nothing paid]
    C -- yes --> A[Answer service<br/>same code as the API]
    A --> O[Outcome per question:<br/>found, cited, refused, error]
    O --> S[Scores] --> R[Report]
```

| Choice | Why | Without it |
|---|---|---|
| Use the real answer service | The score describes what users get | We would grade a copy that drifts from the product |
| Match documents by checksum | A title can be anything | A wrong or old file gives a believable but wrong score |
| An error is neither a refusal nor a wrong answer | An outage says nothing about quality | A model outage would *improve* the refusal score |
| Pause, then wait 20 s and 40 s on temporary failures | The free model tier limits calls per minute | We would measure the rate limit |
| Never overwrite a report | It is a record | Old numbers change silently |

"Out of credit" (HTTP 429, the same status as "too fast") now stops at once with `EMBEDDING_OUT_OF_CREDIT`: waiting doesn't add money.

## 11. Reading the baseline (EV S4, 2026-12-24)

Report: [2026-12-24-baseline.md](../../backend/eval/reports/2026-12-24-baseline.md), 20 tuning questions, one run.

| Finding | Evidence | Possible fix (none chosen yet) |
|---|---|---|
| **Cancelled guides leak into answers.** The biggest problem | 3 of 4 superseded answers cite a cancelled guide. Q014 is wrong because of it: the old AC 43-9C sends the inspection entry to the airframe record only, the new AC 43-9D allows either. Q011 is right by luck: old and new say the same | Let a document be marked as cancelled by *another* document, and leave it out of search |
| **Exact codes get lost.** | Q020 ("OpSpec A025"): the code is in AC 43-9D, but its page isn't in the top 5 | Keyword search next to vector search (H4) |
| **The score limit did nothing.** | All 4 refusals of unanswerable questions came from the model. Their best scores (0.40 to 0.48) are above the 0.30 limit and overlap the answerable ones (0.46 to 0.76) | No limit separates the two groups cleanly; raising it saves a model call at best |
| **A right answer without a source** | Q018 is correct but cites nothing | Prompt or a retry; look at more cases first |

**Read with care:** 16 answerable questions, so one question moves recall by about 6 points. The model's wording can change between runs. A wide citation (several chunks merged, such as p. 318-321) makes "cites a needed page" easier to reach.

## 12. The smoke alarm (EV S5)

```mermaid
flowchart LR
    V[Saved vectors<br/>in the repo] --> D[(Real Postgres<br/>and Qdrant)]
    D --> S[Our search code] --> M[recall@5, MRR]
    M --> F{Below the<br/>saved floor?}
    F -- yes --> R[Red: don't merge]
    F -- no --> G[Green]
```

- **Repeatable beats fresh.** The embedding API returned slightly different vectors for the same text. A check that fails without a code change gets ignored.
- **Only direction matters.** Cosine search ignores a vector's length, so each number can be squeezed into one byte. The scores stayed the same.
- **It was tested by breaking search on purpose:** 3 results instead of 5, reversed order, best result lost, wrong distance measure. All four turned it red.
- **A bug it helped find:** a test that left rows behind made another test fail, but only in some orders. The cleanup now runs after every integration test.

## 13. Review gate (2026-12-24)

The owner asked for the full answers, so all three are recorded as **answer given**.

| # | Question | Answer |
|---|---|---|
| R7 | Needed page 9; results are pages 1, 9, 4, 9, 2 | Recall@5 = 1 (found, counted once). Reciprocal rank = 1/2 (stops at the first hit, position 2) |
| R8 | Gemini is down for 3 of 20 questions | They are errors, not refusals. They are left out of the answer scores, the report says INCOMPLETE and the command exits with 1, so the scores must not be quoted. Their searches ran, so they still count for recall and MRR |
| R9 | Reversed results changed MRR, not recall | The same five results are there, so recall is unchanged. The right page moved from the top to the bottom, so MRR fell |

## 14. Choosing the embedding model (2026-12-25)

**Scenario:** OpenAI's large embedding model costs 6.5 times more than the small one. The easy assumption is that the expensive one finds more pages.

**What we did:** embedded the same 1,016 chunks and 20 tuning questions with both, and compared them with the metrics we already had. Small found 14 of 16 pages, large 13 of 16. The owner chose OpenAI over local models first, then confirmed the small one ([ADR-0016](../adr/0016-openai-small-embedding-model.md)).

- **Public scores make the shortlist, your own questions decide.** A benchmark averages over other people's documents.
- **One question is 6 points here.** With 16 questions, 14 against 13 is noise. The honest claim is "no gain for the extra money", not "small is better".
- **Look at single questions, not only the average.** Large moved the "OpSpec A025" page from position 363 to 7, and pushed another right page from 4 to 10. The totals hide both.
- **Order matters.** The score limit depends on the model, so the model is fixed before chunk size and score limit are tuned.
- **Open models are a real production option,** mainly when documents can't leave the network or volume makes an API expensive. Neither applies here today.

**Interview question:** *"Why didn't you use the better embedding model?"* I measured it on my own questions. It cost 6.5 times more and found no more pages, so I kept the small one and wrote down what would change my mind.

## 15. Defense D7–D9 (2026-12-25)

The owner asked for the full answers, so all three are recorded as **answer given**.

| # | Question | Answer |
|---|---|---|
| D7 | `enumerate(results[:k])` without `start=1`: what happens when the right page is first? | `ZeroDivisionError`, because position is 0 and the score is 1 / 0. It crashes on the best possible result. At position 2 it returns 1 / 1, a perfect score for a second place, so other results are silently too high |
| D8 | "Your recall@5 is 0.88, so your system is good, right?" | Not enough to say so. Recall checks only that the right page was found, not that the answer was right: q014 had its page at position 3 and still followed a cancelled guide. 3 of 4 superseded answers cite one. And it is 14 of 16 questions, so one question moves it by 6 points |
| D9 | How do you prove the cancelled-guide fix worked and broke nothing? | Change only that, run `evaluate` on the same 20 tuning questions, compare. Must go up: superseded answers citing no cancelled guide (1 of 4). Must not get worse: recall, MRR, answers citing a needed page, unanswerable refused, answerable refused. Read every answer that changed, and add a test that a cancelled guide's passage never reaches the model |

## 16. Remove first, then pick (CG lesson 1, 2026-12-25)

**Picture:** an open-book exam where a helper may bring five pages. The library holds a new edition and a cancelled old one with almost the same words. The helper brings a mix, and you copy a rule from the old book.

1. **The text can't say it is cancelled.** A person has to stamp the book: a status on the document.
2. **When the stamp is checked matters.** The helper's list, best first: new, old, new, old, old, new, new, new.

| Way | Steps | Valid pages |
|---|---|---|
| After | Take the first five, then drop the old ones | 2 |
| **Before** | Drop the old ones, then take the first five | **5** |

The owner found the first wording of this lesson too hard, then got both numbers right with this one.

**Today's data agrees:** on the 16 answerable tuning questions, "after" finds 14 right pages and "before" finds 15 (simulated on the saved vectors).

**Interview question:** *"Do you filter before or after vector search?"* Before, when the filter decides what may be used at all (tenant, validity), or the top k comes back short. A second check in the main database stays, because the vector index can lag behind.

Spec: [cg-cancelled-guides.md](../specs/cg-cancelled-guides.md).

## 17. Right page, wrong paragraph (CG result, 2026-12-25)
Cancelling the two guides fixed what it should: superseded answers without a cancelled source went from 1 of 4 to 4 of 4. But one question, q011, went from answered to refused.

**Library picture:** the answer is one sentence at the bottom of page 37. The helper brings a photocopy of the *top* of page 37. Our score asks "did you bring page 37?" and says yes. The student never sees the sentence and rightly says "I don't know".

| Question | What the score checks | What the model needs |
|---|---|---|
| q011 | Page 37 in the top 5: yes, rank 4 | The sentence: rank 6, not shown |
| q021 | Page 434 in the top 5: yes, rank 1 | The sentence: rank 82, not shown |

By page, search finds 15 of 16. By sentence, 13 of 16. The baseline had the same blind spot (14 and 12). The old q011 answer hid it, because the cancelled guide supplied the sentence.

**Lessons**
1. When one score gets worse, open that question before calling it chance. Repeating it five times gave the same refusal.
2. A score is a stand-in for what you care about. Check now and then that the two still agree.

**Interview question:** *"Your recall is 94%, but the model refuses a question it should answer. Why?"* First check that recall measures what the model received: page-level hits can miss the passage. Then look at rank, chunk borders and top k.

## 18. Review gate R10–R12 (CG, 2026-12-25)

The owner asked for the full answers, so all three are recorded as **answer given**.

| # | Question | Answer |
|---|---|---|
| R10 | Qdrant was down during `cancel-document`, came back, and nobody ran the command again. Can an answer use the old guide? | No. The register (Postgres) says CANCELLED, and search drops its passages. But its vectors are still on the shelf and take places in the top 5, so the user may get fewer than five passages. Running the command again removes them |
| R11 | Restore writes ACTIVE first, then OpenAI fails. What do users notice? | The register says ACTIVE, the shelf is empty: the guide looks fine but is never found, without an error. Running restore again answers "already active" and repairs nothing. Our order fails safely: the guide stays CANCELLED and the same command can be repeated |
| R12 | The needed sentence is at place 6; another part of its page is at place 3; the top 5 are shown | By page: found. By sentence: not found. The model should say it doesn't have enough information |

## 19. Defense D10–D12 (CG, 2026-12-25)

| # | Question | Owner's answer | Full answer |
|---|---|---|---|
| D10 | A shortcut in `cancel_document`: already CANCELLED, so return `True`. When does it hurt? | ✅ When the first run failed halfway and someone runs it again: the command says done, but it isn't. Small correction: the guide is already hidden by then, and cancelling never calls an AI model | The first run marked the document while Qdrant was down. With the shortcut, the second run never reaches the deletion, so the old vectors keep taking places in the top 5. Our code has no shortcut, and the test for spec rules 5 and 6 fails if someone adds it |
| D11 | Why not tell the model in the prompt to ignore cancelled guides? | ✅ Better to take the old passages out of the search, so the top 5 holds relevant passages and not the old and new version of the same text | Also: the old guide's text doesn't say it is cancelled, so the model can't know. And a prompt is a request, not a guarantee; such rules belong in backend code |
| D12 | One more question is refused than before. Did you make it worse? | Answer given | For that question the user gets less, but the old answer was right by luck: its only source was a cancelled guide. The valid sentence is at rank 6, a search problem that existed before and is now visible. Overall 13 answers are correct instead of 11, and no answer about a replaced guide cites a cancelled one |

## 20. Two teachers (SR lesson 1, 2026-12-25)
A helper may bring five pieces of paper to an open-book exam. Page 37 was cut in two, and only the top piece came; the answer is on the bottom piece. Teacher 1 asks "is it from page 37?" (yes). Teacher 2 asks "is the answer on it?" (no). Only Teacher 2 predicts whether the student can answer.

| Question | Page at place | Sentence at place | By page | By sentence |
|---|---|---|---|---|
| A | 1 | 1 | yes | yes |
| B | 2 | 7 | yes | no |
| C | 4 | 4 | yes | yes |
| D | not found | not found | no | no |
| **Recall@5** | | | 3 of 4 | 2 of 4 |

The first wording was too hard; after the simpler one the owner got C and D right.

## 21. Finding a sentence in PDF text (SR lesson 2, 2026-12-26)
Comparing character by character misses 12 of our 16 quotes, although each is there: the PDF text has a line break in the middle. Some words are even split (`Airworthine ss Re le ase`). So both texts are cleaned the same way first: keep only letters and digits, in lower case.

| Passage, looking for "Check the oil level daily" | Strict | Relaxed |
|---|---|---|
| `Check the oil level daily` | match | match |
| `Check the oil` (new line) `level dai ly` | no | match |
| `Check the oil level weekly` | no | no |

The owner chose the relaxed rule as the right one; Claude filled in the table.

## 22. Does the new score tell the truth? (SR result, 2026-12-26)
A score is useful when it agrees with what users get. The same 16 answers, sorted by the new score:

| | Correct | Partial | Wrong |
|---|---|---|---|
| Sentence found (13) | 13 | 0 | 0 |
| Sentence not found (3) | 0 | 1 | 2 |

By page, two of the three weak answers looked fine. So the sentence score points at the real problem: search, not the writing.

**It also says which fix can work.** The missing sentences are at ranks 6, 82 and 322. Showing more passages can reach rank 6. It can't reach 82 or 322: those need a better search (for example keyword search next to vectors) or other chunk sizes.

**Interview question:** *"How do you know your metric is any good?"* I compared it with answers graded by a person. Every question where the sentence was found had a correct answer, and none where it wasn't. With 16 questions that is a good sign, not proof.

## 23. Review gate R13–R15 (SR, 2026-12-26)

| # | Question | Owner's answer | Full answer |
|---|---|---|---|
| R13 | Looking for "Drain the tank" in "Do not drain the tank": found or not? Is that a problem? | ❌ Said not found, because the meanings are opposite. ✅ Right that it would be a problem | **Found.** The code compares letters, not meaning: `drainthetank` is inside `donotdrainthetank`. In practice our quotes are long and copied word for word, so it doesn't happen today. The fix is a longer quote, not more cleaning |
| R14 | Someone removes the document check. When is the result wrong? | Partly: old version data would come back. The bug itself: answer given | When a cancelled guide is searchable again. Its copy of the sentence would count as "found", so the score would reward an answer from a cancelled source |
| R15 | Small chunks cut a sentence in two; both halves are in the top 5. What do the scores say? | Didn't name the scores. ✅ Added a good point: the two halves take two of the five places, so the model gets less context | By page: found. By sentence: not found (S1) |

## 24. Defense D13–D15 (SR, 2026-12-26)

The owner asked for the full answers, so all three are recorded as **answer given**.

| # | Question | Answer |
|---|---|---|
| D13 | `letters_and_digits("At 5 psi!")`, and is `letters_and_digits("--")` in the cleaned "Check the oil"? | `at5psi`, then `True`. Nothing is left of `--`, and an empty text is inside every text. So a quote like that would count as found everywhere; `Quote` and the golden-set checker refuse it |
| D14 | "Recall was 94%, now you report 81%. Did your system get worse?" | No. The search and the answers are the same; the measuring is stricter. By page it is still 94%. The new score asks whether the model saw the sentence, and it agrees with the graded answers. Never compare a page score with a sentence score |
| D15 | "Why not show 10 passages instead of 5?" | It can help one of the three: the sentences are at ranks 6, 82 and 322, so 13 of 16 becomes at most 14. About twice the text per question costs more and can distract the model. Worth testing on the tuning questions, but the other two need a better search |

## Exercises
1. Open `datasets/faa/manifest.csv`. Change one character of a checksum and run `uv run python -m scripts.fetch_faa_dataset --offline`. What does it report? Undo the change.
2. Write one `unanswerable` question for the FAA corpus as a golden-set line, and run `uv run python -m app.cli check-golden-set` on it. (Don't commit it yet.)

## Interview questions
- **"How do you evaluate a RAG system?"** A fixed, human-verified golden set; separate retrieval metrics (Hit@k) from generation metrics (citation correctness, refusal, faithfulness); a baseline before every change; reports tied to a commit.
- **"Your answers cite outdated documents. How do you fix it?"** Model document status as metadata and filter on it; add trap questions to the eval set; similarity can't separate revisions.
- **"Retrieval is good but answers are wrong. Where do you look?"** At the generation step: chunk boundaries, the grounding prompt, noisy context, and conflicting sources in the context.
