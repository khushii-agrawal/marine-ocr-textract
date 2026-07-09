"""Map manufacturer-neutral OCR rows into the fixed 21-column template."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping

from core.schema import (
    TEMPLATE_COLUMNS,
    component_name_from_manual,
    extracted_pdf_name_for,
    looks_like_size_dimension,
    prefer_english_bilingual_text,
)


def _clean(value) -> str:
    if value is None:
        return ""
    cleaned = re.sub(r"\s+", " ", str(value)).strip()
    return "" if cleaned.casefold() in {"nan", "none", "null"} else cleaned


def _first(row: Mapping, *keys: str) -> str:
    for key in keys:
        value = _clean(row.get(key))
        if value:
            return value
    return ""


def _append_detail(parts: list[str], label: str, value: str) -> None:
    value = _clean(value)
    if not value:
        return
    rendered = f"{label}: {value}" if label else value
    if rendered.casefold() not in {part.casefold() for part in parts}:
        parts.append(rendered)


def _merge_values(left: str, right: str) -> str:
    values = []
    for value in (left, right):
        for item in value.split("\\"):
            item = _clean(item)
            if item and item.casefold() not in {existing.casefold() for existing in values}:
                values.append(item)
    return "\\".join(values)


def _clean_identifier(value: str) -> str:
    value = _clean(value)
    if value.casefold() in {"-", "--", "n/a", "na", "none"}:
        return ""
    value = re.sub(r"\s*/{1,}\s*", "/", value)
    return re.sub(r"\s*-\s*", "-", value)


_OCR_TECHNICAL_REPAIRS = (
    (r"\b0\s*RING\b", "O-RING"),
    (r"\bRETAI\s+N\s+NG\s+RI\s+NG\b", "RETAINING RING"),
    (r"\bO\s*RI\s*NG\b", "O-RING"),
    (r"\bE\s+RING\b", "E-RING"),
    (r"\bSNAP\s+RI\s+NG\b", "SNAP RING"),
    (r"\bSPRI\s+NG\s+PI\s+N\b", "SPRING PIN"),
    (r"\bROLLER\s+BEARI\s+NG\b", "ROLLER BEARING"),
    (r"\bCAMBEARI\s+NG\b", "CAM BEARING"),
    (r"\bBEARI\s+NG\b", "BEARING"),
    (r"\bSPRI\s+NG\b", "SPRING"),
    (r"\bRELI\s+EF\b", "RELIEF"),
    (r"\bCYLI\s+NDER\b", "CYLINDER"),
    (r"\bCOUPLI\s+NG\b", "COUPLING"),
    (r"\bRETAI\s+NER\b", "RETAINER"),
    (r"\bSUCTI\s+ON\b", "SUCTION"),
    (r"\bSYNTHETI\s+C\b", "SYNTHETIC"),
    (r"\bSPECI\s+AL\b", "SPECIAL"),
    (r"\bORI\s+FI\s+CE\b", "ORIFICE"),
    (r"\bSCREWRI\s+VET\b", "SCREW RIVET"),
    (r"\bI\s+NDI\s+CATOR\b", "INDICATOR"),
    (r"\bOLDHAMIS\b", "OLDHAM"),
    (r"\bCAST\s+(?:I\s+)?RON\b", "CAST IRON"),
    (r"\bAI\s+R\b", "AIR"),
    (r"\bDRI\s+VE\b", "DRIVE"),
    (r"\bSOLI\s+D\b", "SOLID"),
    (r"\bCASI\s+NG\b", "CASING"),
    (r"\bPI\s+STON\b", "PISTON"),
    (r"\bLI\s+NK\b", "LINK"),
    (r"\bPI\s+N\b", "PIN"),
    (r"\bH\s+NGE\b", "HINGE"),
    (r"\bUN\s+ON\b", "UNION"),
    (r"\bV\s*RING\b", "V-RING"),
)


def repair_ocr_technical_text(value: str) -> str:
    """Repair recurring wide-letter OCR splits without touching identifiers."""
    repaired = _clean(value)
    repaired = re.sub(r"\baL\s+SEAL\b", "OIL SEAL", repaired)
    for pattern, replacement in _OCR_TECHNICAL_REPAIRS:
        repaired = re.sub(pattern, replacement, repaired, flags=re.IGNORECASE)
    return _clean(repaired)


def _english_script_only(value: str) -> str:
    """Remove foreign-script words while retaining English and part symbols."""
    value = value.replace("\u03a6", " DIA ").replace("\u03c6", " DIA ").replace("\u00d8", " DIA ")
    kept = []
    for character in value:
        if not character.isalpha():
            kept.append(character)
            continue
        unicode_name = unicodedata.name(character, "")
        kept.append(character if character.isascii() or "LATIN" in unicode_name else " ")
    return _clean("".join(kept))


def _sanitize_spare_name(value: str) -> str:
    value = repair_ocr_technical_text(value)
    value = prefer_english_bilingual_text(value)
    value = re.sub(r"(?i)^0-ring$", "O-ring", value)
    value = _english_script_only(_clean(value)).strip(" |;_")
    # Item numbers, drawing marks, and adjacent bilingual glyphs often leak
    # into the beginning of the English description. Consume noise tokens
    # until the first plausible technical word/acronym.
    acronym_allowlist = {
        "AC", "DC", "LED", "LCD", "PCB", "PLC", "CPU", "HFO", "MGO", "LO",
        "LT", "HT", "CO2", "SS", "NBR", "EPDM", "OEM", "DIN", "ABS", "PVC",
        "UPS", "UV", "IR", "RF", "HP", "LP", "ME", "AE", "SW", "FW", "CW",
        "NRV", "MCB", "MCCB", "RTD", "VFD", "PAC", "HVAC",
    }
    noise_words = {
        "A", "E", "I", "X", "THE", "BE", "EL", "EXE", "IT", "TR", "NN",
        "KT", "EIT", "KE", "KEL",
    }
    tokens = value.split()
    while len(tokens) > 1:
        raw = tokens[0]
        ascii_token = re.sub(r"[^A-Za-z0-9]", "", raw)
        upper = ascii_token.upper()
        has_non_ascii_letters = any(character.isalpha() and not character.isascii() for character in raw)
        noisy = (
            not ascii_token
            or ascii_token.isdigit()
            or has_non_ascii_letters
            or bool(re.fullmatch(r"[IVX]{1,5}", upper))
            or upper in noise_words
            or (
                len(upper) <= 2
                and upper not in acronym_allowlist
                and not any(character.islower() for character in raw)
            )
        )
        if not noisy or upper in acronym_allowlist:
            break
        tokens.pop(0)
    value = " ".join(tokens)
    value = re.sub(r"^[\]\[(){}#*&+,:;.!?\-]+\s*", "", value)
    return value.strip()


def _is_valid_spare_name(value: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()
    if not normalized or len(normalized) < 2:
        return False
    if not re.search(r"[A-Za-z]{2,}", value):
        return False
    if re.fullmatch(
        r"(?:[a-z0-9]{1,5}\s+)?(?:main equipment|accessories|installation materials|spare part|tools?)",
        normalized,
    ):
        return False
    if re.search(r"\b(?:dwg|drg|drwg|drawing)\s*(?:no|number)\b|\bqty\b$", normalized):
        return False
    if re.search(
        r"\b(?:deleted|not applicable|reserved|remark mod|updated)\b|^replace (?:for|by)\b",
        normalized,
    ):
        return False
    if normalized in {"name", "parameter table", "gb cb"}:
        return False
    if normalized in {
        "revision", "revisions", "maker s name", "maker s name address",
        "name address", "plan record",
    } or re.search(r"\bmaker\s+s\s+name(?:\s+address)?\b", normalized):
        return False
    if re.search(r"\b(?:system\s*)?princip(?:le|al)\s+drawing\b|^standard for matching flanges$", normalized):
        return False
    return True


def group_parts_list_rows(rows: Iterable[Mapping]) -> list[dict]:
    """Join continuation lines and remove only genuinely duplicate parts.

    A row is treated as a continuation only when it has no part/drawing/position/
    device identity.  This avoids the old, dangerous behaviour of grouping every
    equal description into one part.
    """
    grouped: list[dict] = []
    carry_fields = ("MANUFACTURER", "MODEL", "DRAWING_NUMBER", "COMPONENT", "SUBCOMPONENT")
    identity_fields = (
        "PART_NUMBER", "POSITION_NUMBER", "DEVICE", "NAV_NUMBER", "MODEL",
        "TYPE_NUMBER", "CODE_NUMBER", "DRAWING_NUMBER", "QTY", "INDEX_NUMBER",
    )
    section = ""
    equipment_model = ""

    for source in rows:
        row = {str(k): _clean(v) for k, v in source.items() if _clean(v)}
        if not row:
            continue

        # Merged section rows such as "2 Accessories" or "3 Spare part" are
        # hierarchy, not spare records.
        descriptive = row.get("DESCRIPTION", "")
        if re.search(r"(?i)^\s*(?:this\s+includes|includes)\s*:?\s*$", descriptive):
            continue
        section_text = _clean(f"{descriptive} {row.get('MODEL', '')} {row.get('TYPE_NUMBER', '')}")
        is_section_label = bool(re.search(
            r"(?i)\b(accessories|main equipment|spare parts?|tools?|section|assembly)\b",
            section_text,
        ))
        descriptive_normalized = descriptive.casefold()
        repeated_section_cells = sum(
            _clean(value).casefold() == descriptive_normalized
            for key, value in row.items()
            if key not in {"POSITION_NUMBER", "SOURCE_PAGE"}
        ) >= 2
        if is_section_label and row.get("POSITION_NUMBER") and (
            repeated_section_cells
            or not any(row.get(key) for key in ("PART_NUMBER", "CODE_NUMBER", "DRAWING_NUMBER", "QTY"))
        ):
            section = section_text
            continue
        if "main equipment" in section.casefold():
            equipment_model = row.get("MODEL") or row.get("TYPE_NUMBER") or equipment_model
            continue
        if section:
            row.setdefault("SECTION", section)
        if equipment_model:
            row.setdefault("EQUIPMENT_MODEL", equipment_model)

        has_identity = any(row.get(key) for key in identity_fields)
        description = row.get("DESCRIPTION", "")
        if (
            grouped
            and not has_identity
            and description
            and row.get("SOURCE_PAGE") == grouped[-1].get("SOURCE_PAGE")
        ):
            previous = grouped[-1]
            previous["DESCRIPTION"] = _clean(f"{previous.get('DESCRIPTION', '')} {description}")
            for key, value in row.items():
                if key == "DESCRIPTION":
                    continue
                previous[key] = _clean(f"{previous.get(key, '')} {value}")
            continue

        if grouped and row.get("SOURCE_PAGE") == grouped[-1].get("SOURCE_PAGE"):
            previous = grouped[-1]
            for field in carry_fields:
                if not row.get(field) and previous.get(field):
                    row[field] = previous[field]
        grouped.append(row)

    # Electrical lists repeat one spare for multiple DEVICE rows. Group only
    # this recognized layout and retain every device/NAV reference.
    electrical: list[dict] = []
    electrical_index: dict[tuple[str, ...], int] = {}
    for row in grouped:
        if row.get("DEVICE") or row.get("NAV_NUMBER"):
            key = tuple(row.get(field, "").casefold() for field in ("DESCRIPTION", "PART_NUMBER", "TYPE_NUMBER", "MANUFACTURER"))
            if row.get("DESCRIPTION") and key in electrical_index:
                existing = electrical[electrical_index[key]]
                for field in ("DEVICE", "NAV_NUMBER"):
                    existing[field] = _merge_values(existing.get(field, ""), row.get(field, ""))
                continue
            electrical_index[key] = len(electrical)
        electrical.append(row)

    deduplicated: list[dict] = []
    seen: set[tuple[str, ...]] = set()
    for row in electrical:
        key = tuple(
            row.get(field, "").casefold()
            for field in (
                "PART_NUMBER", "DRAWING_NUMBER", "POSITION_NUMBER", "DESCRIPTION",
                "PAGE", "DEVICE", "NAV_NUMBER", "MODEL", "TYPE_NUMBER", "CODE_NUMBER",
            )
        )
        if any(key) and key in seen:
            continue
        seen.add(key)
        deduplicated.append(row)
    return deduplicated


def map_to_template(
    rows: Iterable[Mapping],
    component_name: str = "",
    manual_pdf_name: str = "",
    source_page_no: str | int = "",
    *,
    sub_component_name: str = "",
    manufacturer_name: str = "",
    context: Mapping | None = None,
) -> list[dict]:
    """Return rows containing every template column in the correct order.

    ``context`` can supply any template column plus ``subcomponent_name``,
    ``manufacturer``, ``model``, and ``uom`` defaults. Extracted PDF name is
    always generated from the final sub-component.
    """
    context = dict(context or {})
    output: list[dict] = []

    for raw in rows:
        row = {str(k): _clean(v) for k, v in raw.items()}
        mapped = {column: "" for column in TEMPLATE_COLUMNS}

        user_component = _clean(component_name) or _clean(context.get("component_name"))
        user_sub_component = _clean(sub_component_name) or _clean(context.get("subcomponent_name"))
        mapped["Component Name"] = (
            user_component
            or _first(row, "COMPONENT")
            or _clean(context.get("Component Name"))
            or component_name_from_manual(manual_pdf_name)
        )
        mapped["Sub Component Name"] = user_sub_component or _first(row, "SUBCOMPONENT") or _clean(context.get("Sub Component Name")) or mapped["Component Name"]
        if mapped["Sub Component Name"] and not mapped["Component Name"]:
            mapped["Component Name"] = mapped["Sub Component Name"]
        user_manufacturer = _clean(manufacturer_name) or _clean(context.get("manufacturer"))
        mapped["Manufacturer"] = user_manufacturer or _first(row, "MANUFACTURER") or _clean(context.get("Manufacturer"))

        explicit_model = _first(row, "MODEL")
        type_number = _first(row, "TYPE_NUMBER")
        electrical_row = bool(_first(row, "DEVICE", "NAV_NUMBER"))
        context_model = _clean(context.get("model")) or _clean(context.get("Model")) or _first(row, "EQUIPMENT_MODEL")
        row_model_is_part = bool(explicit_model and not _first(row, "PART_NUMBER"))
        type_is_part = bool(type_number and (_first(row, "CODE_NUMBER") or electrical_row))
        mapped["Model"] = context_model or ("" if row_model_is_part or type_is_part else explicit_model or type_number)
        mapped["Name Of Spare"] = _first(row, "DESCRIPTION", "NAME")
        mapped["Name Of Spare"] = _sanitize_spare_name(mapped["Name Of Spare"])
        if electrical_row:
            mapped["MfgPart No"] = _clean_identifier(type_number or _first(row, "PART_NUMBER"))
        else:
            mapped["MfgPart No"] = _clean_identifier(_first(row, "PART_NUMBER") or (explicit_model if row_model_is_part else "") or (type_number if type_is_part else ""))
        mapped["Drwg.No"] = _clean_identifier(_first(row, "DRAWING_NUMBER", "CODE_NUMBER"))
        mapped["Pos. No."] = _first(row, "POSITION_NUMBER")
        mapped["Size & Dimension"] = _first(row, "SIZE_DIMENSION")
        mapped["Material"] = repair_ocr_technical_text(_first(row, "MATERIAL"))
        mapped["Remarks"] = _first(row, "REMARKS")

        details: list[str] = []
        _append_detail(details, "", _first(row, "OTHER_DETAILS"))
        _append_detail(details, "NAV.No", _first(row, "NAV_NUMBER"))
        _append_detail(details, "Device", _first(row, "DEVICE"))
        _append_detail(details, "Section", _first(row, "SECTION"))
        quantity = _first(row, "QTY")
        if context.get("preserve_quantity_in_details") and quantity and quantity.casefold() not in {"1", "1.0", "01", "one"}:
            _append_detail(details, "Qty", quantity)
        mapped["Other details if any"] = "\\".join(details)

        mapped["Page No"] = _clean(source_page_no) or _first(row, "SOURCE_PAGE") or _clean(context.get("Page No")) or _first(row, "PAGE")
        mapped["Manual Pdf Name"] = _clean(manual_pdf_name) or _clean(context.get("Manual Pdf Name"))
        mapped["Referance No 1"] = _first(row, "REFERENCE")
        if electrical_row and _first(row, "PART_NUMBER"):
            mapped["Referance No 1"] = mapped["Referance No 1"] or f"Model: {_first(row, 'PART_NUMBER')}"
        mapped["UOM"] = _first(row, "UOM") or _clean(context.get("uom")) or _clean(context.get("UOM")) or "Pcs"
        has_drawing = bool(mapped["Drwg.No"])
        has_position = bool(mapped["Pos. No."])
        if has_drawing and has_position:
            mapped["Drawing Page With Pos.No"] = "Yes"
        elif has_position:
            mapped["Drawing Page Without Pos.No"] = "Yes"
        elif electrical_row:
            mapped["Drawing Page Without Pos.No"] = "Yes"

        recognized = {
            "COMPONENT", "SUBCOMPONENT", "MANUFACTURER", "MODEL", "DESCRIPTION", "NAME",
            "PART_NUMBER", "TYPE_NUMBER", "CODE_NUMBER", "DRAWING_NUMBER", "POSITION_NUMBER",
            "SIZE_DIMENSION", "MATERIAL", "REMARKS", "OTHER_DETAILS", "PAGE", "REFERENCE",
            "UOM", "QTY", "DEVICE", "NAV_NUMBER", "EXTRACTED_PDF", "SECTION", "SOURCE_PAGE",
            "EQUIPMENT_MODEL",
        }
        for key, value in row.items():
            if key not in recognized and value:
                # Anonymous trailing columns are commonly foreign-language
                # translations. Raw OCR keeps them; English Excel does not.
                if key.startswith("UNMAPPED_COLUMN_") or key in {"ADDITIONAL_DESCRIPTION", "PARENT_DESCRIPTION"}:
                    continue
                label = key.replace("_", " ").title()
                _append_detail(details, label, value)
        mapped["Other details if any"] = "\\".join(details)

        for column in TEMPLATE_COLUMNS:
            if _clean(context.get(column)) and not mapped[column]:
                mapped[column] = _clean(context[column])
        mapped["Extracted Pdf name if required"] = extracted_pdf_name_for(
            mapped["Sub Component Name"]
        )
        # Apply this at the final boundary so row values, inferred values, and
        # context defaults are all subject to the same semantic invariant.
        if looks_like_size_dimension(mapped["MfgPart No"]):
            mapped["Size & Dimension"] = _merge_values(
                mapped["Size & Dimension"], mapped["MfgPart No"]
            )
            mapped["MfgPart No"] = ""
        same_name_and_part = (
            mapped["Name Of Spare"].casefold() == mapped["MfgPart No"].casefold()
            and not mapped["Pos. No."] and not mapped["Drwg.No"]
        )
        if _is_valid_spare_name(mapped["Name Of Spare"]) and not same_name_and_part:
            output.append(mapped)

    return output
