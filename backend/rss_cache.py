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
