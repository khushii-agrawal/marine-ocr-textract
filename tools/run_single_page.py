"""Run one cached AWS page and optionally compare it with reviewed truth."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from core.evaluator import evaluate_rows, load_template_rows
from core.field_mapper import group_parts_list_rows, map_to_template
from core.page_parser import manual_name_from_scoped_filename
from core.ocr_preprocessor import prepare_page_for_ocr
from core.pdf_extractor import extract_pages
from core.rotation_corrector import correct_pdf_rotation
from core.table_parser import context_summary_row, extract_tables, infer_page_context, is_data_sheet_context, is_drawing_context, rows_to_dicts, select_parts_tables
from core.textract_client import analyze_single_page_cached


def run_page(
    pdf: str | Path,
    page: int,
    *,
    component: str = "",
    subcomponent: str = "",
    extracted_pdf: str = "",
    drawing_without_position: bool = False,
    drawing_with_position: bool = False,
    truth: str | Path | None = None,
) -> dict:
    pdf_path = Path(pdf)
    source = pdf_path.read_bytes()
    source_hash = hashlib.sha256(source).hexdigest()
    page_bytes, preprocessing = prepare_page_for_ocr(correct_pdf_rotation(extract_pages(source, [page])))
    response, cache_hit, cache_path = analyze_single_page_cached(
        page_bytes,
        source_filename=pdf_path.name,
        source_page=page,
        source_document_hash=source_hash,
    )
    context = infer_page_context(response)
    context["subcomponent_name"] = subcomponent
    if subcomponent:
        context["SUBCOMPONENT"] = subcomponent
    context["extracted_pdf_name"] = extracted_pdf
    if drawing_without_position:
        context["Drawing Page Without Pos.No"] = "Yes"
    if drawing_with_position:
        context["Drawing Page With Pos.No"] = "Yes"
    rows = []
    unmatched = set()
    tables = extract_tables(response)
    if is_data_sheet_context(context):
        summary = context_summary_row(context, page)
        if summary:
            rows.append(summary)
        tables_to_parse = []
    else:
        tables_to_parse = select_parts_tables(tables)
    for table in tables_to_parse:
        parsed, unknown = rows_to_dicts(table)
        unmatched.update(filter(None, unknown))
        for row in parsed:
            for field in ("MANUFACTURER", "MODEL", "DRAWING_NUMBER", "SUBCOMPONENT"):
                if context.get(field) and not row.get(field):
                    row[field] = str(context[field])
            row["SOURCE_PAGE"] = str(page)
        rows.extend(parsed)
    if is_drawing_context(context):
        summary = context_summary_row(context, page)
        description = str(summary.get("DESCRIPTION", "")).casefold() if summary else ""
        if summary and not any(str(row.get("DESCRIPTION", "")).casefold() == description for row in rows):
            rows.append(summary)
    mapped = map_to_template(
        group_parts_list_rows(rows),
        component_name=component,
        manual_pdf_name=manual_name_from_scoped_filename(pdf_path.name),
        context=context,
    )
    bundle = {
        "source_filename": pdf_path.name,
        "source_sha256": source_hash,
        "selected_pages": [page],
        "cache_hit": cache_hit,
        "cache_path": cache_path,
        "preprocessing": preprocessing,
        "table_count": len(tables),
        "unmatched_headers": sorted(unmatched),
        "rows": mapped,
    }
    if truth:
        bundle["accuracy"] = evaluate_rows(mapped, load_template_rows(truth, pages=[page]))
    return bundle


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("pdf")
    parser.add_argument("page", type=int)
    parser.add_argument("--component", default="")
    parser.add_argument("--subcomponent", default="")
    parser.add_argument("--extracted-pdf", default="")
    parser.add_argument("--drawing-without-position", action="store_true")
    parser.add_argument("--drawing-with-position", action="store_true")
    parser.add_argument("--truth")
    parser.add_argument("--output")
    arguments = parser.parse_args()
    bundle = run_page(
        arguments.pdf,
        arguments.page,
        component=arguments.component,
        subcomponent=arguments.subcomponent,
        extracted_pdf=arguments.extracted_pdf,
        drawing_without_position=arguments.drawing_without_position,
        drawing_with_position=arguments.drawing_with_position,
        truth=arguments.truth,
    )
    rendered = json.dumps(bundle, indent=2, ensure_ascii=False)
    if arguments.output:
        output = Path(arguments.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered, encoding="utf-8")
    print(json.dumps({
        "cache_hit": bundle["cache_hit"],
        "cache_path": bundle["cache_path"],
        "tables": bundle["table_count"],
        "rows": len(bundle["rows"]),
        "unmatched_headers": bundle["unmatched_headers"],
        "accuracy": bundle.get("accuracy", {}),
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
