"""Tier A semantic header mapping; Textract remains the row source."""

from __future__ import annotations

import json
import hashlib
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from core.gemini_client import GeminiClient
from core.layout_cache import LayoutCache, compute_layout_signature
from core.response_validator import (
    ConfidenceLevel,
    ContextInference,
    HeaderMapping,
    HeaderMappingResponse,
    PageSemanticResponse,
    ResponseValidator,
    SpareNameTranslationResponse,
)
from core.schema import CANONICAL_TO_CONCEPT, CONCEPT_TO_CANONICAL, HEADER_ALIASES, TEMPLATE_COLUMNS
from core.synonym_store import SynonymStore, normalize_synonym

MAPPER_VERSION = "header-mapper-v2"
PAGE_SEMANTIC_VERSION = "page-semantic-v2"
HEADER_MAPPING_FIELDS = (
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
    "Referance No 1",
    "UOM",
    "Colour Identification",
)
_STATIC_FIELDS = {
    normalize_synonym(alias): CONCEPT_TO_CANONICAL[concept]
    for concept, aliases in HEADER_ALIASES.items()
    if concept in CONCEPT_TO_CANONICAL
    for alias in aliases
}
_STATIC_FIELDS.update({normalize_synonym(field): field for field in TEMPLATE_COLUMNS})


class TableSemanticRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    headers: list[str]
    sample_rows: list[list[str]] = Field(default_factory=list)
    nearby_text: list[str] = Field(default_factory=list)
    page_title: str | None = None
    section_title: str | None = None
    bottommost_text: list[str] = Field(default_factory=list)
    manual_metadata: dict[str, str] = Field(default_factory=dict)
    structure_features: dict[str, Any] = Field(default_factory=dict)
    page_document_bytes: bytes | None = Field(default=None, exclude=True)
    page_document_mime_type: str = Field(default="application/pdf", exclude=True)


class HeaderResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")
    signature: str
    mappings: dict[str, str | None]
    confidence: dict[str, ConfidenceLevel]
    sources: dict[str, str]
    context: ContextInference = Field(default_factory=ContextInference)
    cache_hit: bool = False
    gemini_used: bool = False


class LLMHeaderMapper:
    def __init__(
        self,
        gemini: GeminiClient,
        *,
        synonym_store: SynonymStore | None = None,
        layout_cache: LayoutCache | None = None,
    ) -> None:
        self.gemini = gemini
        self.synonyms = synonym_store or SynonymStore()
        self.layouts = layout_cache or LayoutCache()

    def resolve(self, request: TableSemanticRequest) -> HeaderResolution:
        signature = compute_layout_signature(
            request.headers, len(request.headers), request.structure_features
        )
        mappings: dict[str, str | None] = {}
        confidence: dict[str, ConfidenceLevel] = {}
        sources: dict[str, str] = {}
        unresolved: list[str] = []

        # Deterministic/static and permanently learned synonyms are the first
        # layer. They never spend a Gemini request.
        for header in request.headers:
            normalized = normalize_synonym(header)
            static = _STATIC_FIELDS.get(normalized)
            if static:
                mappings[header] = static
                confidence[header] = ConfidenceLevel.HIGH
                sources[header] = "exact"
                continue
            learned = self.synonyms.get(header)
            if learned:
                mappings[header] = learned.canonical_field
                confidence[header] = ConfidenceLevel.HIGH
                sources[header] = "learned_synonym"
                continue
            unresolved.append(header)

        context = ContextInference()
        cache_hit = False
        cached = self.layouts.get(signature, mapper_version=MAPPER_VERSION)
        if cached:
            cached_response = ResponseValidator.validate(cached.payload, HeaderMappingResponse)
            cache_hit = True
            context = cached_response.context
            cached_by_header = {
                normalize_synonym(item.source_header): item for item in cached_response.mappings
            }
            still_unresolved: list[str] = []
            for header in unresolved:
                item = cached_by_header.get(normalize_synonym(header))
                if item and item.canonical_field:
                    mappings[header] = item.canonical_field.value
                    confidence[header] = ConfidenceLevel.HIGH
                    sources[header] = "layout_cache"
                else:
                    still_unresolved.append(header)
            unresolved = still_unresolved

        gemini_used = False
        if unresolved:
            kwargs = self._document_kwargs(request)
            response = self.gemini.generate_structured(
                self._prompt(request, unresolved), HeaderMappingResponse, **kwargs
            )
            gemini_used = True
            context = response.context.model_copy(update={"confidence": ConfidenceLevel.LOW})
            response_by_header = {
                normalize_synonym(item.source_header): item for item in response.mappings
            }
            for header in unresolved:
                item = response_by_header.get(normalize_synonym(header))
                canonical = item.canonical_field.value if item and item.canonical_field else None
                mappings[header] = canonical
                confidence[header] = ConfidenceLevel.MEDIUM if canonical else ConfidenceLevel.LOW
                sources[header] = "gemini" if canonical else "unknown"
                if canonical:
                    self.synonyms.put(
                        header, canonical, source="gemini", confidence=ConfidenceLevel.MEDIUM
                    )

            cache_payload = HeaderMappingResponse(
                mappings=[
                    HeaderMapping(
                        source_header=header,
                        canonical_field=mappings.get(header),
                        confidence=confidence.get(header, ConfidenceLevel.LOW),
                    )
                    for header in request.headers
                ],
                context=context,
            )
            self.layouts.put(
                signature,
                cache_payload.model_dump(mode="json", by_alias=True),
                mapper_version=MAPPER_VERSION,
            )

        for header in request.headers:
            mappings.setdefault(header, None)
            confidence.setdefault(header, ConfidenceLevel.LOW)
            sources.setdefault(header, "unknown")
        return HeaderResolution(
            signature=signature,
            mappings=mappings,
            confidence=confidence,
            sources=sources,
            context=context,
            cache_hit=cache_hit,
            gemini_used=gemini_used,
        )

    def infer_context(self, request: TableSemanticRequest) -> ContextInference:
        """Infer page-specific equipment context independently of header mapping."""
        kwargs = self._document_kwargs(request)
        return self.gemini.generate_structured(
            self._context_prompt(request), ContextInference, **kwargs
        )

    def translate_spare_names(
        self, names: list[str], request: TableSemanticRequest
    ) -> SpareNameTranslationResponse:
        """Normalize table spare names to English without changing row identity."""
        kwargs = self._document_kwargs(request)
        return self.gemini.generate_structured(
            self._spare_name_prompt(names, request), SpareNameTranslationResponse, **kwargs
        )

    def analyze_page(
        self, names: list[str], request: TableSemanticRequest
    ) -> PageSemanticResponse:
        """Infer page context and names once per exact page, then reuse durably."""
        fingerprint = hashlib.sha256()
        if request.page_document_bytes:
            fingerprint.update(request.page_document_bytes)
        else:
            fingerprint.update(json.dumps(
                request.model_dump(mode="json"), sort_keys=True, ensure_ascii=True
            ).encode("utf-8"))
        fingerprint.update(json.dumps(names, ensure_ascii=False).encode("utf-8"))
        signature = hashlib.sha256(
            f"{PAGE_SEMANTIC_VERSION}:{fingerprint.hexdigest()}".encode("ascii")
        ).hexdigest()
        cached = self.layouts.get(signature, mapper_version=PAGE_SEMANTIC_VERSION)
        if cached:
            return ResponseValidator.validate(cached.payload, PageSemanticResponse)

        kwargs = self._document_kwargs(request)
        response = self.gemini.generate_structured(
            self._page_semantic_prompt(names, request), PageSemanticResponse, **kwargs
        )
        self.layouts.put(
            signature,
            response.model_dump(mode="json"),
            mapper_version=PAGE_SEMANTIC_VERSION,
        )
        return response

    @staticmethod
    def _document_kwargs(request: TableSemanticRequest) -> dict[str, Any]:
        if not request.page_document_bytes:
            return {}
        return {
            "document_bytes": request.page_document_bytes,
            "document_mime_type": request.page_document_mime_type,
        }

    @staticmethod
    def apply_to_rows(rows: list[dict[str, str]], resolution: HeaderResolution) -> list[dict[str, str]]:
        concepts = {
            normalize_synonym(header): CANONICAL_TO_CONCEPT[field]
            for header, field in resolution.mappings.items()
            if field in CANONICAL_TO_CONCEPT
        }
        output: list[dict[str, str]] = []
        for row in rows:
            mapped: dict[str, str] = {}
            for key, value in row.items():
                target = concepts.get(normalize_synonym(key), key)
                mapped[target] = f"{mapped[target]} {value}".strip() if target in mapped else value
            output.append(mapped)
        return output

    @staticmethod
    def _prompt(request: TableSemanticRequest, unresolved: list[str]) -> str:
        payload = request.model_dump(mode="json")
        payload["unresolved_headers"] = unresolved
        return (
            "You are a semantic TABLE-HEADER mapper for open-set marine equipment and spare-parts "
            "documents. The manufacturer, language, script, terminology, layout, and table style are "
            "unknown. Textract has already performed OCR. Do not depend on an exact vocabulary, a "
            "known template, or the visual shape of a cell value.\n\n"
            "HEADER MAPPING: Resolve each supplied unresolved header exactly once and preserve its "
            "source_header text exactly. Infer the column role from the complete header band, including "
            "merged, stacked, abbreviated, multilingual, or unit-bearing labels; its alignment and "
            "neighboring columns; representative sample values; and page/table context. A value format "
            "is supporting evidence, never the sole reason for a mapping. Map only to ALLOWED_FIELDS, "
            "or null when evidence is ambiguous or the column is quantity, price, weight, approval, "
            "date, revision, or another unsupported role. Quantity is not UOM; UOM is the unit label "
            "or unit value. Part/order/catalogue IDs map to MfgPart No; drawing/document IDs to Drwg.No.; "
            "row/item/callout IDs to Pos. No.; dimensions, ratings, and capacities to Size & Dimension; "
            "material/grade to Material. Do not extract, merge, split, or rewrite data rows.\n\n"
            "EQUIPMENT CONTEXT: Component Name is the broad parent equipment or system served by the "
            "page. Sub Component Name is the nearest specific product, unit, assembly, or section that "
            "contains the listed items. Resolve hierarchy from page/drawing titles, captions, section "
            "and table titles, nearby OCR, headers, and repeated row meaning. Do not promote an individual "
            "spare, generic document title, vessel/project name, or table label into this hierarchy. "
            "Translate descriptive names from any language into concise technical English by meaning, "
            "while preserving brands, legal company names, models, and identifiers exactly. If only one "
            "hierarchy level is genuinely supported, use it for both component fields.\n\n"
            "MANUFACTURER: Infer independently for this page. Strong evidence is explicit maker or "
            "manufacturer text attached to a company, or a brand/company clearly attached to the product. "
            "A logo, footer, address, copyright notice, or title-block company name alone is supporting "
            "evidence, not proof. Do not confuse the manufacturer with the ship/vessel owner, operator, "
            "customer, supplier, distributor, designer, engineering contractor, classification society, "
            "approver, author, or revision participant. Prefer the complete official company name; return "
            "null when competing candidates cannot be resolved. Never carry context between pages. Infer "
            "Model only from an explicit product model/type designation, never from a drawing, serial, "
            "project, or part number. Output only the declared JSON schema.\n"
            f"ALLOWED_FIELDS={json.dumps(list(HEADER_MAPPING_FIELDS))}\n"
            f"TABLE_CONTEXT={json.dumps(payload, ensure_ascii=False)}"
        )

    @staticmethod
    def _context_prompt(request: TableSemanticRequest) -> str:
        return (
            "Infer equipment context for this open-set marine equipment/spare-parts page using the page "
            "image and OCR evidence together. The language, script, manufacturer, layout, and terminology "
            "are unknown. Component Name is the broad parent equipment/system; Sub Component Name is the "
            "nearest specific product, unit, assembly, or section containing the listed items. Resolve "
            "hierarchy from page/drawing titles, captions, section and table titles, nearby text, headers, "
            "and repeated row meaning. Do not use an individual spare, generic document title, vessel/"
            "project name, or table label as equipment context. Translate descriptive equipment names "
            "from any language into concise technical English by meaning rather than transliteration. "
            "Preserve brands, legal company names, models, part numbers, drawing numbers, and identifiers "
            "exactly. If only one hierarchy level is supported, return it for both component fields.\n\n"
            "Infer Manufacturer independently for this page. Prefer explicit maker/manufacturer text "
            "linked to a company, or a brand/company clearly linked to the product. Inspect logos, headers, "
            "title blocks, company/contact text, and footer areas as supporting evidence, but do not assume "
            "that a logo, address, copyright line, or company name alone proves manufacturer role. Exclude "
            "ship/vessel owners, operators, customers, suppliers, distributors, designers, engineering "
            "contractors, classification societies, approvers, authors, and revisers unless explicitly "
            "identified as maker. Prefer the complete official company name; return null if candidates "
            "conflict. Never carry context between pages. Infer Model only from an explicit product model/"
            "type designation, never from a drawing, serial, project, or part number. Return null rather "
            "than guessing and output only the declared JSON schema.\n"
            f"PAGE_CONTEXT={json.dumps(request.model_dump(mode='json'), ensure_ascii=False)}"
        )

    @staticmethod
    def _spare_name_prompt(names: list[str], request: TableSemanticRequest) -> str:
        return (
            "Translate and normalize marine spare-part names into concise technical English. Source "
            "names may be bilingual or written in German, Chinese, Japanese, Korean, or any other "
            "language. When both foreign and English names appear, return only the English name. "
            "Translate by meaning, never by phonetic transliteration. Preserve technical acronyms "
            "and identifiers. Return exactly one row_index/english_name item for every input index; "
            "do not merge, split, reorder, or invent rows.\n"
            f"PAGE_CONTEXT={json.dumps(request.model_dump(mode='json'), ensure_ascii=False)}\n"
            f"SPARE_NAMES={json.dumps(list(enumerate(names)), ensure_ascii=False)}"
        )

    @classmethod
    def _page_semantic_prompt(cls, names: list[str], request: TableSemanticRequest) -> str:
        return (
            cls._context_prompt(request)
            + "\nAlso translate every indexed spare name into concise technical English. When "
            "foreign and English names both appear, return only English. Do not merge, split, "
            "reorder, or invent rows. Return one translation for every supplied index.\n"
            + f"SPARE_NAMES={json.dumps(list(enumerate(names)), ensure_ascii=False)}"
        )
