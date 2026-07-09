"""Per-file and per-field comparison against reviewed template workbooks."""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

from openpyxl import load_workbook

from core.schema import TEMPLATE_COLUMNS


def normalize_value(value) -> str:
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).casefold()
    text = re.sub(r"\s+", " ", text).strip()
    return text


def load_template_rows(
    path: str | Path,
    sheet_name: str = "Nov20",
    pages: list[int] | set[int] | tuple[int, ...] | None = None,
) -> list[dict]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    sheet = workbook[sheet_name] if sheet_name in workbook.sheetnames else workbook.worksheets[0]
    rows = sheet.iter_rows(min_row=3, max_col=len(TEMPLATE_COLUMNS), values_only=True)
    loaded = [
        {column: "" if value is None else str(value) for column, value in zip(TEMPLATE_COLUMNS, values)}
        for values in rows
        if any(value not in (None, "") for value in values)
    ]
    if pages is None:
        return loaded
    allowed = {str(page).strip() for page in pages}
    return [row for row in loaded if normalize_value(row["Page No"]) in allowed]


def _similarity(left, right) -> float:
    left, right = normalize_value(left), normalize_value(right)
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0
    return difflib.SequenceMatcher(None, left, right).ratio()


def _row_score(predicted: dict, expected: dict) -> float:
    weighted = (
        ("MfgPart No", 5), ("Drwg.No", 3), ("Pos. No.", 4),
        ("Name Of Spare", 4), ("Component Name", 2), ("Page No", 2),
        ("Manufacturer", 1), ("Model", 1),
    )
    # Missing fields are measured by field coverage, not by row identity.
    # Matching should use evidence shared by both sides.
    available = [
        (column, weight)
        for column, weight in weighted
        if normalize_value(predicted.get(column)) and normalize_value(expected.get(column))
    ]
    if not available:
        return 0.0
    return sum(_similarity(predicted.get(column), expected.get(column)) * weight for column, weight in available) / sum(weight for _, weight in available)


def evaluate_rows(predicted: list[dict], expected: list[dict], match_threshold: float = 0.55) -> dict:
    unmatched_expected = set(range(len(expected)))
    matches: list[tuple[int, int, float]] = []
    unmatched_predicted: list[int] = []

    indexes: dict[tuple[str, str], set[int]] = defaultdict(set)
    for index, row in enumerate(expected):
        for column in ("MfgPart No", "Name Of Spare", "Page No"):
            value = normalize_value(row.get(column))
            if value:
                indexes[(column, value)].add(index)
        drawing_position = "|".join((normalize_value(row.get("Drwg.No")), normalize_value(row.get("Pos. No."))))
        if drawing_position != "|":
            indexes[("drawing_position", drawing_position)].add(index)

    for predicted_index, row in enumerate(predicted):
        candidate_indices: set[int] = set()
        for column in ("MfgPart No", "Name Of Spare"):
            value = normalize_value(row.get(column))
            if value:
                candidate_indices.update(indexes.get((column, value), set()))
        drawing_position = "|".join((normalize_value(row.get("Drwg.No")), normalize_value(row.get("Pos. No."))))
        if drawing_position != "|":
            candidate_indices.update(indexes.get(("drawing_position", drawing_position), set()))
        if not candidate_indices:
            page = normalize_value(row.get("Page No"))
            candidate_indices.update(indexes.get(("Page No", page), set()))
        candidate_indices &= unmatched_expected
        if not candidate_indices:
            candidate_indices = unmatched_expected
        candidates = [(index, _row_score(row, expected[index])) for index in candidate_indices]
        if not candidates:
            unmatched_predicted.append(predicted_index)
            continue
        expected_index, score = max(candidates, key=lambda item: item[1])
        if score < match_threshold:
            unmatched_predicted.append(predicted_index)
            continue
        unmatched_expected.remove(expected_index)
        matches.append((predicted_index, expected_index, score))

    fields: dict[str, dict] = {}
    for column in TEMPLATE_COLUMNS:
        relevant = [(p, e) for p, e, _ in matches if normalize_value(expected[e].get(column))]
        exact = sum(normalize_value(predicted[p].get(column)) == normalize_value(expected[e].get(column)) for p, e in relevant)
        fuzzy = sum(_similarity(predicted[p].get(column), expected[e].get(column)) >= 0.90 for p, e in relevant)
        populated = sum(bool(normalize_value(predicted[p].get(column))) for p, e in relevant)
        denominator = len(relevant)
        fields[column] = {
            "expected_values": denominator,
            "populated": populated,
            "coverage": populated / denominator if denominator else None,
            "exact": exact / denominator if denominator else None,
            "fuzzy_90": fuzzy / denominator if denominator else None,
        }

    matched = len(matches)
    precision = matched / len(predicted) if predicted else (1.0 if not expected else 0.0)
    recall = matched / len(expected) if expected else (1.0 if not predicted else 0.0)
    return {
        "expected_rows": len(expected),
        "predicted_rows": len(predicted),
        "matched_rows": matched,
        "row_precision": precision,
        "row_recall": recall,
        "row_f1": (2 * precision * recall / (precision + recall)) if precision + recall else 0.0,
        "unmatched_predicted_indices": unmatched_predicted,
        "unmatched_expected_indices": sorted(unmatched_expected),
        "fields": fields,
    }
