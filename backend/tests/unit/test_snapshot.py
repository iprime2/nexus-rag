"""The saved vectors behind the search check on GitHub (EV S5)."""

import json
import math
from pathlib import Path

import pytest

from app.core.config import Settings
from app.evaluation.golden_set import GoldenQuestion
from app.evaluation.snapshot import (
    Snapshot,
    SnapshotChunk,
    SnapshotError,
    below_floor,
    load_snapshot,
    save_snapshot,
    stale_reasons,
)
from app.ingestion.ingest import pipeline_version

SNAPSHOT = Path("eval/retrieval_snapshot.bin.gz")


def small(**overrides: object) -> Snapshot:
    fields: dict[str, object] = {
        "pipeline_version": "w2/x/500-50",
        "embedding_model": "m",
        "dimensions": 3,
        "chunks": (
            SnapshotChunk("AC 1", 0, 4, 6, "Check the oil\nlevel § 43.9"),
            SnapshotChunk("AC 2", 7, 9, 9, "Sign the log."),
        ),
        "chunk_vectors": ([0.6, 0.8, 0.0], [0.0, -1.0, 0.01]),
        "questions": {"q001": "How often?"},
        "question_vectors": {"q001": [0.5, 0.5, 0.1]},
    }
    return Snapshot(**(fields | overrides))  # type: ignore[arg-type]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True)) / (math.hypot(*a) * math.hypot(*b))


def test_saving_and_loading_keeps_the_facts_and_the_directions(tmp_path: Path) -> None:
    path = tmp_path / "s.bin.gz"
    save_snapshot(small(), path)

    loaded = load_snapshot(path)

    assert loaded.chunks == small().chunks
    assert loaded.questions == small().questions
    # Lengths change (whole numbers up to 127); cosine search only looks at direction.
    for before, after in zip(small().chunk_vectors, loaded.chunk_vectors, strict=True):
        assert cosine(before, after) > 0.9999
    question = loaded.question_vectors["q001"]
    assert cosine(small().question_vectors["q001"], question) > 0.9999


def test_the_same_snapshot_always_gives_the_same_file(tmp_path: Path) -> None:
    save_snapshot(small(), tmp_path / "a")
    save_snapshot(small(), tmp_path / "b")

    # No timestamp inside: rebuilding without a change must not look like a change.
    assert (tmp_path / "a").read_bytes() == (tmp_path / "b").read_bytes()


def test_a_cut_off_file_is_an_error(tmp_path: Path) -> None:
    import gzip

    path = tmp_path / "s"
    save_snapshot(small(), path)
    path.write_bytes(gzip.compress(gzip.decompress(path.read_bytes())[:-1]))

    with pytest.raises(SnapshotError, match="size"):
        load_snapshot(path)


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"pipeline_version": "w2/x/300-50"}, "chunked"),
        ({"embedding_model": "other"}, "embedding model"),
        ({"dimensions": 4}, "dimensions"),
        ({"questions": {}, "question_vectors": {}}, "q001"),
        ({"questions": {"q001": "Old wording?"}}, "q001"),
    ],
)
def test_a_snapshot_from_other_settings_or_questions_is_stale(
    overrides: dict[str, object], reason: str
) -> None:
    def reasons(snapshot: Snapshot) -> list[str]:
        return stale_reasons(
            snapshot,
            pipeline_version="w2/x/500-50",
            embedding_model="m",
            dimensions=3,
            questions={"q001": "How often?"},
        )

    assert reasons(small()) == []
    (found,) = reasons(small(**overrides))
    assert reason in found


def test_any_drop_is_below_the_floor_and_a_rounding_error_is_not() -> None:
    floor = {"recall_at_5": 0.875, "mrr": 2 / 3}

    assert below_floor(floor, {"recall_at_5": 0.875, "mrr": 2 / 3 - 1e-12}) == []
    assert below_floor(floor, {"recall_at_5": 1.0, "mrr": 0.7}) == []
    (problem,) = below_floor(floor, {"recall_at_5": 0.875, "mrr": 0.66})
    assert "mrr" in problem and "0.6600" in problem


def test_a_drop_by_sentence_alone_is_reported() -> None:
    # SR test 11: the page scores can't hide it.
    floor = {"sentence_recall_at_5": 0.8125, "page_recall_at_5": 0.9375}

    fell = below_floor(floor, {"sentence_recall_at_5": 0.75, "page_recall_at_5": 0.9375})

    assert len(fell) == 1 and "sentence_recall_at_5 fell" in fell[0]


def test_the_committed_snapshot_matches_todays_settings_and_questions() -> None:
    # Fails when the default chunk size, model or a tuning question changes: the
    # check would otherwise keep passing on data the product no longer produces.
    settings = Settings(_env_file=None)
    lines = Path("eval/golden_set.jsonl").read_text(encoding="utf-8").splitlines()
    golden = [GoldenQuestion.model_validate(json.loads(line)) for line in lines]

    assert (
        stale_reasons(
            load_snapshot(SNAPSHOT),
            pipeline_version=pipeline_version(settings),
            embedding_model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
            questions={q.id: q.question for q in golden if q.split == "tuning" and q.answerable},
        )
        == []
    ), "rebuild it: uv run python -m scripts.build_retrieval_snapshot --tenant <slug>"
