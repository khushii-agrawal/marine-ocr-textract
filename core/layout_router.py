"""Automatic Textract page routing for table and free-text tiers."""

from __future__ import annotations

import re
from enum import Enum

from pydantic import BaseModel, ConfigDict


class ExtractionTier(str, Enum):
    TABLE = "TIER_A"
    FREE_TEXT = "TIER_B"


class RouteDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tier: ExtractionTier
    reason: str
    table_count: int = 0
    line_count: int = 0
    looks_like_numbered_list: bool = False


class LayoutRouter:
    def route(self, textract_response: dict) -> RouteDecision:
        blocks = textract_response.get("Blocks", [])
        by_id = {block.get("Id"): block for block in blocks if block.get("Id")}
        table_count = 0
        for block in blocks:
            if block.get("BlockType") != "TABLE":
                continue
            child_ids = [
                child_id
                for relationship in block.get("Relationships", [])
                if relationship.get("Type") == "CHILD"
                for child_id in relationship.get("Ids", [])
            ]
            if any(by_id.get(child_id, {}).get("BlockType") == "CELL" for child_id in child_ids):
                table_count += 1

        lines = [str(block.get("Text", "")).strip() for block in blocks if block.get("BlockType") == "LINE"]
        numbered = any(
            re.match(r"(?i)^\s*(?:no\s*[:.-]?\s*)?[a-z]?-?\d+[.)\s:-]", line)
            for line in lines
            if line
        )
        if table_count:
            return RouteDecision(
                tier=ExtractionTier.TABLE,
                reason="Textract returned at least one table with cells",
                table_count=table_count,
                line_count=len(lines),
                looks_like_numbered_list=numbered,
            )
        return RouteDecision(
            tier=ExtractionTier.FREE_TEXT,
            reason="No usable Textract table; semantic free-text fallback selected",
            line_count=len(lines),
            looks_like_numbered_list=numbered,
        )

