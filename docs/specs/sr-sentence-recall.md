# Sentence recall spec (SR)

- **Status:** Approved by the owner (2026-12-26), with option A in section 5
- **Authorship:** the **owner** picked the relaxed matching rule in lesson 2 and chose S1 to S4, all as Claude recommended. Claude wrote the questions, the recommendations, rules 5 to 7, the test table with its results, and the text. The owner was asked for the results of tests 1 to 3 and took the recommendations instead, so those are recorded as **answer given**.
- **Lessons:** [06-evaluation-concepts.md](../learning/06-evaluation-concepts.md), sections 17, 20 and 21
- **Extends:** [ev-retrieval-metrics.md](ev-retrieval-metrics.md). Its page scores stay as they are.

## 1. Purpose
Recall@5 by page can say "found" when the model never saw the answer, because a page is split over several passages. On 2026-12-25 that hid 2 of 16 questions. This step adds the same two scores, recall@k and MRR (mean reciprocal rank), **by sentence**.

## 2. Input
The golden set already has what is needed: every evidence entry holds a `quote`, the exact sentence with the answer. The other side is the text of each search result, best first.

## 3. Rules
1. **Found means the whole sentence is in one passage.** Half in one passage and half in the next is not found. (S1)
2. **The document must match too.** The same sentence in a cancelled guide doesn't count. (S2)
3. **Matching:** both texts are reduced to letters and digits in lower case, then the sentence must be inside the passage. Line breaks, spaces and split words don't matter; another word does. (Lesson 2)
4. **Both scores are reported.** The sentence scores come first, the page scores stay for comparison with older reports. The search check on GitHub protects all four numbers. (S3, S4)
5. **Everything else is as in the page scores:** position is ignored for recall, the best position counts for MRR, not in the first `k` is 0, unanswerable questions are left out.
6. **A sentence without any letter or digit is an error** (`ValueError`), because an empty text would be "inside" every passage and always count as found.
7. "Answers that cite a needed page" stays a page score.

## 4. Spec tests
`k` = 5 everywhere.

| # | Situation | By page: recall / rank | By sentence: recall / rank |
|---|---|---|---|
| 1 | The passage with the sentence is at place 3 | 1 / 0.33 | 1 / 0.33 |
| 2 | Place 1 is the right page without the sentence; the sentence is at place 6 | 1 / 1 | **0 / 0** |
| 3 | The sentence is at place 2, but in the cancelled guide; the right guide isn't in the top 5 | 0 / 0 | 0 / 0 |
| 4 | The passage has a line break and a split word (`level dai ly`) | | 1 / 1 |
| 5 | The passage says "weekly", the sentence "daily" | | 0 / 0 |
| 6 | Half of the sentence at place 1, the other half at place 2 | 1 / 1 | 0 / 0 |
| 7 | The sentence is in the passages at places 2 and 4 | | 1 / 0.5 |
| 8 | Two sentences needed, only one found, at place 1 | | 0.5 / 1 |
| 9 | The sentence is `"--"` | | `ValueError` |
| 10 | The real guides, saved vectors, cancelled guides out | 15 of 16 | 13 of 16 |
| 11 | Only a sentence score drops below its floor | | the GitHub check fails |

## 5. A choice inside the plan: what the GitHub check stores
The saved file holds vectors and page numbers, but no text, so it can't look for a sentence.

| Option | For | Against |
|---|---|---|
| **A. Save each passage's text too (recommended)** | The check runs the real matching code; a corrected quote needs no new file | A larger file |
| B. Save only which passage holds which sentence | Tiny | The matching isn't checked, and the list goes stale when a quote changes |

The guides are public FAA documents. The text is added to the existing file next to the same vectors, so no text is embedded again and the page scores can't move.

## 6. Build plan
| Slice | What | Proof |
|---|---|---|
| S1 | The matching rule and the two scores by sentence, as pure functions in `metrics.py` | Tests 1 to 9 |
| S2 | `evaluate` counts both, and the report shows both, per question too | Unit and command tests |
| S3 | Text in the saved file and in the script that builds it; the GitHub check protects four numbers | Tests 10 and 11; red when a sentence score drops |
| S4 | One run on the 20 tuning questions with a new report; docs | The report shows both scores |

No new dependency. S4 makes about 20 small calls each to OpenAI embeddings and Gemini.

## 7. Known limits
- A very short sentence could match by accident. Today every tuning sentence is in one or two passages of its guide, so this doesn't happen.
- Letters and digits only means `1 1/2` and `11/2` look the same. The rest of the sentence keeps them apart.
- The rule compares text, not meaning: "Drain the tank" is inside "Do not drain the tank". Our quotes are long and copied word for word from the right guide, so this hasn't happened. A new quote should be a whole sentence, not a few words (review question R13).
- The score is about search, not about the written answer.

## 8. Result (S4, 2026-12-26)
[Report](../../backend/eval/reports/2026-12-26-sentence-scores.md), same settings and guides as the [run before](../../backend/eval/reports/2026-12-25-cancelled-guides-out.md). Nothing in the search or the answers was changed, so only the measuring is new.

| Score | By page | By sentence |
|---|---|---|
| Recall@5 | 15 of 16 | **13 of 16** |
| MRR | 0.74 | 0.63 |

**The new score lines up with the answers.** Claude compared every answer with the run of 2026-12-25: the facts are the same, so the grades the owner confirmed there still fit.

| | Correct | Partial | Wrong |
|---|---|---|---|
| Sentence in the top 5 (13 questions) | 13 | 0 | 0 |
| Sentence not in the top 5 (q011, q020, q021) | 0 | 1 | 2 |

By page, q011 and q021 counted as found although their answers were wrong and partial. Sixteen questions are few, so this is a good sign, not proof.

**What it says about the next step:** all three weak answers are search problems, not writing problems. On the saved vectors, q011's sentence is at rank 6, q021's at 82 and q020's at 322. Showing a few more passages can help q011 only.

The live scores differ a little from the GitHub check (MRR 0.63 against 0.6375) because the questions are embedded again in a run. The p95 of 6.8 s from the run before did not come back (now 1.4 s).
