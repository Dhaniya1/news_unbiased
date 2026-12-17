from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import html
import json
import logging
import os
import re
import threading
import time
from typing import Any, Optional
from urllib.parse import quote
import urllib.request

from ai_analyzer import analyze_article_with_gemini, fetch_article_text_for_analysis
from auth import (
    check_rate_limit,
    create_access_token,
    decrypt_api_key,
    encrypt_api_key,
    get_client_ip,
    get_current_user,
    hash_password,
    verify_dummy_password,
    verify_password,
)
import feedparser
from dependencies import get_db
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from image_extractor import fetch_opengraph_images_batch, is_valid_public_image_url
from models import ArticleAnalysis, Articles, User
from schemas import (
    ApiKeyUpdateRequest,
    ArticleAnalysisResponse,
    ArticleImagesResponse,
    AuthResponse,
    LoginRequest,
    SearchResponse,
    SignupRequest,
    UserResponse,
)
from sqlalchemy import DateTime, case, cast, func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger(__name__)

app = FastAPI()

_configured_cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_configured_cors_origins,
    allow_origin_regex=(
        None
        if _configured_cors_origins
        else r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"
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
    if request.url.path.startswith("/auth/") or request.url.path.endswith("/analyze"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response

_ISO_DATE_PATTERN = (
    r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$"
)
_RFC2822_DATE_PATTERN = (
    r"^([A-Za-z]{3},\s+)?\d{1,2}\s+[A-Za-z]{3}\s+\d{4}\s+\d{2}:\d{2}(:\d{2})?"
    r"(\s+([A-Za-z]{1,5}|[+-]\d{4}))?$"
)

_RSS_CACHE_TTL_SECONDS = 180.0
_RSS_CACHE_MAX_SIZE = 200
_MAX_RSS_BYTES = 2 * 1024 * 1024
_rss_query_cache: dict[str, float] = {}
_rss_cache_lock = threading.Lock()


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
            dt = datetime(*published_parsed[:6], tzinfo=timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except (TypeError, ValueError):
            pass

    raw_published = _entry_get(entry, "published")
    if isinstance(raw_published, datetime):
        dt = (
            raw_published.replace(tzinfo=timezone.utc)
            if raw_published.tzinfo is None
            else raw_published.astimezone(timezone.utc)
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
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = dt.astimezone(timezone.utc)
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


def _save_new_articles(db: Session, entries: list[Any]) -> int:
    """Persist non-duplicate RSS entries and return the count of newly saved rows."""
    seen_links: set[str] = set()
    candidates: list[dict[str, Any]] = []

    for entry in entries:
        raw_link = _entry_get(entry, "link")
        link = raw_link.strip() if isinstance(raw_link, str) else None
        if not link or link in seen_links:
            continue
        seen_links.add(link)

        content = _entry_get(entry, "summary") or _entry_get(entry, "description") or ""
        rss_img_url = _extract_image_url(entry, content)
        candidates.append(
            {
                "title": _entry_get(entry, "title", ""),
                "link": link,
                "published": _normalize_published_date(entry),
                "content": content,
                "img_url": rss_img_url,
            }
        )

    if not candidates:
        return 0

    candidate_links = [item["link"] for item in candidates]
    existing_links = {
        row[0]
        for row in db.query(Articles.link)
        .filter(Articles.link.in_(candidate_links))
        .all()
    }
    to_insert = [item for item in candidates if item["link"] not in existing_links]

    if not to_insert:
        return 0

    try:
        db.add_all([Articles(**item) for item in to_insert])
        db.commit()
        return len(to_insert)
    except IntegrityError:
        # Handle concurrent inserts racing on the unique link constraint via savepoints.
        db.rollback()
        saved_count = 0
        for item in to_insert:
            try:
                with db.begin_nested():
                    db.add(Articles(**item))
                    db.flush()
                saved_count += 1
            except IntegrityError:
                continue
        db.commit()
        return saved_count


def _collect_missing_image_links(entries: list[Any]) -> list[str]:
    """Return unique candidate links from entries for optional background image backfill."""
    links: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        raw_link = _entry_get(entry, "link")
        link = raw_link.strip() if isinstance(raw_link, str) else None
        if not link or link in seen:
            continue
        seen.add(link)
        links.append(link)
    return links


def _is_rss_cached(query_key: str) -> bool:
    now = time.monotonic()
    with _rss_cache_lock:
        expires_at = _rss_query_cache.get(query_key)
        if expires_at is None:
            return False
        if now >= expires_at:
            _rss_query_cache.pop(query_key, None)
            return False
        return True


def _mark_rss_cached(query_key: str) -> None:
    now = time.monotonic()
    with _rss_cache_lock:
        if len(_rss_query_cache) >= _RSS_CACHE_MAX_SIZE:
            oldest = next(iter(_rss_query_cache), None)
            if oldest is not None:
                _rss_query_cache.pop(oldest, None)
        _rss_query_cache[query_key] = now + _RSS_CACHE_TTL_SECONDS


def _backfill_missing_images(session_factory: sessionmaker, links: list[str]) -> None:
    """Background task to populate missing img_url values without blocking /search."""
    if not links:
        return

    link_priority = {link: idx for idx, link in enumerate(links)}
    db = session_factory()
    try:
        rows = (
            db.query(Articles.id, Articles.link)
            .filter(Articles.link.in_(links), Articles.img_url.is_(None))
            .all()
        )
        rows.sort(key=lambda row: link_priority.get(row.link, len(link_priority)))
        missing_map = {
            row.id: row.link for row in rows[:20] if row.id is not None and row.link
        }
    except SQLAlchemyError:
        db.rollback()
        logger.exception("Database error loading articles for background img_url backfill")
        db.close()
        return
    finally:
        # Release the DB connection before performing external HTTP fetches.
        db.close()

    if not missing_map:
        return

    extracted = fetch_opengraph_images_batch(missing_map)
    if not extracted:
        return

    db = session_factory()
    try:
        for article_id, img_url in extracted.items():
            db.query(Articles).filter(
                Articles.id == article_id, Articles.img_url.is_(None)
            ).update({"img_url": img_url}, synchronize_session=False)
        db.commit()
        logger.info("Background backfill committed %d img_url updates", len(extracted))
    except SQLAlchemyError:
        db.rollback()
        logger.exception("Database error during background img_url backfill")
    finally:
        db.close()


def _fetch_and_parse_rss(rss_url: str) -> tuple[Any, float, float]:
    """Fetch RSS XML and parse with feedparser, returning (feed, request_ms, parse_ms)."""
    if getattr(feedparser.parse, "__module__", "") != "feedparser.api":
        t_parse0 = time.perf_counter()
        feed = feedparser.parse(rss_url)
        parse_ms = (time.perf_counter() - t_parse0) * 1000.0
        return feed, 0.0, parse_ms

    t_req0 = time.perf_counter()
    req = urllib.request.Request(rss_url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            rss_bytes = resp.read(_MAX_RSS_BYTES)
        request_ms = (time.perf_counter() - t_req0) * 1000.0
    except Exception as exc:
        request_ms = (time.perf_counter() - t_req0) * 1000.0
        logger.warning("RSS HTTP request failed after %.1f ms: %s", request_ms, exc)
        return feedparser.FeedParserDict(entries=[], bozo=1, bozo_exception=exc), request_ms, 0.0

    t_parse0 = time.perf_counter()
    feed = feedparser.parse(rss_bytes)
    parse_ms = (time.perf_counter() - t_parse0) * 1000.0
    return feed, request_ms, parse_ms


@app.get("/search", response_model=SearchResponse)
def search(
    request: Request,
    background_tasks: BackgroundTasks,
    query: str = Query(..., min_length=1, max_length=200, description="Search query string"),
    skip: int = Query(0, ge=0, description="Number of articles to skip"),
    limit: int = Query(
        20, ge=1, le=100, description="Maximum number of articles to return"
    ),
    db: Session = Depends(get_db),
):
    check_rate_limit("search", get_client_ip(request), limit=60, window_seconds=60.0)
    t_total0 = time.perf_counter()
    cleaned_query = query.strip()
    if not cleaned_query:
        raise HTTPException(
            status_code=422, detail="Query parameter must not be empty or whitespace."
        )

    cache_key = cleaned_query.lower()
    rss_cache_hit = _is_rss_cached(cache_key)
    rss_request_ms = 0.0
    rss_parse_ms = 0.0
    dedup_save_ms = 0.0
    entries: list[Any] = []
    saved_article = 0

    if not rss_cache_hit:
        rss_url = f"https://news.google.com/rss/search?q={quote(cleaned_query)}"
        feed, rss_request_ms, rss_parse_ms = _fetch_and_parse_rss(rss_url)
        entries = list(_entry_get(feed, "entries", []) or [])
        bozo = bool(_entry_get(feed, "bozo", False))

        if bozo and not entries:
            logger.warning(
                "RSS feed parse issue for query=%r: %s",
                cleaned_query,
                _entry_get(feed, "bozo_exception"),
            )

        t_save0 = time.perf_counter()
        try:
            saved_article = _save_new_articles(db, entries)
        except SQLAlchemyError as exc:
            db.rollback()
            logger.exception("Database error while saving articles for query=%r", cleaned_query)
            raise HTTPException(
                status_code=500, detail="Database error while saving articles."
            ) from exc
        dedup_save_ms = (time.perf_counter() - t_save0) * 1000.0

        if not (bozo and not entries):
            _mark_rss_cached(cache_key)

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

        t_fetch0 = time.perf_counter()
        rows = (
            db.query(Articles, total_count_col)
            .filter(filter_expr)
            .order_by(*_build_published_order_by(db))
            .offset(skip)
            .limit(limit)
            .all()
        )
        db_query_ms = (time.perf_counter() - t_fetch0) * 1000.0

        articles = [row[0] for row in rows]
        if rows:
            total_articles = int(rows[0][1])
        elif skip > 0:
            total_articles = db.query(Articles).filter(filter_expr).count()
        else:
            total_articles = 0
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error while querying articles for query=%r", cleaned_query)
        raise HTTPException(
            status_code=500, detail="Database error while retrieving articles."
        ) from exc

    # Enrich missing images asynchronously after returning search results immediately.
    page_missing_links = [
        article.link for article in articles if not article.img_url and article.link
    ]
    off_page_links = [
        link
        for link in _collect_missing_image_links(entries)
        if link not in {article.link for article in articles if article.link}
    ]
    backfill_links = list(dict.fromkeys([*page_missing_links, *off_page_links]))
    if backfill_links:
        session_factory = sessionmaker(
            bind=db.get_bind(),
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        background_tasks.add_task(
            _backfill_missing_images, session_factory, backfill_links
        )

    total_ms = (time.perf_counter() - t_total0) * 1000.0
    logger.info(
        "SEARCH_PROFILE query=%r skip=%d limit=%d cache_hit=%s entries=%d saved=%d total=%d | "
        "rss_request_ms=%.1f rss_parse_ms=%.1f dedup_save_ms=%.1f "
        "db_query_ms=%.1f total_ms=%.1f",
        cleaned_query,
        skip,
        limit,
        rss_cache_hit,
        len(entries),
        saved_article,
        total_articles,
        rss_request_ms,
        rss_parse_ms,
        dedup_save_ms,
        db_query_ms,
        total_ms,
    )

    return {
        "query": cleaned_query,
        "new_articles_saved": saved_article,
        "total_articles": total_articles,
        "skip": skip,
        "limit": limit,
        "articles": articles,
    }


@app.get("/articles/images", response_model=ArticleImagesResponse)
def get_article_images(
    ids: str = Query(..., min_length=1, max_length=2000, description="Comma-separated article IDs"),
    db: Session = Depends(get_db),
):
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

    return {
        "images": {
            row.id: row.img_url for row in rows if row.id is not None and row.img_url
        }
    }


def _serialize_analysis(record: ArticleAnalysis, cached: bool) -> dict[str, Any]:
    try:
        indicators = json.loads(record.key_indicators or "[]")
        if not isinstance(indicators, list):
            indicators = []
    except json.JSONDecodeError:
        indicators = []

    return {
        "article_id": record.article_id,
        "summary": record.summary,
        "bias_leaning": record.bias_leaning,
        "bias_leaning_score": record.bias_leaning_score,
        "bias_score": record.bias_score,
        "bias_explanation": record.bias_explanation,
        "key_indicators": indicators,
        "analysis_source": record.analysis_source,
        "cached": cached,
    }


_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_ENV_KEY_PREFIX_RE = re.compile(r"^(?:GEMINI_API_KEY|GOOGLE_API_KEY)\s*=\s*", re.IGNORECASE)


def _clean_google_api_key(raw_key: Optional[str]) -> str:
    """Normalize a pasted Google API key and reject whitespace/control characters."""
    cleaned = (raw_key or "").strip()
    cleaned = _ENV_KEY_PREFIX_RE.sub("", cleaned).strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'", "`"):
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


@app.post("/auth/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def signup(payload: SignupRequest, request: Request, db: Session = Depends(get_db)):
    check_rate_limit("signup", get_client_ip(request), limit=5, window_seconds=60.0)
    email = payload.email.strip().lower()
    if not _EMAIL_PATTERN.match(email):
        raise HTTPException(status_code=422, detail="Please enter a valid email address.")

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
        raise HTTPException(status_code=422, detail="Please enter a valid email address.")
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
        logger.exception("Database error saving Google API key for user id=%s", current_user.id)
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
        logger.exception("Database error removing Google API key for user id=%s", current_user.id)
        raise HTTPException(
            status_code=500, detail="Database error while removing API key."
        ) from exc

    return _serialize_user(current_user)


_ensured_analysis_binds: set[int] = set()
_analysis_table_lock = threading.Lock()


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


def _persist_article_analysis(
    session_factory: sessionmaker,
    article_id: int,
    result: dict[str, Any],
    analysis_source: str,
) -> None:
    """Save or update generated AI analysis in the database asynchronously."""
    indicators_json = json.dumps(result["key_indicators"])
    db = session_factory()
    try:
        existing = (
            db.query(ArticleAnalysis)
            .filter(ArticleAnalysis.article_id == article_id)
            .first()
        )
        if existing is not None:
            existing.summary = result["summary"]
            existing.bias_leaning = result["bias_leaning"]
            existing.bias_leaning_score = result["bias_leaning_score"]
            existing.bias_score = result["bias_score"]
            existing.bias_explanation = result["bias_explanation"]
            existing.key_indicators = indicators_json
            existing.analysis_source = analysis_source
        else:
            db.add(
                ArticleAnalysis(
                    article_id=article_id,
                    summary=result["summary"],
                    bias_leaning=result["bias_leaning"],
                    bias_leaning_score=result["bias_leaning_score"],
                    bias_score=result["bias_score"],
                    bias_explanation=result["bias_explanation"],
                    key_indicators=indicators_json,
                    analysis_source=analysis_source,
                )
            )
        db.commit()
    except IntegrityError:
        db.rollback()
    except SQLAlchemyError:
        db.rollback()
        logger.exception("Database error saving analysis for article id=%s", article_id)
    finally:
        db.close()


@app.post("/articles/{article_id}/analyze", response_model=ArticleAnalysisResponse)
def analyze_article(
    article_id: int,
    background_tasks: BackgroundTasks,
    force: bool = Query(False, description="Bypass cached analysis and regenerate"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_rate_limit("analyze", str(current_user.id), limit=20, window_seconds=60.0)
    user_api_key = decrypt_api_key(current_user.google_api_key) or ""
    if not user_api_key:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No Google API key configured for your account. Add your Google API key in your profile menu to analyze articles.",
        )
    try:
        user_api_key = _clean_google_api_key(user_api_key)
    except HTTPException as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Saved Google API key format is invalid. Please re-save a clean API key in your profile menu.",
        ) from exc

    try:
        _ensure_analysis_table_once(db)
        row = (
            db.query(Articles, ArticleAnalysis)
            .outerjoin(ArticleAnalysis, ArticleAnalysis.article_id == Articles.id)
            .filter(Articles.id == article_id)
            .first()
        )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error loading article/analysis id=%s", article_id)
        raise HTTPException(
            status_code=500, detail="Database error while loading article."
        ) from exc

    if row is None:
        raise HTTPException(status_code=404, detail="Article not found.")

    article, existing = row

    t_total0 = time.perf_counter()
    if existing is not None and not force:
        return _serialize_analysis(existing, cached=True)

    t_fetch0 = time.perf_counter()
    article_text, analysis_source = fetch_article_text_for_analysis(
        article.link, article.title, article.content
    )
    fetch_text_ms = (time.perf_counter() - t_fetch0) * 1000.0

    t_gemini0 = time.perf_counter()
    try:
        result = analyze_article_with_gemini(
            title=article.title,
            article_text=article_text,
            analysis_source=analysis_source,
            api_key=user_api_key,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        msg = str(exc)
        lowered = msg.lower()
        if "http 400" in lowered or "http 403" in lowered or "api key" in lowered:
            raise HTTPException(status_code=400, detail=msg) from exc
        raise HTTPException(status_code=502, detail=msg) from exc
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

    session_factory = sessionmaker(
        bind=db.get_bind(),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    background_tasks.add_task(
        _persist_article_analysis,
        session_factory,
        article_id,
        result,
        analysis_source,
    )

    return {
        "article_id": article_id,
        "summary": result["summary"],
        "bias_leaning": result["bias_leaning"],
        "bias_leaning_score": result["bias_leaning_score"],
        "bias_score": result["bias_score"],
        "bias_explanation": result["bias_explanation"],
        "key_indicators": result["key_indicators"],
        "analysis_source": analysis_source,
        "cached": False,
    }
