"""Durable, content-addressed cache for paid OCR responses."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - exercised only in minimal local envs.
    def load_dotenv() -> bool:
        return False

try:
    import boto3
    from botocore.exceptions import ClientError
except ImportError:  # pragma: no cover - exercised only in minimal local envs.
    boto3 = None

    class ClientError(Exception):
        pass


CACHE_FORMAT_VERSION = 1
load_dotenv()


class OCRCache:
    def __init__(
        self,
        root: str | Path = "storage/textract_output",
        *,
        backend: str | None = None,
        bucket: str | None = None,
        prefix: str | None = None,
    ):
        self.root = Path(root)
        self.backend = (
            backend
            or os.getenv("OCR_CACHE_BACKEND")
            or os.getenv("APP_STORAGE_BACKEND")
            or "local"
        ).casefold()
        self.bucket = bucket or os.getenv("S3_BUCKET") or os.getenv("AWS_S3_BUCKET")
        self.prefix = str(prefix or os.getenv("S3_PREFIX") or "marine-ocr").strip("/")
        self.region = os.getenv("AWS_REGION", "ap-south-1")
        self.profile = os.getenv("AWS_PROFILE")
        self._s3_client = None
        if self.backend not in {"local", "s3"}:
            raise ValueError("OCR cache backend must be either 'local' or 's3'")
        if self.backend == "s3" and not self.bucket:
            raise ValueError("S3_BUCKET is required when OCR cache backend is s3")

    @staticmethod
    def key(document_bytes: bytes, provider: str, features: Iterable[str], identity: str | None = None) -> str:
        digest = identity or hashlib.sha256(document_bytes).hexdigest()
        feature_key = ",".join(sorted(str(feature).upper() for feature in features))
        descriptor = f"v{CACHE_FORMAT_VERSION}|{provider.lower()}|{feature_key}|{digest}"
        return hashlib.sha256(descriptor.encode("utf-8")).hexdigest()

    def path_for(self, key: str, provider: str) -> str | Path:
        if self.backend == "s3":
            return f"s3://{self.bucket}/{self.s3_key_for(key, provider)}"
        return self.root / provider.lower() / key[:2] / f"{key}.json.gz"

    def s3_key_for(self, key: str, provider: str) -> str:
        parts = [
            part.strip("/")
            for part in (
                self.prefix,
                "textract_output",
                provider.lower(),
                key[:2],
                f"{key}.json.gz",
            )
            if str(part).strip("/")
        ]
        return "/".join(parts)

    def lock_path_for(self, key: str, provider: str) -> Path:
        return self.root / ".locks" / provider.lower() / key[:2] / f"{key}.lock"

    def _client(self):
        if boto3 is None:
            raise RuntimeError("boto3 is required when OCR cache backend is s3")
        if self._s3_client is None:
            kwargs: dict[str, str] = {"region_name": self.region}
            if self.profile:
                kwargs["profile_name"] = self.profile
            self._s3_client = boto3.Session(**kwargs).client("s3")
        return self._s3_client

    @staticmethod
    def _decode_payload(data: bytes) -> dict | None:
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as handle:
                payload = json.loads(handle.read().decode("utf-8"))
            return payload.get("response") if payload.get("cache_format_version") == CACHE_FORMAT_VERSION else None
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return None

    @staticmethod
    def _encode_payload(provider: str, response: dict, metadata: dict | None = None) -> bytes:
        payload = {
            "cache_format_version": CACHE_FORMAT_VERSION,
            "provider": provider,
            "saved_at_unix": time.time(),
            "metadata": metadata or {},
            "response": response,
        }
        buffer = io.BytesIO()
        with gzip.GzipFile(fileobj=buffer, mode="wb") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))
        return buffer.getvalue()

    def load(self, key: str, provider: str) -> dict | None:
        if self.backend == "s3":
            try:
                response = self._client().get_object(
                    Bucket=self.bucket,
                    Key=self.s3_key_for(key, provider),
                )
            except ClientError as error:
                code = error.response.get("Error", {}).get("Code")
                if code in {"NoSuchKey", "404", "NotFound"}:
                    return None
                raise
            return self._decode_payload(response["Body"].read())

        path = self.path_for(key, provider)
        if not path.exists():
            return None
        try:
            return self._decode_payload(path.read_bytes())
        except (OSError, ValueError, TypeError):
            return None

    def save(self, key: str, provider: str, response: dict, metadata: dict | None = None) -> str | Path:
        if self.backend == "s3":
            self._client().put_object(
                Bucket=self.bucket,
                Key=self.s3_key_for(key, provider),
                Body=self._encode_payload(provider, response, metadata),
                ContentType="application/json",
                ContentEncoding="gzip",
            )
            return self.path_for(key, provider)

        path = self.path_for(key, provider)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
        temporary.write_bytes(self._encode_payload(provider, response, metadata))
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

        lock_path = self.lock_path_for(key, provider)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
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
