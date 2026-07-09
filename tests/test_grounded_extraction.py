import unittest
from unittest.mock import patch

from core.grounded_extractor import (
    GroundedExtractionResult,
    GroundedContext,
    GroundedPageExtractor,
    GroundedPageResponse,
    GroundedRecord,
    IgnoredRegion,
)
from core.extraction_router import ExtractionRouter, PageExtractionRequest
from core.layout_router import ExtractionTier
from core.response_validator import CanonicalSpareRow, FieldConfidence


class GroundedExtractionTests(unittest.TestCase):
    def test_four_attempt_budget_is_split_across_primary_and_fallback(self):
        class Gemini:
            model = "gemini-3.5-flash-lite"
            fallback_model = "gemini-3.5-flash"

            def __init__(self):
                self.kwargs = None

            def generate_structured(self, prompt, response_model, **kwargs):
                self.kwargs = kwargs
                return GroundedPageResponse()

        gemini = Gemini()
        extractor = GroundedPageExtractor(gemini)
        with patch.dict("os.environ", {
            "GEMINI_GROUNDED_MAX_ATTEMPTS": "4",
            "GEMINI_MAX_OUTPUT_TOKENS": "32768",
        }):
            extractor.extract(
                {"Blocks": [{"BlockType": "LINE", "Id": "L1", "Text": "1 Bearing"}]},
                source_page=13,
                document_bytes=b"%PDF",
            )

        self.assertEqual(gemini.kwargs["model_attempts"], [2, 2])
        self.assertEqual(gemini.kwargs["max_output_tokens"], 32768)
        self.assertTrue(gemini.kwargs["allow_model_fallback"])
        self.assertTrue(gemini.kwargs["fallback_on_failure"])
        self.assertTrue(gemini.kwargs["retry_on_failure"])

    def test_grounding_rejects_noise_clears_unsupported_values_and_deduplicates(self):
        response = GroundedPageResponse(
            context=GroundedContext(
                component_name="Pressure Regulating Valve",
                sub_component_name="Pressure Regulating Valve",
                manufacturer="Hyundai Heavy Industries",
                drawing_no="B92-100775-1",
                evidence_line_ids=["title"],
            ),
            records=[
                GroundedRecord(
                    name_of_spare="Gasket",
                    position_no="33",
                    mfg_part_no="TBAAF2100",
                    material="AFM37",
                    evidence_line_ids=["row33"],
                ),
                GroundedRecord(
                    name_of_spare="Gasket",
                    position_no="33",
                    mfg_part_no="TBAAF2100",
                    material="AFM37",
                    evidence_line_ids=["row33"],
                ),
                GroundedRecord(
                    name_of_spare="Bolt",
                    position_no="20",
                    mfg_part_no="MADE-UP-99",
                    material="8.8",
                    evidence_line_ids=["row20"],
                ),
                GroundedRecord(
                    name_of_spare="Corrected spec.",
                    mfg_part_no="SUS304",
                    evidence_line_ids=["revision"],
                ),
                GroundedRecord(
                    record_kind="drawing_summary",
                    name_of_spare="Pressure Regulating Valve",
                    drawing_no="B92-100775-1",
                    evidence_line_ids=["title"],
                ),
            ],
            ignored_regions=[IgnoredRegion(
                role="revision_history",
                reason="Administrative change log",
                evidence_line_ids=["revision"],
            )],
        )
        line_text = {
            "title": "Identification No. B92-100775-1 Pressure regulating valve",
            "row33": "33 GASKET TBAAF2100 1",
            "row20": "20 BOLT 8.8 6",
            "revision": "130311 Corrected spec. KYJ HSK KJC LCS * *",
        }

        result = GroundedPageExtractor._validate_and_enrich(
            response,
            line_text,
            source_page=494,
            manual_pdf_name="manual.pdf",
            component_name="",
            sub_component_name="",
            manufacturer_name="",
            source_rows=[{
                "POSITION_NUMBER": "33",
                "DESCRIPTION": "GASKET",
                "MATERIAL": "TBAAF2100",
                "REMARKS": "AFM37",
            }],
        )

        self.assertEqual(len(result.rows), 2)
        self.assertEqual(result.rejected_records, 1)
        self.assertEqual(result.ignored_region_count, 1)
        gasket, bolt = [row.canonical_dict() for row in result.rows]
        self.assertEqual(gasket["Component Name"], "Pressure Regulating Valve")
        self.assertEqual(gasket["Sub Component Name"], "Pressure Regulating Valve")
        self.assertEqual(gasket["Drwg.No"], "B92-100775-1")
        self.assertEqual(gasket["Pos. No."], "33")
        self.assertEqual(gasket["Material"], "TBAAF2100")
        self.assertIsNone(gasket["MfgPart No"])
        self.assertEqual(gasket["Remarks"], "AFM37")
        self.assertIsNone(bolt["MfgPart No"])
        self.assertEqual(bolt["Material"], "8.8")

    def test_drawing_summary_keeps_context_but_never_becomes_a_spare_row(self):
        response = GroundedPageResponse(
            context=GroundedContext(
                component_name="Hydraulic Power Unit",
                sub_component_name="Hydraulic Power Unit",
                manufacturer="Example Marine Industries Co., Ltd.",
                drawing_no="HPU-100-01",
                evidence_line_ids=["title", "maker"],
            ),
            records=[GroundedRecord(
                record_kind="drawing_summary",
                name_of_spare="Hydraulic Power Unit Arrangement",
                drawing_no="HPU-100-01",
                evidence_line_ids=["title"],
            )],
        )
        result = GroundedPageExtractor._validate_and_enrich(
            response,
            {
                "title": "Hydraulic Power Unit Arrangement HPU-100-01",
                "maker": "Example Marine Industries Co., Ltd.",
            },
            source_page=7,
            manual_pdf_name="Hydraulic Manual.pdf",
            component_name="",
            sub_component_name="",
            manufacturer_name="",
        )

        self.assertTrue(result.context_only)
        self.assertEqual(result.page_role, "context_only")
        self.assertEqual(result.rows, [])
        self.assertEqual(result.context.component_name, "Hydraulic Power Unit")
        self.assertEqual(
            result.context.manufacturer,
            "Example Marine Industries Co., Ltd.",
        )

    def test_prompt_covers_parallel_tables_and_non_record_regions(self):
        prompt = GroundedPageExtractor._prompt(
            [{"id": "L1", "text": "POS NO DESCRIPTION", "top": 0.8, "left": 0.5}],
            256,
        )
        self.assertIn("parallel or side-by-side", prompt)
        self.assertIn("revision history", prompt)
        self.assertIn("Identification No.", prompt)
        self.assertIn("evidence", prompt)

    def test_export_contract_removes_null_markers_and_lone_dashes(self):
        row = CanonicalSpareRow.model_validate({
            "Name Of Spare": "Seal",
            "Manufacturer": "nan",
            "Remarks": "-",
            "Other details if any": "1:1",
            "Drwg.No": "No.:",
        }).canonical_dict()
        self.assertIsNone(row["Manufacturer"])
        self.assertIsNone(row["Remarks"])
        self.assertIsNone(row["Other details if any"])
        self.assertIsNone(row["Drwg.No"])

    def test_canonical_contract_repairs_spacing_for_every_extraction_route(self):
        row = CanonicalSpareRow.model_validate({
            "Name Of Spare": "O RING FOR OIL CYLINDER",
            "Drwg.No": "N76-E10 -1535",
            "MfgPart No": "YA4501- 003- 0",
            "Material": "SYNTHETI C RUBBER",
        }).canonical_dict()
        self.assertEqual(row["Name Of Spare"], "O-RING FOR OIL CYLINDER")
        self.assertEqual(row["Drwg.No"], "N76-E10-1535")
        self.assertEqual(row["MfgPart No"], "YA4501-003-0")
        self.assertEqual(row["Material"], "SYNTHETIC RUBBER")

    def test_router_carries_compatible_manufacturer_within_component_only(self):
        full = "MITSUBISHI HEAVY INDUSTRIES MARINE MACHINERY & EQUIPMENT CO., LTD."

        def result(component, manufacturer):
            return GroundedExtractionResult(
                rows=[CanonicalSpareRow.model_validate({
                    "Component Name": component,
                    "Name Of Spare": "O-RING",
                    "Manufacturer": manufacturer,
                })],
                confidence=[FieldConfidence()],
            )

        class Gemini:
            configured = True

        class Grounded:
            def __init__(self):
                self.results = iter([
                    result("Electro-Hydraulic Steering Gear", full),
                    result("Electro-Hydraulic Steering Gear", None),
                    result("Electro-Hydraulic Steering Gear", "MITSUBISHI HEAVY INDUSTRIES"),
                    result("Emergency Generator", None),
                    result("Electro-Hydraulic Steering Gear", None),
                ])

            def extract(self, *args, **kwargs):
                return next(self.results)

        router = ExtractionRouter(gemini=Gemini(), grounded_extractor=Grounded())

        def extract(page):
            return router.extract_page(PageExtractionRequest(
                textract_response={
                    "_page_document_bytes": b"pdf",
                    "Blocks": [{"BlockType": "LINE", "Text": "O RING"}],
                },
                source_page=page,
                use_grounded_vision=True,
            ))

        router.begin_document("steering")
        self.assertEqual(extract(17).rows[0].manufacturer, full)
        carried = extract(19)
        self.assertEqual(carried.rows[0].manufacturer, full)
        self.assertEqual(carried.confidence[0].manufacturer, "MEDIUM")
        self.assertEqual(extract(20).rows[0].manufacturer, full)
        self.assertIsNone(extract(21).rows[0].manufacturer)
        router.begin_document("another-run")
        self.assertIsNone(extract(22).rows[0].manufacturer)

    def test_manufacturer_evidence_check_tolerates_ocr_line_splits(self):
        response = {"Blocks": [
            {"BlockType": "LINE", "Text": "MITSUBISHI HEAVY INDUSTRIES"},
            {"BlockType": "LINE", "Text": "MARINE MACHINERY & EQUIPMENT CO., LTD."},
        ]}
        self.assertTrue(
            ExtractionRouter._manufacturer_visible_on_page(
                "MITSUBISHI HEAVY INDUSTRIES MARINE MACHINERY & EQUIPMENT CO., LTD",
                response,
            )
        )
        self.assertFalse(
            ExtractionRouter._manufacturer_visible_on_page(
                "MHI SHIMONOSEKI SHIPYARD & MACHINERY WORKS",
                response,
            )
        )

    def test_context_only_page_supplies_maker_without_emitting_output_row(self):
        maker = "Example Marine Systems Co., Ltd."

        class Gemini:
            configured = True

        class Grounded:
            def __init__(self):
                self.results = iter([
                    GroundedExtractionResult(
                        context=GroundedContext(
                            component_name="Steering System",
                            sub_component_name="Steering System",
                            manufacturer=maker,
                            evidence_line_ids=["title"],
                        ),
                        context_only=True,
                        page_role="context_only",
                    ),
                    GroundedExtractionResult(
                        rows=[CanonicalSpareRow.model_validate({
                            "Component Name": "Generic Manual",
                            "Name Of Spare": "Seal",
                        })],
                        confidence=[FieldConfidence()],
                    ),
                ])

            def extract(self, *args, **kwargs):
                return next(self.results)

        router = ExtractionRouter(gemini=Gemini(), grounded_extractor=Grounded())
        router.begin_document("generic-manual")

        def request(page):
            return router.extract_page(PageExtractionRequest(
                textract_response={
                    "_page_document_bytes": b"pdf",
                    "Blocks": [{"BlockType": "LINE", "Text": "drawing"}],
                },
                source_page=page,
                manual_pdf_name="Generic Manual.pdf",
                use_grounded_vision=True,
            ))

        context_page = request(1)
        record_page = request(2)
        self.assertTrue(context_page.context_only)
        self.assertEqual(context_page.rows, [])
        self.assertEqual(record_page.rows[0].component_name, "Steering System")
        self.assertEqual(record_page.rows[0].manufacturer, maker)

    def test_router_uses_grounded_pilot_when_enabled_and_page_image_exists(self):
        class Gemini:
            configured = True

        class Grounded:
            def __init__(self):
                self.calls = 0

            def extract(self, *args, **kwargs):
                self.calls += 1
                return GroundedExtractionResult(
                    rows=[CanonicalSpareRow.model_validate({
                        "Name Of Spare": "Bearing",
                        "MfgPart No": "A-1",
                    })],
                    confidence=[FieldConfidence()],
                    ignored_region_count=2,
                )

        grounded = Grounded()
        router = ExtractionRouter(gemini=Gemini(), grounded_extractor=grounded)
        result = router.extract_page(PageExtractionRequest(
            textract_response={
                "_page_document_bytes": b"pdf",
                "Blocks": [{"BlockType": "LINE", "Text": "1 Bearing A-1"}],
            },
            source_page=9,
            use_grounded_vision=True,
        ))

        self.assertEqual(grounded.calls, 1)
        self.assertEqual(result.route.tier, ExtractionTier.FREE_TEXT)
        self.assertEqual(result.rows[0].mfg_part_no, "A-1")
        self.assertTrue(result.gemini_used)
        self.assertEqual(result.warnings, [])


if __name__ == "__main__":
    unittest.main()
