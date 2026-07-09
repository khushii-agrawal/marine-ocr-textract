# PDF dataset review

No paid OCR calls were made for this review. Page scope is taken from the final
`Pg ...` expression in each filename. When that expression is absent, workbook
page values are only an audit hint, not an automatically trusted extraction
scope.

| Dataset | PDF pages | Selected pages | Reviewed rows in scope | Native text | Layout notes |
|---|---:|---:|---:|---|---|
| VOLUME I | 777 | no filename scope | 1,095 total | none | Scanned illustrated catalogue; `Item no / Qty / Designation`; drawing/plate and maker occur outside the table. |
| Auxiliary Engine | 134 | no filename scope | scope unresolved | none | Scanned exploded drawings; many tables have no header row; page top/bottom contains drawing, model, assembly and text-table IDs. Workbook page values reach 368 and therefore are not physical PDF indices. |
| Test 1 Electrical | 53 | 47–53 (7) | 54 | yes | `DEVICE / QTY / DESCRIPTION / NAV. NUMBER / MANUFACTURER / PART NUMBER / TYPE NUMBER / PAGE`; component title is in the bottom title block. |
| Test 2 Electrical | 54 | 45–54 (10) | 104 | yes | Same electrical layout as Test 1. In reviewed output, source `TYPE NUMBER` is the manufacturing part number and source `PART NUMBER` is retained as model/reference. |
| Test 3 Yard drawings | 781 | 69–197 (129) | 568 | none | Scanned multi-level drawing list with `ITEM NO / NAME / MAT'L / PLATE-DRAWING NO / PART / REMARKS`; title block at bottom. |
| Test 4 Packing/equipment | 274 | 32 | 418 | yes | Equipment lists use `Name / Type / Code No. / Qty / Remarks`; `Type` behaves as a part/model identifier, not the parent equipment model. |
| Test 5 Pump | 962 | 28 | 1,303 | yes | Several layouts. Pump list has duplicated `Denomination` columns (parent equipment vs spare), plus `Index / Item / Pump-Type / Q'ty / Ident-No.`. |
| Test 6 Navigation | 339 | 26 | 210 | mostly | Simple `NO. / NAME / MODEL / Q'TY / REMARKS` tables plus schematic pages where items are free text rather than table rows. |
| Test 7 Fan | 49 | 19 | 54 | mixed | Bilingual multi-row specification tables and drawings; many technical columns must be preserved as additional details. |
| Test 8 HVAC | 432 | 23 | 412 | yes | Hierarchical sections (`Main Equipment`, `Accessories`, `Spare part`, `Tool`) with `Item / Tag No. / Description / Model / Unit / Quantity / Remarks`. |
| Test 9 Steering Gear | 144 | 30 | 307 | mixed | Large engineering drawings; compact material list and title block on right/bottom; many selected pages require OCR. |
| Test 10 Fire | 216 | 41 | 40 | yes | Data sheets and material lists (`NO / QTY / DESCRIPTION / MATERIAL / DATASHEET`); system/component and data-sheet number live in the bottom block. |

Across the filename-scoped Test 1–10 set there are 345 selected physical pages.
Across all 12 audit scopes there are 559 candidate pages and 5,893 workbook rows,
but the first two scopes require confirmation. The source layouts are not one
uniform “parts list”, so extraction is normalized into neutral concepts before
mapping to the fixed 21-column template.

The generated detailed machine-readable audit is written to
`storage/processed/dataset_audit.json` by:

```powershell
python -m tools.audit_dataset "tests\Test for OCR" --output storage\processed\dataset_audit.json
```
