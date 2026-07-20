"""Local/S3 object storage for uploaded and generated application files."""

from __future__ import annotations

import json
import os
import posixpath
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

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

load_dotenv()


def _clean_relative_key(key: str | Path) -> str:
    text = str(key).replace("\\", "/").strip("/")
    parts = [part for part in text.split("/") if part and part not in {".", ".."}]
    return "/".join(parts)


def safe_filename(name: str, default: str = "file") -> str:
    """Keep uploaded object names readable without allowing path traversal."""
    cleaned = Path(str(name or default)).name
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", cleaned).strip(" .")
    return cleaned or default


class ObjectStorage:
    def __init__(
        self,
        *,
        backend: str | None = None,
        local_root: str | Path = "storage",
        bucket: str | None = None,
        prefix: str | None = None,
        region: str | None = None,
        profile: str | None = None,
    ) -> None:
        self.backend = (backend or os.getenv("APP_STORAGE_BACKEND") or "local").casefold()
        self.local_root = Path(local_root)
        self.bucket = bucket or os.getenv("S3_BUCKET") or os.getenv("AWS_S3_BUCKET")
        self.prefix = _clean_relative_key(prefix or os.getenv("S3_PREFIX") or "marine-ocr")
        self.region = region or os.getenv("AWS_REGION") or "ap-south-1"
        self.profile = profile if profile is not None else os.getenv("AWS_PROFILE")
        self._client = None

        if self.backend not in {"local", "s3"}:
            raise ValueError("APP_STORAGE_BACKEND must be either 'local' or 's3'")
        if self.backend == "s3" and not self.bucket:
            raise ValueError("S3_BUCKET is required when APP_STORAGE_BACKEND=s3")

    @property
    def enabled_s3(self) -> bool:
        return self.backend == "s3"

    def _s3_client(self):
        if boto3 is None:
            raise RuntimeError("boto3 is required when APP_STORAGE_BACKEND=s3")
        if self._client is None:
            kwargs: dict[str, str] = {"region_name": self.region}
            if self.profile:
                kwargs["profile_name"] = self.profile
            self._client = boto3.Session(**kwargs).client("s3")
        return self._client

    def _s3_key(self, relative_key: str | Path) -> str:
        key = _clean_relative_key(relative_key)
        return posixpath.join(self.prefix, key) if self.prefix else key

    def location_for(self, relative_key: str | Path) -> str:
        key = _clean_relative_key(relative_key)
        if self.enabled_s3:
            return f"s3://{self.bucket}/{self._s3_key(key)}"
        return str(self.local_root / key)

    def put_bytes(
        self,
        relative_key: str | Path,
        data: bytes,
        *,
        content_type: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> str:
        key = _clean_relative_key(relative_key)
        if self.enabled_s3:
            extra: dict[str, Any] = {}
            if content_type:
                extra["ContentType"] = content_type
            if metadata:
                extra["Metadata"] = {str(k): str(v) for k, v in metadata.items()}
            self._s3_client().put_object(
                Bucket=self.bucket,
                Key=self._s3_key(key),
                Body=data,
                **extra,
            )
            return self.location_for(key)

        path = self.local_root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)

    def put_json(self, relative_key: str | Path, payload: dict[str, Any]) -> str:
        data = json.dumps(payload, indent=2, ensure_ascii=False, default=str).encode("utf-8")
        return self.put_bytes(relative_key, data, content_type="application/json")

    def put_file(
        self,
        relative_key: str | Path,
        source_path: str | Path,
        *,
        content_type: str | None = None,
    ) -> str:
        return self.put_bytes(
            relative_key,
            Path(source_path).read_bytes(),
            content_type=content_type,
        )

    def read_json(self, location: str | Path) -> dict[str, Any]:
        text_location = str(location)
        if text_location.startswith("s3://"):
            bucket, key = self._parse_s3_uri(text_location)
            try:
                response = self._s3_client().get_object(Bucket=bucket, Key=key)
            except ClientError as error:
                raise OSError(str(error)) from error
            return json.loads(response["Body"].read().decode("utf-8"))
        return json.loads(Path(location).read_text(encoding="utf-8"))

    def overwrite_json(self, location: str | Path, payload: dict[str, Any]) -> str:
        text_location = str(location)
        data = json.dumps(payload, indent=2, ensure_ascii=False, default=str).encode("utf-8")
        if text_location.startswith("s3://"):
            bucket, key = self._parse_s3_uri(text_location)
            self._s3_client().put_object(
                Bucket=bucket,
                Key=key,
                Body=data,
                ContentType="application/json",
            )
            return text_location

        path = Path(location)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)

    @staticmethod
    def _parse_s3_uri(uri: str) -> tuple[str, str]:
        parsed = urlparse(uri)
        if parsed.scheme != "s3" or not parsed.netloc or not parsed.path.strip("/"):
            raise ValueError(f"Invalid S3 URI: {uri}")
        return parsed.netloc, parsed.path.strip("/")


def get_object_storage() -> ObjectStorage:
    return ObjectStorage()
