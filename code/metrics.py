"""Deterministic metrics and spend-cap calculator for marketing requests."""

from typing import Any


def _is_settled(row: dict[str, Any], as_of: str) -> bool:
    """Return True if a report has settled by `as_of`."""
    settles_on = row.get("settles_on")
    if not settles_on:
        return True
    return str(settles_on) <= as_of


def _check_operator(value: float, operator: str, limit: float) -> bool:
    """Evaluate `value <operator> limit` safely."""
    if operator == "<=":
        return value <= limit
    if operator == "<":
        return value < limit
    if operator == ">=":
        return value >= limit
    if operator == ">":
        return value > limit
    return False


def _compute_effective_cap(
    scope: dict[str, Any],
    ad_limits: list[dict[str, Any]],
) -> tuple[float | None, int | None]:
    """Compute the USD spend cap and separate remaining_capacity from scope and ad limits."""
    if not scope.get("eligible"):
        return 0.0, 0

    caps: list[float] = []
    if scope.get("max_spend_usd") is not None:
        caps.append(float(scope["max_spend_usd"]))

    capacities: list[int] = []
    for lim in ad_limits:
        if lim.get("max_spend_usd") is not None:
            caps.append(float(lim["max_spend_usd"]))
        if lim.get("remaining_capacity") is not None:
            capacities.append(int(lim["remaining_capacity"]))

    usd_cap = min(caps) if caps else None
    rem_cap = min(capacities) if capacities else None
    return usd_cap, rem_cap


def compute_case_metrics(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """Compute primary metrics, secondary metrics, limits, and caps for all deliveries in a case."""
    req = evidence["request"]
    as_of = req["as_of"]
    objective = req["objective"]
    success_event = req["success_event"]
    sec_metric_name = req["secondary_metric"]
    sec_operator = req["secondary_operator"]
    sec_limit = float(req["secondary_limit_pct"]) if req.get("secondary_limit_pct") else None

    scopes_by_id = {s["scope_id"]: s for s in evidence["scopes"]}

    outcomes_by_del: dict[str, list[dict[str, Any]]] = {}
    for o in evidence["outcome_reports"]:
        outcomes_by_del.setdefault(o["delivery_id"], []).append(o)

    sec_by_del: dict[str, list[dict[str, Any]]] = {}
    for s in evidence["secondary_reports"]:
        sec_by_del.setdefault(s["delivery_id"], []).append(s)

    limits_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for lim in evidence["ad_limits"]:
        limits_by_key.setdefault((lim["scope_id"], lim["ad_id"]), []).append(lim)

    results: list[dict[str, Any]] = []
    for d in evidence["deliveries"]:
        del_id = d["delivery_id"]
        scope_id = d["scope_id"]
        ad_id = d["ad_id"]
        spend_usd = float(d["spend_usd"] or 0.0)
        scope = scopes_by_id.get(scope_id, {})

        # 1. Qualifying outcomes
        matching_outcomes = [
            o for o in outcomes_by_del.get(del_id, []) if o.get("event") == success_event
        ]
        if not matching_outcomes:
            out_status = "unavailable"
            qualifying_outcomes = None
        else:
            settled_outcomes = [o for o in matching_outcomes if _is_settled(o, as_of)]
            if len(settled_outcomes) == len(matching_outcomes):
                out_status = "confirmed"
                qualifying_outcomes = sum(int(o["count"] or 0) for o in settled_outcomes)
            else:
                out_status = "pending"
                qualifying_outcomes = None

        # 2. Primary metric
        if objective == "max_confirmed_outcomes":
            primary_val = qualifying_outcomes
            primary_unit = "count"
        elif objective == "net_value":
            primary_unit = "USD"
            if out_status == "confirmed" and qualifying_outcomes is not None:
                outcome_val = float(req["outcome_value_usd"]) if req.get("outcome_value_usd") else 0.0
                incentive_cost = float(req["incentive_cost_usd"]) if req.get("incentive_cost_usd") else 0.0
                primary_val = round(qualifying_outcomes * (outcome_val - incentive_cost) - spend_usd, 2)
            else:
                primary_val = None
        else:
            primary_unit = "USD"
            if out_status == "confirmed" and qualifying_outcomes and qualifying_outcomes > 0:
                primary_val = round(spend_usd / qualifying_outcomes, 2)
            else:
                primary_val = None
                if out_status == "confirmed":
                    out_status = "unavailable"

        # 3. Secondary metric & limit check
        matching_sec = [
            s for s in sec_by_del.get(del_id, []) if s.get("metric") == sec_metric_name
        ]
        if not matching_sec:
            sec_status = "unavailable"
            sec_val = None
            meets_limit = None
        else:
            sec_row = matching_sec[-1]
            if not _is_settled(sec_row, as_of):
                sec_status = "pending"
                sec_val = None
                meets_limit = None
            else:
                num = sec_row.get("numerator")
                den = sec_row.get("denominator")
                if num is None or den is None or int(den) == 0:
                    sec_status = "unavailable"
                    sec_val = None
                    meets_limit = None
                else:
                    sec_status = "confirmed"
                    sec_val = round((int(num) / int(den)) * 100.0, 2)
                    meets_limit = _check_operator(sec_val, sec_operator, sec_limit) if sec_limit is not None else True

        # 4. Effective spend cap & remaining capacity
        ad_lims = limits_by_key.get((scope_id, ad_id), [])
        effective_cap, remaining_capacity = _compute_effective_cap(scope, ad_lims)

        results.append(
            {
                "delivery_id": del_id,
                "ad_variant_id": ad_id,
                "scope_id": scope_id,
                "eligible": bool(scope.get("eligible")),
                "spend_usd": spend_usd,
                "qualifying_outcomes": qualifying_outcomes,
                "effective_cap_usd": effective_cap,
                "remaining_capacity": remaining_capacity,
                "primary": {
                    "name": objective,
                    "value": primary_val,
                    "unit": primary_unit,
                    "status": out_status,
                },
                "secondary": {
                    "name": sec_metric_name,
                    "value": sec_val,
                    "unit": "percent",
                    "status": sec_status,
                    "operator": sec_operator,
                    "limit": sec_limit,
                    "meets_limit": meets_limit,
                },
            }
        )

    return results


if __name__ == "__main__":
    from data_loader import DatasetLoader

    loader = DatasetLoader(dataset_dir="dataset")
    try:
        samples = loader.load_requests("sample_marketing_requests.csv")
        for req in samples[:2]:
            ev = loader.get_case_evidence(req)
            metrics = compute_case_metrics(ev)
            print(f"\n=== {req['case_id']} (objective={req['objective']}, limit={req['secondary_operator']} {req['secondary_limit_pct']}%) ===")
            for m in metrics:
                print(
                    f"  {m['ad_variant_id']} @ {m['scope_id']} (eligible={m['eligible']}, cap=${m['effective_cap_usd']}): "
                    f"spend=${m['spend_usd']}, outcomes={m['qualifying_outcomes']}, "
                    f"primary={m['primary']['value']} ({m['primary']['status']}), "
                    f"secondary={m['secondary']['value']}% ({m['secondary']['status']}, meets={m['secondary']['meets_limit']})"
                )
    finally:
        loader.close()
