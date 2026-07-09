"""Print compact table/parser diagnostics from a saved canary bundle."""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from pathlib import Path

from core.table_parser import detect_header, extract_tables, rows_to_dicts


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("name", nargs="+")
    parser.add_argument("--limit", type=int, default=8)
    arguments = parser.parse_args()
    for name in arguments.name:
        print(f"\n######## {name} ########")
        bundle = json.loads(Path(f"storage/processed/canaries/{name}.json").read_text(encoding="utf-8"))
        with gzip.open(bundle["cache_path"], "rt", encoding="utf-8") as handle:
            response = json.load(handle)["response"]
        for index, table in enumerate(extract_tables(response), start=1):
            print(f"\nTABLE {index}: rows={len(table)} cols={max(map(len, table), default=0)} header={detect_header(table)}")
            for row in table[:arguments.limit]:
                print("GRID", row)
            rows, unmatched = rows_to_dicts(table)
            print("UNMATCHED", unmatched)
            for row in rows[:arguments.limit]:
                print("PARSED", row)


if __name__ == "__main__":
    main()
