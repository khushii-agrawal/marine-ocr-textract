import unittest

from core.feedback_store import apply_rules_to_rows, build_correction_rule


class FeedbackRuleTests(unittest.TestCase):
    def test_pdf_scoped_field_correction_applies_only_to_matching_pdf(self):
        rule = build_correction_rule(
            field_name="Manufacturer",
            wrong_value="Wrong Maker",
            correct_value="Correct Maker",
            scope="pdf",
            pdf_hash="pdf-a",
            manual_name="Manual.pdf",
        )
        rows = [{"Manufacturer": "Wrong Maker", "Page No": "1"}]

        corrected, applied = apply_rules_to_rows(
            rows,
            pdf_hash="pdf-a",
            manual_name="Manual.pdf",
            rules=[rule],
        )
        untouched, missed = apply_rules_to_rows(
            rows,
            pdf_hash="pdf-b",
            manual_name="Manual.pdf",
            rules=[rule],
        )

        self.assertEqual(corrected[0]["Manufacturer"], "Correct Maker")
        self.assertEqual(len(applied), 1)
        self.assertEqual(untouched[0]["Manufacturer"], "Wrong Maker")
        self.assertEqual(missed, [])

    def test_global_blank_field_rule_fills_only_empty_values(self):
        rule = build_correction_rule(
            field_name="Model",
            wrong_value="",
            correct_value="ABC-1",
            scope="global",
            pdf_hash="",
            manual_name="",
        )
        rows = [
            {"Model": "", "Page No": "1"},
            {"Model": "Existing", "Page No": "2"},
        ]

        corrected, applied = apply_rules_to_rows(
            rows,
            pdf_hash="any",
            manual_name="Any.pdf",
            rules=[rule],
        )

        self.assertEqual(corrected[0]["Model"], "ABC-1")
        self.assertEqual(corrected[1]["Model"], "Existing")
        self.assertEqual(len(applied), 1)


if __name__ == "__main__":
    unittest.main()
