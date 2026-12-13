"""Evaluator for checking output.csv against marketing_requests.csv and SQLite evidence."""

import csv
import json
import os
import sys
from typing import Any

# Allow importing sibling modules from code/
CODE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CODE_DIR not in sys.path:
    sys.path.insert(0, CODE_DIR)

from data_loader import DatasetLoader
from validator import JSON_ARRAY_FIELDS, REQUIRED_COLUMNS, validate_case_output


def evaluate_output(
    requests_file: str = "marketing_requests.csv",
    output_csv: str = "output.csv",
    report_path: str = os.path.join("code", "evaluation", "evaluation.md"),
) -> dict[str, Any]:
    """Evaluate output.csv and write one verdict per scored case_id to evaluation.md."""
    loader = DatasetLoader(dataset_dir="dataset")
    try:
        requests = loader.load_requests(requests_file)
        req_by_id = {r["case_id"]: r for r in requests}

        with open(output_csv, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            out_cols = reader.fieldnames or []
            out_rows = list(reader)

        out_by_id: dict[str, dict[str, str]] = {}
        duplicate_ids: list[str] = []
        for r in out_rows:
            cid = r.get("case_id", "")
            if cid in out_by_id:
                duplicate_ids.append(cid)
            out_by_id[cid] = r

        missing_ids = [cid for cid in req_by_id if cid not in out_by_id]
        verdicts: list[tuple[str, str, str]] = []
        passed = 0
        failed = 0
        creative_non_empty = 0
        comp_non_empty = 0

        for cid, req in req_by_id.items():
            raw = out_by_id.get(cid)
            if raw is None:
                failed += 1
                verdicts.append((cid, "FAIL", "Missing row in output.csv"))
                continue

            parsed_row: dict[str, Any] = dict(raw)
            parse_errs: list[str] = []
            for field in JSON_ARRAY_FIELDS:
                try:
                    parsed_row[field] = json.loads(raw.get(field, ""))
                except Exception as exc:
                    parse_errs.append(f"Invalid JSON in {field}: {exc}")
                    parsed_row[field] = None

            ev = loader.get_case_evidence(req)
            errs = parse_errs + validate_case_output(parsed_row, req, ev)

            if isinstance(parsed_row.get("creative_recommendations_json"), list) and parsed_row["creative_recommendations_json"]:
                creative_non_empty += 1
            if isinstance(parsed_row.get("comparisons_json"), list) and parsed_row["comparisons_json"]:
                comp_non_empty += 1

            if errs:
                failed += 1
                verdicts.append((cid, "FAIL", "; ".join(errs)))
            else:
                passed += 1
                verdicts.append((cid, "PASS", "Schema, budget reconciliation, and evidence refs verified."))

        os.makedirs(os.path.dirname(report_path), exist_ok=True)
        lines = [
            "# Evaluation Report",
            "",
            f"- **Input requests:** {len(requests)}",
            f"- **Output rows:** {len(out_rows)}",
            f"- **Header matches contract:** {out_cols == REQUIRED_COLUMNS}",
            f"- **Missing case IDs:** {len(missing_ids)}",
            f"- **Duplicate case IDs:** {len(duplicate_ids)}",
            f"- **Passed cases:** {passed}",
            f"- **Failed cases:** {failed}",
            f"- **Cases with non-empty creative_recommendations_json:** {creative_non_empty}",
            f"- **Cases with non-empty comparisons_json:** {comp_non_empty}",
            "",
            "## Per-Case Verdicts",
            "",
            "| case_id | verdict | reason |",
            "| --- | --- | --- |",
        ]
        for cid, v, reason in verdicts:
            lines.append(f"| {cid} | {v} | {reason} |")

        with open(report_path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")

        return {
            "total": len(requests),
            "output_rows": len(out_rows),
            "passed": passed,
            "failed": failed,
            "creative_non_empty": creative_non_empty,
            "comp_non_empty": comp_non_empty,
        }
    finally:
        loader.close()


if __name__ == "__main__":
    summary = evaluate_output()
    print("Evaluation complete:", summary)
