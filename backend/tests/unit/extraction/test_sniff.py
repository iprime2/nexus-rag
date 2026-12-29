"""The real file type comes from the first bytes, never from the filename (H1, L2)."""

import pytest

from app.ingestion.extraction.sniff import SNIFF_BYTES, sniff_mime_type


def test_pdf_is_recognised_by_its_signature() -> None:
    assert sniff_mime_type(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj") == "application/pdf"


def test_pdf_signature_must_be_at_the_start() -> None:
    # Leading junk is tolerated by some readers, but we accept only the strict form.
    assert sniff_mime_type(b"junk %PDF-1.7\x00\x01") is None


@pytest.mark.parametrize(
    "head",
    [
        b"Plain ASCII text.\nSecond line.\r\n",
        "Caf\u00e9 \u2013 UTF-8 text".encode(),
        "\ufeffWith a byte-order mark".encode(),
        "Legacy Windows-1252: caf\u00e9".encode("cp1252"),
        b"Page one\fPage two\twith a tab",
    ],
)
def test_text_without_binary_bytes_is_plain_text(head: bytes) -> None:
    assert sniff_mime_type(head) == "text/plain"


@pytest.mark.parametrize(
    "head",
    [
        b"MZ\x90\x00\x03\x00\x00\x00",  # Windows executable
        b"PK\x03\x04\x14\x00\x06\x00",  # ZIP / DOCX
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",  # PNG image
        b"looks like text until\x00here",
        b"escape \x1b[31m and bell \x07",  # control bytes text files don't contain
    ],
)
def test_binary_content_is_rejected(head: bytes) -> None:
    assert sniff_mime_type(head) is None


def test_empty_input_has_no_type() -> None:
    assert sniff_mime_type(b"") is None


def test_only_the_sniff_window_is_inspected() -> None:
    # A binary byte after the window is the extractor's business, not the sniffer's.
    head = b"a" * SNIFF_BYTES + b"\x00"
    assert sniff_mime_type(head) == "text/plain"
