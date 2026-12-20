"""Streaming upload intake (H1, lessons L1-L2): limit, hash, real type, temp file."""

import hashlib
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.ingestion.upload import UploadError, clean_filename, receive_upload

BOUNDARY = "----nexus-test-boundary"
CONTENT_TYPE = f"multipart/form-data; boundary={BOUNDARY}"
PDF = b"%PDF-1.7\n" + b"0123456789" * 300  # only the signature matters here
TEXT = b"A plain text manual.\n" * 50


def multipart(*parts: tuple[str, str | None, str | None, bytes]) -> bytes:
    """Build a body from (field name, filename, content type, data) tuples."""
    body = b""
    for name, filename, content_type, data in parts:
        disposition = f'form-data; name="{name}"'
        if filename is not None:
            disposition += f'; filename="{filename}"'
        body += f"--{BOUNDARY}\r\nContent-Disposition: {disposition}\r\n".encode()
        if content_type is not None:
            body += f"Content-Type: {content_type}\r\n".encode()
        body += b"\r\n" + data + b"\r\n"
    return body + f"--{BOUNDARY}--\r\n".encode()


def one_file(
    data: bytes, filename: str = "manual.pdf", content_type: str | None = "application/pdf"
) -> bytes:
    return multipart(("file", filename, content_type, data))


class Stream:
    """Feeds a body in fixed-size pieces and records how much was actually read."""

    def __init__(self, body: bytes, piece: int = 65_536) -> None:
        self.body, self.piece, self.bytes_read = body, piece, 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for start in range(0, len(self.body), self.piece):
            piece = self.body[start : start + self.piece]
            self.bytes_read += len(piece)
            yield piece


def leftovers(folder: Path) -> list[Path]:
    return list(folder.iterdir())


async def receive(body: bytes, tmp_path: Path, *, piece: int = 65_536, limit: int = 10_000) -> None:
    async with receive_upload(
        Stream(body, piece), CONTENT_TYPE, max_file_bytes=limit, tmp_dir=tmp_path
    ):
        pass


async def test_receives_the_file_with_size_hash_and_detected_type(tmp_path: Path) -> None:
    async with receive_upload(
        Stream(one_file(PDF)), CONTENT_TYPE, max_file_bytes=10_000, tmp_dir=tmp_path
    ) as upload:
        assert upload.path.read_bytes() == PDF
        assert upload.size_bytes == len(PDF)
        assert upload.checksum_sha256 == hashlib.sha256(PDF).digest()
        assert upload.mime_type == "application/pdf"
        assert upload.filename == "manual.pdf"
        assert upload.claimed_type == "application/pdf"


async def test_one_byte_pieces_give_the_same_result(tmp_path: Path) -> None:
    # Piece boundaries fall anywhere, even inside "%PDF-" and the multipart boundary.
    async with receive_upload(
        Stream(one_file(PDF), piece=1), CONTENT_TYPE, max_file_bytes=10_000, tmp_dir=tmp_path
    ) as upload:
        assert upload.mime_type == "application/pdf"
        assert upload.checksum_sha256 == hashlib.sha256(PDF).digest()


async def test_a_file_of_exactly_the_limit_is_accepted(tmp_path: Path) -> None:
    data = b"x" * 5_000
    async with receive_upload(
        Stream(one_file(data, "notes.txt", "text/plain")),
        CONTENT_TYPE,
        max_file_bytes=len(data),
        tmp_dir=tmp_path,
    ) as upload:
        assert upload.size_bytes == len(data)


async def test_one_byte_over_the_limit_is_rejected(tmp_path: Path) -> None:
    data = b"x" * 5_001
    with pytest.raises(UploadError) as caught:
        await receive(one_file(data, "notes.txt", "text/plain"), tmp_path, limit=5_000)
    assert caught.value.code == "FILE_TOO_LARGE"


async def test_reading_stops_soon_after_the_limit(tmp_path: Path) -> None:
    stream = Stream(one_file(b"x" * 1_000_000, "big.txt", "text/plain"), piece=1_000)
    with pytest.raises(UploadError):
        async with receive_upload(stream, CONTENT_TYPE, max_file_bytes=5_000, tmp_dir=tmp_path):
            pass
    assert stream.bytes_read < 10_000  # not the whole megabyte


async def test_binary_content_is_rejected_before_the_whole_body_is_read(tmp_path: Path) -> None:
    stream = Stream(one_file(b"MZ\x90\x00" + b"\x00" * 1_000_000, "report.pdf"), piece=1_000)
    with pytest.raises(UploadError) as caught:
        async with receive_upload(stream, CONTENT_TYPE, max_file_bytes=2_000_000, tmp_dir=tmp_path):
            pass
    assert caught.value.code == "UNSUPPORTED_TYPE"
    assert stream.bytes_read < 20_000


async def test_small_binary_file_is_rejected_at_the_end_of_the_part(tmp_path: Path) -> None:
    with pytest.raises(UploadError) as caught:
        await receive(one_file(b"\x89PNG\r\n\x1a\n\x00\x00", "logo.pdf"), tmp_path)
    assert caught.value.code == "UNSUPPORTED_TYPE"


async def test_the_bytes_decide_the_type_not_the_name(tmp_path: Path) -> None:
    async with receive_upload(
        Stream(one_file(PDF, "notes.txt", "text/plain")),
        CONTENT_TYPE,
        max_file_bytes=10_000,
        tmp_dir=tmp_path,
    ) as upload:
        assert upload.mime_type == "application/pdf"
        assert upload.claimed_type == "text/plain"


async def test_text_is_detected(tmp_path: Path) -> None:
    async with receive_upload(
        Stream(one_file(TEXT, "manual.txt", None)),
        CONTENT_TYPE,
        max_file_bytes=10_000,
        tmp_dir=tmp_path,
    ) as upload:
        assert upload.mime_type == "text/plain"
        assert upload.claimed_type == ""


async def test_an_empty_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(UploadError) as caught:
        await receive(one_file(b"", "empty.txt", "text/plain"), tmp_path)
    assert caught.value.code == "EMPTY_FILE"


async def test_other_form_fields_are_ignored(tmp_path: Path) -> None:
    body = multipart(("title", None, None, b"ignored"), ("file", "a.txt", "text/plain", TEXT))
    async with receive_upload(
        Stream(body), CONTENT_TYPE, max_file_bytes=10_000, tmp_dir=tmp_path
    ) as upload:
        assert upload.path.read_bytes() == TEXT


@pytest.mark.parametrize(
    "body",
    [
        multipart(("title", None, None, b"no file here")),
        multipart(("file", "a.txt", "text/plain", TEXT), ("file", "b.txt", "text/plain", TEXT)),
        multipart(("attachment", "a.txt", "text/plain", TEXT)),
        one_file(TEXT, "a.txt", "text/plain")[:-30],  # cut off before the closing boundary
        b"not multipart at all",
    ],
    ids=["no-file", "two-files", "wrong-field-name", "truncated", "garbage"],
)
async def test_malformed_requests_are_rejected(body: bytes, tmp_path: Path) -> None:
    with pytest.raises(UploadError) as caught:
        await receive(body, tmp_path)
    assert caught.value.code == "MALFORMED_UPLOAD"


@pytest.mark.parametrize(
    "content_type",
    [None, "application/json", "multipart/form-data"],
    ids=["none", "json", "no-boundary"],
)
async def test_the_request_must_be_multipart_with_a_boundary(
    content_type: str | None, tmp_path: Path
) -> None:
    with pytest.raises(UploadError) as caught:
        async with receive_upload(
            Stream(one_file(TEXT)), content_type, max_file_bytes=10_000, tmp_dir=tmp_path
        ):
            pass
    assert caught.value.code == "MALFORMED_UPLOAD"


async def test_the_temp_file_is_deleted_after_use(tmp_path: Path) -> None:
    async with receive_upload(
        Stream(one_file(PDF)), CONTENT_TYPE, max_file_bytes=10_000, tmp_dir=tmp_path
    ) as upload:
        assert upload.path.exists()
    assert leftovers(tmp_path) == []


async def test_the_temp_file_is_deleted_after_a_rejection(tmp_path: Path) -> None:
    with pytest.raises(UploadError):
        await receive(one_file(b"x" * 20_000, "big.txt", "text/plain"), tmp_path)
    assert leftovers(tmp_path) == []


async def test_the_temp_file_is_deleted_when_the_caller_fails(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        async with receive_upload(
            Stream(one_file(PDF)), CONTENT_TYPE, max_file_bytes=10_000, tmp_dir=tmp_path
        ):
            raise RuntimeError("extraction failed")
    assert leftovers(tmp_path) == []


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("manual.pdf", "manual.pdf"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\me\\report.pdf", "report.pdf"),
        ("bad\x00name\n.txt", "badname.txt"),
        ("   ", "upload"),
        ("a" * 300 + ".pdf", "a" * 255),
    ],
)
def test_filenames_are_cleaned(raw: str, clean: str) -> None:
    assert clean_filename(raw) == clean
