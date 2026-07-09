"""Parse explicit page selections from user input or test-manual filenames."""

from __future__ import annotations

import re
from pathlib import Path


def parse_page_range(range_str: str, total_pages: int) -> tuple[list[int], list[int]]:
    """Convert ``1,3,5-8`` into validated, sorted, one-based page numbers."""
    pages: set[int] = set()
    for token in re.split(r"[,;]", range_str.replace("–", "-").replace("—", "-")):
        token = token.strip()
        if not token:
            continue
        match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", token)
        if match:
            start, end = map(int, match.groups())
            if start > end:
                start, end = end, start
            pages.update(range(start, end + 1))
        elif token.isdigit():
            pages.add(int(token))
        else:
            raise ValueError(f"Invalid page token: {token!r}")

    valid = sorted(page for page in pages if 1 <= page <= total_pages)
    invalid = sorted(page for page in pages if page < 1 or page > total_pages)
    return valid, invalid


def page_expression_from_filename(filename: str) -> str:
    """Return the page expression following the final ``Pg``/``Pages`` marker."""
    stem = Path(filename).stem
    matches = list(re.finditer(r"(?i)\b(?:pg|pages?)\.?\s*", stem))
    if not matches:
        return ""
    expression = stem[matches[-1].end():].strip(" ,_-")
    # Only page-list syntax is accepted; unrelated suffix text is rejected.
    return expression if expression and re.fullmatch(r"[\d\s,;\-–—]+", expression) else ""


def manual_name_from_scoped_filename(filename: str) -> str:
    """Remove the test-only ``Pg ...`` suffix from a manual filename."""
    path = Path(filename)
    matches = list(re.finditer(r"(?i)\s+\b(?:pg|pages?)\.?\s*", path.stem))
    stem = path.stem[:matches[-1].start()].rstrip(" ,_-") if matches else path.stem
    return f"{stem}{path.suffix}"


def pages_from_filename(filename: str, total_pages: int) -> tuple[list[int], list[int]]:
    expression = page_expression_from_filename(filename)
    return parse_page_range(expression, total_pages) if expression else ([], [])
