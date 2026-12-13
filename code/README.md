# HackerRank Orchestrate — December 2026 Solution

## Setup

```bash
pip install -r code/requirements.txt
```

Set `GEMINI_API_KEY` in `.env` at the repository root (or as an environment variable).

## Reproduce `output.csv`

From the repository root:

```bash
python code/main.py
```

## Run Evaluator

From the repository root:

```bash
python code/evaluation/main.py
```

## Architecture
- `data_loader.py`: Queries all 8 SQLite databases with strict `as_of` cutoffs.
- `metrics.py`: Computes `cost_per_outcome`, `max_confirmed_outcomes`, `net_value`, secondary rates, and spend caps.
- `planner.py`: Deterministic budget allocation respecting eligibility, caps, and secondary limits.
- `creative_tools.py`: Extracts ad copy, `video_segment_metrics` timestamps, and `ab_tests` groupings.
- `agent.py`: Calls `gemini-3.5-flash-lite` with structured JSON output and retries, with deterministic fallback.
- `validator.py`: Validates schema, budget reconciliation, and `evidence_refs_json` `source_id`s.
- `evaluation/main.py`: Evaluates `output.csv` and writes `evaluation/evaluation.md`.

## A/B Comparisons
`creative_tools.py` groups completed A/B comparisons from `ab_tests.sqlite` (filtered by `reported_on <= as_of`) by `comparison_id` and `arm_id`, preserving `changed_element` and `held_fixed`. `agent.py` uses these groupings alongside computed arm metrics to explain what changed, whether the secondary limit was met, or to propose future A/B tests when more evidence is needed.

## Evaluation Process
`evaluation/main.py` checks every row of `output.csv` against `dataset/marketing_requests.csv` and the SQLite evidence:
- Verifies exact 500-row coverage, header order, and zero missing/duplicate `case_id`s.
- Validates JSON array syntax for all `_json` columns.
- Verifies budget reconciliation (`sum(allocations) + unallocated_budget_usd == budget_usd`).
- Verifies `evidence_refs_json` `source_id`s against retrieved records.
A `PASS` verdict means all schema, budget, and evidence-reference checks passed for that `case_id`.

## Model Nondeterminism and Costs
`agent.py` uses `gemini-3.5-flash-lite` for natural-language synthesis (`creative_recommendations_json`, `comparisons_json`, `rationale`). LLM outputs may vary slightly between runs, and API usage is subject to account-specific quotas and pricing. Exact historical token/cost totals are unavailable if not recorded during the run.
