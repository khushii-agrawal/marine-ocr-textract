"""Run one cached representative page from every sample PDF."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from tools.run_single_page import run_page


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="tests/Test for OCR")
    parser.add_argument("--manifest", default="config/canary_matrix.json")
    parser.add_argument("--output", default="storage/processed/canary_matrix_report.json")
    arguments = parser.parse_args()
    root = Path(arguments.root)
    entries = json.loads(Path(arguments.manifest).read_text(encoding="utf-8"))
    report = []

    for entry in entries:
        directory = root / entry["directory"]
        pdf = next(directory.glob("*.pdf"))
        truth = next(path for path in directory.iterdir() if path.suffix.lower() in {".xlsx", ".xlsm"})
        print(f"Running {entry['name']} page {entry['page']}...", flush=True)
        try:
            bundle = run_page(
                pdf,
                entry["page"],
                component=entry.get("component", ""),
                subcomponent=entry.get("subcomponent", ""),
                extracted_pdf=entry.get("extracted_pdf", ""),
                drawing_without_position=entry.get("drawing_without_position", False),
                drawing_with_position=entry.get("drawing_with_position", False),
                truth=truth,
            )
            bundle_path = Path(arguments.output).parent / "canaries" / f"{entry['name']}.json"
            bundle_path.parent.mkdir(parents=True, exist_ok=True)
            bundle_path.write_text(json.dumps(bundle, indent=2, ensure_ascii=False), encoding="utf-8")
            accuracy = bundle["accuracy"]
            populated_fields = [value for value in accuracy["fields"].values() if value["fuzzy_90"] is not None]
            report.append({
                "name": entry["name"],
                "page": entry["page"],
                "cache_hit": bundle["cache_hit"],
                "preprocessing": bundle["preprocessing"],
                "tables": bundle["table_count"],
                "expected_rows": accuracy["expected_rows"],
                "predicted_rows": accuracy["predicted_rows"],
                "matched_rows": accuracy["matched_rows"],
                "row_f1": accuracy["row_f1"],
                "mean_field_fuzzy_90": sum(field["fuzzy_90"] for field in populated_fields) / len(populated_fields) if populated_fields else 0.0,
                "unmatched_headers": bundle["unmatched_headers"],
                "bundle": str(bundle_path),
            })
        except Exception as error:
            report.append({"name": entry["name"], "page": entry["page"], "error": f"{type(error).__name__}: {error}"})
    output = Path(arguments.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
