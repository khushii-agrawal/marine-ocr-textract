import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.extraction_router import ExtractionRouter, PageExtractionRequest
from core.field_mapper import map_to_template
from core.freetext_extractor import FreeTextExtractor, FreeTextRequest, TextLine
from core.gemini_client import GeminiClient
from core.layout_cache import LayoutCache, compute_layout_signature
from core.layout_router import ExtractionTier, LayoutRouter, RouteDecision
from core.llm_header_mapper import LLMHeaderMapper, TableSemanticRequest
from core.response_validator import (
    CanonicalSpareRow,
    ConfidenceLevel,
    ContextInference,
    ExtractedSpareRow,
    FreeTextExtractionResponse,
    HeaderMapping,
    HeaderMappingResponse,
    PageSemanticResponse,
    ResponseValidationError,
    ResponseValidator,
)
from core.schema import TEMPLATE_COLUMNS
from core.synonym_store import SynonymStore


class FakeSemanticClient:
    configured = True

    def __init__(self, response):
        self.response = response
        self.calls = 0

    def generate_structured(self, prompt, response_model, **kwargs):
        self.calls += 1
        return self.response

    def generate_structured_batch(self, prompts, response_model):
        self.calls += len(prompts)
        return [self.response for _ in prompts]


class ContractTests(unittest.TestCase):
    def test_sub_component_alone_also_becomes_component(self):
        row = CanonicalSpareRow.model_validate({
            "Sub Component Name": "CO2 Room Exhaust Fan",
            "Name Of Spare": "Bearing",
        })
        values = row.canonical_dict()
        self.assertEqual(values["Component Name"], "CO2 Room Exhaust Fan")
        self.assertEqual(values["Sub Component Name"], "CO2 Room Exhaust Fan")

    def test_canonical_pdf_name_is_regenerated_when_sub_component_changes(self):
        row = CanonicalSpareRow.model_validate({
            "Sub Component Name": "CO2RoomExhaustFan",
            "Extracted Pdf name if required": "stale.pdf",
        })
        self.assertEqual(
            row.canonical_dict()["Extracted Pdf name if required"],
            "CO2RoomExhaustFan.pdf",
        )

    def test_semantic_response_relocates_dimension_from_part_number(self):
        row = CanonicalSpareRow.model_validate({
            "Name Of Spare": "Flange",
            "MfgPart No": "Φ500",
        })
        values = row.canonical_dict()
        self.assertIsNone(values["MfgPart No"])
        self.assertEqual(values["Size & Dimension"], "Φ500")

    def test_canonical_schema_is_exact_and_english_only(self):
        row = CanonicalSpareRow.model_validate({"Name Of Spare": "BEARING 轴承"})
        result = row.canonical_dict()
        self.assertEqual(tuple(result), TEMPLATE_COLUMNS)
        self.assertEqual(result["Name Of Spare"], "BEARING")
        self.assertIsNone(result["MfgPart No"])

    def test_extra_model_fields_are_rejected(self):
        with self.assertRaises(ResponseValidationError) as raised:
            ResponseValidator.validate({"Name Of Spare": "Bolt", "invented": "x"}, CanonicalSpareRow)
        self.assertIn("invented", str(raised.exception))
        self.assertIn("Extra inputs are not permitted", str(raised.exception))


class CacheAndMappingTests(unittest.TestCase):
    def test_exact_page_semantics_are_not_paid_twice(self):
        fake = FakeSemanticClient(PageSemanticResponse(
            context=ContextInference(manufacturer="DongHwa Entec")
        ))
        with tempfile.TemporaryDirectory() as directory:
            mapper = LLMHeaderMapper(
                fake,
                synonym_store=SynonymStore(Path(directory) / "synonyms.db"),
                layout_cache=LayoutCache(Path(directory) / "layouts.db"),
            )
            request = TableSemanticRequest(
                headers=["Description"],
                page_document_bytes=b"%PDF same page",
            )
            first = mapper.analyze_page(["Bearing"], request)
            second = mapper.analyze_page(["Bearing"], request)
        self.assertEqual(first.context.manufacturer, "DongHwa Entec")
        self.assertEqual(second.context.manufacturer, "DongHwa Entec")
        self.assertEqual(fake.calls, 1)

    def test_semantic_request_excludes_page_pdf_from_json_prompt_payload(self):
        request = TableSemanticRequest(
            headers=["Description"],
            page_document_bytes=b"%PDF-binary",
            bottommost_text=["DongHwa Entec"],
        )
        payload = request.model_dump(mode="json")
        self.assertNotIn("page_document_bytes", payload)
        self.assertEqual(payload["bottommost_text"], ["DongHwa Entec"])

    def test_context_prompt_requires_semantic_translation_to_english(self):
        prompt = LLMHeaderMapper._context_prompt(TableSemanticRequest(
            headers=["名称"],
            nearby_text=["船用离心通风机"],
            manual_metadata={"product_name": "船用离心通风机"},
        ))
        self.assertIn("any language", prompt.casefold())
        self.assertIn("rather than transliteration", prompt)
        for evidence in ("page/drawing titles", "captions", "section and table titles", "headers"):
            self.assertIn(evidence, prompt)
        self.assertIn("broad parent equipment/system", prompt)
        self.assertIn("nearest specific product", prompt)
        self.assertIn("company name alone", prompt)
        self.assertIn("classification societies", prompt)
        self.assertIn("never from a drawing, serial, project, or part number", prompt)

    def test_header_prompt_uses_semantics_and_only_source_mappable_fields(self):
        prompt = LLMHeaderMapper._prompt(
            TableSemanticRequest(
                headers=["NO.", "CODE", "DESCRIPTION", "QTY"],
                sample_rows=[["1", "A-10", "Bearing", "2"]],
            ),
            ["CODE", "QTY"],
        )
        self.assertIn("complete header band", prompt)
        self.assertIn("representative sample values", prompt)
        self.assertIn("Quantity is not UOM", prompt)
        self.assertIn("manufacturer text attached to a company", prompt)
        self.assertIn('"MfgPart No"', prompt)
        self.assertNotIn('"Manual Pdf Name"', prompt)
        self.assertNotIn('"Extracted Pdf name if required"', prompt)

    def test_table_spare_name_prompt_requires_english_only_without_row_changes(self):
        prompt = LLMHeaderMapper._spare_name_prompt(
            ["Federpaket spring pack", "Tellerfeder"],
            TableSemanticRequest(headers=["Benennung designation"]),
        )
        self.assertIn("return only the English name", prompt)
        self.assertIn("do not merge, split, reorder, or invent rows", prompt)
        self.assertIn("German", prompt)

    def test_layout_signature_ignores_manual_and_is_stable(self):
        first = compute_layout_signature(["ITEM CODE", "DESCRIPTION"], 2, {"header_depth": 1})
        second = compute_layout_signature(["item-code", "description"], 2, {"header_depth": 1})
        changed = compute_layout_signature(["ITEM CODE", "DESCRIPTION", "QTY"], 3, {"header_depth": 1})
        self.assertEqual(first, second)
        self.assertNotEqual(first, changed)

    def test_unseen_mapping_is_learned_and_not_paid_twice(self):
        response = HeaderMappingResponse(mappings=[HeaderMapping(
            source_header="ITEM CODE",
            canonical_field="MfgPart No",
            confidence=ConfidenceLevel.HIGH,
        )])
        fake = FakeSemanticClient(response)
        with tempfile.TemporaryDirectory() as directory:
            mapper = LLMHeaderMapper(
                fake,
                synonym_store=SynonymStore(Path(directory) / "synonyms.db"),
                layout_cache=LayoutCache(Path(directory) / "layouts.db"),
            )
            request = TableSemanticRequest(
                headers=["ITEM CODE", "DESCRIPTION"],
                sample_rows=[["A-1", "Bearing"]],
                structure_features={"header_depth": 1},
            )
            first = mapper.resolve(request)
            second = mapper.resolve(request)
        self.assertTrue(first.gemini_used)
        self.assertFalse(second.gemini_used)
        self.assertEqual(fake.calls, 1)
        self.assertEqual(first.confidence["ITEM CODE"], ConfidenceLevel.MEDIUM)
        remapped = mapper.apply_to_rows([{"ITEM CODE": "A-1", "DESCRIPTION": "Bearing"}], first)
        self.assertEqual(remapped[0]["PART_NUMBER"], "A-1")


class RoutingAndFallbackTests(unittest.TestCase):
    def test_free_text_manufacturer_priority_is_user_then_extracted_then_gemini(self):
        generated = FreeTextExtractionResponse(rows=[ExtractedSpareRow(
            values=CanonicalSpareRow.model_validate({
                "Manufacturer": "Gemini Maker",
                "Name Of Spare": "Bearing",
            })
        )])
        response = {"Blocks": [
            {
                "BlockType": "LINE",
                "Text": "Manufacturer: Extracted Maker",
                "Geometry": {"BoundingBox": {"Top": 0.05, "Left": 0.05}},
            },
            {"BlockType": "LINE", "Text": "1 Bearing"},
        ]}
        user_router = ExtractionRouter(gemini=FakeSemanticClient(generated))
        user = user_router.extract_page(PageExtractionRequest(
            textract_response=response,
            source_page=1,
            manufacturer_name="User Maker",
        )).canonical_dicts()[0]
        extracted_router = ExtractionRouter(gemini=FakeSemanticClient(generated))
        extracted = extracted_router.extract_page(PageExtractionRequest(
            textract_response=response,
            source_page=1,
        )).canonical_dicts()[0]
        self.assertEqual(user["Manufacturer"], "User Maker")
        self.assertEqual(extracted["Manufacturer"], "Extracted Maker")

    def test_free_text_prompt_requires_multilingual_name_translation(self):
        prompt = FreeTextExtractor._prompt(FreeTextRequest(
            lines=[TextLine(text="船用离心通风机")],
            product_name="船用离心通风机",
        ))
        self.assertIn("Translate Component Name", prompt)
        self.assertIn("Marine Centrifugal Fan", prompt)
        self.assertIn("船用离心通风机", prompt)

    def test_automatic_table_and_free_text_routing(self):
        table_response = {"Blocks": [
            {"Id": "t", "BlockType": "TABLE", "Relationships": [{"Type": "CHILD", "Ids": ["c"]}]},
            {"Id": "c", "BlockType": "CELL"},
        ]}
        self.assertEqual(LayoutRouter().route(table_response).tier, ExtractionTier.TABLE)
        free_response = {"Blocks": [{"BlockType": "LINE", "Text": "1. Bearing A-1 Qty 2"}]}
        decision = LayoutRouter().route(free_response)
        self.assertEqual(decision.tier, ExtractionTier.FREE_TEXT)
        self.assertTrue(decision.looks_like_numbered_list)

    def test_tier_b_enriches_source_metadata(self):
        generated = FreeTextExtractionResponse(rows=[ExtractedSpareRow(
            values=CanonicalSpareRow.model_validate({"Name Of Spare": "Gasket ガスケット", "MfgPart No": "G-1"})
        )])
        extractor = FreeTextExtractor(FakeSemanticClient(generated))
        result = extractor.extract(FreeTextRequest(
            lines=[TextLine(text="1 Gasket G-1")], source_page=7, manual_pdf_name="manual.pdf"
        ))
        values = result.rows[0].values.canonical_dict()
        self.assertEqual(values["Name Of Spare"], "Gasket")
        self.assertEqual(values["Page No"], "7")
        self.assertEqual(values["Manual Pdf Name"], "manual.pdf")

    def test_user_component_values_override_gemini(self):
        generated = FreeTextExtractionResponse(rows=[ExtractedSpareRow(
            values=CanonicalSpareRow.model_validate({
                "Component Name": "Gemini component",
                "Sub Component Name": "Gemini assembly",
                "Name Of Spare": "Bearing",
            })
        )])
        extractor = FreeTextExtractor(FakeSemanticClient(generated))
        result = extractor.extract(FreeTextRequest(
            lines=[TextLine(text="Bearing")],
            component_name="User component",
            sub_component_name="User assembly",
        ))
        values = result.rows[0].values.canonical_dict()
        self.assertEqual(values["Component Name"], "User component")
        self.assertEqual(values["Sub Component Name"], "User assembly")

    def test_component_is_sub_component_fallback(self):
        generated = FreeTextExtractionResponse(rows=[ExtractedSpareRow(
            values=CanonicalSpareRow.model_validate({
                "Component Name": "Steering Gear",
                "Name Of Spare": "Seal",
            })
        )])
        result = FreeTextExtractor(FakeSemanticClient(generated)).extract(
            FreeTextRequest(lines=[TextLine(text="Seal")])
        )
        values = result.rows[0].values.canonical_dict()
        self.assertEqual(values["Sub Component Name"], "Steering Gear")

    def test_template_mapping_uses_user_then_inference_then_fallback(self):
        inferred = [{
            "COMPONENT": "Gemini component",
            "SUBCOMPONENT": "Gemini assembly",
            "DESCRIPTION": "Bolt",
        }]
        user = map_to_template(
            inferred,
            component_name="User component",
            sub_component_name="User assembly",
        )[0]
        self.assertEqual(user["Component Name"], "User component")
        self.assertEqual(user["Sub Component Name"], "User assembly")

        fallback = map_to_template([{"COMPONENT": "Pump", "DESCRIPTION": "Seal"}])[0]
        self.assertEqual(fallback["Sub Component Name"], "Pump")

    def test_known_header_table_still_runs_context_inference(self):
        class ContextMapper:
            def __init__(self):
                self.requests = []

            def infer_context(self, request):
                self.requests.append(request)
                return ContextInference(
                    component_name="Fresh Water System",
                    sub_component_name="Hydrophore Pump",
                )

        mapper = ContextMapper()
        router = ExtractionRouter(
            gemini=SimpleNamespace(configured=True),
            header_mapper=mapper,
        )
        table = [["DESCRIPTION", "PART NO."], ["Bearing", "A-1"]]
        decision = RouteDecision(tier=ExtractionTier.TABLE, reason="test", table_count=1)
        with patch("core.extraction_router.extract_tables", return_value=[table]):
            result = router._extract_tables(PageExtractionRequest(
                textract_response={"Blocks": [{"BlockType": "LINE", "Text": "HYDROPHORE"}]},
                source_page=3,
                product_name="Hydrophore Unit",
            ), decision)
        values = result.rows[0].canonical_dict()
        self.assertEqual(values["Component Name"], "Fresh Water System")
        self.assertEqual(values["Sub Component Name"], "Hydrophore Pump")
        self.assertEqual(mapper.requests[0].manual_metadata["product_name"], "Hydrophore Unit")
        self.assertIn("HYDROPHORE", mapper.requests[0].nearby_text)

    def test_no_key_is_failure_tolerant_for_free_text(self):
        router = ExtractionRouter(gemini=SimpleNamespace(configured=False))
        result = router.extract_page(PageExtractionRequest(
            textract_response={"Blocks": [{"BlockType": "LINE", "Text": "1 Bearing A-1"}]},
            source_page=1,
        ))
        self.assertEqual(result.rows, [])
        self.assertIn("GEMINI_API_KEY", result.warnings[0])


class RetryTests(unittest.TestCase):
    def test_google_gemini_api_key_alias_is_supported(self):
        with patch.dict(os.environ, {"GOOGLE_GEMINI_API_KEY": "test-key"}, clear=True):
            self.assertTrue(GeminiClient().configured)

    def test_page_pdf_is_sent_as_multimodal_gemini_content(self):
        seen = {}

        class Models:
            def generate_content(self, **kwargs):
                seen.update(kwargs)
                return SimpleNamespace(
                    parsed=ContextInference(manufacturer="DongHwa Entec"),
                    text=None,
                )

        client = GeminiClient(
            model="gemini-2.5-flash",
            client_factory=lambda: SimpleNamespace(models=Models()),
            max_retries=0,
        )
        result = client.generate_structured(
            "identify manufacturer",
            ContextInference,
            document_bytes=b"%PDF-1.4 page",
        )
        self.assertEqual(result.manufacturer, "DongHwa Entec")
        self.assertIsInstance(seen["contents"], list)
        self.assertEqual(len(seen["contents"]), 2)
        self.assertEqual(seen["config"]["thinking_config"]["thinking_budget"], 0)

    def test_429_uses_exponential_retry(self):
        class RateLimited(Exception):
            status_code = 429

        class Models:
            def __init__(self):
                self.calls = 0

            def generate_content(self, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    raise RateLimited("RESOURCE_EXHAUSTED")
                return SimpleNamespace(text=json.dumps({"mappings": [], "context": {}}), parsed=None)

        models = Models()
        sleeps = []
        client = GeminiClient(
            client_factory=lambda: SimpleNamespace(models=models),
            max_retries=2,
            base_delay_seconds=0,
            sleep=sleeps.append,
        )
        result = client.generate_structured("map", HeaderMappingResponse)
        self.assertEqual(result.mappings, [])
        self.assertEqual(models.calls, 2)
        self.assertEqual(len(sleeps), 1)

    def test_429_falls_back_to_configured_model(self):
        class RateLimited(Exception):
            status_code = 429

        class Models:
            def __init__(self):
                self.calls = []

            def generate_content(self, **kwargs):
                self.calls.append(kwargs)
                if kwargs["model"] == "gemini-3.1-flash-lite":
                    raise RateLimited("RESOURCE_EXHAUSTED")
                return SimpleNamespace(text=json.dumps({"mappings": [], "context": {}}), parsed=None)

        models = Models()
        client = GeminiClient(
            model="gemini-3.1-flash-lite",
            fallback_model="gemini-3.5-flash",
            client_factory=lambda: SimpleNamespace(models=models),
            max_retries=0,
        )
        result = client.generate_structured("map", HeaderMappingResponse)
        self.assertEqual(result.mappings, [])
        self.assertEqual(
            [call["model"] for call in models.calls],
            ["gemini-3.1-flash-lite", "gemini-3.5-flash"],
        )
        self.assertNotIn("temperature", models.calls[0]["config"])
        self.assertEqual(
            models.calls[0]["config"]["thinking_config"]["thinking_level"],
            "minimal",
        )

    def test_message_only_503_uses_configured_fallback_model(self):
        class Unavailable(Exception):
            pass

        class Models:
            def __init__(self):
                self.calls = []

            def generate_content(self, **kwargs):
                self.calls.append(kwargs["model"])
                if kwargs["model"] == "gemini-primary":
                    raise Unavailable("503 UNAVAILABLE: model is experiencing high demand")
                return SimpleNamespace(
                    text=json.dumps({"mappings": [], "context": {}}), parsed=None
                )

        models = Models()
        client = GeminiClient(
            model="gemini-primary",
            fallback_model="gemini-fallback",
            client_factory=lambda: SimpleNamespace(models=models),
            max_retries=0,
        )
        result = client.generate_structured("map", HeaderMappingResponse)

        self.assertEqual(result.mappings, [])
        self.assertEqual(models.calls, ["gemini-primary", "gemini-fallback"])

    def test_grounded_policy_can_fallback_after_structured_validation_failure(self):
        class Models:
            def __init__(self):
                self.calls = []

            def generate_content(self, **kwargs):
                self.calls.append(kwargs["model"])
                if kwargs["model"] == "gemini-2.5-flash":
                    return SimpleNamespace(text='{"invalid": true}', parsed=None)
                return SimpleNamespace(
                    text=json.dumps({"mappings": [], "context": {}}),
                    parsed=None,
                )

        models = Models()
        client = GeminiClient(
            model="gemini-2.5-flash",
            fallback_model="gemini-3.5-flash",
            client_factory=lambda: SimpleNamespace(models=models),
            max_retries=0,
        )
        result = client.generate_structured(
            "map",
            HeaderMappingResponse,
            max_attempts=1,
            allow_model_fallback=True,
            fallback_on_failure=True,
        )

        self.assertEqual(result.mappings, [])
        self.assertEqual(models.calls, ["gemini-2.5-flash", "gemini-3.5-flash"])

    def test_grounded_policy_retries_same_model_after_validation_failure(self):
        class Models:
            def __init__(self):
                self.calls = 0

            def generate_content(self, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return SimpleNamespace(text='{"invalid": true}', parsed=None)
                return SimpleNamespace(
                    text=json.dumps({"mappings": [], "context": {}}),
                    parsed=None,
                )

        models = Models()
        client = GeminiClient(
            model="gemini-3.5-flash-lite",
            fallback_model="gemini-3.5-flash-lite",
            client_factory=lambda: SimpleNamespace(models=models),
            base_delay_seconds=0,
        )
        result = client.generate_structured(
            "map",
            HeaderMappingResponse,
            max_attempts=4,
            allow_model_fallback=False,
            retry_on_failure=True,
        )

        self.assertEqual(result.mappings, [])
        self.assertEqual(models.calls, 2)

    def test_grounded_policy_honors_total_attempts_across_two_models(self):
        class Models:
            def __init__(self):
                self.calls = []

            def generate_content(self, **kwargs):
                self.calls.append(kwargs["model"])
                return SimpleNamespace(text='{"invalid": true}', parsed=None)

        models = Models()
        client = GeminiClient(
            model="gemini-3.5-flash-lite",
            fallback_model="gemini-3.5-flash",
            client_factory=lambda: SimpleNamespace(models=models),
            base_delay_seconds=0,
        )

        with self.assertRaises(RuntimeError) as raised:
            client.generate_structured(
                "map",
                HeaderMappingResponse,
                model_attempts=[2, 2],
                allow_model_fallback=True,
                fallback_on_failure=True,
                retry_on_failure=True,
            )

        self.assertEqual(
            models.calls,
            [
                "gemini-3.5-flash-lite",
                "gemini-3.5-flash-lite",
                "gemini-3.5-flash",
                "gemini-3.5-flash",
            ],
        )
        self.assertIn("after 4 attempt(s)", str(raised.exception))

    def test_grounded_policy_does_not_retry_permanent_404(self):
        class ModelNotFound(Exception):
            status_code = 404

        class Models:
            def __init__(self):
                self.calls = 0

            def generate_content(self, **kwargs):
                self.calls += 1
                raise ModelNotFound("model not found")

        models = Models()
        client = GeminiClient(
            model="missing-model",
            fallback_model="missing-model",
            client_factory=lambda: SimpleNamespace(models=models),
            base_delay_seconds=0,
        )

        with self.assertRaises(RuntimeError) as raised:
            client.generate_structured(
                "map",
                HeaderMappingResponse,
                max_attempts=4,
                allow_model_fallback=False,
                retry_on_failure=True,
            )

        self.assertEqual(models.calls, 1)
        self.assertIn("after 1 attempt(s)", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
