"""Detect a file's real type from its first bytes (H1, lesson L2).

The filename and the ``Content-Type`` header are written by the client, so they
only label a file. The first bytes are the file itself. This module answers
"which extractor should get these bytes?": it is a type gate, not a malware
check. A crafted file can start with ``%PDF-`` too; the strict parser, the
child process it runs in and never executing content are what keep us safe.

Allowlist: only types we can extract are named. Everything else is ``None``.
"""

SNIFF_BYTES = 8 * 1024
PDF_SIGNATURE = b"%PDF-"

# Control bytes a text file has no reason to contain. Tab, line feed, carriage
# return and form feed (our page separator) are allowed; NUL is the classic
# sign of binary data (executables, images, ZIP/DOCX all contain it early).
_BINARY_BYTES = frozenset(range(0x00, 0x20)) - {0x09, 0x0A, 0x0C, 0x0D}


def sniff_mime_type(head: bytes) -> str | None:
    """Return the MIME type of a file starting with ``head``, or ``None`` if unsupported.

    Pass the first ``SNIFF_BYTES`` of the file (or the whole file if it is
    smaller). Only that window is inspected.
    """
    window = head[:SNIFF_BYTES]
    if window.startswith(PDF_SIGNATURE):
        return "application/pdf"
    if window and _BINARY_BYTES.isdisjoint(window):
        # No encoding check on purpose: the text extractor decodes UTF-8 and
        # falls back to Windows-1252, so legacy files are valid text too.
        return "text/plain"
    return None
