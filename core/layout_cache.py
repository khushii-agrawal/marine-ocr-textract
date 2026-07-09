"""Layout-signature cache shared across pages and manuals."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.synonym_store import normalize_synonym


def compute_layout_signature(
    headers: list[str] | tuple[str, ...],
    column_count: int,
    structure_features: dict[str, Any] | None = None,
) -> str:
    payload = {
        "headers": [normalize_synonym(header) for header in headers],
        "column_count": int(column_count),
        "structure": structure_features or {},
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def table_structure_features(table: list[list[str]], header_depth: int = 1) -> dict[str, int | float]:
    width = max((len(row) for row in table), default=0)
    cells = max(1, len(table) * max(1, width))
    populated = sum(bool(str(cell).strip()) for row in table for cell in row)
    return {
        "header_depth": max(0, int(header_depth)),
        # Coarse density avoids fragmenting one layout merely because another
        # manual has more data rows or a few blank cells.
        "density_bucket": round((populated / cells) * 4) / 4,
    }


@dataclass(frozen=True)
class LayoutCacheEntry:
    signature: str
    payload: dict[str, Any]
    mapper_version: str
    hit_count: int


class LayoutCache:
    def __init__(self, path: str | Path = "storage/layout_cache.sqlite3") -> None:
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
                """CREATE TABLE IF NOT EXISTS layout_mappings (
                    signature TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    mapper_version TEXT NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )

    def get(self, signature: str, *, mapper_version: str | None = None) -> LayoutCacheEntry | None:
        with self._lock, closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT * FROM layout_mappings WHERE signature = ?", (signature,)
            ).fetchone()
            if row is None or (mapper_version and row["mapper_version"] != mapper_version):
                return None
            connection.execute(
                "UPDATE layout_mappings SET hit_count = hit_count + 1 WHERE signature = ?", (signature,)
            )
            return LayoutCacheEntry(
                signature=signature,
                payload=json.loads(row["payload_json"]),
                mapper_version=row["mapper_version"],
                hit_count=int(row["hit_count"]) + 1,
            )

    def put(self, signature: str, payload: dict[str, Any], *, mapper_version: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        with self._lock, closing(self._connect()) as connection, connection:
            connection.execute(
                """INSERT INTO layout_mappings
                   (signature, payload_json, mapper_version, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(signature) DO UPDATE SET
                     payload_json=excluded.payload_json,
                     mapper_version=excluded.mapper_version,
                     updated_at=excluded.updated_at""",
                (signature, serialized, mapper_version, now, now),
            )
