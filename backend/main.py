from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import html
import json
import logging
import re
from typing import Any
from urllib.parse import quote

from ai_analyzer import analyze_article_with_gemini, fetch_article_text_for_analysis
import feedparser
from dependencies import get_db
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from image_extractor import fetch_opengraph_images_batch, is_valid_public_image_url
from models import ArticleAnalysis, Articles
from schemas import ArticleAnalysisResponse, SearchResponse
from sqlalchemy import DateTime, case, cast, func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger(__name__)

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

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
        logger.info(
            "RSS image check link=%s found_img_url=%s",
            link,
            rss_img_url,
        )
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


def _enrich_articles_with_og_images(db: Session, articles: list[Articles]) -> None:
    """Populate missing img_url values on returned articles via Open Graph fallback."""
    missing_map = {
        article.id: article.link
        for article in articles
        if article.id is not None and not article.img_url and article.link
    }
    logger.info(
        "OG enrichment check: total_page_articles=%d missing_img_count=%d",
        len(articles),
        len(missing_map),
    )
    if not missing_map:
        return

    extracted = fetch_opengraph_images_batch(missing_map)
    logger.info(
        "OG enrichment batch complete: requested=%d extracted=%d",
        len(missing_map),
        len(extracted),
    )
    if not extracted:
        return

    article_by_id = {article.id: article for article in articles}
    updated = False
    for article_id, img_url in extracted.items():
        target = article_by_id.get(article_id)
        if target is not None and not target.img_url:
            target.img_url = img_url
            updated = True
            logger.info("Assigned img_url=%s to article id=%s", img_url, article_id)

    if not updated:
        return

    try:
        db.commit()
        logger.info("Committed %d fallback img_url updates to database", len(extracted))
    except SQLAlchemyError:
        db.rollback()
        logger.exception("Database error while saving fallback img_url values")


def _backfill_missing_images(session_factory: sessionmaker, links: list[str]) -> None:
    """Background task to populate missing img_url values for off-page RSS articles."""
    if not links:
        return

    db = session_factory()
    try:
        rows = (
            db.query(Articles)
            .filter(Articles.link.in_(links), Articles.img_url.is_(None))
            .limit(30)
            .all()
        )
        _enrich_articles_with_og_images(db, rows)
    except SQLAlchemyError:
        db.rollback()
        logger.exception("Database error during background img_url backfill")
    finally:
        db.close()


@app.get("/search", response_model=SearchResponse)
def search(
    background_tasks: BackgroundTasks,
    query: str = Query(..., min_length=1, description="Search query string"),
    skip: int = Query(0, ge=0, description="Number of articles to skip"),
    limit: int = Query(
        20, ge=1, le=100, description="Maximum number of articles to return"
    ),
    db: Session = Depends(get_db),
):
    cleaned_query = query.strip()
    if not cleaned_query:
        raise HTTPException(
            status_code=422, detail="Query parameter must not be empty or whitespace."
        )

    rss_url = f"https://news.google.com/rss/search?q={quote(cleaned_query)}"
    feed = feedparser.parse(rss_url)
    entries = list(_entry_get(feed, "entries", []) or [])

    if _entry_get(feed, "bozo", False) and not entries:
        logger.warning(
            "RSS feed parse issue for query=%r: %s",
            cleaned_query,
            _entry_get(feed, "bozo_exception"),
        )

    try:
        saved_article = _save_new_articles(db, entries)
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error while saving articles for query=%r", cleaned_query)
        raise HTTPException(
            status_code=500, detail="Database error while saving articles."
        ) from exc

    escaped_query = (
        cleaned_query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    search_pattern = f"%{escaped_query}%"

    try:
        base_query = db.query(Articles).filter(
            or_(
                Articles.title.ilike(search_pattern, escape="\\"),
                Articles.content.ilike(search_pattern, escape="\\"),
            )
        )
        total_articles = base_query.count()
        articles = (
            base_query.order_by(*_build_published_order_by(db))
            .offset(skip)
            .limit(limit)
            .all()
        )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error while querying articles for query=%r", cleaned_query)
        raise HTTPException(
            status_code=500, detail="Database error while retrieving articles."
        ) from exc

    _enrich_articles_with_og_images(db, articles)

    if saved_article > 0:
        returned_links = {article.link for article in articles if article.link}
        off_page_links = [
            link
            for link in _collect_missing_image_links(entries)
            if link not in returned_links
        ]
        if off_page_links:
            session_factory = sessionmaker(
                bind=db.get_bind(), autoflush=False, autocommit=False
            )
            background_tasks.add_task(
                _backfill_missing_images, session_factory, off_page_links
            )

    return {
        "query": cleaned_query,
        "new_articles_saved": saved_article,
        "total_articles": total_articles,
        "skip": skip,
        "limit": limit,
        "articles": articles,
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


@app.post("/articles/{article_id}/analyze", response_model=ArticleAnalysisResponse)
def analyze_article(
    article_id: int,
    force: bool = Query(False, description="Bypass cached analysis and regenerate"),
    db: Session = Depends(get_db),
):
    try:
        ArticleAnalysis.__table__.create(bind=db.get_bind(), checkfirst=True)
        article = db.query(Articles).filter(Articles.id == article_id).first()
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error looking up article id=%s", article_id)
        raise HTTPException(
            status_code=500, detail="Database error while loading article."
        ) from exc

    if article is None:
        raise HTTPException(status_code=404, detail="Article not found.")

    try:
        existing = (
            db.query(ArticleAnalysis)
            .filter(ArticleAnalysis.article_id == article_id)
            .first()
        )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error loading cached analysis for id=%s", article_id)
        raise HTTPException(
            status_code=500, detail="Database error while checking cached analysis."
        ) from exc

    if existing is not None and not force:
        return _serialize_analysis(existing, cached=True)

    article_text, analysis_source = fetch_article_text_for_analysis(
        article.link, article.title, article.content
    )

    try:
        result = analyze_article_with_gemini(
            title=article.title,
            article_text=article_text,
            analysis_source=analysis_source,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    indicators_json = json.dumps(result["key_indicators"])

    try:
        if existing is not None:
            existing.summary = result["summary"]
            existing.bias_leaning = result["bias_leaning"]
            existing.bias_leaning_score = result["bias_leaning_score"]
            existing.bias_score = result["bias_score"]
            existing.bias_explanation = result["bias_explanation"]
            existing.key_indicators = indicators_json
            existing.analysis_source = analysis_source
            record = existing
        else:
            record = ArticleAnalysis(
                article_id=article_id,
                summary=result["summary"],
                bias_leaning=result["bias_leaning"],
                bias_leaning_score=result["bias_leaning_score"],
                bias_score=result["bias_score"],
                bias_explanation=result["bias_explanation"],
                key_indicators=indicators_json,
                analysis_source=analysis_source,
            )
            db.add(record)
        db.commit()
        db.refresh(record)
        return _serialize_analysis(record, cached=False)
    except IntegrityError:
        db.rollback()
        concurrent = (
            db.query(ArticleAnalysis)
            .filter(ArticleAnalysis.article_id == article_id)
            .first()
        )
        if concurrent is not None:
            return _serialize_analysis(concurrent, cached=True)
        raise HTTPException(
            status_code=500, detail="Database error while saving article analysis."
        )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error saving analysis for article id=%s", article_id)
        raise HTTPException(
            status_code=500, detail="Database error while saving article analysis."
        ) from exc
