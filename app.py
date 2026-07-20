"""Streamlit workflow for page-scoped, cached AWS Textract extraction."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd
import streamlit as st

from core.evaluator import evaluate_rows, load_template_rows
from core.confidence_scorer import ConfidenceScorer
from core.extraction_router import ExtractionRouter, PageExtractionRequest
from core.feedback_store import (
    append_feedback,
    apply_rules_to_rows,
    build_correction_rule,
    load_rules,
    save_rule,
)
from core.field_mapper import group_parts_list_rows, map_to_template
from core.object_storage import get_object_storage, safe_filename
from core.ocr_cache import OCRCache
from core.ocr_preprocessor import prepare_page_for_ocr
from core.page_parser import manual_name_from_scoped_filename, page_expression_from_filename, parse_page_range
from core.pdf_extractor import extract_pages, get_page_count
from core.rotation_corrector import correct_pdf_rotation
from core.response_validator import CanonicalSpareRow, ConfidenceLevel, FieldConfidence
from core.schema import HEADER_ALIASES, TEMPLATE_COLUMNS
from core.table_parser import context_summary_row, infer_page_context, is_data_sheet_context, is_drawing_context, register_header_overrides
from core.textract_client import FEATURES, analyze_single_page_cached
from core.xlsm_writer import write_rows_to_xlsm


st.set_page_config(page_title="Pisces ER1 | Marine OCR", layout="wide")
APP_ROOT = Path(__file__).resolve().parent
LOGO_PATH = APP_ROOT / "assets" / "pisces-er1-logo.png"

st.markdown(
    """
    <style>
        .block-container { max-width: 1180px; padding-top: 2rem; padding-bottom: 3rem; }
        .brand-eyebrow {
            color: var(--st-primary-color, var(--primary-color, currentColor));
            font-size: 0.8rem; font-weight: 800;
            letter-spacing: 0.09em; text-transform: uppercase; margin: 0 0 0.5rem;
        }
        .brand-title {
            color: var(--st-text-color, var(--text-color, inherit));
            font-size: 2.8rem; font-weight: 800; letter-spacing: -0.035em;
            line-height: 1.05; margin: 0;
        }
        .brand-copy {
            color: var(--st-text-color, var(--text-color, inherit));
            font-size: 1.08rem; line-height: 1.55; margin: 0.75rem 0 0;
        }
        .workflow-label {
            color: var(--st-text-color, var(--text-color, inherit));
            font-size: 0.82rem; font-weight: 700;
            letter-spacing: 0.08em; text-transform: uppercase; margin: 1.75rem 0 0.55rem;
        }
        .workflow-steps { display: flex; gap: 0.75rem; margin-bottom: 1.6rem; }
        .workflow-step {
            align-items: center;
            background: var(--st-secondary-background-color, var(--secondary-background-color, transparent));
            border: 1px solid var(--st-border-color, var(--border-color, currentColor));
            border-radius: 12px; display: flex; flex: 1; gap: 0.7rem; min-height: 72px;
            padding: 0.8rem 1rem;
        }
        .step-number {
            align-items: center;
            background: var(--st-primary-color, var(--primary-color, transparent));
            border: 1px solid var(--st-primary-color, var(--primary-color, currentColor));
            border-radius: 999px;
            color: var(--st-background-color, var(--background-color, inherit));
            display: flex; flex: 0 0 28px; font-size: 0.82rem; font-weight: 750;
            height: 28px; justify-content: center;
        }
        .step-title {
            color: var(--st-text-color, var(--text-color, inherit));
            font-size: 0.9rem; font-weight: 700; margin: 0;
        }
        .step-copy {
            color: var(--st-text-color, var(--text-color, inherit));
            font-size: 0.78rem; line-height: 1.3; margin: 0.12rem 0 0;
        }
        [data-testid="stFileUploader"] {
            background: var(--st-secondary-background-color, var(--secondary-background-color, transparent));
            border: 1px solid var(--st-border-color, var(--border-color, currentColor));
            border-radius: 12px; padding: 0.75rem;
        }
        .stButton > button:not(:disabled),
        .stFormSubmitButton > button:not(:disabled),
        .stDownloadButton > button:not(:disabled) {
            background: #f15a24;
            border-color: #f15a24;
            color: #ffffff;
        }
        .stButton > button:not(:disabled):hover,
        .stFormSubmitButton > button:not(:disabled):hover,
        .stDownloadButton > button:not(:disabled):hover {
            background: #d94815;
            border-color: #d94815;
            color: #ffffff;
        }
        .stButton > button:not(:disabled):focus-visible,
        .stFormSubmitButton > button:not(:disabled):focus-visible,
        .stDownloadButton > button:not(:disabled):focus-visible {
            box-shadow: 0 0 0 2px var(--st-background-color, var(--background-color, Canvas)),
                0 0 0 4px #f15a24;
        }
        @media (max-width: 740px) {
            .brand-title { font-size: 2rem; }
            .workflow-steps { flex-direction: column; }
        }
    </style>
    """,
    unsafe_allow_html=True,
)

brand_logo, brand_copy = st.columns([1.1, 2.9], vertical_alignment="center")
with brand_logo:
    if LOGO_PATH.exists():
        st.image(str(LOGO_PATH), width="stretch")
with brand_copy:
    st.markdown('<p class="brand-eyebrow">Marine OCR workspace</p>', unsafe_allow_html=True)
    st.markdown('<div class="brand-title" role="heading" aria-level="1">Marine parts extraction</div>', unsafe_allow_html=True)
    st.markdown(
        '<p class="brand-copy">Turn manufacturer manuals into review-ready spare-parts data in three clear steps.</p>',
        unsafe_allow_html=True,
    )

st.markdown(
    """
    <div class="workflow-label">How it works</div>
    <div class="workflow-steps">
        <div class="workflow-step"><span class="step-number">1</span><div><p class="step-title">Upload manual</p><p class="step-copy">Choose the source PDF.</p></div></div>
        <div class="workflow-step"><span class="step-number">2</span><div><p class="step-title">Select pages</p><p class="step-copy">Confirm the exact page range.</p></div></div>
        <div class="workflow-step"><span class="step-number">3</span><div><p class="step-title">Extract and review</p><p class="step-copy">Run OCR, check results, then export.</p></div></div>
    </div>
    """,
    unsafe_allow_html=True,
)

PIPELINE_VERSION = "2026-07-07-manufacturer-range-gate-v1"


def _extracted_pdf_name_for(sub_component_name: object) -> str:
    """UI-safe filename derivation; avoids hot-reload dependency on schema helpers."""
    name = " ".join(str(sub_component_name or "").split()).strip()
    if name.casefold().endswith(".pdf"):
        name = name[:-4].strip()
    return f"{name}.pdf" if name else ""


def _filename_fallback_record_pages(
    rows: list[dict],
    *,
    explicit_context_by_page: dict[str, bool],
    manual_pdf_name: str,
) -> list[str]:
    """Find record pages whose equipment name came only from the filename."""
    fallback = " ".join(Path(str(manual_pdf_name or "")).stem.casefold().split())
    if not fallback:
        return []
    pages = {
        str(row.get("Page No", ""))
        for row in rows
        if row.get("Name Of Spare")
        and not explicit_context_by_page.get(str(row.get("Page No", "")), False)
        and " ".join(str(row.get("Component Name") or "").casefold().split())
        == fallback
    }
    return sorted(
        filter(None, pages),
        key=lambda value: (
            not value.isdigit(),
            int(value) if value.isdigit() else value,
        ),
    )


def _missing_manufacturer_record_pages(rows: list[dict]) -> list[str]:
    """Find genuine record pages whose Manufacturer is blank."""
    pages = {
        str(row.get("Page No", ""))
        for row in rows
        if row.get("Name Of Spare") and not str(row.get("Manufacturer") or "").strip()
    }
    return sorted(
        filter(None, pages),
        key=lambda value: (
            not value.isdigit(),
            int(value) if value.isdigit() else value,
        ),
    )


def _rewrite_result_bundle() -> None:
    result_path = st.session_state.get("result_path")
    if not result_path:
        return
    try:
        storage = get_object_storage()
        payload = storage.read_json(result_path)
        payload["rows"] = st.session_state.mapped_rows
        payload["confidence"] = st.session_state.confidence_rows
        payload["review_row_indexes"] = st.session_state.review_rows
        storage.overwrite_json(result_path, payload)
    except (OSError, json.JSONDecodeError):
        return


def _bundle_key_for_token(token: str) -> str:
    cleaned = "".join(character for character in str(token or "") if character.isalnum())
    return f"processed/{cleaned[:16]}/{cleaned[:16]}_extraction.json"


def _load_result_bundle(location: str) -> bool:
    try:
        payload = get_object_storage().read_json(location)
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        return False
    source_filename = str(payload.get("source_filename") or "restored_manual.pdf")
    st.session_state.source_filename = source_filename
    st.session_state.source_hash = str(payload.get("source_sha256") or "")
    st.session_state.selected_pages = list(payload.get("selected_pages") or [])
    st.session_state.mapped_rows = [row for row in rows if isinstance(row, dict)]
    st.session_state.confidence_rows = list(payload.get("confidence") or [])
    st.session_state.review_rows = list(payload.get("review_row_indexes") or [])
    st.session_state.unmatched_headers = list(payload.get("unmatched_headers") or [])
    st.session_state.extraction_warnings = list(payload.get("extraction_warnings") or [])
    st.session_state.applied_feedback_rules = list(payload.get("applied_feedback_rules") or [])
    st.session_state.context_only_pages = list(payload.get("context_only_pages") or [])
    st.session_state.ignored_pages = list(payload.get("ignored_pages") or [])
    st.session_state.manual_pdf_name = str(
        payload.get("manual_pdf_name")
        or manual_name_from_scoped_filename(source_filename)
    )
    st.session_state.result_path = location
    return True


def _restore_from_query_params() -> None:
    if st.session_state.mapped_rows:
        return
    token = st.query_params.get("resume", "")
    if isinstance(token, list):
        token = token[0] if token else ""
    token = str(token or "").strip()
    if not token:
        return
    location = get_object_storage().location_for(_bundle_key_for_token(token))
    if _load_result_bundle(location):
        st.info("Restored your saved extraction after refresh/back navigation.")


def _render_restored_result() -> None:
    source_filename = st.session_state.get("source_filename") or "manual.pdf"
    source_hash = st.session_state.get("source_hash") or hashlib.sha256(
        str(source_filename).encode("utf-8")
    ).hexdigest()
    st.subheader("Review and export")
    st.caption(
        "This result was restored from saved storage. You can continue review, "
        "or write the XLSM without re-running OCR."
    )
    if st.session_state.review_rows:
        st.warning(
            "Review recommended for output row(s): "
            + ", ".join(str(index + 1) for index in st.session_state.review_rows)
        )
    frame = pd.DataFrame(st.session_state.mapped_rows, columns=TEMPLATE_COLUMNS)
    editor_digest = hashlib.sha256(
        json.dumps(st.session_state.mapped_rows, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:12]
    edited = st.data_editor(
        frame,
        num_rows="dynamic",
        width="stretch",
        disabled=["Extracted Pdf name if required"],
        key=f"restored_parts_editor_{PIPELINE_VERSION}_{editor_digest}",
    )
    edited["Extracted Pdf name if required"] = edited["Sub Component Name"].map(
        _extracted_pdf_name_for
    )
    edited_rows = [
        CanonicalSpareRow.model_validate(row).canonical_dict()
        for row in edited.to_dict(orient="records")
    ]
    if st.button("Save reviewed changes"):
        st.session_state.mapped_rows = edited_rows
        _rewrite_result_bundle()
        st.success("Reviewed changes saved. Refresh/back will restore this version.")

    if st.button("Write to XLSM template", key="restored_write_xlsm"):
        output_workbook_name = f"{Path(source_filename).stem}.xlsm"
        output_path = write_rows_to_xlsm(
            template_path="format/templates/master_template.xlsm",
            output_path=Path("storage/processed") / output_workbook_name,
            rows=edited_rows,
        )
        try:
            output_location = get_object_storage().put_file(
                f"processed/{source_hash[:16]}/{output_workbook_name}",
                output_path,
                content_type="application/vnd.ms-excel.sheet.macroEnabled.12",
            )
            st.caption(f"Stored workbook: {output_location}")
        except Exception as error:
            st.warning(f"Workbook created locally, but could not save it to configured storage: {error}")
        with open(output_path, "rb") as handle:
            st.download_button(
                "Download updated XLSM",
                data=handle.read(),
                file_name=output_workbook_name,
                mime="application/vnd.ms-excel.sheet.macroEnabled.12",
            )


@st.dialog("Component information not found")
def _component_context_dialog(
    *,
    gate_signature: str,
    filename_suggestion: str,
    missing_pages: list[int | str],
) -> None:
    page_list = ", ".join(str(page) for page in missing_pages)
    st.warning(
        "Record-bearing page(s) " + page_list + " do not contain a reliable Component "
        "or Sub Component name. Their current value comes only from the PDF filename "
        "and may be wrong."
    )
    choice = st.radio(
        "Do you want to provide these values explicitly?",
        ("Yes", "No"),
        key=f"context_gate_choice_{gate_signature}",
        horizontal=True,
    )
    component = ""
    subcomponent = ""
    if choice == "Yes":
        component = st.text_input(
            "Component Name",
            key=f"context_gate_component_{gate_signature}",
        )
        subcomponent = st.text_input(
            "Sub Component Name",
            key=f"context_gate_subcomponent_{gate_signature}",
        )
    else:
        st.info(
            f"Continue with PDF filename fallback: {filename_suggestion or 'Unavailable'}"
        )

    if st.button("Continue extraction", type="primary", key=f"context_gate_continue_{gate_signature}"):
        if choice == "Yes" and (not component.strip() or not subcomponent.strip()):
            st.error("Enter both Component Name and Sub Component Name to continue.")
            return
        if choice == "Yes":
            target_pages = {str(page) for page in missing_pages}
            for index, row in enumerate(st.session_state.mapped_rows):
                if str(row.get("Page No", "")) not in target_pages:
                    continue
                row["Component Name"] = component.strip()
                row["Sub Component Name"] = subcomponent.strip()
                row["Extracted Pdf name if required"] = _extracted_pdf_name_for(
                    subcomponent
                )
                if index < len(st.session_state.confidence_rows):
                    st.session_state.confidence_rows[index]["Component Name"] = "HIGH"
                    st.session_state.confidence_rows[index]["Sub Component Name"] = "HIGH"
            _rewrite_result_bundle()
        st.session_state.context_gate_approved_for = gate_signature
        st.session_state.context_gate_open = False
        st.rerun()


@st.dialog("Manufacturer information not found")
def _manufacturer_context_dialog(
    *,
    gate_signature: str,
    missing_pages: list[int | str],
    selected_pages: list[int],
    total_pages: int,
) -> None:
    page_list = ", ".join(str(page) for page in missing_pages)
    st.warning(
        "Record-bearing page(s) " + page_list + " do not contain a reliable "
        "Manufacturer value."
    )
    choice = st.radio(
        "Do you want to provide Manufacturer explicitly?",
        ("Yes", "No"),
        key=f"manufacturer_gate_choice_{gate_signature}",
        horizontal=True,
    )
    manufacturer = ""
    target_page_values = [int(page) for page in selected_pages]
    page_scope = page_list
    if choice == "Yes":
        manufacturer = st.text_input(
            "Manufacturer",
            key=f"manufacturer_gate_value_{gate_signature}",
        )
        page_scope = st.text_input(
            "Apply to page(s)",
            value=page_list,
            placeholder="12-15,21-30",
            help=(
                "Use PDF page numbers. Default is the detected missing-manufacturer "
                "record pages; you can enter a custom range like 12-15,21-30."
            ),
            key=f"manufacturer_gate_pages_{gate_signature}",
        )
    else:
        st.info("Continue with blank Manufacturer for these rows.")

    if st.button(
        "Continue extraction",
        type="primary",
        key=f"manufacturer_gate_continue_{gate_signature}",
    ):
        if choice == "Yes" and not manufacturer.strip():
            st.error("Enter Manufacturer to continue.")
            return
        if choice == "Yes":
            try:
                parsed_pages, invalid_pages = parse_page_range(page_scope, total_pages)
            except ValueError as error:
                st.error(str(error))
                return
            target_page_set = set(parsed_pages)
            selected_page_set = set(target_page_values)
            outside_selection = sorted(target_page_set - selected_page_set)
            if invalid_pages:
                st.error(f"Out-of-range pages are not allowed here: {invalid_pages}")
                return
            if outside_selection:
                st.error(
                    "These pages were not part of the current extraction: "
                    + ", ".join(str(page) for page in outside_selection)
                )
                return
            if not target_page_set:
                st.error("Enter at least one page or page range.")
                return
            target_pages = {str(page) for page in target_page_set}
            for index, row in enumerate(st.session_state.mapped_rows):
                if str(row.get("Page No", "")) not in target_pages:
                    continue
                if not str(row.get("Manufacturer") or "").strip():
                    row["Manufacturer"] = manufacturer.strip()
                    if index < len(st.session_state.confidence_rows):
                        st.session_state.confidence_rows[index]["Manufacturer"] = "HIGH"
            _rewrite_result_bundle()
        st.session_state.manufacturer_gate_approved_for = gate_signature
        st.session_state.manufacturer_gate_open = False
        st.rerun()


@st.cache_resource
def get_extraction_router(pipeline_version: str) -> ExtractionRouter:
    _ = pipeline_version
    return ExtractionRouter()


hybrid_router = get_extraction_router(PIPELINE_VERSION)

for key, default in {
    "source_hash": "",
    "corrected_pdf": None,
    "selected_pages": [],
    "page_analyses": [],
    "mapped_rows": [],
    "result_path": "",
    "unmatched_headers": [],
    "confidence_rows": [],
    "review_rows": [],
    "extraction_warnings": [],
    "applied_feedback_rules": [],
    "context_gate_approved_for": "",
    "context_gate_open": False,
    "manufacturer_gate_approved_for": "",
    "manufacturer_gate_open": False,
    "parse_requested": False,
    "context_only_pages": [],
    "ignored_pages": [],
    "source_upload_uri": "",
    "source_filename": "",
    "manual_pdf_name": "",
}.items():
    st.session_state.setdefault(key, default)

if st.session_state.get("pipeline_version") != PIPELINE_VERSION:
    # Keep paid OCR responses, but invalidate stale mapped rows after parser
    # upgrades so old section headings cannot be exported accidentally.
    st.session_state.mapped_rows = []
    st.session_state.unmatched_headers = []
    st.session_state.confidence_rows = []
    st.session_state.review_rows = []
    st.session_state.extraction_warnings = []
    st.session_state.applied_feedback_rules = []
    st.session_state.result_path = ""
    st.session_state.context_gate_approved_for = ""
    st.session_state.context_gate_open = False
    st.session_state.manufacturer_gate_approved_for = ""
    st.session_state.manufacturer_gate_open = False
    st.session_state.parse_requested = False
    st.session_state.context_only_pages = []
    st.session_state.ignored_pages = []
    st.session_state.source_upload_uri = ""
    st.session_state.source_filename = ""
    st.session_state.manual_pdf_name = ""
    st.session_state.pipeline_version = PIPELINE_VERSION

storage = get_object_storage()
_restore_from_query_params()
uploaded_file = st.file_uploader(
    "Step 1 — Upload a manufacturer manual (PDF)",
    type=["pdf"],
    help="Upload the manufacturer manual you want to convert into spare-parts data.",
)
if not uploaded_file:
    st.info("Start with Step 1: upload a PDF manual. You will then choose pages before any OCR runs.")
if uploaded_file:
    file_bytes = uploaded_file.getvalue()
    source_hash = hashlib.sha256(file_bytes).hexdigest()
    if source_hash != st.session_state.source_hash:
        st.session_state.source_hash = source_hash
        st.session_state.source_filename = uploaded_file.name
        st.session_state.manual_pdf_name = manual_name_from_scoped_filename(uploaded_file.name)
        st.session_state.corrected_pdf = None
        st.session_state.selected_pages = []
        st.session_state.page_analyses = []
        st.session_state.mapped_rows = []
        st.session_state.result_path = ""
        st.session_state.unmatched_headers = []
        st.session_state.confidence_rows = []
        st.session_state.review_rows = []
        st.session_state.extraction_warnings = []
        st.session_state.applied_feedback_rules = []
        st.session_state.context_gate_approved_for = ""
        st.session_state.context_gate_open = False
        st.session_state.manufacturer_gate_approved_for = ""
        st.session_state.manufacturer_gate_open = False
        st.session_state.parse_requested = False
        st.session_state.context_only_pages = []
        st.session_state.ignored_pages = []
        st.session_state.source_upload_uri = ""
        for key in (
            "component_override", "subcomponent_override", "manufacturer_override",
            "model_override",
            "pending_component_override", "pending_subcomponent_override",
        ):
            st.session_state.pop(key, None)
        try:
            st.session_state.source_upload_uri = storage.put_bytes(
                f"uploads/{source_hash[:16]}/{safe_filename(uploaded_file.name, 'manual.pdf')}",
                file_bytes,
                content_type="application/pdf",
                metadata={
                    "source-sha256": source_hash,
                    "source-filename": safe_filename(uploaded_file.name, "manual.pdf"),
                },
            )
        except Exception as error:
            st.error(f"Could not save uploaded PDF to configured storage: {error}")
            st.stop()
    if st.session_state.source_upload_uri:
        st.caption(f"Stored source PDF: {st.session_state.source_upload_uri}")

    total_pages = get_page_count(file_bytes)
    filename_expression = page_expression_from_filename(uploaded_file.name)
    st.info(f"Manual: {total_pages} pages. Filename page scope: {filename_expression or 'not present'}")
    page_input = st.text_input(
        "Step 2 — Choose pages to extract",
        value=filename_expression,
        placeholder="1,3,5-8",
        help="A 'Pg ...' list in the filename is filled automatically; you can correct it before processing.",
    )

    if page_input:
        try:
            valid_pages, invalid_pages = parse_page_range(page_input, total_pages)
        except ValueError as error:
            st.error(str(error))
            valid_pages, invalid_pages = [], []
        if invalid_pages:
            st.warning(f"Out-of-range pages ignored: {invalid_pages}")
        if valid_pages:
            st.success(f"Only these {len(valid_pages)} pages will be processed: {valid_pages}")

            if st.button("Prepare selected pages", type="primary"):
                with st.spinner("Preparing selected pages..."):
                    selected_pdf = extract_pages(file_bytes, valid_pages)
                    st.session_state.corrected_pdf = correct_pdf_rotation(selected_pdf)
                    try:
                        storage.put_bytes(
                            f"processed/{source_hash[:16]}/selected_corrected.pdf",
                            st.session_state.corrected_pdf,
                            content_type="application/pdf",
                        )
                    except Exception as error:
                        st.warning(f"Prepared pages locally, but could not save corrected PDF: {error}")
                    st.session_state.selected_pages = valid_pages
                    st.session_state.page_analyses = []
                    st.session_state.mapped_rows = []
                    st.session_state.result_path = ""
                    st.session_state.unmatched_headers = []
                    st.session_state.confidence_rows = []
                    st.session_state.review_rows = []
                    st.session_state.extraction_warnings = []
                    st.session_state.applied_feedback_rules = []
                    st.session_state.context_gate_approved_for = ""
                    st.session_state.context_gate_open = False
                    st.session_state.manufacturer_gate_approved_for = ""
                    st.session_state.manufacturer_gate_open = False
                    st.session_state.parse_requested = False
                    st.session_state.context_only_pages = []
                    st.session_state.ignored_pages = []
                    for key in (
                        "component_override", "subcomponent_override",
                        "manufacturer_override", "model_override", "pending_component_override",
                        "pending_subcomponent_override",
                    ):
                        st.session_state.pop(key, None)

    if st.session_state.corrected_pdf and st.session_state.selected_pages:
        selected_pages = st.session_state.selected_pages
        corrected_pdf = st.session_state.corrected_pdf
        cache = OCRCache()
        prepared_pages = [
            prepare_page_for_ocr(extract_pages(corrected_pdf, [index]))
            for index in range(1, len(selected_pages) + 1)
        ]
        page_documents = [page_bytes for page_bytes, _ in prepared_pages]
        cache_identities = [
            f"source-sha256:{source_hash}|page:{page}|rotation-metadata-v1"
            for page in selected_pages
        ]
        cached_count = sum(
            cache.load(cache.key(page_bytes, "aws-textract", FEATURES, identity=identity), "aws-textract") is not None
            for page_bytes, identity in zip(page_documents, cache_identities)
        )
        st.caption(f"OCR cache: {cached_count}/{len(page_documents)} pages already saved; only misses call AWS.")

        st.markdown("### Step 3 — Run OCR and build the parts table")
        st.caption("The selected pages are ready. Run the analysis, then review the mapped rows before export.")
        if st.button(f"Analyze {len(page_documents)} selected page(s) with Textract", type="primary"):
            progress = st.progress(0)
            analyses = []
            for offset, (source_page, page_bytes) in enumerate(zip(selected_pages, page_documents), start=1):
                try:
                    response, cache_hit, cache_path = analyze_single_page_cached(
                        page_bytes,
                        source_filename=uploaded_file.name,
                        source_page=source_page,
                        source_document_hash=source_hash,
                        cache=cache,
                    )
                    analyses.append({
                        "source_page": source_page,
                        "response": response,
                        "cache_hit": cache_hit,
                        "cache_path": cache_path,
                        "preprocessing": prepared_pages[offset - 1][1],
                    })
                except Exception as error:
                    st.error(f"Page {source_page} failed: {error}. Earlier completed pages remain cached.")
                    break
                finally:
                    progress.progress(offset / len(page_documents))
            st.session_state.page_analyses = analyses
            hits = sum(item["cache_hit"] for item in analyses)
            st.success(f"Completed {len(analyses)} pages ({hits} cache hits, {len(analyses) - hits} new AWS calls).")

    if st.session_state.page_analyses:
        st.subheader("Parts/drawing table mapping")
        with st.expander("Emergency overrides", expanded=False):
            st.caption(
                "Leave these blank for automatic per-page inference. These values replace the "
                "inferred values across every selected page."
            )
            component_name = st.text_input(
                "Component / System override", key="component_override"
            )
            subcomponent_name = st.text_input(
                "Sub Component override", key="subcomponent_override"
            )
            manufacturer_name = st.text_input(
                "Manufacturer override", key="manufacturer_override"
            )
            model_name = st.text_input(
                "Model override", key="model_override"
            )
        manual_pdf_name = st.text_input(
            "Manual PDF name for template",
            value=st.session_state.manual_pdf_name or manual_name_from_scoped_filename(uploaded_file.name),
        )
        st.session_state.manual_pdf_name = manual_pdf_name
        page_kind = st.selectbox(
            "Page classification",
            ("Auto", "Table/list without positional drawing", "Drawing with position numbers"),
        )
        use_grounded_vision = st.checkbox(
            "Evidence-grounded vision pilot (configured Gemini attempt budget)",
            value=hybrid_router.gemini.configured,
            disabled=not hybrid_router.gemini.configured,
            help=(
                "Gemini identifies record/context/ignore regions from the page image using the "
                "attempt budget configured in .env; "
                "Textract line evidence is required for accepted identifiers. Falls back "
                "to deterministic Textract without another LLM request if grounding fails."
            ),
        )

        selected_page_contexts = [
            infer_page_context(analysis["response"])
            for analysis in st.session_state.page_analyses
        ]
        gate_signature = hashlib.sha256(
            (
                source_hash
                + "|"
                + ",".join(str(page) for page in selected_pages)
            ).encode("utf-8")
        ).hexdigest()[:16]

        if st.button("Process"):
            st.session_state.parse_requested = True

        should_parse = bool(st.session_state.parse_requested)
        if should_parse:
            st.session_state.parse_requested = False
            all_raw_rows: list[dict] = []
            semantic_rows: list[dict] = []
            semantic_confidence: list[dict] = []
            semantic_review_indexes: list[int] = []
            extraction_warnings: list[str] = []
            context_only_pages: list[int | str] = []
            ignored_pages: list[int | str] = []
            unmatched_headers: set[str] = set()
            reviewed_tables = 0
            parse_total = len(st.session_state.page_analyses)
            parse_progress = st.progress(0)
            parse_status = st.empty()
            if hasattr(hybrid_router, "begin_document"):
                hybrid_router.begin_document(source_hash)
            for parse_index, analysis in enumerate(st.session_state.page_analyses, start=1):
                page_has_semantic_rows = False
                parse_status.info(
                    f"Processing page {analysis['source_page']} "
                    f"({parse_index}/{parse_total}) — parsing and Gemini inference..."
                )
                page_context = infer_page_context(analysis["response"])
                if subcomponent_name:
                    page_context["SUBCOMPONENT"] = subcomponent_name
                page_context.update({
                    "subcomponent_name": subcomponent_name,
                    "manufacturer": manufacturer_name,
                    "model": model_name,
                })
                if model_name:
                    page_context["MODEL"] = model_name
                if page_kind == "Table/list without positional drawing":
                    page_context["Drawing Page Without Pos.No"] = "Yes"
                elif page_kind == "Drawing with position numbers":
                    page_context["Drawing Page With Pos.No"] = "Yes"
                if is_data_sheet_context(page_context):
                    summary = context_summary_row(page_context, analysis["source_page"])
                    if summary:
                        if subcomponent_name:
                            summary["SUBCOMPONENT"] = subcomponent_name
                            summary["DESCRIPTION"] = subcomponent_name
                        all_raw_rows.append(summary)
                else:
                    page_response = dict(analysis["response"])
                    page_response["_page_document_bytes"] = page_documents[
                        selected_pages.index(analysis["source_page"])
                    ]
                    router_context = {
                        key: str(value)
                        for key, value in page_context.items()
                        if not key.startswith("_") and isinstance(value, (str, int, float))
                    }
                    result = hybrid_router.extract_page(PageExtractionRequest(
                        textract_response=page_response,
                        source_page=analysis["source_page"],
                        manual_pdf_name=manual_pdf_name,
                        component_name=component_name,
                        sub_component_name=subcomponent_name,
                        manufacturer_name=manufacturer_name,
                        use_grounded_vision=use_grounded_vision,
                        context=router_context,
                    ))
                    all_raw_rows.extend(result.concept_rows)
                    reviewed_tables += result.route.table_count
                    unmatched_headers.update(result.unmatched_headers)
                    extraction_warnings.extend(result.warnings)
                    if result.context_only:
                        page_has_semantic_rows = True
                        if result.page_role == "context_only":
                            context_only_pages.append(analysis["source_page"])
                        else:
                            ignored_pages.append(analysis["source_page"])
                    if not result.concept_rows and result.rows:
                        page_has_semantic_rows = True
                        offset = len(semantic_rows)
                        page_semantic_rows = result.canonical_dicts()
                        if model_name:
                            for row in page_semantic_rows:
                                row["Model"] = model_name
                        semantic_rows.extend(page_semantic_rows)
                        page_semantic_confidence = [
                            item.canonical_dict() for item in result.confidence
                        ]
                        if model_name:
                            for row_confidence in page_semantic_confidence:
                                row_confidence["Model"] = ConfidenceLevel.HIGH.value
                        semantic_confidence.extend(page_semantic_confidence)
                        semantic_review_indexes.extend(offset + index for index in result.review_row_indexes)
                if is_drawing_context(page_context) and not page_has_semantic_rows:
                    summary = context_summary_row(page_context, analysis["source_page"])
                    description = str(summary.get("DESCRIPTION", "")).casefold() if summary else ""
                    if summary and not any(str(row.get("DESCRIPTION", "")).casefold() == description for row in all_raw_rows):
                        all_raw_rows.append(summary)
                parse_progress.progress(parse_index / parse_total)
            parse_status.success(f"Processed all {parse_total} page(s).")
            mapping_context = {
                "subcomponent_name": subcomponent_name,
                "manufacturer": manufacturer_name,
                "model": model_name,
            }
            if page_kind == "Table/list without positional drawing":
                mapping_context["Drawing Page Without Pos.No"] = "Yes"
            elif page_kind == "Drawing with position numbers":
                mapping_context["Drawing Page With Pos.No"] = "Yes"
            mapped_rows = map_to_template(
                group_parts_list_rows(all_raw_rows),
                component_name=component_name,
                manual_pdf_name=manual_pdf_name,
                context=mapping_context,
            )
            deterministic_rows = [
                CanonicalSpareRow.model_validate(row).canonical_dict() for row in mapped_rows
            ]
            deterministic_confidence: list[dict] = []
            deterministic_review: list[int] = []
            for index, row in enumerate(deterministic_rows):
                supplied = {
                    field: ConfidenceLevel.HIGH
                    for field in TEMPLATE_COLUMNS
                    if row.get(field)
                }
                complete = ConfidenceScorer.complete(row, supplied)
                deterministic_confidence.append(
                    FieldConfidence.model_validate(complete).canonical_dict()
                )
                if ConfidenceScorer.needs_review(row, complete):
                    deterministic_review.append(index)
            mapped_rows = [*deterministic_rows, *semantic_rows]
            mapped_rows, applied_feedback_rules = apply_rules_to_rows(
                mapped_rows,
                pdf_hash=source_hash,
                manual_name=manual_pdf_name,
            )
            confidence_rows = [*deterministic_confidence, *semantic_confidence]
            review_rows = [
                *deterministic_review,
                *(len(deterministic_rows) + index for index in semantic_review_indexes),
            ]
            st.session_state.mapped_rows = mapped_rows
            st.session_state.confidence_rows = confidence_rows
            st.session_state.review_rows = review_rows
            st.session_state.extraction_warnings = extraction_warnings
            st.session_state.applied_feedback_rules = applied_feedback_rules
            st.session_state.context_only_pages = context_only_pages
            st.session_state.ignored_pages = ignored_pages

            # Ask only after extraction has identified genuine record rows.
            # A page is unresolved when Textract found no explicit equipment
            # context and its resulting value is merely the filename fallback.
            explicit_context_by_page = {
                str(analysis["source_page"]): bool(
                    context.get("COMPONENT") or context.get("SUBCOMPONENT")
                )
                for analysis, context in zip(
                    st.session_state.page_analyses, selected_page_contexts
                )
            }
            missing_context_pages = _filename_fallback_record_pages(
                mapped_rows,
                explicit_context_by_page=explicit_context_by_page,
                manual_pdf_name=manual_pdf_name,
            )
            if (
                missing_context_pages
                and not (component_name.strip() or subcomponent_name.strip())
                and st.session_state.context_gate_approved_for != gate_signature
            ):
                st.session_state.context_gate_open = True
            missing_manufacturer_pages = _missing_manufacturer_record_pages(mapped_rows)
            if (
                missing_manufacturer_pages
                and not manufacturer_name.strip()
                and st.session_state.manufacturer_gate_approved_for != gate_signature
            ):
                st.session_state.manufacturer_gate_open = True

            bundle_location = storage.put_json(f"processed/{source_hash[:16]}/{source_hash[:16]}_extraction.json", {
                "source_filename": uploaded_file.name,
                "source_sha256": source_hash,
                "manual_pdf_name": manual_pdf_name,
                "pipeline_version": PIPELINE_VERSION,
                "selected_pages": selected_pages,
                "rows": mapped_rows,
                "confidence": confidence_rows,
                "review_row_indexes": review_rows,
                "unmatched_headers": sorted(unmatched_headers),
                "extraction_warnings": extraction_warnings,
                "applied_feedback_rules": applied_feedback_rules,
                "context_only_pages": context_only_pages,
                "ignored_pages": ignored_pages,
            })
            st.session_state.result_path = bundle_location
            st.query_params["resume"] = source_hash[:16]
            st.session_state.unmatched_headers = sorted(unmatched_headers)
            if unmatched_headers:
                st.warning("Unrecognized headers retained for review: " + ", ".join(sorted(unmatched_headers)))
            if extraction_warnings:
                st.warning(" | ".join(sorted(set(extraction_warnings))))
            if review_rows:
                st.warning(f"{len(review_rows)} row(s) have missing identity or low-confidence fields and need review.")
            st.success(f"Mapped {len(mapped_rows)} rows from {reviewed_tables} candidate tables.")
            if st.session_state.context_gate_open:
                _component_context_dialog(
                    gate_signature=gate_signature,
                    filename_suggestion=Path(manual_pdf_name).stem,
                    missing_pages=missing_context_pages,
                )
            elif st.session_state.manufacturer_gate_open:
                _manufacturer_context_dialog(
                    gate_signature=gate_signature,
                    missing_pages=missing_manufacturer_pages,
                    selected_pages=selected_pages,
                    total_pages=total_pages,
                )

        if st.session_state.unmatched_headers:
            with st.expander("Teach header mappings (optional)"):
                learned = {}
                choices = ["Keep as additional details", *sorted(HEADER_ALIASES)]
                for header in st.session_state.unmatched_headers:
                    selected = st.selectbox(header, choices, key=f"header_override_{header}")
                    if selected != choices[0]:
                        learned[header] = selected
                if learned and st.button("Save learned header mappings"):
                    register_header_overrides(learned)
                    st.success("Mappings saved. Parse cached tables again; no OCR call is needed.")

    if st.session_state.context_only_pages:
        st.info(
            "Context-only pages used for document metadata; no spare rows emitted: "
            + ", ".join(
                str(page) for page in st.session_state.context_only_pages
            )
        )
    if st.session_state.ignored_pages:
        st.info(
            "Ignored non-record pages: "
            + ", ".join(str(page) for page in st.session_state.ignored_pages)
        )

    if st.session_state.mapped_rows:
        st.subheader("Review and export")
        st.caption(
            "Component and Sub Component are inferred automatically. Review the results below "
            "and edit them only when necessary."
        )
        if st.session_state.review_rows:
            st.warning(
                "Review recommended for output row(s): "
                + ", ".join(str(index + 1) for index in st.session_state.review_rows)
            )
        frame = pd.DataFrame(st.session_state.mapped_rows, columns=TEMPLATE_COLUMNS)
        editor_digest = hashlib.sha256(
            json.dumps(st.session_state.mapped_rows, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:12]
        edited = st.data_editor(
            frame,
            num_rows="dynamic",
            width="stretch",
            disabled=["Extracted Pdf name if required"],
            key=f"parts_editor_{PIPELINE_VERSION}_{editor_digest}",
        )
        edited["Extracted Pdf name if required"] = edited["Sub Component Name"].map(
            _extracted_pdf_name_for
        )
        # Pandas represents empty editor cells as NaN. Reapply the canonical
        # contract so every export route removes NaN literals, repairs OCR
        # word splits, and normalizes identifier spacing consistently.
        edited_rows = [
            CanonicalSpareRow.model_validate(row).canonical_dict()
            for row in edited.to_dict(orient="records")
        ]
        if st.button("Save reviewed changes"):
            st.session_state.mapped_rows = edited_rows
            _rewrite_result_bundle()
            st.success("Reviewed changes saved. Refresh/back will restore this version.")
        if st.session_state.applied_feedback_rules:
            st.info(
                f"Applied {len(st.session_state.applied_feedback_rules)} feedback rule(s) "
                "to this output."
            )

        with st.expander("Feedback and reusable rules", expanded=False):
            st.caption(
                "Save positive/negative feedback. Negative feedback can optionally become "
                "an approved deterministic rule for future runs."
            )
            active_rule_count = len(load_rules())
            st.write(f"Approved reusable rules available: {active_rule_count}")
            with st.form("extraction_feedback_form"):
                feedback_type = st.radio(
                    "Feedback type",
                    ("Positive", "Negative"),
                    horizontal=True,
                )
                feedback_page = st.text_input(
                    "Page No (optional)",
                    value="",
                    placeholder="e.g. 14",
                )
                feedback_row = st.number_input(
                    "Output row number (optional, 1-based)",
                    min_value=0,
                    max_value=max(0, len(edited_rows)),
                    value=0,
                    step=1,
                    help="Use 0 when feedback is about the whole output/page.",
                )
                feedback_field = st.selectbox(
                    "Field (optional)",
                    ["", *TEMPLATE_COLUMNS],
                )
                default_wrong_value = ""
                if (
                    feedback_row
                    and feedback_field
                    and 1 <= int(feedback_row) <= len(edited_rows)
                ):
                    default_wrong_value = str(
                        edited_rows[int(feedback_row) - 1].get(feedback_field) or ""
                    )
                wrong_value = st.text_input(
                    "Wrong/current value (for negative feedback)",
                    value=default_wrong_value,
                )
                correct_value = st.text_input(
                    "Correct value (for negative feedback)",
                    value="",
                )
                notes = st.text_area(
                    "Notes",
                    placeholder="Example: Manufacturer was hallucinated; use title-block maker from previous page.",
                )
                scope_choice = st.selectbox(
                    "Apply reusable rule to",
                    (
                        "This PDF only",
                        "Same manual name",
                        "All PDFs",
                    ),
                    help="Keep this as 'This PDF only' unless the correction is truly reusable.",
                )
                create_rule = st.checkbox(
                    "Create approved reusable correction rule",
                    value=False,
                    disabled=feedback_type != "Negative",
                )
                submitted_feedback = st.form_submit_button("Save feedback")

            if submitted_feedback:
                scope_map = {
                    "This PDF only": "pdf",
                    "Same manual name": "manual",
                    "All PDFs": "global",
                }
                feedback_entry = append_feedback({
                    "feedback_type": feedback_type.casefold(),
                    "source_filename": uploaded_file.name,
                    "source_sha256": source_hash,
                    "manual_name": manual_pdf_name,
                    "selected_pages": st.session_state.selected_pages,
                    "page_no": feedback_page,
                    "row_no": int(feedback_row or 0),
                    "field_name": feedback_field,
                    "wrong_value": wrong_value,
                    "correct_value": correct_value,
                    "notes": notes,
                })
                saved_rule = None
                if create_rule:
                    if not feedback_field or not correct_value.strip():
                        st.warning(
                            "Feedback saved, but rule was not created because field and "
                            "correct value are required."
                        )
                    else:
                        rule = build_correction_rule(
                            field_name=feedback_field,
                            wrong_value=wrong_value,
                            correct_value=correct_value,
                            scope=scope_map[scope_choice],
                            pdf_hash=source_hash,
                            manual_name=manual_pdf_name,
                            page_no=feedback_page,
                            notes=notes,
                        )
                        saved_rule = save_rule(rule)
                if saved_rule:
                    st.success(
                        f"Feedback saved and reusable rule created: {saved_rule['id']}. "
                        "Parse again to apply it automatically."
                    )
                else:
                    st.success(f"Feedback saved: {feedback_entry['id']}")

        with st.expander("Optional accuracy check", expanded=False):
            st.caption(
                "If you have a reviewed XLSX/XLSM, upload it to compare this extraction "
                "field by field. Skip this step if no reviewed file is available."
            )
            reviewed_workbook = st.file_uploader(
                "Reviewed XLSX/XLSM",
                type=["xlsx", "xlsm"],
                key="ground_truth",
            )
            if reviewed_workbook and st.button("Calculate accuracy"):
                temporary = Path("storage/processed") / f"ground_truth_{hashlib.sha256(reviewed_workbook.getvalue()).hexdigest()[:12]}{Path(reviewed_workbook.name).suffix}"
                temporary.parent.mkdir(parents=True, exist_ok=True)
                temporary.write_bytes(reviewed_workbook.getvalue())
                try:
                    storage.put_bytes(
                        f"processed/{source_hash[:16]}/{temporary.name}",
                        reviewed_workbook.getvalue(),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                except Exception as error:
                    st.warning(f"Could not save reviewed workbook to configured storage: {error}")
                expected_rows = load_template_rows(temporary, pages=st.session_state.selected_pages)
                report = evaluate_rows(edited_rows, expected_rows)
                st.metric("Row F1", f"{report['row_f1']:.1%}")
                st.dataframe(pd.DataFrame(report["fields"]).T, width="stretch")

        if st.button("Write to XLSM template"):
            output_workbook_name = f"{Path(uploaded_file.name).stem}.xlsm"
            output_path = write_rows_to_xlsm(
                template_path="format/templates/master_template.xlsm",
                output_path=Path("storage/processed") / output_workbook_name,
                rows=edited_rows,
            )
            try:
                output_location = storage.put_file(
                    f"processed/{source_hash[:16]}/{output_workbook_name}",
                    output_path,
                    content_type="application/vnd.ms-excel.sheet.macroEnabled.12",
                )
                st.caption(f"Stored workbook: {output_location}")
            except Exception as error:
                st.warning(f"Workbook created locally, but could not save it to configured storage: {error}")
            with open(output_path, "rb") as handle:
                st.download_button(
                    "Download updated XLSM",
                    data=handle.read(),
                    file_name=output_workbook_name,
                    mime="application/vnd.ms-excel.sheet.macroEnabled.12",
                )

if not uploaded_file and st.session_state.mapped_rows:
    _render_restored_result()
