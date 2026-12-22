"""Lightweight story grouping and coverage diversity calculation.

Groups articles covering the same underlying event using headline similarity,
extracted named entities, keywords, description overlap, and timestamp proximity.
No Gemini API calls are made during grouping.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
import re
import threading
import time
from typing import Any
from urllib.parse import urlparse

from ai_analyzer import strip_html_text
from comparison_engine import (
    _parse_timestamp_utc,
    _significant_tokens,
    extract_event_entities_and_terms,
    normalize_headline_for_dedup,
    strip_publisher_suffix,
)
from rss_cache import canonicalize_article_url

_COUNTRY_LABELS: dict[str, str] = {
    "IN": "India",
    "UK": "United Kingdom",
    "US": "United States",
    "CA": "Canada",
    "DE": "Germany",
    "FR": "France",
    "INTL": "International",
}

_OPINION_PREFIX_RE = re.compile(
    r"^(?:opinion|editorial|commentary|column|op-?ed|viewpoint|letters?)\s*[:|-]\s*",
    re.IGNORECASE,
)

# High-frequency entities, locations, titles, and generic verbs that commonly appear
# across completely unrelated daily stories and must NOT by themselves trigger grouping.
_GENERIC_NEWS_TERMS = frozenset({
    "india", "indian", "delhi", "mumbai", "bengaluru", "chennai", "kolkata", "hyderabad",
    "usa", "america", "american", "china", "chinese", "russia", "russian", "ukraine",
    "israel", "iran", "pakistan", "britain", "british", "london", "europe", "european",
    "world", "global", "national", "international", "state", "states", "city", "public",
    "modi", "trump", "biden", "putin", "xi", "starmer", "rahul", "gandhi", "bjp", "congress",
    "government", "govt", "minister", "ministers", "prime", "president", "leader", "leaders",
    "court", "supreme", "police", "army", "military", "official", "officials", "people",
    "news", "live", "update", "updates", "breaking", "watch", "video", "today", "yesterday",
    "tomorrow", "week", "month", "year", "years", "day", "days", "report", "reports",
    "said", "says", "say", "told", "calls", "amid", "over", "after", "before", "into",
    "market", "markets", "stock", "stocks", "share", "shares", "bank", "banks", "economy",
    "price", "prices", "rate", "rates", "rise", "rises", "fall", "falls", "drop", "drops",
    "high", "low", "big", "top", "major", "new", "old", "former", "first", "second", "third",
    "deal", "talks", "plan", "plans", "bill", "law", "case", "hit", "hits", "set", "gets",
    "win", "wins", "loss", "lost", "team", "match", "game", "series", "cricket", "football",
    "ipl", "cup", "fears", "ahead", "back", "next", "more", "most", "out", "down", "house",
    "white", "apple", "google", "meta", "microsoft", "openai", "amazon", "tesla", "india's",
    "trump's", "modi's", "china's", "russia's", "us's", "uk's",
})

# Factual parent-organization and country-of-origin registry for configured publishers.
# Political leanings are intentionally omitted because we do not invent bias ratings.
_PUBLISHER_REGISTRY: dict[str, tuple[str, str]] = {
    # (parent_organization, country_code)
    "bbc news": ("BBC", "UK"),
    "bbc sport": ("BBC", "UK"),
    "bbc": ("BBC", "UK"),
    "the guardian": ("Guardian Media Group", "UK"),
    "the guardian travel": ("Guardian Media Group", "UK"),
    "guardian": ("Guardian Media Group", "UK"),
    "ndtv": ("NDTV", "IN"),
    "ndtv sports": ("NDTV", "IN"),
    "the hindu": ("The Hindu Group", "IN"),
    "the indian express": ("Indian Express Group", "IN"),
    "indian express": ("Indian Express Group", "IN"),
    "hindustan times": ("HT Media", "IN"),
    "mint": ("HT Media", "IN"),
    "livemint": ("HT Media", "IN"),
    "india today": ("Living Media India", "IN"),
    "the economic times": ("Times Group", "IN"),
    "economic times": ("Times Group", "IN"),
    "business standard": ("Business Standard", "IN"),
    "scroll.in": ("Scroll Media", "IN"),
    "scroll": ("Scroll Media", "IN"),
    "firstpost": ("Network18", "IN"),
    "al jazeera": ("Al Jazeera Media Network", "INTL"),
    "deutsche welle": ("Deutsche Welle", "DE"),
    "dw": ("Deutsche Welle", "DE"),
    "france 24": ("France Médias Monde", "FR"),
    "euronews": ("Euronews", "INTL"),
    "sky news": ("Comcast", "UK"),
    "the new york times": ("The New York Times Company", "US"),
    "new york times": ("The New York Times Company", "US"),
    "south china morning post": ("Alibaba Group", "INTL"),
    "scmp": ("Alibaba Group", "INTL"),
    "npr": ("NPR", "US"),
    "cbc news": ("CBC/Radio-Canada", "CA"),
    "cbc": ("CBC/Radio-Canada", "CA"),
    "techcrunch": ("TechCrunch", "US"),
    "ars technica": ("Condé Nast", "US"),
    "wired": ("Condé Nast", "US"),
    "engadget": ("Engadget", "US"),
    "cnbc": ("NBCUniversal", "US"),
    "marketwatch": ("Dow Jones", "US"),
    "fortune": ("Fortune Media", "US"),
    "sciencedaily": ("ScienceDaily", "US"),
    "phys.org": ("Science X", "INTL"),
    "espn": ("The Walt Disney Company", "US"),
    "variety": ("Penske Media", "US"),
    "reuters": ("Thomson Reuters", "INTL"),
    "associated press": ("Associated Press", "US"),
    "ap news": ("Associated Press", "US"),
    "financial times": ("Nikkei", "UK"),
    "moneycontrol": ("Network18", "IN"),
    "wion": ("Zee Media", "IN"),
}

_DOMAIN_PUBLISHER_MAP: dict[str, tuple[str, str, str]] = {
    # domain_suffix -> (display_name, parent_org, country_code)
    "bbc.co.uk": ("BBC News", "BBC", "UK"),
    "bbc.com": ("BBC News", "BBC", "UK"),
    "theguardian.com": ("The Guardian", "Guardian Media Group", "UK"),
    "ndtv.com": ("NDTV", "NDTV", "IN"),
    "thehindu.com": ("The Hindu", "The Hindu Group", "IN"),
    "indianexpress.com": ("The Indian Express", "Indian Express Group", "IN"),
    "hindustantimes.com": ("Hindustan Times", "HT Media", "IN"),
    "livemint.com": ("Mint", "HT Media", "IN"),
    "indiatoday.in": ("India Today", "Living Media India", "IN"),
    "economictimes.indiatimes.com": ("The Economic Times", "Times Group", "IN"),
    "business-standard.com": ("Business Standard", "Business Standard", "IN"),
    "scroll.in": ("Scroll.in", "Scroll Media", "IN"),
    "firstpost.com": ("Firstpost", "Network18", "IN"),
    "moneycontrol.com": ("Moneycontrol", "Network18", "IN"),
    "aljazeera.com": ("Al Jazeera", "Al Jazeera Media Network", "INTL"),
    "dw.com": ("Deutsche Welle", "Deutsche Welle", "DE"),
    "france24.com": ("France 24", "France Médias Monde", "FR"),
    "euronews.com": ("Euronews", "Euronews", "INTL"),
    "sky.com": ("Sky News", "Comcast", "UK"),
    "nytimes.com": ("The New York Times", "The New York Times Company", "US"),
    "scmp.com": ("South China Morning Post", "Alibaba Group", "INTL"),
    "npr.org": ("NPR", "NPR", "US"),
    "cbc.ca": ("CBC News", "CBC/Radio-Canada", "CA"),
    "techcrunch.com": ("TechCrunch", "TechCrunch", "US"),
    "arstechnica.com": ("Ars Technica", "Condé Nast", "US"),
    "wired.com": ("Wired", "Condé Nast", "US"),
    "engadget.com": ("Engadget", "Engadget", "US"),
    "cnbc.com": ("CNBC", "NBCUniversal", "US"),
    "marketwatch.com": ("MarketWatch", "Dow Jones", "US"),
    "fortune.com": ("Fortune", "Fortune Media", "US"),
    "sciencedaily.com": ("ScienceDaily", "ScienceDaily", "US"),
    "phys.org": ("Phys.org", "Science X", "INTL"),
    "espn.com": ("ESPN", "The Walt Disney Company", "US"),
    "variety.com": ("Variety", "Penske Media", "US"),
    "ft.com": ("Financial Times", "Nikkei", "UK"),
    "reuters.com": ("Reuters", "Thomson Reuters", "INTL"),
    "wionews.com": ("WION", "Zee Media", "IN"),
}


@dataclass(frozen=True)
class PublisherMetadata:
    name: str
    parent_organization: str
    country_code: str
    country_name: str
    is_indian: bool
    ownership_known: bool


def get_country_display_name(code: str | None) -> str:
    if not code:
        return "Unknown"
    return _COUNTRY_LABELS.get(code.upper(), code.upper())


def resolve_publisher_metadata(
    source_name: str | None,
    link: str | None = None,
) -> PublisherMetadata:
    """Resolve factual parent organization and country of origin for a publisher."""
    cleaned_source = (source_name or "").strip()
    # Strip syndication wrappers like "Reuters on MSN" -> "Reuters" for accurate attribution.
    primary_source = re.split(r"\s+on\s+msn\b", cleaned_source, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    key = primary_source.lower()

    if key in _PUBLISHER_REGISTRY:
        parent, country = _PUBLISHER_REGISTRY[key]
        return PublisherMetadata(
            name=primary_source or cleaned_source,
            parent_organization=parent,
            country_code=country,
            country_name=get_country_display_name(country),
            is_indian=(country == "IN"),
            ownership_known=True,
        )

    if link:
        try:
            host = (urlparse(link).hostname or "").lower().removeprefix("www.")
        except ValueError:
            host = ""
        if host:
            for suffix, (disp_name, parent, country) in _DOMAIN_PUBLISHER_MAP.items():
                if host == suffix or host.endswith("." + suffix):
                    return PublisherMetadata(
                        name=primary_source or disp_name,
                        parent_organization=parent,
                        country_code=country,
                        country_name=get_country_display_name(country),
                        is_indian=(country == "IN"),
                        ownership_known=True,
                    )

    fallback_name = primary_source or cleaned_source
    if not fallback_name and link:
        try:
            host = (urlparse(link).hostname or "").lower().removeprefix("www.")
            fallback_name = host if host and host != "news.google.com" else "Unknown publisher"
        except ValueError:
            fallback_name = "Unknown publisher"
    fallback_name = fallback_name or "Unknown publisher"
    return PublisherMetadata(
        name=fallback_name,
        parent_organization=fallback_name,
        country_code="UNKNOWN",
        country_name="Unknown",
        is_indian=False,
        ownership_known=False,
    )


def _is_opinion_headline(title: str | None) -> bool:
    return bool(_OPINION_PREFIX_RE.match((title or "").strip()))


def score_story_similarity(
    anchor: dict[str, Any],
    candidate: dict[str, Any],
    *,
    max_hours_apart: float = 120.0,
) -> float:
    """Compute strict event similarity between two articles covering the exact same event.

    Returns 0.0 unless headlines share strong specific (non-generic) event overlap,
    consistent years, close publication windows, and adequate headline similarity.
    """
    a_title_raw = (anchor.get("title") or "").strip()
    c_title_raw = (candidate.get("title") or "").strip()
    a_title = strip_publisher_suffix(a_title_raw)
    c_title = strip_publisher_suffix(c_title_raw)
    if not a_title or not c_title:
        return 0.0

    # Avoid mixing general opinion pieces with straight reporting unless headline is nearly identical.
    if _is_opinion_headline(a_title_raw) != _is_opinion_headline(c_title_raw):
        norm_ratio = SequenceMatcher(
            None,
            normalize_headline_for_dedup(a_title),
            normalize_headline_for_dedup(c_title),
        ).ratio()
        if norm_ratio < 0.80:
            return 0.0

    a_dt = _parse_timestamp_utc(anchor.get("published"))
    c_dt = _parse_timestamp_utc(candidate.get("published"))
    time_bonus = 0.0
    if a_dt is not None and c_dt is not None:
        hours_diff = abs((a_dt - c_dt).total_seconds()) / 3600.0
        if hours_diff > max_hours_apart:
            return 0.0
        if hours_diff <= 24.0:
            time_bonus = 1.2
        elif hours_diff <= 72.0:
            time_bonus = 0.6

    a_norm = normalize_headline_for_dedup(a_title)
    c_norm = normalize_headline_for_dedup(c_title)
    seq_ratio = SequenceMatcher(None, a_norm, c_norm).ratio() if a_norm and c_norm else 0.0

    a_entities, _ = extract_event_entities_and_terms(a_title, "")
    c_entities, _ = extract_event_entities_and_terms(c_title, "")
    a_ent_words = {tok for ent in a_entities for tok in ent.split() if len(tok) >= 2}
    c_ent_words = {tok for ent in c_entities for tok in ent.split() if len(tok) >= 2}

    a_title_tokens = set(_significant_tokens(a_title))
    c_title_tokens = set(_significant_tokens(c_title))
    if not a_title_tokens or not c_title_tokens:
        return 0.0

    a_body_tokens = set(_significant_tokens(strip_html_text(anchor.get("content") or "")[:400]))
    c_body_tokens = set(_significant_tokens(strip_html_text(candidate.get("content") or "")[:400]))

    shared_title = a_title_tokens & c_title_tokens
    shared_specific_title = shared_title - _GENERIC_NEWS_TERMS
    shared_body_specific = (a_body_tokens & c_body_tokens) - shared_title - _GENERIC_NEWS_TERMS
    shared_ent = a_ent_words & c_ent_words
    title_jaccard = len(shared_title) / len(a_title_tokens | c_title_tokens)
    overlap_coeff = len(shared_title) / min(len(a_title_tokens), len(c_title_tokens))

    # Guard against numeric/year mismatches in otherwise similar event headlines (e.g. 2022 vs 2026)
    a_nums = {t for t in a_title_tokens if t.isdigit() and len(t) == 4}
    c_nums = {t for t in c_title_tokens if t.isdigit() and len(t) == 4}
    if a_nums and c_nums and not (a_nums & c_nums):
        return 0.0
    if not a_nums and c_nums and a_dt is not None and str(a_dt.year) not in c_nums:
        if any(int(y) < a_dt.year for y in c_nums if y.isdigit()):
            return 0.0
    if a_nums and not c_nums and c_dt is not None and str(c_dt.year) not in a_nums:
        if any(int(y) < c_dt.year for y in a_nums if y.isdigit()):
            return 0.0

    # Strict precision gates: prevent unrelated stories sharing only broad topic/location/name tokens.
    if len(shared_title) < 3 and not (len(shared_title) >= 2 and seq_ratio >= 0.68):
        return 0.0
    if len(shared_specific_title) < 2 and seq_ratio < 0.72:
        return 0.0
    if title_jaccard < 0.30 and overlap_coeff < 0.55 and seq_ratio < 0.62:
        return 0.0
    if len(a_ent_words) >= 2 and len(c_ent_words) >= 2 and len(shared_ent) == 0 and seq_ratio < 0.70:
        return 0.0

    score = (
        len(shared_specific_title) * 2.4
        + len(shared_ent) * 1.4
        + title_jaccard * 5.0
        + seq_ratio * 3.0
        + min(1.5, len(shared_body_specific) * 0.3)
        + time_bonus
    )
    if score < 9.0:
        return 0.0
    return round(score, 3)


def find_related_story_articles(
    anchor: dict[str, Any],
    pool: list[dict[str, Any]],
    *,
    max_related: int = 20,
    max_hours_apart: float = 120.0,
) -> list[dict[str, Any]]:
    """Return deduplicated articles from `pool` covering the same story event as `anchor`."""
    anchor_link = (anchor.get("link") or "").strip()
    anchor_canon = canonicalize_article_url(anchor_link) or anchor_link
    seen_canonicals: set[str] = {anchor_canon} if anchor_canon else set()

    scored: list[tuple[float, float, dict[str, Any]]] = []
    for cand in pool:
        if not isinstance(cand, dict):
            continue
        c_link = (cand.get("link") or "").strip()
        if not c_link:
            continue
        c_canon = canonicalize_article_url(c_link) or c_link
        if c_canon in seen_canonicals:
            continue

        sim = score_story_similarity(anchor, cand, max_hours_apart=max_hours_apart)
        if sim <= 0.0:
            continue
        seen_canonicals.add(c_canon)
        dt = _parse_timestamp_utc(cand.get("published"))
        ts = dt.timestamp() if dt is not None else float("-inf")
        scored.append((sim, ts, cand))

    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [row[2] for row in scored[:max_related]]


def compute_coverage_diversity(
    anchor: dict[str, Any],
    pool: list[dict[str, Any]],
    *,
    max_related: int = 20,
    max_hours_apart: float = 120.0,
) -> dict[str, Any]:
    """Compute factual coverage diversity metrics for an article's story group."""
    related = find_related_story_articles(
        anchor,
        pool,
        max_related=max_related,
        max_hours_apart=max_hours_apart,
    )
    group = [anchor, *related]

    publishers_map: dict[str, PublisherMetadata] = {}
    parent_orgs: set[str] = set()
    country_counts: Counter[str] = Counter()
    pub_article_counts: Counter[str] = Counter()
    timestamps: list[datetime] = []
    serialized_related: list[dict[str, Any]] = []

    for idx, item in enumerate(group):
        link = (item.get("link") or "").strip()
        meta = resolve_publisher_metadata(item.get("source"), link)
        pub_key = meta.name.lower()
        if pub_key not in publishers_map:
            publishers_map[pub_key] = meta
            parent_orgs.add(meta.parent_organization.lower())
            country_counts[meta.country_code] += 1
        pub_article_counts[meta.name] += 1

        dt = _parse_timestamp_utc(item.get("published"))
        if dt is not None:
            timestamps.append(dt)

        if idx > 0:
            serialized_related.append(
                {
                    "title": (item.get("title") or "").strip() or "Untitled article",
                    "link": link,
                    "source": meta.name,
                    "parent_organization": meta.parent_organization,
                    "country_code": meta.country_code,
                    "country_name": meta.country_name,
                    "is_indian": meta.is_indian,
                    "published": dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else item.get("published"),
                    "img_url": item.get("img_url"),
                }
            )

    indian_publishers = sum(1 for m in publishers_map.values() if m.is_indian)
    unknown_publishers = sum(1 for m in publishers_map.values() if m.country_code == "UNKNOWN")
    international_publishers = sum(
        1 for m in publishers_map.values() if (not m.is_indian) and m.country_code != "UNKNOWN"
    )
    distinct_publishers = len(publishers_map)
    distinct_parent_orgs = len(parent_orgs)

    earliest = min(timestamps).strftime("%Y-%m-%dT%H:%M:%SZ") if timestamps else None
    latest = max(timestamps).strftime("%Y-%m-%dT%H:%M:%SZ") if timestamps else None
    limited = distinct_parent_orgs < 2

    publishers_breakdown = [
        {
            "name": meta.name,
            "parent_organization": meta.parent_organization,
            "country_code": meta.country_code,
            "country_name": meta.country_name,
            "is_indian": meta.is_indian,
            "article_count": pub_article_counts[meta.name],
            "ownership_known": meta.ownership_known,
        }
        for meta in sorted(
            publishers_map.values(),
            key=lambda m: (-pub_article_counts[m.name], m.name.lower()),
        )
    ]

    country_distribution = [
        {
            "country_code": code,
            "country_name": get_country_display_name(code),
            "publisher_count": count,
        }
        for code, count in country_counts.most_common()
    ]

    notice = (
        "Limited independent coverage available. Only one parent media organization was found in current feeds."
        if limited
        else (
            "Coverage count reflects reporting breadth across collected sources, not factual accuracy or credibility."
        )
    )

    return {
        "anchor_link": (anchor.get("link") or "").strip(),
        "total_articles": len(group),
        "related_article_count": len(related),
        "distinct_publishers": distinct_publishers,
        "distinct_parent_organizations": distinct_parent_orgs,
        "indian_publishers": indian_publishers,
        "international_publishers": international_publishers,
        "unknown_country_publishers": unknown_publishers,
        "country_distribution": country_distribution,
        "publishers": publishers_breakdown,
        "related_articles": serialized_related,
        "earliest_published": earliest,
        "latest_published": latest,
        "limited_coverage": limited,
        "notice": notice,
        "last_updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def compute_coverage_counts_map(
    items: list[dict[str, Any]],
    pool: list[dict[str, Any]],
) -> dict[str, int]:
    """Compute distinct parent-org coverage counts for a page/list of items (used for 'most_covered' sort)."""
    counts: dict[str, int] = {}
    for item in items:
        link = (item.get("link") or "").strip()
        if not link:
            continue
        canonical = canonicalize_article_url(link) or link
        related = find_related_story_articles(item, pool, max_related=15)
        parents = {resolve_publisher_metadata(item.get("source"), link).parent_organization.lower()}
        for rel in related:
            parents.add(
                resolve_publisher_metadata(rel.get("source"), rel.get("link")).parent_organization.lower()
            )
        counts[canonical] = len(parents)
    return counts


class InMemoryCoverageCache:
    """Bounded TTL cache for computed coverage diversity payloads."""

    def __init__(self, ttl_seconds: float = 180.0, max_entries: int = 300) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[float, dict[str, Any]]] = {}

    @staticmethod
    def _key(link: str) -> str:
        return canonicalize_article_url(link) or link.strip()

    def get(self, link: str) -> dict[str, Any] | None:
        if not link:
            return None
        key = self._key(link)
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            stored_at, payload = entry
            if (now - stored_at) >= self.ttl_seconds:
                self._entries.pop(key, None)
                return None
            return dict(payload)

    def set(self, link: str, payload: dict[str, Any]) -> None:
        if not link:
            return
        key = self._key(link)
        with self._lock:
            if key not in self._entries and len(self._entries) >= self.max_entries:
                oldest = next(iter(self._entries), None)
                if oldest is not None:
                    self._entries.pop(oldest, None)
            self._entries[key] = (time.monotonic(), dict(payload))

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
