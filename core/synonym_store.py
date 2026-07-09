"""Thread-safe, durable manufacturer header synonym learning."""

from __future__ import annotations

import re
import sqlite3
import threading
import unicodedata
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from core.response_validator import ConfidenceLevel
from core.schema import TEMPLATE_COLUMNS


def normalize_synonym(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").upper().replace("&", " AND ")
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9]+", " ", text)).strip()


@dataclass(frozen=True)
class SynonymRecord:
    raw_header: str
    normalized_header: str
    canonical_field: str
    source: str
    confidence: ConfidenceLevel
    usage_count: int


class SynonymStore:
    def __init__(self, path: str | Path = "storage/semantic_synonyms.sqlite3") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    def _initialize(self) -> None:
        with self._lock, closing(self._connect()) as connection, connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS synonyms (
                    normalized_header TEXT PRIMARY KEY,
                    raw_header TEXT NOT NULL,
                    canonical_field TEXT NOT NULL,
                    source TEXT NOT NULL,
                    confidence TEXT NOT NULL,
                    usage_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )

    def get(self, header: str, *, count_usage: bool = True) -> SynonymRecord | None:
        normalized = normalize_synonym(header)
        if not normalized:
            return None
        with self._lock, closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT * FROM synonyms WHERE normalized_header = ?", (normalized,)
            ).fetchone()
            if row is None:
                return None
            if count_usage:
                connection.execute(
                    "UPDATE synonyms SET usage_count = usage_count + 1 WHERE normalized_header = ?",
                    (normalized,),
                )
            return SynonymRecord(
                raw_header=row["raw_header"],
                normalized_header=normalized,
                canonical_field=row["canonical_field"],
                source=row["source"],
                confidence=ConfidenceLevel(row["confidence"]),
                usage_count=int(row["usage_count"]) + int(count_usage),
            )

    def put(
        self,
        header: str,
        canonical_field: str,
        *,
        source: str = "gemini",
        confidence: ConfidenceLevel = ConfidenceLevel.MEDIUM,
    ) -> None:
        if canonical_field not in TEMPLATE_COLUMNS:
            raise ValueError(f"Unknown canonical field: {canonical_field}")
        normalized = normalize_synonym(header)
        if not normalized:
            raise ValueError("Header cannot be empty")
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, closing(self._connect()) as connection, connection:
            existing = connection.execute(
                "SELECT source, confidence FROM synonyms WHERE normalized_header = ?", (normalized,)
            ).fetchone()
            if existing and existing["source"] == "reviewed" and source != "reviewed":
                return
            connection.execute(
                """INSERT INTO synonyms
                   (normalized_header, raw_header, canonical_field, source, confidence, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(normalized_header) DO UPDATE SET
                     raw_header=excluded.raw_header,
                     canonical_field=excluded.canonical_field,
                     source=excluded.source,
                     confidence=excluded.confidence,
                     updated_at=excluded.updated_at""",
                (normalized, header.strip(), canonical_field, source, confidence.value, now, now),
            )
