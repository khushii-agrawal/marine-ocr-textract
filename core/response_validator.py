"""Strict contracts for semantic extraction responses."""

from __future__ import annotations

import re
import unicodedata
from enum import Enum
from typing import Any, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from core.field_mapper import repair_ocr_technical_text
from core.schema import extracted_pdf_name_for, looks_like_size_dimension


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, str_strip_whitespace=True)


class ConfidenceLevel(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class CanonicalField(str, Enum):
    COMPONENT_NAME = "Component Name"
    SUB_COMPONENT_NAME = "Sub Component Name"
    MANUFACTURER = "Manufacturer"
    MODEL = "Model"
    NAME_OF_SPARE = "Name Of Spare"
    MFG_PART_NO = "MfgPart No"
    DRAWING_NO = "Drwg.No"
    POSITION_NO = "Pos. No."
    SIZE_DIMENSION = "Size & Dimension"
    MATERIAL = "Material"
    REMARKS = "Remarks"
    OTHER_DETAILS = "Other details if any"
    PAGE_NO = "Page No"
    MANUAL_PDF_NAME = "Manual Pdf Name"
    REFERENCE_NO_1 = "Referance No 1"
    UOM = "UOM"
    EXTRACTED_PDF_NAME = "Extracted Pdf name if required"
    DRAWING_WITHOUT_POSITION = "Drawing Page Without Pos.No"
    DRAWING_WITH_POSITION = "Drawing Page With Pos.No"
    COLOUR_IDENTIFICATION = "Colour Identification"
    COMPONENT_LINKING = "Component Linking"


def _nullable(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if text.casefold() in {
        "", "-", "--", "null", "none", "nan", "n/a", "na", "unknown", "not available"
    }:
        return None
    return text


def _english_spare_name(value: Any) -> str | None:
    text = _nullable(value)
    if text is None:
        return None
    text = repair_ocr_technical_text(unicodedata.normalize("NFKC", text))
    text = re.sub(r"[^\x20-\x7E]+", " ", text)
    text = re.sub(r"\s+[/|]\s*$", "", text)
    text = re.sub(r"\s+", " ", text).strip(" /|,;-")
    normalized = re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()
    if normalized in {
        "description", "remarks", "material", "mat l", "qty", "q ty", "part no",
        "drawing no", "change replacement", "replaced by ident no",
    } or re.search(
        r"\b(?:corrected|changed|added|deleted|revised)\s+(?:spec|specification|text|note)\b",
        normalized,
    ):
        return None
    return text if re.search(r"[A-Za-z]", text) else None


def _identifier_or_none(value: Any) -> str | None:
    text = _nullable(value)
    if text is None:
        return None
    normalized = re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()
    if normalized in {
        "no", "drawing no", "pos no", "part no", "material", "material blank",
        "mat l", "qty", "q ty", "remarks",
    }:
        return None
    return re.sub(r"\s*-\s*", "-", text)


def _material_or_none(value: Any) -> str | None:
    text = _identifier_or_none(value)
    return repair_ocr_technical_text(text) if text else None


def _details_or_none(value: Any) -> str | None:
    text = _nullable(value)
    if text is None:
        return None
    normalized = re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()
    if (
        re.fullmatch(r"\d+\s*:\s*\d+", text)
        or normalized in {"a c e", "q ty", "remarks", "mat l", "1 q ty"}
        or not re.search(r"[A-Za-z0-9]", text)
    ):
        return None
    return text


class CanonicalSpareRow(StrictModel):
    component_name: str | None = Field(None, alias="Component Name")
    sub_component_name: str | None = Field(None, alias="Sub Component Name")
    manufacturer: str | None = Field(None, alias="Manufacturer")
    model: str | None = Field(None, alias="Model")
    name_of_spare: str | None = Field(None, alias="Name Of Spare")
    mfg_part_no: str | None = Field(None, alias="MfgPart No")
    drawing_no: str | None = Field(None, alias="Drwg.No")
    position_no: str | None = Field(None, alias="Pos. No.")
    size_dimension: str | None = Field(None, alias="Size & Dimension")
    material: str | None = Field(None, alias="Material")
    remarks: str | None = Field(None, alias="Remarks")
    other_details: str | None = Field(None, alias="Other details if any")
    page_no: str | None = Field(None, alias="Page No")
    manual_pdf_name: str | None = Field(None, alias="Manual Pdf Name")
    reference_no_1: str | None = Field(None, alias="Referance No 1")
    uom: str | None = Field(None, alias="UOM")
    extracted_pdf_name: str | None = Field(None, alias="Extracted Pdf name if required")
    drawing_without_position: str | None = Field(None, alias="Drawing Page Without Pos.No")
    drawing_with_position: str | None = Field(None, alias="Drawing Page With Pos.No")
    colour_identification: str | None = Field(None, alias="Colour Identification")
    component_linking: str | None = Field(None, alias="Component Linking")

    _clean_values = field_validator("*", mode="before")(_nullable)
    _english_name = field_validator("name_of_spare", mode="before")(_english_spare_name)
    _clean_identifiers = field_validator(
        "mfg_part_no", "drawing_no", "position_no", mode="before"
    )(_identifier_or_none)
    _clean_material = field_validator("material", mode="before")(_material_or_none)
    _clean_noise_details = field_validator(
        "remarks", "other_details", mode="before"
    )(_details_or_none)

    @model_validator(mode="after")
    def complete_component_hierarchy(self) -> "CanonicalSpareRow":
        if self.component_name and not self.sub_component_name:
            self.sub_component_name = self.component_name
        elif self.sub_component_name and not self.component_name:
            self.component_name = self.sub_component_name
        return self

    @model_validator(mode="after")
    def relocate_dimension_from_part_number(self) -> "CanonicalSpareRow":
        if not looks_like_size_dimension(self.mfg_part_no):
            return self
        dimension = self.mfg_part_no
        existing = self.size_dimension or ""
        values = [item.strip() for item in existing.split("\\") if item.strip()]
        if dimension and dimension.casefold() not in {item.casefold() for item in values}:
            values.append(dimension)
        self.size_dimension = "\\".join(values) or dimension
        self.mfg_part_no = None
        return self

    @model_validator(mode="after")
    def generate_extracted_pdf_name(self) -> "CanonicalSpareRow":
        self.extracted_pdf_name = extracted_pdf_name_for(self.sub_component_name) or None
        return self

    def canonical_dict(self) -> dict[str, str | None]:
        return self.model_dump(by_alias=True)


class FieldConfidence(StrictModel):
    component_name: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Component Name")
    sub_component_name: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Sub Component Name")
    manufacturer: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Manufacturer")
    model: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Model")
    name_of_spare: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Name Of Spare")
    mfg_part_no: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="MfgPart No")
    drawing_no: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Drwg.No")
    position_no: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Pos. No.")
    size_dimension: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Size & Dimension")
    material: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Material")
    remarks: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Remarks")
    other_details: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Other details if any")
    page_no: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Page No")
    manual_pdf_name: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Manual Pdf Name")
    reference_no_1: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Referance No 1")
    uom: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="UOM")
    extracted_pdf_name: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Extracted Pdf name if required")
    drawing_without_position: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Drawing Page Without Pos.No")
    drawing_with_position: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Drawing Page With Pos.No")
    colour_identification: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Colour Identification")
    component_linking: ConfidenceLevel = Field(ConfidenceLevel.LOW, alias="Component Linking")

    def canonical_dict(self) -> dict[str, str]:
        return {key: value.value for key, value in self.model_dump(by_alias=True).items()}


class ExtractedSpareRow(StrictModel):
    values: CanonicalSpareRow
    confidence: FieldConfidence = Field(default_factory=FieldConfidence)


class FreeTextExtractionResponse(StrictModel):
    rows: list[ExtractedSpareRow] = Field(default_factory=list)


class HeaderMapping(StrictModel):
    source_header: str
    canonical_field: CanonicalField | None = None
    confidence: ConfidenceLevel = ConfidenceLevel.MEDIUM


class ContextInference(StrictModel):
    component_name: str | None = Field(
        None,
        description="Parent equipment/system name translated into concise technical English",
    )
    sub_component_name: str | None = Field(
        None,
        description="Specific product/assembly/section translated into concise technical English",
    )
    manufacturer: str | None = Field(
        None,
        description="Manufacturer or brand name preserved in its official form",
    )
    model: str | None = Field(None, description="Model identifier preserved exactly")
    confidence: ConfidenceLevel = ConfidenceLevel.LOW

    _clean_values = field_validator(
        "component_name", "sub_component_name", "manufacturer", "model", mode="before"
    )(_nullable)


class HeaderMappingResponse(StrictModel):
    mappings: list[HeaderMapping] = Field(default_factory=list)
    context: ContextInference = Field(default_factory=ContextInference)


class SpareNameTranslation(StrictModel):
    row_index: int = Field(ge=0)
    english_name: str | None = None

    _english_name = field_validator("english_name", mode="before")(_english_spare_name)


class SpareNameTranslationResponse(StrictModel):
    translations: list[SpareNameTranslation] = Field(default_factory=list)


class PageSemanticResponse(StrictModel):
    context: ContextInference = Field(default_factory=ContextInference)
    translations: list[SpareNameTranslation] = Field(default_factory=list)


ModelT = TypeVar("ModelT", bound=BaseModel)


class ResponseValidationError(ValueError):
    pass


class ResponseValidator:
    @staticmethod
    def validate(payload: str | bytes | dict[str, Any] | BaseModel, model: type[ModelT]) -> ModelT:
        try:
            if isinstance(payload, model):
                return payload
            if isinstance(payload, BaseModel):
                return model.model_validate(payload.model_dump())
            if isinstance(payload, (str, bytes)):
                return model.model_validate_json(payload)
            return model.model_validate(payload)
        except (ValidationError, ValueError, TypeError) as error:
            if isinstance(error, ValidationError):
                issues: list[str] = []
                for issue in error.errors(include_url=False, include_input=False)[:3]:
                    location = ".".join(str(part) for part in issue.get("loc", ())) or "response"
                    issues.append(f"{location}: {issue.get('msg', 'invalid value')}")
                detail = "; ".join(issues)
            else:
                detail = str(error).strip()
            if len(detail) > 400:
                detail = detail[:397] + "..."
            suffix = f": {detail}" if detail else ""
            raise ResponseValidationError(
                f"Invalid structured response for {model.__name__}{suffix}"
            ) from error
