"""Run extraction in a child process that can be killed (H1, lesson L5, decision U6).

A PDF parser reads every byte of a stranger's file, and crafted files can make
it loop for ever or allocate gigabytes. In a thread that would be fatal:
``asyncio.wait_for`` around ``asyncio.to_thread`` only stops the *waiting*,
because Python can't kill a thread, and a memory bomb takes the whole API
process (every tenant's requests) down with it.

A child process can be killed, and the OS caps its memory (``RLIMIT_AS``):

* timeout → the child is killed → ``EXTRACTION_TIMEOUT``
* too much memory → ``MemoryError`` inside the child only → ``DOCUMENT_TOO_COMPLEX``
* an exception type nobody expected → ``EXTRACTION_FAILED`` (logged)
* the child dies without answering (crash, OOM kill) → ``EXTRACTION_FAILED``
* the caller is cancelled (upload deadline, client gone) → the child is killed

Start method: ``forkserver`` where available. Forking a multi-threaded server
process directly (``fork``) can copy a lock held by another thread and
deadlock the child; the fork server is a small single-threaded process that
forks clean children, with the extraction modules already imported.
"""

import asyncio
import multiprocessing
import resource
from collections.abc import Callable
from dataclasses import dataclass
from multiprocessing.connection import Connection
from multiprocessing.context import BaseContext
from pathlib import Path
from typing import Any

import structlog

from app.ingestion.extraction.models import ExtractedDocument, ExtractionError
from app.ingestion.extraction.pipeline import extract_document

logger = structlog.get_logger(__name__)

Target = Callable[[Path, str], ExtractedDocument]

_PRELOAD = ["app.ingestion.extraction.pipeline"]
_TIMED_OUT = "timed_out"
_NO_ANSWER = "no_answer"


@dataclass(frozen=True, slots=True)
class ExtractionLimits:
    timeout_seconds: float
    memory_bytes: int


def _context() -> BaseContext:
    if "forkserver" in multiprocessing.get_all_start_methods():
        context = multiprocessing.get_context("forkserver")
        context.set_forkserver_preload(_PRELOAD)  # only used when the server starts
        return context
    return multiprocessing.get_context("spawn")  # pragma: no cover - not on Linux


def _run_in_child(
    sender: Connection, target: Target, path: str, mime_type: str, memory_bytes: int
) -> None:
    """Child process entry point: cap memory, extract, send one message back."""
    message: tuple[Any, ...]
    try:
        resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))
        try:
            message = ("ok", target(Path(path), mime_type))
        except ExtractionError as error:
            message = ("error", error.code, error.message)
        except MemoryError:
            message = (
                "error",
                "DOCUMENT_TOO_COMPLEX",
                "Reading the document needs more memory than allowed.",
            )
        except Exception as error:  # any parser bug becomes a clean failure
            message = ("error", "EXTRACTION_FAILED", f"Unreadable ({type(error).__name__}).")
        sender.send(message)
    finally:
        sender.close()


def _receive(receiver: Connection, timeout: float) -> Any:
    """Wait (in a worker thread) for the child's single message.

    This function owns ``receiver`` and closes it, so a caller that was
    cancelled never closes the pipe under a thread still reading it.
    """
    try:
        if not receiver.poll(timeout):
            return _TIMED_OUT
        return receiver.recv()
    except EOFError:  # the child exited without sending anything
        return _NO_ANSWER
    finally:
        receiver.close()


class IsolatedExtractor:
    """Extracts documents in child processes, at most ``max_concurrent`` at a time.

    Create one per API process (each child may use up to ``memory_bytes``, so
    the worst case is ``max_concurrent x memory_bytes``). Extra calls wait.
    """

    def __init__(
        self,
        limits: ExtractionLimits,
        *,
        max_concurrent: int = 2,
        target: Target = extract_document,
    ) -> None:
        self._limits = limits
        self._target = target
        self._slots = asyncio.Semaphore(max_concurrent)

    async def extract(self, path: Path, mime_type: str) -> ExtractedDocument:
        async with self._slots:
            context = _context()
            receiver, sender = context.Pipe(duplex=False)
            process = context.Process(  # type: ignore[attr-defined]
                target=_run_in_child,
                args=(sender, self._target, str(path), mime_type, self._limits.memory_bytes),
                daemon=True,
            )
            process.start()
            sender.close()  # the child holds the only write end now: its exit means EOF
            try:
                message = await asyncio.to_thread(_receive, receiver, self._limits.timeout_seconds)
            finally:
                # On success the child is exiting anyway; on a timeout or a
                # cancelled caller it may still be running. Kill, then reap it.
                process.kill()
                await asyncio.to_thread(process.join)
        return self._unpack(message, process.exitcode)

    def _unpack(self, message: Any, exitcode: int | None) -> ExtractedDocument:
        if message == _TIMED_OUT:
            logger.warning("extraction.timeout", timeout_s=self._limits.timeout_seconds)
            raise ExtractionError(
                "EXTRACTION_TIMEOUT",
                f"Reading the document took longer than {self._limits.timeout_seconds:g} s.",
            )
        if message == _NO_ANSWER:
            logger.warning("extraction.child_died", exitcode=exitcode)
            raise ExtractionError("EXTRACTION_FAILED", "The document could not be read.")
        if message[0] == "ok":
            document: ExtractedDocument = message[1]
            return document
        _, code, text = message
        if code == "EXTRACTION_FAILED":
            logger.warning("extraction.unexpected_error", detail=text)
        raise ExtractionError(code, text)
