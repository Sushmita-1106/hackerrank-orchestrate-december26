"""Output validator for checking schema, JSON fields, budget math, and evidence refs."""

from typing import Any

REQUIRED_COLUMNS = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]

JSON_ARRAY_FIELDS = [
    "allocations_json",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
]


def _collect_valid_source_ids(evidence: dict[str, Any]) -> set[str]:
    """Collect all valid source IDs from the retrieved evidence bundle."""
    ids: set[str] = {evidence["request"]["case_id"], evidence["request"]["campaign_id"]}
    for s in evidence.get("scopes", []):
        if s.get("scope_id"):
            ids.add(s["scope_id"])
    for d in evidence.get("deliveries", []):
        if d.get("delivery_id"):
            ids.add(d["delivery_id"])
    for a in evidence.get("ads", []):
        if a.get("ad_id"):
            ids.add(a["ad_id"])
    for o in evidence.get("outcome_reports", []):
        if o.get("report_id"):
            ids.add(o["report_id"])
    for sr in evidence.get("secondary_reports", []):
        if sr.get("report_id"):
            ids.add(sr["report_id"])
    for lim in evidence.get("ad_limits", []):
        if lim.get("limit_id"):
            ids.add(lim["limit_id"])
    for ab in evidence.get("ab_tests", []):
        if ab.get("comparison_id"):
            ids.add(ab["comparison_id"])
    for vs in evidence.get("video_segment_metrics", []):
        if vs.get("segment_report_id"):
            ids.add(vs["segment_report_id"])
    return ids


def validate_case_output(
    row: dict[str, Any],
    request: dict[str, str],
    evidence: dict[str, Any],
) -> list[str]:
    """Validate a single generated output row. Returns a list of error strings (empty if valid)."""
    errors: list[str] = []

    for col in REQUIRED_COLUMNS:
        if col not in row:
            errors.append(f"Missing required column: {col}")

    if row.get("case_id") != request.get("case_id"):
        errors.append(f"case_id mismatch: {row.get('case_id')} != {request.get('case_id')}")

    for field in JSON_ARRAY_FIELDS:
        val = row.get(field)
        if not isinstance(val, list) or not all(isinstance(item, dict) for item in val):
            errors.append(f"{field} must be a list of objects")

    # Budget reconciliation
    try:
        budget = round(float(request["budget_usd"]), 2)
        unalloc = round(float(row["unallocated_budget_usd"]), 2)
        alloc_sum = round(sum(float(a.get("allocation_usd", 0)) for a in row.get("allocations_json", [])), 2)
        if round(alloc_sum + unalloc, 2) != budget:
            errors.append(f"Budget mismatch: {alloc_sum} + {unalloc} != {budget}")
    except (TypeError, ValueError, KeyError) as exc:
        errors.append(f"Invalid budget/allocation numeric value: {exc}")

    # Evidence reference check
    valid_ids = _collect_valid_source_ids(evidence)
    for ref in row.get("evidence_refs_json", []):
        sid = ref.get("source_id")
        if sid and sid not in valid_ids:
            errors.append(f"Unknown evidence source_id: {sid}")

    if not isinstance(row.get("rationale"), str) or not row["rationale"].strip():
        errors.append("rationale must be a non-empty string")

    # Proposed comparison checks
    for comp in row.get("comparisons_json", []):
        if isinstance(comp, dict) and comp.get("status") == "proposed":
            est = comp.get("estimated_cost_usd")
            fits_b = comp.get("fits_budget")
            if est is not None and (not isinstance(est, (int, float)) or est < 0):
                errors.append(f"Invalid estimated_cost_usd in proposed comparison: {est}")
            if fits_b is not None and not isinstance(fits_b, bool):
                errors.append(f"fits_budget must be boolean: {fits_b}")
            if isinstance(est, (int, float)) and isinstance(fits_b, bool):
                unalloc_val = float(row.get("unallocated_budget_usd", 0.0))
                if fits_b != (float(est) <= unalloc_val):
                    errors.append(f"fits_budget={fits_b} inconsistent with estimated_cost_usd={est} vs unallocated={unalloc_val}")
            if comp.get("fits_deadline") is not None and not isinstance(comp["fits_deadline"], bool):
                errors.append(f"fits_deadline must be boolean: {comp['fits_deadline']}")

    # Creative recommendation timestamp & ad_variant_id checks
    known_ads = {a.get("ad_id") for a in evidence.get("ads", [])}
    valid_ts: set[str] = set()
    for vs in evidence.get("video_segment_metrics", []):
        s_ms, e_ms = vs.get("segment_start_ms"), vs.get("segment_end_ms")
        if s_ms is not None and e_ms is not None:
            s_m, s_s = divmod(int(s_ms) // 1000, 60)
            e_m, e_s = divmod(int(e_ms) // 1000, 60)
            valid_ts.add(f"{s_m:02d}:{s_s:02d}–{e_m:02d}:{e_s:02d}")
            valid_ts.add(f"{s_m:02d}:{s_s:02d}-{e_m:02d}:{e_s:02d}")

    for rec in row.get("creative_recommendations_json", []):
        if isinstance(rec, dict):
            ad_ref = rec.get("ad_variant_id")
            if ad_ref is not None and ad_ref not in known_ads:
                errors.append(f"Creative rec references unknown ad_variant_id: {ad_ref}")
            ts = rec.get("reference") or rec.get("timestamp_range") or rec.get("timestamp")
            if isinstance(ts, str) and ":" in ts and valid_ts and ts not in valid_ts:
                errors.append(f"Creative rec timestamp '{ts}' not found in video_segment_metrics")

    return errors
