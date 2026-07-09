# Hybrid marine spare-parts extraction

The production path is deterministic first, Gemini second, review last.

1. AWS Textract remains the source of OCR text, table cells, geometry, and page order.
2. Pages containing usable tables route to Tier A. Existing parsing extracts rows. Gemini sees only headers, a few sample rows, and page context, and may map unresolved headers or infer page context.
3. Pages without usable tables route to Tier B. Gemini converts ordered Textract lines into the fixed 21-field schema.
4. Every response is validated by Pydantic with unknown fields forbidden. Missing values become `null`; `Name Of Spare` is restricted to English-script text.
5. Low-confidence or identity-poor rows are listed for human review in Streamlit and in the JSON bundle.

## Cost controls

- Raw AWS responses keep using the existing source-page OCR cache.
- Header meanings are persisted in `storage/semantic_synonyms.sqlite3`.
- Table mappings are cached in `storage/layout_cache.sqlite3` by normalized headers, column count, and coarse structural features—not by PDF or page.
- A learned synonym is checked before layout cache; Gemini is called only for unresolved headers.
- Both SQLite stores use WAL, bounded waits, short-lived connections, and process-local locks.

## Configuration

Set `GEMINI_API_KEY` (or `GOOGLE_GEMINI_API_KEY`) in `.env`. The default model is `gemini-3.5-flash-lite`, with `gemini-3.5-flash` as the fallback. Grounded extraction uses a total attempt budget of 4 by default, split into two Lite attempts followed by two Flash attempts. If the key is absent or both Gemini models fail, table extraction continues deterministically; Tier B pages are marked for review.

Grounded structured responses use `GEMINI_MAX_OUTPUT_TOKENS=32768` by default to avoid incomplete JSON on pages containing many records. This can be overridden in `.env`.

Gemini requests enforce JSON Schema output, retry 429/5xx failures with exponential backoff and jitter, and use one SDK client per thread. Batch helpers use bounded worker concurrency.

## Validation

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m tools.run_canary_matrix
```

The canary command reuses cached Textract responses. It does not claim 100% accuracy: the current 12-layout representative-page micro row F1 is documented in `docs/canary_results.md`.
