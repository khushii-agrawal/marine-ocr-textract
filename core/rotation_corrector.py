"""Normalize PDF rotation metadata without downloading local OCR models."""

from __future__ import annotations

import io

from pypdf import PdfReader, PdfWriter


def correct_pdf_rotation(pdf_bytes: bytes) -> bytes:
    """Bake each page's existing rotation into its content coordinates.

    The previous implementation used a PaddleOCR 2.x API that is incompatible
    with the installed PaddleOCR 3.x package, and it added the metadata angle a
    second time (90° became 180°). Textract handles visual orientation itself;
    locally we only normalize authoritative PDF rotation metadata.
    """
    reader = PdfReader(io.BytesIO(pdf_bytes))
    writer = PdfWriter()
    for page in reader.pages:
        if page.rotation:
            page.transfer_rotation_to_content()
        writer.add_page(page)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()
