"""Deterministic alignment of COM/XML evidence into explicit-source draft decisions."""
from __future__ import annotations

import time
from copy import deepcopy
from typing import Any, Mapping

from formatter.errors import FormatterError
from formatter.extract.standalone_com import ComExtraction
from formatter.extract.standalone_stories import ATTRIBUTES, CONFIDENCES, SOURCE_CHANNELS, ExtractionResult, normalize_property_value
from formatter.io.fs import canonical_json
from formatter.schema.spec import NeedsConfirmationError

DEFAULT_VALUES: dict[str, Any] = {
    "font": "宋体", "latin_font": "Times New Roman", "font_size": 12,
    "bold": False, "italic": False, "alignment": "left",
    "line_spacing": {"rule": "single"}, "space_before": {"pt": 0, "lines": 0},
    "space_after": {"pt": 0, "lines": 0}, "first_line_indent": {"chars": 0, "pt": 0},
    "left_indent": {"chars": 0, "pt": 0}, "keep_next": False, "snap_to_grid": True,
}


def new_spec_id() -> str:
    """Generate a sortable, specification-compatible ULID."""
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    milliseconds = int(time.time_ns() // 1_000_000)
    value = (milliseconds << 80) | int.from_bytes(__import__("secrets").token_bytes(10), "big")
    encoded = ""
    for _ in range(26):
        value, remainder = divmod(value, 32)
        encoded = alphabet[remainder] + encoded
    return "sp_" + encoded


def validate_vocabularies(value: str, vocabulary: frozenset[str]) -> None:
    if value not in vocabulary:
        raise FormatterError("SPEC_CHAIN_BROKEN", "W3.1 闭集词表校验失败", details={"value": value, "allowed": sorted(vocabulary)})


def _default_for(attribute: str) -> Any:
    return deepcopy(DEFAULT_VALUES[attribute])


def align_evidence(xml: ExtractionResult, com: ComExtraction | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Return draft rows, rules, unresolved items, style evidence and XML evidence.

    COM style anchors win conflicts; direct paragraph overrides remain separately visible.
    A missing value stays unresolved even when a recommended default is available.
    """
    rows: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    styles: dict[str, Any] = {}
    evidence = deepcopy(xml.evidence)
    style_ids = list(dict.fromkeys([*xml.styles, *(com.style_facts if com else {})]))
    for style_id in style_ids:
        xml_style = xml.styles.get(style_id, {})
        com_style = com.style_facts.get(style_id, {}) if com else {}
        for attribute in ATTRIBUTES:
            rule_id = f"{style_id}.{attribute}"
            xml_fact = xml_style.get(attribute, {})
            xml_raw = xml_fact.get("value") if isinstance(xml_fact, dict) else xml_fact
            com_fact = com_style.get(attribute, {})
            com_raw = com_fact.get("value") if isinstance(com_fact, dict) else None
            xml_value = normalize_property_value(attribute, xml_raw)
            com_value = normalize_property_value(attribute, com_raw)
            conflict = com_value is not None and xml_value is not None and canonical_json(com_value) != canonical_json(xml_value)
            if com_value is not None:
                value = com_value
                confidence = "verified_com"
                channel = "template_observed"
            elif xml_value is not None and com_style:
                # XML agrees with a COM style only when the COM attribute has a real value.
                confidence = "missing_gap"
                value = None
                channel = "agent_derived"
            elif xml_value is not None:
                value = xml_value
                confidence = "inferred_low_sample"
                channel = "agent_derived"
            else:
                value = None
                confidence = "missing_gap"
                channel = "preset_fallback"
            refs = [f"evidence.{rule_id}.value", f"styles.{rule_id}.value"]
            if com_value is not None:
                refs.append(f"com.styles.{style_id}.{attribute}.value")
            row = {
                "rule_id": rule_id, "category": style_id, "attribute": attribute,
                "template_value": value, "recommended_default": _default_for(attribute),
                "source_channel": channel, "value_origin": "com:style" if com_value is not None else "xml:style_cascade" if value is not None else "gap",
                "confidence": confidence, "final_value": value,
                "decision": "template_observed" if value is not None and confidence == "verified_com" else "unresolved",
                "confirmed_by": None, "evidence_refs": refs,
            }
            if value is None:
                unresolved.append({"rule_id": rule_id, "category": style_id, "attribute": attribute, "reason": "模板缺少可复现取值", "recommended_default": row["recommended_default"], "evidence_refs": refs})
            rows.append(row)
            styles[rule_id] = {"value": value, "xml_value": xml_value, "com_value": com_value, "confidence": confidence, "conflict": conflict, "direct_overrides": [item["paragraph_id"] for item in xml.paragraphs if item["style_id"] == style_id and item["direct_override"].get(attribute)]}
            evidence[rule_id] = {"value": value, "xml_value": xml_value, "com_value": com_value, "xml_raw": xml_raw, "com_raw": com_raw, "method": "com_style_anchor" if com_value is not None else "xml_style_cascade", "conflict": conflict}
    rules = [{
        "rule_id": row["rule_id"], "category": row["category"], "attribute": row["attribute"],
        "final_value": row["final_value"], "source_channel": row["source_channel"],
        "value_origin": row["value_origin"], "confidence": row["confidence"],
        "decision": row["decision"], "confirmed_by": None, "evidence_refs": row["evidence_refs"],
    } for row in rows]
    return rows, rules, unresolved, styles, evidence


def apply_decisions(
    bundle: Any,
    decisions: Mapping[str, Any],
    confirmed_by: str,
    *,
    issue_new_id: bool = True,
) -> Any:
    """Apply explicit user decisions, never auto-filling unresolved template gaps."""
    from datetime import datetime, timezone
    from formatter.schema.spec import (
        FormatSpecV2, SourceTable, compute_spec_sha256, compute_table_sha256, verify_spec_chain,
    )

    if not confirmed_by or not confirmed_by.strip():
        raise FormatterError("INVALID_INPUT", "confirmed_by 必须为非空确认人")
    payload = bundle.model_dump(mode="json")
    rows = deepcopy(payload["source_table"]["rows"])
    spec = deepcopy(payload["format_spec"])
    rules = {rule["rule_id"]: rule for rule in spec["rules"]}
    unresolved = {item["rule_id"]: item for item in spec.get("unresolved", [])}
    conflicts = list(spec.get("conflicts", []))
    unknown = set(decisions) - set(rules)
    if unknown:
        raise FormatterError("INVALID_INPUT", "决策包含未知 rule_id", details={"unknown_rule_ids": sorted(unknown)})
    for row in rows:
        rule_id = row["rule_id"]
        if rule_id not in decisions:
            if row["decision"] == "unresolved" or row["final_value"] is None:
                raise NeedsConfirmationError("模板缺口仍保持未确认", details={"rule_id": rule_id})
            continue
        decision = decisions[rule_id]
        decision_name = "user_confirmed"
        if isinstance(decision, Mapping) and ("value" in decision or "decision" in decision):
            if "value" not in decision:
                raise FormatterError("INVALID_INPUT", "显式决策必须包含 value", details={"rule_id": rule_id})
            value = decision["value"]
            decision_name = str(decision.get("decision", decision_name))
        else:
            value = decision
        if value is None:
            raise FormatterError("INVALID_INPUT", "显式决策值不得为 null", details={"rule_id": rule_id})
        row["final_value"] = value
        row["confirmed_by"] = confirmed_by
        if decision_name == "user_selected_default":
            if canonical_json(value) != canonical_json(row["recommended_default"]):
                raise FormatterError("INVALID_INPUT", "采用默认值的决策必须逐字等于 recommended_default", details={"rule_id": rule_id})
            row["source_channel"] = "preset_fallback"
            row["value_origin"] = "preset:user_selected_default"
            row["confidence"] = "missing_gap"
        else:
            row["source_channel"] = "user_explicit"
            row["value_origin"] = "user:explicit_decision"
            row["confidence"] = "inferred_low_sample"
            if canonical_json(value) != canonical_json(row["template_value"]):
                conflicts = [item for item in conflicts if item.get("rule_id") != rule_id]
                conflicts.append({"rule_id": rule_id, "template_value": row["template_value"], "final_value": value, "confirmed_by": confirmed_by})
        row["decision"] = decision_name
        rule = rules[rule_id]
        for key in ("final_value", "source_channel", "value_origin", "confidence", "decision", "confirmed_by", "evidence_refs"):
            rule[key] = deepcopy(row[key])
        unresolved.pop(rule_id, None)
    for item in unresolved.values():
        item["decision"] = "unresolved"
    table = SourceTable.model_validate({"report_sha256": payload["source_table"]["report_sha256"], "table_sha256": None, "rows": rows})
    table.table_sha256 = compute_table_sha256(table)
    spec["confirmation"] = None
    spec["spec_sha256"] = None
    if issue_new_id:
        spec["parent_spec_id"] = spec["spec_id"]
        spec["spec_id"] = new_spec_id()
    spec["rules"] = list(rules.values())
    spec["unresolved"] = list(unresolved.values())
    spec["conflicts"] = conflicts
    spec["derivations"]["table_sha256"] = table.table_sha256
    format_spec = FormatSpecV2.model_validate(spec)
    format_spec.spec_sha256 = compute_spec_sha256(format_spec)
    format_spec.confirmation = {
        "spec_sha256": format_spec.spec_sha256, "table_sha256": table.table_sha256,
        "confirmed_by": confirmed_by, "confirmed_at": datetime.now(timezone.utc).isoformat(), "mode": "interactive",
    }
    result = bundle.model_copy(deep=True)
    result.source_table = table
    result.format_spec = format_spec
    if unresolved:
        raise NeedsConfirmationError("仍有未确认缺口", details={"rule_ids": sorted(unresolved)})
    verify_spec_chain(bundle=result)
    return result


__all__ = ["DEFAULT_VALUES", "align_evidence", "apply_decisions", "new_spec_id", "validate_vocabularies"]
