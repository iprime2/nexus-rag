"""Local v1, rule 10: the README can't quietly drift away from the program.

It checks names and links. Whether a *sentence* is true stays a job for people.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
# In the picture, but not in docker-compose.yml: people and services outside NexusRAG.
OUTSIDE = {"client", "openai", "llm", "langfuse"}


def compose_programs() -> set[str]:
    """Everything in docker-compose.yml that keeps running. One-off jobs have restart "no"."""
    text = (ROOT / "docker-compose.yml").read_text()
    services = text.split("\nservices:\n")[1].split("\nvolumes:\n")[0]
    parts = re.split(r"^  ([a-z][a-z-]*):$", services, flags=re.MULTILINE)
    named = zip(parts[1::2], parts[2::2], strict=True)
    return {name for name, body in named if 'restart: "no"' not in body}


def drawn() -> set[str]:
    """The boxes of the README's picture. ``worker-extract`` is ``worker_extract`` there."""
    picture = (ROOT / "README.md").read_text().split("```mermaid\n")[1].split("```")[0]
    boxes = re.findall(r"^\s*([a-z_]+)[\[(]", picture, flags=re.MULTILINE)
    return {box.replace("_", "-") for box in boxes}


def test_the_picture_shows_exactly_the_running_programs() -> None:
    programs = compose_programs()
    assert {"api", "sweeper", "postgres"} <= programs and "migrate" not in programs
    assert drawn() == programs | OUTSIDE


@pytest.mark.parametrize("page", ["README.md", "docs/development.md"])
def test_links_to_files_work(page: str) -> None:
    text = (ROOT / page).read_text()
    links = [link.split("#")[0] for link in re.findall(r"\]\(([^)\s]+)\)", text)]
    files = [link for link in links if link and not link.startswith(("http", "mailto"))]
    assert files, "found no links: is the pattern wrong?"
    assert [f for f in files if not ((ROOT / page).parent / f).exists()] == []
