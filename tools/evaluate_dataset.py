"""Evaluate saved per-PDF extraction JSON bundles against paired workbooks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from core.evaluator import evaluate_rows, load_template_rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", help="JSON list of {name, prediction, ground_truth}")
    parser.add_argument("--output")
    arguments = parser.parse_args()
    entries = json.loads(Path(arguments.manifest).read_text(encoding="utf-8"))
    reports = {}
    for entry in entries:
        payload = json.loads(Path(entry["prediction"]).read_text(encoding="utf-8"))
        predicted = payload["rows"] if isinstance(payload, dict) else payload
        expected = load_template_rows(entry["ground_truth"], pages=entry.get("pages"))
        reports[entry["name"]] = evaluate_rows(predicted, expected)
    rendered = json.dumps(reports, indent=2, ensure_ascii=False)
    if arguments.output:
        Path(arguments.output).write_text(rendered, encoding="utf-8")
    else:
        print(rendered)


if __name__ == "__main__":
    main()
