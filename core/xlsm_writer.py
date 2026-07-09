"""Write normalized rows into the macro-enabled 21-column template."""

from __future__ import annotations

from copy import copy
from pathlib import Path

from openpyxl import load_workbook

from core.schema import TEMPLATE_COLUMNS


def _copy_row_style(sheet, source_row: int, target_row: int) -> None:
    for column in range(1, len(TEMPLATE_COLUMNS) + 1):
        source = sheet.cell(source_row, column)
        target = sheet.cell(target_row, column)
        if source.has_style:
            target._style = copy(source._style)
        target.number_format = "@"  # IDs and page numbers must remain text.
        if source.alignment:
            target.alignment = copy(source.alignment)
    if source_row in sheet.row_dimensions:
        sheet.row_dimensions[target_row].height = sheet.row_dimensions[source_row].height


def write_rows_to_xlsm(
    template_path: str | Path,
    output_path: str | Path,
    rows: list[dict],
    *,
    sheet_name: str = "Nov20",
    start_row: int = 3,
) -> str:
    template_path = Path(template_path)
    output_path = Path(output_path)
    if not template_path.exists():
        raise FileNotFoundError(f"Template not found: {template_path}")

    workbook = load_workbook(template_path, keep_vba=True)
    sheet = workbook[sheet_name] if sheet_name in workbook.sheetnames else workbook.worksheets[0]
    actual_headers = tuple(sheet.cell(1, column).value for column in range(1, 22))
    if tuple(str(value or "").strip() for value in actual_headers) != tuple(value.strip() for value in TEMPLATE_COLUMNS):
        raise ValueError("Template headers do not match the canonical 21-column schema")

    # Clear old values but preserve template formatting and VBA.
    for row_index in range(start_row, max(sheet.max_row, start_row) + 1):
        for column in range(1, len(TEMPLATE_COLUMNS) + 1):
            sheet.cell(row_index, column).value = None

    style_source_row = start_row
    for offset, row in enumerate(rows):
        row_index = start_row + offset
        _copy_row_style(sheet, style_source_row, row_index)
        for column, header in enumerate(TEMPLATE_COLUMNS, start=1):
            value = row.get(header, "")
            sheet.cell(row_index, column).value = "" if value is None else str(value)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(output_path)
    return str(output_path)

