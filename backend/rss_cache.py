from dataclasses import dataclass, field
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

_TRACKING_PARAM_PREFIXES = ("utm_", "fbclid", "gclid", "mc_cid", "mc_eid", "oc")


def canonicalize_article_url(raw_url: str | None) -> str | None:
    """Normalize an article URL and strip common tracking query parameters."""
    if not isinstance(raw_url, str):
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None

    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return cleaned

    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return cleaned

    hostname = (parsed.hostname or "").lower()
    if hostname == "news.google.com":
        # Google News wrapper URLs rely on path tokens; keep path intact and drop query/fragment.
        return urlunparse((parsed.scheme, parsed.netloc.lower(), parsed.path.rstrip("/"), "", "", ""))

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not any(k.lower().startswith(prefix) for prefix in _TRACKING_PARAM_PREFIXES)
    ]
    normalized_path = parsed.path.rstrip("/") or "/"
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            normalized_path,
            "",
            urlencode(filtered_query),
            "",
        )
    )


@dataclass
class _CacheEntry:
    items: list[dict[str, Any]]
    fetched_at: float
    refreshing: bool = False
    last_error: str | None = None


@dataclass
class CacheLookupResult:
    items: list[dict[str, Any]]
    fetched_at: float | None
    is_fresh: bool
    is_stale: bool
    refresh_needed: bool


class InMemoryRSSCache:
    """Modular, single-process in-memory RSS feed cache with SWR and stale-on-error support.

    Designed behind a small method surface so it can be replaced with a shared
    cache backend (e.g., Redis) in multi-worker production deployments later.
    """

    def __init__(
        self,
        ttl_seconds: float = 240.0,
        max_entries: int = 200,
    ) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: dict[str, _CacheEntry] = {}

    def get(self, key: str) -> CacheLookupResult | None:
        """Return cached items with freshness and refresh flags without blocking."""
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            age = now - entry.fetched_at
            is_fresh = age < self.ttl_seconds
            refresh_needed = (not is_fresh) and (not entry.refreshing)
            return CacheLookupResult(
                items=[dict(item) for item in entry.items],
                fetched_at=entry.fetched_at,
                is_fresh=is_fresh,
                is_stale=not is_fresh,
                refresh_needed=refresh_needed,
            )

    def try_start_refresh(self, key: str) -> bool:
        """Claim single-flight refresh ownership for a cache key."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self._evict_if_full()
                self._entries[key] = _CacheEntry(
                    items=[], fetched_at=0.0, refreshing=True
                )
                return True
            if entry.refreshing:
                return False
            entry.refreshing = True
            return True

    def set_items(self, key: str, items: list[dict[str, Any]]) -> None:
        """Store freshly fetched RSS items and clear refreshing flag."""
        now = time.monotonic()
        copied = [dict(item) for item in items]
        with self._lock:
            if key not in self._entries:
                self._evict_if_full()
            self._entries[key] = _CacheEntry(
                items=copied,
                fetched_at=now,
                refreshing=False,
                last_error=None,
            )

    def mark_refresh_failed(self, key: str, error_message: str) -> None:
        """Retain the last valid cached items when RSS refresh fails."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return
            if not entry.items:
                self._entries.pop(key, None)
                return
            entry.refreshing = False
            entry.last_error = error_message

    def update_item_image(self, link: str, img_url: str) -> None:
        """Propagate newly extracted image URLs into cached RSS items immediately."""
        if not link or not img_url:
            return
        canonical_target = canonicalize_article_url(link) or link
        with self._lock:
            for entry in self._entries.values():
                for item in entry.items:
                    item_link = item.get("link")
                    if not item_link or item.get("img_url"):
                        continue
                    item_canonical = canonicalize_article_url(item_link) or item_link
                    if item_link == link or item_canonical == canonical_target:
                        item["img_url"] = img_url

    def get_or_fetch(
        self,
        key: str,
        fetcher: Callable[[], list[dict[str, Any]]],
    ) -> tuple[list[dict[str, Any]], bool, bool]:
        """Return (items, from_cache, refresh_in_background_needed) synchronously on cold miss."""
        lookup = self.get(key)
        if lookup is not None and lookup.items:
            return lookup.items, True, lookup.refresh_needed

        items = fetcher()
        if items:
            self.set_items(key, items)
            return [dict(item) for item in items], False, False

        # If fetch returned empty/failed, fall back to any last known non-empty cache.
        fallback = self.get(key)
        if fallback is not None and fallback.items:
            return fallback.items, True, False
        return [], False, False

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def _evict_if_full(self) -> None:
        if len(self._entries) >= self.max_entries:
            oldest_key = next(iter(self._entries), None)
            if oldest_key is not None:
                self._entries.pop(oldest_key, None)


class InMemoryImageCache:
    """Bounded canonical-link -> img_url cache with single-flight in-progress tracking."""

    def __init__(self, max_size: int = 1000) -> None:
        self.max_size = max_size
        self._lock = threading.Lock()
        self._images: dict[str, str] = {}
        self._in_flight: set[str] = set()

    @staticmethod
    def _key(link: str) -> str:
        return canonicalize_article_url(link) or link

    def get_many(self, links: list[str]) -> dict[str, str]:
        with self._lock:
            result: dict[str, str] = {}
            for link in links:
                if not isinstance(link, str) or not link:
                    continue
                cache_key = self._key(link)
                img_url = self._images.get(cache_key)
                if img_url:
                    result[link] = img_url
            return result

    def set_many(self, mapping: dict[str, str]) -> None:
        if not mapping:
            return
        with self._lock:
            for link, img_url in mapping.items():
                if not link or not img_url:
                    continue
                cache_key = self._key(link)
                if cache_key not in self._images and len(self._images) >= self.max_size:
                    oldest = next(iter(self._images), None)
                    if oldest is not None:
                        self._images.pop(oldest, None)
                self._images[cache_key] = img_url
                self._in_flight.discard(cache_key)

    def try_claim_links(self, links: list[str], limit: int = 20) -> list[str]:
        """Claim uncached, non-in-flight links (deduped by canonical URL) up to limit."""
        claimed: list[str] = []
        with self._lock:
            for link in links:
                if len(claimed) >= limit:
                    break
                if not isinstance(link, str) or not link:
                    continue
                cache_key = self._key(link)
                if cache_key in self._images or cache_key in self._in_flight:
                    continue
                self._in_flight.add(cache_key)
                claimed.append(link)
        return claimed

    def finish_link(self, link: str, img_url: str | None = None) -> None:
        if not link:
            return
        cache_key = self._key(link)
        with self._lock:
            self._in_flight.discard(cache_key)
            if img_url:
                if cache_key not in self._images and len(self._images) >= self.max_size:
                    oldest = next(iter(self._images), None)
                    if oldest is not None:
                        self._images.pop(oldest, None)
                self._images[cache_key] = img_url

    def release_links(self, links: list[str]) -> None:
        with self._lock:
            for link in links:
                if isinstance(link, str) and link:
                    self._in_flight.discard(self._key(link))

    def get_in_flight(self, links: list[str]) -> set[str]:
        with self._lock:
            return {
                link
                for link in links
                if isinstance(link, str) and link and self._key(link) in self._in_flight
            }

    def clear(self) -> None:
        with self._lock:
            self._images.clear()
            self._in_flight.clear()


@dataclass
class FeedState:
    feed_id: str
    url: str
    items: list[dict[str, Any]] = field(default_factory=list)
    etag: str | None = None
    last_modified: str | None = None
    fetched_at: float | None = None
    last_checked_at: float | None = None
    next_refresh_at: float = 0.0
    consecutive_failures: int = 0
    refreshing: bool = False
    last_status: int | None = None
    last_bytes: int = 0
    last_error: str | None = None
    supports_304: bool = False


class InMemoryFeedStore:
    """Per-feed in-memory store supporting conditional HTTP headers, scheduling, and backoff.

    Each publisher feed is tracked independently so a slow or failing publisher never
    invalidates other feeds or triggers unnecessary XML re-parsing on HTTP 304 responses.
    """

    def __init__(
        self,
        max_feeds: int = 200,
        max_items_per_feed: int = 30,
        base_backoff_seconds: float = 60.0,
        max_backoff_seconds: float = 1800.0,
    ) -> None:
        self.max_feeds = max_feeds
        self.max_items_per_feed = max_items_per_feed
        self.base_backoff_seconds = base_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self._lock = threading.Lock()
        self._feeds: dict[str, FeedState] = {}

    def _evict_if_full(self) -> None:
        if len(self._feeds) >= self.max_feeds:
            oldest_key = next(iter(self._feeds), None)
            if oldest_key is not None:
                self._feeds.pop(oldest_key, None)

    def is_due(self, feed_id: str, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        with self._lock:
            state = self._feeds.get(feed_id)
            if state is None:
                return True
            if state.refreshing:
                return False
            return ts >= state.next_refresh_at

    def try_claim_refresh(
        self,
        feed_id: str,
        url: str,
        *,
        force: bool = False,
        now: float | None = None,
    ) -> bool:
        """Atomically claim single-flight refresh ownership for one feed."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            state = self._feeds.get(feed_id)
            if state is None:
                self._evict_if_full()
                self._feeds[feed_id] = FeedState(
                    feed_id=feed_id,
                    url=url,
                    refreshing=True,
                )
                return True
            if state.refreshing:
                return False
            if (not force) and ts < state.next_refresh_at:
                return False
            state.url = url
            state.refreshing = True
            return True

    def get_conditional_headers(self, feed_id: str) -> dict[str, str]:
        """Return stored ETag/Last-Modified conditional request headers for a feed."""
        headers: dict[str, str] = {}
        with self._lock:
            state = self._feeds.get(feed_id)
            if state is None or not state.items:
                return headers
            if state.etag:
                headers["If-None-Match"] = state.etag
            if state.last_modified:
                headers["If-Modified-Since"] = state.last_modified
        return headers

    def record_success(
        self,
        feed_id: str,
        url: str,
        items: list[dict[str, Any]],
        *,
        refresh_interval: float,
        etag: str | None = None,
        last_modified: str | None = None,
        status_code: int = 200,
        byte_size: int = 0,
        now: float | None = None,
    ) -> None:
        ts = time.monotonic() if now is None else now
        bounded_items = [dict(item) for item in items[: self.max_items_per_feed]]
        with self._lock:
            state = self._feeds.get(feed_id)
            if state is None:
                self._evict_if_full()
                state = FeedState(feed_id=feed_id, url=url)
                self._feeds[feed_id] = state
            state.url = url
            state.items = bounded_items
            if etag is not None:
                state.etag = etag.strip() or None
            if last_modified is not None:
                state.last_modified = last_modified.strip() or None
            state.fetched_at = ts
            state.last_checked_at = ts
            state.next_refresh_at = ts + max(1.0, float(refresh_interval))
            state.consecutive_failures = 0
            state.refreshing = False
            state.last_status = status_code
            state.last_bytes = max(0, int(byte_size))
            state.last_error = None

    def record_not_modified(
        self,
        feed_id: str,
        *,
        refresh_interval: float,
        etag: str | None = None,
        last_modified: str | None = None,
        now: float | None = None,
    ) -> None:
        ts = time.monotonic() if now is None else now
        with self._lock:
            state = self._feeds.get(feed_id)
            if state is None:
                return
            if etag is not None:
                state.etag = etag.strip() or state.etag
            if last_modified is not None:
                state.last_modified = last_modified.strip() or state.last_modified
            state.last_checked_at = ts
            state.next_refresh_at = ts + max(1.0, float(refresh_interval))
            state.consecutive_failures = 0
            state.refreshing = False
            state.last_status = 304
            state.last_bytes = 0
            state.last_error = None
            state.supports_304 = True

    def record_failure(
        self,
        feed_id: str,
        url: str,
        error_message: str,
        *,
        status_code: int | None = None,
        now: float | None = None,
    ) -> float:
        ts = time.monotonic() if now is None else now
        with self._lock:
            state = self._feeds.get(feed_id)
            if state is None:
                self._evict_if_full()
                state = FeedState(feed_id=feed_id, url=url)
                self._feeds[feed_id] = state
            state.consecutive_failures += 1
            backoff = min(
                self.max_backoff_seconds,
                self.base_backoff_seconds * (2 ** (state.consecutive_failures - 1)),
            )
            state.last_checked_at = ts
            state.next_refresh_at = ts + backoff
            state.refreshing = False
            state.last_status = status_code
            state.last_error = error_message[:300]
            return backoff

    def get_items(self, feed_id: str) -> list[dict[str, Any]]:
        with self._lock:
            state = self._feeds.get(feed_id)
            if state is None:
                return []
            return [dict(item) for item in state.items]

    def get_items_for_feeds(self, feed_ids: list[str] | tuple[str, ...]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        with self._lock:
            for fid in feed_ids:
                state = self._feeds.get(fid)
                if state is not None and state.items:
                    result.extend(dict(item) for item in state.items)
        return result

    def update_item_image(self, link: str, img_url: str) -> None:
        if not link or not img_url:
            return
        canonical_target = canonicalize_article_url(link) or link
        with self._lock:
            for state in self._feeds.values():
                for item in state.items:
                    item_link = item.get("link")
                    if not item_link or item.get("img_url"):
                        continue
                    item_canonical = canonicalize_article_url(item_link) or item_link
                    if item_link == link or item_canonical == canonical_target:
                        item["img_url"] = img_url

    def get_state(self, feed_id: str) -> FeedState | None:
        with self._lock:
            state = self._feeds.get(feed_id)
            if state is None:
                return None
            return FeedState(
                feed_id=state.feed_id,
                url=state.url,
                items=[dict(item) for item in state.items],
                etag=state.etag,
                last_modified=state.last_modified,
                fetched_at=state.fetched_at,
                last_checked_at=state.last_checked_at,
                next_refresh_at=state.next_refresh_at,
                consecutive_failures=state.consecutive_failures,
                refreshing=state.refreshing,
                last_status=state.last_status,
                last_bytes=state.last_bytes,
                last_error=state.last_error,
                supports_304=state.supports_304,
            )

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "tracked_feeds": len(self._feeds),
                "feeds_with_items": sum(1 for s in self._feeds.values() if s.items),
                "feeds_in_backoff": sum(
                    1 for s in self._feeds.values() if s.consecutive_failures > 0
                ),
                "feeds_supporting_304": sum(
                    1 for s in self._feeds.values() if s.supports_304
                ),
                "total_cached_items": sum(len(s.items) for s in self._feeds.values()),
            }

    def clear(self) -> None:
        with self._lock:
            self._feeds.clear()
