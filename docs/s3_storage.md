# S3 storage setup

The app can keep local storage for development and switch uploaded/generated files
plus Textract OCR cache to S3 in deployment.

## Environment

```env
APP_STORAGE_BACKEND=s3
OCR_CACHE_BACKEND=s3
S3_BUCKET=your-private-bucket-name
S3_PREFIX=marine-ocr
AWS_REGION=ap-south-1
```

For local development, leave `APP_STORAGE_BACKEND` unset or set it to `local`.

On a production EC2/ECS deployment, prefer an IAM role attached to the server/task.
Do not set `AWS_PROFILE` there. Keep `AWS_PROFILE` only for local development.

## What goes to S3

- `uploads/...`: original uploaded PDFs.
- `processed/...`: selected/corrected PDFs, extraction JSON, reviewed workbooks,
  and generated XLSM files.
- `textract_output/...`: compressed Textract JSON cache when
  `OCR_CACHE_BACKEND=s3`.

Keep the bucket private, enable default encryption, block public access, and add
a lifecycle policy once you know how long the company wants to retain manuals and
OCR responses.
