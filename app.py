"""Main Streamlit entry point for AWS OCR."""
import streamlit as st
from core.page_parser import parse_page_range
from core.pdf_extractor import extract_pages, get_page_count
from core.rotation_corrector import correct_pdf_rotation
from core.textract_client import analyze_single_page_bytes
import json

st.set_page_config(page_title="Marine OCR - Textract Test", layout="wide")
st.title("Marine OCR — Manual Page Extractor & Textract Test")

# Initialize session state to persist data across reruns
if "minimized_pdf" not in st.session_state:
    st.session_state.minimized_pdf = None
if "corrected_pdf" not in st.session_state:
    st.session_state.corrected_pdf = None

# ---------- Step 1: Upload ----------
uploaded_file = st.file_uploader("Upload manufacturer manual (PDF)", type=["pdf"])

if uploaded_file:
    file_bytes = uploaded_file.read()
    total_pages = get_page_count(file_bytes)
    st.info(f"Total pages in PDF: {total_pages}")

    # ---------- Step 2: Page range input ----------
    page_input = st.text_input(
        "Enter page range (e.g. 1,3,5-8)",
        placeholder="1,3,5-8"
    )

    if page_input:
        valid_pages, invalid_pages = parse_page_range(page_input, total_pages)

        if invalid_pages:
            st.warning(f"Ignoring out-of-range pages: {invalid_pages}")

        if valid_pages:
            st.success(f"Will extract pages: {valid_pages}")

            # ---------- Step 3: Extract + Rotate Correct ----------
            if st.button("Extract & Fix Rotation"):
                with st.spinner("Extracting selected pages..."):
                    minimized_pdf = extract_pages(file_bytes, valid_pages)
                    st.session_state.minimized_pdf = minimized_pdf

                with st.spinner("Detecting and correcting rotation (this may take a moment)..."):
                    corrected_pdf = correct_pdf_rotation(minimized_pdf)
                    st.session_state.corrected_pdf = corrected_pdf

                st.success("Pages extracted and rotation corrected!")

            # ---------- Step 4: Show download + Textract option ----------
            if st.session_state.corrected_pdf:
                st.download_button(
                    "Download corrected PDF",
                    data=st.session_state.corrected_pdf,
                    file_name="corrected_minimized.pdf",
                    mime="application/pdf"
                )

                st.divider()
                st.subheader("Run Textract Analysis")

                corrected_page_count = get_page_count(st.session_state.corrected_pdf)

                if corrected_page_count == 1:
                    if st.button("Send to Textract"):
                        with st.spinner("Calling Textract API..."):
                            try:
                                response = analyze_single_page_bytes(st.session_state.corrected_pdf)
                                st.success("Textract analysis complete!")

                                # Show raw JSON (collapsible)
                                with st.expander("Raw Textract Response (JSON)"):
                                    st.json(response)

                                # Extract and show detected tables/forms summary
                                blocks = response.get("Blocks", [])
                                table_count = sum(1 for b in blocks if b["BlockType"] == "TABLE")
                                line_count = sum(1 for b in blocks if b["BlockType"] == "LINE")

                                st.metric("Tables detected", table_count)
                                st.metric("Text lines detected", line_count)

                            except Exception as e:
                                st.error(f"Textract call failed: {e}")
                else:
                    st.warning(
                        f"Corrected PDF has {corrected_page_count} pages. "
                        "Sync Textract API supports only 1 page at a time. "
                        "Multi-page async flow (S3 + start_document_analysis) coming next."
                    )
        else:
            st.error("No valid pages found in the given range.")