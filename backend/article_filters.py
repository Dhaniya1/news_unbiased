"""Shared filtering and stable sorting helpers for homepage, category, and search feeds."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from comparison_engine import _parse_timestamp_utc
from coverage_engine import compute_coverage_counts_map, resolve_publisher_metadata
from fastapi import HTTPException
from rss_cache import canonicalize_article_url

ALLOWED_DATE_RANGES = frozenset({"today", "24h", "7d", "30d", "custom"})
ALLOWED_SORTS = frozenset({"newest", "oldest", "publisher", "most_covered", "relevance"})
ALLOWED_COUNTRIES = frozenset({"IN", "UK", "US", "CA", "DE", "FR", "INTL"})


def parse_filter_params(
    *,
    publishers: str | None = None,
    country: str | None = None,
    date_range: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    has_image: bool | None = None,
    has_analysis: bool | None = None,
    sort: str | None = None,
    allow_relevance: bool = True,
) -> dict[str, Any]:
    """Validate and normalize query filter/sort parameters."""
    pub_list: list[str] = []
    if publishers:
        raw_parts = [p.strip() for p in publishers.split(",") if p.strip()]
        if len(raw_parts) > 25:
            raise HTTPException(status_code=422, detail="Too many publisher filters (max 25).")
        pub_list = list(dict.fromkeys(p for p in raw_parts if len(p) <= 100))

    country_code: str | None = None
    if country and country.strip():
        cc = country.strip().upper()
        if cc not in ALLOWED_COUNTRIES:
            raise HTTPException(
                status_code=422,
                detail=f"Unsupported publisher country filter: {country!r}.",
            )
        country_code = cc

    dr: str | None = None
    if date_range and date_range.strip():
        dr_norm = date_range.strip().lower()
        if dr_norm not in ALLOWED_DATE_RANGES:
            raise HTTPException(
                status_code=422,
                detail=f"Unsupported date_range: {date_range!r}. Choose today, 24h, 7d, 30d, or custom.",
            )
        dr = dr_norm

    dt_from: datetime | None = None
    dt_to: datetime | None = None
    if date_from and date_from.strip():
        dt_from = _parse_date_boundary(date_from.strip(), end_of_day=False)
        if dt_from is None:
            raise HTTPException(status_code=422, detail="Invalid date_from format. Use YYYY-MM-DD or ISO-8601.")
    if date_to and date_to.strip():
        dt_to = _parse_date_boundary(date_to.strip(), end_of_day=True)
        if dt_to is None:
            raise HTTPException(status_code=422, detail="Invalid date_to format. Use YYYY-MM-DD or ISO-8601.")
    if dt_from and dt_to and dt_from > dt_to:
        raise HTTPException(status_code=422, detail="date_from must not be after date_to.")

    sort_mode = (sort or "newest").strip().lower()
    if sort_mode not in ALLOWED_SORTS:
        raise HTTPException(
            status_code=422,
            detail="Unsupported sort option. Choose newest, oldest, publisher, most_covered, or relevance.",
        )
    if sort_mode == "relevance" and not allow_relevance:
        sort_mode = "newest"

    return {
        "publishers": pub_list,
        "country": country_code,
        "date_range": dr,
        "date_from": dt_from,
        "date_to": dt_to,
        "has_image": bool(has_image) if has_image is not None else False,
        "has_analysis": bool(has_analysis) if has_analysis is not None else False,
        "sort": sort_mode,
        "raw_date_from": date_from.strip() if date_from and date_from.strip() else None,
        "raw_date_to": date_to.strip() if date_to and date_to.strip() else None,
    }


def _parse_date_boundary(raw: str, *, end_of_day: bool) -> datetime | None:
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        try:
            d = datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            if end_of_day:
                return d + timedelta(hours=23, minutes=59, seconds=59, microseconds=999999)
            return d
        except ValueError:
            return None
    return _parse_timestamp_utc(raw)


def _compute_date_bounds(
    date_range: str | None,
    dt_from: datetime | None,
    dt_to: datetime | None,
    now: datetime | None = None,
) -> tuple[datetime | None, datetime | None]:
    ref_now = now or datetime.now(timezone.utc)
    if date_range == "today":
        start = ref_now.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, ref_now + timedelta(minutes=5)
    if date_range == "24h":
        return ref_now - timedelta(hours=24), ref_now + timedelta(minutes=5)
    if date_range == "7d":
        return ref_now - timedelta(days=7), ref_now + timedelta(minutes=5)
    if date_range == "30d":
        return ref_now - timedelta(days=30), ref_now + timedelta(minutes=5)
    if date_range == "custom":
        return dt_from, dt_to
    return dt_from, dt_to


def collect_available_facets(items: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """Return sorted unique publisher names and publisher country codes present in items."""
    pubs: set[str] = set()
    countries: set[str] = set()
    for item in items:
        meta = resolve_publisher_metadata(item.get("source"), item.get("link"))
        if meta.name and meta.name != "Unknown publisher":
            pubs.add(meta.name)
        if meta.country_code in ALLOWED_COUNTRIES:
            countries.add(meta.country_code)
    return sorted(pubs, key=str.lower), sorted(countries)


def apply_filters_and_sort(
    items: list[dict[str, Any]],
    filters: dict[str, Any],
    *,
    analyzed_links: set[str] | None = None,
    coverage_pool: list[dict[str, Any]] | None = None,
    relevance_score_fn=None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Filter and stably sort an in-memory RSS article collection."""
    pub_set = {p.lower() for p in (filters.get("publishers") or [])}
    country_code = filters.get("country")
    has_image = bool(filters.get("has_image"))
    has_analysis = bool(filters.get("has_analysis"))
    lower_bound, upper_bound = _compute_date_bounds(
        filters.get("date_range"),
        filters.get("date_from"),
        filters.get("date_to"),
        now=now,
    )
    analyzed_canonicals = analyzed_links or set()

    filtered: list[dict[str, Any]] = []
    for item in items:
        link = (item.get("link") or "").strip()
        canon = canonicalize_article_url(link) or link
        meta = resolve_publisher_metadata(item.get("source"), link)

        if pub_set and meta.name.lower() not in pub_set:
            continue
        if country_code and meta.country_code != country_code:
            continue
        if has_image and not item.get("img_url"):
            continue
        if has_analysis and canon not in analyzed_canonicals and link not in analyzed_canonicals:
            continue

        if lower_bound is not None or upper_bound is not None:
            dt = _parse_timestamp_utc(item.get("published"))
            if dt is None:
                continue
            if lower_bound is not None and dt < lower_bound:
                continue
            if upper_bound is not None and dt > upper_bound:
                continue

        filtered.append(item)

    sort_mode = filters.get("sort") or "newest"
    if not filtered:
        return filtered

    def _ts(item: dict[str, Any]) -> float:
        dt = _parse_timestamp_utc(item.get("published"))
        return dt.timestamp() if dt is not None else float("-inf")

    def _canon_key(item: dict[str, Any]) -> str:
        link = (item.get("link") or "").strip()
        return canonicalize_article_url(link) or link

    if sort_mode == "oldest":
        filtered.sort(
            key=lambda item: (
                _parse_timestamp_utc(item.get("published")) is None,
                _ts(item) if _parse_timestamp_utc(item.get("published")) is not None else 0.0,
                _canon_key(item),
            )
        )
    elif sort_mode == "publisher":
        filtered.sort(
            key=lambda item: (
                resolve_publisher_metadata(item.get("source"), item.get("link")).name.lower(),
                -_ts(item) if _parse_timestamp_utc(item.get("published")) is not None else float("inf"),
                _canon_key(item),
            )
        )
    elif sort_mode == "most_covered":
        pool = coverage_pool if coverage_pool is not None else items
        counts = compute_coverage_counts_map(filtered, pool)
        filtered.sort(
            key=lambda item: (
                -counts.get(_canon_key(item), 1),
                -_ts(item) if _parse_timestamp_utc(item.get("published")) is not None else float("inf"),
                _canon_key(item),
            )
        )
    elif sort_mode == "relevance" and relevance_score_fn is not None:
        filtered.sort(
            key=lambda item: (
                -float(relevance_score_fn(item)),
                -_ts(item) if _parse_timestamp_utc(item.get("published")) is not None else float("inf"),
                _canon_key(item),
            )
        )
    elif sort_mode == "newest":
        # Preserve incoming order when no timestamps exist, otherwise sort strictly newest first with stable tie-breaker.
        if any(_parse_timestamp_utc(item.get("published")) is not None for item in filtered):
            filtered.sort(
                key=lambda item: (
                    _parse_timestamp_utc(item.get("published")) is None,
                    -_ts(item) if _parse_timestamp_utc(item.get("published")) is not None else 0.0,
                    _canon_key(item),
                )
            )
    return filtered


def has_active_filters(filters: dict[str, Any]) -> bool:
    return bool(
        filters.get("publishers")
        or filters.get("country")
        or filters.get("date_range")
        or filters.get("date_from")
        or filters.get("date_to")
        or filters.get("has_image")
        or filters.get("has_analysis")
        or (filters.get("sort") and filters.get("sort") != "newest")
    )
