"""Chronological Story Timeline and AI-assisted context engine.

Builds source-backed development timelines from grouped story articles (reusing
coverage_engine) and optionally enriches them with concise Gemini context.
Never invents timeline events or supporting URLs.
"""

from __future__ import annotations

from datetime import datetime, timezone
from difflib import SequenceMatcher
import hashlib
import json
import logging
import re
from typing import Any

from ai_analyzer import (
    _extract_gemini_error_detail,
    _post_gemini_json_keepalive,
    get_active_gemini_model,
    sanitize_prompt_text,
    strip_html_text,
)
from comparison_engine import (
    _parse_timestamp_utc,
    _significant_tokens,
    normalize_headline_for_dedup,
    strip_publisher_suffix,
)
from coverage_engine import find_related_story_articles, resolve_publisher_metadata
from rss_cache import canonicalize_article_url

logger = logging.getLogger(__name__)

TIMELINE_VERSION = 1
_MAX_TIMELINE_ARTICLES = 18
_MAX_TIMELINE_EVENTS = 12
_MAX_OUTPUT_TOKENS = 2048
_GEMINI_TIMEOUT_SECONDS = 25.0
_MAX_GEMINI_RESPONSE_BYTES = 262_144


def compute_timeline_source_hash(articles: list[dict[str, Any]]) -> str:
    """Deterministic fingerprint of source URLs and timestamps for cache invalidation."""
    parts = sorted(
        f"{canonicalize_article_url(a.get('link')) or (a.get('link') or '')}|{a.get('published') or ''}"
        for a in articles
        if isinstance(a, dict) and a.get("link")
    )
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _same_development(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Return True if two articles likely describe the exact same development/update."""
    dt_a = _parse_timestamp_utc(a.get("published"))
    dt_b = _parse_timestamp_utc(b.get("published"))
    if dt_a is not None and dt_b is not None:
        hours_diff = abs((dt_a - dt_b).total_seconds()) / 3600.0
        if hours_diff > 10.0:
            return False

    norm_a = normalize_headline_for_dedup(a.get("title"))
    norm_b = normalize_headline_for_dedup(b.get("title"))
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    if SequenceMatcher(None, norm_a, norm_b).ratio() >= 0.72:
        return True

    tok_a = set(_significant_tokens(norm_a))
    tok_b = set(_significant_tokens(norm_b))
    if len(tok_a) >= 3 and len(tok_b) >= 3:
        jaccard = len(tok_a & tok_b) / len(tok_a | tok_b)
        if jaccard >= 0.65:
            return True
    return False


def build_story_timeline_events(
    anchor: dict[str, Any],
    pool: list[dict[str, Any]],
    *,
    max_related: int = _MAX_TIMELINE_ARTICLES,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """Group related story articles into ordered chronological developments.

    Returns (events_oldest_first, all_source_articles, source_hash).
    """
    related = find_related_story_articles(
        anchor,
        pool,
        max_related=max_related,
        max_hours_apart=336.0,  # up to 14 days for developing stories
    )

    seen_links: set[str] = set()
    all_articles: list[dict[str, Any]] = []
    for item in [anchor, *related]:
        link = (item.get("link") or "").strip()
        if not link:
            continue
        canon = canonicalize_article_url(link) or link
        if canon in seen_links:
            continue
        seen_links.add(canon)
        meta = resolve_publisher_metadata(item.get("source"), link)
        dt = _parse_timestamp_utc(item.get("published"))
        all_articles.append(
            {
                "title": (item.get("title") or "").strip() or "Untitled article",
                "link": link,
                "source": meta.name,
                "parent_organization": meta.parent_organization,
                "country_code": meta.country_code,
                "published": dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None,
                "content": strip_html_text(item.get("content") or "")[:600],
                "_dt": dt,
            }
        )

    # Sort oldest first; articles missing timestamps placed at the end stably.
    all_articles.sort(
        key=lambda a: (
            a["_dt"] is None,
            a["_dt"].timestamp() if a["_dt"] is not None else 0.0,
            a["link"],
        )
    )

    clusters: list[list[dict[str, Any]]] = []
    for art in all_articles:
        placed = False
        for cluster in clusters:
            if _same_development(cluster[0], art):
                cluster.append(art)
                placed = True
                break
        if not placed:
            clusters.append([art])

    # Cap total timeline entries while preserving earliest and newest developments.
    if len(clusters) > _MAX_TIMELINE_EVENTS:
        clusters = [clusters[0], *clusters[-(_MAX_TIMELINE_EVENTS - 1) :]]

    events: list[dict[str, Any]] = []
    for idx, cluster in enumerate(clusters):
        lead = cluster[0]
        unique_pubs = sorted({a["source"] for a in cluster if a.get("source")})
        unique_parents = sorted({a["parent_organization"].lower() for a in cluster if a.get("parent_organization")})
        lead_dt = lead["_dt"]

        if idx == 0:
            dev_type = "initial"
        elif len(cluster) > 1:
            dev_type = "update"
        else:
            dev_type = "new_development"

        confirmation = "multiple_sources" if len(unique_parents) >= 2 else "single_source"
        lead_snippet = lead["content"]
        if len(lead_snippet) > 240:
            lead_snippet = lead_snippet[:237].rsplit(" ", 1)[0].strip() + "..."

        events.append(
            {
                "event_id": f"evt_{idx + 1}",
                "timestamp": lead_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if lead_dt else None,
                "headline": strip_publisher_suffix(lead["title"]) or lead["title"],
                "summary": lead_snippet or "See supporting reporting for details.",
                "why_it_matters": "",
                "what_changed": "",
                "development_type": dev_type,
                "confirmation_status": confirmation,
                "publishers": unique_pubs,
                "supporting_articles": [
                    {
                        "title": a["title"],
                        "link": a["link"],
                        "source": a["source"],
                        "published": a["published"],
                    }
                    for a in cluster
                ],
                "is_latest": idx == len(clusters) - 1,
            }
        )

    cleaned_sources = [
        {
            "title": a["title"],
            "link": a["link"],
            "source": a["source"],
            "published": a["published"],
            "content": a["content"],
        }
        for a in all_articles
    ]
    return events, cleaned_sources, compute_timeline_source_hash(cleaned_sources)


def _empty_context() -> dict[str, Any]:
    return {
        "what_happened": "",
        "why_it_matters": "",
        "what_happened_previously": "",
        "what_changed_recently": "",
        "what_to_watch_next": "",
        "unresolved_questions": [],
    }


def generate_story_timeline_context(
    events: list[dict[str, Any]],
    api_key: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Enrich verified source-backed timeline events with concise Gemini context."""
    if not events:
        return [], _empty_context()

    lines: list[str] = []
    for idx, evt in enumerate(events):
        ts = evt.get("timestamp") or "Timestamp unavailable"
        pubs = ", ".join(evt.get("publishers") or [])
        snippets = " | ".join(
            sanitize_prompt_text((a.get("title") or "")[:180])
            for a in (evt.get("supporting_articles") or [])[:3]
        )
        lines.append(
            f"<event index=\"{idx}\" date=\"{sanitize_prompt_text(ts[:40])}\" "
            f"status=\"{evt.get('confirmation_status', 'single_source')}\" "
            f"publishers=\"{sanitize_prompt_text(pubs[:120])}\">\n"
            f"Headline: {sanitize_prompt_text((evt.get('headline') or '')[:220])}\n"
            f"Summary: {sanitize_prompt_text((evt.get('summary') or '')[:280])}\n"
            f"Sources: {snippets}\n</event>"
        )

    prompt = (
        "You are a neutral news editor building a factual story timeline and context brief.\n"
        "Use ONLY facts supported by the provided <event> entries below. "
        "Do NOT invent historical events, dates, numbers, URLs, or outside claims.\n"
        "Distinguish confirmed multi-source reporting from single-source or developing claims.\n"
        "Return valid JSON ONLY matching this exact schema:\n"
        "{\n"
        '  "events": [\n'
        '    {"index": 0, "summary": "...", "why_it_matters": "...", "what_changed": "..."}\n'
        "  ],\n"
        '  "context": {\n'
        '    "what_happened": "...",\n'
        '    "why_it_matters": "...",\n'
        '    "what_happened_previously": "...",\n'
        '    "what_changed_recently": "...",\n'
        '    "what_to_watch_next": "...",\n'
        '    "unresolved_questions": ["..."]\n'
        "  }\n"
        "}\n\n"
        "Events (oldest to newest):\n"
        + "\n".join(lines)
    )

    model_name = get_active_gemini_model()
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": _MAX_OUTPUT_TOKENS,
            "responseMimeType": "application/json",
        },
    }

    status_code, body_text = _post_gemini_json_keepalive(
        model_name=model_name,
        api_key=api_key,
        payload=payload,
        timeout=_GEMINI_TIMEOUT_SECONDS,
        max_response_bytes=_MAX_GEMINI_RESPONSE_BYTES,
    )
    if status_code >= 400:
        detail = _extract_gemini_error_detail(body_text)
        raise RuntimeError(f"Gemini API returned HTTP {status_code}: {detail}")

    try:
        envelope = json.loads(body_text)
        raw_text = (
            envelope.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
        )
        raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text.strip(), flags=re.IGNORECASE)
        parsed = json.loads(raw_text)
    except Exception as exc:
        logger.warning("Failed to parse Gemini timeline JSON: %s", exc)
        raise ValueError("Gemini API returned an invalid timeline format.") from exc

    if not isinstance(parsed, dict):
        raise ValueError("Gemini API returned an invalid timeline format.")

    enriched_events = [dict(evt) for evt in events]
    ai_events = parsed.get("events")
    if isinstance(ai_events, list):
        for item in ai_events:
            if not isinstance(item, dict):
                continue
            idx = item.get("index")
            if not isinstance(idx, int) or idx < 0 or idx >= len(enriched_events):
                continue
            # Only attach AI copy to verified events that already carry supporting article links.
            if not enriched_events[idx].get("supporting_articles"):
                continue
            if isinstance(item.get("summary"), str) and item["summary"].strip():
                enriched_events[idx]["summary"] = item["summary"].strip()[:400]
            if isinstance(item.get("why_it_matters"), str):
                enriched_events[idx]["why_it_matters"] = item["why_it_matters"].strip()[:300]
            if isinstance(item.get("what_changed"), str):
                enriched_events[idx]["what_changed"] = item["what_changed"].strip()[:300]

    raw_ctx = parsed.get("context") if isinstance(parsed.get("context"), dict) else {}
    unresolved = raw_ctx.get("unresolved_questions")
    if not isinstance(unresolved, list):
        unresolved = []
    context = {
        "what_happened": str(raw_ctx.get("what_happened") or "").strip()[:500],
        "why_it_matters": str(raw_ctx.get("why_it_matters") or "").strip()[:500],
        "what_happened_previously": str(raw_ctx.get("what_happened_previously") or "").strip()[:500],
        "what_changed_recently": str(raw_ctx.get("what_changed_recently") or "").strip()[:500],
        "what_to_watch_next": str(raw_ctx.get("what_to_watch_next") or "").strip()[:500],
        "unresolved_questions": [
            str(q).strip()[:220] for q in unresolved[:5] if isinstance(q, str) and q.strip()
        ],
    }
    return enriched_events, context
