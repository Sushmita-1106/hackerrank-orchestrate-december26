"""Structured creative, video segment, and A/B test evidence extractor."""

import os
from typing import Any


def _ms_to_timestamp(ms: int | None) -> str | None:
    """Convert milliseconds to MM:SS format without inventing values."""
    if ms is None:
        return None
    total_sec = int(ms) // 1000
    minutes, seconds = divmod(total_sec, 60)
    return f"{minutes:02d}:{seconds:02d}"


def extract_ad_details(
    evidence: dict[str, Any],
    dataset_dir: str = "dataset",
) -> list[dict[str, Any]]:
    """Extract structured ad copy, CTA, media_path, and ad_source from evidence['ads']."""
    ads_out: list[dict[str, Any]] = []
    for ad in evidence.get("ads", []):
        media_path = ad.get("media_path") or None
        full_path = os.path.join(dataset_dir, media_path) if media_path else None
        media_exists = bool(full_path and os.path.exists(full_path))

        media_type = None
        if media_path:
            ext = os.path.splitext(media_path)[1].lower()
            if ext in (".mp4", ".mov", ".webm"):
                media_type = "video"
            elif ext in (".jpg", ".jpeg", ".png", ".webp"):
                media_type = "image"

        ads_out.append(
            {
                "ad_variant_id": ad.get("ad_id"),
                "ad_copy": ad.get("ad_copy"),
                "cta": ad.get("cta"),
                "media_path": media_path,
                "media_exists": media_exists,
                "media_type": media_type,
                "ad_source": ad.get("ad_source"),
                "brand": ad.get("brand"),
            }
        )
    return ads_out


def extract_video_segments(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract video segment metrics and formatted timestamps (already filtered by as_of)."""
    del_to_ad = {d["delivery_id"]: d.get("ad_id") for d in evidence.get("deliveries", [])}
    segments_out: list[dict[str, Any]] = []
    for seg in evidence.get("video_segment_metrics", []):
        start_ms = seg.get("segment_start_ms")
        end_ms = seg.get("segment_end_ms")
        start_ts = _ms_to_timestamp(start_ms)
        end_ts = _ms_to_timestamp(end_ms)
        ts_range = f"{start_ts}–{end_ts}" if (start_ts and end_ts) else None

        segments_out.append(
            {
                "segment_report_id": seg.get("segment_report_id"),
                "delivery_id": seg.get("delivery_id"),
                "ad_variant_id": del_to_ad.get(seg.get("delivery_id", "")),
                "segment_start_ms": start_ms,
                "segment_end_ms": end_ms,
                "timestamp_range": ts_range,
                "playbacks_at_start": seg.get("playbacks_at_start"),
                "playbacks_at_end": seg.get("playbacks_at_end"),
                "cta_clicks": seg.get("cta_clicks"),
                "reported_on": seg.get("reported_on"),
            }
        )
    return segments_out


def extract_ab_tests(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """Group completed A/B test rows by comparison_id (already filtered by as_of)."""
    grouped: dict[str, dict[str, Any]] = {}
    for row in evidence.get("ab_tests", []):
        cid = row.get("comparison_id")
        if not cid:
            continue
        if cid not in grouped:
            grouped[cid] = {
                "comparison_id": cid,
                "changed_element": row.get("changed_element"),
                "held_fixed": row.get("held_fixed"),
                "assignment_method": row.get("assignment_method"),
                "reported_on": row.get("reported_on"),
                "arms": [],
            }
        grouped[cid]["arms"].append(
            {
                "arm_id": row.get("arm_id"),
                "delivery_id": row.get("delivery_id"),
            }
        )
    return list(grouped.values())


def build_creative_evidence(
    evidence: dict[str, Any],
    dataset_dir: str = "dataset",
) -> dict[str, Any]:
    """Return structured creative, video segment, and A/B test evidence for agent.py."""
    return {
        "ads": extract_ad_details(evidence, dataset_dir=dataset_dir),
        "video_segments": extract_video_segments(evidence),
        "ab_tests": extract_ab_tests(evidence),
    }


if __name__ == "__main__":
    from data_loader import DatasetLoader

    loader = DatasetLoader(dataset_dir="dataset")
    try:
        samples = {r["case_id"]: r for r in loader.load_requests("sample_marketing_requests.csv")}

        # 1. Video + A/B evidence (case_01)
        ce1 = build_creative_evidence(loader.get_case_evidence(samples["case_01"]))
        assert len(ce1["ads"]) > 0
        assert len(ce1["video_segments"]) > 0 and ce1["video_segments"][0]["timestamp_range"] is not None
        assert len(ce1["ab_tests"]) > 0

        # 2. Image/copy evidence (case_32)
        ce32 = build_creative_evidence(loader.get_case_evidence(samples["case_32"]))
        assert any(a["media_type"] == "image" and a["media_exists"] for a in ce32["ads"])

        # 3. Case without video/A/B evidence (case_02)
        ce2 = build_creative_evidence(loader.get_case_evidence(samples["case_02"]))
        assert ce2["video_segments"] == [] and ce2["ab_tests"] == []

        # 4. Missing media path & empty records
        ce_empty = build_creative_evidence({"ads": [{"ad_id": "x", "media_path": None}], "deliveries": [], "video_segment_metrics": [], "ab_tests": []})
        assert ce_empty["ads"][0]["media_exists"] is False and ce_empty["ads"][0]["media_type"] is None

        print("All 4 creative_tools test suites PASSED.")
    finally:
        loader.close()
