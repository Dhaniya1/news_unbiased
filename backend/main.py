import asyncio
import html
import ipaddress
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import feedparser
from ai_analyzer import (
    ANALYSIS_VERSION,
    analyze_article_with_gemini,
    fetch_article_text_for_analysis,
    format_safe_public_error,
    get_active_gemini_model,
    scrub_sensitive_text,
)
from article_filters import (
    apply_filters_and_sort,
    collect_available_facets,
    has_active_filters,
    parse_filter_params,
)
from audio_briefing_engine import (
    ALLOWED_DURATION_TYPES,
    BRIEFING_VERSION,
    generate_briefing_script,
    select_briefing_articles,
    validate_duration_type,
)
from auth import (
    _OAUTH_NO_PASSWORD_MARKER,
    check_rate_limit,
    create_access_token,
    decrypt_api_key,
    encrypt_api_key,
    get_client_ip,
    get_current_user,
    get_google_oauth_client_id,
    hash_password,
    verify_dummy_password,
    verify_google_auth_tokens,
    verify_password,
)
from categories import (
    DEFAULT_CATEGORY_ID,
    DIRECT_FEED_REGISTRY,
    HOMEPAGE_DIRECT_RSS_FEEDS,
    FeedConfig,
    build_category_rss_url,
    filter_category_articles,
    get_category_config,
    get_category_feeds,
    get_homepage_feeds,
    list_categories,
    score_category_article,
)
from comparison_engine import (
    COMPARISON_VERSION,
    compute_compared_urls_hash,
    discover_related_articles,
    generate_cross_publisher_comparison,
    hydrate_compared_articles,
    normalize_headline_for_dedup,
)
from coverage_engine import (
    InMemoryCoverageCache,
    compute_coverage_diversity,
)
from dependencies import get_db
from fact_check_engine import (
    FACT_CHECK_VERSION,
    discover_evidence_for_claims,
    extract_verifiable_claims,
    verify_claims_against_evidence,
)
from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.responses import JSONResponse
from image_extractor import (
    build_safe_opener,
    fetch_opengraph_images_batch,
    is_negatively_cached,
    is_safe_fetch_url,
    is_valid_public_image_url,
    safe_decompress_bytes,
)
from models import (
    ArticleAnalysis,
    ArticleComparison,
    ArticleFactCheck,
    Articles,
    ArticleTimeline,
    AudioBriefing,
    User,
)
from rss_cache import (
    InMemoryFeedStore,
    InMemoryImageCache,
    InMemoryRSSCache,
    canonicalize_article_url,
)
from schemas import (
    ApiKeyUpdateRequest,
    ArticleAnalysisResponse,
    ArticleAnalyzeRequest,
    ArticleComparisonResponse,
    ArticleCoverageResponse,
    ArticleFactCheckResponse,
    ArticleImagesResponse,
    ArticleTimelineRequest,
    ArticleTimelineResponse,
    AudioBriefingResponse,
    AuthConfigResponse,
    AuthResponse,
    BriefingGenerateRequest,
    CategoriesResponse,
    GoogleAuthRequest,
    LoginRequest,
    SearchResponse,
    SignupRequest,
    UserResponse,
)
from search_fuzzy import (
    fuzzy_token_matches_words,
    suggest_corrected_query,
)
from timeline_engine import (
    TIMELINE_VERSION,
    build_story_timeline_events,
    generate_story_timeline_context,
)
from sqlalchemy import DateTime, case, cast, func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger(__name__)

_HOMEPAGE_CACHE_KEY = "__homepage__"
_HOMEPAGE_RSS_URL = os.getenv("HOMEPAGE_RSS_URL", "https://news.google.com/rss")
_USE_DIRECT_PUBLISHER_FEEDS = os.getenv(
    "USE_DIRECT_PUBLISHER_FEEDS", "true"
).strip().lower() not in ("0", "false", "no")
_RSS_CACHE_TTL_SECONDS = float(os.getenv("RSS_CACHE_TTL_SECONDS", "240"))
_RSS_CACHE_MAX_SIZE = 200
_RSS_MAX_CONCURRENCY = max(1, min(12, int(os.getenv("RSS_MAX_CONCURRENCY", "6"))))
_RSS_FEED_TIMEOUT_SECONDS = max(
    1.0, min(20.0, float(os.getenv("RSS_FEED_TIMEOUT_SECONDS", "6.0")))
)
_RSS_BATCH_TIMEOUT_SECONDS = max(
    2.0, min(30.0, float(os.getenv("RSS_BATCH_TIMEOUT_SECONDS", "12.0")))
)
_RSS_SCHEDULER_TICK_SECONDS = max(
    15.0, float(os.getenv("RSS_SCHEDULER_TICK_SECONDS", "60.0"))
)
_MAX_RSS_BYTES = 2 * 1024 * 1024
_PENDING_STALE_SECONDS = 90.0

_rss_feed_cache = InMemoryRSSCache(
    ttl_seconds=_RSS_CACHE_TTL_SECONDS, max_entries=_RSS_CACHE_MAX_SIZE
)
_rss_query_cache = _rss_feed_cache
_rss_feed_store = InMemoryFeedStore(max_feeds=200, max_items_per_feed=30)
_coverage_cache = InMemoryCoverageCache(ttl_seconds=180.0, max_entries=300)
_rss_image_cache = InMemoryImageCache(max_size=1000)
_rss_image_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="rss-img")
_cold_fetch_locks: dict[str, threading.Lock] = {}
_cold_fetch_locks_guard = threading.Lock()


def _get_cold_fetch_lock(cache_key: str) -> threading.Lock:
    with _cold_fetch_locks_guard:
        lock = _cold_fetch_locks.get(cache_key)
        if lock is None:
            if len(_cold_fetch_locks) >= _RSS_CACHE_MAX_SIZE * 2:
                _cold_fetch_locks.clear()
            lock = threading.Lock()
            _cold_fetch_locks[cache_key] = lock
        return lock


async def _periodic_homepage_refresh_loop() -> None:
    """Periodically refresh due direct publisher feeds without thundering-herd bursts."""
    homepage_feeds = get_homepage_feeds()
    first_pass = True
    while True:
        try:
            await asyncio.to_thread(
                _refresh_rss_feed_sync,
                _HOMEPAGE_CACHE_KEY,
                _HOMEPAGE_RSS_URL,
                enrich_in_background=True,
                direct_rss_feeds=HOMEPAGE_DIRECT_RSS_FEEDS,
                feed_configs=homepage_feeds,
            )
            if not first_pass:
                # Refresh only due non-homepage category feeds on subsequent ticks so all
                # 12 categories stay warm using conditional HTTP 304 checks.
                due_other = tuple(
                    f
                    for f in DIRECT_FEED_REGISTRY
                    if (not f.homepage) and _rss_feed_store.is_due(f.id)
                )
                if due_other:
                    await asyncio.to_thread(
                        _refresh_due_direct_feeds, due_other, False
                    )
            first_pass = False
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Unexpected error during periodic homepage RSS refresh")
        await asyncio.sleep(_RSS_SCHEDULER_TICK_SECONDS)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    refresh_task = asyncio.create_task(_periodic_homepage_refresh_loop())
    try:
        yield
    finally:
        refresh_task.cancel()
        try:
            await refresh_task
        except asyncio.CancelledError:
            pass


app = FastAPI(lifespan=lifespan)

_configured_cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_configured_cors_origins,
    allow_origin_regex=(
        None if _configured_cors_origins else r"https://news-unbiased.vercel.app/"
    ),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
    )
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    )
    trust_proxy = os.getenv("TRUST_PROXY_HEADERS", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    force_hsts = os.getenv("FORCE_HSTS", "").strip().lower() in ("1", "true", "yes")
    forwarded_proto = (
        request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    )
    is_https = (
        request.url.scheme == "https"
        or force_hsts
        or (trust_proxy and forwarded_proto == "https")
    )
    if is_https:
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    if (
        request.url.path.startswith("/auth/")
        or request.url.path.endswith("/analyze")
        or request.url.path.endswith("/analysis")
        or request.url.path.endswith("/compare")
        or request.url.path.endswith("/comparison")
        or request.url.path.endswith("/fact-check")
        or request.url.path.startswith("/briefings/")
    ):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


_ISO_DATE_PATTERN = (
    r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$"
)
_RFC2822_DATE_PATTERN = (
    r"^([A-Za-z]{3},\s+)?\d{1,2}\s+[A-Za-z]{3}\s+\d{4}\s+\d{2}:\d{2}(:\d{2})?"
    r"(\s+([A-Za-z]{1,5}|[+-]\d{4}))?$"
)


def _entry_get(entry: Any, key: str, default: Any = None) -> Any:
    """Safely read a field from either a FeedParserDict or an attribute object."""
    if hasattr(entry, "get"):
        return entry.get(key, default)
    return getattr(entry, key, default)


_IMG_SRC_PATTERN = re.compile(r"""<img[^>]+src=["']([^"']+)["']""", re.IGNORECASE)


def _normalize_image_url(raw_url: Any) -> str | None:
    """Validate and normalize an image URL to http/https."""
    if not isinstance(raw_url, str):
        return None
    cleaned = html.unescape(raw_url.strip())
    if not cleaned:
        return None
    if cleaned.startswith("//"):
        cleaned = f"https:{cleaned}"
    elif cleaned.startswith(("http://www.bing.com/th?", "http://bing.com/th?")):
        # Upgrade Bing News RSS thumbnail URLs to HTTPS to prevent mixed-content blocking.
        cleaned = "https://" + cleaned[len("http://") :]
    if is_valid_public_image_url(cleaned):
        return cleaned
    return None


def _extract_image_url(entry: Any, content: str) -> str | None:
    """Extract an article image URL from common RSS/Atom fields or HTML summary."""
    media_content = _entry_get(entry, "media_content") or []
    for media in media_content:
        medium = _entry_get(media, "medium")
        media_type = _entry_get(media, "type") or ""
        if medium == "image" or media_type.startswith("image/") or not media_type:
            normalized = _normalize_image_url(_entry_get(media, "url"))
            if normalized:
                return normalized

    media_thumbnail = _entry_get(entry, "media_thumbnail") or []
    for thumb in media_thumbnail:
        normalized = _normalize_image_url(_entry_get(thumb, "url"))
        if normalized:
            return normalized

    enclosures = _entry_get(entry, "enclosures") or []
    for enclosure in enclosures:
        enc_type = _entry_get(enclosure, "type") or ""
        if enc_type.startswith("image/") or not enc_type:
            normalized = _normalize_image_url(
                _entry_get(enclosure, "href") or _entry_get(enclosure, "url")
            )
            if normalized:
                return normalized

    links = _entry_get(entry, "links") or []
    for link_item in links:
        rel = _entry_get(link_item, "rel")
        link_type = _entry_get(link_item, "type") or ""
        if rel == "enclosure" and link_type.startswith("image/"):
            normalized = _normalize_image_url(_entry_get(link_item, "href"))
            if normalized:
                return normalized

    entry_image = _entry_get(entry, "image")
    if isinstance(entry_image, str):
        normalized = _normalize_image_url(entry_image)
        if normalized:
            return normalized
    elif entry_image is not None:
        normalized = _normalize_image_url(
            _entry_get(entry_image, "href") or _entry_get(entry_image, "url")
        )
        if normalized:
            return normalized

    news_image = _entry_get(entry, "news_image")
    if isinstance(news_image, str):
        normalized = _normalize_image_url(news_image)
        if normalized:
            return normalized
    elif news_image is not None:
        normalized = _normalize_image_url(
            _entry_get(news_image, "url") or _entry_get(news_image, "href")
        )
        if normalized:
            return normalized

    html_sources = [content]
    entry_content_blocks = _entry_get(entry, "content") or []
    for block in entry_content_blocks:
        value = _entry_get(block, "value")
        if isinstance(value, str):
            html_sources.append(value)

    for snippet in html_sources:
        if not isinstance(snippet, str) or "<img" not in snippet.lower():
            continue
        match = _IMG_SRC_PATTERN.search(snippet)
        if match:
            normalized = _normalize_image_url(match.group(1))
            if normalized:
                return normalized

    return None


def _normalize_published_date(entry: Any) -> str | None:
    """Convert an RSS entry's publication date into a UTC ISO-8601 string."""
    published_parsed = _entry_get(entry, "published_parsed")
    if published_parsed:
        try:
            dt = datetime(*published_parsed[:6], tzinfo=UTC)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except (TypeError, ValueError):
            pass

    raw_published = _entry_get(entry, "published")
    if isinstance(raw_published, datetime):
        dt = (
            raw_published.replace(tzinfo=UTC)
            if raw_published.tzinfo is None
            else raw_published.astimezone(UTC)
        )
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    if not isinstance(raw_published, str):
        return None

    cleaned = raw_published.strip()
    if not cleaned:
        return None

    for parser in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            dt = parser(cleaned)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            else:
                dt = dt.astimezone(UTC)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except (TypeError, ValueError):
            continue

    return cleaned


def _build_published_order_by(db: Session) -> tuple[Any, ...]:
    """Return SQLAlchemy order_by clauses sorting newest articles first."""
    dialect_name = db.get_bind().dialect.name
    if dialect_name == "postgresql":
        # Existing rows may contain RFC 2822 strings while new rows use ISO-8601;
        # cast both formats to TIMESTAMPTZ in SQL for accurate chronological ordering.
        cleaned_published = func.nullif(func.trim(Articles.published), "")
        is_valid_date = cleaned_published.op("~")(_ISO_DATE_PATTERN) | (
            cleaned_published.op("~")(_RFC2822_DATE_PATTERN)
        )
        parsed_published = case(
            (is_valid_date, cast(cleaned_published, DateTime(timezone=True))),
            else_=None,
        )
        return (parsed_published.desc().nulls_last(), Articles.id.desc())

    return (Articles.published.desc().nulls_last(), Articles.id.desc())


def _unwrap_search_article_link(raw_link: str) -> str:
    """Extract the real publisher URL from Bing News RSS apiclick wrapper links."""
    try:
        parsed = urlparse(raw_link)
    except ValueError:
        return raw_link

    host = (parsed.hostname or "").lower()
    if host not in ("bing.com", "www.bing.com") or parsed.path != "/news/apiclick.aspx":
        return raw_link

    target = (parse_qs(parsed.query).get("url") or [None])[0]
    if not isinstance(target, str):
        return raw_link
    target = target.strip()
    try:
        target_parsed = urlparse(target)
    except ValueError:
        return raw_link

    target_host = (target_parsed.hostname or "").lower()
    if target_parsed.scheme not in ("http", "https") or not target_host:
        return raw_link
    if target_host == "localhost" or target_host.endswith((".local", ".internal")):
        return raw_link
    try:
        ip_obj = ipaddress.ip_address(target_host)
        if not ip_obj.is_global:
            return raw_link
    except ValueError:
        pass
    return target


def _extract_source_name(entry: Any, title: str, link: str) -> str | None:
    news_source = _entry_get(entry, "news_source")
    if isinstance(news_source, str) and news_source.strip():
        return news_source.strip()

    src = _entry_get(entry, "source")
    if isinstance(src, dict):
        src_title = src.get("title")
        if isinstance(src_title, str) and src_title.strip():
            return src_title.strip()
    elif src is not None:
        src_title = getattr(src, "title", None)
        if isinstance(src_title, str) and src_title.strip():
            return src_title.strip()

    if isinstance(title, str) and " - " in title:
        candidate = title.rsplit(" - ", 1)[-1].strip()
        if candidate and len(candidate) <= 60:
            return candidate

    try:
        host = (urlparse(link).hostname or "").lower()
        host = host.removeprefix("www.")
        if host and host != "news.google.com":
            return host
    except ValueError:
        pass
    return None


def _published_sort_timestamp(published: str | None) -> float:
    if not published:
        return float("-inf")
    try:
        dt = datetime.fromisoformat(published.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except ValueError:
        return float("-inf")


def _prepare_rss_articles(
    entries: list[Any], default_source: str | None = None
) -> list[dict[str, Any]]:
    """Convert raw RSS entries into deduplicated, newest-first article payloads."""
    seen_keys: set[str] = set()
    prepared: list[tuple[float, int, dict[str, Any]]] = []

    for idx, entry in enumerate(entries):
        raw_link = _entry_get(entry, "link")
        link = raw_link.strip() if isinstance(raw_link, str) else None
        if not link:
            continue
        link = _unwrap_search_article_link(link)
        canonical = canonicalize_article_url(link) or link
        if link in seen_keys or canonical in seen_keys:
            continue
        seen_keys.add(link)
        seen_keys.add(canonical)

        title = _entry_get(entry, "title", "") or ""
        content = _entry_get(entry, "summary") or _entry_get(entry, "description") or ""
        published = _normalize_published_date(entry)
        rss_img_url = _extract_image_url(entry, content)
        cached_img = (
            None if rss_img_url else _rss_image_cache.get_many([link]).get(link)
        )
        source_override = (
            _entry_get(entry, "_source_override") or default_source
        )
        item = {
            "id": None,
            "title": title,
            "link": link,
            "published": published,
            "content": content,
            "img_url": rss_img_url or cached_img,
            "source": source_override or _extract_source_name(entry, title, link),
        }
        prepared.append((_published_sort_timestamp(published), -idx, item))

    prepared.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
    return [pair[2] for pair in prepared]


@dataclass
class _ConditionalRSSResult:
    status_code: int | None
    not_modified: bool
    feed: Any
    etag: str | None
    last_modified: str | None
    byte_size: int
    request_ms: float
    parse_ms: float
    error: str | None = None


def _diversify_by_publisher(
    items: list[dict[str, Any]],
    *,
    max_per_publisher_per_window: int = 2,
    window_size: int = 15,
) -> list[dict[str, Any]]:
    """Keep newest-first ordering while preventing one publisher from dominating page 1."""
    if len(items) <= max_per_publisher_per_window:
        return list(items)

    remaining = list(items)
    diversified: list[dict[str, Any]] = []
    max_per_pub = max(1, max_per_publisher_per_window)
    win = max(max_per_pub, window_size)

    while remaining:
        counts: dict[str, int] = {}
        deferred: list[dict[str, Any]] = []
        picked_this_window = 0

        for item in remaining:
            if picked_this_window >= win:
                deferred.append(item)
                continue
            pub_key = (item.get("source") or "").strip().lower() or "__unknown__"
            if counts.get(pub_key, 0) < max_per_pub:
                diversified.append(item)
                counts[pub_key] = counts.get(pub_key, 0) + 1
                picked_this_window += 1
            else:
                deferred.append(item)

        if picked_this_window == 0:
            # Remaining items are all from the same publisher(s); append them as-is.
            diversified.extend(deferred)
            break
        remaining = deferred

    return diversified


def _refresh_single_direct_feed(
    feed_cfg: FeedConfig,
    *,
    force: bool = False,
) -> tuple[bool, float, float]:
    """Fetch one publisher feed with single-flight, conditional HTTP, and failure backoff."""
    if not _rss_feed_store.try_claim_refresh(
        feed_cfg.id, feed_cfg.url, force=force
    ):
        return False, 0.0, 0.0

    interval = feed_cfg.refresh_interval_seconds
    cond_headers = _rss_feed_store.get_conditional_headers(feed_cfg.id)

    try:
        res = _fetch_rss_conditional(
            feed_cfg.url,
            conditional_headers=cond_headers,
            timeout=_RSS_FEED_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        _rss_feed_store.record_failure(feed_cfg.id, feed_cfg.url, str(exc))
        logger.warning("Direct RSS feed %s failed: %s", feed_cfg.id, exc)
        return False, 0.0, 0.0

    if res.not_modified:
        _rss_feed_store.record_not_modified(
            feed_cfg.id,
            refresh_interval=interval,
            etag=res.etag,
            last_modified=res.last_modified,
        )
        return True, res.request_ms, 0.0

    if res.error is not None or res.feed is None:
        backoff = _rss_feed_store.record_failure(
            feed_cfg.id,
            feed_cfg.url,
            res.error or "RSS fetch failed",
            status_code=res.status_code,
        )
        logger.warning(
            "Direct RSS feed %s failed (status=%s, backoff=%.0fs): %s",
            feed_cfg.id,
            res.status_code,
            backoff,
            res.error,
        )
        return False, res.request_ms, res.parse_ms

    entries = list(_entry_get(res.feed, "entries", []) or [])
    bozo = bool(_entry_get(res.feed, "bozo", False))
    if not entries:
        err_msg = str(_entry_get(res.feed, "bozo_exception") or "Empty RSS feed")
        _rss_feed_store.record_failure(
            feed_cfg.id,
            feed_cfg.url,
            err_msg,
            status_code=res.status_code,
        )
        logger.warning(
            "Direct RSS feed %s returned 0 entries (bozo=%s)", feed_cfg.id, bozo
        )
        return False, res.request_ms, res.parse_ms

    items = _prepare_rss_articles(entries[:25], default_source=feed_cfg.publisher)
    if not items:
        _rss_feed_store.record_failure(
            feed_cfg.id,
            feed_cfg.url,
            "No valid article entries in RSS feed",
            status_code=res.status_code,
        )
        return False, res.request_ms, res.parse_ms

    _rss_feed_store.record_success(
        feed_cfg.id,
        feed_cfg.url,
        items,
        refresh_interval=interval,
        etag=res.etag,
        last_modified=res.last_modified,
        status_code=res.status_code or 200,
        byte_size=res.byte_size,
    )
    return True, res.request_ms, res.parse_ms


def _refresh_due_direct_feeds(
    feeds: tuple[FeedConfig, ...],
    force: bool = False,
) -> tuple[float, float]:
    """Refresh only due feeds with bounded concurrency and batch timeout isolation."""
    due_feeds = [f for f in feeds if force or _rss_feed_store.is_due(f.id)]
    if not due_feeds:
        return 0.0, 0.0

    max_workers = max(1, min(_RSS_MAX_CONCURRENCY, len(due_feeds)))
    total_req_ms = 0.0
    total_parse_ms = 0.0

    pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="rss-feed")
    futures = {
        pool.submit(_refresh_single_direct_feed, cfg, force=force): cfg
        for cfg in due_feeds
    }
    try:
        for fut in as_completed(futures, timeout=_RSS_BATCH_TIMEOUT_SECONDS):
            try:
                _ok, req_ms, parse_ms = fut.result()
                total_req_ms = max(total_req_ms, req_ms)
                total_parse_ms += parse_ms
            except Exception as exc:
                cfg = futures[fut]
                logger.warning("RSS worker error for %s: %s", cfg.id, exc)
    except FuturesTimeoutError:
        unfinished = [futures[f].id for f in futures if not f.done()]
        logger.warning(
            "Direct RSS batch hit %.1fs timeout; continuing with ready feeds (pending=%s)",
            _RSS_BATCH_TIMEOUT_SECONDS,
            unfinished,
        )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return total_req_ms, total_parse_ms


def _merge_dedup_and_diversify(
    raw_items: list[dict[str, Any]],
    filter_fn: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    seen_canonicals: set[str] = set()
    merged: list[dict[str, Any]] = []
    for item in raw_items:
        link = (item.get("link") or "").strip()
        if not link:
            continue
        canonical = canonicalize_article_url(link) or link
        if canonical in seen_canonicals:
            continue
        seen_canonicals.add(canonical)
        merged.append(item)

    if filter_fn is not None:
        merged = filter_fn(merged)

    merged.sort(
        key=lambda item: _published_sort_timestamp(item.get("published")),
        reverse=True,
    )
    return _diversify_by_publisher(merged)


def _fetch_and_merge_feed_configs(
    feeds: tuple[FeedConfig, ...],
    *,
    filter_fn: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    force: bool = False,
) -> tuple[list[dict[str, Any]], float, float]:
    """Refresh due publisher feeds, then merge all cached feed items with diversity balancing."""
    if not feeds:
        return [], 0.0, 0.0

    req_ms, parse_ms = _refresh_due_direct_feeds(feeds, force=force)
    raw_items = _rss_feed_store.get_items_for_feeds([f.id for f in feeds])
    merged = _merge_dedup_and_diversify(raw_items, filter_fn=filter_fn)
    return merged, req_ms, parse_ms


def _fetch_and_merge_direct_feeds(
    feeds: tuple[tuple[str, str], ...],
) -> tuple[list[dict[str, Any]], float, float]:
    """Fetch multiple direct publisher RSS feeds concurrently and merge newest-first."""
    if not feeds:
        return [], 0.0, 0.0

    def _fetch_one(
        source_and_url: tuple[str, str],
    ) -> tuple[list[dict[str, Any]], float, float]:
        source_name, feed_url = source_and_url
        feed, req_ms, parse_ms = _fetch_and_parse_rss(feed_url)
        entries = list(_entry_get(feed, "entries", []) or [])
        if not entries:
            return [], req_ms, parse_ms
        return (
            _prepare_rss_articles(entries[:25], default_source=source_name),
            req_ms,
            parse_ms,
        )

    raw_items: list[dict[str, Any]] = []
    total_req_ms = 0.0
    total_parse_ms = 0.0

    max_workers = max(1, min(_RSS_MAX_CONCURRENCY, len(feeds)))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        results = list(pool.map(_fetch_one, feeds))

    for items, req_ms, parse_ms in results:
        total_req_ms = max(total_req_ms, req_ms)
        total_parse_ms += parse_ms
        raw_items.extend(items)

    merged = _merge_dedup_and_diversify(raw_items)
    return merged, total_req_ms, total_parse_ms


def _refresh_rss_feed_sync(
    cache_key: str,
    rss_url: str,
    *,
    enrich_in_background: bool = False,
    filter_fn: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    direct_rss_feeds: tuple[tuple[str, str], ...] = (),
    feed_configs: tuple[FeedConfig, ...] = (),
) -> tuple[bool, float, float]:
    """Fetch and parse direct publisher RSS feeds (with conditional HTTP 304); preserve stale data on error."""
    try:
        items: list[dict[str, Any]] = []
        request_ms = 0.0
        parse_ms = 0.0
        used_direct = False
        is_direct_mode = bool(
            _USE_DIRECT_PUBLISHER_FEEDS
            and (feed_configs or direct_rss_feeds)
            and getattr(feedparser.parse, "__module__", "") == "feedparser.api"
        )

        if is_direct_mode:
            if feed_configs:
                items, request_ms, parse_ms = _fetch_and_merge_feed_configs(
                    feed_configs, filter_fn=filter_fn
                )
            else:
                items, request_ms, parse_ms = _fetch_and_merge_direct_feeds(
                    direct_rss_feeds
                )
                if filter_fn is not None and items:
                    items = filter_fn(items)
            used_direct = bool(items)
            if not used_direct:
                # Never fall back to Google News batchexecute on homepage/category discovery.
                _rss_feed_cache.mark_refresh_failed(
                    cache_key, "All direct publisher feeds unavailable"
                )
                return False, request_ms, parse_ms

        if not used_direct:
            feed, request_ms, parse_ms = _fetch_and_parse_rss(rss_url)
            entries = list(_entry_get(feed, "entries", []) or [])
            bozo = bool(_entry_get(feed, "bozo", False))

            if bozo and not entries:
                exc = _entry_get(feed, "bozo_exception")
                logger.warning(
                    "RSS feed fetch/parse failed for key=%r: %s", cache_key, exc
                )
                _rss_feed_cache.mark_refresh_failed(
                    cache_key, str(exc or "RSS fetch failed")
                )
                return False, request_ms, parse_ms

            items = _prepare_rss_articles(entries)
            if filter_fn is not None:
                items = filter_fn(items)
            if not items and bozo:
                _rss_feed_cache.mark_refresh_failed(
                    cache_key, "RSS returned empty bozo feed"
                )
                return False, request_ms, parse_ms

        _rss_feed_cache.set_items(cache_key, items)
        if enrich_in_background:
            missing_links = [
                item["link"]
                for item in items
                if not item.get("img_url")
                and isinstance(item.get("link"), str)
                and not is_negatively_cached(item["link"])
            ][:20]
            if missing_links:
                _rss_image_executor.submit(_enrich_rss_images, None, missing_links)
        return True, request_ms, parse_ms
    except Exception as exc:
        logger.warning("Unexpected RSS refresh failure for key=%r: %s", cache_key, exc)
        _rss_feed_cache.mark_refresh_failed(cache_key, str(exc))
        return False, 0.0, 0.0


def _get_feed_items_swr(
    cache_key: str,
    rss_url: str,
    background_tasks: BackgroundTasks,
    filter_fn: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    direct_rss_feeds: tuple[tuple[str, str], ...] = (),
    feed_configs: tuple[FeedConfig, ...] = (),
) -> tuple[list[dict[str, Any]], bool, bool, float, float]:
    """Return (items, cached, stale, rss_request_ms, rss_parse_ms) with SWR."""
    lookup = _rss_feed_cache.get(cache_key)
    if lookup is not None and lookup.items:
        if lookup.refresh_needed and _rss_feed_cache.try_start_refresh(cache_key):
            background_tasks.add_task(
                _refresh_rss_feed_sync,
                cache_key,
                rss_url,
                enrich_in_background=True,
                filter_fn=filter_fn,
                direct_rss_feeds=direct_rss_feeds,
                feed_configs=feed_configs,
            )
        return lookup.items, True, lookup.is_stale, 0.0, 0.0

    with _get_cold_fetch_lock(cache_key):
        again = _rss_feed_cache.get(cache_key)
        if again is not None and again.items:
            return again.items, True, again.is_stale, 0.0, 0.0

        ok, request_ms, parse_ms = _refresh_rss_feed_sync(
            cache_key,
            rss_url,
            filter_fn=filter_fn,
            direct_rss_feeds=direct_rss_feeds,
            feed_configs=feed_configs,
        )
        after = _rss_feed_cache.get(cache_key)
        if after is not None and after.items:
            return after.items, False, (not ok), request_ms, parse_ms

        return [], False, (not ok), request_ms, parse_ms


def _enrich_rss_images(session_factory: sessionmaker | None, links: list[str]) -> None:
    """Background Open Graph enrichment with canonical dedup and incremental cache updates."""
    if not links:
        return

    cached_existing = _rss_image_cache.get_many(links)
    eligible_links = [
        link
        for link in links
        if link not in cached_existing and not is_negatively_cached(link)
    ]
    pending_links = _rss_image_cache.try_claim_links(eligible_links, limit=20)
    if not pending_links:
        return

    extracted: dict[str, str] = {}
    streamed_links: set[str] = set()

    def _on_single_image(link: str, img_url: str | None) -> None:
        streamed_links.add(link)
        _rss_image_cache.finish_link(link, img_url)
        if img_url:
            _rss_feed_cache.update_item_image(link, img_url)
            _rss_feed_store.update_item_image(link, img_url)

    try:
        if getattr(fetch_opengraph_images_batch, "__module__", "") == "image_extractor":
            extracted = fetch_opengraph_images_batch(
                {link: link for link in pending_links},
                on_result=_on_single_image,
            )
        else:
            extracted = fetch_opengraph_images_batch(
                {link: link for link in pending_links}
            )
            for link in pending_links:
                img_url = extracted.get(link)
                streamed_links.add(link)
                _rss_image_cache.finish_link(link, img_url)
                if img_url:
                    _rss_feed_cache.update_item_image(link, img_url)
                    _rss_feed_store.update_item_image(link, img_url)
    finally:
        unsettled = [link for link in pending_links if link not in streamed_links]
        if unsettled:
            _rss_image_cache.release_links(unsettled)

    if not extracted or session_factory is None:
        return

    # Best-effort sync to any already-stored on-demand Articles rows; never insert new rows.
    db = session_factory()
    try:
        for link, img_url in extracted.items():
            canonical = canonicalize_article_url(link)
            lookup_links = (
                [link] if not canonical or canonical == link else [link, canonical]
            )
            db.query(Articles).filter(
                Articles.link.in_(lookup_links), Articles.img_url.is_(None)
            ).update({"img_url": img_url}, synchronize_session=False)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logger.debug(
            "Skipped DB img_url sync during background RSS enrichment", exc_info=True
        )
    finally:
        db.close()


def _overlay_cached_images(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    missing_links = [
        item["link"]
        for item in items
        if not item.get("img_url") and isinstance(item.get("link"), str)
    ]
    if not missing_links:
        return [dict(item) for item in items]

    cached_imgs = _rss_image_cache.get_many(missing_links)
    enriched: list[dict[str, Any]] = []
    for item in items:
        copy = dict(item)
        if not copy.get("img_url") and copy.get("link") in cached_imgs:
            copy["img_url"] = cached_imgs[copy["link"]]
        enriched.append(copy)
    return enriched


def _fetch_rss_conditional(
    rss_url: str,
    conditional_headers: dict[str, str] | None = None,
    timeout: float = _RSS_FEED_TIMEOUT_SECONDS,
) -> _ConditionalRSSResult:
    """Fetch RSS XML with ETag/Last-Modified support, HTTP 304 handling, and SSRF protection."""
    if getattr(feedparser.parse, "__module__", "") != "feedparser.api":
        feed, req_ms, parse_ms = _fetch_and_parse_rss(rss_url)
        bozo = bool(_entry_get(feed, "bozo", False))
        entries = list(_entry_get(feed, "entries", []) or [])
        err = str(_entry_get(feed, "bozo_exception") or "RSS fetch failed") if (bozo and not entries) else None
        return _ConditionalRSSResult(
            status_code=None if err else 200,
            not_modified=False,
            feed=feed,
            etag=None,
            last_modified=None,
            byte_size=0,
            request_ms=req_ms,
            parse_ms=parse_ms,
            error=err,
        )

    if not is_safe_fetch_url(rss_url):
        logger.warning("RSS HTTP request blocked for unsafe URL=%r", rss_url)
        return _ConditionalRSSResult(
            status_code=None,
            not_modified=False,
            feed=None,
            etag=None,
            last_modified=None,
            byte_size=0,
            request_ms=0.0,
            parse_ms=0.0,
            error=f"Blocked unsafe RSS URL: {rss_url}",
        )

    headers: dict[str, str] = {
        "User-Agent": "Mozilla/5.0 (compatible; NewsUnbiasedBot/1.0)",
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.1",
    }
    if conditional_headers:
        for k in ("If-None-Match", "If-Modified-Since"):
            val = conditional_headers.get(k)
            if isinstance(val, str) and val.strip():
                headers[k] = val.strip()

    t_req0 = time.perf_counter()
    req = urllib.request.Request(rss_url, headers=headers)
    try:
        if getattr(urllib.request.urlopen, "__module__", "") != "urllib.request":
            cm = urllib.request.urlopen(req, timeout=timeout)
        else:
            opener = build_safe_opener(max_redirects=5)
            cm = opener.open(req, timeout=timeout)

        with cm as resp:
            status_code = int(getattr(resp, "status", None) or resp.getcode() or 200)
            resp_headers = getattr(resp, "headers", None)
            etag = resp_headers.get("ETag") if resp_headers else None
            last_modified = resp_headers.get("Last-Modified") if resp_headers else None

            if status_code == 304:
                request_ms = (time.perf_counter() - t_req0) * 1000.0
                return _ConditionalRSSResult(
                    status_code=304,
                    not_modified=True,
                    feed=None,
                    etag=etag,
                    last_modified=last_modified,
                    byte_size=0,
                    request_ms=request_ms,
                    parse_ms=0.0,
                )

            final_url = resp.geturl() or rss_url
            if (
                getattr(urllib.request.urlopen, "__module__", "") == "urllib.request"
                and not is_safe_fetch_url(final_url)
            ):
                raise urllib.error.URLError(
                    f"Blocked unsafe RSS redirect target: {final_url}"
                )

            raw_bytes = resp.read(_MAX_RSS_BYTES)
            rss_bytes = safe_decompress_bytes(
                raw_bytes,
                resp_headers.get("Content-Encoding") if resp_headers else None,
                _MAX_RSS_BYTES,
            )
        request_ms = (time.perf_counter() - t_req0) * 1000.0
    except urllib.error.HTTPError as exc:
        request_ms = (time.perf_counter() - t_req0) * 1000.0
        exc_headers = getattr(exc, "headers", None)
        if exc.code == 304:
            return _ConditionalRSSResult(
                status_code=304,
                not_modified=True,
                feed=None,
                etag=exc_headers.get("ETag") if exc_headers else None,
                last_modified=exc_headers.get("Last-Modified") if exc_headers else None,
                byte_size=0,
                request_ms=request_ms,
                parse_ms=0.0,
            )
        return _ConditionalRSSResult(
            status_code=int(exc.code),
            not_modified=False,
            feed=None,
            etag=None,
            last_modified=None,
            byte_size=0,
            request_ms=request_ms,
            parse_ms=0.0,
            error=f"HTTP {exc.code}: {exc.reason}",
        )
    except Exception as exc:
        request_ms = (time.perf_counter() - t_req0) * 1000.0
        return _ConditionalRSSResult(
            status_code=None,
            not_modified=False,
            feed=None,
            etag=None,
            last_modified=None,
            byte_size=0,
            request_ms=request_ms,
            parse_ms=0.0,
            error=str(exc),
        )

    t_parse0 = time.perf_counter()
    feed = feedparser.parse(rss_bytes)
    parse_ms = (time.perf_counter() - t_parse0) * 1000.0
    return _ConditionalRSSResult(
        status_code=status_code,
        not_modified=False,
        feed=feed,
        etag=etag,
        last_modified=last_modified,
        byte_size=len(raw_bytes),
        request_ms=request_ms,
        parse_ms=parse_ms,
    )


def _fetch_and_parse_rss(rss_url: str) -> tuple[Any, float, float]:
    """Fetch RSS XML and parse with feedparser, returning (feed, request_ms, parse_ms)."""
    if getattr(feedparser.parse, "__module__", "") != "feedparser.api":
        t_parse0 = time.perf_counter()
        feed = feedparser.parse(rss_url)
        parse_ms = (time.perf_counter() - t_parse0) * 1000.0
        return feed, 0.0, parse_ms

    res = _fetch_rss_conditional(rss_url, timeout=10.0)
    if res.error is not None or res.feed is None:
        logger.warning(
            "RSS HTTP request failed after %.1f ms: %s", res.request_ms, res.error
        )
        return (
            feedparser.FeedParserDict(
                entries=[], bozo=1, bozo_exception=RuntimeError(res.error or "RSS fetch failed")
            ),
            res.request_ms,
            0.0,
        )
    return res.feed, res.request_ms, res.parse_ms


def _schedule_rss_image_enrichment(
    background_tasks: BackgroundTasks,
    db: Session,
    page_items: list[dict[str, Any]],
    all_items: list[dict[str, Any]],
) -> None:
    page_links = [
        item["link"]
        for item in page_items
        if not item.get("img_url") and item.get("link")
    ]
    page_link_set = {item.get("link") for item in page_items if item.get("link")}
    off_page_links = [
        item["link"]
        for item in all_items
        if not item.get("img_url")
        and item.get("link")
        and item.get("link") not in page_link_set
    ]
    backfill_links = list(dict.fromkeys([*page_links, *off_page_links]))
    if backfill_links:
        session_factory = sessionmaker(
            bind=db.get_bind(),
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        background_tasks.add_task(_enrich_rss_images, session_factory, backfill_links)


@app.get("/health")
def health_check():
    return {"status": "ok"}


def _get_coverage_pool(db: Session | None = None, extra_items: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Collect deduplicated articles from cached direct feeds, homepage cache, and optional DB."""
    pool: list[dict[str, Any]] = []
    seen_canonicals: set[str] = set()

    def _add(item: dict[str, Any]) -> None:
        link = (item.get("link") or "").strip()
        if not link:
            return
        canon = canonicalize_article_url(link) or link
        if canon in seen_canonicals:
            return
        seen_canonicals.add(canon)
        pool.append(item)

    if extra_items:
        for item in extra_items:
            if isinstance(item, dict):
                _add(item)

    for item in _rss_feed_store.get_items_for_feeds([f.id for f in DIRECT_FEED_REGISTRY]):
        _add(item)

    hp = _rss_feed_cache.get(_HOMEPAGE_CACHE_KEY)
    if hp and hp.items:
        for item in hp.items:
            _add(item)

    if db is not None:
        try:
            recent_rows = (
                db.query(Articles.title, Articles.link, Articles.published, Articles.content, Articles.img_url)
                .order_by(Articles.id.desc())
                .limit(200)
                .all()
            )
            for row in recent_rows:
                _add(
                    {
                        "title": row.title,
                        "link": row.link,
                        "published": row.published,
                        "content": row.content,
                        "img_url": row.img_url,
                        "source": None,
                    }
                )
        except SQLAlchemyError:
            db.rollback()
            logger.debug("Skipped DB rows while building coverage pool", exc_info=True)

    return pool


def _get_analyzed_canonical_links(db: Session, items: list[dict[str, Any]]) -> set[str]:
    """Batch-check which articles in `items` already have a completed AI analysis."""
    lookup_links: list[str] = []
    for item in items:
        link = (item.get("link") or "").strip()
        if not link:
            continue
        lookup_links.append(link)
        canon = canonicalize_article_url(link)
        if canon and canon != link:
            lookup_links.append(canon)
    if not lookup_links:
        return set()
    unique_links = list(dict.fromkeys(lookup_links))
    analyzed: set[str] = set()
    try:
        _ensure_analysis_table_once(db)
        for start in range(0, len(unique_links), 200):
            chunk = unique_links[start : start + 200]
            rows = (
                db.query(Articles.link)
                .join(ArticleAnalysis, ArticleAnalysis.article_id == Articles.id)
                .filter(
                    Articles.link.in_(chunk),
                    ArticleAnalysis.status == "completed",
                )
                .all()
            )
            for (link,) in rows:
                if link:
                    analyzed.add(link)
                    analyzed.add(canonicalize_article_url(link) or link)
    except SQLAlchemyError:
        db.rollback()
        logger.debug("Skipped analyzed-link lookup", exc_info=True)
    return analyzed


def _serialize_filters_applied(filters: dict[str, Any]) -> dict[str, Any]:
    return {
        "publishers": filters.get("publishers") or [],
        "country": filters.get("country"),
        "date_range": filters.get("date_range"),
        "date_from": filters.get("raw_date_from"),
        "date_to": filters.get("raw_date_to"),
        "has_image": bool(filters.get("has_image")),
        "has_analysis": bool(filters.get("has_analysis")),
        "sort": filters.get("sort") or "newest",
    }


@app.get("/homepage", response_model=SearchResponse)
def homepage(
    request: Request,
    background_tasks: BackgroundTasks,
    skip: int = Query(0, ge=0, description="Number of articles to skip"),
    limit: int = Query(
        15, ge=1, le=100, description="Maximum number of articles to return"
    ),
    publishers: str | None = Query(default=None, max_length=1000),
    country: str | None = Query(default=None, max_length=16),
    date_range: str | None = Query(default=None, max_length=16),
    date_from: str | None = Query(default=None, max_length=64),
    date_to: str | None = Query(default=None, max_length=64),
    has_image: bool | None = Query(default=None),
    has_analysis: bool | None = Query(default=None),
    sort: str = Query("newest", description="Sort order"),
    db: Session = Depends(get_db),
):
    check_rate_limit("homepage", get_client_ip(request), limit=60, window_seconds=60.0)
    filters = parse_filter_params(
        publishers=publishers,
        country=country,
        date_range=date_range,
        date_from=date_from,
        date_to=date_to,
        has_image=has_image,
        has_analysis=has_analysis,
        sort=sort,
        allow_relevance=False,
    )
    all_items, from_cache, is_stale, _, _ = _get_feed_items_swr(
        _HOMEPAGE_CACHE_KEY,
        _HOMEPAGE_RSS_URL,
        background_tasks,
        direct_rss_feeds=HOMEPAGE_DIRECT_RSS_FEEDS,
        feed_configs=get_homepage_feeds(),
    )
    available_publishers, available_countries = collect_available_facets(all_items)
    if has_active_filters(filters):
        analyzed_links = (
            _get_analyzed_canonical_links(db, all_items)
            if filters["has_analysis"]
            else None
        )
        cov_pool = (
            _get_coverage_pool(extra_items=all_items)
            if filters["sort"] == "most_covered"
            else None
        )
        filtered_items = apply_filters_and_sort(
            all_items,
            filters,
            analyzed_links=analyzed_links,
            coverage_pool=cov_pool,
        )
    else:
        filtered_items = all_items

    page_items = _overlay_cached_images(filtered_items[skip : skip + limit])
    _schedule_rss_image_enrichment(background_tasks, db, page_items, filtered_items)

    return {
        "query": "Top Stories",
        "new_articles_saved": 0,
        "total_articles": len(filtered_items),
        "skip": skip,
        "limit": limit,
        "articles": page_items,
        "stale": is_stale,
        "cached": from_cache,
        "sort": filters["sort"],
        "available_publishers": available_publishers,
        "available_countries": available_countries,
        "filters_applied": _serialize_filters_applied(filters),
    }


@app.get("/categories", response_model=CategoriesResponse)
def get_categories_list(request: Request):
    check_rate_limit(
        "categories", get_client_ip(request), limit=60, window_seconds=60.0
    )
    return {
        "default_category": DEFAULT_CATEGORY_ID,
        "categories": list_categories(),
    }


@app.get("/categories/{category}/articles", response_model=SearchResponse)
def get_category_articles(
    category: str,
    request: Request,
    background_tasks: BackgroundTasks,
    skip: int = Query(0, ge=0, description="Number of articles to skip"),
    limit: int = Query(
        15, ge=1, le=100, description="Maximum number of articles to return"
    ),
    sort: str = Query("newest", description="Sort order: newest, oldest, publisher, most_covered, or relevance"),
    publishers: str | None = Query(default=None, max_length=1000),
    country: str | None = Query(default=None, max_length=16),
    date_range: str | None = Query(default=None, max_length=16),
    date_from: str | None = Query(default=None, max_length=64),
    date_to: str | None = Query(default=None, max_length=64),
    has_image: bool | None = Query(default=None),
    has_analysis: bool | None = Query(default=None),
    db: Session = Depends(get_db),
):
    check_rate_limit(
        "categories", get_client_ip(request), limit=60, window_seconds=60.0
    )
    category_cfg = get_category_config(category)
    if category_cfg is None:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown news category: {category!r}.",
        )

    filters = parse_filter_params(
        publishers=publishers,
        country=country,
        date_range=date_range,
        date_from=date_from,
        date_to=date_to,
        has_image=has_image,
        has_analysis=has_analysis,
        sort=sort,
        allow_relevance=True,
    )
    sort_mode = filters["sort"]

    cache_key = f"category:{category_cfg.id}"
    rss_url = build_category_rss_url(category_cfg)
    all_items, from_cache, is_stale, _, _ = _get_feed_items_swr(
        cache_key,
        rss_url,
        background_tasks,
        filter_fn=lambda items: filter_category_articles(category_cfg, items),
        direct_rss_feeds=category_cfg.direct_rss_feeds,
        feed_configs=get_category_feeds(category_cfg.id),
    )

    available_publishers, available_countries = collect_available_facets(all_items)
    analyzed_links = (
        _get_analyzed_canonical_links(db, all_items)
        if filters["has_analysis"]
        else None
    )
    cov_pool = (
        _get_coverage_pool(extra_items=all_items)
        if sort_mode == "most_covered"
        else None
    )
    ordered_items = apply_filters_and_sort(
        all_items,
        filters,
        analyzed_links=analyzed_links,
        coverage_pool=cov_pool,
        relevance_score_fn=lambda item: score_category_article(category_cfg, item),
    )

    page_items = _overlay_cached_images(ordered_items[skip : skip + limit])
    _schedule_rss_image_enrichment(background_tasks, db, page_items, ordered_items)

    return {
        "query": category_cfg.name,
        "category": category_cfg.id,
        "sort": sort_mode,
        "new_articles_saved": 0,
        "total_articles": len(ordered_items),
        "skip": skip,
        "limit": limit,
        "articles": page_items,
        "stale": is_stale,
        "cached": from_cache,
        "available_publishers": available_publishers,
        "available_countries": available_countries,
        "filters_applied": _serialize_filters_applied(filters),
    }


_SEARCH_STOPWORDS = frozenset(
    {"the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "has", "have", "about", "into", "over"}
)


def _match_cached_direct_articles(
    query: str,
    max_results: int = 30,
    *,
    corpus_items: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Find relevant articles already cached in memory across direct feeds, tolerating small typos."""
    raw_tokens = re.findall(r"[a-z0-9]+", (query or "").lower())
    meaningful = [t for t in raw_tokens if len(t) >= 2 and t not in _SEARCH_STOPWORDS]
    if not meaningful:
        meaningful = [t for t in raw_tokens if t]
    if not meaningful:
        return []

    unique_tokens = list(dict.fromkeys(meaningful))[:6]
    required_hits = len(unique_tokens) if len(unique_tokens) <= 3 else max(2, (len(unique_tokens) * 2 + 2) // 3)

    all_cached = (
        corpus_items
        if corpus_items is not None
        else _rss_feed_store.get_items_for_feeds([f.id for f in DIRECT_FEED_REGISTRY])
    )
    if not all_cached:
        return []

    scored: list[tuple[float, float, dict[str, Any]]] = []
    seen_canonicals: set[str] = set()
    for item in all_cached:
        link = (item.get("link") or "").strip()
        if not link:
            continue
        canonical = canonicalize_article_url(link) or link
        if canonical in seen_canonicals:
            continue
        title_words = set(re.findall(r"[a-z0-9]+", (item.get("title") or "").lower()))
        snippet_words = set(re.findall(r"[a-z0-9]+", (item.get("content") or "")[:400].lower()))
        hits = 0
        score = 0.0
        for tok in unique_tokens:
            if tok in title_words:
                hits += 1
                score += 3.0
            elif tok in snippet_words:
                hits += 1
                score += 1.0
            elif fuzzy_token_matches_words(tok, title_words):
                hits += 1
                score += 2.0
            elif fuzzy_token_matches_words(tok, snippet_words):
                hits += 1
                score += 0.7
        if hits < required_hits:
            continue
        seen_canonicals.add(canonical)
        scored.append((score, _published_sort_timestamp(item.get("published")), item))

    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [row[2] for row in scored[:max_results]]


def _build_bing_news_rss_url(query: str) -> str:
    return f"https://www.bing.com/news/search?q={quote(query)}&format=rss&setlang=en"


def _merge_search_item_lists(*lists: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen_canonicals: set[str] = set()
    seen_headlines: set[str] = set()
    for items in lists:
        for item in items:
            link = (item.get("link") or "").strip()
            if not link:
                continue
            canonical = canonicalize_article_url(link) or link
            if canonical in seen_canonicals:
                continue
            norm_title = normalize_headline_for_dedup(item.get("title") or "")
            if norm_title and norm_title in seen_headlines:
                continue
            seen_canonicals.add(canonical)
            if norm_title:
                seen_headlines.add(norm_title)
            merged.append(item)
    return merged


def _fetch_keyword_search_with_correction(
    query: str,
) -> tuple[list[dict[str, Any]], float, float, bool, str | None]:
    """Fetch typo-tolerant keyword search results using Bing News RSS + cached direct feeds."""
    all_cached = _rss_feed_store.get_items_for_feeds([f.id for f in DIRECT_FEED_REGISTRY])
    suggested = suggest_corrected_query(query, all_cached)
    used_correction: str | None = None

    bing_items: list[dict[str, Any]] = []
    corrected_bing_items: list[dict[str, Any]] = []
    req_ms = 0.0
    parse_ms = 0.0

    # When a clear typo is detected (e.g. "modih" -> "modi"), fetch the corrected query too.
    bing_feed, req_ms, parse_ms = _fetch_and_parse_rss(_build_bing_news_rss_url(query))
    bing_entries = list(_entry_get(bing_feed, "entries", []) or [])
    if bing_entries:
        bing_items = _prepare_rss_articles(bing_entries)

    if suggested:
        c_feed, c_req_ms, c_parse_ms = _fetch_and_parse_rss(_build_bing_news_rss_url(suggested))
        c_entries = list(_entry_get(c_feed, "entries", []) or [])
        req_ms = max(req_ms, c_req_ms)
        parse_ms += c_parse_ms
        if c_entries:
            corrected_bing_items = _prepare_rss_articles(c_entries)
            # Only surface the correction when it actually produced more/better coverage.
            if len(bing_items) < 5 or len(corrected_bing_items) > len(bing_items):
                used_correction = suggested

    direct_matches = _match_cached_direct_articles(query, corpus_items=all_cached)
    corrected_direct = (
        _match_cached_direct_articles(suggested, corpus_items=all_cached)
        if suggested
        else []
    )
    if suggested and corrected_direct and not used_correction:
        if len(bing_items) < 5:
            used_correction = suggested

    merged = _merge_search_item_lists(
        corrected_direct if used_correction else direct_matches,
        direct_matches if used_correction else corrected_direct,
        corrected_bing_items if used_correction else bing_items,
        bing_items if used_correction else corrected_bing_items,
    )

    if merged:
        merged.sort(
            key=lambda item: _published_sort_timestamp(item.get("published")),
            reverse=True,
        )
        return merged, req_ms, parse_ms, True, used_correction

    # Fallback to Google News RSS (using corrected query if available) only when nothing matched.
    fallback_query = suggested or query
    gnews_url = f"https://news.google.com/rss/search?q={quote(fallback_query)}"
    g_feed, g_req_ms, g_parse_ms = _fetch_and_parse_rss(gnews_url)
    g_entries = list(_entry_get(g_feed, "entries", []) or [])
    g_bozo = bool(_entry_get(g_feed, "bozo", False))
    total_req_ms = max(req_ms, g_req_ms)
    total_parse_ms = parse_ms + g_parse_ms
    if g_bozo and not g_entries:
        return [], total_req_ms, total_parse_ms, False, None
    return (
        _prepare_rss_articles(g_entries),
        total_req_ms,
        total_parse_ms,
        True,
        suggested if suggested else None,
    )


def _fetch_keyword_search_items(query: str) -> tuple[list[dict[str, Any]], float, float, bool]:
    """Backwards-compatible 4-tuple wrapper around _fetch_keyword_search_with_correction."""
    items, req_ms, parse_ms, ok, _corrected = _fetch_keyword_search_with_correction(query)
    return items, req_ms, parse_ms, ok


_search_corrections_cache: dict[str, str | None] = {}
_search_corrections_lock = threading.Lock()


def _refresh_keyword_search_sync(cache_key: str, query: str) -> tuple[bool, float, float]:
    try:
        items, req_ms, parse_ms, ok, corrected = _fetch_keyword_search_with_correction(query)
        if not ok:
            _rss_feed_cache.mark_refresh_failed(cache_key, "Keyword search RSS failed")
            return False, req_ms, parse_ms
        _rss_feed_cache.set_items(cache_key, items)
        with _search_corrections_lock:
            if len(_search_corrections_cache) >= _RSS_CACHE_MAX_SIZE * 2:
                _search_corrections_cache.clear()
            _search_corrections_cache[cache_key] = corrected
        missing_links = [
            item["link"]
            for item in items
            if not item.get("img_url")
            and isinstance(item.get("link"), str)
            and not is_negatively_cached(item["link"])
        ][:20]
        if missing_links:
            _rss_image_executor.submit(_enrich_rss_images, None, missing_links)
        return True, req_ms, parse_ms
    except Exception as exc:
        logger.warning("Unexpected keyword search refresh failure for %r: %s", query, exc)
        _rss_feed_cache.mark_refresh_failed(cache_key, str(exc))
        return False, 0.0, 0.0


def _search_news_swr(
    cache_key: str,
    query: str,
    background_tasks: BackgroundTasks,
) -> tuple[list[dict[str, Any]], bool, bool, float, float]:
    """Return SWR keyword search results preferring real publisher URLs and native images."""
    lookup = _rss_feed_cache.get(cache_key)
    if lookup is not None and lookup.items:
        if lookup.refresh_needed and _rss_feed_cache.try_start_refresh(cache_key):
            background_tasks.add_task(_refresh_keyword_search_sync, cache_key, query)
        return lookup.items, True, lookup.is_stale, 0.0, 0.0

    with _get_cold_fetch_lock(cache_key):
        again = _rss_feed_cache.get(cache_key)
        if again is not None and again.items:
            return again.items, True, again.is_stale, 0.0, 0.0

        ok, req_ms, parse_ms = _refresh_keyword_search_sync(cache_key, query)
        after = _rss_feed_cache.get(cache_key)
        if after is not None and after.items:
            return after.items, False, (not ok), req_ms, parse_ms
        return [], False, (not ok), req_ms, parse_ms


@app.get("/search", response_model=SearchResponse)
def search(
    request: Request,
    background_tasks: BackgroundTasks,
    query: str = Query(
        ..., min_length=1, max_length=200, description="Search query string"
    ),
    skip: int = Query(0, ge=0, description="Number of articles to skip"),
    limit: int = Query(
        20, ge=1, le=100, description="Maximum number of articles to return"
    ),
    publishers: str | None = Query(default=None, max_length=1000),
    country: str | None = Query(default=None, max_length=16),
    date_range: str | None = Query(default=None, max_length=16),
    date_from: str | None = Query(default=None, max_length=64),
    date_to: str | None = Query(default=None, max_length=64),
    has_image: bool | None = Query(default=None),
    has_analysis: bool | None = Query(default=None),
    sort: str = Query("newest", description="Sort order"),
    db: Session = Depends(get_db),
):
    check_rate_limit("search", get_client_ip(request), limit=60, window_seconds=60.0)
    t_total0 = time.perf_counter()
    cleaned_query = query.strip()
    if not cleaned_query:
        raise HTTPException(
            status_code=422, detail="Query parameter must not be empty or whitespace."
        )
    filters = parse_filter_params(
        publishers=publishers,
        country=country,
        date_range=date_range,
        date_from=date_from,
        date_to=date_to,
        has_image=has_image,
        has_analysis=has_analysis,
        sort=sort,
        allow_relevance=True,
    )

    cache_key = f"query:{cleaned_query.lower()}"
    if (
        _USE_DIRECT_PUBLISHER_FEEDS
        and getattr(feedparser.parse, "__module__", "") == "feedparser.api"
    ):
        all_items, from_cache, is_stale, rss_request_ms, rss_parse_ms = _search_news_swr(
            cache_key, cleaned_query, background_tasks
        )
    else:
        rss_url = f"https://news.google.com/rss/search?q={quote(cleaned_query)}"
        all_items, from_cache, is_stale, rss_request_ms, rss_parse_ms = _get_feed_items_swr(
            cache_key, rss_url, background_tasks
        )

    if all_items or not is_stale:
        available_publishers, available_countries = collect_available_facets(all_items)
        query_lower_tokens = [
            tok for tok in re.findall(r"[a-z0-9]+", cleaned_query.lower()) if len(tok) >= 2
        ]

        def _search_rel(item: dict[str, Any]) -> int:
            t_low = (item.get("title") or "").lower()
            c_low = (item.get("content") or "").lower()
            return sum((3 if tok in t_low else 0) + (1 if tok in c_low else 0) for tok in query_lower_tokens)

        if has_active_filters(filters):
            analyzed_links = (
                _get_analyzed_canonical_links(db, all_items)
                if filters["has_analysis"]
                else None
            )
            cov_pool = (
                _get_coverage_pool(extra_items=all_items)
                if filters["sort"] == "most_covered"
                else None
            )
            filtered_items = apply_filters_and_sort(
                all_items,
                filters,
                analyzed_links=analyzed_links,
                coverage_pool=cov_pool,
                relevance_score_fn=_search_rel,
            )
        else:
            filtered_items = all_items

        page_items = _overlay_cached_images(filtered_items[skip : skip + limit])
        _schedule_rss_image_enrichment(background_tasks, db, page_items, filtered_items)
        total_ms = (time.perf_counter() - t_total0) * 1000.0
        logger.info(
            "SEARCH_PROFILE query=%r skip=%d limit=%d cache_hit=%s stale=%s total=%d | "
            "rss_request_ms=%.1f rss_parse_ms=%.1f total_ms=%.1f",
            cleaned_query,
            skip,
            limit,
            from_cache,
            is_stale,
            len(filtered_items),
            rss_request_ms,
            rss_parse_ms,
            total_ms,
        )
        with _search_corrections_lock:
            corrected_query = _search_corrections_cache.get(cache_key)
        return {
            "query": cleaned_query,
            "new_articles_saved": 0,
            "total_articles": len(filtered_items),
            "skip": skip,
            "limit": limit,
            "articles": page_items,
            "stale": is_stale,
            "cached": from_cache,
            "sort": filters["sort"],
            "available_publishers": available_publishers,
            "available_countries": available_countries,
            "filters_applied": _serialize_filters_applied(filters),
            "corrected_query": corrected_query,
        }

    # Resilience fallback: if RSS fails and cache is cold, fall back to saved DB articles.
    escaped_query = (
        cleaned_query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    search_pattern = f"%{escaped_query}%"

    try:
        filter_expr = or_(
            Articles.title.ilike(search_pattern, escape="\\"),
            Articles.content.ilike(search_pattern, escape="\\"),
        )
        total_count_col = func.count().over().label("total_count")

        rows = (
            db.query(Articles, total_count_col)
            .filter(filter_expr)
            .order_by(*_build_published_order_by(db))
            .offset(skip)
            .limit(limit)
            .all()
        )
        articles = [row[0] for row in rows]
        if rows:
            total_articles = int(rows[0][1])
        elif skip > 0:
            total_articles = db.query(Articles).filter(filter_expr).count()
        else:
            total_articles = 0
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception(
            "Database fallback error while querying articles for query=%r",
            cleaned_query,
        )
        raise HTTPException(
            status_code=500, detail="Database error while retrieving articles."
        ) from exc

    return {
        "query": cleaned_query,
        "new_articles_saved": 0,
        "total_articles": total_articles,
        "skip": skip,
        "limit": limit,
        "articles": articles,
        "stale": True,
        "cached": False,
    }


@app.get("/articles/images", response_model=ArticleImagesResponse)
def get_article_images(
    request: Request,
    ids: str | None = Query(
        default=None, max_length=2000, description="Comma-separated article IDs"
    ),
    links: list[str] | None = Query(
        default=None, description="Article URLs to check for enriched images"
    ),
    db: Session = Depends(get_db),
):
    check_rate_limit(
        "article_images", get_client_ip(request), limit=120, window_seconds=60.0
    )
    images_by_id: dict[str, str] = {}
    images_by_link: dict[str, str] = {}
    pending_links: list[str] = []
    failed_links: list[str] = []

    if not ids and not links:
        raise HTTPException(
            status_code=422,
            detail="Provide article ids or links.",
        )

    if ids:
        raw_parts = [part.strip() for part in ids.split(",") if part.strip()]
        if not raw_parts or len(raw_parts) > 100:
            raise HTTPException(
                status_code=422,
                detail="Provide between 1 and 100 comma-separated article IDs.",
            )
        try:
            article_ids = list(dict.fromkeys(int(part) for part in raw_parts))
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail="Article IDs must be valid integers."
            ) from exc
        if any(aid <= 0 for aid in article_ids):
            raise HTTPException(
                status_code=422, detail="Article IDs must be positive integers."
            )
        try:
            rows = (
                db.query(Articles.id, Articles.img_url)
                .filter(Articles.id.in_(article_ids), Articles.img_url.isnot(None))
                .all()
            )
        except SQLAlchemyError as exc:
            db.rollback()
            logger.exception("Database error while loading article images")
            raise HTTPException(
                status_code=500, detail="Database error while loading article images."
            ) from exc
        images_by_id = {
            str(row.id): row.img_url
            for row in rows
            if row.id is not None and row.img_url
        }

    if links:
        cleaned_links = [
            item.strip()
            for item in links
            if isinstance(item, str) and item.strip() and len(item.strip()) <= 2048
        ][:100]
        if cleaned_links:
            images_by_link = _rss_image_cache.get_many(cleaned_links)
            missing_db_links = [l for l in cleaned_links if l not in images_by_link]
            if missing_db_links:
                canonical_to_raw: dict[str, list[str]] = {}
                query_links: list[str] = []
                for raw_link in missing_db_links:
                    query_links.append(raw_link)
                    canonical = canonicalize_article_url(raw_link)
                    if canonical and canonical != raw_link:
                        query_links.append(canonical)
                        canonical_to_raw.setdefault(canonical, []).append(raw_link)
                unique_query_links = list(dict.fromkeys(query_links))
                try:
                    db_rows = (
                        db.query(Articles.link, Articles.img_url)
                        .filter(
                            Articles.link.in_(unique_query_links),
                            Articles.img_url.isnot(None),
                        )
                        .all()
                    )
                    missing_set = set(missing_db_links)
                    for row in db_rows:
                        if not row.link or not row.img_url:
                            continue
                        if row.link in missing_set:
                            images_by_link[row.link] = row.img_url
                        for raw_link in canonical_to_raw.get(row.link, ()):
                            images_by_link.setdefault(raw_link, row.img_url)
                except SQLAlchemyError:
                    db.rollback()
                    logger.debug("Skipped DB link image check", exc_info=True)

            still_missing = [l for l in cleaned_links if l not in images_by_link]
            if still_missing:
                in_flight = _rss_image_cache.get_in_flight(still_missing)
                for raw_link in still_missing:
                    if raw_link in in_flight:
                        pending_links.append(raw_link)
                    elif is_negatively_cached(raw_link):
                        failed_links.append(raw_link)

    return {
        "images": images_by_id,
        "images_by_link": images_by_link,
        "pending_links": pending_links,
        "failed_links": failed_links,
    }


def _serialize_analysis(record: ArticleAnalysis, cached: bool) -> dict[str, Any]:
    try:
        indicators = json.loads(record.key_indicators or "[]")
        if not isinstance(indicators, list):
            indicators = []
    except json.JSONDecodeError:
        indicators = []

    status_val = record.status or "completed"
    is_political = (
        bool(record.bias_leaning and record.bias_leaning_score is not None)
        if status_val == "completed"
        else None
    )

    return {
        "article_id": record.article_id,
        "status": status_val,
        "summary": record.summary,
        "is_political": is_political,
        "bias_leaning": record.bias_leaning,
        "bias_leaning_score": record.bias_leaning_score,
        "bias_score": record.bias_score,
        "bias_explanation": record.bias_explanation,
        "key_indicators": indicators,
        "analysis_source": record.analysis_source,
        "analysis_version": record.analysis_version or ANALYSIS_VERSION,
        "model_name": record.model_name,
        "error_message": record.error_message,
        "cached": cached,
    }


_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_ENV_KEY_PREFIX_RE = re.compile(
    r"^(?:GEMINI_API_KEY|GOOGLE_API_KEY)\s*=\s*", re.IGNORECASE
)


def _clean_google_api_key(raw_key: str | None) -> str:
    """Normalize a pasted Google API key and reject whitespace/control characters."""
    cleaned = (raw_key or "").strip()
    cleaned = _ENV_KEY_PREFIX_RE.sub("", cleaned).strip()
    if (
        len(cleaned) >= 2
        and cleaned[0] == cleaned[-1]
        and cleaned[0] in ('"', "'", "`")
    ):
        cleaned = cleaned[1:-1].strip()
    if not cleaned or len(cleaned) < 10 or len(cleaned) > 256:
        raise HTTPException(
            status_code=422, detail="Please enter a valid Google API key."
        )
    if any(ord(ch) < 33 or ord(ch) > 126 for ch in cleaned):
        raise HTTPException(
            status_code=422,
            detail="Google API key must not contain spaces or special control characters.",
        )
    return cleaned


def _serialize_user(user: User) -> dict[str, Any]:
    raw_key = decrypt_api_key(user.google_api_key) or ""
    hint = f"••••{raw_key[-4:]}" if len(raw_key) >= 4 else None
    return {
        "id": user.id,
        "name": user.name or user.email.split("@", 1)[0],
        "email": user.email,
        "has_google_api_key": bool(raw_key),
        "google_api_key_hint": hint,
    }


@app.post(
    "/auth/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED
)
def signup(payload: SignupRequest, request: Request, db: Session = Depends(get_db)):
    check_rate_limit("signup", get_client_ip(request), limit=5, window_seconds=60.0)
    email = payload.email.strip().lower()
    if not _EMAIL_PATTERN.match(email):
        raise HTTPException(
            status_code=422, detail="Please enter a valid email address."
        )

    display_name = payload.name.strip() or email.split("@", 1)[0]
    password = payload.password
    if len(password.strip()) < 8:
        raise HTTPException(
            status_code=422, detail="Password must be at least 8 characters long."
        )

    try:
        User.__table__.create(bind=db.get_bind(), checkfirst=True)
        existing = db.query(User).filter(User.email == email).first()
        if existing is not None:
            raise HTTPException(
                status_code=409, detail="An account with this email already exists."
            )

        user = User(
            name=display_name,
            email=email,
            password_hash=hash_password(password),
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    except HTTPException:
        raise
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="An account with this email already exists."
        ) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error during user signup")
        raise HTTPException(
            status_code=500, detail="Database error while creating account."
        ) from exc

    token = create_access_token(user_id=user.id, email=user.email)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": _serialize_user(user),
    }


@app.post("/auth/login", response_model=AuthResponse)
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)):
    client_ip = get_client_ip(request)
    check_rate_limit("login_ip", client_ip, limit=10, window_seconds=60.0)
    email = payload.email.strip().lower()
    if not _EMAIL_PATTERN.match(email):
        raise HTTPException(
            status_code=422, detail="Please enter a valid email address."
        )
    check_rate_limit("login_email", email, limit=8, window_seconds=60.0)

    try:
        User.__table__.create(bind=db.get_bind(), checkfirst=True)
        user = db.query(User).filter(User.email == email).first()
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error during user login")
        raise HTTPException(
            status_code=500, detail="Database error while signing in."
        ) from exc

    if user is None:
        verify_dummy_password(payload.password)
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    token = create_access_token(user_id=user.id, email=user.email)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": _serialize_user(user),
    }


@app.get("/auth/config", response_model=AuthConfigResponse)
def get_auth_config():
    client_id = get_google_oauth_client_id()
    return {
        "google_client_id": client_id or None,
        "google_login_enabled": bool(client_id),
    }


@app.post("/auth/google", response_model=AuthResponse)
def google_auth(
    payload: GoogleAuthRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    check_rate_limit(
        "google_auth", get_client_ip(request), limit=15, window_seconds=60.0
    )

    try:
        google_profile = verify_google_auth_tokens(
            credential=payload.credential,
            access_token=payload.access_token,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    email = google_profile["email"]
    if not _EMAIL_PATTERN.match(email):
        raise HTTPException(
            status_code=422, detail="Google account returned an invalid email."
        )
    display_name = google_profile["name"] or email.split("@", 1)[0]

    try:
        User.__table__.create(bind=db.get_bind(), checkfirst=True)
        user = db.query(User).filter(User.email == email).first()
        if user is None:
            user = User(
                name=display_name,
                email=email,
                password_hash=_OAUTH_NO_PASSWORD_MARKER,
            )
            db.add(user)
            db.commit()
            db.refresh(user)
        elif not user.name and display_name:
            user.name = display_name
            db.commit()
            db.refresh(user)
    except IntegrityError:
        db.rollback()
        user = db.query(User).filter(User.email == email).first()
        if user is None:
            raise HTTPException(
                status_code=500, detail="Database error during Google sign-in."
            )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error during Google sign-in")
        raise HTTPException(
            status_code=500, detail="Database error during Google sign-in."
        ) from exc

    token = create_access_token(user_id=user.id, email=user.email)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": _serialize_user(user),
    }


@app.get("/auth/me", response_model=UserResponse)
def get_me(current_user: User = Depends(get_current_user)):
    return _serialize_user(current_user)


@app.put("/auth/api-key", response_model=UserResponse)
def update_api_key(
    payload: ApiKeyUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    check_rate_limit("api_key", str(current_user.id), limit=15, window_seconds=60.0)
    cleaned_key = _clean_google_api_key(payload.google_api_key)

    try:
        current_user.google_api_key = encrypt_api_key(cleaned_key)
        db.commit()
        db.refresh(current_user)
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception(
            "Database error saving Google API key for user id=%s", current_user.id
        )
        raise HTTPException(
            status_code=500, detail="Database error while saving API key."
        ) from exc

    return _serialize_user(current_user)


@app.delete("/auth/api-key", response_model=UserResponse)
def remove_api_key(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    check_rate_limit("api_key", str(current_user.id), limit=15, window_seconds=60.0)
    try:
        current_user.google_api_key = None
        db.commit()
        db.refresh(current_user)
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception(
            "Database error removing Google API key for user id=%s", current_user.id
        )
        raise HTTPException(
            status_code=500, detail="Database error while removing API key."
        ) from exc

    return _serialize_user(current_user)


_ensured_analysis_binds: set[int] = set()
_analysis_table_lock = threading.Lock()
_active_analysis_jobs: set[int] = set()
_analysis_jobs_lock = threading.Lock()


def _ensure_analysis_table_once(db: Session) -> None:
    bind = db.get_bind()
    bind_id = id(bind)
    if bind_id in _ensured_analysis_binds:
        return
    with _analysis_table_lock:
        if bind_id in _ensured_analysis_binds:
            return
        ArticleAnalysis.__table__.create(bind=bind, checkfirst=True)
        _ensured_analysis_binds.add(bind_id)


def _require_user_api_key(current_user: User) -> str:
    user_api_key = decrypt_api_key(current_user.google_api_key) or ""
    if not user_api_key:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No Google API key configured for your account. Add your Google API key in your profile menu to analyze articles.",
        )
    try:
        return _clean_google_api_key(user_api_key)
    except HTTPException as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Saved Google API key format is invalid. Please re-save a clean API key in your profile menu.",
        ) from exc


def _get_or_create_article_on_demand(
    db: Session, payload: ArticleAnalyzeRequest
) -> Articles:
    raw_link = payload.link.strip()
    if not is_valid_public_image_url(raw_link):
        raise HTTPException(
            status_code=422,
            detail="Please provide a valid public HTTP/HTTPS article link.",
        )

    canonical_link = canonicalize_article_url(raw_link) or raw_link
    lookup_links = list(dict.fromkeys([raw_link, canonical_link]))
    safe_img = _normalize_image_url(payload.img_url) if payload.img_url else None
    normalized_published = (
        _normalize_published_date({"published": payload.published})
        if payload.published
        else None
    )

    existing = db.query(Articles).filter(Articles.link.in_(lookup_links)).first()
    if existing is not None:
        updated = False
        if safe_img and not existing.img_url:
            existing.img_url = safe_img
            updated = True
        if payload.content and not existing.content:
            existing.content = payload.content
            updated = True
        if updated:
            db.commit()
            db.refresh(existing)
        return existing

    stored_link = canonical_link if len(canonical_link) <= 2048 else raw_link
    article = Articles(
        title=(payload.title or "").strip(),
        link=stored_link,
        published=normalized_published,
        content=payload.content or "",
        img_url=safe_img or _rss_image_cache.get_many([raw_link]).get(raw_link),
    )
    try:
        db.add(article)
        db.commit()
        db.refresh(article)
        return article
    except IntegrityError:
        db.rollback()
        concurrent = db.query(Articles).filter(Articles.link.in_(lookup_links)).first()
        if concurrent is not None:
            return concurrent
        raise HTTPException(
            status_code=500, detail="Database error while storing article."
        )


def _run_article_analysis_job(
    session_factory: sessionmaker,
    article_id: int,
    user_api_key: str,
) -> None:
    """Background worker extracting full text, running Gemini once, and saving status."""
    db = session_factory()
    try:
        article = db.query(Articles).filter(Articles.id == article_id).first()
        if article is None:
            return
        article_link = article.link
        article_title = article.title
        article_content = article.content
    except SQLAlchemyError:
        db.rollback()
        logger.exception(
            "Failed loading article id=%s for background analysis", article_id
        )
        return
    finally:
        db.close()

    t_total0 = time.perf_counter()
    try:
        t_fetch0 = time.perf_counter()
        article_text, analysis_source = fetch_article_text_for_analysis(
            article_link, article_title, article_content
        )
        fetch_text_ms = (time.perf_counter() - t_fetch0) * 1000.0

        t_gemini0 = time.perf_counter()
        result = analyze_article_with_gemini(
            title=article_title,
            article_text=article_text,
            analysis_source=analysis_source,
            api_key=user_api_key,
        )
        gemini_ms = (time.perf_counter() - t_gemini0) * 1000.0
        total_ms = (time.perf_counter() - t_total0) * 1000.0
        logger.info(
            "ANALYZE_PROFILE article_id=%s source=%s chars=%d | fetch_text_ms=%.1f gemini_ms=%.1f total_ms=%.1f",
            article_id,
            analysis_source,
            len(article_text or ""),
            fetch_text_ms,
            gemini_ms,
            total_ms,
        )

        indicators_json = json.dumps(result["key_indicators"])
        model_name = get_active_gemini_model()
        now = datetime.now(UTC)

        db = session_factory()
        try:
            if analysis_source == "full_article" and article_text:
                db_article = (
                    db.query(Articles).filter(Articles.id == article_id).first()
                )
                if db_article is not None and len(article_text) > len(
                    db_article.content or ""
                ):
                    db_article.content = article_text

            record = (
                db.query(ArticleAnalysis)
                .filter(ArticleAnalysis.article_id == article_id)
                .first()
            )
            if record is None:
                record = ArticleAnalysis(article_id=article_id)
                db.add(record)

            record.status = "completed"
            record.analysis_version = ANALYSIS_VERSION
            record.model_name = model_name
            record.error_message = None
            record.summary = result["summary"]
            record.bias_leaning = result["bias_leaning"]
            record.bias_leaning_score = result["bias_leaning_score"]
            record.bias_score = result["bias_score"]
            record.bias_explanation = result["bias_explanation"]
            record.key_indicators = indicators_json
            record.analysis_source = analysis_source
            record.updated_at = now
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            logger.exception(
                "Database error saving completed analysis for id=%s", article_id
            )
        finally:
            db.close()
    except Exception as exc:
        safe_msg = format_safe_public_error(exc, "Failed to generate AI analysis.")
        logger.warning(
            "Background analysis failed for article id=%s: %s",
            article_id,
            scrub_sensitive_text(str(exc)),
        )
        db = session_factory()
        try:
            record = (
                db.query(ArticleAnalysis)
                .filter(ArticleAnalysis.article_id == article_id)
                .first()
            )
            if record is not None:
                record.status = "failed"
                record.error_message = safe_msg[:500]
                record.updated_at = datetime.now(UTC)
                db.commit()
        except SQLAlchemyError:
            db.rollback()
        finally:
            db.close()
    finally:
        with _analysis_jobs_lock:
            _active_analysis_jobs.discard(article_id)


def _is_pending_fresh(record: ArticleAnalysis | None) -> bool:
    if record is None or record.status != "pending":
        return False
    if record.article_id in _active_analysis_jobs:
        return True
    updated = record.updated_at
    if updated is None:
        return False
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    age_seconds = (datetime.now(UTC) - updated).total_seconds()
    return age_seconds < _PENDING_STALE_SECONDS


def _start_or_reuse_analysis(
    db: Session,
    background_tasks: BackgroundTasks,
    article: Articles,
    current_user: User,
    force: bool,
) -> JSONResponse:
    existing = (
        db.query(ArticleAnalysis)
        .filter(ArticleAnalysis.article_id == article.id)
        .first()
    )

    if (
        existing is not None
        and existing.status == "completed"
        and (existing.analysis_version or 1) == ANALYSIS_VERSION
        and existing.summary
        and not force
    ):
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=_serialize_analysis(existing, cached=True),
        )

    if _is_pending_fresh(existing):
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=_serialize_analysis(existing, cached=False),
        )

    user_api_key = _require_user_api_key(current_user)

    now = datetime.now(UTC)
    model_name = get_active_gemini_model()

    with _analysis_jobs_lock:
        if article.id in _active_analysis_jobs:
            if existing is not None:
                return JSONResponse(
                    status_code=status.HTTP_202_ACCEPTED,
                    content=_serialize_analysis(existing, cached=False),
                )
        try:
            if existing is None:
                record = ArticleAnalysis(
                    article_id=article.id,
                    status="pending",
                    analysis_version=ANALYSIS_VERSION,
                    model_name=model_name,
                    error_message=None,
                    key_indicators="[]",
                    analysis_source="rss_snippet",
                    created_at=now,
                    updated_at=now,
                )
                db.add(record)
            else:
                existing.status = "pending"
                existing.analysis_version = ANALYSIS_VERSION
                existing.model_name = model_name
                existing.error_message = None
                existing.updated_at = now
                record = existing
            db.commit()
            db.refresh(record)
        except IntegrityError:
            db.rollback()
            concurrent = (
                db.query(ArticleAnalysis)
                .filter(ArticleAnalysis.article_id == article.id)
                .first()
            )
            if concurrent is not None:
                code = (
                    status.HTTP_200_OK
                    if concurrent.status == "completed"
                    else status.HTTP_202_ACCEPTED
                )
                return JSONResponse(
                    status_code=code,
                    content=_serialize_analysis(
                        concurrent, cached=(concurrent.status == "completed")
                    ),
                )
            raise HTTPException(
                status_code=500, detail="Database error initiating analysis."
            )
        except SQLAlchemyError as exc:
            db.rollback()
            logger.exception(
                "Database error initiating analysis for article id=%s", article.id
            )
            raise HTTPException(
                status_code=500, detail="Database error initiating analysis."
            ) from exc

        _active_analysis_jobs.add(article.id)

    session_factory = sessionmaker(
        bind=db.get_bind(),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    background_tasks.add_task(
        _run_article_analysis_job, session_factory, article.id, user_api_key
    )
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=_serialize_analysis(record, cached=False),
    )


@app.post("/articles/analyze", response_model=ArticleAnalysisResponse)
def analyze_article_on_demand(
    payload: ArticleAnalyzeRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_rate_limit("analyze", str(current_user.id), limit=20, window_seconds=60.0)

    try:
        _ensure_analysis_table_once(db)
        article = _get_or_create_article_on_demand(db, payload)
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error storing article for on-demand analysis")
        raise HTTPException(
            status_code=500, detail="Database error while preparing article."
        ) from exc

    return _start_or_reuse_analysis(
        db=db,
        background_tasks=background_tasks,
        article=article,
        current_user=current_user,
        force=payload.force,
    )


@app.post("/articles/{article_id}/analyze", response_model=ArticleAnalysisResponse)
def analyze_article(
    article_id: int,
    background_tasks: BackgroundTasks,
    force: bool = Query(False, description="Bypass cached analysis and regenerate"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_rate_limit("analyze", str(current_user.id), limit=20, window_seconds=60.0)

    try:
        _ensure_analysis_table_once(db)
        article = db.query(Articles).filter(Articles.id == article_id).first()
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error loading article id=%s", article_id)
        raise HTTPException(
            status_code=500, detail="Database error while loading article."
        ) from exc

    if article is None:
        raise HTTPException(status_code=404, detail="Article not found.")

    return _start_or_reuse_analysis(
        db=db,
        background_tasks=background_tasks,
        article=article,
        current_user=current_user,
        force=force,
    )


@app.get("/articles/{article_id}/analysis", response_model=ArticleAnalysisResponse)
def get_article_analysis_status(
    article_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ = current_user
    try:
        _ensure_analysis_table_once(db)
        record = (
            db.query(ArticleAnalysis)
            .filter(ArticleAnalysis.article_id == article_id)
            .first()
        )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error loading analysis status for id=%s", article_id)
        raise HTTPException(
            status_code=500, detail="Database error while loading analysis status."
        ) from exc

    if record is None:
        raise HTTPException(status_code=404, detail="Article analysis not found.")

    return _serialize_analysis(record, cached=(record.status == "completed"))


_ensured_comparison_binds: set[int] = set()
_comparison_table_lock = threading.Lock()
_active_comparison_jobs: set[int] = set()
_comparison_jobs_lock = threading.Lock()


def _ensure_comparison_table_once(db: Session) -> None:
    bind = db.get_bind()
    bind_id = id(bind)
    if bind_id in _ensured_comparison_binds:
        return
    with _comparison_table_lock:
        if bind_id in _ensured_comparison_binds:
            return
        ArticleComparison.__table__.create(bind=bind, checkfirst=True)
        _ensured_comparison_binds.add(bind_id)


def _serialize_comparison(record: ArticleComparison, cached: bool) -> dict[str, Any]:
    try:
        compared_articles = json.loads(record.compared_articles_json or "[]")
        if not isinstance(compared_articles, list):
            compared_articles = []
    except json.JSONDecodeError:
        compared_articles = []

    try:
        comparison_data = json.loads(record.comparison_json or "{}")
        if not isinstance(comparison_data, dict):
            comparison_data = {}
    except json.JSONDecodeError:
        comparison_data = {}

    raw_hf = comparison_data.get("headline_framing")
    headline_framing = (
        raw_hf if isinstance(raw_hf, dict) else {"summary": "", "comparisons": []}
    )

    return {
        "article_id": record.article_id,
        "status": record.status or "pending",
        "comparison_version": record.comparison_version or COMPARISON_VERSION,
        "analysis_version_used": record.analysis_version_used or ANALYSIS_VERSION,
        "model_name": record.model_name,
        "error_message": record.error_message,
        "source_context_mode": record.source_context_mode or "rss_snippet",
        "compared_urls_hash": record.compared_urls_hash,
        "compared_articles": compared_articles,
        "common_facts": comparison_data.get("common_facts") or [],
        "coverage_differences": comparison_data.get("coverage_differences") or [],
        "conflicting_claims": comparison_data.get("conflicting_claims") or [],
        "headline_framing": {
            "summary": headline_framing.get("summary") or "",
            "comparisons": headline_framing.get("comparisons") or [],
        },
        "missing_context": comparison_data.get("missing_context") or [],
        "overall_comparison": comparison_data.get("overall_comparison") or "",
        "cached": cached,
    }


def _is_comparison_pending_fresh(record: ArticleComparison | None) -> bool:
    if record is None or record.status != "pending":
        return False
    if record.article_id in _active_comparison_jobs:
        return True
    updated = record.updated_at
    if updated is None:
        return False
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    return (datetime.now(UTC) - updated).total_seconds() < _PENDING_STALE_SECONDS


def _rss_search_for_comparison(query_text: str) -> list[dict[str, Any]]:
    """Query Google News RSS for event comparison, reusing _rss_query_cache when fresh."""
    cleaned = (query_text or "").strip()
    if not cleaned:
        return []
    cache_key = f"query:{cleaned.lower()}"
    lookup = _rss_query_cache.get(cache_key)
    if lookup is not None and lookup.items and lookup.is_fresh:
        return _overlay_cached_images(lookup.items)

    rss_url = f"https://news.google.com/rss/search?q={quote(cleaned)}"
    ok, _, _ = _refresh_rss_feed_sync(cache_key, rss_url, enrich_in_background=False)
    after = _rss_query_cache.get(cache_key)
    if after is not None and after.items:
        return _overlay_cached_images(after.items)
    if not ok:
        raise RuntimeError(f"RSS discovery failed for query '{cleaned}'.")
    return []


def _run_article_comparison_job(
    session_factory: sessionmaker,
    article_id: int,
    user_api_key: str,
) -> None:
    """Background worker discovering related coverage and generating AI comparison."""
    db = session_factory()
    try:
        article = db.query(Articles).filter(Articles.id == article_id).first()
        if article is None:
            return
        source_title = article.title
        source_link = article.link
        source_published = article.published
        source_content = article.content
    except SQLAlchemyError:
        db.rollback()
        logger.exception("Failed loading article id=%s for comparison", article_id)
        return
    finally:
        db.close()

    try:
        import comparison_engine as _cmp_eng

        source_text, source_depth = _cmp_eng.fetch_article_text_for_analysis(
            source_link, source_title, source_content
        )
        source_name = _extract_source_name({}, source_title or "", source_link)

        candidates = discover_related_articles(
            source_title=source_title,
            source_link=source_link,
            source_published=source_published,
            source_content=source_content or source_text,
            rss_search_fn=_rss_search_for_comparison,
            raise_on_all_failed=True,
        )

        # Read-only lookup for any already-saved Articles metadata / cached images
        existing_db_by_canonical: dict[str, dict[str, Any]] = {}
        cand_links = [
            c.get("link") for c in candidates if isinstance(c.get("link"), str)
        ]
        cached_imgs = _rss_image_cache.get_many(cand_links) if cand_links else {}
        if cand_links:
            cand_canonicals = list(
                dict.fromkeys(canonicalize_article_url(l) or l for l in cand_links)
            )
            db = session_factory()
            try:
                rows = (
                    db.query(Articles).filter(Articles.link.in_(cand_canonicals)).all()
                )
                for row in rows:
                    existing_db_by_canonical[row.link] = {
                        "content": row.content,
                        "img_url": row.img_url,
                    }
            except SQLAlchemyError:
                db.rollback()
            finally:
                db.close()

        hydrated = hydrate_compared_articles(
            candidates,
            existing_db_by_canonical=existing_db_by_canonical,
            cached_img_by_link=cached_imgs,
        )

        comparison_result = generate_cross_publisher_comparison(
            source_article={
                "title": source_title,
                "link": source_link,
                "source": source_name,
                "content_source": source_depth,
                "text_for_ai": (source_text or "")[:1400],
            },
            compared_articles=hydrated,
            api_key=user_api_key,
        )

        compared_cards = comparison_result["compared_articles"]
        urls_hash = compute_compared_urls_hash(
            source_link, [c.get("link", "") for c in compared_cards]
        )
        comparison_sections = {
            "common_facts": comparison_result["common_facts"],
            "coverage_differences": comparison_result["coverage_differences"],
            "conflicting_claims": comparison_result["conflicting_claims"],
            "headline_framing": comparison_result["headline_framing"],
            "missing_context": comparison_result["missing_context"],
            "overall_comparison": comparison_result["overall_comparison"],
        }

        now = datetime.now(UTC)
        model_name = get_active_gemini_model()

        db = session_factory()
        try:
            record = (
                db.query(ArticleComparison)
                .filter(ArticleComparison.article_id == article_id)
                .first()
            )
            if record is None:
                record = ArticleComparison(article_id=article_id)
                db.add(record)

            record.status = "completed"
            record.comparison_version = COMPARISON_VERSION
            record.analysis_version_used = ANALYSIS_VERSION
            record.model_name = model_name
            record.error_message = None
            record.source_context_mode = comparison_result["source_context_mode"]
            record.compared_urls_hash = urls_hash
            record.compared_articles_json = json.dumps(compared_cards)
            record.comparison_json = json.dumps(comparison_sections)
            record.updated_at = now
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            logger.exception(
                "Database error saving completed comparison for id=%s", article_id
            )
        finally:
            db.close()
    except Exception as exc:
        safe_msg = format_safe_public_error(
            exc, "Failed to generate cross-publisher comparison."
        )
        logger.warning(
            "Background comparison failed for article id=%s: %s",
            article_id,
            scrub_sensitive_text(str(exc)),
        )
        db = session_factory()
        try:
            record = (
                db.query(ArticleComparison)
                .filter(ArticleComparison.article_id == article_id)
                .first()
            )
            if record is not None:
                record.status = "failed"
                record.error_message = safe_msg[:500]
                record.updated_at = datetime.now(UTC)
                db.commit()
        except SQLAlchemyError:
            db.rollback()
        finally:
            db.close()
    finally:
        with _comparison_jobs_lock:
            _active_comparison_jobs.discard(article_id)


def _start_or_reuse_comparison(
    db: Session,
    background_tasks: BackgroundTasks,
    article: Articles,
    current_user: User,
    force: bool,
) -> JSONResponse:
    existing = (
        db.query(ArticleComparison)
        .filter(ArticleComparison.article_id == article.id)
        .first()
    )

    if (
        existing is not None
        and existing.status == "completed"
        and (existing.comparison_version or 1) == COMPARISON_VERSION
        and (existing.analysis_version_used or 1) == ANALYSIS_VERSION
        and not force
    ):
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=_serialize_comparison(existing, cached=True),
        )

    if _is_comparison_pending_fresh(existing):
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=_serialize_comparison(existing, cached=False),
        )

    user_api_key = _require_user_api_key(current_user)
    now = datetime.now(UTC)
    model_name = get_active_gemini_model()

    with _comparison_jobs_lock:
        if article.id in _active_comparison_jobs and existing is not None:
            return JSONResponse(
                status_code=status.HTTP_202_ACCEPTED,
                content=_serialize_comparison(existing, cached=False),
            )
        try:
            if existing is None:
                record = ArticleComparison(
                    article_id=article.id,
                    status="pending",
                    comparison_version=COMPARISON_VERSION,
                    analysis_version_used=ANALYSIS_VERSION,
                    model_name=model_name,
                    error_message=None,
                    source_context_mode="rss_snippet",
                    compared_articles_json="[]",
                    comparison_json="{}",
                    created_at=now,
                    updated_at=now,
                )
                db.add(record)
            else:
                existing.status = "pending"
                existing.comparison_version = COMPARISON_VERSION
                existing.analysis_version_used = ANALYSIS_VERSION
                existing.model_name = model_name
                existing.error_message = None
                existing.updated_at = now
                record = existing
            db.commit()
            db.refresh(record)
        except IntegrityError:
            db.rollback()
            concurrent = (
                db.query(ArticleComparison)
                .filter(ArticleComparison.article_id == article.id)
                .first()
            )
            if concurrent is not None:
                code = (
                    status.HTTP_200_OK
                    if concurrent.status == "completed"
                    else status.HTTP_202_ACCEPTED
                )
                return JSONResponse(
                    status_code=code,
                    content=_serialize_comparison(
                        concurrent, cached=(concurrent.status == "completed")
                    ),
                )
            raise HTTPException(
                status_code=500, detail="Database error initiating comparison."
            )
        except SQLAlchemyError as exc:
            db.rollback()
            logger.exception(
                "Database error initiating comparison for article id=%s", article.id
            )
            raise HTTPException(
                status_code=500, detail="Database error initiating comparison."
            ) from exc

        _active_comparison_jobs.add(article.id)

    session_factory = sessionmaker(
        bind=db.get_bind(),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    background_tasks.add_task(
        _run_article_comparison_job, session_factory, article.id, user_api_key
    )
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=_serialize_comparison(record, cached=False),
    )


@app.post("/articles/compare", response_model=ArticleComparisonResponse)
def compare_article_on_demand(
    payload: ArticleAnalyzeRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_rate_limit("compare", str(current_user.id), limit=20, window_seconds=60.0)

    try:
        _ensure_comparison_table_once(db)
        article = _get_or_create_article_on_demand(db, payload)
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error preparing article for comparison")
        raise HTTPException(
            status_code=500, detail="Database error while preparing comparison."
        ) from exc

    return _start_or_reuse_comparison(
        db=db,
        background_tasks=background_tasks,
        article=article,
        current_user=current_user,
        force=payload.force,
    )


@app.post("/articles/{article_id}/compare", response_model=ArticleComparisonResponse)
def compare_article(
    article_id: int,
    background_tasks: BackgroundTasks,
    force: bool = Query(False, description="Bypass cached comparison and regenerate"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_rate_limit("compare", str(current_user.id), limit=20, window_seconds=60.0)

    try:
        _ensure_comparison_table_once(db)
        article = db.query(Articles).filter(Articles.id == article_id).first()
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception(
            "Database error loading article id=%s for comparison", article_id
        )
        raise HTTPException(
            status_code=500, detail="Database error while loading article."
        ) from exc

    if article is None:
        raise HTTPException(status_code=404, detail="Article not found.")

    return _start_or_reuse_comparison(
        db=db,
        background_tasks=background_tasks,
        article=article,
        current_user=current_user,
        force=force,
    )


@app.get("/articles/{article_id}/comparison", response_model=ArticleComparisonResponse)
def get_article_comparison_status(
    article_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ = current_user
    try:
        _ensure_comparison_table_once(db)
        record = (
            db.query(ArticleComparison)
            .filter(ArticleComparison.article_id == article_id)
            .first()
        )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception(
            "Database error loading comparison status for id=%s", article_id
        )
        raise HTTPException(
            status_code=500, detail="Database error while loading comparison status."
        ) from exc

    if record is None:
        raise HTTPException(status_code=404, detail="Article comparison not found.")

    return _serialize_comparison(record, cached=(record.status == "completed"))


_ensured_fact_check_binds: set[int] = set()
_fact_check_table_lock = threading.Lock()
_active_fact_check_jobs: set[int] = set()
_fact_check_jobs_lock = threading.Lock()


def _ensure_fact_check_table_once(db: Session) -> None:
    bind = db.get_bind()
    bind_id = id(bind)
    if bind_id in _ensured_fact_check_binds:
        return
    with _fact_check_table_lock:
        if bind_id in _ensured_fact_check_binds:
            return
        ArticleFactCheck.__table__.create(bind=bind, checkfirst=True)
        _ensured_fact_check_binds.add(bind_id)


def _serialize_fact_check(record: ArticleFactCheck, cached: bool) -> dict[str, Any]:
    try:
        claims = json.loads(record.claims_json or "[]")
        if not isinstance(claims, list):
            claims = []
    except json.JSONDecodeError:
        claims = []

    try:
        sources = json.loads(record.sources_json or "[]")
        if not isinstance(sources, list):
            sources = []
    except json.JSONDecodeError:
        sources = []

    return {
        "article_id": record.article_id,
        "status": record.status or "pending",
        "fact_check_version": record.fact_check_version or FACT_CHECK_VERSION,
        "model_name": record.model_name,
        "error_message": record.error_message,
        "claims": claims,
        "sources": sources,
        "overall_summary": record.overall_summary or "",
        "coverage_note": record.coverage_note or "",
        "source_context_mode": record.source_context_mode or "rss_snippet",
        "cached": cached,
    }


def _is_fact_check_pending_fresh(record: ArticleFactCheck | None) -> bool:
    if record is None or record.status != "pending":
        return False
    if record.article_id in _active_fact_check_jobs:
        return True
    updated = record.updated_at
    if updated is None:
        return False
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    return (datetime.now(UTC) - updated).total_seconds() < _PENDING_STALE_SECONDS


def _run_article_fact_check_job(
    session_factory: sessionmaker,
    article_id: int,
    user_api_key: str,
) -> None:
    """Background worker extracting verifiable claims, discovering RSS evidence, and checking accuracy."""
    db = session_factory()
    try:
        article = db.query(Articles).filter(Articles.id == article_id).first()
        if article is None:
            return
        source_title = article.title
        source_link = article.link
        source_published = article.published
        source_content = article.content
    except SQLAlchemyError:
        db.rollback()
        logger.exception("Failed loading article id=%s for fact-check", article_id)
        return
    finally:
        db.close()

    try:
        import fact_check_engine as _fc_eng

        source_text, source_depth = _fc_eng.fetch_article_text_for_analysis(
            source_link, source_title, source_content
        )

        claims = extract_verifiable_claims(
            title=source_title,
            article_text=source_text,
            analysis_source=source_depth,
            api_key=user_api_key,
        )

        def _lookup_existing_articles(links: list[str]) -> dict[str, dict[str, Any]]:
            canonicals = list(
                dict.fromkeys(canonicalize_article_url(l) or l for l in links if l)
            )
            if not canonicals:
                return {}
            lookup_db = session_factory()
            found: dict[str, dict[str, Any]] = {}
            try:
                rows = (
                    lookup_db.query(Articles)
                    .filter(Articles.link.in_(canonicals))
                    .all()
                )
                for row in rows:
                    found[row.link] = {"content": row.content, "img_url": row.img_url}
            except SQLAlchemyError:
                lookup_db.rollback()
            finally:
                lookup_db.close()
            return found

        evidence_sources = discover_evidence_for_claims(
            source_title=source_title,
            source_link=source_link,
            source_published=source_published,
            claims=claims,
            rss_search_fn=_rss_search_for_comparison,
            db_lookup_fn=_lookup_existing_articles,
            raise_on_all_failed=True,
        )

        fc_result = verify_claims_against_evidence(
            title=source_title,
            analysis_source=source_depth,
            claims=claims,
            evidence_sources=evidence_sources,
            api_key=user_api_key,
        )

        now = datetime.now(UTC)
        model_name = get_active_gemini_model()

        db = session_factory()
        try:
            record = (
                db.query(ArticleFactCheck)
                .filter(ArticleFactCheck.article_id == article_id)
                .first()
            )
            if record is None:
                record = ArticleFactCheck(article_id=article_id)
                db.add(record)

            record.status = "completed"
            record.fact_check_version = FACT_CHECK_VERSION
            record.model_name = model_name
            record.error_message = None
            record.claims_json = json.dumps(fc_result["claims"])
            record.sources_json = json.dumps(fc_result["sources"])
            record.overall_summary = fc_result["overall_summary"]
            record.coverage_note = fc_result["coverage_note"]
            record.source_context_mode = fc_result["source_context_mode"]
            record.updated_at = now
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            logger.exception(
                "Database error saving completed fact-check for id=%s", article_id
            )
        finally:
            db.close()
    except Exception as exc:
        safe_msg = format_safe_public_error(exc, "Failed to generate AI fact-check.")
        logger.warning(
            "Background fact-check failed for article id=%s: %s",
            article_id,
            scrub_sensitive_text(str(exc)),
        )
        db = session_factory()
        try:
            record = (
                db.query(ArticleFactCheck)
                .filter(ArticleFactCheck.article_id == article_id)
                .first()
            )
            if record is not None:
                record.status = "failed"
                record.error_message = safe_msg[:500]
                record.updated_at = datetime.now(UTC)
                db.commit()
        except SQLAlchemyError:
            db.rollback()
        finally:
            db.close()
    finally:
        with _fact_check_jobs_lock:
            _active_fact_check_jobs.discard(article_id)


def _start_or_reuse_fact_check(
    db: Session,
    background_tasks: BackgroundTasks,
    article: Articles,
    current_user: User,
    force: bool,
) -> JSONResponse:
    existing = (
        db.query(ArticleFactCheck)
        .filter(ArticleFactCheck.article_id == article.id)
        .first()
    )

    if (
        existing is not None
        and existing.status == "completed"
        and (existing.fact_check_version or 1) == FACT_CHECK_VERSION
        and not force
    ):
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=_serialize_fact_check(existing, cached=True),
        )

    if _is_fact_check_pending_fresh(existing):
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=_serialize_fact_check(existing, cached=False),
        )

    user_api_key = _require_user_api_key(current_user)
    now = datetime.now(UTC)
    model_name = get_active_gemini_model()

    with _fact_check_jobs_lock:
        if article.id in _active_fact_check_jobs and existing is not None:
            return JSONResponse(
                status_code=status.HTTP_202_ACCEPTED,
                content=_serialize_fact_check(existing, cached=False),
            )
        try:
            if existing is None:
                record = ArticleFactCheck(
                    article_id=article.id,
                    status="pending",
                    fact_check_version=FACT_CHECK_VERSION,
                    model_name=model_name,
                    error_message=None,
                    claims_json="[]",
                    sources_json="[]",
                    overall_summary="",
                    coverage_note="",
                    source_context_mode="rss_snippet",
                    created_at=now,
                    updated_at=now,
                )
                db.add(record)
            else:
                existing.status = "pending"
                existing.fact_check_version = FACT_CHECK_VERSION
                existing.model_name = model_name
                existing.error_message = None
                existing.updated_at = now
                record = existing
            db.commit()
            db.refresh(record)
        except IntegrityError:
            db.rollback()
            concurrent = (
                db.query(ArticleFactCheck)
                .filter(ArticleFactCheck.article_id == article.id)
                .first()
            )
            if concurrent is not None:
                code = (
                    status.HTTP_200_OK
                    if concurrent.status == "completed"
                    else status.HTTP_202_ACCEPTED
                )
                return JSONResponse(
                    status_code=code,
                    content=_serialize_fact_check(
                        concurrent, cached=(concurrent.status == "completed")
                    ),
                )
            raise HTTPException(
                status_code=500, detail="Database error initiating fact-check."
            )
        except SQLAlchemyError as exc:
            db.rollback()
            logger.exception(
                "Database error initiating fact-check for article id=%s", article.id
            )
            raise HTTPException(
                status_code=500, detail="Database error initiating fact-check."
            ) from exc

        _active_fact_check_jobs.add(article.id)

    session_factory = sessionmaker(
        bind=db.get_bind(),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    background_tasks.add_task(
        _run_article_fact_check_job, session_factory, article.id, user_api_key
    )
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=_serialize_fact_check(record, cached=False),
    )


@app.post("/articles/fact-check", response_model=ArticleFactCheckResponse)
def fact_check_article_on_demand(
    payload: ArticleAnalyzeRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_rate_limit("fact_check", str(current_user.id), limit=20, window_seconds=60.0)

    try:
        _ensure_fact_check_table_once(db)
        article = _get_or_create_article_on_demand(db, payload)
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error preparing article for fact-check")
        raise HTTPException(
            status_code=500, detail="Database error while preparing fact-check."
        ) from exc

    return _start_or_reuse_fact_check(
        db=db,
        background_tasks=background_tasks,
        article=article,
        current_user=current_user,
        force=payload.force,
    )


@app.post("/articles/{article_id}/fact-check", response_model=ArticleFactCheckResponse)
def fact_check_article(
    article_id: int,
    background_tasks: BackgroundTasks,
    force: bool = Query(False, description="Bypass cached fact-check and regenerate"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_rate_limit("fact_check", str(current_user.id), limit=20, window_seconds=60.0)

    try:
        _ensure_fact_check_table_once(db)
        article = db.query(Articles).filter(Articles.id == article_id).first()
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception(
            "Database error loading article id=%s for fact-check", article_id
        )
        raise HTTPException(
            status_code=500, detail="Database error while loading article."
        ) from exc

    if article is None:
        raise HTTPException(status_code=404, detail="Article not found.")

    return _start_or_reuse_fact_check(
        db=db,
        background_tasks=background_tasks,
        article=article,
        current_user=current_user,
        force=force,
    )


@app.get("/articles/{article_id}/fact-check", response_model=ArticleFactCheckResponse)
def get_article_fact_check_status(
    article_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ = current_user
    try:
        _ensure_fact_check_table_once(db)
        record = (
            db.query(ArticleFactCheck)
            .filter(ArticleFactCheck.article_id == article_id)
            .first()
        )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception(
            "Database error loading fact-check status for id=%s", article_id
        )
        raise HTTPException(
            status_code=500, detail="Database error while loading fact-check status."
        ) from exc

    if record is None:
        raise HTTPException(status_code=404, detail="Article fact-check not found.")

    return _serialize_fact_check(record, cached=(record.status == "completed"))


_ensured_briefing_binds: set[int] = set()
_briefing_table_lock = threading.Lock()
_active_briefing_jobs: set[tuple[str, str]] = set()
_briefing_jobs_lock = threading.Lock()


def _ensure_briefing_table_once(db: Session) -> None:
    bind = db.get_bind()
    bind_id = id(bind)
    if bind_id in _ensured_briefing_binds:
        return
    with _briefing_table_lock:
        if bind_id in _ensured_briefing_binds:
            return
        AudioBriefing.__table__.create(bind=bind, checkfirst=True)
        _ensured_briefing_binds.add(bind_id)


def _serialize_briefing(record: AudioBriefing, cached: bool) -> dict[str, Any]:
    intro = ""
    closing = ""
    segments: list[dict[str, Any]] = []
    try:
        parsed_seg = json.loads(record.segments_json or "{}")
        if isinstance(parsed_seg, dict):
            intro = str(parsed_seg.get("intro") or "")
            closing = str(parsed_seg.get("closing") or "")
            raw_list = parsed_seg.get("segments") or []
            if isinstance(raw_list, list):
                segments = raw_list
        elif isinstance(parsed_seg, list):
            segments = parsed_seg
    except json.JSONDecodeError:
        segments = []

    try:
        articles = json.loads(record.articles_json or "[]")
        if not isinstance(articles, list):
            articles = []
    except json.JSONDecodeError:
        articles = []

    b_date = record.briefing_date
    date_str = b_date.isoformat() if hasattr(b_date, "isoformat") else str(b_date)

    return {
        "id": record.id,
        "briefing_date": date_str,
        "duration_type": record.duration_type or "standard",
        "status": record.status or "pending",
        "briefing_version": record.briefing_version or BRIEFING_VERSION,
        "model_name": record.model_name,
        "error_message": record.error_message,
        "estimated_duration_seconds": record.estimated_duration_seconds or 0,
        "story_count": len(articles),
        "source_context_mode": record.source_context_mode or "rss_snippet",
        "script": record.script or "",
        "intro": intro,
        "closing": closing,
        "segments": segments,
        "articles": articles,
        "cached": cached,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }


def _is_briefing_pending_fresh(
    record: AudioBriefing | None, job_key: tuple[str, str]
) -> bool:
    if record is None or record.status != "pending":
        return False
    if job_key in _active_briefing_jobs:
        return True
    updated = record.updated_at
    if updated is None:
        return False
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    return (datetime.now(UTC) - updated).total_seconds() < _PENDING_STALE_SECONDS


def _get_homepage_rss_items_for_briefing() -> list[dict[str, Any]]:
    lookup = _rss_feed_cache.get(_HOMEPAGE_CACHE_KEY)
    if lookup is not None and lookup.items and not lookup.is_stale:
        return _overlay_cached_images(lookup.items)

    ok, _, _ = _refresh_rss_feed_sync(
        _HOMEPAGE_CACHE_KEY, _HOMEPAGE_RSS_URL, enrich_in_background=False
    )
    after = _rss_feed_cache.get(_HOMEPAGE_CACHE_KEY)
    if after is not None and after.items:
        return _overlay_cached_images(after.items)
    if lookup is not None and lookup.items:
        return _overlay_cached_images(lookup.items)
    if not ok:
        logger.warning("RSS feed unavailable for daily audio briefing.")
    return []


def _run_audio_briefing_job(
    session_factory: sessionmaker,
    briefing_id: int,
    job_key: tuple[str, str],
    duration_type: str,
    user_api_key: str,
) -> None:
    """Background worker selecting daily stories and generating an audio briefing script."""
    try:
        rss_items = _get_homepage_rss_items_for_briefing()
        selected_articles = select_briefing_articles(
            rss_items=rss_items,
            duration_type=duration_type,
            hydrate_text=True,
        )
        if not selected_articles:
            raise ValueError(
                "No eligible news stories are currently available to build a briefing."
            )

        generated = generate_briefing_script(
            selected_articles=selected_articles,
            duration_type=duration_type,
            api_key=user_api_key,
            briefing_date_str=job_key[0],
        )

        now = datetime.now(UTC)
        model_name = get_active_gemini_model()

        db = session_factory()
        try:
            record = (
                db.query(AudioBriefing).filter(AudioBriefing.id == briefing_id).first()
            )
            if record is not None:
                record.status = "completed"
                record.briefing_version = BRIEFING_VERSION
                record.model_name = model_name
                record.error_message = None
                record.script = generated["script"]
                record.segments_json = json.dumps(
                    {
                        "intro": generated["intro"],
                        "closing": generated["closing"],
                        "segments": generated["segments"],
                    }
                )
                record.articles_json = json.dumps(generated["articles"])
                record.estimated_duration_seconds = generated[
                    "estimated_duration_seconds"
                ]
                record.source_context_mode = generated["source_context_mode"]
                record.updated_at = now
                db.commit()
        except SQLAlchemyError:
            db.rollback()
            logger.exception(
                "Database error saving completed briefing id=%s", briefing_id
            )
        finally:
            db.close()
    except Exception as exc:
        safe_msg = format_safe_public_error(exc, "Failed to generate audio briefing.")
        logger.warning(
            "Background audio briefing failed for id=%s duration=%s: %s",
            briefing_id,
            duration_type,
            scrub_sensitive_text(str(exc)),
        )
        db = session_factory()
        try:
            record = (
                db.query(AudioBriefing).filter(AudioBriefing.id == briefing_id).first()
            )
            if record is not None:
                record.status = "failed"
                record.error_message = safe_msg[:500]
                record.updated_at = datetime.now(UTC)
                db.commit()
        except SQLAlchemyError:
            db.rollback()
        finally:
            db.close()
    finally:
        with _briefing_jobs_lock:
            _active_briefing_jobs.discard(job_key)


@app.post("/briefings/generate", response_model=AudioBriefingResponse)
def generate_audio_briefing(
    payload: BriefingGenerateRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_rate_limit("briefings", str(current_user.id), limit=15, window_seconds=60.0)
    try:
        duration_type = validate_duration_type(payload.duration_type)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    today_utc = datetime.now(UTC).date()
    job_key = (today_utc.isoformat(), duration_type)

    try:
        _ensure_briefing_table_once(db)
        existing = (
            db.query(AudioBriefing)
            .filter(
                AudioBriefing.briefing_date == today_utc,
                AudioBriefing.duration_type == duration_type,
            )
            .first()
        )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error looking up briefing for %s", job_key)
        raise HTTPException(
            status_code=500, detail="Database error preparing daily briefing."
        ) from exc

    if (
        existing is not None
        and existing.status == "completed"
        and (existing.briefing_version or 1) == BRIEFING_VERSION
        and bool(existing.script)
        and not payload.force
    ):
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=_serialize_briefing(existing, cached=True),
        )

    if _is_briefing_pending_fresh(existing, job_key):
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=_serialize_briefing(existing, cached=False),
        )

    user_api_key = _require_user_api_key(current_user)
    now = datetime.now(UTC)
    model_name = get_active_gemini_model()

    with _briefing_jobs_lock:
        if job_key in _active_briefing_jobs and existing is not None:
            return JSONResponse(
                status_code=status.HTTP_202_ACCEPTED,
                content=_serialize_briefing(existing, cached=False),
            )
        try:
            if existing is None:
                record = AudioBriefing(
                    briefing_date=today_utc,
                    duration_type=duration_type,
                    status="pending",
                    script="",
                    segments_json="{}",
                    articles_json="[]",
                    estimated_duration_seconds=0,
                    source_context_mode="rss_snippet",
                    error_message=None,
                    model_name=model_name,
                    briefing_version=BRIEFING_VERSION,
                    created_at=now,
                    updated_at=now,
                )
                db.add(record)
            else:
                existing.status = "pending"
                existing.briefing_version = BRIEFING_VERSION
                existing.model_name = model_name
                existing.error_message = None
                existing.updated_at = now
                record = existing
            db.commit()
            db.refresh(record)
        except IntegrityError:
            db.rollback()
            concurrent = (
                db.query(AudioBriefing)
                .filter(
                    AudioBriefing.briefing_date == today_utc,
                    AudioBriefing.duration_type == duration_type,
                )
                .first()
            )
            if concurrent is not None:
                code = (
                    status.HTTP_200_OK
                    if concurrent.status == "completed"
                    else status.HTTP_202_ACCEPTED
                )
                return JSONResponse(
                    status_code=code,
                    content=_serialize_briefing(
                        concurrent, cached=(concurrent.status == "completed")
                    ),
                )
            raise HTTPException(
                status_code=500, detail="Database error initiating daily briefing."
            )
        except SQLAlchemyError as exc:
            db.rollback()
            logger.exception("Database error initiating daily briefing %s", job_key)
            raise HTTPException(
                status_code=500, detail="Database error initiating daily briefing."
            ) from exc

        _active_briefing_jobs.add(job_key)

    session_factory = sessionmaker(
        bind=db.get_bind(),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    background_tasks.add_task(
        _run_audio_briefing_job,
        session_factory,
        record.id,
        job_key,
        duration_type,
        user_api_key,
    )
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=_serialize_briefing(record, cached=False),
    )


@app.get("/briefings/latest", response_model=AudioBriefingResponse)
def get_latest_audio_briefing(
    duration_type: str | None = Query(
        None, description="Optional duration filter: quick, standard, or detailed"
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_rate_limit(
        "briefings_read", str(current_user.id), limit=60, window_seconds=60.0
    )
    normalized_duration: str | None = None
    if duration_type is not None:
        cleaned = duration_type.strip().lower()
        if cleaned not in ALLOWED_DURATION_TYPES:
            raise HTTPException(
                status_code=422,
                detail="Unsupported duration_type. Choose quick, standard, or detailed.",
            )
        normalized_duration = cleaned

    try:
        _ensure_briefing_table_once(db)
        base_query = db.query(AudioBriefing)
        if normalized_duration is not None:
            base_query = base_query.filter(
                AudioBriefing.duration_type == normalized_duration
            )

        completed_record = (
            base_query.filter(AudioBriefing.status == "completed")
            .order_by(AudioBriefing.briefing_date.desc(), AudioBriefing.id.desc())
            .first()
        )
        record = completed_record or (
            base_query.order_by(
                AudioBriefing.briefing_date.desc(), AudioBriefing.id.desc()
            ).first()
        )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error loading latest daily briefing")
        raise HTTPException(
            status_code=500, detail="Database error while loading daily briefing."
        ) from exc

    if record is None:
        raise HTTPException(status_code=404, detail="No audio briefing available.")

    return _serialize_briefing(record, cached=(record.status == "completed"))


@app.get("/briefings/{briefing_id}", response_model=AudioBriefingResponse)
def get_audio_briefing_by_id(
    briefing_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_rate_limit(
        "briefings_read", str(current_user.id), limit=60, window_seconds=60.0
    )
    try:
        _ensure_briefing_table_once(db)
        record = db.query(AudioBriefing).filter(AudioBriefing.id == briefing_id).first()
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error loading audio briefing id=%s", briefing_id)
        raise HTTPException(
            status_code=500, detail="Database error while loading audio briefing."
        ) from exc

    if record is None:
        raise HTTPException(status_code=404, detail="Audio briefing not found.")

    return _serialize_briefing(record, cached=(record.status == "completed"))


# ---------------------------------------------------------------------------
# Feature 1: Coverage Diversity Indicator
# ---------------------------------------------------------------------------


@app.post("/articles/coverage", response_model=ArticleCoverageResponse)
def get_article_coverage(
    payload: ArticleTimelineRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    check_rate_limit("coverage", get_client_ip(request), limit=60, window_seconds=60.0)
    raw_link = payload.link.strip()
    if not is_valid_public_image_url(raw_link):
        raise HTTPException(
            status_code=422,
            detail="Please provide a valid public HTTP/HTTPS article link.",
        )

    if not payload.force:
        cached = _coverage_cache.get(raw_link)
        if cached is not None:
            return cached

    anchor = {
        "title": (payload.title or "").strip(),
        "link": raw_link,
        "published": payload.published,
        "content": payload.content or "",
        "img_url": payload.img_url,
        "source": payload.source,
    }
    pool = _get_coverage_pool(db=db)
    result = compute_coverage_diversity(anchor, pool)
    _coverage_cache.set(raw_link, result)
    return result


# ---------------------------------------------------------------------------
# Feature 2: Story Timeline and Context
# ---------------------------------------------------------------------------

_ensured_timeline_binds: set[int] = set()
_timeline_table_lock = threading.Lock()
_active_timeline_jobs: set[int] = set()
_timeline_jobs_lock = threading.Lock()


def _ensure_timeline_table_once(db: Session) -> None:
    bind = db.get_bind()
    bind_id = id(bind)
    if bind_id in _ensured_timeline_binds:
        return
    with _timeline_table_lock:
        if bind_id in _ensured_timeline_binds:
            return
        ArticleTimeline.__table__.create(bind=bind, checkfirst=True)
        _ensured_timeline_binds.add(bind_id)


def _serialize_timeline_record(
    record: ArticleTimeline,
    *,
    cached: bool = False,
) -> dict[str, Any]:
    try:
        events = json.loads(record.events_json or "[]")
        if not isinstance(events, list):
            events = []
    except json.JSONDecodeError:
        events = []
    try:
        context = json.loads(record.context_json or "{}")
        if not isinstance(context, dict):
            context = {}
    except json.JSONDecodeError:
        context = {}

    has_ai_context = bool(
        context.get("what_happened")
        or context.get("why_it_matters")
        or context.get("what_changed_recently")
    )
    source_links = {
        a.get("link")
        for evt in events
        for a in (evt.get("supporting_articles") or [])
        if isinstance(a, dict) and a.get("link")
    }
    insufficient = len(source_links) < 2
    notice = (
        "Limited source material available. Showing source-backed reporting without speculative timeline claims."
        if insufficient
        else None
    )
    return {
        "article_id": record.article_id,
        "status": record.status or "completed",
        "timeline_version": record.timeline_version or TIMELINE_VERSION,
        "source_hash": record.source_hash,
        "source_count": len(source_links),
        "model_name": record.model_name,
        "error_message": record.error_message,
        "has_ai_context": has_ai_context,
        "insufficient_data": insufficient,
        "notice": notice,
        "events": events,
        "context": context,
        "cached": cached,
    }


def _run_article_timeline_job(
    session_factory: sessionmaker,
    article_id: int,
    events: list[dict[str, Any]],
    source_hash: str,
    user_api_key: str,
) -> None:
    try:
        enriched_events, context = generate_story_timeline_context(events, user_api_key)
        model_name = get_active_gemini_model()
        now = datetime.now(UTC)

        db = session_factory()
        try:
            record = (
                db.query(ArticleTimeline)
                .filter(ArticleTimeline.article_id == article_id)
                .first()
            )
            if record is None:
                record = ArticleTimeline(article_id=article_id)
                db.add(record)
            record.status = "completed"
            record.timeline_version = TIMELINE_VERSION
            record.source_hash = source_hash
            record.model_name = model_name
            record.error_message = None
            record.events_json = json.dumps(enriched_events)
            record.context_json = json.dumps(context)
            record.updated_at = now
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            logger.exception("Failed saving timeline for article id=%s", article_id)
        finally:
            db.close()
    except Exception as exc:
        safe_msg = format_safe_public_error(
            exc, "Unable to generate story timeline context right now."
        )
        logger.warning("Background timeline failed for article id=%s: %s", article_id, safe_msg)
        db = session_factory()
        try:
            record = (
                db.query(ArticleTimeline)
                .filter(ArticleTimeline.article_id == article_id)
                .first()
            )
            if record is not None:
                record.status = "failed"
                record.error_message = safe_msg
                record.updated_at = datetime.now(UTC)
                db.commit()
        except SQLAlchemyError:
            db.rollback()
        finally:
            db.close()
    finally:
        with _timeline_jobs_lock:
            _active_timeline_jobs.discard(article_id)


@app.post("/articles/timeline", response_model=ArticleTimelineResponse)
def get_or_generate_article_timeline(
    payload: ArticleTimelineRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    db: Session = Depends(get_db),
):
    check_rate_limit("timeline", get_client_ip(request), limit=40, window_seconds=60.0)
    raw_link = payload.link.strip()
    if not is_valid_public_image_url(raw_link):
        raise HTTPException(
            status_code=422,
            detail="Please provide a valid public HTTP/HTTPS article link.",
        )

    anchor = {
        "title": (payload.title or "").strip(),
        "link": raw_link,
        "published": payload.published,
        "content": payload.content or "",
        "img_url": payload.img_url,
        "source": payload.source,
    }
    pool = _get_coverage_pool(db=db)
    events, sources, source_hash = build_story_timeline_events(anchor, pool)
    insufficient = len(sources) < 2

    # Check if an existing persisted AI-enriched timeline is already cached for this article.
    canon = canonicalize_article_url(raw_link) or raw_link
    existing_article = (
        db.query(Articles).filter(Articles.link.in_(list(dict.fromkeys([raw_link, canon])))).first()
    )
    if existing_article is not None:
        _ensure_timeline_table_once(db)
        existing_tl = (
            db.query(ArticleTimeline)
            .filter(ArticleTimeline.article_id == existing_article.id)
            .first()
        )
        if (
            existing_tl is not None
            and existing_tl.status == "completed"
            and existing_tl.timeline_version == TIMELINE_VERSION
            and (not payload.force)
            and existing_tl.source_hash == source_hash
        ):
            return _serialize_timeline_record(existing_tl, cached=True)

    # Free, instant source-backed chronological timeline when AI context isn't requested.
    if not payload.generate_context or insufficient:
        return {
            "article_id": existing_article.id if existing_article else None,
            "status": "completed",
            "timeline_version": TIMELINE_VERSION,
            "source_hash": source_hash,
            "source_count": len(sources),
            "model_name": None,
            "error_message": None,
            "has_ai_context": False,
            "insufficient_data": insufficient,
            "notice": (
                "Insufficient related developments available for a multi-step story timeline."
                if insufficient
                else "Chronological timeline built from collected publisher reports. Generate AI context for deeper explanation."
            ),
            "events": events,
            "context": {},
            "cached": False,
        }

    # AI context generation requires an authenticated user with their own Gemini API key.
    auth_header = (request.headers.get("authorization") or "").strip()
    parts = auth_header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in to generate AI story context.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    current_user = get_current_user(
        credentials=HTTPAuthorizationCredentials(scheme=parts[0], credentials=parts[1].strip()),
        db=db,
    )
    user_api_key = _require_user_api_key(current_user)

    article = _get_or_create_article_on_demand(
        db,
        ArticleAnalyzeRequest(
            title=payload.title,
            link=payload.link,
            published=payload.published,
            content=payload.content,
            img_url=payload.img_url,
            force=payload.force,
        ),
    )
    _ensure_timeline_table_once(db)
    record = (
        db.query(ArticleTimeline)
        .filter(ArticleTimeline.article_id == article.id)
        .first()
    )
    if (
        record is not None
        and record.status == "completed"
        and record.timeline_version == TIMELINE_VERSION
        and record.source_hash == source_hash
        and not payload.force
    ):
        return _serialize_timeline_record(record, cached=True)

    with _timeline_jobs_lock:
        already_running = article.id in _active_timeline_jobs
        if not already_running:
            _active_timeline_jobs.add(article.id)

    if record is None:
        record = ArticleTimeline(
            article_id=article.id,
            status="pending",
            timeline_version=TIMELINE_VERSION,
            source_hash=source_hash,
            events_json=json.dumps(events),
            context_json="{}",
        )
        db.add(record)
    elif not already_running:
        record.status = "pending"
        record.source_hash = source_hash
        record.error_message = None
        record.events_json = json.dumps(events)
        record.updated_at = datetime.now(UTC)
    db.commit()
    db.refresh(record)

    if not already_running:
        session_factory = sessionmaker(
            bind=db.get_bind(),
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        background_tasks.add_task(
            _run_article_timeline_job,
            session_factory,
            article.id,
            events,
            source_hash,
            user_api_key,
        )

    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=_serialize_timeline_record(record, cached=False),
    )


@app.get("/articles/{article_id}/timeline", response_model=ArticleTimelineResponse)
def get_article_timeline_by_id(
    article_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_rate_limit("timeline_read", str(current_user.id), limit=60, window_seconds=60.0)
    try:
        _ensure_timeline_table_once(db)
        record = (
            db.query(ArticleTimeline)
            .filter(ArticleTimeline.article_id == article_id)
            .first()
        )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error loading timeline for article id=%s", article_id)
        raise HTTPException(
            status_code=500, detail="Database error while loading story timeline."
        ) from exc

    if record is None:
        raise HTTPException(status_code=404, detail="Story timeline not found.")
    return _serialize_timeline_record(record, cached=(record.status == "completed"))
