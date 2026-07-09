"""Inventory the 12 PDF/workbook pairs without making any paid OCR calls."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import fitz
from openpyxl import load_workbook

from core.page_parser import pages_from_filename
from core.schema import TEMPLATE_COLUMNS


def _page_numbers(values, total_pages: int) -> list[int]:
    pages: set[int] = set()
    for value in values:
        if value in (None, ""):
            continue
        for token in re.findall(r"\d+", str(value)):
            page = int(token)
            if 1 <= page <= total_pages:
                pages.add(page)
    return sorted(pages)


def audit_pair(pdf_path: Path, workbook_path: Path, root: Path) -> dict:
    document = fitz.open(pdf_path)
    workbook = load_workbook(workbook_path, read_only=True, data_only=True)
    sheet = workbook["Nov20"] if "Nov20" in workbook.sheetnames else workbook.worksheets[0]
    rows = list(sheet.iter_rows(min_row=3, max_col=len(TEMPLATE_COLUMNS), values_only=True))
    rows = [row for row in rows if any(value not in (None, "") for value in row)]
    declared, invalid = pages_from_filename(pdf_path.name, document.page_count)
    truth_pages = _page_numbers((row[12] for row in rows), document.page_count)
    scope = declared or truth_pages
    native_text_pages = 0
    header_samples: list[str] = []
    footer_samples: list[str] = []
    for page_number in scope:
        lines = [" ".join(line.split()) for line in document[page_number - 1].get_text().splitlines() if line.strip()]
        if lines:
            native_text_pages += 1
            header_samples.extend(lines[:3])
            footer_samples.extend(lines[-3:])

    filled = {
        column: sum(row[index] not in (None, "") for row in rows)
        for index, column in enumerate(TEMPLATE_COLUMNS)
    }
    allowed = {str(page) for page in scope}
    rows_in_scope = [row for row in rows if str(row[12]).strip() in allowed]
    return {
        "pdf": str(pdf_path.relative_to(root)),
        "ground_truth": str(workbook_path.relative_to(root)),
        "pdf_pages": document.page_count,
        "expected_rows": len(rows),
        "expected_rows_in_scope": len(rows_in_scope),
        "declared_pages": declared,
        "invalid_declared_pages": invalid,
        "truth_pages": truth_pages,
        "scope_source": "filename" if declared else "ground_truth_workbook",
        "scope_pages": scope,
        "truth_pages_missing_from_filename": sorted(set(truth_pages) - set(declared)) if declared else [],
        "filename_pages_without_truth_rows": sorted(set(declared) - set(truth_pages)) if declared else [],
        "native_text_pages_in_scope": native_text_pages,
        "requires_ocr_pages": len(scope) - native_text_pages,
        "field_population": filled,
        "native_header_samples": list(dict.fromkeys(header_samples))[:12],
        "native_footer_samples": list(dict.fromkeys(footer_samples))[:12],
    }


def audit_dataset(root: Path) -> dict:
    pairs = []
    for directory in sorted({path.parent for path in root.rglob("*.pdf")}):
        pdfs = sorted(directory.glob("*.pdf"))
        workbooks = sorted([*directory.glob("*.xlsx"), *directory.glob("*.xlsm")])
        if len(pdfs) == 1 and len(workbooks) == 1:
            pairs.append(audit_pair(pdfs[0], workbooks[0], root))
    return {
        "root": str(root),
        "pair_count": len(pairs),
        "template_columns": list(TEMPLATE_COLUMNS),
        "files": pairs,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", nargs="?", default="tests/Test for OCR")
    parser.add_argument("--output")
    arguments = parser.parse_args()
    report = audit_dataset(Path(arguments.root))
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    if arguments.output:
        Path(arguments.output).write_text(rendered, encoding="utf-8")
    else:
        print(rendered)


if __name__ == "__main__":
    main()
