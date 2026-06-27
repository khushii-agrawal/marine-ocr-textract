"""Detect and correct rotated PDF pages to portrait orientation."""
import io
import fitz  # PyMuPDF
from PIL import Image
from pypdf import PdfReader, PdfWriter
import numpy as np

_ocr_instance = None

def get_ocr_instance():
    """Lazy-load PaddleOCR once, reuse across calls (memory efficient for 8GB RAM)"""
    global _ocr_instance
    if _ocr_instance is None:
        from paddleocr import PaddleOCR
        _ocr_instance = PaddleOCR(use_angle_cls=True, lang='en', show_log=False)
    return _ocr_instance


def detect_rotation_angle(page_image: np.ndarray) -> int:
    """
    Uses PaddleOCR's angle classifier to detect if a page is rotated.
    Returns one of: 0, 90, 180, 270
    """
    ocr = get_ocr_instance()
    result = ocr.ocr(page_image, cls=True, det=True, rec=False)

    if not result or not result[0]:
        return 0  # no text detected, assume no rotation needed

    # PaddleOCR cls returns angle info per detected text box
    # We take majority vote across all boxes for robustness
    angles = []
    for line in result[0]:
        if len(line) >= 2 and isinstance(line[1], tuple):
            angle_label = line[1][0]  # '0' or '180' typically from cls
            angles.append(int(angle_label))

    if not angles:
        return 0

    # Majority vote
    from collections import Counter
    most_common_angle = Counter(angles).most_common(1)[0][0]
    return most_common_angle


def pdf_page_to_image(pdf_bytes: bytes, page_index: int, dpi: int = 150) -> np.ndarray:
    """Renders a single PDF page as an image array for OCR-based detection."""
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    page = doc[page_index]
    pix = page.get_pixmap(dpi=dpi)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    return np.array(img)


def correct_pdf_rotation(pdf_bytes: bytes) -> bytes:
    """
    Main function: takes a minimized PDF, detects rotation per page,
    fixes it, returns a corrected portrait PDF.
    """
    reader = PdfReader(io.BytesIO(pdf_bytes))
    writer = PdfWriter()

    for i, page in enumerate(reader.pages):
        # Step 1: Check metadata rotation flag first (fast path)
        metadata_rotation = page.rotation

        # Step 2: Visual detection via PaddleOCR (catches scanner misalignment)
        page_image = pdf_page_to_image(pdf_bytes, i)
        detected_angle = detect_rotation_angle(page_image)

        # Combine: if metadata already says rotated, trust it first.
        # Otherwise use visual detection.
        final_rotation = metadata_rotation if metadata_rotation != 0 else detected_angle

        if final_rotation != 0:
            page.rotate(final_rotation)

        writer.add_page(page)

    output_buffer = io.BytesIO()
    writer.write(output_buffer)
    output_buffer.seek(0)
    return output_buffer.getvalue()