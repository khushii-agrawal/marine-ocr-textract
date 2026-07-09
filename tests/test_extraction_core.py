import tempfile
import unittest
from pathlib import Path

from core.evaluator import evaluate_rows
from core.field_mapper import group_parts_list_rows, map_to_template
from core.ocr_cache import OCRCache
from core.ocr_preprocessor import prepare_page_for_ocr
from core.page_parser import manual_name_from_scoped_filename, page_expression_from_filename, pages_from_filename
from core.schema import TEMPLATE_COLUMNS, filename_fallback_record_pages
from core.table_parser import infer_page_context, rows_to_dicts


class PageSelectionTests(unittest.TestCase):
    def test_reads_explicit_filename_scope(self):
        name = "65000K FAN Pg 2-6, 10, 19-31.pdf"
        self.assertEqual(page_expression_from_filename(name), "2-6, 10, 19-31")
        pages, invalid = pages_from_filename(name, 49)
        self.assertEqual(pages[:6], [2, 3, 4, 5, 6, 10])
        self.assertEqual(pages[-1], 31)
        self.assertEqual(invalid, [])
        self.assertEqual(manual_name_from_scoped_filename(name), "65000K FAN.pdf")


class HeaderAndMappingTests(unittest.TestCase):
    def test_filename_context_gate_targets_only_unresolved_record_pages(self):
        pages = filename_fallback_record_pages(
            [
                {"Page No": "3", "Name Of Spare": "Seal", "Component Name": "Pump Manual"},
                {"Page No": "4", "Name Of Spare": "Bearing", "Component Name": "Pump Assembly"},
                {"Page No": "5", "Name Of Spare": "Gasket", "Component Name": "Pump Manual"},
                {"Page No": "6", "Component Name": "Pump Manual"},
            ],
            explicit_context_by_page={"3": False, "4": False, "5": True, "6": False},
            manual_pdf_name="Pump Manual.pdf",
        )
        self.assertEqual(pages, ["3"])

    def test_bilingual_spare_names_keep_only_explicit_english_half(self):
        rows = [
            {"POSITION_NUMBER": "1", "DESCRIPTION": "Federpaket spring pack"},
            {"POSITION_NUMBER": "2", "DESCRIPTION": "Zwischenstueck / intermediate piece"},
            {"POSITION_NUMBER": "3", "DESCRIPTION": "Tellerfeder disc spring"},
        ]
        mapped = map_to_template(group_parts_list_rows(rows))
        self.assertEqual(
            [row["Name Of Spare"] for row in mapped],
            ["spring pack", "intermediate piece", "disc spring"],
        )

    def test_german_quantity_header_is_not_position_number(self):
        rows, unmatched = rows_to_dicts([
            ["Pos. Item", "Anzahl number", "Benennung designation"],
            ["1", "28", "Federpaket spring pack"],
        ])
        self.assertEqual(unmatched, [])
        self.assertEqual(rows[0]["POSITION_NUMBER"], "1")
        self.assertEqual(rows[0]["QTY"], "28")

    def test_page_context_reads_german_drawing_title_block(self):
        def line(text, top, left, width=0.08):
            return {
                "BlockType": "LINE", "Text": text,
                "Geometry": {"BoundingBox": {
                    "Top": top, "Left": left, "Width": width, "Height": 0.01,
                }},
            }

        context = infer_page_context({"Blocks": [
            line("Benennung Designation", 0.84, 0.60),
            line("D 69/2", 0.87, 0.64),
            line("Daempfer / Damper", 0.89, 0.64),
            line("Zeichn Drg Nr.", 0.84, 0.82),
            line("G1 05450 B", 0.88, 0.83),
        ]})
        self.assertEqual(context["COMPONENT"], "Damper")
        self.assertEqual(context["SUBCOMPONENT"], "Damper")
        self.assertEqual(context["MODEL"], "D 69/2")
        self.assertEqual(context["DRAWING_NUMBER"], "G1 05450 B")

    def test_context_uses_spare_cover_title_and_ocr_maker_label(self):
        def line(text, top, left, width=0.12):
            return {
                "BlockType": "LINE", "Text": text,
                "Geometry": {"BoundingBox": {
                    "Top": top, "Left": left, "Width": width, "Height": 0.01,
                }},
            }

        context = infer_page_context({"Blocks": [
            line("DESCRIPTION", 0.07, 0.40),
            line("(DATE)", 0.07, 0.56),
            line("HYDRAULIC STEERING SYSTEM", 0.79, 0.50, 0.30),
            line("LIST OF SPARE PARTS AND TOOL FOR", 0.82, 0.51, 0.35),
            line("PUMP AND VALVE ASSEMBLY", 0.84, 0.51, 0.30),
            line("MAKER S NAME", 0.90, 0.16, 0.15),
            line("EXAMPLE HEAVY INDUSTRIES", 0.90, 0.43, 0.30),
            line("& ADDRESS", 0.92, 0.16, 0.12),
            line("MARINE EQUIPMENT CO., LTD.", 0.92, 0.43, 0.30),
        ]})

        self.assertEqual(context["COMPONENT"], "HYDRAULIC STEERING SYSTEM")
        self.assertEqual(context["SUBCOMPONENT"], "PUMP AND VALVE ASSEMBLY")
        self.assertEqual(
            context["MANUFACTURER"],
            "EXAMPLE HEAVY INDUSTRIES MARINE EQUIPMENT CO., LTD",
        )

    def test_context_does_not_carry_across_source_pages(self):
        grouped = group_parts_list_rows([
            {
                "SOURCE_PAGE": "1", "POSITION_NUMBER": "1", "DESCRIPTION": "Bolt",
                "COMPONENT": "Pump", "MANUFACTURER": "Maker One",
            },
            {"SOURCE_PAGE": "2", "POSITION_NUMBER": "2", "DESCRIPTION": "Nut"},
        ])
        self.assertNotIn("COMPONENT", grouped[1])
        self.assertNotIn("MANUFACTURER", grouped[1])

    def test_user_manufacturer_overrides_extracted_manufacturer(self):
        raw = [{
            "DESCRIPTION": "Bearing",
            "MANUFACTURER": "Extracted Maker",
        }]
        user = map_to_template(raw, manufacturer_name="User Maker")[0]
        extracted = map_to_template(raw)[0]
        self.assertEqual(user["Manufacturer"], "User Maker")
        self.assertEqual(extracted["Manufacturer"], "Extracted Maker")

    def test_extracted_pdf_name_tracks_final_sub_component(self):
        first = map_to_template([{
            "DESCRIPTION": "Fan",
            "SUBCOMPONENT": "CO2RoomExhaustFan",
            "EXTRACTED_PDF": "stale.pdf",
        }])[0]
        changed = map_to_template([{
            "DESCRIPTION": "Fan",
            "SUBCOMPONENT": "EngineRoomFan",
        }])[0]
        self.assertEqual(
            first["Extracted Pdf name if required"], "CO2RoomExhaustFan.pdf"
        )
        self.assertEqual(
            changed["Extracted Pdf name if required"], "EngineRoomFan.pdf"
        )

    def test_dimensions_are_never_exported_as_part_numbers(self):
        for value in ("DN200", "250x100", "Φ500", "M12x1.5"):
            with self.subTest(value=value):
                row = map_to_template([{
                    "DESCRIPTION": "Fitting",
                    "PART_NUMBER": value,
                }])[0]
                self.assertEqual(row["Size & Dimension"], value)
                self.assertEqual(row["MfgPart No"], "")

    def test_real_part_number_with_dimension_like_prefix_is_retained(self):
        row = map_to_template([{
            "DESCRIPTION": "Fitting",
            "PART_NUMBER": "DN200-A",
        }])[0]
        self.assertEqual(row["MfgPart No"], "DN200-A")
        self.assertEqual(row["Size & Dimension"], "")

    def test_dimension_in_template_default_is_also_relocated(self):
        row = map_to_template(
            [{"DESCRIPTION": "Flange"}],
            context={"MfgPart No": "250x100"},
        )[0]
        self.assertEqual(row["MfgPart No"], "")
        self.assertEqual(row["Size & Dimension"], "250x100")

    def test_multiline_and_ocr_variant_headers(self):
        table = [
            ["", "PART", "", "MAKER"],
            ["POS. NO.", "NO.", "DESIGNATION", ""],
            ["001", "AB-10", "Eye bolt", "MHI"],
        ]
        rows, unmatched = rows_to_dicts(table)
        self.assertEqual(unmatched, [])
        self.assertEqual(rows[0]["POSITION_NUMBER"], "001")
        self.assertEqual(rows[0]["PART_NUMBER"], "AB-10")
        self.assertEqual(rows[0]["DESCRIPTION"], "Eye bolt")
        self.assertEqual(rows[0]["MANUFACTURER"], "MHI")

    def test_electrical_fields_are_preserved(self):
        raw = [{
            "DEVICE": "001F1", "QTY": "2", "DESCRIPTION": "Circuit breaker",
            "NAV_NUMBER": "40961", "MANUFACTURER": "SCHNEIDER",
            "PART_NUMBER": "24264", "TYPE_NUMBER": "C60N",
        }]
        row = map_to_template(group_parts_list_rows(raw), "Emergency DB", "manual.pdf", 45)[0]
        self.assertEqual(row["MfgPart No"], "C60N")
        self.assertEqual(row["Referance No 1"], "Model: 24264")
        self.assertIn("NAV.No: 40961", row["Other details if any"])
        self.assertIn("Device: 001F1", row["Other details if any"])
        self.assertEqual(tuple(row), TEMPLATE_COLUMNS)

    def test_same_description_different_positions_not_deduplicated(self):
        rows = [
            {"DESCRIPTION": "Bolt", "POSITION_NUMBER": "1"},
            {"DESCRIPTION": "Bolt", "POSITION_NUMBER": "2"},
        ]
        self.assertEqual(len(group_parts_list_rows(rows)), 2)

    def test_headerless_illustrated_catalogue(self):
        table = [
            ["1", "51.01102-6164", "CRANKCASE ASSEMBLY", "1", "KURBELGEHAUSE"],
            ["2", "51.01105-1162", "BEARING CAP", "6", "LAGERDECKEL"],
            ["3", "06.22022-3061", "DOWEL PIN", "12", "ZYLINDERSTIFT"],
        ]
        rows, unmatched = rows_to_dicts(table)
        self.assertEqual(unmatched, [])
        self.assertEqual(rows[0]["POSITION_NUMBER"], "1")
        self.assertEqual(rows[0]["PART_NUMBER"], "51.01102-6164")
        self.assertEqual(rows[0]["DESCRIPTION"], "CRANKCASE ASSEMBLY")

    def test_headerless_continuation_skips_blank_rows_and_duplicate_position_column(self):
        table = [["", "", "", "", "", "", "", ""] for _ in range(10)] + [
            ["60", "BEARI NG PI N", "RA1100-211-1", "", "60", "SPECI AL STEEL", "2", "DB0600-432-0"],
            ["59", "PLUG", "", "", "59", "SPECI AL STEEL", "2", "YA4501-003-0"],
            ["58", "PLUG", "", "", "58", "SPECI AL STEEL", "1", "352-201-801-3"],
        ]
        rows, unmatched = rows_to_dicts(table)
        self.assertEqual(unmatched, [])
        self.assertEqual(rows[0]["POSITION_NUMBER"], "60")
        self.assertEqual(rows[0]["PART_NUMBER"], "DB0600-432-0")
        self.assertEqual(rows[0]["QTY"], "2")
        self.assertEqual(rows[0]["MATERIAL"], "SPECI AL STEEL")
        self.assertEqual(rows[-1]["DRAWING_NUMBER"], "RA1100-211-1")

    def test_duplicate_part_and_drawing_columns_do_not_concatenate_values(self):
        table = [
            ["MARKS", "DESCRI PTI ON", "DRAWING NO", "DRAWING NO", "DRW PART NO", "MATERI ALS", "VORK", "PART NO"],
            ["42", "O RI NG", "RA1100-211-1", "RA1100-211-1", "42", "SYNTHETI C RUBBER", "2", "361-031-060-1"],
        ]
        rows, unmatched = rows_to_dicts(table)
        self.assertEqual(unmatched, [])
        self.assertEqual(rows[0]["PART_NUMBER"], "361-031-060-1")
        self.assertEqual(rows[0]["DRAWING_NUMBER"], "RA1100-211-1")
        self.assertEqual(rows[0]["QTY"], "2")

    def test_parts_list_model_column_becomes_part_number(self):
        raw = [{"POSITION_NUMBER": "1", "DESCRIPTION": "Display Unit", "MODEL": "NWZ-1650", "QTY": "1"}]
        row = map_to_template(raw, "Echo Sounder", "manual.pdf", 19, context={"model": "JFE-400"})[0]
        self.assertEqual(row["Model"], "JFE-400")
        self.assertEqual(row["MfgPart No"], "NWZ-1650")

    def test_column_headers_below_drawing_rows(self):
        table = [
            ["001", "TILLER", "NT-20A", "SC480"],
            ["002", "EYE BOLT", "M76-525", "S25C"],
            ["NO.", "DESCRIPTION", "PART NO.", "MATERIAL"],
        ]
        rows, _ = rows_to_dicts(table)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["PART_NUMBER"], "NT-20A")

    def test_repeated_footer_headers_still_parse_rows_above(self):
        table = [
            ["1", "Motor", "M-1", "STEEL"],
            ["NO.", "DESCRIPTION", "PART NO.", "MATERIAL"],
            ["NO.", "DESCRIPTION", "PART NO.", "MATERIAL"],
        ]
        rows, _ = rows_to_dicts(table)
        self.assertEqual([row["DESCRIPTION"] for row in rows], ["Motor"])

    def test_long_drawing_table_detects_headers_printed_after_data(self):
        table = [
            [str(position), "-", f"Part {position}", "SUS304", "1", "-", "-"]
            for position in range(33, 0, -1)
        ]
        table.append([
            "POS NO", "DRAWING NO", "DESCRIPTION", "MAT'L", "Q'TY", "KG/UNIT", "REMARKS"
        ])

        rows, unmatched = rows_to_dicts(table)

        self.assertEqual(unmatched, [])
        self.assertEqual(len(rows), 33)
        self.assertEqual(rows[0]["POSITION_NUMBER"], "33")
        self.assertEqual(rows[0]["DESCRIPTION"], "Part 33")
        self.assertEqual(rows[0]["MATERIAL"], "SUS304")
        self.assertNotIn("PART_NUMBER", rows[0])

    def test_first_data_row_is_not_mistaken_for_repeated_header(self):
        table = [
            ["NO.", "NAME", "MODEL", "Q'TY", "REMARKS"],
            ["1", "Display Unit", "NWZ-1650", "1", "Desktop Mount"],
        ]
        rows, _ = rows_to_dicts(table)
        self.assertEqual(len(rows), 1)


class CacheAndEvaluationTests(unittest.TestCase):
    def test_compact_ocr_page_is_not_reencoded(self):
        payload = b"small page"
        prepared, metadata = prepare_page_for_ocr(payload)
        self.assertEqual(prepared, payload)
        self.assertEqual(metadata["format"], "pdf")

    def test_cache_avoids_second_compute(self):
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            cache = OCRCache(directory)
            first = cache.get_or_compute(b"page", "aws", ("TABLES",), lambda: calls.append(1) or {"Blocks": []})
            second = cache.get_or_compute(b"page", "aws", ("TABLES",), lambda: calls.append(2) or {})
        self.assertFalse(first[1])
        self.assertTrue(second[1])
        self.assertEqual(calls, [1])

    def test_source_page_identity_survives_reserialization(self):
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            cache = OCRCache(directory)
            cache.get_or_compute(b"pdf serialization one", "aws", ("TABLES",), lambda: calls.append(1) or {"Blocks": []}, identity="source:abc|page:7")
            result = cache.get_or_compute(b"different bytes, same source page", "aws", ("TABLES",), lambda: calls.append(2) or {}, identity="source:abc|page:7")
        self.assertTrue(result[1])
        self.assertEqual(calls, [1])

    def test_exact_rows_score_full_accuracy(self):
        row = {column: "" for column in TEMPLATE_COLUMNS}
        row.update({"Name Of Spare": "Bolt", "MfgPart No": "A-1", "Page No": "9"})
        report = evaluate_rows([row], [dict(row)])
        self.assertEqual(report["row_f1"], 1.0)
        self.assertEqual(report["fields"]["MfgPart No"]["exact"], 1.0)

    def test_out_of_scope_truth_does_not_reduce_accuracy(self):
        page_9 = {column: "" for column in TEMPLATE_COLUMNS}
        page_9.update({"Name Of Spare": "Bolt", "MfgPart No": "A-1", "Page No": "9"})
        report = evaluate_rows([page_9], [dict(page_9)])
        self.assertEqual(report["expected_rows"], 1)


if __name__ == "__main__":
    unittest.main()
