"""Parse Textract tables with multi-row and manufacturer-specific headers."""

from __future__ import annotations

import difflib
import json
import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path

from core.schema import HEADER_ALIASES, IDENTITY_CONCEPTS, prefer_english_bilingual_text


def _normal_form(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "").upper()
    value = value.replace("&", " AND ").replace("№", " NO ")
    value = re.sub(r"[/\\|]+", " ", value)
    value = re.sub(r"[^A-Z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


_ALIASES = {
    _normal_form(alias): concept
    for concept, aliases in HEADER_ALIASES.items()
    for alias in aliases
}

_OVERRIDE_PATH = Path("storage/header_overrides.json")
_override_cache: dict[str, str] = {}
_override_mtime: int | None = None


def _header_overrides() -> dict[str, str]:
    global _override_cache, _override_mtime
    try:
        mtime = _OVERRIDE_PATH.stat().st_mtime_ns
    except OSError:
        mtime = None
    if mtime != _override_mtime:
        try:
            payload = json.loads(_OVERRIDE_PATH.read_text(encoding="utf-8"))
            _override_cache = {
                _normal_form(raw): concept
                for raw, concept in payload.items()
                if concept in HEADER_ALIASES
            }
        except (OSError, ValueError, TypeError):
            _override_cache = {}
        _override_mtime = mtime
    return _override_cache


def register_header_overrides(mappings: dict[str, str]) -> None:
    """Persist reviewed header mappings so a correction is paid only once."""
    existing = {}
    try:
        existing = json.loads(_OVERRIDE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        pass
    for raw, concept in mappings.items():
        if raw.strip() and concept in HEADER_ALIASES:
            existing[raw.strip()] = concept
    _OVERRIDE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = _OVERRIDE_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary.replace(_OVERRIDE_PATH)
    global _override_mtime
    _override_mtime = None


def normalize_header(raw_header: str, fuzzy_threshold: float = 0.84) -> str:
    """Map a raw/OCR-damaged heading to a neutral concept.

    Unknown headings are returned in normalized form so callers can report and
    learn them instead of silently discarding a column.
    """
    key = _normal_form(raw_header)
    if not key:
        return ""
    if key in _header_overrides():
        return _header_overrides()[key]
    if key in _ALIASES:
        return _ALIASES[key]

    # Multi-line cells often include units or explanatory text. Prefer the
    # longest exact alias contained as a complete token sequence.
    contained = [(len(alias), concept) for alias, concept in _ALIASES.items() if re.search(rf"\b{re.escape(alias)}\b", key)]
    if contained:
        return max(contained)[1]

    match = difflib.get_close_matches(key, _ALIASES.keys(), n=1, cutoff=fuzzy_threshold)
    return _ALIASES[match[0]] if match else key


def normalize_header_row(header_row: Iterable[str]) -> tuple[list[str], list[str]]:
    normalized: list[str] = []
    unmatched: list[str] = []
    known = set(HEADER_ALIASES)
    for raw in header_row:
        canonical = normalize_header(raw)
        normalized.append(canonical)
        if canonical and canonical not in known:
            unmatched.append(str(raw).strip())
    return normalized, unmatched


def _get_text(block: dict, blocks_by_id: dict[str, dict]) -> str:
    words: list[str] = []
    for relationship in block.get("Relationships", []):
        if relationship.get("Type") != "CHILD":
            continue
        for child_id in relationship.get("Ids", []):
            child = blocks_by_id.get(child_id, {})
            if child.get("BlockType") == "WORD":
                words.append(child.get("Text", ""))
            elif child.get("BlockType") == "SELECTION_ELEMENT" and child.get("SelectionStatus") == "SELECTED":
                words.append("X")
            elif child.get("BlockType") in {"CELL", "MERGED_CELL"}:
                nested = _get_text(child, blocks_by_id)
                if nested and (not words or words[-1].casefold() != nested.casefold()):
                    words.append(nested)
    return " ".join(filter(None, words)).strip()


def extract_tables(textract_response: dict) -> list[list[list[str]]]:
    blocks = textract_response.get("Blocks", [])
    blocks_by_id = {block["Id"]: block for block in blocks if block.get("Id")}
    tables: list[list[list[str]]] = []

    for table in (block for block in blocks if block.get("BlockType") == "TABLE"):
        cell_ids = [
            cell_id
            for relationship in table.get("Relationships", [])
            if relationship.get("Type") == "CHILD"
            for cell_id in relationship.get("Ids", [])
        ]
        cells = [blocks_by_id[cell_id] for cell_id in cell_ids if blocks_by_id.get(cell_id, {}).get("BlockType") == "CELL"]
        if not cells:
            continue
        max_row = max(cell.get("RowIndex", 1) + cell.get("RowSpan", 1) - 1 for cell in cells)
        max_col = max(cell.get("ColumnIndex", 1) + cell.get("ColumnSpan", 1) - 1 for cell in cells)
        grid = [["" for _ in range(max_col)] for _ in range(max_row)]
        for cell in cells:
            row_index = cell.get("RowIndex", 1) - 1
            column_index = cell.get("ColumnIndex", 1) - 1
            text = _get_text(cell, blocks_by_id)
            grid[row_index][column_index] = text
            # Repeat merged header text across its span; header detection then
            # combines it with the next header row per column.
            for offset in range(1, cell.get("ColumnSpan", 1)):
                grid[row_index][column_index + offset] = text
        # Textract represents row-spanning labels/quantities separately from
        # CHILD cells. Reconstruct them across the full span so every part row
        # retains its parent description and quantity.
        merged_ids = [
            merged_id
            for relationship in table.get("Relationships", [])
            if relationship.get("Type") == "MERGED_CELL"
            for merged_id in relationship.get("Ids", [])
        ]
        for merged_id in merged_ids:
            merged = blocks_by_id.get(merged_id, {})
            if merged.get("BlockType") != "MERGED_CELL":
                continue
            text = _get_text(merged, blocks_by_id)
            row_index = merged.get("RowIndex", 1) - 1
            column_index = merged.get("ColumnIndex", 1) - 1
            for row_offset in range(merged.get("RowSpan", 1)):
                for column_offset in range(merged.get("ColumnSpan", 1)):
                    grid[row_index + row_offset][column_index + column_offset] = text
        tables.append(grid)
    return tables


def _detect_header_span(table: list[list[str]], max_header_rows: int = 3) -> tuple[int, int, list[str], list[str], bool]:
    if not table:
        return 0, 0, [], [], False
    width = max(map(len, table))
    best: tuple[float, int, int, list[str], list[str]] | None = None
    search_rows = min(len(table), 12)
    # Engineering drawings commonly print column headings below a long parts
    # list. Inspect both the opening rows and the final possible header band;
    # limiting the search to the first 12 rows made the first component row
    # (for example POS 33 / GASKET / TBAAF2100) look like the header.
    search_starts = list(range(search_rows))
    footer_start = max(search_rows, len(table) - max_header_rows)
    search_starts.extend(range(footer_start, len(table)))

    for start in dict.fromkeys(search_starts):
        for depth in range(1, min(max_header_rows, len(table) - start) + 1):
            combined = [
                " ".join(
                    table[row][column].strip()
                    for row in range(start, start + depth)
                    if column < len(table[row]) and table[row][column].strip()
                )
                for column in range(width)
            ]
            concepts, unmatched = normalize_header_row(combined)
            matched = [concept for concept in concepts if concept in HEADER_ALIASES]
            distinct = set(matched)
            identity = len(distinct & IDENTITY_CONCEPTS)
            score = (
                len(distinct) * 3 + len(matched) + identity * 4
                - len(unmatched) * 0.15 - start * 0.1 - (depth - 1) * 0.75
            )
            if identity and len(distinct) >= 2 and (best is None or score > best[0]):
                best = (score, start, start + depth, concepts, unmatched)

    if best is None:
        inferred = _infer_headerless_columns(table)
        if inferred:
            return 0, 0, inferred, [], True
        concepts, unmatched = normalize_header_row(table[0])
        return 0, 1, concepts, unmatched, False
    return best[1], best[2], best[3], best[4], False


def detect_header(table: list[list[str]], max_header_rows: int = 3) -> tuple[int, list[str], list[str]]:
    """Return ``(data_start_index, concepts, unmatched_headers)``."""
    _, end, concepts, unmatched, _ = _detect_header_span(table, max_header_rows)
    return end, concepts, unmatched


def detect_header_details(
    table: list[list[str]], max_header_rows: int = 3
) -> tuple[int, int, list[str], list[str], list[str], bool]:
    """Expose header geometry needed for layout signatures and LLM samples."""
    start, end, concepts, unmatched, headerless = _detect_header_span(table, max_header_rows)
    width = max((len(row) for row in table), default=0)
    raw_headers = [
        " ".join(
            str(table[row][column]).strip()
            for row in range(start, end)
            if column < len(table[row]) and str(table[row][column]).strip()
        )
        for column in range(width)
    ] if end > start else list(concepts)
    return start, end, raw_headers, concepts, unmatched, headerless


def _infer_headerless_columns(table: list[list[str]]) -> list[str] | None:
    """Infer common illustrated-catalogue columns when headers are absent."""
    width = max(map(len, table), default=0)
    sample_rows = [row for row in table if any(str(value).strip() for value in row)][:12]
    samples = [[
        str(row[index]).strip()
        for row in sample_rows
        if index < len(row) and str(row[index]).strip()
    ] for index in range(width)]
    if width < 3 or not samples:
        return None

    def ratio(values, predicate):
        return sum(predicate(value) for value in values) / len(values) if values else 0.0

    numeric = [ratio(values, lambda value: bool(re.fullmatch(r"\d{1,4}", value))) for values in samples]
    code = [ratio(values, lambda value: bool(re.search(r"\d", value)) and bool(re.search(r"[-./]", value)) and len(value.split()) <= 3) for values in samples]
    alpha = [ratio(values, lambda value: bool(re.search(r"[A-Za-z]", value))) for values in samples]
    prose = [ratio(values, lambda value: len(re.findall(r"[A-Za-z]+", value)) >= 2) for values in samples]
    if max(numeric, default=0) < 0.6 or max(code, default=0) < 0.5 or max(alpha, default=0) < 0.5:
        return None

    position = numeric.index(max(numeric))
    density = [len(values) / len(sample_rows) if sample_rows else 0.0 for values in samples]
    # A drawing number may appear only once in a continuation table, while
    # the actual part-number column is populated on every row. Prefer the
    # dense code-like column instead of the first perfect-but-sparse match.
    part = max(range(width), key=lambda index: (code[index] * density[index], index))
    description_candidates = [
        index for index, score in enumerate(alpha)
        if score >= 0.5 and index not in {position, part}
    ]
    if not description_candidates:
        return None
    description = description_candidates[0]
    headers = [f"UNMAPPED_COLUMN_{index + 1}" for index in range(width)]
    headers[position] = "POSITION_NUMBER"
    headers[part] = "PART_NUMBER"
    headers[description] = "DESCRIPTION"
    all_values = [[
        str(row[index]).strip()
        for row in table
        if index < len(row) and str(row[index]).strip()
    ] for index in range(width)]
    drawing_candidates = [
        index for index, values in enumerate(all_values)
        if index not in {position, part, description}
        and any(
            bool(re.search(r"\d", value))
            and bool(re.search(r"[-./]", value))
            and len(value.split()) <= 3
            for value in values
        )
    ]
    if drawing_candidates:
        drawing = max(
            drawing_candidates,
            key=lambda index: (
                sum(
                    bool(re.search(r"\d", value)) and bool(re.search(r"[-./]", value))
                    for value in all_values[index]
                ),
                index,
            ),
        )
        headers[drawing] = "DRAWING_NUMBER"
    def duplicate_ratio(left: int, right: int) -> float:
        pairs = [
            (str(row[left]).strip(), str(row[right]).strip())
            for row in sample_rows
            if left < len(row) and right < len(row)
            and str(row[left]).strip() and str(row[right]).strip()
        ]
        return (
            sum(a.casefold() == b.casefold() for a, b in pairs) / len(pairs)
            if pairs else 0.0
        )

    quantity_candidates = [
        index for index, score in enumerate(numeric)
        if score >= 0.6
        and index not in {position, part, description}
        and index > description
        and duplicate_ratio(index, position) < 0.8
    ]
    if quantity_candidates:
        headers[quantity_candidates[0]] = "QTY"
    material_candidates = [
        index for index, score in enumerate(prose)
        if score >= 0.35
        and index not in {
            position, part, description, *drawing_candidates, *quantity_candidates
        }
        and index > description
    ]
    if material_candidates:
        headers[material_candidates[0]] = "MATERIAL"
    return headers


def rows_to_dicts(table: list[list[str]], expected_headers: list[str] | None = None) -> tuple[list[dict], list[str]]:
    """Convert a detected table into concept-keyed rows."""
    if not table or len(table) < 2:
        return [], []
    if expected_headers:
        headers, unmatched = normalize_header_row(expected_headers)
        header_start, header_end, headerless = 0, 1, False
    else:
        header_start, header_end, headers, unmatched, headerless = _detect_header_span(table)

    known = set(HEADER_ALIASES)

    def aligned_header_cells(values: list[str]) -> int:
        normalized = [normalize_header(str(value)) for value in values]
        return sum(
            index < len(headers) and value == headers[index] and value in known
            for index, value in enumerate(normalized)
        )

    trailing_rows = table[header_end:]
    trailing_only_repeats = bool(trailing_rows) and all(
        not any(str(value).strip() for value in row) or aligned_header_cells(row) >= 2
        for row in trailing_rows
    )
    # Some engineering drawing tables print their column headings below the
    # data, occasionally repeated twice. Parse the rows above that footer.
    data_rows = (
        table[:header_start]
        if header_start > 0 and (header_end == len(table) or trailing_only_repeats)
        else trailing_rows
    )

    # Resolve an unknown quantity heading from column behaviour, not from a
    # document-specific word. This covers damaged/foreign headers when the
    # column contains small integer counts (optionally suffixed by SET/PCS),
    # while rejecting a duplicated position column.
    if "QTY" not in headers and "POSITION_NUMBER" in headers:
        position_index = headers.index("POSITION_NUMBER")
        inferred_unknowns: set[str] = set()
        quantity_candidates: list[tuple[float, int]] = []
        for index, header in enumerate(headers):
            if header in known or not header or index == position_index:
                continue
            pairs = [
                (str(row[index]).strip(), str(row[position_index]).strip())
                for row in data_rows
                if index < len(row) and position_index < len(row)
                and str(row[index]).strip()
            ]
            if not pairs:
                continue
            count_ratio = sum(
                bool(re.fullmatch(r"\d{1,4}(?:\s*(?:SETS?|PCS?))?", value, re.IGNORECASE))
                for value, _ in pairs
            ) / len(pairs)
            duplicate_ratio = sum(
                bool(position) and value.casefold() == position.casefold()
                for value, position in pairs
            ) / len(pairs)
            if count_ratio >= 0.8 and duplicate_ratio < 0.8:
                quantity_candidates.append((count_ratio, index))
        if quantity_candidates:
            _, quantity_index = max(quantity_candidates, key=lambda item: (item[0], item[1]))
            inferred_unknowns.add(headers[quantity_index])
            headers[quantity_index] = "QTY"
            unmatched = [
                raw for raw in unmatched
                if normalize_header(str(raw)) not in inferred_unknowns
            ]

    # Resolve common multi-level duplicate headings without throwing away a
    # column.  Example: "Denomination" + "Denomination Spare parts".
    header_text = [
        _normal_form(" ".join(str(table[row][column]) for row in range(header_start, header_end) if column < len(table[row])))
        for column in range(max(map(len, table)))
    ] if header_end > header_start else ["" for _ in headers]
    description_columns = [index for index, key in enumerate(headers) if key == "DESCRIPTION"]
    if len(description_columns) > 1:
        spare_columns = [index for index in description_columns if "SPARE" in header_text[index]]
        keep = spare_columns[-1] if spare_columns else max(
            description_columns,
            key=lambda index: sum(index < len(row) and bool(str(row[index]).strip()) for row in data_rows),
        )
        for index in description_columns:
            if index != keep:
                headers[index] = "ADDITIONAL_DESCRIPTION"
    position_columns = [index for index, key in enumerate(headers) if key == "POSITION_NUMBER"]
    if len(position_columns) > 1:
        keep = max(
            position_columns,
            key=lambda index: sum(index < len(row) and bool(str(row[index]).strip()) for row in data_rows),
        )
        for index in position_columns:
            if index != keep:
                headers[index] = "INDEX_NUMBER"
    part_columns = [index for index, key in enumerate(headers) if key == "PART_NUMBER"]
    if len(part_columns) > 1:
        def part_score(index: int) -> tuple[float, int]:
            values = [
                str(row[index]).strip()
                for row in data_rows
                if index < len(row) and str(row[index]).strip()
            ]
            if not values:
                return (0.0, index)
            code_like = sum(
                bool(re.search(r"[A-Za-z]", value))
                or (bool(re.search(r"\d", value)) and bool(re.search(r"[-./]", value)))
                for value in values
            ) / len(values)
            pure_numeric = sum(bool(re.fullmatch(r"\d{1,5}", value)) for value in values) / len(values)
            return (code_like - pure_numeric, index)

        keep = max(part_columns, key=part_score)
        for index in part_columns:
            if index != keep:
                headers[index] = f"UNMAPPED_COLUMN_{index + 1}"

    rows: list[dict] = []
    for values in data_rows:
        if not any(str(value).strip() for value in values):
            continue
        # Repeated headers are common at page breaks.
        aligned_matches = aligned_header_cells(values)
        if aligned_matches >= max(2, len([h for h in headers if h in known]) // 2):
            continue
        row: dict[str, str] = {}
        for index, value in enumerate(values):
            value = str(value).strip()
            if not value:
                continue
            key = headers[index] if index < len(headers) and headers[index] else f"UNMAPPED_COLUMN_{index + 1}"
            if key in row and row[key].casefold() == value.casefold():
                continue
            row[key] = f"{row[key]} {value}".strip() if key in row else value
        if headerless and not row.get("POSITION_NUMBER") and not re.search(r"\d", row.get("PART_NUMBER", "")):
            continue
        if row:
            rows.append(row)
    # Engineering drawing tables often print one merged drawing number only
    # once—sometimes in the final source row. A single unique value is table
    # context and therefore applies to every item in that table.
    drawing_values = list(dict.fromkeys(
        row["DRAWING_NUMBER"]
        for row in rows
        if row.get("DRAWING_NUMBER")
    ))
    if len(drawing_values) == 1:
        for row in rows:
            row.setdefault("DRAWING_NUMBER", drawing_values[0])
    return rows, unmatched


# Kept for compatibility with the current Streamlit app and older callers.
PARTS_LIST_HEADERS = ["DEVICE", "QTY", "DESCRIPTION", "NAV_NUMBER", "MANUFACTURER", "PART_NUMBER", "TYPE_NUMBER", "PAGE"]
HEADER_SYNONYMS = HEADER_ALIASES


def extract_page_regions(textract_response: dict, top_ratio: float = 0.22, bottom_ratio: float = 0.18) -> dict[str, list[str]]:
    """Return geometrically ordered top/body/bottom LINE text.

    Manufacturer/model commonly live above a parts table while drawing number
    and sheet metadata live in a bottom title block, so table cells alone are
    insufficient.
    """
    regions = {"top": [], "body": [], "bottom": []}
    lines = []
    for block in textract_response.get("Blocks", []):
        if block.get("BlockType") != "LINE" or not block.get("Text"):
            continue
        box = block.get("Geometry", {}).get("BoundingBox", {})
        lines.append((block.get("Page", 1), box.get("Top", 0.5), box.get("Left", 0.0), block["Text"].strip()))
    for _, top, _, value in sorted(lines):
        region = "top" if top <= top_ratio else "bottom" if top >= 1 - bottom_ratio else "body"
        regions[region].append(value)
    return regions


def infer_page_context(textract_response: dict) -> dict[str, str | list[str]]:
    """Extract only explicitly labelled context from page headers/title blocks."""
    regions = extract_page_regions(textract_response)
    context: dict[str, str | list[str]] = {
        "_top_lines": regions["top"],
        "_bottom_lines": regions["bottom"],
    }
    patterns = {
        "MANUFACTURER": re.compile(
            r"(?i)^(?:manufacturer(?:\s+name)?|maker(?:\s+['â€™]?s)?(?:\s+name)?|make|mfr)"
            r"\s*[:.\-]?\s*(.*)$"
        ),
        "MODEL": re.compile(r"(?i)^(?:model|model\s*no|model\s*number)\s*[:.\-]?\s*(.*)$"),
        "SUBCOMPONENT": re.compile(r"(?i)^(?:(?:drawing|drwg|dwg|drg)\s*name|title|assembly|description|component|benennung\s*(?:/|\s+)\s*designation)\s*[:.\-]?\s*(.*)$"),
        "DRAWING_NUMBER": re.compile(
            r"(?i)^(?:(?:drawing|drwg|dwg|drg)\s*(?:no|number)\.?|"
            r"(?:data\s*sheet|ident)(?:\s*(?:no|number)\.?)?|"
            r"zeichn(?:ung)?\s*(?:/|\s+)?(?:drg\s*)?(?:nr|no)\.?)"
            r"\s*[:.\-]?\s*(.*)$"
        ),
        "COMPONENT": re.compile(r"(?i)^(?:system|equipment)\s*[:.\-]?\s*(.*)$"),
    }

    line_blocks = []
    for block in textract_response.get("Blocks", []):
        if block.get("BlockType") != "LINE" or not block.get("Text"):
            continue
        box = block.get("Geometry", {}).get("BoundingBox", {})
        top, left = box.get("Top", 0.5), box.get("Left", 0.0)
        if top <= 0.22 or top >= 0.72:
            line_blocks.append({
                "text": block["Text"].strip(), "top": top, "left": left,
                "width": box.get("Width", 0.0), "height": box.get("Height", 0.01),
            })

    def is_label(text: str) -> bool:
        return any(pattern.match(text.strip()) for pattern in patterns.values())

    def clean_context_value(field: str, value: object) -> str:
        text = re.sub(r"\s+", " ", str(value or "")).strip(" :.-()")
        normalized = re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()
        noise = {
            "", "date", "description", "remarks", "address", "name", "s name",
            "maker s name", "maker s name address", "approved", "checked", "drawn",
            "scale", "order", "item", "rev no", "projection",
        }
        if normalized in noise:
            return ""
        if field in {"COMPONENT", "MANUFACTURER"} and not re.search(
            r"[A-Za-z]{3,}", text
        ):
            return ""
        return text

    for line in line_blocks:
        for field, pattern in patterns.items():
            if field in context:
                continue
            match = pattern.match(line["text"])
            if not match:
                continue
            if (
                field == "SUBCOMPONENT"
                and line["top"] < 0.70
                and re.match(r"(?i)^description\b", line["text"])
            ):
                # Revision-table DESCRIPTION/DATE is administrative, not the
                # equipment title from the drawing title block.
                continue
            value = clean_context_value(field, match.group(1))
            if not value:
                title_block_label = field in {"SUBCOMPONENT", "DRAWING_NUMBER"} and bool(
                    re.search(r"(?i)\b(?:benennung|zeichn)", line["text"])
                )
                candidates = []
                for candidate in line_blocks:
                    if candidate is line or is_label(candidate["text"]):
                        continue
                    candidate_value = clean_context_value(field, candidate["text"])
                    if not candidate_value:
                        continue
                    same_row = abs(candidate["top"] - line["top"]) <= max(0.015, line["height"] * 1.5)
                    right = candidate["left"] >= line["left"] + line["width"] * 0.7
                    below_delta = candidate["top"] - line["top"]
                    below = (
                        0 < below_delta <= 0.08
                        and abs(candidate["left"] - line["left"]) <= 0.18
                        and (not title_block_label or candidate["left"] >= line["left"] - 0.02)
                    )
                    if same_row and right and not title_block_label:
                        score = abs(candidate["top"] - line["top"]) + max(0, candidate["left"] - line["left"] - line["width"])
                    elif below:
                        score = below_delta * 4 + abs(candidate["left"] - line["left"])
                    else:
                        continue
                    candidates.append((score, candidate))
                if candidates:
                    _, selected = min(candidates, key=lambda item: item[0])
                    parts = [clean_context_value(field, selected["text"])]
                    continuation = [
                        candidate for candidate in line_blocks
                        if candidate is not selected
                        and field != "DRAWING_NUMBER"
                        and 0 < candidate["top"] - selected["top"] <= 0.035
                        and abs(candidate["left"] - selected["left"]) <= 0.05
                        and not is_label(candidate["text"])
                    ]
                    if continuation:
                        continuation_value = clean_context_value(
                            field,
                            min(continuation, key=lambda item: item["top"])["text"],
                        )
                        if continuation_value:
                            parts.append(continuation_value)
                    value = clean_context_value(field, " ".join(parts))
            if value:
                context[field] = value

    # Common cover/title pages place the equipment title immediately above a
    # "list of spare parts" caption, with the served assembly immediately
    # below it. This is layout-based and independent of manufacturer/manual.
    ordered_bottom = sorted(
        (line for line in line_blocks if line["top"] >= 0.70),
        key=lambda item: (item["top"], item["left"]),
    )
    for index, line in enumerate(ordered_bottom):
        if not re.search(r"(?i)\b(?:list\s+of\s+)?spare\s+parts?\b", line["text"]):
            continue
        preceding = [
            candidate for candidate in ordered_bottom[:index]
            if 0 < line["top"] - candidate["top"] <= 0.06
            and abs(candidate["left"] - line["left"]) <= 0.15
            and re.search(r"[A-Za-z]{3,}", candidate["text"])
            and not is_label(candidate["text"])
            and not re.fullmatch(r"(?i)[A-Z]{1,5}[\s-]*\d[\w\s./-]*", candidate["text"])
        ]
        following = [
            candidate for candidate in ordered_bottom[index + 1:]
            if 0 < candidate["top"] - line["top"] <= 0.04
            and abs(candidate["left"] - line["left"]) <= 0.15
            and re.search(r"[A-Za-z]{3,}", candidate["text"])
            and not is_label(candidate["text"])
        ]
        if preceding:
            component = clean_context_value("COMPONENT", preceding[-1]["text"])
            if component:
                context["COMPONENT"] = component
        if following:
            subcomponent = clean_context_value("SUBCOMPONENT", following[0]["text"])
            if subcomponent:
                context["SUBCOMPONENT"] = subcomponent
        break

    # If no explicit maker label survived OCR, accept a legal company name in
    # the bottom title block and join its immediately preceding continuation.
    if not context.get("MANUFACTURER"):
        company_lines = [
            (index, line) for index, line in enumerate(ordered_bottom)
            if re.search(
                r"(?i)\b(?:co\.?\s*,?\s*ltd\.?|corporation|corp\.?|inc\.?|limited|gmbh|s\.a\.)\b",
                line["text"],
            )
        ]
        if company_lines:
            index, company = company_lines[-1]
            parts = []
            previous_candidates = [
                candidate for candidate in ordered_bottom[:index]
                if 0 < company["top"] - candidate["top"] <= 0.035
                and abs(company["left"] - candidate["left"]) <= 0.20
                and not is_label(candidate["text"])
                and re.search(r"[A-Za-z]{3,}", candidate["text"])
            ]
            if previous_candidates:
                parts.append(previous_candidates[-1]["text"])
            parts.append(company["text"])
            manufacturer = clean_context_value("MANUFACTURER", " ".join(parts))
            if manufacturer:
                context["MANUFACTURER"] = manufacturer
    designation = str(context.get("SUBCOMPONENT", "")).strip()
    if designation:
        model_match = re.match(r"(?i)^([A-Z]\s*\d+(?:\s*/\s*\d+)?)\s+(.+)$", designation)
        if model_match:
            context.setdefault("MODEL", re.sub(r"\s+", " ", model_match.group(1)).strip())
            designation = model_match.group(2)
        designation = prefer_english_bilingual_text(designation)
        context["SUBCOMPONENT"] = designation
        context.setdefault("COMPONENT", designation)
    return context


def is_data_sheet_context(context: dict) -> bool:
    lines = [*context.get("_top_lines", []), *context.get("_bottom_lines", [])]
    return any(re.search(r"(?i)\bdata\s*sheet\b", str(line)) for line in lines)


def is_drawing_context(context: dict) -> bool:
    lines = [*context.get("_top_lines", []), *context.get("_bottom_lines", [])]
    return any(re.search(r"(?i)\b(?:drawing|drwg|dwg|drg)\s*name\b", str(line)) for line in lines)


def context_summary_row(context: dict, source_page: int | str) -> dict | None:
    description = str(context.get("SUBCOMPONENT", "")).strip()
    if not description:
        return None
    return {
        "COMPONENT": str(context.get("COMPONENT", "")),
        "SUBCOMPONENT": description,
        "DESCRIPTION": description,
        "DRAWING_NUMBER": str(context.get("DRAWING_NUMBER", "")),
        "SOURCE_PAGE": str(source_page),
    }


def select_parts_tables(tables: list[list[list[str]]]) -> list[list[list[str]]]:
    """Prefer explicit spare-parts tables when a page also has parent indexes."""
    explicit = [
        table for table in tables
        if any(
            re.search(r"(?i)\b(?:spare\s+parts?|parts?\s+list|stueckliste|stückliste)\b", str(cell))
            for row in table[:4]
            for cell in row
        )
    ]
    structured = []
    for table in explicit:
        _, _, _, concepts, _, _ = detect_header_details(table)
        if "DESCRIPTION" in concepts and any(
            concept in concepts for concept in ("POSITION_NUMBER", "PART_NUMBER", "QTY")
        ):
            structured.append(table)
    return structured or explicit or tables
