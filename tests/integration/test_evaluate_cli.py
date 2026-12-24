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


def write_dataset(folder: Path) -> tuple[Path, Path, Path]:
    guide = folder / "any-name.txt"
    guide.write_text(TEXT, encoding="utf-8")
    manifest = folder / "manifest.csv"
    checksum = hashlib.sha256(guide.read_bytes()).hexdigest()
    manifest.write_text(f"doc_id,status,sha256\nAC 1,active,{checksum}\n", encoding="utf-8")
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
    return guide, manifest, golden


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
    guide, manifest, golden = write_dataset(tmp_path)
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

    code, _, err = await run(*evaluate, key=key)
    assert code == 1 and "AC 1 is not indexed" in err
    code, _, err = await run(*evaluate, key="wrong")
    assert code == 1 and "invalid" in err
    assert not reports.exists()  # a refused run leaves nothing behind

    assert (await run("ingest", str(guide), "--tenant", "eval"))[0] == 0
    code, out, _ = await run(*evaluate, key=key)
    assert code == 0
    (report,) = reports.iterdir()
    text = report.read_text(encoding="utf-8")
    assert "| Recall@5 | 1.00 |" in text and "| MRR | 1.00 |" in text
    assert "| Answers that cite a needed page | 1 of 1 (100%) |" in text
    assert "| Unanswerable questions refused | 1 of 1 (100%) |" in text
    assert "q003" not in text  # the final question was not touched

    code, _, err = await run(*evaluate, key=key)
    assert code == 1 and "exists" in err  # a report is never overwritten
    assert report.read_text(encoding="utf-8") == text

    other = tmp_path / "other.txt"
    other.write_text("Something else entirely.", encoding="utf-8")
    assert (await run("ingest", str(other), "--tenant", "eval"))[0] == 0
    evaluate[2] = "second"
    code, _, err = await run(*evaluate, key=key)
    assert code == 1 and "'other' is not part of the dataset" in err
