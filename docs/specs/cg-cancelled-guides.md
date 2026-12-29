# Cancelled guides spec (CG)

- **Status:** Approved by the owner (2026-12-25)
- **Authorship:** the **owner chose** the design (CG1 A, CG2 A) and the rules S1 to S4, all as Claude recommended, and decided that the tests follow from S1, S2 and S3. Claude wrote the questions, the recommendations, rules 5 to 8, the test wording and the text.
- **Lesson:** [06-evaluation-concepts.md](../learning/06-evaluation-concepts.md), section 16

## 1. Purpose
AC 43-9C and AC 120-16E are cancelled, but the system doesn't know it. They are separate documents, so the rule that hides old versions of the *same* document never applies. In the baseline, 3 of 4 answers about replaced guides cited a cancelled one, and q014 was wrong because of it.

After this change a person can mark a document as cancelled, and it stops being used for answers.

**Not in this change:** guessing from the text which guide replaces which (CG2 B), storing the replacement's ID, and an API endpoint. Only an operator can cancel for now.

## 2. Decisions
| # | Choice | Why |
|---|---|---|
| CG1 | **A:** the vectors leave Qdrant; the text and the file stay stored. Not B: keep the vectors with a flag and filter every search | Cancelled passages take none of the five places, and no search can forget the filter. Old versions already work this way. Price: undoing it embeds the document again |
| CG2 | **A:** a person marks the document with a command. Not B: read it from the new guide's text | A wrong guess would hide a valid guide |

## 3. Rules
1. **Undo exists.** `restore-document` brings a cancelled document back into the search. (S1)
2. **An upload never restores.** Uploading the file of a cancelled document changes nothing; only `restore-document` does. (S2)
3. **The mark counts at once.** It is saved in Postgres first. From then on no search returns the document, even if Qdrant is down and still holds its vectors. The command then reports that the clean-up isn't finished, and running it again finishes it. (S3)
4. **No valid source, no answer.** A question that only a cancelled document answers gets "not enough information". (S4)
5. **Own documents only.** The tenant is part of the query. Another tenant's document and an unknown ID give the same "not found".
6. **Both commands can be repeated** with the same result.
7. **Restored means searchable.** The document becomes active only after its vectors are back. If embedding or Qdrant fails, it stays cancelled.
8. **Cancelled while it is being indexed:** the cancellation wins, and the vectors just written are removed.
9. **Only a searchable document can be cancelled.** One that was never indexed gives a clear error. (Added while building S2. Otherwise a failed first upload would free the file's checksum, and uploading it again would create a second, valid copy, against rule 2.)

**Known limit:** cancelling and restoring the same document at the same moment can leave it active without vectors, so it is missing from the search. Running `ingest` on the file repairs it. Accepted because an operator runs both commands by hand.

## 4. Spec tests
| # | Situation | Expected | From |
|---|---|---|---|
| 1 | Cancel a document, then search | None of its pages; the five places go to other documents | CG1 |
| 2 | Cancel, restore, search | Its pages are back | S1 |
| 3 | Upload the file of a cancelled document again (API) | `duplicate`; still cancelled; not in the search | S2 |
| 4 | `ingest` the file of a cancelled document (CLI) | Refused with a clear message; nothing embedded; not in the search | S2 |
| 5 | Cancel while Qdrant is down | Marked as cancelled, exit code 1, "run it again"; its pages never reach the results | S3 |
| 6 | Test 5, then Qdrant is back and the command runs again | Vectors gone, exit code 0 | S3 |
| 7 | Every passage about the question is in cancelled documents | Refusal, no model call | S4 |
| 8 | Tenant A cancels tenant B's document | "Not found"; B's document unchanged | rule 5 |
| 9 | Restore while embedding fails | Still cancelled; no vectors left | rule 7 |
| 10 | Cancel between writing the vectors and activation | Still cancelled; no vectors left; a restore still works | rule 8 |
| 11 | Cancel a document that was never indexed | Refused; document unchanged | rule 9 |

## 5. Two traps in today's code
- **The CLI re-indexes a known file.** `ingest` on a file it already has rebuilds its chunks and vectors, so a cancelled guide would return to Qdrant (tests 3 and 4 differ for this reason).
- **The undo keeps the vectors of an active version.** `index_version` leaves an `ACTIVE` version's vectors in place when activation fails. For a cancelled document they must go, or they take places in the top 5 (test 10).

## 6. Build plan
| Slice | What | Proof |
|---|---|---|
| S1 | `CANCELLED` document status; migration for the check constraint. Its downgrade stops if cancelled documents exist, instead of making them active again | Migration up, down and up again; downgrade with a cancelled row refuses |
| S2 | `cancel` and `restore` functions; both traps closed | Tests 1, 2, 5 to 10 |
| S3 | Commands `cancel-document` and `restore-document`; `ingest` refuses; the API shows the document's `status`, so an uploader sees why it isn't used | Tests 3 to 6 through the command or the API |
| S4 | `evaluate` accepts cancelled documents and its report says how many are cancelled; the search check on GitHub cancels the two guides first, and its floor goes up | Search check green, and red when the cancelling is removed |
| S5 | Cancel both guides in the local FAA tenant, run `evaluate` on the 20 tuning questions, compare with the baseline; docs | A new report next to the baseline |

No new dependency. S5 makes about 20 calls each to OpenAI embeddings and Gemini.

## 7. How we judge it
| Score | Baseline | Wanted |
|---|---|---|
| Superseded answers citing no cancelled document | 1 of 4 | 4 of 4 |
| Recall@5 | 14 of 16 | not lower |
| MRR | 0.67 | not lower |
| Answers that cite a needed page | 12 of 15 | not lower |
| Unanswerable questions refused | 4 of 4 | not lower |
| Answerable questions refused | 1 of 16 | not higher |

A simulation on the saved vectors (2026-12-25, search only) gave recall 15 of 16 and MRR 0.755. Removing cancelled passages *after* the search would give 14 of 16 and 0.740, and leave four questions with only two passages.

## 8. Result (S5, 2026-12-25)
[Report](../../backend/eval/reports/2026-12-25-cancelled-guides-out.md) and [grades](../../backend/eval/reports/2026-12-25-cancelled-guides-out-grades.md), next to the [baseline](../../backend/eval/reports/2026-12-24-baseline.md).

| Score | Baseline | Wanted | Now | Met? |
|---|---|---|---|---|
| Superseded answers citing no cancelled document | 1 of 4 | 4 of 4 | **4 of 4** | yes |
| Recall@5 | 14 of 16 | not lower | 15 of 16 | yes |
| MRR | 0.67 | not lower | 0.74 | yes |
| Answers that cite a needed page | 12 of 15 | not lower | 14 of 14 | yes |
| Unanswerable questions refused | 4 of 4 | not lower | 4 of 4 | yes |
| Answerable questions refused | 1 of 16 | not higher | **2 of 16** | **no** |

**The missed target is q011** (airworthiness release forms, 60 days). It was refused in the run and in five repeats, so it isn't chance. Its baseline answer cited only the cancelled AC 120-16E. The same sentence in the valid AC 120-16G is at search rank 6 (it was 14), one place too low for the model to see it. Refusing was right for what the model was given.

**What it uncovered:** recall@5 compares *pages*. Page 37 is split over several passages; another passage of that page is at rank 4, so q011 counts as found. Checked by sentence (is the golden quote in a top-5 passage?), on the saved vectors:

| Recall@5 | Baseline | Now |
|---|---|---|
| By page (our score) | 14 of 16 | 15 of 16 |
| By sentence | 12 of 16 | 13 of 16 |

Found by page but not by sentence: q011 (sentence at rank 6) and q021 (rank 82). Changing the score is a separate step, because the metric's spec belongs to the owner.

**Time per question:** p50 1.6 s (was 1.7 s), p95 6.8 s (was 3.7 s). With 20 questions, p95 is one slow call; the cause was not investigated.
