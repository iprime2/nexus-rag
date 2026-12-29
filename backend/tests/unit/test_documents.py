"""Local v1, rule 10: the README can't quietly drift away from the program.

It checks names and links. Whether a *sentence* is true stays a job for people.
"""

import re
from pathlib import Path

import pytest

from app.cli import build_parser

ROOT = Path(__file__).parents[3]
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


PAGES = [
    "README.md",
    "docs/development.md",
    "docs/test-summary.md",
    "docs/handover.md",
    "docs/demo-script.md",
    "docs/demo-saved-run.md",
]


@pytest.mark.parametrize("page", PAGES)
def test_links_to_files_work(page: str) -> None:
    text = (ROOT / page).read_text()
    links = [link.split("#")[0] for link in re.findall(r"\]\(([^)\s]+)\)", text)]
    files = [link for link in links if link and not link.startswith(("http", "mailto"))]
    assert files, "found no links: is the pattern wrong?"
    assert [f for f in files if not ((ROOT / page).parent / f).exists()] == []


def headings(page: Path) -> set[str]:
    """The names GitHub gives to a page's headings: lower case, no punctuation, hyphens."""
    found = re.findall(r"^#+ (.+)$", page.read_text(), re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in found}


@pytest.mark.parametrize("page", PAGES)
def test_links_to_headings_work(page: str) -> None:
    here = ROOT / page
    links = re.findall(r"\]\(([^)\s#]*)#([^)\s]+)\)", here.read_text())
    local = [(file, name) for file, name in links if not file.startswith("http")]
    missing = [
        name for file, name in local if name not in headings(here.parent / file if file else here)
    ]
    assert missing == []


def test_every_test_named_in_the_summary_exists() -> None:
    named = set(re.findall(r"`(test_\w+)`", (ROOT / "docs/test-summary.md").read_text()))
    code = "\n".join(path.read_text() for path in (ROOT / "backend/tests").rglob("test_*.py"))
    assert len(named) > 20, "found almost no names: is the pattern wrong?"
    assert named - set(re.findall(r"def (test_\w+)\(", code)) == set()


# Written before the code. Each tells its reader, at the top, what exists today.
DESIGNS = [
    "api-specification",
    "architecture",
    "database-design",
    "evaluation-plan",
    "ingestion-workflow",
    "requirements",
    "retrieval-workflow",
    "system-design",
    "testing-strategy",
]


@pytest.mark.parametrize("page", DESIGNS)
def test_older_designs_say_what_is_built(page: str) -> None:
    top = (ROOT / "docs" / f"{page}.md").read_text()[:2500]
    assert "> **Built or planned?" in top
    assert "> **Built:**" in top and "> **Planned:**" in top


@pytest.mark.parametrize("page", ["README.md", "docs/handover.md", "docs/demo-script.md"])
def test_every_command_on_the_page_exists(page: str) -> None:
    used = set(re.findall(r"app\.cli ([a-z][a-z-]+)", (ROOT / page).read_text()))
    help_text = build_parser().format_help()
    assert "create-tenant" in used, "found no commands: is the pattern wrong?"
    assert {command for command in used if f" {command} " not in help_text} == set()
