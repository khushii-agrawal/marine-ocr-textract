"""AWS Textract client wrapper for synchronous and asynchronous jobs."""
import boto3
import os
from dotenv import load_dotenv

load_dotenv()

AWS_PROFILE = os.getenv("AWS_PROFILE", "ocr-textract-test")
AWS_REGION = os.getenv("AWS_REGION", "ap-south-1")


def get_textract_client():
    session = boto3.Session(profile_name=AWS_PROFILE, region_name=AWS_REGION)
    return session.client("textract")


def analyze_single_page_bytes(pdf_bytes: bytes) -> dict:
    """
    Sync Textract call for single-page document.
    Use this when minimized PDF has only 1 page.
    """
    client = get_textract_client()
    response = client.analyze_document(
        Document={"Bytes": pdf_bytes},
        FeatureTypes=["TABLES", "FORMS"]
    )
    return response


def analyze_multipage_via_s3(bucket: str, key: str) -> dict:
    """
    For multi-page PDFs — Textract sync API only supports 1 page,
    so for 2+ pages we must use async start_document_analysis.
    """
    client = get_textract_client()
    response = client.start_document_analysis(
        DocumentLocation={"S3Object": {"Bucket": bucket, "Name": key}},
        FeatureTypes=["TABLES", "FORMS"]
    )
    job_id = response["JobId"]
    return poll_for_completion(client, job_id)


def poll_for_completion(client, job_id: str, max_attempts: int = 30) -> dict:
    import time
    for _ in range(max_attempts):
        result = client.get_document_analysis(JobId=job_id)
        status = result["JobStatus"]
        if status in ("SUCCEEDED", "FAILED"):
            return result
        time.sleep(5)
    raise TimeoutError("Textract job did not complete in expected time")