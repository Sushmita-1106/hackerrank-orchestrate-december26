"""AI Agent for synthesizing evidence, A/B comparisons, creative recs, and rationale."""

import json
import os
from typing import Any

from dotenv import load_dotenv

load_dotenv()


class UsageTracker:
    """Tracks model calls, token counts, and estimated USD costs."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fallbacks: list[dict[str, str]] = []

    def record(
        self,
        model: str,
        provider: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float | None = None,
        call_type: str = "text",
    ) -> None:
        self.calls.append(
            {
                "model": model,
                "provider": provider,
                "call_type": call_type,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
                "cost_usd": cost_usd,
            }
        )

    def record_fallback(self, case_id: str, reason: str) -> None:
        self.fallbacks.append({"case_id": case_id, "reason": reason})

    def summary(self) -> dict[str, Any]:
        by_type: dict[str, dict[str, Any]] = {}
        for ctype in ("text", "image", "video"):
            subset = [c for c in self.calls if c.get("call_type") == ctype]
            t_in = sum(c["input_tokens"] for c in subset)
            t_out = sum(c["output_tokens"] for c in subset)
            costs = [c["cost_usd"] for c in subset if c["cost_usd"] is not None]
            by_type[ctype] = {
                "num_calls": len(subset),
                "input_tokens": t_in,
                "output_tokens": t_out,
                "total_tokens": t_in + t_out,
                "estimated_cost_usd": round(sum(costs), 6) if costs else "unavailable (pricing not verified)",
            }
        total_in = sum(c["input_tokens"] for c in self.calls)
        total_out = sum(c["output_tokens"] for c in self.calls)
        costs = [c["cost_usd"] for c in self.calls if c["cost_usd"] is not None]
        total_cost = round(sum(costs), 6) if costs else None
        return {
            "num_calls": len(self.calls),
            "input_tokens": total_in,
            "output_tokens": total_out,
            "total_tokens": total_in + total_out,
            "estimated_cost_usd": total_cost if total_cost is not None else "unavailable (pricing not verified)",
            "by_type": by_type,
            "fallback_count": len(self.fallbacks),
            "fallbacks": self.fallbacks,
        }


def _build_decision_metrics(metrics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Format Part 2 metrics into the exact decision_metrics_json schema."""
    out: list[dict[str, Any]] = []
    for m in metrics:
        out.append(
            {
                "ad_variant_id": m["ad_variant_id"],
                "scope": {"scope_id": m["scope_id"]},
                "spend_usd": m["spend_usd"],
                "qualifying_outcomes": m["qualifying_outcomes"],
                "primary": m["primary"],
                "secondary": m["secondary"],
            }
        )
    return out


def _build_evidence_refs(
    evidence: dict[str, Any],
    plan: dict[str, Any],
) -> list[dict[str, str]]:
    """Build grounded evidence_refs_json from retrieved records."""
    req = evidence["request"]
    refs: list[dict[str, str]] = [
        {
            "source_id": req["case_id"],
            "detail": f"Objective {req['objective']}, budget ${req['budget_usd']}, cutoff {req['as_of']}.",
        }
    ]
    for s in evidence.get("scopes", []):
        refs.append(
            {
                "source_id": s["scope_id"],
                "detail": f"Eligible={bool(s.get('eligible'))}, max_spend_usd={s.get('max_spend_usd')}.",
            }
        )
    for o in evidence.get("outcome_reports", []):
        if o.get("event") == req["success_event"]:
            refs.append(
                {
                    "source_id": o["report_id"],
                    "detail": f"Delivery {o['delivery_id']} outcome count={o.get('count')} (settles {o.get('settles_on')}).",
                }
            )
    for sr in evidence.get("secondary_reports", []):
        if sr.get("metric") == req["secondary_metric"]:
            refs.append(
                {
                    "source_id": sr["report_id"],
                    "detail": f"Delivery {sr['delivery_id']} {sr['metric']}: {sr.get('numerator')}/{sr.get('denominator')} (settles {sr.get('settles_on')}).",
                }
            )
    return refs


def _deterministic_fallback(
    evidence: dict[str, Any],
    metrics: list[dict[str, Any]],
    plan: dict[str, Any],
    creative_ev: dict[str, Any],
) -> dict[str, Any]:
    """Produce a valid, grounded response when no LLM API key/SDK is configured."""
    req = evidence["request"]
    allocs = plan["allocations"]
    unalloc = plan["unallocated_budget_usd"]

    if allocs:
        parts = [f"{a['ad_variant_id']} in {a['scope']['scope_id']} (${a['allocation_usd']})" for a in allocs]
        rationale = f"Allocated budget to {', '.join(parts)} based on confirmed {req['objective']} and {req['secondary_metric']} limits. Unallocated: ${unalloc}."
    else:
        rationale = f"No eligible placements met all constraints by {req['as_of']}; ${unalloc} left unallocated."

    return {
        "creative_recommendations_json": [],
        "comparisons_json": [],
        "rationale": rationale,
    }


def _validate_llm_payload(data: Any) -> tuple[bool, str]:
    """Validate that LLM JSON output has the exact required types."""
    if not isinstance(data, dict):
        return False, "response is not a JSON object"
    for key in ("creative_recommendations_json", "comparisons_json"):
        val = data.get(key)
        if not isinstance(val, list) or not all(isinstance(x, dict) for x in val):
            return False, f"{key} must be a list of JSON objects (not strings)"
    if not isinstance(data.get("rationale"), str) or not data["rationale"].strip():
        return False, "rationale must be a non-empty string"
    return True, "ok"


def _call_llm(
    bundle: dict[str, Any],
    tracker: UsageTracker,
    model: str = "gemini-3.5-flash-lite",
) -> tuple[dict[str, Any] | None, str]:
    """Call Gemini with schema validation and up to 2 retries for transient/schema errors."""
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        return None, "missing_api_key"

    try:
        from google import genai  # type: ignore
    except ImportError:
        return None, "google_genai_not_installed"

    client = genai.Client(api_key=api_key)
    prompt = (
        "You are a marketing analytics agent. Using ONLY the JSON evidence bundle below, "
        "return a JSON object with exactly these 3 keys:\n"
        '1. "creative_recommendations_json": a JSON array of OBJECTS (never strings; use [] if none).\n'
        '2. "comparisons_json": a JSON array of OBJECTS (never strings; use [] if none).\n'
        '3. "rationale": a concise non-empty string.\n'
        "Do NOT invent numbers, IDs, or timestamps.\n\n"
        f"{json.dumps(bundle, ensure_ascii=False)}"
    )

    last_err = "unknown_error"
    for attempt in range(3):
        try:
            resp = client.models.generate_content(
                model=model,
                contents=prompt,
                config={"response_mime_type": "application/json"},
            )
            usage = getattr(resp, "usage_metadata", None)
            in_tok = getattr(usage, "prompt_token_count", 0) or 0
            out_tok = getattr(usage, "candidates_token_count", 0) or 0
            tracker.record(model=model, provider="google", input_tokens=in_tok, output_tokens=out_tok, cost_usd=None, call_type="text")

            parsed = json.loads(resp.text)
            ok, reason = _validate_llm_payload(parsed)
            if ok:
                return parsed, "ok"
            last_err = f"schema_violation_attempt_{attempt+1}: {reason}"
        except Exception as exc:
            msg = str(exc)
            last_err = f"api_error_attempt_{attempt+1}: {msg[:120]}"
            if any(code in msg for code in ("400", "401", "403", "404", "API_KEY_INVALID")):
                break  # Do not retry permanent errors
    return None, last_err


def run_agent_case(
    evidence: dict[str, Any],
    metrics: list[dict[str, Any]],
    plan: dict[str, Any],
    creative_ev: dict[str, Any],
    tracker: UsageTracker | None = None,
) -> dict[str, Any]:
    """Generate the complete structured output row for one marketing request."""
    tracker = tracker or UsageTracker()
    req = evidence["request"]

    bundle = {
        "request": req,
        "campaign_brief": evidence.get("campaign_brief", ""),
        "metrics": metrics,
        "plan": {
            "allocations": plan["allocations"],
            "unallocated_budget_usd": plan["unallocated_budget_usd"],
        },
        "creative_evidence": creative_ev,
    }

    llm_out, llm_status = _call_llm(bundle, tracker)
    if llm_out is None:
        tracker.record_fallback(req["case_id"], llm_status)
        llm_out = _deterministic_fallback(evidence, metrics, plan, creative_ev)

    return {
        "case_id": req["case_id"],
        "allocations_json": plan["allocations"],
        "unallocated_budget_usd": plan["unallocated_budget_usd"],
        "decision_metrics_json": _build_decision_metrics(metrics),
        "creative_recommendations_json": llm_out.get("creative_recommendations_json", []),
        "comparisons_json": llm_out.get("comparisons_json", []),
        "evidence_refs_json": _build_evidence_refs(evidence, plan),
        "rationale": llm_out.get("rationale", ""),
    }


if __name__ == "__main__":
    from data_loader import DatasetLoader
    from metrics import compute_case_metrics
    from planner import plan_budget_allocation
    from creative_tools import build_creative_evidence

    loader = DatasetLoader(dataset_dir="dataset")
    tracker = UsageTracker()
    try:
        samples = {r["case_id"]: r for r in loader.load_requests("sample_marketing_requests.csv")}
        for cid in ("case_01", "case_02"):
            ev = loader.get_case_evidence(samples[cid])
            mets = compute_case_metrics(ev)
            plan = plan_budget_allocation(samples[cid], mets)
            ce = build_creative_evidence(ev)
            row = run_agent_case(ev, mets, plan, ce, tracker=tracker)
            assert row["case_id"] == cid
            assert isinstance(row["allocations_json"], list)
            assert isinstance(row["decision_metrics_json"], list)
            assert isinstance(row["evidence_refs_json"], list)
            assert isinstance(row["rationale"], str) and len(row["rationale"]) > 0
            print(f"{cid}: allocs={len(row['allocations_json'])}, unalloc=${row['unallocated_budget_usd']}, refs={len(row['evidence_refs_json'])}")
        print("Usage summary:", tracker.summary())
        print("agent.py tests PASSED.")
    finally:
        loader.close()
