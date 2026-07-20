"""
Writes mapped template rows into the master xlsm file, preserving
existing formatting (keep_vba=True so macros aren't stripped).
Appends after the last existing data row.
"""

import openpyxl
from core.field_mapper import TEMPLATE_COLUMNS


def write_rows_to_xlsm(template_path: str, output_path: str, rows: list[dict], sheet_name: str = "Nov20"):
    wb = openpyxl.load_workbook(template_path, keep_vba=True)
    ws = wb[sheet_name]

    start_row = ws.max_row + 1
    # if template is blank except headers, start right after header rows
    if ws.max_row <= 2:
        start_row = 3

    for i, row in enumerate(rows):
        r = start_row + i
        for col_idx, col_name in enumerate(TEMPLATE_COLUMNS, start=1):
            ws.cell(row=r, column=col_idx, value=row.get(col_name, ""))

    wb.save(output_path)
    return output_pathS