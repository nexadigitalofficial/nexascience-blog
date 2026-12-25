from __future__ import annotations

import logging
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yt_dlp

logger = logging.getLogger(__name__)

YOUTUBE_ID_RE = re.compile(
    r"(?:v=|youtu\.be/|embed/|shorts/|live/|\/v\/)([A-Za-z0-9_-]{11})"
)


@dataclass
class VideoCandidate:
    video_id: str
    url: str
    title: str
    channel: str
    duration: int | None
    upload_date: str | None
    view_count: int | None
    thumbnail: str
    source_query: str
    description: str = ""
    tags: list[str] = field(default_factory=list)


def extract_video_id(url_or_id: str) -> str | None:
    value = url_or_id.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", value):
        return value
    match = YOUTUBE_ID_RE.search(value)
    return match.group(1) if match else None


def _parse_upload_date(raw: str | None) -> str | None:
    if not raw or len(raw) != 8 or not raw.isdigit():
        return None
    return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"


def _is_recent_enough(upload_date_iso: str | None, max_age_days: int) -> bool:
    if not upload_date_iso or max_age_days <= 0:
        return True
    try:
        dt = datetime.strptime(upload_date_iso, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
        return dt >= cutoff
    except ValueError:
        return True


def _entry_to_candidate(entry: dict[str, Any], source_query: str) -> VideoCandidate | None:
    video_id = entry.get("id")
    if not video_id or len(video_id) != 11:
        return None
    title = (entry.get("title") or "").strip()
    if not title:
        return None
    channel = (entry.get("channel") or entry.get("uploader") or "Unknown Channel").strip()
    thumbnail = entry.get("thumbnail") or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    return VideoCandidate(
        video_id=video_id,
        url=f"https://www.youtube.com/watch?v={video_id}",
        title=title,
        channel=channel,
        duration=entry.get("duration"),
        upload_date=_parse_upload_date(entry.get("upload_date")),
        view_count=entry.get("view_count"),
        thumbnail=thumbnail,
        source_query=source_query,
        description=(entry.get("description") or "")[:1000],
        tags=list(entry.get("tags") or [])[:10],
    )


def fetch_video_metadata(url_or_id: str) -> VideoCandidate | None:
    vid = extract_video_id(url_or_id)
    if not vid:
        return None
    url = f"https://www.youtube.com/watch?v={vid}"
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": False,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if info:
                return _entry_to_candidate(info, source_query="seed_video")
    except Exception as exc:
        logger.warning("Failed to fetch metadata for %s: %s", vid, exc)
    return None


def search_youtube(query: str, max_results: int = 5) -> list[VideoCandidate]:
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": True,
        "playlistend": max_results,
    }
    candidates: list[VideoCandidate] = []
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            result = ydl.extract_info(f"ytsearch{max_results}:{query}", download=False)
            for entry in (result or {}).get("entries") or []:
                if not entry:
                    continue
                cand = _entry_to_candidate(entry, source_query=query)
                if cand:
                    candidates.append(cand)
    except Exception as exc:
        logger.warning("YouTube search failed for '%s': %s", query, exc)
    return candidates


def discover_videos(
    seed_videos: list[str],
    keywords: list[str],
    seen_ids: set[str],
    max_per_keyword: int = 5,
    max_related_per_seed: int = 5,
    max_total: int = 8,
    max_age_days: int = 30,
    min_duration: int = 180,
    max_duration: int = 7200,
) -> list[VideoCandidate]:
    discovered: dict[str, VideoCandidate] = {}

    def consider(cand: VideoCandidate, allow_old: bool = False) -> None:
        if cand.video_id in seen_ids or cand.video_id in discovered:
            return
        if cand.duration is not None:
            if cand.duration < min_duration or cand.duration > max_duration:
                return
        if not allow_old and not _is_recent_enough(cand.upload_date, max_age_days):
            return
        discovered[cand.video_id] = cand

    for seed_url in seed_videos:
        seed_meta = fetch_video_metadata(seed_url)
        if not seed_meta:
            continue
        consider(seed_meta, allow_old=True)

        related_terms = [f"{seed_meta.title} longevity aging science"]
        if seed_meta.tags:
            related_terms.append(" ".join(seed_meta.tags[:3]) + " longevity research")

        for term in related_terms:
            if len(discovered) >= max_total:
                break
            for item in search_youtube(term, max_results=max_related_per_seed):
                item.source_query = f"related:{seed_meta.video_id}"
                consider(item, allow_old=True)

    for kw in keywords:
        if len(discovered) >= max_total:
            break
        for item in search_youtube(kw, max_results=max_per_keyword):
            consider(item, allow_old=True)

    selected = list(discovered.values())[:max_total]
    enriched: list[VideoCandidate] = []
    for cand in selected:
        if not cand.upload_date or not cand.description:
            full = fetch_video_metadata(cand.video_id)
            if full:
                full.source_query = cand.source_query
                enriched.append(full)
                continue
        enriched.append(cand)
    return enriched


def _format_transcript_segments(segments: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    last_marker = -60
    for seg in segments:
        start = float(seg.get("start", 0.0))
        text = re.sub(r"\s+", " ", str(seg.get("text", "")).strip())
        if not text:
            continue
        if start - last_marker >= 45:
            mins, secs = divmod(int(start), 60)
            lines.append(f"[{mins:02d}:{secs:02d}] {text}")
            last_marker = int(start)
        else:
            lines.append(text)
    return " ".join(lines)


def _fetch_transcript_via_api(video_id: str, languages: list[str]) -> tuple[str, str] | None:
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError:
        return None

    try:
        api = YouTubeTranscriptApi()
        if callable(getattr(api, "fetch", None)):
            fetched = api.fetch(video_id, languages=languages)
            lang = getattr(fetched, "language_code", languages[0])
            raw = [{"text": s.text, "start": s.start} for s in fetched]
            if raw:
                return _format_transcript_segments(raw), lang
    except Exception as exc:
        logger.debug("youtube-transcript-api v1 fetch failed for %s: %s", video_id, exc)

    try:
        raw = YouTubeTranscriptApi.get_transcript(video_id, languages=languages)  # type: ignore[attr-defined]
        if raw:
            return _format_transcript_segments(raw), languages[0]
    except Exception as exc:
        logger.debug("youtube-transcript-api v0 fetch failed for %s: %s", video_id, exc)

    return None


def _clean_vtt(vtt_text: str) -> str:
    lines: list[str] = []
    prev = ""
    for line in vtt_text.splitlines():
        stripped = line.strip()
        if (
            not stripped
            or stripped.startswith("WEBVTT")
            or stripped.startswith("Kind:")
            or stripped.startswith("Language:")
            or "-->" in stripped
            or re.fullmatch(r"\d+", stripped)
        ):
            continue
        cleaned = re.sub(r"<[^>]+>", "", stripped).strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if cleaned and cleaned != prev:
            lines.append(cleaned)
            prev = cleaned
    return " ".join(lines)


def _fetch_transcript_via_ytdlp(video_id: str, languages: list[str]) -> tuple[str, str] | None:
    url = f"https://www.youtube.com/watch?v={video_id}"
    with tempfile.TemporaryDirectory() as tmpdir:
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": languages,
            "subtitlesformat": "vtt",
            "outtmpl": str(Path(tmpdir) / "%(id)s.%(ext)s"),
        }
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([url])
        except Exception as exc:
            logger.debug("yt-dlp subtitle fallback failed for %s: %s", video_id, exc)
            return None

        for vtt_file in sorted(Path(tmpdir).glob("*.vtt")):
            text = _clean_vtt(vtt_file.read_text(encoding="utf-8", errors="ignore"))
            if len(text) > 100:
                parts = vtt_file.stem.split(".")
                lang = parts[-1] if len(parts) > 1 else languages[0]
                return text, lang
    return None


def fetch_transcript(video_id: str, languages: list[str] | None = None) -> tuple[str, str] | None:
    langs = languages or ["en", "tr"]
    result = _fetch_transcript_via_api(video_id, langs)
    if result:
        return result
    return _fetch_transcript_via_ytdlp(video_id, langs)
