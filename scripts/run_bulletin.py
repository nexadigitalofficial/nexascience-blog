#!/usr/bin/env python3
"""Automated YouTube Longevity Bulletin generator for NexaScience Blog."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bulletin_pipeline.summarizer import generate_bulletin_digest, summarize_video
from bulletin_pipeline.youtube_collector import discover_videos, fetch_transcript

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("nexascience-bulletin")


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def main() -> int:
    load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="Generate daily NexaScience Longevity Bulletin JSON.")
    parser.add_argument("--config", default=str(ROOT / "bulletin_config.yaml"))
    parser.add_argument("--seed", action="append", help="Extra seed YouTube URL or ID")
    parser.add_argument("--keyword", action="append", help="Override search keywords")
    parser.add_argument("--max-videos", type=int, help="Max videos to summarize")
    parser.add_argument("--include-seen", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    with Path(args.config).open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    out_cfg = cfg["output"]
    gemini_cfg = cfg["gemini"]
    bulletins_path = ROOT / out_cfg["bulletins_json"]
    latest_path = ROOT / out_cfg["latest_json"]
    history_path = ROOT / out_cfg["history_file"]

    seen_ids: set[str] = set() if args.include_seen else set(load_json(history_path, []))
    seed_videos = list(cfg.get("seed_videos") or [])
    if args.seed:
        seed_videos = args.seed + seed_videos
    keywords = list(args.keyword) if args.keyword else list(cfg.get("keywords") or [])
    max_total = args.max_videos or int(cfg.get("max_total_videos_per_run", 8))

    logger.info("Discovering videos (%d seeds, %d keywords, max %d)...", len(seed_videos), len(keywords), max_total)
    candidates = discover_videos(
        seed_videos=seed_videos,
        keywords=keywords,
        seen_ids=seen_ids,
        max_per_keyword=int(cfg.get("max_videos_per_keyword", 5)),
        max_related_per_seed=int(cfg.get("max_related_per_seed", 5)),
        max_total=max_total,
        max_age_days=int(cfg.get("max_video_age_days", 30)),
        min_duration=int(cfg.get("min_duration_seconds", 180)),
        max_duration=int(cfg.get("max_duration_seconds", 7200)),
    )

    if not candidates:
        logger.info("No new videos discovered.")
        return 0

    preferred_langs = list(cfg.get("preferred_transcript_langs") or ["en", "tr"])
    min_relevance = int(cfg.get("min_relevance_score", 6))
    summarized_items: list[dict[str, Any]] = []

    for cand in candidates:
        logger.info("Fetching transcript for [%s] %s", cand.video_id, cand.title)
        tr_result = fetch_transcript(cand.video_id, languages=preferred_langs)
        if not tr_result:
            logger.warning("Skipping %s — no transcript available.", cand.video_id)
            continue

        transcript_text, lang_code = tr_result
        if args.dry_run:
            logger.info("[DRY RUN] %s (%s, %d chars)", cand.title, lang_code, len(transcript_text))
            continue

        try:
            ai_data = summarize_video(
                video=cand,
                transcript=transcript_text,
                model=gemini_cfg.get("model", "gemini-2.5-flash"),
                max_chars=int(gemini_cfg.get("max_transcript_chars", 45000)),
            )
        except Exception as exc:
            logger.error("Gemini summarization failed for %s: %s", cand.video_id, exc)
            continue

        score = int(ai_data.get("relevance_score", 0))
        seen_ids.add(cand.video_id)
        if score < min_relevance:
            logger.info("Filtered out [%s] %s (relevance %d < %d)", cand.video_id, cand.title, score, min_relevance)
            continue

        summarized_items.append({
            "video_id": cand.video_id,
            "url": cand.url,
            "title": cand.title,
            "channel": cand.channel,
            "duration_seconds": cand.duration,
            "upload_date": cand.upload_date,
            "view_count": cand.view_count,
            "thumbnail": cand.thumbnail,
            "source_query": cand.source_query,
            "transcript_language": lang_code,
            "relevance_score": score,
            "category": ai_data.get("category", "Other"),
            "topics": ai_data.get("topics", []),
            "entities": ai_data.get("entities", []),
            "tr": ai_data["tr"],
            "en": ai_data["en"],
        })

    if args.dry_run or not summarized_items:
        return 0

    summarized_items.sort(key=lambda x: x.get("relevance_score", 0), reverse=True)
    now = datetime.now(timezone.utc)
    date_label = now.strftime("%Y-%m-%d")
    digest = generate_bulletin_digest(
        items=summarized_items,
        date_label=date_label,
        model=gemini_cfg.get("model", "gemini-2.5-flash"),
    )

    bulletin = {
        "id": f"bulletin-{now.strftime('%Y%m%d-%H%M%S')}",
        "date": date_label,
        "generated_at": now.isoformat(),
        "video_count": len(summarized_items),
        "digest": digest,
        "items": summarized_items,
    }

    existing: list[dict[str, Any]] = load_json(bulletins_path, [])
    existing.insert(0, bulletin)
    existing = existing[: int(out_cfg.get("max_bulletins_kept", 60))]

    save_json(bulletins_path, existing)
    save_json(latest_path, bulletin)
    save_json(history_path, sorted(seen_ids))
    logger.info("Saved bulletin %s (%d videos)", bulletin["id"], len(summarized_items))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
