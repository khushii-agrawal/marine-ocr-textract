"""Production orchestrator: deterministic first, Gemini fallback second."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from core.confidence_scorer import ConfidenceScorer
from core.field_mapper import group_parts_list_rows, map_to_template
from core.freetext_extractor import FreeTextExtractor, FreeTextRequest
from core.gemini_client import GeminiClient, GeminiNotConfigured, GeminiRequestError
from core.grounded_extractor import GroundedExtractionResult, GroundedPageExtractor
from core.layout_cache import compute_layout_signature, table_structure_features
from core.layout_router import ExtractionTier, LayoutRouter, RouteDecision
from core.llm_header_mapper import HeaderResolution, LLMHeaderMapper, TableSemanticRequest
from core.response_validator import CanonicalSpareRow, ConfidenceLevel, ContextInference, FieldConfidence
from core.schema import TEMPLATE_COLUMNS, component_name_from_manual, extracted_pdf_name_for
from core.table_parser import (
    detect_header_details,
    extract_tables,
    infer_page_context,
    rows_to_dicts,
    select_parts_tables,
)

logger = logging.getLogger(__name__)


class PageExtractionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    textract_response: dict[str, Any]
    source_page: int | str
    manual_pdf_name: str = ""
    component_name: str = ""
    sub_component_name: str = ""
    manufacturer_name: str = ""
    product_name: str = ""
    use_grounded_vision: bool = False
    context: dict[str, str] = Field(default_factory=dict)


class HybridExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    route: RouteDecision
    rows: list[CanonicalSpareRow] = Field(default_factory=list)
    confidence: list[FieldConfidence] = Field(default_factory=list)
    concept_rows: list[dict[str, str]] = Field(default_factory=list)
    review_row_indexes: list[int] = Field(default_factory=list)
    unmatched_headers: list[str] = Field(default_factory=list)
    gemini_used: bool = False
    layout_cache_hits: int = 0
    context_only: bool = False
    page_role: str = "records"
    warnings: list[str] = Field(default_factory=list)

    def canonical_dicts(self) -> list[dict[str, str | None]]:
        return [row.canonical_dict() for row in self.rows]


class ExtractionRouter:
    def __init__(
        self,
        gemini: GeminiClient | None = None,
        *,
        layout_router: LayoutRouter | None = None,
        header_mapper: LLMHeaderMapper | None = None,
        freetext_extractor: FreeTextExtractor | None = None,
        grounded_extractor: GroundedPageExtractor | None = None,
    ) -> None:
        self.gemini = gemini or GeminiClient()
        self.layout_router = layout_router or LayoutRouter()
        self.header_mapper = header_mapper or LLMHeaderMapper(self.gemini)
        self.freetext = freetext_extractor or FreeTextExtractor(self.gemini)
        self.grounded = grounded_extractor or GroundedPageExtractor(self.gemini)
        self._document_id = ""
        self._last_component = ""
        self._last_subcomponent = ""
        self._last_manufacturer = ""
        self._last_manufacturer_component = ""
        self._last_layout_signature = ""

    def begin_document(self, document_id: str) -> None:
        """Reset page-to-page inference memory for a new parsing run/document."""
        self._document_id = document_id
        self._last_component = ""
        self._last_subcomponent = ""
        self._last_manufacturer = ""
        self._last_manufacturer_component = ""
        self._last_layout_signature = ""

    @staticmethod
    def _context_key(value: object) -> str:
        return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()

    @classmethod
    def _ocr_text(cls, textract_response: dict[str, Any]) -> str:
        return " ".join(
            str(block.get("Text", "")).strip()
            for block in textract_response.get("Blocks", [])
            if block.get("BlockType") == "LINE" and str(block.get("Text", "")).strip()
        )

    @classmethod
    def _manufacturer_visible_on_page(
        cls, manufacturer: object, textract_response: dict[str, Any]
    ) -> bool:
        """Fuzzy OCR evidence check; used only to accept new semantic makers."""
        manufacturer_key = cls._context_key(manufacturer)
        if not manufacturer_key:
            return False
        page_key = cls._context_key(cls._ocr_text(textract_response))
        if manufacturer_key in page_key:
            return True
        stop_words = {
            "co", "ltd", "limited", "corp", "corporation", "inc", "company",
            "the", "and", "of", "s", "sa", "gmbh",
        }
        manufacturer_words = [
            word for word in manufacturer_key.split()
            if len(word) >= 3 and word not in stop_words
        ]
        if len(manufacturer_words) < 2:
            return False
        page_words = set(page_key.split())
        matched = sum(1 for word in manufacturer_words if word in page_words)
        return matched >= 2 and matched / len(manufacturer_words) >= 0.65

    def _carried_manufacturer_for_scope(self, component_scope: object) -> str:
        component_key = self._context_key(component_scope)
        if (
            self._last_manufacturer
            and component_key
            and component_key == self._last_manufacturer_component
        ):
            return self._last_manufacturer
        return ""

    def _remember_manufacturer_for_scope(
        self, manufacturer: object, component_scope: object
    ) -> None:
        manufacturer_text = str(manufacturer or "").strip()
        component_key = self._context_key(component_scope)
        if manufacturer_text and component_key:
            self._last_manufacturer = manufacturer_text
            self._last_manufacturer_component = component_key

    @classmethod
    def _compatible_manufacturers(cls, left: str, right: str) -> bool:
        left_words = cls._context_key(left).split()
        right_words = cls._context_key(right).split()
        if not left_words or not right_words:
            return False
        short, long = sorted((left_words, right_words), key=len)
        return short == long[:len(short)]

    def _apply_document_manufacturer_memory(
        self,
        grounded: GroundedExtractionResult,
        *,
        user_override: bool,
    ) -> None:
        """Carry evidenced maker context across consecutive pages of one component."""
        component = next(
            (row.component_name for row in grounded.rows if row.component_name),
            grounded.context.component_name,
        )
        component_key = self._context_key(component)
        if not component_key:
            return

        current = max(
            {row.manufacturer for row in grounded.rows if row.manufacturer},
            key=len,
            default=grounded.context.manufacturer or "",
        )
        same_scope = component_key == self._last_manufacturer_component
        chosen = current
        if not user_override and same_scope and self._last_manufacturer:
            if not current:
                chosen = self._last_manufacturer
            elif self._compatible_manufacturers(current, self._last_manufacturer):
                chosen = max((current, self._last_manufacturer), key=len)

        if chosen:
            for index, row in enumerate(grounded.rows):
                if not row.manufacturer or self._compatible_manufacturers(
                    row.manufacturer, chosen
                ):
                    if row.manufacturer != chosen:
                        row.manufacturer = chosen
                        if index < len(grounded.confidence):
                            grounded.confidence[index].manufacturer = ConfidenceLevel.MEDIUM
            self._last_manufacturer = chosen
            self._last_manufacturer_component = component_key
        elif not same_scope:
            self._last_manufacturer = ""
            self._last_manufacturer_component = component_key

    def _apply_document_component_memory(
        self,
        grounded: GroundedExtractionResult,
        *,
        manual_pdf_name: str,
        component_override: bool,
        subcomponent_override: bool,
    ) -> None:
        """Carry evidence-backed equipment context; never promote a filename guess."""
        fallback_key = self._context_key(
            component_name_from_manual(manual_pdf_name)
        )
        row_component = next(
            (row.component_name for row in grounded.rows if row.component_name),
            "",
        )
        current_component = row_component or grounded.context.component_name or ""
        current_subcomponent = next(
            (row.sub_component_name for row in grounded.rows if row.sub_component_name),
            grounded.context.sub_component_name or "",
        )
        current_key = self._context_key(current_component)
        evidence_backed = bool(grounded.context.evidence_line_ids)

        may_remember = (
            component_override
            or subcomponent_override
            or (evidence_backed and current_key and current_key != fallback_key)
        )
        if may_remember:
            self._last_component = current_component
            self._last_subcomponent = current_subcomponent or current_component

        may_fill = (
            bool(grounded.rows)
            and bool(self._last_component)
            and not component_override
            and (not current_key or current_key == fallback_key)
        )
        if not may_fill:
            return
        for index, row in enumerate(grounded.rows):
            row.component_name = self._last_component
            if not subcomponent_override:
                row.sub_component_name = (
                    self._last_subcomponent or self._last_component
                )
            if index < len(grounded.confidence):
                grounded.confidence[index].component_name = ConfidenceLevel.MEDIUM
                if not subcomponent_override:
                    grounded.confidence[index].sub_component_name = ConfidenceLevel.MEDIUM
        grounded.context.component_name = self._last_component
        if not subcomponent_override:
            grounded.context.sub_component_name = (
                self._last_subcomponent or self._last_component
            )

    def extract_page(self, request: PageExtractionRequest) -> HybridExtractionResult:
        decision = self.layout_router.route(request.textract_response)
        grounded_warning = ""
        grounded_attempted = False
        page_document = request.textract_response.get("_page_document_bytes")
        if (
            request.use_grounded_vision
            and page_document
            and self.gemini.configured
        ):
            grounded_attempted = True
            try:
                grounded = self.grounded.extract(
                    request.textract_response,
                    source_page=request.source_page,
                    manual_pdf_name=request.manual_pdf_name,
                    component_name=request.component_name,
                    sub_component_name=request.sub_component_name,
                    manufacturer_name=request.manufacturer_name,
                    document_bytes=page_document,
                )
                self._apply_document_component_memory(
                    grounded,
                    manual_pdf_name=request.manual_pdf_name,
                    component_override=bool(request.component_name),
                    subcomponent_override=bool(request.sub_component_name),
                )
                self._apply_document_manufacturer_memory(
                    grounded,
                    user_override=bool(request.manufacturer_name),
                )
                warnings = []
                if grounded.rejected_records:
                    warnings.append(
                        f"Page {request.source_page}: grounded vision rejected "
                        f"{grounded.rejected_records} ungrounded/noise record(s); review "
                        "the accepted output"
                    )
                if grounded.rows:
                    review = [
                        index
                        for index, (row, confidence) in enumerate(
                            zip(grounded.rows, grounded.confidence)
                        )
                        if ConfidenceScorer.needs_review(
                            row.canonical_dict(), confidence.canonical_dict()
                        )
                    ]
                    return HybridExtractionResult(
                        route=decision,
                        rows=grounded.rows,
                        confidence=grounded.confidence,
                        review_row_indexes=review,
                        gemini_used=True,
                        warnings=warnings,
                    )
                if grounded.context_only:
                    return HybridExtractionResult(
                        route=decision,
                        gemini_used=True,
                        context_only=True,
                        page_role=grounded.page_role,
                        warnings=warnings,
                    )
                grounded_warning = (
                    f"Page {request.source_page}: grounded vision returned no accepted records; "
                    "used deterministic Textract fallback"
                )
            except (GeminiRequestError, ValueError) as error:
                grounded_warning = (
                    f"Page {request.source_page}: grounded vision failed; used deterministic "
                    f"Textract fallback after grounded attempt budget was exhausted: {error}"
                )
        if decision.tier == ExtractionTier.TABLE:
            result = self._extract_tables(
                request,
                decision,
                allow_gemini=not grounded_attempted,
            )
        else:
            if grounded_attempted:
                result = HybridExtractionResult(
                    route=decision,
                    warnings=[
                        "No deterministic free-text fallback is available after the "
                        "grounded Gemini attempt budget is exhausted"
                    ],
                )
            else:
                result = self._extract_free_text(request, decision)
        if grounded_warning:
            result.warnings.insert(0, grounded_warning)
        return result

    def _extract_tables(
        self,
        request: PageExtractionRequest,
        decision: RouteDecision,
        *,
        allow_gemini: bool = True,
    ) -> HybridExtractionResult:
        page_context = infer_page_context(request.textract_response)
        concept_rows: list[dict[str, str]] = []
        unmatched_headers: set[str] = set()
        semantic_sources: dict[str, str] = {}
        warnings: list[str] = []
        gemini_used = False
        cache_hits = 0
        user_component = (
            request.component_name
            or request.context.get("component_name", "")
            or request.context.get("Component Name", "")
        )
        user_sub_component = (
            request.sub_component_name
            or request.context.get("subcomponent_name", "")
            or request.context.get("Sub Component Name", "")
        )
        user_manufacturer = (
            request.manufacturer_name
            or request.context.get("manufacturer", "")
            or request.context.get("Manufacturer", "")
        )
        current_component = (
            user_component
            or str(page_context.get("COMPONENT", ""))
            or str(page_context.get("SUBCOMPONENT", ""))
        )
        current_subcomponent = (
            user_sub_component
            or str(page_context.get("SUBCOMPONENT", ""))
            or current_component
        )
        if current_component:
            self._last_component = current_component
            self._last_subcomponent = current_subcomponent
        elif self._last_component:
            page_context["COMPONENT"] = self._last_component
            page_context["SUBCOMPONENT"] = (
                self._last_subcomponent or self._last_component
            )
        ocr_lines = [
            str(block.get("Text", "")).strip()
            for block in request.textract_response.get("Blocks", [])
            if block.get("BlockType") == "LINE" and str(block.get("Text", "")).strip()
        ]

        for table in select_parts_tables(extract_tables(request.textract_response)):
            raw_rows, unmatched = rows_to_dicts(table)
            if not raw_rows:
                continue
            unmatched_headers.update(filter(None, unmatched))
            resolution: HeaderResolution | None = None
            if allow_gemini and self.gemini.configured:
                start, end, raw_headers, _, _, _ = detect_header_details(table)
                data_rows = table[:start] if start > 0 and end == len(table) else table[end:]
                semantic_request = TableSemanticRequest(
                    headers=raw_headers,
                    sample_rows=[[str(value) for value in row] for row in data_rows[:5]],
                    nearby_text=[
                        *ocr_lines,
                        *[str(line) for line in page_context.get("_top_lines", [])],
                        *[str(line) for line in page_context.get("_bottom_lines", [])],
                    ],
                    page_title=next(iter(page_context.get("_top_lines", [])), None),
                    section_title=str(page_context.get("SUBCOMPONENT", "")) or None,
                    bottommost_text=[
                        str(line) for line in page_context.get("_bottom_lines", [])
                    ],
                    manual_metadata={
                        "manual_pdf_name": request.manual_pdf_name,
                        "product_name": request.product_name
                        or request.context.get("product_name", "")
                        or request.context.get("PRODUCT_NAME", ""),
                        "source_page": str(request.source_page),
                    },
                    structure_features=table_structure_features(table, end - start),
                    page_document_bytes=request.textract_response.get("_page_document_bytes"),
                )
                current_layout_signature = compute_layout_signature(
                    raw_headers,
                    len(raw_headers),
                    semantic_request.structure_features,
                )
                layout_changed = current_layout_signature != self._last_layout_signature
                inferred = ContextInference()
                try:
                    if unmatched:
                        resolution = self.header_mapper.resolve(semantic_request)
                        raw_rows = self.header_mapper.apply_to_rows(raw_rows, resolution)
                        for header, field in resolution.mappings.items():
                            if field:
                                unmatched_headers.discard(header)
                        gemini_used = gemini_used or resolution.gemini_used
                        cache_hits += int(resolution.cache_hit)
                        semantic_sources.update(
                            {
                                field: resolution.sources.get(header, "unknown")
                                for header, field in resolution.mappings.items()
                                if field
                            }
                        )
                        inferred = resolution.context
                except (GeminiRequestError, ValueError) as error:
                    warnings.append(f"Header semantic mapping failed: {error}")

                descriptions = [str(row.get("DESCRIPTION", "")).strip() for row in raw_rows]
                resolved_component = (
                    user_component
                    or str(page_context.get("COMPONENT", ""))
                    or str(page_context.get("SUBCOMPONENT", ""))
                )
                resolved_sub_component = (
                    user_sub_component
                    or str(page_context.get("SUBCOMPONENT", ""))
                    or resolved_component
                )
                manufacturer_scope = resolved_component or resolved_sub_component
                carried_manufacturer = self._carried_manufacturer_for_scope(
                    manufacturer_scope
                )
                resolved_manufacturer = (
                    user_manufacturer
                    or str(page_context.get("MANUFACTURER", ""))
                    or carried_manufacturer
                )
                multilingual_rows = any(
                    any(character.isalpha() and not character.isascii() for character in name)
                    for name in descriptions
                ) or bool(re.search(
                    r"(?i)\b(?:benennung|stueckliste|stückliste)\b",
                    " ".join(raw_headers),
                ))
                semantic_required = layout_changed or not (
                    resolved_component and resolved_sub_component and resolved_manufacturer
                ) or multilingual_rows

                if semantic_required:
                    try:
                        if hasattr(self.header_mapper, "analyze_page"):
                            semantic = self.header_mapper.analyze_page(
                                descriptions, semantic_request
                            )
                            inferred = semantic.context
                            translations = semantic.translations
                        else:
                            inferred = self.header_mapper.infer_context(semantic_request)
                            translations = []
                        for item in translations:
                            if item.english_name and item.row_index < len(raw_rows):
                                raw_rows[item.row_index]["DESCRIPTION"] = item.english_name
                        if translations:
                            semantic_sources["Name Of Spare"] = "gemini"
                        gemini_used = True
                    except (GeminiRequestError, ValueError) as error:
                        warnings.append(f"Page semantic inference failed: {error}")

                for target, value in (
                    ("COMPONENT", inferred.component_name),
                    ("SUBCOMPONENT", inferred.sub_component_name),
                    ("MANUFACTURER", inferred.manufacturer),
                    ("MODEL", inferred.model),
                ):
                    if value:
                        if target == "MANUFACTURER":
                            if not page_context.get("MANUFACTURER") and self._manufacturer_visible_on_page(
                                value, request.textract_response
                            ):
                                page_context["MANUFACTURER"] = value
                            continue
                        if target in {"COMPONENT", "SUBCOMPONENT"}:
                            page_context[target] = value
                        else:
                            page_context.setdefault(target, value)
                if user_manufacturer:
                    page_context["MANUFACTURER"] = user_manufacturer
                elif not page_context.get("MANUFACTURER") and carried_manufacturer:
                    page_context["MANUFACTURER"] = carried_manufacturer
                if page_context.get("MANUFACTURER"):
                    final_manufacturer_scope = (
                        user_component
                        or str(page_context.get("COMPONENT", ""))
                        or user_sub_component
                        or str(page_context.get("SUBCOMPONENT", ""))
                    )
                    self._remember_manufacturer_for_scope(
                        page_context["MANUFACTURER"],
                        final_manufacturer_scope,
                    )
                self._last_layout_signature = current_layout_signature
            elif unmatched and (not allow_gemini or not self.gemini.configured):
                reason = (
                    "grounded attempt budget exhausted"
                    if not allow_gemini else "Gemini disabled"
                )
                warnings.append(
                    f"{reason}: unresolved table headers retained for review"
                )

            for row in raw_rows:
                for field in ("COMPONENT", "SUBCOMPONENT", "MANUFACTURER", "DRAWING_NUMBER"):
                    if page_context.get(field) and not row.get(field):
                        row[field] = str(page_context[field])
                if page_context.get("MODEL") and not row.get("EQUIPMENT_MODEL"):
                    row["EQUIPMENT_MODEL"] = str(page_context["MODEL"])
                for key, value in request.context.items():
                    if key.isupper() and value and not row.get(key):
                        row[key] = value
                row["SOURCE_PAGE"] = str(request.source_page)
            concept_rows.extend(raw_rows)

        canonical = map_to_template(
            group_parts_list_rows(concept_rows),
            component_name=user_component,
            sub_component_name=user_sub_component,
            manufacturer_name=user_manufacturer,
            manual_pdf_name=request.manual_pdf_name,
            context=request.context,
        )
        rows = [CanonicalSpareRow.model_validate(row) for row in canonical]
        confidences: list[FieldConfidence] = []
        review: list[int] = []
        for index, row in enumerate(rows):
            values = row.canonical_dict()
            levels = {
                field: (
                    ConfidenceScorer.for_source(semantic_sources[field])
                    if field in semantic_sources
                    else ConfidenceLevel.HIGH
                )
                for field in TEMPLATE_COLUMNS
                if values.get(field)
            }
            complete = ConfidenceScorer.complete(values, levels)
            field_confidence = FieldConfidence.model_validate(complete)
            confidences.append(field_confidence)
            if ConfidenceScorer.needs_review(values, complete):
                review.append(index)
        return HybridExtractionResult(
            route=decision,
            rows=rows,
            confidence=confidences,
            concept_rows=concept_rows,
            review_row_indexes=review,
            unmatched_headers=sorted(unmatched_headers),
            gemini_used=gemini_used,
            layout_cache_hits=cache_hits,
            warnings=warnings,
        )

    def _extract_free_text(
        self, request: PageExtractionRequest, decision: RouteDecision
    ) -> HybridExtractionResult:
        if not self.gemini.configured:
            return HybridExtractionResult(
                route=decision,
                warnings=["Gemini disabled: Tier B page requires GEMINI_API_KEY"],
            )
        page_context = infer_page_context(request.textract_response)
        user_component = (
            request.component_name
            or request.context.get("component_name", "")
            or request.context.get("Component Name", "")
        )
        user_sub_component = (
            request.sub_component_name
            or request.context.get("subcomponent_name", "")
            or request.context.get("Sub Component Name", "")
        )
        user_manufacturer = (
            request.manufacturer_name
            or request.context.get("manufacturer", "")
            or request.context.get("Manufacturer", "")
        )
        nearby = {
            key: str(value)
            for key, value in page_context.items()
            if not key.startswith("_") and value
        }
        nearby.update(request.context)
        try:
            response = self.freetext.extract(
                FreeTextRequest.from_textract(
                    request.textract_response,
                    source_page=request.source_page,
                    manual_pdf_name=request.manual_pdf_name,
                    component_name=user_component,
                    sub_component_name=user_sub_component,
                    product_name=request.product_name
                    or request.context.get("product_name")
                    or request.context.get("PRODUCT_NAME"),
                    nearby_context=nearby,
                    page_document_bytes=request.textract_response.get("_page_document_bytes"),
                )
            )
        except (GeminiNotConfigured, GeminiRequestError, ValueError) as error:
            logger.warning(json.dumps({"event": "tier_b_failure", "error": str(error)}))
            return HybridExtractionResult(route=decision, warnings=[f"Tier B fallback failed: {error}"])

        rows: list[CanonicalSpareRow] = []
        confidence: list[FieldConfidence] = []
        for item in response.rows:
            values = item.values.canonical_dict()
            levels = item.confidence.canonical_dict()
            explicit_defaults = {
                "Model": request.context.get("MODEL") or request.context.get("Model"),
                "Drawing Page Without Pos.No": request.context.get("Drawing Page Without Pos.No"),
                "Drawing Page With Pos.No": request.context.get("Drawing Page With Pos.No"),
            }
            for field, value in explicit_defaults.items():
                if value and not values.get(field):
                    values[field] = value
                    levels[field] = ConfidenceLevel.HIGH.value
            # User input wins field-by-field, followed by Gemini output and
            # then deterministic page context.
            if user_component:
                values["Component Name"] = user_component
                levels["Component Name"] = ConfidenceLevel.HIGH.value
            elif not values.get("Component Name") and page_context.get("COMPONENT"):
                values["Component Name"] = page_context["COMPONENT"]
                levels["Component Name"] = ConfidenceLevel.HIGH.value
            if user_sub_component:
                values["Sub Component Name"] = user_sub_component
                levels["Sub Component Name"] = ConfidenceLevel.HIGH.value
            elif not values.get("Sub Component Name") and page_context.get("SUBCOMPONENT"):
                values["Sub Component Name"] = page_context["SUBCOMPONENT"]
                levels["Sub Component Name"] = ConfidenceLevel.HIGH.value
            if values.get("Component Name") and not values.get("Sub Component Name"):
                values["Sub Component Name"] = values["Component Name"]
                levels["Sub Component Name"] = levels.get(
                    "Component Name", ConfidenceLevel.LOW.value
                )
            elif values.get("Sub Component Name") and not values.get("Component Name"):
                values["Component Name"] = values["Sub Component Name"]
                levels["Component Name"] = levels.get(
                    "Sub Component Name", ConfidenceLevel.LOW.value
                )
            if user_manufacturer:
                values["Manufacturer"] = user_manufacturer
                levels["Manufacturer"] = ConfidenceLevel.HIGH.value
            elif page_context.get("MANUFACTURER"):
                values["Manufacturer"] = page_context["MANUFACTURER"]
                levels["Manufacturer"] = ConfidenceLevel.HIGH.value
            values["Extracted Pdf name if required"] = extracted_pdf_name_for(
                values.get("Sub Component Name")
            ) or None
            levels["Extracted Pdf name if required"] = levels.get(
                "Sub Component Name", ConfidenceLevel.LOW.value
            )
            rows.append(CanonicalSpareRow.model_validate(values))
            confidence.append(FieldConfidence.model_validate(levels))
        review = [
            index
            for index, (row, levels) in enumerate(zip(rows, confidence))
            if ConfidenceScorer.needs_review(row.canonical_dict(), levels.canonical_dict())
        ]
        return HybridExtractionResult(
            route=decision,
            rows=rows,
            confidence=confidence,
            review_row_indexes=review,
            gemini_used=True,
        )
