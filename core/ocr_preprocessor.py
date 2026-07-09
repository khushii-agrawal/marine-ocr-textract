"""Prepare a single PDF page for synchronous OCR size constraints."""

from __future__ import annotations

import fitz


MAX_SYNC_BYTES = 9_000_000


def prepare_page_for_ocr(page_bytes: bytes, max_bytes: int = MAX_SYNC_BYTES) -> tuple[bytes, dict]:
    """Keep compact PDFs intact; rasterize only oversized single pages."""
    if len(page_bytes) <= max_bytes:
        return page_bytes, {"format": "pdf", "input_bytes": len(page_bytes), "output_bytes": len(page_bytes)}

    document = fitz.open(stream=page_bytes, filetype="pdf")
    page = document[0]
    attempts = ((200, 85), (170, 80), (150, 75), (120, 70))
    result = b""
    used_dpi = used_quality = 0
    for dpi, quality in attempts:
        pixmap = page.get_pixmap(dpi=dpi, alpha=False)
        result = pixmap.tobytes("jpeg", jpg_quality=quality)
        used_dpi, used_quality = dpi, quality
        if len(result) <= max_bytes:
            break
    if len(result) > max_bytes:
        raise ValueError(f"Unable to reduce OCR page below {max_bytes} bytes")
    return result, {
        "format": "jpeg",
        "dpi": used_dpi,
        "quality": used_quality,
        "input_bytes": len(page_bytes),
        "output_bytes": len(result),
    }
