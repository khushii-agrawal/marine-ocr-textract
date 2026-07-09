"""Consistent confidence policy for deterministic and semantic evidence."""

from __future__ import annotations

from collections.abc import Mapping

from core.response_validator import ConfidenceLevel
from core.schema import TEMPLATE_COLUMNS


class ConfidenceScorer:
    SOURCE_LEVELS = {
        "exact": ConfidenceLevel.HIGH,
        "learned_synonym": ConfidenceLevel.HIGH,
        "layout_cache": ConfidenceLevel.HIGH,
        "gemini": ConfidenceLevel.MEDIUM,
        "context": ConfidenceLevel.LOW,
        "unknown": ConfidenceLevel.LOW,
    }

    @classmethod
    def for_source(cls, source: str) -> ConfidenceLevel:
        return cls.SOURCE_LEVELS.get(source, ConfidenceLevel.LOW)

    @staticmethod
    def complete(values: Mapping[str, object], supplied: Mapping[str, ConfidenceLevel | str]) -> dict[str, ConfidenceLevel]:
        result: dict[str, ConfidenceLevel] = {}
        for field in TEMPLATE_COLUMNS:
            raw = supplied.get(field, ConfidenceLevel.LOW)
            level = raw if isinstance(raw, ConfidenceLevel) else ConfidenceLevel(str(raw))
            result[field] = level if values.get(field) not in (None, "") else ConfidenceLevel.LOW
        return result

    @staticmethod
    def needs_review(values: Mapping[str, object], confidence: Mapping[str, ConfidenceLevel | str]) -> bool:
        if not values.get("Name Of Spare"):
            return True
        identity = ("MfgPart No", "Drwg.No", "Pos. No.")
        if not any(values.get(field) for field in identity):
            return True
        important = ("Name Of Spare", *identity)
        return any(
            values.get(field) and str(getattr(confidence.get(field), "value", confidence.get(field))) == "LOW"
            for field in important
        )
