"""Structured creative, video segment, and A/B test evidence extractor."""

import hashlib
import json
import os
from typing import Any

from dotenv import load_dotenv

load_dotenv()

MEDIA_PROMPT_VERSION = "v1"
MEDIA_CACHE_PATH = os.path.join("code", "media_cache.json")
MEDIA_PROMPT = (
    "Inspect this ad creative and provide a concise, factual visual summary covering: "
    "product placement, scene/opening, visible text, colours, layout, and CTA if visible. "
    "Do not invent details not visible."
)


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


def _load_media_cache(cache_path: str = MEDIA_CACHE_PATH) -> dict[str, str]:
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def _save_media_cache(cache: dict[str, str], cache_path: str = MEDIA_CACHE_PATH) -> None:
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)


def inspect_media_file(
    media_path: str | None,
    dataset_dir: str = "dataset",
    cache_path: str = MEDIA_CACHE_PATH,
    model: str = "gemini-3.5-flash-lite",
    tracker: Any = None,
) -> tuple[str | None, str]:
    """Inspect a local JPG or MP4 file using Gemini with persistent SHA256+model+prompt caching."""
    if not media_path:
        return None, "missing"
    full_path = os.path.join(dataset_dir, media_path)
    if not os.path.exists(full_path):
        return None, "missing"

    ext = os.path.splitext(media_path)[1].lower()
    mime_map = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".mp4": "video/mp4"}
    mime_type = mime_map.get(ext)
    if not mime_type:
        return None, "unsupported"

    with open(full_path, "rb") as f:
        data = f.read()

    file_hash = hashlib.sha256(data).hexdigest()
    cache_key = f"{file_hash}:{model}:{MEDIA_PROMPT_VERSION}"
    cache = _load_media_cache(cache_path)
    if cache_key in cache:
        return cache[cache_key], "cached"

    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        return None, "skipped_no_key"

    try:
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore

        client = genai.Client(api_key=api_key)
        resp = client.models.generate_content(
            model=model,
            contents=[types.Part.from_bytes(data=data, mime_type=mime_type), MEDIA_PROMPT],
        )
        summary = (resp.text or "").strip()
        if tracker is not None:
            u = getattr(resp, "usage_metadata", None)
            ctype = "image" if mime_type.startswith("image/") else "video"
            tracker.record(
                model=model,
                provider="google",
                input_tokens=getattr(u, "prompt_token_count", 0) or 0,
                output_tokens=getattr(u, "candidates_token_count", 0) or 0,
                cost_usd=None,
                call_type=ctype,
            )
        if summary:
            cache[cache_key] = summary
            _save_media_cache(cache, cache_path)
            return summary, "inspected"
        return None, "failed"
    except Exception:
        return None, "failed"


def should_inspect_media(evidence: dict[str, Any], metrics: list[dict[str, Any]] | None = None) -> bool:
    """Decide whether visual media inspection can influence this request's decision."""
    if evidence.get("video_segment_metrics") or evidence.get("ab_tests"):
        return True
    if metrics:
        eligible_ads = {m["ad_variant_id"] for m in metrics if m.get("eligible")}
        if len(eligible_ads) >= 2:
            return True
    q = (evidence.get("request", {}).get("question") or "").lower()
    creative_cues = ("creative", "video", "image", "opening", "timestamp", "copy", "cta", "visual", "test", "ad")
    return any(cue in q for cue in creative_cues)


def build_creative_evidence(
    evidence: dict[str, Any],
    dataset_dir: str = "dataset",
    metrics: list[dict[str, Any]] | None = None,
    inspect_media: bool = True,
    tracker: Any = None,
    cache_path: str = MEDIA_CACHE_PATH,
) -> dict[str, Any]:
    """Return structured creative, video segment, A/B test, and visual evidence for agent.py."""
    ads = extract_ad_details(evidence, dataset_dir=dataset_dir)
    do_inspect = inspect_media and should_inspect_media(evidence, metrics=metrics)
    for ad in ads:
        if do_inspect and ad.get("media_exists"):
            summary, status = inspect_media_file(
                ad["media_path"], dataset_dir=dataset_dir, cache_path=cache_path, tracker=tracker
            )
            ad["visual_summary"] = summary
            ad["visual_status"] = status
        else:
            ad["visual_summary"] = None
            ad["visual_status"] = "not_needed" if ad.get("media_exists") else "missing"

    return {
        "ads": ads,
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
