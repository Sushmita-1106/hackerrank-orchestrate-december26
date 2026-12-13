"""Main entry point to run the marketing decision agent and generate output.csv."""

import argparse
import csv
import json
import os
from typing import Any

from agent import UsageTracker, run_agent_case
from creative_tools import build_creative_evidence
from data_loader import DatasetLoader
from metrics import compute_case_metrics
from planner import plan_budget_allocation
from validator import JSON_ARRAY_FIELDS, REQUIRED_COLUMNS, validate_case_output


def _serialize_row(row: dict[str, Any]) -> dict[str, Any]:
    """Serialize JSON array fields into compact single-line JSON strings."""
    out = dict(row)
    for field in JSON_ARRAY_FIELDS:
        out[field] = json.dumps(out[field], ensure_ascii=False, separators=(",", ":"))
    return out


def _write_usage_report(tracker: UsageTracker, num_requests: int, path: str) -> None:
    """Write token usage and cost report to evaluation/usage_report.md."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    s = tracker.summary()
    avg_tok = round(s["total_tokens"] / num_requests, 2) if num_requests else 0.0
    if isinstance(s["estimated_cost_usd"], (int, float)) and num_requests:
        avg_cost = f"${round(s['estimated_cost_usd'] / num_requests, 6)}"
        tot_cost = f"${s['estimated_cost_usd']}"
    else:
        avg_cost = str(s["estimated_cost_usd"])
        tot_cost = str(s["estimated_cost_usd"])
    lines = [
        "# Token Usage and Cost Report",
        "",
        f"- **Requests processed:** {num_requests}",
        f"- **Model calls:** {s['num_calls']}",
        f"- **Input tokens:** {s['input_tokens']}",
        f"- **Output tokens:** {s['output_tokens']}",
        f"- **Total tokens:** {s['total_tokens']}",
        f"- **Average tokens per request:** {avg_tok}",
        f"- **Estimated total cost (USD):** {tot_cost}",
        f"- **Estimated cost per request (USD):** {avg_cost}",
        f"- **Fallback cases:** {s.get('fallback_count', 0)}",
        "",
    ]
    if s["num_calls"] == 0:
        lines.append("> Note: No LLM API key/SDK was configured; deterministic fallback was used.")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def run_pipeline(
    requests_file: str = "marketing_requests.csv",
    output_path: str = "output.csv",
    limit: int | None = None,
) -> tuple[int, list[tuple[str, list[str]]]]:
    """Run the full pipeline and write output.csv. Returns (row_count, validation_errors)."""
    loader = DatasetLoader(dataset_dir="dataset")
    tracker = UsageTracker()
    all_errors: list[tuple[str, list[str]]] = []
    serialized_rows: list[dict[str, Any]] = []

    try:
        requests = loader.load_requests(requests_file)
        if limit is not None:
            requests = requests[:limit]

        for req in requests:
            cid = req["case_id"]
            try:
                ev = loader.get_case_evidence(req)
                mets = compute_case_metrics(ev)
                plan = plan_budget_allocation(req, mets)
                ce = build_creative_evidence(ev, dataset_dir="dataset")
                row = run_agent_case(ev, mets, plan, ce, tracker=tracker)
                errs = validate_case_output(row, req, ev)
                if errs:
                    all_errors.append((cid, errs))
                serialized_rows.append(_serialize_row(row))
            except Exception as exc:
                all_errors.append((cid, [f"Unhandled error: {exc}"]))
                serialized_rows.append(
                    _serialize_row(
                        {
                            "case_id": cid,
                            "allocations_json": [],
                            "unallocated_budget_usd": float(req.get("budget_usd", 0.0)),
                            "decision_metrics_json": [],
                            "creative_recommendations_json": [],
                            "comparisons_json": [],
                            "evidence_refs_json": [],
                            "rationale": f"Error processing request: {exc}",
                        }
                    )
                )

        with open(output_path, "w", encoding="utf-8", newline="\n") as f:
            writer = csv.DictWriter(f, fieldnames=REQUIRED_COLUMNS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(serialized_rows)

        _write_usage_report(tracker, len(serialized_rows), os.path.join("code", "evaluation", "usage_report.md"))
        return len(serialized_rows), all_errors
    finally:
        loader.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run marketing decision agent.")
    parser.add_argument("--requests", default="marketing_requests.csv")
    parser.add_argument("--output", default="output.csv")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    count, errors = run_pipeline(requests_file=args.requests, output_path=args.output, limit=args.limit)
    print(f"Processed {count} requests -> {args.output}")
    print(f"Validation errors: {len(errors)}")
    for cid, errs in errors[:10]:
        print(f"  {cid}: {errs}")
