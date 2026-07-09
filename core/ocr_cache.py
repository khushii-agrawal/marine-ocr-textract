"""Durable, content-addressed cache for paid OCR responses."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any


CACHE_FORMAT_VERSION = 1


class OCRCache:
    def __init__(self, root: str | Path = "storage/textract_output"):
        self.root = Path(root)

    @staticmethod
    def key(document_bytes: bytes, provider: str, features: Iterable[str], identity: str | None = None) -> str:
        digest = identity or hashlib.sha256(document_bytes).hexdigest()
        feature_key = ",".join(sorted(str(feature).upper() for feature in features))
        descriptor = f"v{CACHE_FORMAT_VERSION}|{provider.lower()}|{feature_key}|{digest}"
        return hashlib.sha256(descriptor.encode("utf-8")).hexdigest()

    def path_for(self, key: str, provider: str) -> Path:
        return self.root / provider.lower() / key[:2] / f"{key}.json.gz"

    def load(self, key: str, provider: str) -> dict | None:
        path = self.path_for(key, provider)
        if not path.exists():
            return None
        try:
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                payload = json.load(handle)
            return payload.get("response") if payload.get("cache_format_version") == CACHE_FORMAT_VERSION else None
        except (OSError, ValueError, TypeError):
            return None

    def save(self, key: str, provider: str, response: dict, metadata: dict | None = None) -> Path:
        path = self.path_for(key, provider)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
        payload = {
            "cache_format_version": CACHE_FORMAT_VERSION,
            "provider": provider,
            "saved_at_unix": time.time(),
            "metadata": metadata or {},
            "response": response,
        }
        with gzip.open(temporary, "wt", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"), default=str)
        os.replace(temporary, path)
        return path

    def get_or_compute(
        self,
        document_bytes: bytes,
        provider: str,
        features: Iterable[str],
        compute: Callable[[], dict],
        metadata: dict | None = None,
        lock_timeout: float = 120.0,
        identity: str | None = None,
    ) -> tuple[dict, bool, Path]:
        features = tuple(features)
        key = self.key(document_bytes, provider, features, identity=identity)
        path = self.path_for(key, provider)
        cached = self.load(key, provider)
        if cached is not None:
            return cached, True, path

        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(path.suffix + ".lock")
        deadline = time.monotonic() + lock_timeout
        owns_lock = False
        while time.monotonic() < deadline:
            try:
                descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.close(descriptor)
                owns_lock = True
                break
            except FileExistsError:
                cached = self.load(key, provider)
                if cached is not None:
                    return cached, True, path
                try:
                    if time.time() - lock_path.stat().st_mtime > lock_timeout:
                        lock_path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                time.sleep(0.25)
        if not owns_lock:
            raise TimeoutError(f"Timed out waiting for OCR cache lock: {lock_path}")

        try:
            # A second process might have completed immediately before our lock.
            cached = self.load(key, provider)
            if cached is not None:
                return cached, True, path
            response = compute()
            self.save(key, provider, response, {**(metadata or {}), "features": list(features)})
            return response, False, path
        finally:
            lock_path.unlink(missing_ok=True)
