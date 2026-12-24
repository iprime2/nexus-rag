# Evaluation data

| File | What |
|---|---|
| `golden_set.jsonl` | The golden question set, one JSON object per line. 30 questions; all checked by the owner on 2026-12-24 |
| `reports/` | One report per evaluation run (created with the first run) |

The format, question types, metrics and process are in [docs/evaluation-plan.md](../docs/evaluation-plan.md).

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
The tenant must hold exactly the five guides, chunked with today's settings; the command checks this by file checksum before any paid call.

```bash
uv run python -m app.cli evaluate --label baseline
```

It asks for that tenant's API key, asks the 20 tuning questions through the same code the API uses, and writes `reports/<date>-<label>.md`. A report is never overwritten. If any question ended in an error, the report is marked INCOMPLETE and the command exits with 1.

`--split final` is the sealed exam: run it once, after the settings are chosen.
