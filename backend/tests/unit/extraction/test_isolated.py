"""Parsing in a child process we can kill (H1, lesson L5, decision U6).

The targets below run in the child, so they are top-level functions (a child
process can only run what it can import by name).
"""

import asyncio
import os
import time
from pathlib import Path

import pytest

from app.ingestion.extraction import ExtractedDocument, ExtractionError, PageText
from app.ingestion.extraction.isolated import ExtractionLimits, IsolatedExtractor
from tests.unit.extraction.pdf_builder import build_pdf

LIMITS = ExtractionLimits(timeout_seconds=5, memory_bytes=512 * 1024 * 1024)
LINE = "Check the hydraulic pressure before every flight and log the reading."


def hang(path: Path, mime_type: str) -> ExtractedDocument:
    path.with_suffix(".pid").write_text(str(os.getpid()))
    while True:  # an endless parse: no await, nothing to cancel cooperatively
        pass


def allocate(path: Path, mime_type: str) -> ExtractedDocument:
    blocks = [bytearray(64 * 1024 * 1024) for _ in range(64)]  # 4 GiB, a memory bomb
    return ExtractedDocument(pages=[PageText(1, str(len(blocks)))])


def explode(path: Path, mime_type: str) -> ExtractedDocument:
    raise KeyError("/Kids")  # an exception type the PDF code doesn't expect


def die(path: Path, mime_type: str) -> ExtractedDocument:
    os._exit(3)  # the child vanishes without an answer, like a crash or an OOM kill


def slow(path: Path, mime_type: str) -> ExtractedDocument:
    time.sleep(0.5)
    return ExtractedDocument(pages=[PageText(1, "done")])


def pid_is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def write_bytes(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


async def test_a_real_pdf_is_extracted(tmp_path: Path) -> None:
    pdf = build_pdf(tmp_path / "manual.pdf", [[LINE], [LINE]])
    document = await IsolatedExtractor(LIMITS).extract(pdf, "application/pdf")
    assert document.page_count == 2
    assert "hydraulic pressure" in document.pages[0].text


async def test_a_known_extraction_error_keeps_its_code(tmp_path: Path) -> None:
    # Starts with the PDF signature but is not a PDF: the magic-byte check passes it,
    # the strict parser doesn't (lesson L2, Q4).
    fake = write_bytes(tmp_path / "fake.pdf", b"%PDF-1.7\n<html><script>alert(1)</script></html>")
    with pytest.raises(ExtractionError) as caught:
        await IsolatedExtractor(LIMITS).extract(fake, "application/pdf")
    assert caught.value.code == "CORRUPT_DOCUMENT"


async def test_a_hanging_parse_is_killed_at_the_timeout(tmp_path: Path) -> None:
    limits = ExtractionLimits(timeout_seconds=1, memory_bytes=LIMITS.memory_bytes)
    extractor = IsolatedExtractor(limits, target=hang)
    started = time.monotonic()
    with pytest.raises(ExtractionError) as caught:
        await extractor.extract(tmp_path / "doc.pdf", "application/pdf")
    assert caught.value.code == "EXTRACTION_TIMEOUT"
    assert time.monotonic() - started < 4
    pid = int((tmp_path / "doc.pid").read_text())
    assert not pid_is_running(pid)


async def test_a_memory_bomb_fails_in_the_child_only(tmp_path: Path) -> None:
    limits = ExtractionLimits(timeout_seconds=10, memory_bytes=1024 * 1024 * 1024)
    with pytest.raises(ExtractionError) as caught:
        await IsolatedExtractor(limits, target=allocate).extract(tmp_path / "x", "application/pdf")
    assert caught.value.code == "DOCUMENT_TOO_COMPLEX"


async def test_an_unexpected_exception_becomes_a_generic_failure(tmp_path: Path) -> None:
    with pytest.raises(ExtractionError) as caught:
        await IsolatedExtractor(LIMITS, target=explode).extract(tmp_path / "x", "application/pdf")
    assert caught.value.code == "EXTRACTION_FAILED"


async def test_a_child_that_dies_without_an_answer_is_a_failure(tmp_path: Path) -> None:
    with pytest.raises(ExtractionError) as caught:
        await IsolatedExtractor(LIMITS, target=die).extract(tmp_path / "x", "application/pdf")
    assert caught.value.code == "EXTRACTION_FAILED"


async def test_cancelling_the_caller_kills_the_child(tmp_path: Path) -> None:
    # The upload deadline or a client disconnect cancels the request task.
    task = asyncio.create_task(
        IsolatedExtractor(LIMITS, target=hang).extract(tmp_path / "doc.pdf", "application/pdf")
    )
    pid_file = tmp_path / "doc.pid"
    for _ in range(100):
        if pid_file.exists():
            break
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not pid_is_running(int(pid_file.read_text()))


async def test_at_most_max_concurrent_children_run_at_once(tmp_path: Path) -> None:
    extractor = IsolatedExtractor(LIMITS, max_concurrent=1, target=slow)
    started = time.monotonic()
    await asyncio.gather(
        extractor.extract(tmp_path / "a", "text/plain"),
        extractor.extract(tmp_path / "b", "text/plain"),
    )
    assert time.monotonic() - started >= 1.0  # 2 x 0.5 s, one after the other
