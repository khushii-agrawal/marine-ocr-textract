"""Canonical extraction concepts and the 21-column output schema."""

import re
from collections.abc import Iterable, Mapping


def looks_like_size_dimension(value: str | None) -> bool:
    """Return True for unambiguous size/thread/diameter expressions."""
    text = re.sub(r"\s+", "", str(value or "")).strip()
    if not text:
        return False
    unit = r"(?:mm|cm|m|in|inch|inches|\")?"
    patterns = (
        rf"DN\d+(?:\.\d+)?{unit}",
        rf"[ΦφØø⌀]\d+(?:\.\d+)?{unit}",
        rf"\d+(?:\.\d+)?[xX×]\d+(?:\.\d+)?(?:[xX×]\d+(?:\.\d+)?)?{unit}",
        rf"M\d+(?:\.\d+)?[xX×]\d+(?:\.\d+)?{unit}",
    )
    return any(re.fullmatch(pattern, text, flags=re.IGNORECASE) for pattern in patterns)


def extracted_pdf_name_for(sub_component_name: str | None) -> str:
    """Build the required extracted PDF filename from the final sub-component."""
    name = re.sub(r"\s+", " ", str(sub_component_name or "")).strip()
    if not name:
        return ""
    name = re.sub(r"(?i)\.pdf$", "", name).strip()
    return f"{name}.pdf" if name else ""


def component_name_from_manual(manual_pdf_name: str | None) -> str:
    """Use a human-readable manual filename as last-resort equipment context."""
    name = re.sub(r"(?i)\.pdf$", "", str(manual_pdf_name or "")).strip()
    name = re.sub(r"[_]+", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .-_")
    if not name or not re.search(r"[A-Za-z]{3,}", name):
        return ""
    # Content hashes and purely administrative names are not equipment names.
    if re.fullmatch(r"[0-9a-f]{16,}", name, flags=re.IGNORECASE):
        return ""
    if name.casefold() in {"manual", "document", "scan", "scanned document", "untitled"}:
        return ""
    return name


def filename_fallback_record_pages(
    rows: Iterable[Mapping[str, object]],
    *,
    explicit_context_by_page: Mapping[str, bool],
    manual_pdf_name: str,
) -> list[str]:
    """List genuine record pages whose equipment context is filename-only."""
    fallback = " ".join(
        component_name_from_manual(manual_pdf_name).casefold().split()
    )
    if not fallback:
        return []
    pages = {
        str(row.get("Page No", ""))
        for row in rows
        if row.get("Name Of Spare")
        and not explicit_context_by_page.get(str(row.get("Page No", "")), False)
        and " ".join(
            str(row.get("Component Name") or "").casefold().split()
        ) == fallback
    }
    return sorted(
        filter(None, pages),
        key=lambda value: (
            not value.isdigit(),
            int(value) if value.isdigit() else value,
        ),
    )


_COMMON_ENGLISH_SPARE_SUFFIXES = (
    "intermediate piece", "distributor bolt", "expansion shim", "hexagon bolt",
    "clamping ring", "central shim", "spring pack", "disc spring", "side plate",
    "o-ring", "0-ring", "inner star", "innerstar", "flange",
)


def prefer_english_bilingual_text(value: str | None) -> str:
    """Select an explicit English half from common bilingual OCR text.

    Textract sometimes drops the printed slash, so a conservative technical
    suffix fallback handles strings such as ``Federpaket spring pack``.
    Gemini remains responsible for general translation.
    """
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    separated = re.split(r"\s+/\s+", text)
    if len(separated) > 1 and re.search(r"[A-Za-z]", separated[-1]):
        return separated[-1].strip()
    folded = text.casefold()
    for phrase in sorted(_COMMON_ENGLISH_SPARE_SUFFIXES, key=len, reverse=True):
        if folded.endswith(phrase) and len(text) > len(phrase):
            return text[-len(phrase):]
    return text

TEMPLATE_COLUMNS = (
    "Component Name",
    "Sub Component Name",
    "Manufacturer",
    "Model",
    "Name Of Spare",
    "MfgPart No",
    "Drwg.No",
    "Pos. No.",
    "Size & Dimension",
    "Material",
    "Remarks",
    "Other details if any",
    "Page No",
    "Manual Pdf Name",
    "Referance No 1",
    "UOM",
    "Extracted Pdf name if required",
    "Drawing Page Without Pos.No",
    "Drawing Page With Pos.No",
    "Colour Identification",
    "Component Linking",
)


# These are intermediate concepts, not Excel column names.  Keeping concepts
# separate from the output schema lets one parser support electrical lists,
# illustrated parts catalogues, packing lists, and drawing material lists.
HEADER_ALIASES = {
    "COMPONENT": (
        "component", "component name", "equipment", "equipment name", "system",
        "system name", "main component",
    ),
    "SUBCOMPONENT": (
        "sub component", "subcomponent", "sub assembly", "subassembly",
        "assembly", "section", "unit name",
    ),
    "MANUFACTURER": (
        "manufacturer", "manufacturer name", "manufactured by", "maker",
        "maker name", "make", "mfr", "mfg", "supplier", "vendor", "brand",
    ),
    "MODEL": (
        "model", "model no", "model number", "equipment model",
    ),
    "DESCRIPTION": (
        "description", "item description", "part description", "description of part",
        "name", "part name", "name of part", "name of spare", "spare parts name",
        "spare part", "designation", "denomination", "article description",
        "material description", "component description", "nomenclature",
        "desori pti on",
    ),
    "PART_NUMBER": (
        "part number", "part no", "part nr", "part num", "part", "p n", "pn",
        "mfg part no", "manufacturer part no", "maker part no", "article no",
        "article number", "ordering no", "order no", "order number", "catalog no",
        "catalogue no", "stock no", "stock code", "ident no", "ident number", "identification no",
    ),
    "DRAWING_NUMBER": (
        "drawing number", "drawing no", "drwg no", "dwg no", "drg no", "drawing",
        "dwg", "drwg", "figure no", "figure number", "plate no", "plate number",
        "illustration no", "dwg ds no", "data sheet", "data sheet no", "datasheet",
    ),
    "POSITION_NUMBER": (
        "position number", "position no", "position", "pos no", "pos number", "pos",
        "item no", "item number", "item", "index no", "index", "key no", "key",
        "reference no", "ref no", "reference", "callout no", "no", "number",
        "mark", "marks", "mark no", "mark number",
    ),
    "SIZE_DIMENSION": (
        "size dimension", "size dimensions", "size and dimension", "size", "dimension",
        "dimensions", "specification", "specifications", "rating", "capacity",
    ),
    "MATERIAL": (
        "material", "material specification", "material spec", "material grade", "matl", "mat l",
    ),
    "REMARKS": (
        "remark", "remarks", "note", "notes", "comment", "comments",
    ),
    "OTHER_DETAILS": (
        "other details", "details", "additional details", "technical data",
        "characteristics", "spec", "information",
    ),
    "PAGE": (
        "page", "page no", "page number", "sheet", "sheet no", "sheet number",
    ),
    "REFERENCE": (
        "reference no 1", "reference number 1", "reference 1", "ref 1",
    ),
    "UOM": (
        "uom", "u o m", "unit", "unit of measure", "units",
    ),
    "QTY": (
        "qty", "quantity", "q ty", "qnty", "no off", "number off", "nos",
        "pcs", "pieces", "anzahl", "anzahl number",
    ),
    "DEVICE": (
        "device", "device no", "device number", "tag", "tag no", "tag number",
    ),
    "NAV_NUMBER": (
        "nav number", "nav no", "nav", "navision number", "navision no",
    ),
    "TYPE_NUMBER": (
        "type number", "type no", "type", "model type", "catalog type",
    ),
    "CODE_NUMBER": (
        "code no", "code number", "code",
    ),
    "EXTRACTED_PDF": (
        "extracted pdf name", "extracted pdf", "output pdf", "pdf name",
    ),
}


IDENTITY_CONCEPTS = {
    "DESCRIPTION", "PART_NUMBER", "DRAWING_NUMBER", "POSITION_NUMBER", "DEVICE",
}


# Boundary between manufacturer-facing/canonical names and the parser's
# layout-neutral concepts. Gemini is allowed to choose only a canonical field;
# row parsing continues to operate on these deterministic concepts.
CANONICAL_TO_CONCEPT = {
    "Component Name": "COMPONENT",
    "Sub Component Name": "SUBCOMPONENT",
    "Manufacturer": "MANUFACTURER",
    "Model": "MODEL",
    "Name Of Spare": "DESCRIPTION",
    "MfgPart No": "PART_NUMBER",
    "Drwg.No": "DRAWING_NUMBER",
    "Pos. No.": "POSITION_NUMBER",
    "Size & Dimension": "SIZE_DIMENSION",
    "Material": "MATERIAL",
    "Remarks": "REMARKS",
    "Other details if any": "OTHER_DETAILS",
    "Page No": "PAGE",
    "Manual Pdf Name": "MANUAL_PDF",
    "Referance No 1": "REFERENCE",
    "UOM": "UOM",
    "Extracted Pdf name if required": "EXTRACTED_PDF",
    "Drawing Page Without Pos.No": "DRAWING_WITHOUT_POSITION",
    "Drawing Page With Pos.No": "DRAWING_WITH_POSITION",
    "Colour Identification": "COLOUR_IDENTIFICATION",
    "Component Linking": "COMPONENT_LINKING",
}

CONCEPT_TO_CANONICAL = {concept: field for field, concept in CANONICAL_TO_CONCEPT.items()}
