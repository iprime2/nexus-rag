# Evaluation data

| File | What |
|---|---|
| `golden_set.jsonl` | The golden question set, one JSON object per line. 30 questions; all checked by the owner on 2026-12-24 |
| `reports/` | One report per evaluation run, never edited; grades by hand are in a file next to it |
| `retrieval_snapshot.bin.gz` | Saved passages (text and vectors) of the five guides and the 16 answerable tuning questions, for the search check on GitHub |
| `retrieval_floor.json` | The lowest search scores the check accepts. Raised on 2026-12-25 when cancelled guides left the search (recall@5 0.875 → 0.9375, MRR 0.677 → 0.755). Since 2026-12-26 it also holds the scores by sentence |

The format, question types, metrics and process are in [docs/evaluation-plan.md](../../docs/evaluation-plan.md).

## Adding or verifying a question
1. Add a line to `golden_set.jsonl` (copy the example from the plan). New ids continue the sequence (`q007` after `q006`).
2. Open the PDF at the cited page and check that `quote` is there and supports `expected_answer`.
3. Set `verified_on` to today's date. Leave it `null` while it's a draft.
   Set `split` to `tuning`; a new `final` question is a decision, not an edit.
4. Check the file:
   ```bash
   uv run python -m app.cli check-golden-set
   ```
   It lists every problem with its line number, then a summary (verified vs. draft, by type, by author).

## Running an evaluation
The tenant must hold exactly the five guides, chunked with today's settings; the command checks this by file checksum before any paid call. The two cancelled guides should be cancelled in the tenant too (`cancel-document`); the report says whether they were.

```bash
uv run python -m app.cli evaluate --label baseline
```

It asks for that tenant's API key, asks the 20 tuning questions through the same code the API uses, and writes `reports/<date>-<label>.md`. A report is never overwritten. If any question ended in an error, the report is marked INCOMPLETE and the command exits with 1.

`--split final` is the sealed exam: run it once, after the settings are chosen.

## The search check on GitHub
`tests/integration/test_retrieval_floor.py` runs with the integration tests and fails when recall@5 or MRR, by sentence or by page, drops below `retrieval_floor.json`. It cancels the guides the manifest calls cancelled first, with the product's own code, so it also fails if a cancelled guide gets back into the search.

| It fails because | Do this |
|---|---|
| A score fell | Fix the change. If the drop is accepted on purpose, lower the floor in the same pull request and say why |
| The snapshot is stale (chunk settings, model or a tuning question changed) | Ingest the five guides with the new settings, then `uv run python -m scripts.build_retrieval_snapshot --tenant <slug>`, and set the floor to the new scores |
