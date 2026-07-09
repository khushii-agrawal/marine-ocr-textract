"""Persistent extraction feedback and deterministic reusable rules."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


FEEDBACK_LOG_PATH = Path("storage/feedback/feedback.jsonl")
RULES_PATH = Path("storage/feedback/rules.json")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(value: object) -> str:
    return " ".join(str(value or "").split()).strip()


def _key(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def manual_key(value: object) -> str:
    text = _clean(value)
    return _key(Path(text).stem)


def load_rules(path: str | Path = RULES_PATH) -> list[dict[str, Any]]:
    rule_path = Path(path)
    if not rule_path.exists():
        return []
    try:
        payload = json.loads(rule_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


def save_rule(rule: dict[str, Any], path: str | Path = RULES_PATH) -> dict[str, Any]:
    rule_path = Path(path)
    rules = load_rules(rule_path)
    stored = {
        "id": rule.get("id") or uuid.uuid4().hex,
        "created_at": rule.get("created_at") or _now_iso(),
        "enabled": bool(rule.get("enabled", True)),
        **rule,
    }
    rules.append(stored)
    rule_path.parent.mkdir(parents=True, exist_ok=True)
    rule_path.write_text(
        json.dumps(rules, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return stored


def append_feedback(entry: dict[str, Any], path: str | Path = FEEDBACK_LOG_PATH) -> dict[str, Any]:
    log_path = Path(path)
    stored = {
        "id": entry.get("id") or uuid.uuid4().hex,
        "created_at": entry.get("created_at") or _now_iso(),
        **entry,
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(stored, ensure_ascii=False) + "\n")
    return stored


def _scope_matches(rule: dict[str, Any], *, pdf_hash: str, manual_name: str) -> bool:
    scope = str(rule.get("scope") or "pdf").casefold()
    if scope == "global":
        return True
    if scope == "manual":
        return manual_key(rule.get("manual_name")) == manual_key(manual_name)
    # Default safe scope: exact uploaded PDF hash.
    return _clean(rule.get("pdf_hash")) == _clean(pdf_hash)


def matching_rules(
    *,
    pdf_hash: str,
    manual_name: str,
    page_no: object | None = None,
    rules: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    candidates = load_rules() if rules is None else rules
    page_text = _clean(page_no)
    matched: list[dict[str, Any]] = []
    for rule in candidates:
        if not rule.get("enabled", True):
            continue
        if not _scope_matches(rule, pdf_hash=pdf_hash, manual_name=manual_name):
            continue
        rule_page = _clean(rule.get("page_no"))
        if rule_page and page_text and rule_page != page_text:
            continue
        matched.append(rule)
    return matched


def apply_rules_to_rows(
    rows: list[dict[str, Any]],
    *,
    pdf_hash: str,
    manual_name: str,
    rules: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Apply approved deterministic feedback rules to canonical rows."""
    active_rules = load_rules() if rules is None else rules
    updated_rows: list[dict[str, Any]] = []
    applied: list[str] = []
    for row in rows:
        values = dict(row)
        row_rules = matching_rules(
            pdf_hash=pdf_hash,
            manual_name=manual_name,
            page_no=values.get("Page No"),
            rules=active_rules,
        )
        for rule in row_rules:
            rule_type = str(rule.get("rule_type") or "")
            if rule_type not in {"field_correction", "manufacturer_correction"}:
                continue
            field = _clean(rule.get("field_name") or "Manufacturer")
            if not field:
                continue
            wrong_value = _clean(rule.get("wrong_value"))
            correct_value = _clean(rule.get("correct_value"))
            if not correct_value:
                continue
            current_value = _clean(values.get(field))
            if wrong_value and _key(current_value) != _key(wrong_value):
                continue
            if not wrong_value and current_value:
                continue
            if values.get(field) != correct_value:
                values[field] = correct_value
                applied.append(str(rule.get("id") or rule_type))
        updated_rows.append(values)
    return updated_rows, applied


def build_correction_rule(
    *,
    field_name: str,
    wrong_value: str,
    correct_value: str,
    scope: str,
    pdf_hash: str,
    manual_name: str,
    page_no: str = "",
    notes: str = "",
) -> dict[str, Any]:
    field = _clean(field_name)
    return {
        "rule_type": (
            "manufacturer_correction"
            if field.casefold() == "manufacturer"
            else "field_correction"
        ),
        "scope": scope,
        "pdf_hash": pdf_hash if scope == "pdf" else "",
        "manual_name": manual_name if scope in {"pdf", "manual"} else "",
        "page_no": _clean(page_no),
        "field_name": field,
        "wrong_value": _clean(wrong_value),
        "correct_value": _clean(correct_value),
        "notes": _clean(notes),
        "enabled": True,
    }
