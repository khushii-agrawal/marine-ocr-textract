"""Extract selected pages into a minimized PDF."""
from pypdf import PdfReader, PdfWriter
import io

def extract_pages(file_bytes: bytes, page_numbers: list[int]) -> bytes:
    """Extracts specific pages (1-indexed) from a PDF, returns new PDF bytes."""
    reader = PdfReader(io.BytesIO(file_bytes))
    writer = PdfWriter()

    for p in page_numbers:
        writer.add_page(reader.pages[p - 1])  # convert to 0-indexed

    output_buffer = io.BytesIO()
    writer.write(output_buffer)
    output_buffer.seek(0)
    return output_buffer.getvalue()


def get_page_count(file_bytes: bytes) -> int:
    reader = PdfReader(io.BytesIO(file_bytes))
    return len(reader.pages)