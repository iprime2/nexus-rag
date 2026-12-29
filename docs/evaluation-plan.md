# Evaluation plan

> **Built or planned? (2026-12-28)** Most of this page exists.
>
> **Built:** 30 checked questions, all automatic scores in section 3, grading by hand, the reports, and a check of the search for every pull request.
>
> **Planned:** the final check with the 10 questions kept aside, an AI model as judge (RAGAS), scores in Langfuse.

**Goal:** every quality claim about NexusRAG comes from a measured run against a fixed, human-verified question set. No guessed numbers (`CLAUDE.md` hard rules; ADR-0013 puts the baseline **before** H1–H4 so later changes can be compared against it).

Owner decisions (2026-11-25): Claude drafts candidate questions and the owner verifies every one (E1; the owner-written third was dropped on 2026-12-24, see Process); a format checker now (E2); the starting metrics below (E3).

## 1. What we evaluate, and why in two layers

| Layer | Question it answers | If it fails, you fix… |
|---|---|---|
| **Retrieval** | Did search return the page that holds the answer? | Chunking, embeddings, filters, hybrid search |
| **Generation** | Given those pages, is the answer correct, cited and honest? | Prompt, citation parsing, refusal rules, model |

Measuring both tells you *where* a wrong answer came from. High retrieval + low answer quality means the LLM step is failing; low retrieval means the LLM never saw the right page.

## 2. The golden set

File: [`eval/golden_set.jsonl`](../backend/eval/golden_set.jsonl), one question per line. Checked by `uv run python -m app.cli check-golden-set` (also a unit test, so CI fails on a broken file).

| Field | Meaning |
|---|---|
| `id` | `q001`, `q002`, …; never reused |
| `type` | `factual` · `superseded` · `unanswerable` · `exact_term` (below) |
| `question` | Written the way a technician would ask it |
| `answerable` | `false` only for `unanswerable` questions |
| `expected_answer` | Short reference answer (answerable questions) |
| `evidence` | `[{doc_id, page, quote}]`: where the answer is written; `doc_id` must be in `datasets/faa/manifest.csv` |
| `written_by` | `owner` or `claude` (honest attribution) |
| `verified_on` | Date the owner checked the answer against the page; `null` = **draft**, skipped by eval runs |
| `split` | `tuning` (used to try settings) or `final` (the sealed exam, run once at the end); see the [metric spec §5](specs/ev-retrieval-metrics.md) |
| `notes` | Optional |

Example line:
```json
{"id": "q001", "type": "factual", "question": "What must a maintenance record entry contain?", "answerable": true, "expected_answer": "…", "evidence": [{"doc_id": "AC 43-9D", "page": 5, "quote": "…"}], "written_by": "owner", "verified_on": "2026-12-15", "split": "tuning"}
```

### Question types (mapped to the customer requirements)

| Type | Tests | Target count (of 30–50) |
|---|---|---|
| `factual` | Basic retrieval and answering | the rest |
| `superseded` | Answers come from the **active** revision (AC 43-9C/9D, AC 120-16E/16G). The checker rejects evidence from a cancelled document. | ≥ 5 |
| `unanswerable` | The system says it doesn't know instead of guessing | ≥ 5 |
| `exact_term` | Codes and form numbers (e.g. "Form 8130-3"): where keyword search should help, so H4 can be measured | ≥ 5 |

These are target **counts** for building the set, not results.

### Process
1. Claude drafts candidates from the PDFs (`written_by: claude`, `verified_on: null`).
2. The owner opens each cited page, checks the quote and the answer, and edits, rejects or verifies it (sets `verified_on`).
3. **Changed 2026-12-24 (owner decision):** Claude writes all 30 questions; the first plan had the owner write at least a third. Reason: the owner has no aviation background, and reading the PDFs to invent questions cost more time than it was worth. **What we lose:** questions an LLM writes tend to be easy for an LLM to answer, so scores may look better than real use. To limit that, questions use everyday words instead of the guide's wording, and several are near misses (the topic is in the guides, the answer isn't). Every report must say that the questions were written by an LLM and checked by a person.
4. `check-golden-set` must pass. Only verified questions count.
5. After the baseline run, the set changes only through reviewed commits. Every report names the commit of the set it used.

**How the PDFs are read (resolved 2026-12-24):** the owner attached the five files; their checksums match the manifest, and the text comes from our own extractor. A script checked that each quote is on its cited page and on no other page of that document. The owner checks each question on a sheet that shows the real page with the quote highlighted.

**Known gap:** AC 43-9C and AC 120-16E are cancelled by *another* document. NexusRAG only hides old versions of the *same* document, so `superseded` questions may fail in the baseline. Measure first, then decide. **Closed by CG (2026-12-25):** 3 of 4 failed in the baseline, none after the two guides were cancelled ([result](specs/cg-cancelled-guides.md#8-result-s5-2026-12-25)).

**Known gap:** recall@5 and MRR compare pages, not sentences. A page is split over several passages, so a question can count as found although the passage with the answer wasn't. On 2026-12-25 that hid 2 of 16 questions (q011, q021). **Closed by SR (2026-12-26):** both are now scored by sentence too.

## 3. Metrics (starting set)

The metric *functions* are core logic: the owner writes their spec when we build them (`CLAUDE.md` → Ownership rules). This table only defines what they measure.

| Metric | Layer | Definition | How it's computed |
|---|---|---|---|
| **Recall@5 and MRR** | Retrieval | Is an evidence `(doc_id, page)` among the top-5 retrieved chunks, and how near the top ([spec](specs/ev-retrieval-metrics.md)); recall@5 was called Hit@5 in the first plan | Automatic |
| **Recall@5 and MRR by sentence** | Retrieval | Is the golden `quote` itself inside one of the top-5 passages ([spec](specs/sr-sentence-recall.md), 2026-12-26). The main search score: it says whether the model saw the answer | Automatic |
| **Citation correctness** | Generation | % of answers whose citations include an evidence page | Automatic |
| **Refusal correctness** | Generation | Unanswerable: % correctly refused. Answerable: % wrongly refused. Both are reported. | Automatic (refusal is a structured field in the answer) |
| **Superseded avoidance** | Generation | % of `superseded` answers that cite no cancelled document | Automatic |
| **Answer correctness** | Generation | correct / partial / wrong against `expected_answer` | Owner grades the baseline by hand; later an LLM judge (RAGAS), calibrated against the owner's grades |
| **Latency p50 / p95** | System | End-to-end `ask` time; time per stage is in the traces (Langfuse) | Automatic |

## 4. Reports
- Saved as `eval/reports/<date>-<label>.md`, never edited after the run.
- Each report records the git commit, the golden-set commit, the configuration (chunk size, top-k, models), every metric, and the list of failed questions.
- The README and the demo only quote numbers that appear in a report.

## 5. Tools, in teaching order

| Stage | Tool | Why at this stage |
|---|---|---|
| 1 | Plain Python | Understand each metric before a library hides it |
| 2 | RAGAS | LLM-judged metrics (faithfulness, answer relevance). A new dependency, explained when added. |
| 3 | Langfuse | Traces of each retrieval and LLM call, linked to eval runs. Self-hosted vs. cloud decided then. |

## 6. Timeline (ADR-0015)

| When | What |
|---|---|
| ✅ 2026-11-25 | Owner downloaded the 5 PDFs in a browser and pinned their SHA-256 (`--offline --pin`) |
| ✅ 2026-12-24 | Claude drafted 30 questions (11 factual, 6 superseded, 7 exact term, 6 unanswerable) |
| ✅ 2026-12-24 | Owner checked all 30 on a sheet with pictures of the cited pages |
| Next | [Metric spec](specs/ev-retrieval-metrics.md) (owner) → metric code → ✅ [first run](../backend/eval/reports/2026-12-24-baseline.md) (2026-12-24) → the owner grades the answers |
| **2027-01-04** | Baseline report + CI check on retrieval |
