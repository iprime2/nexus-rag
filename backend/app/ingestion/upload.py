"""Receive one uploaded file as a stream (H1, lessons L1-L2, decision U1).

The request body is read piece by piece (``request.stream()``) and fed to
python-multipart's streaming parser. While the file's bytes go past, we:

* count them, and stop at the first byte over the limit (``FILE_TOO_LARGE``),
* hash them (SHA-256, for dedupe without reading the file again),
* sniff the first 8 KiB for the real type, and stop early if it is not one we
  support (``UNSUPPORTED_TYPE``),
* write them to a temp file, because the extractor reads a path.

Memory stays at about one piece per request, whatever the file size.

The parser's callbacks are synchronous, so they do the work directly: a write
of one piece (at most ~64 KiB) lands in the OS page cache in microseconds,
less than a hop to a worker thread would cost. An exception raised in a
callback propagates out of ``parser.write``, which is how a limit stops the read.

TypeScript equivalent: busboy (under Multer) with ``limits.fileSize``.
"""

import hashlib
import os
import tempfile
from collections.abc import AsyncIterable, AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from python_multipart import MultipartParser
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import parse_options_header

from app.ingestion.extraction.sniff import SNIFF_BYTES, sniff_mime_type

FILE_FIELD = "file"
# Room for the multipart envelope and small form fields on top of the file.
FORM_OVERHEAD_BYTES = 64 * 1024
MAX_FILENAME_LENGTH = 255


class UploadError(Exception):
    """The request can't be accepted. ``code`` is stable and shown to the client."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ReceivedUpload:
    path: Path  # temp file; deleted when the ``receive_upload`` block ends
    filename: str  # cleaned, for display only; never used as a storage path
    claimed_type: str  # the part's Content-Type header, logged next to the real one
    mime_type: str  # detected from the bytes (decision U2)
    size_bytes: int
    checksum_sha256: bytes


def clean_filename(raw: str) -> str:
    """Keep only the last path segment, without control characters, at most 255 chars."""
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(character for character in name if character.isprintable()).strip()
    return name[:MAX_FILENAME_LENGTH] or "upload"


def _boundary(content_type: str | None) -> bytes:
    media_type, options = parse_options_header(content_type)
    boundary = options.get(b"boundary")
    if media_type != b"multipart/form-data" or not boundary:
        raise UploadError("MALFORMED_UPLOAD", "Send the file as multipart/form-data.")
    return boundary


class _FileReader:
    """Parser callbacks: collect part headers, stream the ``file`` part to disk."""

    def __init__(self, sink: BinaryIO, max_file_bytes: int) -> None:
        self._sink = sink
        self._max_file_bytes = max_file_bytes
        self._hash = hashlib.sha256()
        self._head = b""
        self._headers: dict[bytes, bytes] = {}
        self._field = b""
        self._value = b""
        self._in_file = False
        self.found_file = False
        self.ended = False
        self.size = 0
        self.filename = ""
        self.claimed_type = ""
        self.mime_type: str | None = None

    def callbacks(self) -> dict[str, object]:
        return {
            "on_part_begin": self._part_begin,
            "on_header_field": self._header_field,
            "on_header_value": self._header_value,
            "on_header_end": self._header_end,
            "on_headers_finished": self._headers_finished,
            "on_part_data": self._part_data,
            "on_part_end": self._part_end,
            "on_end": self._end,
        }

    @property
    def checksum(self) -> bytes:
        return self._hash.digest()

    def _part_begin(self) -> None:
        self._headers = {}

    def _header_field(self, data: bytes, start: int, end: int) -> None:
        self._field += data[start:end]

    def _header_value(self, data: bytes, start: int, end: int) -> None:
        self._value += data[start:end]

    def _header_end(self) -> None:
        self._headers[self._field.lower()] = self._value
        self._field = self._value = b""

    def _headers_finished(self) -> None:
        _, options = parse_options_header(self._headers.get(b"content-disposition"))
        if b"filename" not in options:
            return  # an ordinary form field: its bytes are skipped
        if options.get(b"name") != FILE_FIELD.encode() or self.found_file:
            raise UploadError(
                "MALFORMED_UPLOAD", f"Send exactly one file, in a field named {FILE_FIELD!r}."
            )
        self.found_file = self._in_file = True
        # Browsers send UTF-8 bytes; python-multipart hands them over unchanged.
        self.filename = clean_filename(options[b"filename"].decode("utf-8", errors="replace"))
        self.claimed_type = self._headers.get(b"content-type", b"").decode("latin-1").strip()

    def _part_data(self, data: bytes, start: int, end: int) -> None:
        if not self._in_file:
            return
        piece = data[start:end]
        self.size += len(piece)
        if self.size > self._max_file_bytes:  # ">" so a file of exactly the limit passes
            raise UploadError(
                "FILE_TOO_LARGE", f"The file is larger than {self._max_file_bytes} bytes."
            )
        self._hash.update(piece)
        self._sink.write(piece)
        if self.mime_type is None and len(self._head) < SNIFF_BYTES:
            # Buffer before deciding: a piece can be 1 byte long (lesson L2).
            self._head += piece[: SNIFF_BYTES - len(self._head)]
            if len(self._head) == SNIFF_BYTES:
                self._sniff()

    def _part_end(self) -> None:
        if self._in_file:
            self._in_file = False
            if self.size == 0:
                raise UploadError("EMPTY_FILE", "The file is empty.")
            if self.mime_type is None:
                self._sniff()  # a file smaller than the sniff window

    def _end(self) -> None:
        self.ended = True

    def _sniff(self) -> None:
        self.mime_type = sniff_mime_type(self._head)
        if self.mime_type is None:
            raise UploadError("UNSUPPORTED_TYPE", "Only PDF and plain-text files are supported.")


@asynccontextmanager
async def receive_upload(
    stream: AsyncIterable[bytes],
    content_type: str | None,
    *,
    max_file_bytes: int,
    tmp_dir: Path | None = None,
) -> AsyncIterator[ReceivedUpload]:
    """Stream the request body into a temp file and yield what was received.

    Raises ``UploadError`` for a request we can't accept. The temp file is
    deleted when the ``async with`` block ends, whatever happened.
    """
    boundary = _boundary(content_type)
    max_body_bytes = max_file_bytes + FORM_OVERHEAD_BYTES
    descriptor, name = tempfile.mkstemp(prefix="nexus-upload-", dir=tmp_dir)
    path = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as sink:
            reader = _FileReader(sink, max_file_bytes)
            try:
                parser = MultipartParser(boundary, reader.callbacks())  # type: ignore[arg-type]
                body_bytes = 0
                async for piece in stream:
                    body_bytes += len(piece)
                    if body_bytes > max_body_bytes:
                        raise UploadError(
                            "FILE_TOO_LARGE", f"The request is larger than {max_body_bytes} bytes."
                        )
                    parser.write(piece)
                parser.finalize()
            except FormParserError as error:
                raise UploadError("MALFORMED_UPLOAD", "The multipart body is malformed.") from error
        if not reader.found_file:
            raise UploadError("MALFORMED_UPLOAD", f"No file found in the field {FILE_FIELD!r}.")
        # python-multipart's finalize() doesn't check that the body ended properly.
        if not reader.ended:
            raise UploadError("MALFORMED_UPLOAD", "The multipart body ended early.")
        if reader.mime_type is None:  # can't happen: set when the file part ended
            raise UploadError("MALFORMED_UPLOAD", "The file part never ended.")
        yield ReceivedUpload(
            path=path,
            filename=reader.filename,
            claimed_type=reader.claimed_type,
            mime_type=reader.mime_type,
            size_bytes=reader.size,
            checksum_sha256=reader.checksum,
        )
    finally:
        # Deleting one local file takes microseconds; it must also run while
        # the task is being cancelled (upload deadline), where awaiting is fragile.
        with suppress(FileNotFoundError):
            path.unlink()  # noqa: ASYNC240
