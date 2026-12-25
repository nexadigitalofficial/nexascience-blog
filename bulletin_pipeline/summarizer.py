from __future__ import annotations

import json
import os
from typing import Any

from google import genai
from google.genai import types

from .youtube_collector import VideoCandidate


def _build_client(api_key: str | None = None) -> genai.Client:
    key = api_key or os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY environment variable is not set.")
    return genai.Client(api_key=key)


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned
        if cleaned.endswith("```"):
            cleaned = cleaned.rsplit("```", 1)[0]
    return json.loads(cleaned.strip())


def summarize_video(
    video: VideoCandidate,
    transcript: str,
    model: str = "gemini-2.5-flash",
    max_chars: int = 45000,
    api_key: str | None = None,
) -> dict[str, Any]:
    client = _build_client(api_key)
    clipped = transcript[:max_chars]

    prompt = f"""You are a scientific bulletin editor for NexaScience, specializing in longevity, biotech, and AI-driven aging research.

Analyze the following YouTube video metadata and transcript, and return a strictly valid JSON object with both Turkish ("tr") and English ("en") summaries.

Video Title: {video.title}
Channel: {video.channel}
URL: {video.url}
Upload Date: {video.upload_date or "unknown"}

Transcript:
\"\"\"
{clipped}
\"\"\"

Return ONLY valid JSON matching this exact schema:
{{
  "relevance_score": 1-10 integer,
  "category": "one of: AI & Biotech | Cellular Reprogramming | Clinical Trials | Biomarkers & Clocks | Longevity Policy & Industry | Lifestyle & Protocols | Other",
  "topics": ["3 to 5 concise scientific tags in English"],
  "entities": ["key genes, drugs, scientists, or companies mentioned (max 6)"],
  "tr": {{
    "headline": "Çarpıcı ve bilimsel Türkçe başlık (max 12 kelime)",
    "summary": "2-3 cümlelik net ve bilimsel Türkçe özet.",
    "key_takeaways": ["3-5 maddelik somut çıkarım (Türkçe)"],
    "why_it_matters": "Tek cümlede bunun longevity araştırmaları için neden önemli olduğu (Türkçe)."
  }},
  "en": {{
    "headline": "Compelling scientific English headline (max 12 words)",
    "summary": "Concise 2-3 sentence scientific English summary.",
    "key_takeaways": ["3-5 concrete bullet points (English)"],
    "why_it_matters": "Single sentence explaining why this matters for longevity research (English)."
  }}
}}"""

    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.2,
        ),
    )
    return _extract_json(response.text or "{}")


def generate_bulletin_digest(
    items: list[dict[str, Any]],
    date_label: str,
    model: str = "gemini-2.5-flash",
    api_key: str | None = None,
) -> dict[str, Any]:
    client = _build_client(api_key)

    compact_items = [
        {
            "title": it["title"],
            "channel": it["channel"],
            "category": it.get("category", "Other"),
            "en_summary": it["en"]["summary"],
            "entities": it.get("entities", []),
        }
        for it in items
    ]

    prompt = f"""You are the editor-in-chief of the NexaScience Longevity Bulletin ({date_label}).
Write a cohesive bilingual (Turkish + English) bulletin title and executive overview synthesizing the following summarized YouTube videos.

Videos:
{json.dumps(compact_items, ensure_ascii=False, indent=2)}

Return ONLY valid JSON matching this schema:
{{
  "tr": {{
    "title": "Bülten başlığı (Türkçe, max 10 kelime)",
    "overview": "Bu sayıdaki ana temaları birleştiren 2-3 cümlelik editör özeti (Türkçe).",
    "highlights": ["En dikkat çekici 3 kısa vurgu (Türkçe)"]
  }},
  "en": {{
    "title": "Bulletin issue title (English, max 10 words)",
    "overview": "2-3 sentence editor's overview synthesizing the main themes (English).",
    "highlights": ["Top 3 concise highlights (English)"]
  }}
}}"""

    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.3,
        ),
    )
    return _extract_json(response.text or "{}")
