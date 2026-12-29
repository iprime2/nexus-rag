"""``evaluate`` against real Postgres and Qdrant, with fake models (EV S3).

The unit tests prove the counting. These prove the command: it recognises the
dataset by checksum, refuses a tenant with other documents, and writes a report.
"""

import asyncio
import hashlib
import io
import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from app.cli import main as cli_main
from app.core.config import Settings

pytestmark = pytest.mark.integration

TEXT = "Check the engine oil level before every flight."
OLD_TEXT = "Check the engine oil level once a week."


def write_dataset(folder: Path) -> tuple[Path, Path, Path, Path]:
    guide = folder / "any-name.txt"
    guide.write_text(TEXT, encoding="utf-8")
    manifest = folder / "manifest.csv"
    checksum = hashlib.sha256(guide.read_bytes()).hexdigest()
    old = folder / "old-name.txt"
    old.write_text(OLD_TEXT, encoding="utf-8")
    old_checksum = hashlib.sha256(old.read_bytes()).hexdigest()
    manifest.write_text(
        f"doc_id,status,sha256\nAC 1,active,{checksum}\nAC 0,cancelled,{old_checksum}\n",
        encoding="utf-8",
    )
    questions = [
        {
            "id": "q001",
            "type": "factual",
            "question": TEXT,  # the fake embedder matches equal texts only
            "answerable": True,
            "expected_answer": "Before every flight.",
            "evidence": [{"doc_id": "AC 1", "page": 1, "quote": TEXT}],
            "split": "tuning",
        },
        {
            "id": "q002",
            "type": "unanswerable",
            "question": "Who won the chess final?",
            "answerable": False,
            "split": "tuning",
        },
        {"id": "q003", "type": "unanswerable", "question": "x", "answerable": False}
        | {"split": "final"},
    ]
    golden = folder / "golden.jsonl"
    common = {"written_by": "claude", "verified_on": "2026-12-24"}
    golden.write_text("".join(json.dumps(q | common) + "\n" for q in questions), encoding="utf-8")
    return guide, old, manifest, golden


@pytest.fixture
def cli(
    settings: Settings, vector_settings: Settings, s3: object, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., int]:
    cli_settings = settings.model_copy(
        update={
            "qdrant_collection_prefix": vector_settings.qdrant_collection_prefix,
            "embedding_provider": "fake",
            "llm_provider": "fake",
        }
    )

    def run(*args: str, key: str = "") -> int:
        monkeypatch.setattr(sys, "stdin", io.StringIO(key + "\n"))
        return cli_main(list(args), cli_settings)

    return run


async def test_evaluate_end_to_end(
    cli: Callable[..., int], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    guide, old, manifest, golden = write_dataset(tmp_path)
    reports = tmp_path / "reports"

    async def run(*args: str, key: str = "") -> tuple[int, str, str]:
        code = await asyncio.to_thread(cli, *args, key=key)
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    await run("create-tenant", "--slug", "eval", "--name", "Eval")
    _, out, _ = await run("create-api-key", "--tenant", "eval", "--name", "t")
    key = next(line.split()[-1] for line in out.splitlines() if line.startswith("api key:"))
    evaluate = ["evaluate", "--label", "try", "--pause", "0", "--out", str(reports)]
    evaluate += ["--golden-set", str(golden), "--manifest", str(manifest)]

    def document_id(printed: str) -> str:
        return next(x.split()[-1] for x in printed.splitlines() if x.startswith("document id:"))

    code, _, err = await run(*evaluate, key=key)
    assert code == 1 and "AC 1 is not indexed" in err and "AC 0 is not indexed" in err
    code, _, err = await run(*evaluate, key="wrong")
    assert code == 1 and "invalid" in err
    assert not reports.exists()  # a refused run leaves nothing behind

    _, out, _ = await run("ingest", str(guide), "--tenant", "eval")
    guide_id = document_id(out)
    _, out, _ = await run("ingest", str(old), "--tenant", "eval")
    old_id = document_id(out)
    code, out, _ = await run(*evaluate, key=key)
    assert code == 0
    (report,) = reports.iterdir()
    text = report.read_text(encoding="utf-8")
    assert "| Recall@5 by sentence | 1.00 |" in text and "| MRR by page | 1.00 |" in text
    assert "| Answers that cite a needed page | 1 of 1 (100%) |" in text
    assert "| Unanswerable questions refused | 1 of 1 (100%) |" in text
    assert "q003" not in text  # the final question was not touched
    assert "| cancelled documents in the search | AC 0 |" in text

    code, _, err = await run(*evaluate, key=key)
    assert code == 1 and "exists" in err  # a report is never overwritten
    assert report.read_text(encoding="utf-8") == text

    # CG: a cancelled document stays part of the dataset, and the report says it's out.
    assert (await run("cancel-document", old_id, "--tenant", "eval"))[0] == 0
    evaluate[2] = "without-old"
    assert (await run(*evaluate, key=key))[0] == 0
    (after,) = reports.glob("*-without-old.md")
    assert "| cancelled documents in the search | none |" in after.read_text(encoding="utf-8")

    # A valid guide that is cancelled here would make every score meaningless.
    assert (await run("cancel-document", guide_id, "--tenant", "eval"))[0] == 0
    evaluate[2] = "wrong"
    code, _, err = await run(*evaluate, key=key)
    assert code == 1 and "AC 1 is cancelled in this tenant" in err
    assert (await run("restore-document", guide_id, "--tenant", "eval"))[0] == 0

    other = tmp_path / "other.txt"
    other.write_text("Something else entirely.", encoding="utf-8")
    assert (await run("ingest", str(other), "--tenant", "eval"))[0] == 0
    evaluate[2] = "second"
    code, _, err = await run(*evaluate, key=key)
    assert code == 1 and "'other' is not part of the dataset" in err
