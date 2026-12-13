"""Deterministic budget planner for marketing requests."""

from typing import Any


def _is_candidate_eligible(metric: dict[str, Any]) -> tuple[bool, str]:
    """Check whether a delivery metric record passes all hard constraints."""
    if not metric.get("eligible"):
        return False, "scope_ineligible"

    cap = metric.get("effective_cap_usd")
    if cap is not None and cap <= 0:
        return False, "zero_spend_cap"

    rem_cap = metric.get("remaining_capacity")
    if rem_cap is not None and rem_cap <= 0:
        return False, "zero_remaining_capacity"

    primary = metric.get("primary", {})
    if primary.get("status") != "confirmed" or primary.get("value") is None:
        return False, f"primary_{primary.get('status', 'unavailable')}"

    secondary = metric.get("secondary", {})
    if secondary.get("status") != "confirmed":
        return False, f"secondary_{secondary.get('status', 'unavailable')}"
    if secondary.get("meets_limit") is not True:
        return False, "secondary_limit_failed"

    return True, "eligible"


def _rank_key(metric: dict[str, Any], objective: str) -> tuple[float, str, str]:
    """Return a deterministic sort key according to the campaign objective."""
    val = float(metric["primary"]["value"])
    if objective == "cost_per_outcome":
        score = val  # Lower is better
    elif objective in ("max_confirmed_outcomes", "net_value"):
        score = -val  # Higher is better
    else:
        score = val
    return (score, metric["scope_id"], metric["ad_variant_id"])


def plan_budget_allocation(
    request: dict[str, Any],
    metrics: list[dict[str, Any]],
) -> dict[str, Any]:
    """Deterministically rank eligible candidates and allocate budget up to caps."""
    budget_usd = float(request["budget_usd"])
    objective = request["objective"]

    eligible_candidates: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for m in metrics:
        ok, reason = _is_candidate_eligible(m)
        if ok:
            eligible_candidates.append(m)
        else:
            excluded.append(
                {
                    "ad_variant_id": m["ad_variant_id"],
                    "scope_id": m["scope_id"],
                    "reason": reason,
                }
            )

    # Sort all eligible candidates by objective
    ranked = sorted(eligible_candidates, key=lambda m: _rank_key(m, objective))

    # Select at most one best ad per scope_id to avoid double-allocating a scope cap
    best_per_scope: list[dict[str, Any]] = []
    seen_scopes: set[str] = set()
    for m in ranked:
        sc_id = m["scope_id"]
        if sc_id not in seen_scopes:
            seen_scopes.add(sc_id)
            best_per_scope.append(m)

    remaining_budget = budget_usd
    allocations: list[dict[str, Any]] = []
    selected: list[dict[str, Any]] = []

    for m in best_per_scope:
        if remaining_budget <= 0:
            break
        cap = m.get("effective_cap_usd")
        alloc_usd = remaining_budget if cap is None else min(remaining_budget, float(cap))
        alloc_usd = round(alloc_usd, 2)
        if alloc_usd <= 0:
            continue

        allocations.append(
            {
                "ad_variant_id": m["ad_variant_id"],
                "scope": {"scope_id": m["scope_id"]},
                "allocation_usd": alloc_usd,
            }
        )
        selected.append(m)
        remaining_budget = round(remaining_budget - alloc_usd, 2)

    return {
        "case_id": request["case_id"],
        "budget_usd": budget_usd,
        "allocations": allocations,
        "unallocated_budget_usd": round(max(0.0, remaining_budget), 2),
        "selected_candidates": selected,
        "excluded_candidates": excluded,
    }


if __name__ == "__main__":
    def _make_metric(
        ad_id: str,
        scope_id: str,
        primary_val: float | None,
        primary_status: str = "confirmed",
        sec_meets: bool | None = True,
        sec_status: str = "confirmed",
        eligible: bool = True,
        cap: float | None = 100.0,
        rem_cap: int | None = None,
    ) -> dict[str, Any]:
        return {
            "ad_variant_id": ad_id,
            "scope_id": scope_id,
            "eligible": eligible,
            "effective_cap_usd": cap,
            "remaining_capacity": rem_cap,
            "primary": {"name": "obj", "value": primary_val, "status": primary_status},
            "secondary": {"name": "sec", "value": 5.0, "status": sec_status, "meets_limit": sec_meets},
        }

    # 1. cost_per_outcome (lower is better)
    r1 = plan_budget_allocation(
        {"case_id": "t1", "budget_usd": 150, "objective": "cost_per_outcome"},
        [_make_metric("ad_1", "s1", 10.0, cap=80), _make_metric("ad_2", "s2", 5.0, cap=90)],
    )
    assert r1["allocations"][0]["ad_variant_id"] == "ad_2" and r1["allocations"][0]["allocation_usd"] == 90.0
    assert r1["allocations"][1]["ad_variant_id"] == "ad_1" and r1["allocations"][1]["allocation_usd"] == 60.0
    assert r1["unallocated_budget_usd"] == 0.0

    # 2. max_confirmed_outcomes (higher is better)
    r2 = plan_budget_allocation(
        {"case_id": "t2", "budget_usd": 100, "objective": "max_confirmed_outcomes"},
        [_make_metric("ad_1", "s1", 12, cap=60), _make_metric("ad_2", "s2", 20, cap=70)],
    )
    assert r2["allocations"][0]["ad_variant_id"] == "ad_2" and r2["allocations"][0]["allocation_usd"] == 70.0
    assert r2["unallocated_budget_usd"] == 0.0

    # 3. net_value (higher is better)
    r3 = plan_budget_allocation(
        {"case_id": "t3", "budget_usd": 100, "objective": "net_value"},
        [_make_metric("ad_1", "s1", 200.0, cap=50), _make_metric("ad_2", "s2", 450.0, cap=60)],
    )
    assert r3["allocations"][0]["ad_variant_id"] == "ad_2" and r3["allocations"][0]["allocation_usd"] == 60.0

    # 4. Ineligible, pending, unavailable, failed secondary, zero remaining_capacity -> 0 allocations
    r4 = plan_budget_allocation(
        {"case_id": "t4", "budget_usd": 100, "objective": "cost_per_outcome"},
        [
            _make_metric("ad_inelig", "s1", 2.0, eligible=False),
            _make_metric("ad_pend", "s2", 2.0, sec_status="pending", sec_meets=None),
            _make_metric("ad_unavail", "s3", None, primary_status="unavailable"),
            _make_metric("ad_fail", "s4", 2.0, sec_meets=False),
            _make_metric("ad_nocap", "s5", 2.0, rem_cap=0),
        ],
    )
    assert r4["allocations"] == [] and r4["unallocated_budget_usd"] == 100.0
    assert len(r4["excluded_candidates"]) == 5

    # 5. Caps lower than budget -> unallocated budget preserved
    r5 = plan_budget_allocation(
        {"case_id": "t5", "budget_usd": 200, "objective": "cost_per_outcome"},
        [_make_metric("ad_1", "s1", 4.0, cap=55.0)],
    )
    assert r5["allocations"][0]["allocation_usd"] == 55.0 and r5["unallocated_budget_usd"] == 145.0

    print("All 5 planner test suites (8 scenarios) PASSED.")
