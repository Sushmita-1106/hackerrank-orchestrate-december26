"""Data loader for reading marketing requests, campaign briefs, and SQLite evidence."""

import csv
import os
import sqlite3
from typing import Any


class DatasetLoader:
    """Reads CSVs, campaign briefs, and SQLite databases with strict `as_of` filtering."""

    def __init__(self, dataset_dir: str = "dataset") -> None:
        self.dataset_dir = dataset_dir
        self._db_names = [
            "case_scopes",
            "delivery_report",
            "ads",
            "outcome_reports",
            "secondary_reports",
            "ad_limits",
            "ab_tests",
            "video_segment_metrics",
        ]
        self._conns: dict[str, sqlite3.Connection] = {}

    def _get_conn(self, db_name: str) -> sqlite3.Connection:
        """Open (and cache) a read-only SQLite connection that returns dict-like rows."""
        if db_name not in self._conns:
            db_path = os.path.join(self.dataset_dir, f"{db_name}.sqlite")
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            self._conns[db_name] = conn
        return self._conns[db_name]

    def close(self) -> None:
        """Close all open SQLite connections."""
        for conn in self._conns.values():
            conn.close()
        self._conns.clear()

    def load_requests(self, filename: str = "marketing_requests.csv") -> list[dict[str, str]]:
        """Read a marketing requests CSV file into a list of dictionaries."""
        path = os.path.join(self.dataset_dir, filename)
        with open(path, "r", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def load_campaign_brief(self, campaign_id: str) -> str:
        """Read the Markdown brief for a given campaign_id by matching its brand in ads.sqlite."""
        direct_path = os.path.join(self.dataset_dir, "campaign_briefs", f"{campaign_id}.md")
        if os.path.exists(direct_path):
            with open(direct_path, "r", encoding="utf-8") as f:
                return f.read()

        rows = self._query(
            "ads",
            "SELECT DISTINCT brand FROM ads WHERE campaign_id = ? AND ad_source = 'client' LIMIT 1",
            (campaign_id,),
        )
        if not rows:
            rows = self._query(
                "ads",
                "SELECT DISTINCT brand FROM ads WHERE campaign_id = ? LIMIT 1",
                (campaign_id,),
            )
        if rows and rows[0].get("brand"):
            slug = rows[0]["brand"].lower().replace(" ", "-").replace("'", "")
            brief_path = os.path.join(self.dataset_dir, "campaign_briefs", f"{slug}.md")
            if os.path.exists(brief_path):
                with open(brief_path, "r", encoding="utf-8") as f:
                    return f.read()
        return ""

    def _query(self, db_name: str, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        """Execute a SQL query and return rows as plain Python dictionaries."""
        cur = self._get_conn(db_name).execute(sql, params)
        return [dict(row) for row in cur.fetchall()]

    def get_case_evidence(self, request: dict[str, str]) -> dict[str, Any]:
        """Retrieve all raw evidence for a single marketing request up to `as_of`."""
        case_id = request["case_id"]
        campaign_id = request["campaign_id"]
        as_of = request["as_of"]

        brief = self.load_campaign_brief(campaign_id)
        scopes = self._query(
            "case_scopes",
            "SELECT * FROM case_scopes WHERE case_id = ?",
            (case_id,),
        )
        scope_ids = [s["scope_id"] for s in scopes]

        deliveries: list[dict[str, Any]] = []
        ad_limits: list[dict[str, Any]] = []
        if scope_ids:
            placeholders = ",".join("?" for _ in scope_ids)
            deliveries = self._query(
                "delivery_report",
                f"SELECT * FROM delivery_report WHERE scope_id IN ({placeholders}) AND delivery_date <= ?",
                (*scope_ids, as_of),
            )
            ad_limits = self._query(
                "ad_limits",
                f"SELECT * FROM ad_limits WHERE scope_id IN ({placeholders}) AND reported_on <= ? AND (effective_on IS NULL OR effective_on <= ?)",
                (*scope_ids, as_of, as_of),
            )

        delivery_ids = [d["delivery_id"] for d in deliveries]
        ad_ids = list({d["ad_id"] for d in deliveries if d.get("ad_id")})

        if ad_ids:
            ad_ph = ",".join("?" for _ in ad_ids)
            ads = self._query(
                "ads",
                f"SELECT * FROM ads WHERE ad_id IN ({ad_ph}) OR campaign_id = ?",
                (*ad_ids, campaign_id),
            )
        else:
            ads = self._query(
                "ads",
                "SELECT * FROM ads WHERE campaign_id = ?",
                (campaign_id,),
            )

        outcomes: list[dict[str, Any]] = []
        secondary: list[dict[str, Any]] = []
        ab_tests: list[dict[str, Any]] = []
        video_segments: list[dict[str, Any]] = []

        if delivery_ids:
            del_ph = ",".join("?" for _ in delivery_ids)
            outcomes = self._query(
                "outcome_reports",
                f"SELECT * FROM outcome_reports WHERE delivery_id IN ({del_ph}) AND reported_on <= ?",
                (*delivery_ids, as_of),
            )
            secondary = self._query(
                "secondary_reports",
                f"SELECT * FROM secondary_reports WHERE delivery_id IN ({del_ph}) AND reported_on <= ?",
                (*delivery_ids, as_of),
            )
            ab_tests = self._query(
                "ab_tests",
                f"SELECT * FROM ab_tests WHERE delivery_id IN ({del_ph}) AND reported_on <= ?",
                (*delivery_ids, as_of),
            )
            video_segments = self._query(
                "video_segment_metrics",
                f"SELECT * FROM video_segment_metrics WHERE delivery_id IN ({del_ph}) AND reported_on <= ?",
                (*delivery_ids, as_of),
            )

        return {
            "request": request,
            "campaign_brief": brief,
            "scopes": scopes,
            "deliveries": deliveries,
            "ads": ads,
            "outcome_reports": outcomes,
            "secondary_reports": secondary,
            "ad_limits": ad_limits,
            "ab_tests": ab_tests,
            "video_segment_metrics": video_segments,
        }


if __name__ == "__main__":
    loader = DatasetLoader(dataset_dir="dataset")
    try:
        sample_requests = loader.load_requests("sample_marketing_requests.csv")
        first_case = sample_requests[0]
        evidence = loader.get_case_evidence(first_case)
        print(f"Loaded {len(sample_requests)} sample requests.")
        print(f"Testing {first_case['case_id']} (campaign={first_case['campaign_id']}, as_of={first_case['as_of']}):")
        for key in [
            "scopes",
            "deliveries",
            "ads",
            "outcome_reports",
            "secondary_reports",
            "ad_limits",
            "ab_tests",
            "video_segment_metrics",
        ]:
            print(f"  {key}: {len(evidence[key])} rows")
        print(f"  campaign_brief length: {len(evidence['campaign_brief'])} chars")
    finally:
        loader.close()
