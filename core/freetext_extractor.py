"""Tier B semantic fallback for non-tabular spare-part pages."""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field

from core.gemini_client import GeminiClient
from core.response_validator import ConfidenceLevel, ExtractedSpareRow, FreeTextExtractionResponse
from core.schema import TEMPLATE_COLUMNS


class TextLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    page: int = 1
    top: float = 0.0
    left: float = 0.0


class FreeTextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lines: list[TextLine]
    source_page: int | str | None = None
    manual_pdf_name: str | None = None
    component_name: str | None = None
    sub_component_name: str | None = None
    product_name: str | None = None
    page_document_bytes: bytes | None = Field(default=None, exclude=True)
    page_document_mime_type: str = Field(default="application/pdf", exclude=True)
    nearby_context: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def from_textract(
        cls,
        response: dict,
        *,
        source_page: int | str | None = None,
        manual_pdf_name: str | None = None,
        component_name: str | None = None,
        sub_component_name: str | None = None,
        product_name: str | None = None,
        page_document_bytes: bytes | None = None,
        page_document_mime_type: str = "application/pdf",
        nearby_context: dict[str, str] | None = None,
    ) -> "FreeTextRequest":
        lines: list[TextLine] = []
        for block in response.get("Blocks", []):
            if block.get("BlockType") != "LINE" or not str(block.get("Text", "")).strip():
                continue
            box = block.get("Geometry", {}).get("BoundingBox", {})
            lines.append(
                TextLine(
                    text=str(block["Text"]).strip(),
                    page=int(block.get("Page", 1)),
                    top=float(box.get("Top", 0.0)),
                    left=float(box.get("Left", 0.0)),
                )
            )
        lines.sort(key=lambda line: (line.page, round(line.top, 4), line.left))
        return cls(
            lines=lines,
            source_page=source_page,
            manual_pdf_name=manual_pdf_name,
            component_name=component_name,
            sub_component_name=sub_component_name,
            product_name=product_name,
            page_document_bytes=page_document_bytes,
            page_document_mime_type=page_document_mime_type,
            nearby_context=nearby_context or {},
        )


class FreeTextExtractor:
    def __init__(self, gemini: GeminiClient) -> None:
        self.gemini = gemini

    def extract(self, request: FreeTextRequest) -> FreeTextExtractionResponse:
        if not request.lines:
            return FreeTextExtractionResponse()
        kwargs = {}
        if request.page_document_bytes:
            kwargs = {
                "document_bytes": request.page_document_bytes,
                "document_mime_type": request.page_document_mime_type,
            }
        response = self.gemini.generate_structured(
            self._prompt(request), FreeTextExtractionResponse, **kwargs
        )
        return self._enrich(response, request)

    @staticmethod
    def _enrich(
        response: FreeTextExtractionResponse, request: FreeTextRequest
    ) -> FreeTextExtractionResponse:
        rows: list[ExtractedSpareRow] = []
        for extracted in response.rows:
            values = extracted.values.model_copy(deep=True)
            confidence = extracted.confidence.model_copy(deep=True)
            if request.source_page is not None:
                values.page_no = str(request.source_page)
                confidence.page_no = ConfidenceLevel.HIGH
            if request.manual_pdf_name:
                values.manual_pdf_name = request.manual_pdf_name
                confidence.manual_pdf_name = ConfidenceLevel.HIGH
            if request.component_name:
                values.component_name = request.component_name
                confidence.component_name = ConfidenceLevel.HIGH
            if request.sub_component_name:
                values.sub_component_name = request.sub_component_name
                confidence.sub_component_name = ConfidenceLevel.HIGH
            if values.component_name and not values.sub_component_name:
                values.sub_component_name = values.component_name
                confidence.sub_component_name = confidence.component_name
            if values.name_of_spare:
                rows.append(ExtractedSpareRow(values=values, confidence=confidence))
        return FreeTextExtractionResponse(rows=rows)

    def extract_batch(self, requests: list[FreeTextRequest]) -> list[FreeTextExtractionResponse]:
        prompts = [self._prompt(request) for request in requests if request.lines]
        generated = iter(self.gemini.generate_structured_batch(prompts, FreeTextExtractionResponse))
        return [
            self._enrich(next(generated), request) if request.lines else FreeTextExtractionResponse()
            for request in requests
        ]

    @staticmethod
    def _prompt(request: FreeTextRequest) -> str:
        payload = request.model_dump(mode="json")
        return (
            "Extract genuine marine spare-part records from Textract LINE text. Pages may contain "
            "numbered lists, exploded-diagram callouts, repair kits, accessories, or paragraph-style "
            "records. Infer Component Name and Sub Component Name from page titles, drawing titles, "
            "drawing captions, product names, section names, table headers, OCR text, and nearby "
            "context when supported. Product names are valid evidence for the "
            "component hierarchy. Understand all languages and scripts, including Chinese, Japanese, "
            "Korean, and German. Translate Component Name, Sub Component Name, and Name Of Spare into "
            "concise technical English by meaning, not transliteration. For example, 船用离心通风机 "
            "means Marine Centrifugal Fan. Preserve brands, model numbers, part numbers, drawing "
            "numbers, and identifiers unchanged. Classify values semantically: DN200, 250x100, Φ500, "
            "and M12x1.5 belong in Size & Dimension and must never be returned as MfgPart No. "
            "MfgPart No is reserved for manufacturer/order/catalogue part identifiers. "
            "For Manufacturer, inspect the actual page image, top logo/header, explicit maker/company "
            "text, title block, contact details, and especially the bottommost footer/logo. Prefer an "
            "explicit full company name over logo interpretation. Never carry manufacturer context "
            "between pages or treat authors, ship owners, or MANUFACTURE NO. as the manufacturer. "
            "Section titles, equipment titles, page headers, and callout numbers alone are not spare "
            "names. Name Of Spare must contain only "
            "the English name; omit translations in every other language. Never invent values. Every "
            "row must have exactly the fixed 21 fields inside values; unavailable values are null. "
            "Return HIGH/MEDIUM/LOW confidence for every field and output only the declared JSON.\n"
            f"CANONICAL_FIELDS={json.dumps(list(TEMPLATE_COLUMNS))}\n"
            f"TEXTRACT_LINES={json.dumps(payload, ensure_ascii=False)}"
        )
