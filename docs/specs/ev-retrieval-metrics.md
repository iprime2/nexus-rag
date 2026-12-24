# EV retrieval metrics spec (recall@k and MRR)

- **Status:** Approved by the owner (2026-12-24)
- **Authorship:** the **owner** specified the position scores and the not-found rule for MRR (S2), that a page range containing the needed page is a hit (S4) and that unanswerable questions are left out (S5); S4 and S5 followed Claude's recommendation. The owner **chose** the 20/10 split (EV1). Claude gave the answers to S1 (the owner first scored recall by position: 3/5) and to which position counts in S3 (the owner saw that a page can appear twice). Claude added rules 4, 6 and 7 and wrote the text. See [ownership.md](../learning/ownership.md).
- **Code:** `app/evaluation/metrics.py` (the run: `corpus.py`, `runner.py`, `scores.py`, `report.py`) · **Tests:** `tests/unit/test_metrics.py`, `tests/unit/test_evaluation.py`, `tests/integration/test_evaluate_cli.py`
- **Lessons:** [06-evaluation-concepts.md](../learning/06-evaluation-concepts.md), sections 7 to 9

## 1. Purpose
Score one question's search results against the page that holds the answer, then average over the questions. The functions are pure: no database, no network, no model.

They do **not** judge the written answer, the citations or refusals. Those are separate scores.

## 2. Input
| Input | Meaning |
|---|---|
| needed pages | One or more `(doc_id, page)` from the golden set's `evidence` |
| results | Search results, **best first**: `doc_id`, `page_start`, `page_end` |
| `k` | How many results count (default 5) |

## 3. Rules
1. **Recall@k** for one question = needed pages found in the first `k` results ÷ needed pages. The position inside the first `k` doesn't matter. (S1)
2. **Reciprocal rank** for one question = 1 ÷ position of the **first** result that holds a needed page; not in the first `k` = 0, set by rule and never computed as 1 ÷ 0. **MRR** is its average. (S2)
3. **The same page twice:** the best position counts for the rank, and recall counts the page once. (S3)
4. **The document must match too:** page 9 of the cancelled AC 43-9C is not a hit for page 9 of AC 43-9D.
5. **Page ranges:** a result covering pages 448 to 450 holds page 449. (S4)
6. **Unanswerable questions are left out** of both averages. They are scored on refusal instead. (S5) Passing a question without needed pages is a bug in the caller: `ValueError`.
7. Averaging over zero questions is an error, never a score of 0.

## 4. Spec tests
| # | Needed | Results (best first) | Recall@5 | Reciprocal rank |
|---|---|---|---|---|
| 1 | page 9 | at position 1 | 1 | 1 |
| 2 | page 9 | at position 3 | 1 | 1/3 |
| 3 | page 9 | at position 4 | 1 | 0.25 |
| 4 | page 9 | not in the results | 0 | 0 |
| 5 | page 9 | at positions 2 and 4 | 1 | 0.5 |
| 6 | page 9 | at position 6, `k` = 5 | 0 | 0 |
| 7 | page 449 | one result covering 448 to 450, at position 1 | 1 | 1 |
| 8 | page 9 of 43-9D | page 9 of 43-9C at position 1 | 0 | 0 |
| 9 | pages 3 and 9 | only page 3, at position 2 | 0.5 | 0.5 |
| 10 | page 9 | no results at all | 0 | 0 |
| 11 | none | anything | `ValueError` | `ValueError` |
| 12 | average of tests 1, 3 and 4 | | 2/3 | 1.25/3 |

## 5. The split (EV1)
20 **tuning** questions and 10 **final check** questions, every type in both, chosen before the first run and stored in the golden set.

| Type | Tuning | Final check |
|---|---|---|
| factual | 7 | 4 |
| superseded | 4 | 2 |
| exact_term | 5 | 2 |
| unanswerable | 4 | 2 |

The final questions were picked by rule, not by hand: within each type, the ids whose SHA-256 hash sorts first (q006, q007, q009, q010, q016, q017, q019, q024, q026, q028).

Settings are tried on the tuning questions only. The final check runs once at the end, with today's settings and with the chosen ones. With 8 answerable final questions, one question is worth 12.5 points of recall, so small differences there mean nothing.

## 6. Build plan
| Slice | What | Proof |
|---|---|---|
| S1 | The two functions and their averages | Spec tests 1 to 12, written first |
| S2 | `split` field in the golden set; the checker reports the split by type | Unit tests |
| S3 | CLI `evaluate`: runs the questions through the real search and answer code and writes a report. Also: "OpenAI is out of credit" stops at once with its own error instead of retrying | Unit tests with fakes, one integration test |
| S4 | First real run on the tuning questions = the **baseline report** (real OpenAI and Gemini calls) | `eval/reports/…-baseline.md` |
| S5 | GitHub check that fails when the search scores drop. No API calls: it uses saved vectors (section 7) | A deliberately broken search turns it red |

Tuning chunk size and the score limit, and the final check, come after S5.

## 7. The search check on GitHub (owner decisions, 2026-12-24)
| Decision | Choice | Why |
|---|---|---|
| **EV2** Where the vectors come from | A compressed copy in the repo: `eval/retrieval_snapshot.bin.gz` (1.4 MB, one signed byte per number) | Embedding the same question twice gave slightly different vectors and moved q015 from position 5 to 4. Saved vectors are repeatable, free and need no key |
| **EV3** When it fails | On any drop below `eval/retrieval_floor.json` | The vectors never change, so a drop comes from our code. Accepting one means lowering the floor in the pull request |

- `tests/integration/test_retrieval_floor.py` loads the vectors into real Postgres and Qdrant and runs the product's own `search`.
- A unit test fails when the default chunk settings, the embedding model or a tuning question no longer match the snapshot. Rebuild with `scripts/build_retrieval_snapshot.py`.
- **Not covered:** a change inside the chunking code (the PDFs aren't in the repo), and the written answers (run `evaluate`). The final questions are not in the snapshot.
- The floor's MRR (0.677) differs from the baseline report (0.674) because of that one position in q015.
