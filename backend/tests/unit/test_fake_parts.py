"""Local v1, rules 1 and 2: a program with fake parts doesn't hide it."""

from typing import Any

import pytest
from structlog.testing import capture_logs

from app.core.config import Settings
from app.core.logging import warn_about_fake_parts
from app.main import create_app

REAL: dict[str, Any] = {
    "embedding_provider": "openai",
    "llm_provider": "gemini",
    "llm_model": "gemini-3.5-flash-lite",
}


@pytest.mark.parametrize(
    ("changes", "fake"),
    [
        ({}, ()),
        ({"embedding_provider": "fake"}, ("fake_embeddings",)),
        ({"llm_provider": "fake"}, ("fake_llm",)),
        (
            {"embedding_provider": "fake", "llm_provider": "fake"},
            ("fake_embeddings", "fake_llm"),
        ),
    ],
)
def test_the_settings_know_the_fake_parts(changes: dict[str, Any], fake: tuple[str, ...]) -> None:
    assert Settings(_env_file=None, **{**REAL, **changes}).fake_parts == fake


def test_one_warning_when_something_is_fake() -> None:
    with capture_logs() as logs:
        warn_about_fake_parts(("fake_embeddings", "fake_llm"))
    (entry,) = logs
    assert entry["event"] == "config.fake_parts" and entry["log_level"] == "warning"
    assert entry["parts"] == ["fake_embeddings", "fake_llm"]


def test_no_warning_when_everything_is_real() -> None:
    with capture_logs() as logs:
        warn_about_fake_parts(())
    assert logs == []


@pytest.mark.parametrize(("provider", "warnings"), [("fake", 1), ("openai", 0)])
def test_the_api_warns_at_the_start(
    capsys: pytest.CaptureFixture[str], provider: str, warnings: int
) -> None:
    create_app(Settings(_env_file=None, **{**REAL, "embedding_provider": provider}))
    captured = capsys.readouterr()
    assert (captured.out + captured.err).count("config.fake_parts") == warnings
