"""Vision-grounded page extraction with deterministic evidence checks."""

from __future__ import annotations

import json
import difflib
import os
import re
import unicodedata
from typing import Literal

from pydantic import Field, field_validator

from core.confidence_scorer import ConfidenceScorer
from core.gemini_client import GeminiClient
from core.response_validator import (
    CanonicalSpareRow,
    ConfidenceLevel,
    ContextInference,
    FieldConfidence,
    StrictModel,
)
from core.schema import component_name_from_manual
from core.table_parser import extract_tables, rows_to_dicts


def _nullable(value: object) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value))).strip()
    if text.casefold() in {"", "-", "--", "null", "none", "nan", "n/a", "na", "unknown"}:
        return None
    return text


def _evidence_key(value: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


def _noise_text(value: object) -> bool:
    raw = str(value or "").strip()
    text = re.sub(r"[^a-z0-9]+", " ", raw.casefold()).strip()
    if not text:
        return True
    if text in {
        "description", "remarks", "material", "mat l", "qty", "q ty", "part no",
        "drawing no", "change replacement", "replaced by ident no", "date", "approved",
        "a c e",
    }:
        return True
    if re.fullmatch(r"\d+\s*:\s*\d+", raw) or not re.sub(r"[\s*|\\/:.\-]", "", raw):
        return True
    return bool(re.search(
        r"\b(?:corrected|changed|added|deleted|revised|revision|cloud mark|specification)\b",
        text,
    ))


class GroundedContext(StrictModel):
    component_name: str | None = None
    sub_component_name: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    drawing_no: str | None = None
    evidence_line_ids: list[str] = Field(default_factory=list)

    _clean = field_validator(
        "component_name", "sub_component_name", "manufacturer", "model", "drawing_no",
        mode="before",
    )(_nullable)


class GroundedRecord(StrictModel):
    record_kind: Literal["item", "product_variant", "drawing_summary"] = "item"
    name_of_spare: str | None = None
    mfg_part_no: str | None = None
    drawing_no: str | None = None
    position_no: str | None = None
    size_dimension: str | None = None
    material: str | None = None
    remarks: str | None = None
    other_details: str | None = None
    uom: str | None = None
    evidence_line_ids: list[str] = Field(default_factory=list)

    _clean = field_validator(
        "name_of_spare", "mfg_part_no", "drawing_no", "position_no", "size_dimension",
        "material", "remarks", "other_details", "uom", mode="before",
    )(_nullable)


class IgnoredRegion(StrictModel):
    role: str = "other"
    reason: str = ""
    evidence_line_ids: list[str] = Field(default_factory=list)


class GroundedPageResponse(StrictModel):
    context: GroundedContext = Field(default_factory=GroundedContext)
    records: list[GroundedRecord] = Field(default_factory=list)
    ignored_regions: list[IgnoredRegion] = Field(default_factory=list)


class GroundedExtractionResult(StrictModel):
    rows: list[CanonicalSpareRow] = Field(default_factory=list)
    confidence: list[FieldConfidence] = Field(default_factory=list)
    context: GroundedContext = Field(default_factory=GroundedContext)
    context_only: bool = False
    page_role: Literal["records", "context_only", "ignore"] = "records"
    rejected_records: int = 0
    ignored_region_count: int = 0


class GroundedPageExtractor:
    """Ask Gemini to understand page roles, then accept only OCR-grounded records."""

    def __init__(self, gemini: GeminiClient) -> None:
        self.gemini = gemini

    def extract(
        self,
        textract_response: dict,
        *,
        source_page: int | str,
        manual_pdf_name: str = "",
        component_name: str = "",
        sub_component_name: str = "",
        manufacturer_name: str = "",
        document_bytes: bytes,
        document_mime_type: str = "application/pdf",
    ) -> GroundedExtractionResult:
        lines: list[dict[str, object]] = []
        line_text: dict[str, str] = {}
        for index, block in enumerate(textract_response.get("Blocks", []), start=1):
            if block.get("BlockType") != "LINE" or not str(block.get("Text", "")).strip():
                continue
            line_id = str(block.get("Id") or f"L{index:04d}")
            box = block.get("Geometry", {}).get("BoundingBox", {})
            text = str(block["Text"]).strip()
            line_text[line_id] = text
            lines.append({
                "id": line_id,
                "text": text,
                "top": round(float(box.get("Top", 0.0)), 5),
                "left": round(float(box.get("Left", 0.0)), 5),
                "width": round(float(box.get("Width", 0.0)), 5),
                "height": round(float(box.get("Height", 0.0)), 5),
            })
        if not lines:
            return GroundedExtractionResult()

        grounded_attempt_budget = max(
            1, int(os.getenv("GEMINI_GROUNDED_MAX_ATTEMPTS", "4"))
        )
        primary_model = str(getattr(self.gemini, "model", ""))
        fallback_model = str(getattr(self.gemini, "fallback_model", "") or "")
        has_distinct_fallback = bool(
            fallback_model and fallback_model != primary_model
        )
        # Split one total request budget across the primary and fallback. For
        # the default budget of four this gives two Lite calls, then two Flash
        # calls, while preserving an exact upper bound for odd budgets too.
        if has_distinct_fallback and grounded_attempt_budget > 1:
            model_attempts = [
                (grounded_attempt_budget + 1) // 2,
                grounded_attempt_budget // 2,
            ]
        else:
            model_attempts = [grounded_attempt_budget]
        generated = self.gemini.generate_structured(
            self._prompt(lines, source_page),
            GroundedPageResponse,
            document_bytes=document_bytes,
            document_mime_type=document_mime_type,
            max_output_tokens=max(
                8192, int(os.getenv("GEMINI_MAX_OUTPUT_TOKENS", "32768"))
            ),
            model_attempts=model_attempts,
            allow_model_fallback=(
                has_distinct_fallback and grounded_attempt_budget > 1
            ),
            fallback_on_failure=(
                has_distinct_fallback and grounded_attempt_budget > 1
            ),
            retry_on_failure=grounded_attempt_budget > len(model_attempts),
        )
        source_rows: list[dict[str, str]] = []
        for table in extract_tables(textract_response):
            parsed, _ = rows_to_dicts(table)
            source_rows.extend(parsed)
        return self._validate_and_enrich(
            generated,
            line_text,
            source_page=source_page,
            manual_pdf_name=manual_pdf_name,
            component_name=component_name,
            sub_component_name=sub_component_name,
            manufacturer_name=manufacturer_name,
            source_rows=source_rows,
        )

    @staticmethod
    def _prompt(lines: list[dict[str, object]], source_page: int | str) -> str:
        return (
            "You are an evidence-grounded extractor for marine engineering documents. Treat this as "
            "an open-set problem: the manufacturer, language, page design, table style, orientation, "
            "terminology, and number of logical tables are unknown. Do not rely on a manufacturer "
            "name, a fixed template, or an exact header vocabulary. Infer meaning from visual "
            "geometry, header-to-column alignment, repeated row structure, labels, and surrounding "
            "context.\n\n"
            "OBJECTIVE: Return only genuine orderable/identifiable item records or product variants. "
            "Return compact JSON without pretty-printing or unnecessary whitespace so the complete "
            "response fits within the output limit. "
            "Separate all visible content into three universal semantic roles: (1) record-bearing "
            "content, (2) page/equipment context, and (3) non-record content. Non-record content "
            "includes specifications, explanatory notes, revision history or change history, approval/date/" 
            "initial blocks, standards, legends, dimensions, and administrative title-block cells. "
            "These may provide context but must not become item rows. Classify by purpose and layout, "
            "not merely by keywords.\n\n"
            "HEADER SEMANTICS: Infer each column role from the complete header band, including merged, "
            "stacked, abbreviated, multilingual, or unit-bearing labels; column alignment and order; "
            "neighboring headers; representative values; and table/page context. No single keyword or "
            "value shape is sufficient by itself. Distinguish part/order/catalogue identifiers, drawing/"
            "document identifiers, row/item/callout identifiers, material/grade, dimensions/ratings, "
            "remarks, quantity, and unit of measure by semantic role. Quantity is not UOM.\n\n"
            "ROW BOUNDARIES: Preserve one logical source row as one output record. A logical row may "
            "wrap across multiple OCR lines or cells; join only fragments clearly belonging to that row. "
            "Detect multiple "
            "logical tables, repeated header bands, headers printed above or below data, multi-line "
            "and bilingual headers, and parallel or side-by-side lists. Never merge adjacent columns "
            "or the left/right halves of a page. Never emit a header, subtotal, section label, or "
            "revision entry as a record. Tables of product variants are valid even without position "
            "numbers when each row identifies a distinct selectable/orderable variant.\n\n"
            "FIELD SEMANTICS: Map a value according to the semantic role of its aligned source column, "
            "not according to how the value looks. Material/grade columns map only to material. Part/" 
            "order/catalogue identifiers map to mfg_part_no. Drawing/document identifiers map to "
            "drawing_no. Position/item/callout identifiers map to position_no. Dimension/rating/size "
            "columns map to size_dimension. Notes/remarks map to remarks. Quantity, mass, weight, "
            "price, dates, initials, and approval marks must not be promoted into identifier fields. "
            "Examples such as MAT'L, KG/UNIT, Ident No., Identification No., Info No., Part No., and "
            "Pos No. illustrate possible labels only; labels in any language or wording may occur. "
            "A document identifier in a drawing title block is drawing_no, not model or mfg_part_no. "
            "If field meaning is ambiguous, return null instead of guessing.\n\n"
            "CONTEXT HIERARCHY: Component is the broad parent equipment/system served by the page. "
            "Sub-component is the nearest specific product, unit, assembly, or section containing the "
            "listed items. Resolve hierarchy from page/drawing titles, captions, section/table titles, "
            "nearby text, headers, and repeated row meaning. Do not promote an individual spare, generic "
            "document title, vessel/project name, or table label. Translate descriptive equipment names "
            "from any language into concise technical English while preserving brands and identifiers.\n\n"
            "MANUFACTURER AND MODEL: Infer independently for this page. Strong manufacturer evidence is "
            "explicit maker/manufacturer text attached to a company, or a brand/company clearly attached "
            "to the identified product. A logo, footer, address, copyright notice, or company name alone "
            "is supporting evidence, not proof. Exclude owners, operators, customers, suppliers, "
            "distributors, designers, engineering contractors, classification societies, approvers, "
            "authors, and revisers unless explicitly also identified as maker. Prefer the complete "
            "official company name and return null when candidates conflict. Model requires an explicit "
            "product model/type designation; it must not be a drawing, serial, project, or part number. "
            "Infer page-level drawing number only when visibly supported.\n\n"
            "GROUNDING: Every record must cite OCR line IDs as evidence that visibly supports that "
            "record. Cite all lines needed to support its description and identifiers. Never invent "
            "a value or line ID. Group each contiguous ignored region once, with at most 12 ignored "
            "regions. If genuine item/variant records exist, do not also emit a drawing_summary. If "
            "no genuine record group exists, one evidence-grounded drawing_summary is allowed. Return "
            "null for unavailable fields and output only the declared JSON schema.\n"
            f"SOURCE_PAGE={source_page}\n"
            f"OCR_LINES={json.dumps(lines, ensure_ascii=False)}"
        )

    @classmethod
    def _validate_and_enrich(
        cls,
        response: GroundedPageResponse,
        line_text: dict[str, str],
        *,
        source_page: int | str,
        manual_pdf_name: str,
        component_name: str,
        sub_component_name: str,
        manufacturer_name: str,
        source_rows: list[dict[str, str]] | None = None,
    ) -> GroundedExtractionResult:
        context = response.context
        context_ids = [line_id for line_id in context.evidence_line_ids if line_id in line_text]
        context_evidence = " ".join(line_text[line_id] for line_id in context_ids)

        context_component = context.component_name if context_ids else None
        context_subcomponent = context.sub_component_name if context_ids else None
        context_manufacturer = context.manufacturer
        if (
            context_manufacturer
            and (not context_ids or _evidence_key(context_manufacturer) not in _evidence_key(context_evidence))
        ):
            context_manufacturer = None
        drawing_no = context.drawing_no
        if drawing_no and context_ids and _evidence_key(drawing_no) not in _evidence_key(context_evidence):
            drawing_no = None
        context_model = context.model
        if (
            context_model
            and (not context_ids or _evidence_key(context_model) not in _evidence_key(context_evidence))
        ):
            context_model = None
        if context_model and drawing_no and _evidence_key(context_model) == _evidence_key(drawing_no):
            context_model = None
        resolved_component = (
            _nullable(component_name)
            or context_component
            or component_name_from_manual(manual_pdf_name)
        )
        resolved_subcomponent = (
            _nullable(sub_component_name) or context_subcomponent or resolved_component
        )
        resolved_manufacturer = _nullable(manufacturer_name) or context_manufacturer

        accepted: list[tuple[CanonicalSpareRow, FieldConfidence, str]] = []
        rejected = 0
        for record in response.records:
            evidence_ids = list(dict.fromkeys(
                line_id for line_id in record.evidence_line_ids if line_id in line_text
            ))
            if not evidence_ids or _noise_text(record.name_of_spare):
                rejected += 1
                continue
            evidence = " ".join(line_text[line_id] for line_id in evidence_ids)
            evidence_key = _evidence_key(evidence)

            verified: dict[str, str | None] = {}
            for field in (
                "mfg_part_no", "drawing_no", "position_no", "size_dimension", "material"
            ):
                value = _nullable(getattr(record, field))
                verified[field] = value if value and _evidence_key(value) in evidence_key else None

            source_match = cls._matching_source_row(record, source_rows or [])
            if source_match is not None:
                # The deterministic table header owns column semantics. This
                # prevents MAT'L/KG-UNIT/REMARKS values from being promoted to
                # manufacturer part numbers by the vision model.
                verified["position_no"] = _nullable(source_match.get("POSITION_NUMBER"))
                verified["mfg_part_no"] = _nullable(source_match.get("PART_NUMBER"))
                verified["drawing_no"] = _nullable(source_match.get("DRAWING_NUMBER"))
                verified["material"] = _nullable(source_match.get("MATERIAL"))
                source_size = _nullable(source_match.get("SIZE_DIMENSION"))
                if source_size:
                    verified["size_dimension"] = source_size

            source_remarks = _nullable(source_match.get("REMARKS")) if source_match else None
            remarks = source_remarks or (
                None if _noise_text(record.remarks) else _nullable(record.remarks)
            )
            details = None if _noise_text(record.other_details) else _nullable(record.other_details)
            row_drawing = verified["drawing_no"] or drawing_no
            values = {
                "Component Name": resolved_component,
                "Sub Component Name": resolved_subcomponent,
                "Manufacturer": resolved_manufacturer,
                "Model": context_model,
                "Name Of Spare": record.name_of_spare,
                "MfgPart No": verified["mfg_part_no"],
                "Drwg.No": row_drawing,
                "Pos. No.": verified["position_no"],
                "Size & Dimension": verified["size_dimension"],
                "Material": verified["material"],
                "Remarks": remarks,
                "Other details if any": details,
                "Page No": str(source_page),
                "Manual Pdf Name": manual_pdf_name or None,
                "UOM": _nullable(record.uom) or "Pcs",
                "Drawing Page With Pos.No": "Yes" if row_drawing and verified["position_no"] else None,
                "Drawing Page Without Pos.No": (
                    "Yes" if row_drawing and not verified["position_no"] else None
                ),
            }
            canonical = CanonicalSpareRow.model_validate(values)
            canonical_values = canonical.canonical_dict()
            confidence_values = {
                "Name Of Spare": ConfidenceLevel.HIGH,
                "Page No": ConfidenceLevel.HIGH,
            }
            for field in ("MfgPart No", "Pos. No.", "Size & Dimension", "Material"):
                if canonical_values.get(field):
                    confidence_values[field] = ConfidenceLevel.HIGH
            if canonical_values.get("Drwg.No"):
                confidence_values["Drwg.No"] = ConfidenceLevel.HIGH
            for field, overridden in (
                ("Component Name", bool(component_name)),
                ("Sub Component Name", bool(sub_component_name)),
                ("Manufacturer", bool(manufacturer_name)),
            ):
                if canonical_values.get(field):
                    confidence_values[field] = (
                        ConfidenceLevel.HIGH if overridden else ConfidenceLevel.MEDIUM
                    )
            if canonical_values.get("Model"):
                confidence_values["Model"] = ConfidenceLevel.MEDIUM
            if canonical_values.get("Manual Pdf Name"):
                confidence_values["Manual Pdf Name"] = ConfidenceLevel.HIGH
            complete = ConfidenceScorer.complete(canonical.canonical_dict(), confidence_values)
            accepted.append((
                canonical,
                FieldConfidence.model_validate(complete),
                record.record_kind,
            ))

        # A title/cover/drawing-summary page may provide valuable document
        # context, but it is never an orderable spare row.
        accepted = [item for item in accepted if item[2] != "drawing_summary"]

        deduplicated: list[tuple[CanonicalSpareRow, FieldConfidence, str]] = []
        seen: set[tuple[str, ...]] = set()
        for item in accepted:
            values = item[0].canonical_dict()
            key = tuple(_evidence_key(values.get(field)) for field in (
                "Page No", "Pos. No.", "MfgPart No", "Drwg.No", "Name Of Spare"
            ))
            if key in seen:
                continue
            seen.add(key)
            deduplicated.append(item)

        has_record_candidates = any(
            record.record_kind in {"item", "product_variant"}
            for record in response.records
        )
        has_evidenced_context = bool(
            context_ids
            and any((
                context_component,
                context_subcomponent,
                context_manufacturer,
                context_model,
                drawing_no,
            ))
        )
        page_role: Literal["records", "context_only", "ignore"] = (
            "records"
            if has_record_candidates
            else "context_only" if has_evidenced_context else "ignore"
        )
        return GroundedExtractionResult(
            rows=[row for row, _, _ in deduplicated],
            confidence=[confidence for _, confidence, _ in deduplicated],
            context=GroundedContext(
                component_name=resolved_component,
                sub_component_name=resolved_subcomponent,
                manufacturer=resolved_manufacturer,
                model=context_model,
                drawing_no=drawing_no,
                evidence_line_ids=context_ids,
            ),
            context_only=page_role != "records",
            page_role=page_role,
            rejected_records=rejected,
            ignored_region_count=len(response.ignored_regions),
        )

    @staticmethod
    def _matching_source_row(
        record: GroundedRecord, source_rows: list[dict[str, str]]
    ) -> dict[str, str] | None:
        position = _evidence_key(record.position_no)
        name = re.sub(r"[^a-z0-9]+", " ", str(record.name_of_spare or "").casefold()).strip()
        if not position or not name:
            return None
        candidates = [
            row for row in source_rows
            if _evidence_key(row.get("POSITION_NUMBER")) == position
            and not _noise_text(row.get("DESCRIPTION"))
        ]
        if not candidates:
            return None
        scored = []
        for row in candidates:
            description = re.sub(
                r"[^a-z0-9]+", " ", str(row.get("DESCRIPTION", "")).casefold()
            ).strip()
            score = difflib.SequenceMatcher(None, name, description).ratio()
            scored.append((score, row))
        score, matched = max(scored, key=lambda item: item[0])
        return matched if score >= 0.72 else None
