import unittest

from core.field_mapper import group_parts_list_rows, map_to_template


class SpareNameValidationTests(unittest.TestCase):
    def test_merged_main_equipment_section_and_parent_rows_are_not_spares(self):
        rows = [
            {"POSITION_NUMBER": "1", "DESCRIPTION": "III Main Equipment", "MODEL": "III Main Equipment", "QTY": "III Main Equipment"},
            {"POSITION_NUMBER": "1.1", "DESCRIPTION": "I Marine PAC", "MODEL": "PAC-100", "QTY": "1"},
            {"POSITION_NUMBER": "2", "DESCRIPTION": "1414 Accessories", "MODEL": "1414 Accessories", "QTY": "1414 Accessories"},
            {"POSITION_NUMBER": "2.1", "DESCRIPTION": "Water seal", "MODEL": "7690/5", "QTY": "2"},
        ]
        mapped = map_to_template(group_parts_list_rows(rows), "Air Conditioning Unit", "manual.pdf", 7)
        self.assertEqual([row["Name Of Spare"] for row in mapped], ["Water seal"])

    def test_headers_status_and_categories_are_rejected(self):
        rows = [
            {"DESCRIPTION": "15: DWG No.:"},
            {"DESCRIPTION": "CRANKCASE Qty"},
            {"DESCRIPTION": "DELETED"},
            {"DESCRIPTION": "Installation Materials", "MODEL": "X1"},
            {"DESCRIPTION": "Mechanical Seal", "MODEL": "X2"},
        ]
        mapped = map_to_template(rows, "Pump", "manual.pdf", 1)
        self.assertEqual([row["Name Of Spare"] for row in mapped], ["Mechanical Seal"])

    def test_bilingual_ocr_prefixes_are_removed_but_acronyms_survive(self):
        rows = [
            {"DESCRIPTION": "EXE Metal hose", "MODEL": "P1"},
            {"DESCRIPTION": "KE'L' Fuse", "MODEL": "P2"},
            {"DESCRIPTION": "AC Motor", "MODEL": "P3"},
        ]
        mapped = map_to_template(rows, "HVAC", "manual.pdf", 1)
        self.assertEqual(
            [row["Name Of Spare"] for row in mapped],
            ["Metal hose", "Fuse", "AC Motor"],
        )

    def test_symbol_roman_and_cyrillic_prefix_noise_is_removed(self):
        rows = [
            {"DESCRIPTION": "# 0 * AUXILIARY RELAY"},
            {"DESCRIPTION": "# # # III II AUXILIARY RELAY"},
            {"DESCRIPTION": "ИГ FUSE"},
            {"DESCRIPTION": "# E THERMAL RELAY"},
            {"DESCRIPTION": "** & AC CONTACTOR"},
            {"DESCRIPTION": "# # BE THE # RTD MODULE"},
            {"DESCRIPTION": "2* E DEFROST RELAY"},
        ]
        mapped = map_to_template(rows, "Electrical Panel", "manual.pdf", 1)
        self.assertEqual(
            [row["Name Of Spare"] for row in mapped],
            [
                "AUXILIARY RELAY", "AUXILIARY RELAY", "FUSE", "THERMAL RELAY",
                "AC CONTACTOR", "RTD MODULE", "DEFROST RELAY",
            ],
        )

    def test_only_english_script_is_exported_as_spare_name(self):
        rows = [
            {"DESCRIPTION": "\u6c34\u5c01 Water seal"},
            {"DESCRIPTION": "\u041d\u0430\u0441\u043e\u0441 Pump"},
            {"DESCRIPTION": "Motor \u7535\u673a"},
            {"DESCRIPTION": "\u7535\u673a"},
            {"DESCRIPTION": "O-RING \u03a650"},
        ]
        mapped = map_to_template(rows, "System", "manual.pdf", 1)
        self.assertEqual(
            [row["Name Of Spare"] for row in mapped],
            ["Water seal", "Pump", "Motor", "O-RING DIA 50"],
        )

    def test_wide_letter_ocr_splits_are_repaired_before_noise_filtering(self):
        rows = [
            {"DESCRIPTION": "O RI NG", "MATERIAL": "SYNTHETI C RUBBER"},
            {"DESCRIPTION": "SPRI NG PI N", "MATERIAL": "SPRI NG STEEL"},
            {"DESCRIPTION": "RETAI N NG RI NG"},
            {"DESCRIPTION": "E RING"},
            {"DESCRIPTION": "ORING", "PART_NUMBER": "YA4504- 049- O"},
        ]
        mapped = map_to_template(rows, manual_pdf_name="Steering Gear.pdf")
        self.assertEqual(
            [row["Name Of Spare"] for row in mapped],
            ["O-RING", "SPRING PIN", "RETAINING RING", "E-RING", "O-RING"],
        )
        self.assertEqual(mapped[0]["Material"], "SYNTHETIC RUBBER")
        self.assertEqual(mapped[0]["Component Name"], "Steering Gear")
        self.assertEqual(mapped[0]["Sub Component Name"], "Steering Gear")
        self.assertEqual(mapped[-1]["MfgPart No"], "YA4504-049-O")


if __name__ == "__main__":
    unittest.main()
