# Twelve-layout AWS canary results

This is a representative-page test, not a claim that every selected page in all
12 PDFs is accurate. One reviewed page was run from each PDF. Component,
sub-component, extracted-PDF name, and page classification were supplied through
the same context fields exposed by the application; table parsing itself used
the shared generic logic.

| Dataset | Page | Expected | Predicted | Matched | Row F1 |
|---|---:|---:|---:|---:|---:|
| VOLUME I | 24 | 3 | 3 | 3 | 1.000 |
| Auxiliary Engine | 12 | 23 | 14 | 14 | 0.757 |
| Electrical 11L | 47 | 22 | 22 | 22 | 1.000 |
| Fire CO2 | 100 | 1 | 1 | 1 | 1.000 |
| Electrical 12EP | 45 | 19 | 19 | 19 | 1.000 |
| Yard drawing | 72 | 1 | 3 | 1 | 0.500 |
| Packing list | 18 | 21 | 21 | 21 | 1.000 |
| Pump | 12 | 30 | 24 | 24 | 0.889 |
| Navigation | 19 | 11 | 10 | 10 | 0.952 |
| Fan | 19 | 2 | 5 | 2 | 0.571 |
| HVAC | 7 | 19 | 19 | 19 | 1.000 |
| Steering gear | 9 | 3 | 3 | 3 | 1.000 |

Aggregate: 155 expected rows, 144 predicted, 139 matched. Micro precision
96.53%, recall 89.68%, and row F1 92.98%. Seven of twelve representative pages
have row F1 1.0. Field-level accuracy is lower because manufacturer/model/title
block metadata is not consistently labelled and some reviewed workbooks apply
business filtering that the source table itself does not express.

Generic improvements validated by this matrix:

- top-, multi-row-, bottom-, and absent-header detection;
- Textract merged row/column reconstruction;
- page-level data-sheet and drawing context;
- hierarchical section and explicit spare-table handling;
- oversized-page rasterization for synchronous OCR limits;
- unknown-column preservation and one-time learned header overrides;
- durable page cache keyed by original PDF hash and physical page number.

Remaining gaps are primarily selection semantics rather than simple header
aliases. Yard and packing pages contain valid source rows that the reviewed
workbook intentionally excludes; auxiliary and pump pages contain rows Textract
did not recover or split across independent tables. These need confidence-based
review and business rules, not manufacturer-name conditionals.

Hybrid-layer regression (2026-06-29): all twelve pages were rerun from the AWS
cache after the Tier A/Tier B integration and retained the aggregate figures
above. Gemini was not called because no API key was configured; its structured
response, retry, synonym, layout-cache, routing, and English-only behavior are
covered with deterministic fake-client unit tests.
