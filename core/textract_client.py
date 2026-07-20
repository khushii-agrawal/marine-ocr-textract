"""AWS Textract calls with mandatory durable response caching."""

from __future__ import annotations

import os
import time

import boto3
from dotenv import load_dotenv

from core.ocr_cache import OCRCache

load_dotenv()

AWS_PROFILE = os.getenv("AWS_PROFILE")
AWS_REGION = os.getenv("AWS_REGION", "ap-south-1")
FEATURES = ("TABLES", "FORMS")


def get_textract_client():
    kwargs = {"region_name": AWS_REGION}
    if AWS_PROFILE:
        kwargs["profile_name"] = AWS_PROFILE
    session = boto3.Session(**kwargs)
    return session.client("textract")


def analyze_single_page_bytes(pdf_bytes: bytes) -> dict:
    """Uncached low-level call. Prefer ``analyze_single_page_cached``."""
    return get_textract_client().analyze_document(
        Document={"Bytes": pdf_bytes},
        FeatureTypes=list(FEATURES),
    )


def analyze_single_page_cached(
    pdf_bytes: bytes,
    *,
    source_filename: str = "",
    source_page: int | None = None,
    source_document_hash: str = "",
    cache: OCRCache | None = None,
) -> tuple[dict, bool, str]:
    cache = cache or OCRCache()
    response, cache_hit, path = cache.get_or_compute(
        pdf_bytes,
        provider="aws-textract",
        features=FEATURES,
        compute=lambda: analyze_single_page_bytes(pdf_bytes),
        metadata={"source_filename": source_filename, "source_page": source_page},
        identity=(f"source-sha256:{source_document_hash}|page:{source_page}|rotation-metadata-v1" if source_document_hash and source_page else None),
    )
    return response, cache_hit, str(path)


def analyze_multipage_via_s3(bucket: str, key: str) -> dict:
    client = get_textract_client()
    response = client.start_document_analysis(
        DocumentLocation={"S3Object": {"Bucket": bucket, "Name": key}},
        FeatureTypes=list(FEATURES),
    )
    return poll_for_completion(client, response["JobId"])


def poll_for_completion(client, job_id: str, max_attempts: int = 120) -> dict:
    """Poll and collect every paginated block from an asynchronous job."""
    first: dict | None = None
    for _ in range(max_attempts):
        result = client.get_document_analysis(JobId=job_id)
        status = result["JobStatus"]
        if status == "FAILED":
            raise RuntimeError(result.get("StatusMessage", "Textract analysis failed"))
        if status == "SUCCEEDED":
            first = result
            break
        time.sleep(5)
    if first is None:
        raise TimeoutError("Textract job did not complete in expected time")

    blocks = list(first.get("Blocks", []))
    token = first.get("NextToken")
    while token:
        page = client.get_document_analysis(JobId=job_id, NextToken=token)
        blocks.extend(page.get("Blocks", []))
        token = page.get("NextToken")
    first["Blocks"] = blocks
    first.pop("NextToken", None)
    return first
