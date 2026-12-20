import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import html
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import logging
import re
import socket
import ssl
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urljoin, urlparse
import zlib

from rss_cache import canonicalize_article_url

logger = logging.getLogger(__name__)

_REQUEST_TIMEOUT_SECONDS = 6.0
_GNEWS_RESOLVE_TIMEOUT_SECONDS = 6.0
_BATCH_TIMEOUT_SECONDS = 20.0
_MAX_HTML_BYTES = 262_144
_MAX_GNEWS_HTML_BYTES = 1_048_576
_MAX_REDIRECTS = 5
_NEGATIVE_CACHE_TTL_SECONDS = 900.0
_NEGATIVE_CACHE_MAX_SIZE = 1000

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_METADATA_PRIORITY = (
    "og:image",
    "og:image:secure_url",
    "og:image:url",
    "twitter:image",
    "twitter:image:src",
)
_CHROME_SKIP_TAGS = {"nav", "footer", "header", "aside", "svg", "noscript", "script", "style"}
_NOISE_IMAGE_TOKENS = (
    "favicon",
    "sprite",
    "pixel",
    "spacer",
    "1x1",
    "blank.",
    "spinner",
    "loading",
    "avatar",
    "/logo",
    "logo.",
    "badge",
    "emoji",
    "doubleclick",
    "googlesyndication",
    "scorecardresearch",
)
_GNEWS_ATTR_ID_RE = re.compile(r'data-n-a-id=["\']([^"\']+)["\']')
_GNEWS_ATTR_TS_RE = re.compile(r'data-n-a-ts=["\']([^"\']+)["\']')
_GNEWS_ATTR_SG_RE = re.compile(r'data-n-a-sg=["\']([^"\']+)["\']')

_GNEWS_RATE_LIMIT_DEFAULT_SECONDS = 90.0
_GNEWS_RATE_LIMIT_MIN_SECONDS = 30.0
_GNEWS_RATE_LIMIT_MAX_SECONDS = 300.0
_GNEWS_BATCH_SIZE = 10
_gnews_get_semaphore = threading.BoundedSemaphore(3)
_gnews_rate_limited_until = 0.0

# Bounded cache of URLs that recently yielded no metadata image to avoid hammering
# unreachable or image-less pages on repeated pagination/searches.
_negative_cache: dict[str, float] = {}
_resolved_url_cache: dict[str, str] = {}
_fetched_html_cache: dict[str, tuple[float, str]] = {}
_FETCHED_HTML_CACHE_TTL_SECONDS = 600.0
_FETCHED_HTML_CACHE_MAX_SIZE = 100
_cache_lock = threading.Lock()


def _is_gnews_rate_limited() -> bool:
    with _cache_lock:
        return time.monotonic() < _gnews_rate_limited_until


def _record_gnews_rate_limit(exc: urllib.error.HTTPError, stage: str) -> None:
    global _gnews_rate_limited_until
    retry_after_raw = None
    if exc.headers is not None:
        retry_after_raw = exc.headers.get("Retry-After")
    cooldown = _GNEWS_RATE_LIMIT_DEFAULT_SECONDS
    if retry_after_raw:
        try:
            cooldown = float(str(retry_after_raw).strip())
        except ValueError:
            cooldown = _GNEWS_RATE_LIMIT_DEFAULT_SECONDS
    cooldown = max(
        _GNEWS_RATE_LIMIT_MIN_SECONDS,
        min(_GNEWS_RATE_LIMIT_MAX_SECONDS, cooldown),
    )
    now = time.monotonic()
    with _cache_lock:
        was_limited = now < _gnews_rate_limited_until
        _gnews_rate_limited_until = max(_gnews_rate_limited_until, now + cooldown)
    if not was_limited:
        logger.warning(
            "Google News %s returned HTTP 429; pausing Google News URL resolution for %.0fs",
            stage,
            cooldown,
        )


def _store_resolved_url(article_url: str, resolved_url: str) -> None:
    cache_key = _cache_url_key(article_url)
    with _cache_lock:
        if len(_resolved_url_cache) >= _NEGATIVE_CACHE_MAX_SIZE:
            oldest = next(iter(_resolved_url_cache), None)
            if oldest is not None:
                _resolved_url_cache.pop(oldest, None)
        _resolved_url_cache[cache_key] = resolved_url


def _cache_url_key(article_url: str | None) -> str:
    if not article_url:
        return ""
    return canonicalize_article_url(article_url) or article_url


def get_cached_fetched_html(article_url: str | None) -> str | None:
    """Return recently downloaded publisher HTML for an article URL if still fresh."""
    if not article_url:
        return None
    cache_key = _cache_url_key(article_url)
    now = time.monotonic()
    with _cache_lock:
        entry = _fetched_html_cache.get(cache_key)
        if entry is None:
            return None
        expires_at, html_text = entry
        if now >= expires_at:
            _fetched_html_cache.pop(cache_key, None)
            return None
        return html_text


def _store_fetched_html(article_url: str, html_text: str) -> None:
    if not article_url or not html_text:
        return
    cache_key = _cache_url_key(article_url)
    with _cache_lock:
        if len(_fetched_html_cache) >= _FETCHED_HTML_CACHE_MAX_SIZE:
            oldest = next(iter(_fetched_html_cache), None)
            if oldest is not None:
                _fetched_html_cache.pop(oldest, None)
        _fetched_html_cache[cache_key] = (
            time.monotonic() + _FETCHED_HTML_CACHE_TTL_SECONDS,
            html_text,
        )


def _first_srcset_url(raw_srcset: str) -> str:
    for entry in raw_srcset.split(","):
        parts = entry.strip().split()
        if parts and parts[0]:
            return parts[0]
    return ""


def _parse_int_dimension(raw_val: str) -> int | None:
    digits = "".join(ch for ch in raw_val.strip() if ch.isdigit())
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


def _is_usable_webpage_image_candidate(candidate: str, attr_map: dict[str, str]) -> bool:
    if not candidate:
        return False
    lowered = candidate.strip().lower()
    if lowered.startswith("data:") or ".svg" in lowered.split("?", 1)[0]:
        return False
    if any(token in lowered for token in _NOISE_IMAGE_TOKENS):
        return False
    width = _parse_int_dimension(attr_map.get("width", ""))
    height = _parse_int_dimension(attr_map.get("height", ""))
    if (width is not None and width < 120) or (height is not None and height < 120):
        return False
    return True


class _MetadataImageParser(HTMLParser):
    """HTML parser extracting OG/Twitter meta tags, JSON-LD, itemprop, and lead webpage images."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta_images: dict[str, str] = {}
        self.link_images: list[str] = []
        self.jsonld_blocks: list[str] = []
        self.itemprop_images: list[str] = []
        self.article_body_images: list[str] = []
        self.body_images: list[str] = []
        self._in_jsonld = False
        self._jsonld_chunks: list[str] = []
        self._chrome_skip_depth = 0
        self._article_container_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs if k}

        if tag_lower == "script":
            script_type = attr_map.get("type", "").lower()
            if "ld+json" in script_type:
                self._in_jsonld = True
                self._jsonld_chunks = []
            self._chrome_skip_depth += 1
            return

        if tag_lower in _CHROME_SKIP_TAGS:
            self._chrome_skip_depth += 1
            return

        if tag_lower in ("article", "main", "figure"):
            self._article_container_depth += 1

        if tag_lower == "meta":
            key = (attr_map.get("property") or attr_map.get("name") or "").strip().lower()
            if key in _METADATA_PRIORITY and key not in self.meta_images:
                content = attr_map.get("content", "").strip()
                if content:
                    self.meta_images[key] = content

        if tag_lower == "link":
            rel_tokens = attr_map.get("rel", "").lower().split()
            if "image_src" in rel_tokens:
                href = attr_map.get("href", "").strip()
                if href:
                    self.link_images.append(href)

        itemprop_tokens = attr_map.get("itemprop", "").lower().split()
        if "image" in itemprop_tokens:
            candidate = (
                attr_map.get("content")
                or attr_map.get("src")
                or attr_map.get("data-src")
                or attr_map.get("href")
                or ""
            ).strip()
            if candidate:
                self.itemprop_images.append(candidate)

        if self._chrome_skip_depth == 0 and (
            tag_lower == "img"
            or (tag_lower == "source" and self._article_container_depth > 0)
        ):
            raw_srcset = attr_map.get("data-srcset") or attr_map.get("srcset") or ""
            candidate = (
                attr_map.get("src")
                or attr_map.get("data-src")
                or attr_map.get("data-original")
                or attr_map.get("data-lazy-src")
                or _first_srcset_url(raw_srcset)
                or ""
            ).strip()
            if _is_usable_webpage_image_candidate(candidate, attr_map):
                if self._article_container_depth > 0:
                    if len(self.article_body_images) < 12:
                        self.article_body_images.append(candidate)
                elif len(self.body_images) < 12:
                    self.body_images.append(candidate)

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower == "script" and self._in_jsonld:
            self._in_jsonld = False
            block = "".join(self._jsonld_chunks).strip()
            if block:
                self.jsonld_blocks.append(block)
            self._jsonld_chunks = []
        if tag_lower in _CHROME_SKIP_TAGS and self._chrome_skip_depth > 0:
            self._chrome_skip_depth -= 1
        if tag_lower in ("article", "main", "figure") and self._article_container_depth > 0:
            self._article_container_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._in_jsonld and data:
            self._jsonld_chunks.append(data)

    def error(self, message: str) -> None:
        # Ignore malformed HTML errors cleanly.
        return


def _is_public_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True only for globally routable, non-private IP addresses."""
    return bool(
        ip_obj.is_global
        and not (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        )
    )


def _is_disallowed_hostname(hostname: str) -> bool:
    lowered = hostname.rstrip(".").lower()
    return lowered in ("localhost", "localhost.localdomain") or lowered.endswith(
        (".local", ".internal", ".localhost")
    )


def is_valid_public_image_url(url: str | None) -> bool:
    """Validate that an extracted image URL is HTTP/HTTPS and not a local/private address."""
    if not isinstance(url, str):
        logger.warning("Rejected image URL: not a string (%r)", type(url).__name__)
        return False
    cleaned = html.unescape(url.strip())
    if not cleaned:
        logger.warning("Rejected image URL: empty string")
        return False

    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        logger.warning(
            "Rejected image URL %r: unsupported scheme=%r or missing host",
            cleaned,
            parsed.scheme,
        )
        return False

    if parsed.username or parsed.password:
        logger.warning("Rejected image URL %r: embedded userinfo not allowed", cleaned)
        return False

    hostname = parsed.hostname
    if not hostname or _is_disallowed_hostname(hostname):
        logger.warning("Rejected image URL %r: disallowed hostname %r", cleaned, hostname)
        return False

    try:
        ip_obj = ipaddress.ip_address(hostname)
        if not _is_public_ip(ip_obj):
            logger.warning("Rejected image URL %r: non-public IP %s", cleaned, ip_obj)
            return False
        return True
    except ValueError:
        return True


def is_safe_fetch_url(url: str | None) -> bool:
    """Validate that a webpage URL is safe to fetch from the server (SSRF protection)."""
    if not is_valid_public_image_url(url):
        return False

    parsed = urlparse(url.strip())
    hostname = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if port not in (80, 443):
        logger.warning("Blocked fetch URL %r: disallowed port %s", url, port)
        return False

    try:
        ip_obj = ipaddress.ip_address(hostname)
        return _is_public_ip(ip_obj)
    except ValueError:
        pass

    try:
        addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        logger.warning("Fetch URL DNS resolution failed for %r: %s", hostname, exc)
        return False

    if not addr_info:
        logger.warning("Fetch URL DNS returned no addresses for %r", hostname)
        return False

    for entry in addr_info:
        sockaddr = entry[4]
        if not sockaddr:
            return False
        resolved_ip_str = sockaddr[0].split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(resolved_ip_str)
        except ValueError:
            return False
        if not _is_public_ip(resolved_ip):
            logger.warning(
                "Blocked fetch URL %r: DNS resolved to non-public IP %s",
                url,
                resolved_ip,
            )
            return False

    return True


_TLS_CONTEXT = ssl.create_default_context()


def safe_decompress_bytes(
    raw_bytes: bytes, content_encoding: str | None, max_bytes: int
) -> bytes:
    """Safely decompress gzip/deflate HTTP payloads up to a strict uncompressed byte cap."""
    if not raw_bytes or max_bytes <= 0:
        return b""
    encoding = (content_encoding or "").lower()
    wbits: int | None = None
    if "gzip" in encoding:
        wbits = 16 + zlib.MAX_WBITS
    elif "deflate" in encoding:
        wbits = zlib.MAX_WBITS
    if wbits is None:
        return raw_bytes[:max_bytes]

    try:
        decomp = zlib.decompressobj(wbits)
        decompressed = decomp.decompress(raw_bytes, max_bytes)
        remaining = max_bytes - len(decompressed)
        if remaining > 0 and not decomp.unconsumed_tail:
            decompressed += decomp.flush(remaining)
        return decompressed[:max_bytes]
    except zlib.error:
        if "deflate" in encoding and wbits == zlib.MAX_WBITS:
            try:
                decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                decompressed = decomp.decompress(raw_bytes, max_bytes)
                remaining = max_bytes - len(decompressed)
                if remaining > 0 and not decomp.unconsumed_tail:
                    decompressed += decomp.flush(remaining)
                return decompressed[:max_bytes]
            except zlib.error:
                pass
        return raw_bytes[:max_bytes]


def _resolve_pinned_public_ips(hostname: str | None, port: int) -> list[str]:
    """Resolve hostname once, verify all returned IPs are public, and return IPv4-first candidates."""
    cleaned_host = (hostname or "").strip().strip("[]")
    if not cleaned_host or _is_disallowed_hostname(cleaned_host):
        raise urllib.error.URLError(f"Blocked unsafe hostname: {hostname!r}")
    if port not in (80, 443):
        raise urllib.error.URLError(f"Blocked unsafe port: {port}")

    try:
        ip_obj = ipaddress.ip_address(cleaned_host)
        if not _is_public_ip(ip_obj):
            raise urllib.error.URLError(f"Blocked non-public IP: {ip_obj}")
        return [str(ip_obj)]
    except ValueError:
        pass

    try:
        addr_info = socket.getaddrinfo(cleaned_host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise urllib.error.URLError(
            f"DNS resolution failed for {cleaned_host!r}: {exc}"
        ) from exc

    if not addr_info:
        raise urllib.error.URLError(f"DNS returned no addresses for {cleaned_host!r}")

    ipv4_ips: list[str] = []
    ipv6_ips: list[str] = []
    for entry in addr_info:
        sockaddr = entry[4]
        if not sockaddr:
            raise urllib.error.URLError(f"Invalid DNS address entry for {cleaned_host!r}")
        resolved_ip_str = sockaddr[0].split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(resolved_ip_str)
        except ValueError as exc:
            raise urllib.error.URLError(
                f"Malformed DNS IP for {cleaned_host!r}: {resolved_ip_str!r}"
            ) from exc
        if not _is_public_ip(resolved_ip):
            raise urllib.error.URLError(
                f"Blocked non-public resolved IP {resolved_ip} for {cleaned_host!r}"
            )
        ip_str = str(resolved_ip)
        if isinstance(resolved_ip, ipaddress.IPv4Address):
            if ip_str not in ipv4_ips:
                ipv4_ips.append(ip_str)
        else:
            if ip_str not in ipv6_ips:
                ipv6_ips.append(ip_str)

    # Prefer IPv4 first so hosts without IPv6 egress (e.g. free PaaS containers) connect cleanly.
    return [*ipv4_ips, *ipv6_ips]


def _resolve_pinned_public_ip(hostname: str | None, port: int) -> str:
    """Resolve hostname once, verify all returned IPs are public, and return one pinned IP."""
    return _resolve_pinned_public_ips(hostname, port)[0]


def _connect_to_pinned_ips(
    hostname: str | None,
    port: int,
    timeout: Any,
    source_address: Any,
) -> socket.socket:
    pinned_ips = _resolve_pinned_public_ips(hostname, port)
    last_err: OSError | None = None
    for pinned_ip in pinned_ips:
        try:
            return socket.create_connection((pinned_ip, port), timeout, source_address)
        except OSError as exc:
            last_err = exc
    if last_err is not None:
        raise last_err
    raise urllib.error.URLError(f"No reachable public IP for {hostname!r}")


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection pinned to validated public IPs from a single DNS lookup."""

    def connect(self) -> None:
        port = self.port or 80
        sock = _connect_to_pinned_ips(self.host, port, self.timeout, self.source_address)
        if getattr(self, "_tunnel_host", None):
            self.sock = sock
            self._tunnel()
        else:
            self.sock = sock


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection pinned to validated public IPs with original-host SNI verification."""

    def connect(self) -> None:
        port = self.port or 443
        sock = _connect_to_pinned_ips(self.host, port, self.timeout, self.source_address)
        if getattr(self, "_tunnel_host", None):
            self.sock = sock
            self._tunnel()
            server_hostname = self._tunnel_host
        else:
            server_hostname = self.host
        self.sock = self._context.wrap_socket(sock, server_hostname=server_hostname)


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PinnedHTTPConnection, req)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, context: ssl.SSLContext | None = None) -> None:
        super().__init__(context=context or _TLS_CONTEXT)

    def https_open(self, req):
        return self.do_open(_PinnedHTTPSConnection, req, context=self._context)


def build_safe_opener(max_redirects: int = _MAX_REDIRECTS) -> urllib.request.OpenerDirector:
    """Build an SSRF-safe urllib opener with redirect validation and DNS-pinned sockets."""
    opener = urllib.request.build_opener(
        _SafeRedirectHandler(),
        _PinnedHTTPHandler(),
        _PinnedHTTPSHandler(_TLS_CONTEXT),
    )
    opener.max_redirections = max_redirects
    return opener


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validate every redirect hop against SSRF rules before following."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved_target = urljoin(req.full_url, newurl)
        logger.info("Redirect hop (%s) %s -> %s", code, req.full_url, resolved_target)
        if not is_safe_fetch_url(resolved_target):
            logger.warning("Blocked unsafe redirect target: %s", resolved_target)
            raise urllib.error.URLError(f"Blocked unsafe redirect target: {resolved_target}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _resolve_and_validate_image_url(raw_value: str, base_url: str) -> str | None:
    """Resolve a relative/protocol-relative image URL and validate SSRF/scheme rules."""
    candidate = html.unescape(raw_value.strip())
    if not candidate:
        return None
    if candidate.startswith("//"):
        scheme = urlparse(base_url).scheme or "https"
        candidate = f"{scheme}:{candidate}"
    resolved = urljoin(base_url, candidate)
    if is_valid_public_image_url(resolved):
        return resolved
    return None


def _collect_jsonld_image_values(value: Any) -> list[str]:
    """Normalize JSON-LD image values (str, ImageObject dict, or list) into URLs."""
    urls: list[str] = []
    if isinstance(value, str):
        if value.strip():
            urls.append(value.strip())
    elif isinstance(value, dict):
        for field in ("url", "contentUrl", "@id"):
            field_val = value.get(field)
            if isinstance(field_val, str) and field_val.strip():
                urls.append(field_val.strip())
                break
    elif isinstance(value, list):
        for item in value:
            urls.extend(_collect_jsonld_image_values(item))
    return urls


def _extract_jsonld_image_candidates(blocks: list[str]) -> list[str]:
    """Extract candidate image URLs from JSON-LD script blocks."""
    candidates: list[str] = []
    skip_nested_keys = {"author", "publisher", "creator", "provider"}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key in ("image", "thumbnailUrl"):
                if key in node:
                    candidates.extend(_collect_jsonld_image_values(node[key]))
            for key, val in node.items():
                if key in ("image", "thumbnailUrl") or key.lower() in skip_nested_keys:
                    continue
                walk(val)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for raw_block in blocks:
        try:
            parsed = json.loads(raw_block)
        except Exception:
            continue
        walk(parsed)

    return candidates


def extract_metadata_image_from_html(html_text: str, base_url: str) -> str | None:
    """Parse HTML and return the highest-priority valid image metadata URL."""
    if not html_text:
        logger.info("Metadata parse skipped: empty HTML for %s", base_url)
        return None

    parser = _MetadataImageParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception as exc:
        # Attempt to use any metadata tags parsed before a parser error.
        logger.warning("HTMLParser warning for %s: %s", base_url, exc)

    jsonld_candidates = _extract_jsonld_image_candidates(parser.jsonld_blocks)

    logger.info(
        "Parsed metadata for %s: meta_keys=%s jsonld_candidates=%d itemprop_candidates=%d",
        base_url,
        list(parser.meta_images.keys()),
        len(jsonld_candidates),
        len(parser.itemprop_images),
    )

    for key in _METADATA_PRIORITY:
        raw_value = parser.meta_images.get(key)
        if not raw_value:
            continue
        resolved = _resolve_and_validate_image_url(raw_value, base_url)
        if resolved:
            logger.info("Selected %s=%s for %s", key, resolved, base_url)
            return resolved
        logger.warning(
            "Rejected candidate metadata %s=%r for %s",
            key,
            raw_value,
            base_url,
        )

    for raw_value in parser.link_images:
        resolved = _resolve_and_validate_image_url(raw_value, base_url)
        if resolved:
            logger.info("Selected link rel=image_src=%s for %s", resolved, base_url)
            return resolved
        logger.warning("Rejected candidate link[rel=image_src]=%r for %s", raw_value, base_url)

    for raw_value in jsonld_candidates:
        resolved = _resolve_and_validate_image_url(raw_value, base_url)
        if resolved:
            logger.info("Selected jsonld image=%s for %s", resolved, base_url)
            return resolved
        logger.warning("Rejected candidate jsonld image=%r for %s", raw_value, base_url)

    for raw_value in parser.itemprop_images:
        resolved = _resolve_and_validate_image_url(raw_value, base_url)
        if resolved:
            logger.info("Selected itemprop=image=%s for %s", resolved, base_url)
            return resolved
        logger.warning("Rejected candidate itemprop=image=%r for %s", raw_value, base_url)

    for raw_value in parser.article_body_images:
        resolved = _resolve_and_validate_image_url(raw_value, base_url)
        if resolved:
            logger.info("Selected webpage article <img>=%s for %s", resolved, base_url)
            return resolved

    for raw_value in parser.body_images:
        resolved = _resolve_and_validate_image_url(raw_value, base_url)
        if resolved:
            logger.info("Selected webpage body <img>=%s for %s", resolved, base_url)
            return resolved

    logger.info(
        "No og:image / twitter:image / json-ld / itemprop / body img found in HTML for %s",
        base_url,
    )
    return None


def _is_negatively_cached(url: str) -> bool:
    cache_key = _cache_url_key(url)
    with _cache_lock:
        expires_at = _negative_cache.get(cache_key)
        if expires_at is None:
            return False
        if time.monotonic() >= expires_at:
            _negative_cache.pop(cache_key, None)
            return False
        return True


def is_negatively_cached(url: str | None) -> bool:
    """Return True when url recently failed image extraction and is within negative-cache TTL."""
    if not isinstance(url, str) or not url.strip():
        return False
    return _is_negatively_cached(url.strip())


def _mark_negative_cache(url: str) -> None:
    cache_key = _cache_url_key(url)
    with _cache_lock:
        if len(_negative_cache) >= _NEGATIVE_CACHE_MAX_SIZE:
            # Evict oldest insertion
            oldest_key = next(iter(_negative_cache), None)
            if oldest_key is not None:
                _negative_cache.pop(oldest_key, None)
        _negative_cache[cache_key] = time.monotonic() + _NEGATIVE_CACHE_TTL_SECONDS


def is_google_news_article_url(url: str | None) -> bool:
    """Return True if the URL is a Google News article wrapper link."""
    if not isinstance(url, str) or not url.strip():
        return False
    parsed = urlparse(url.strip())
    hostname = (parsed.hostname or "").lower()
    return (
        parsed.scheme in ("http", "https")
        and hostname == "news.google.com"
        and (
            parsed.path.startswith("/rss/articles/")
            or parsed.path.startswith("/articles/")
        )
    )


def _decode_legacy_google_news_url(article_url: str) -> str | None:
    """Attempt fast base64 decoding for legacy (pre-AU_yqL) Google News article links."""
    token = urlparse(article_url).path.rstrip("/").split("/")[-1]
    if not token:
        return None
    padded = token + "=" * (-len(token) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded)
    except Exception:
        return None

    if b"AU_yqL" in decoded:
        return None

    http_idx = decoded.find(b"http")
    if http_idx == -1:
        return None

    url_bytes = bytearray()
    for byte in decoded[http_idx:]:
        if byte < 0x20 or byte >= 0x7F:
            break
        url_bytes.append(byte)

    candidate = url_bytes.decode("utf-8", errors="ignore").strip()
    if candidate and not is_google_news_article_url(candidate) and is_safe_fetch_url(candidate):
        return candidate
    return None


def _extract_gnews_wrapper_params(
    article_url: str,
    opener: urllib.request.OpenerDirector,
    timeout: float,
) -> tuple[str | None, tuple[str, str, str] | None]:
    """Fetch a Google News wrapper page and return (direct_url, (n_id, n_ts, n_sg))."""
    if _is_gnews_rate_limited():
        return None, None
    if not is_safe_fetch_url(article_url):
        logger.warning("Blocked unsafe Google News URL: %s", article_url)
        return None, None

    page_req = urllib.request.Request(
        article_url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
        },
        method="GET",
    )

    try:
        with _gnews_get_semaphore:
            if _is_gnews_rate_limited():
                return None, None
            with opener.open(page_req, timeout=timeout) as resp:
                final_url = resp.geturl() or article_url
                if (
                    final_url
                    and not is_google_news_article_url(final_url)
                    and (urlparse(final_url).hostname or "").lower() != "news.google.com"
                ):
                    if is_safe_fetch_url(final_url):
                        logger.info(
                            "Google News URL redirected directly %s -> %s",
                            article_url,
                            final_url,
                        )
                        _store_resolved_url(article_url, final_url)
                        return final_url, None
                    return None, None

                raw_bytes = resp.read(_MAX_GNEWS_HTML_BYTES)
                raw_bytes = safe_decompress_bytes(
                    raw_bytes,
                    resp.headers.get("Content-Encoding"),
                    _MAX_GNEWS_HTML_BYTES,
                )
                html_text = raw_bytes.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            _record_gnews_rate_limit(exc, "article page")
            return None, None
        logger.warning(
            "Google News article page fetch failed status=%s reason=%r url=%s",
            exc.code,
            exc.reason,
            article_url,
        )
        return None, None
    except Exception as exc:
        logger.warning("Google News article page fetch failed url=%r: %s", article_url, exc)
        return None, None

    id_match = _GNEWS_ATTR_ID_RE.search(html_text)
    ts_match = _GNEWS_ATTR_TS_RE.search(html_text)
    sg_match = _GNEWS_ATTR_SG_RE.search(html_text)

    if not (ts_match and sg_match):
        logger.warning(
            "Missing data-n-a-ts/sg attributes in Google News HTML for %s (bytes=%d)",
            article_url,
            len(html_text),
        )
        return None, None

    n_id = (
        id_match.group(1)
        if id_match
        else urlparse(article_url).path.rstrip("/").split("/")[-1]
    )
    return None, (n_id, ts_match.group(1), sg_match.group(1))


def _build_garturlreq_json(n_id: str, n_ts: str, n_sg: str) -> str:
    return json.dumps(
        [
            "garturlreq",
            [
                ["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1, None, None, None, None, None, 0, 1],
                "X",
                "X",
                1,
                [1, 1, 1],
                1,
                1,
                None,
                0,
                0,
                None,
                0,
            ],
            n_id,
            int(n_ts) if n_ts.isdigit() else n_ts,
            n_sg,
        ],
        separators=(",", ":"),
    )


def resolve_google_news_urls_batch(
    article_urls: list[str], timeout: float = _GNEWS_RESOLVE_TIMEOUT_SECONDS
) -> dict[str, str]:
    """Batch-resolve Google News RSS wrapper URLs via a minimal number of batchexecute POSTs."""
    resolved_map: dict[str, str] = {}
    unique_urls = list(dict.fromkeys(u for u in article_urls if u))
    if not unique_urls:
        return resolved_map

    pending_fetch: list[str] = []
    for article_url in unique_urls:
        cache_key = _cache_url_key(article_url)
        with _cache_lock:
            cached = _resolved_url_cache.get(cache_key)
        if cached:
            resolved_map[article_url] = cached
            continue

        legacy_url = _decode_legacy_google_news_url(article_url)
        if legacy_url:
            logger.info("Resolved legacy Google News URL %s -> %s", article_url, legacy_url)
            _store_resolved_url(article_url, legacy_url)
            resolved_map[article_url] = legacy_url
            continue

        pending_fetch.append(article_url)

    if not pending_fetch or _is_gnews_rate_limited():
        return resolved_map

    opener = build_safe_opener(max_redirects=_MAX_REDIRECTS)
    rpc_items: list[tuple[str, str, str, str]] = []
    if len(pending_fetch) == 1:
        url = pending_fetch[0]
        direct_url, params = _extract_gnews_wrapper_params(url, opener, timeout)
        if direct_url:
            resolved_map[url] = direct_url
        elif params is not None:
            rpc_items.append((url, params[0], params[1], params[2]))
    else:
        with ThreadPoolExecutor(max_workers=min(3, len(pending_fetch))) as pool:
            futures = {
                pool.submit(_extract_gnews_wrapper_params, url, opener, timeout): url
                for url in pending_fetch
            }
            for future in as_completed(futures):
                url = futures[future]
                try:
                    direct_url, params = future.result()
                except Exception:
                    continue
                if direct_url:
                    resolved_map[url] = direct_url
                elif params is not None:
                    rpc_items.append((url, params[0], params[1], params[2]))

    if not rpc_items or _is_gnews_rate_limited():
        return resolved_map

    batchexecute_url = "https://news.google.com/_/DotsSplashUi/data/batchexecute"
    if not is_safe_fetch_url(batchexecute_url):
        return resolved_map

    for start in range(0, len(rpc_items), _GNEWS_BATCH_SIZE):
        if _is_gnews_rate_limited():
            break
        chunk = rpc_items[start : start + _GNEWS_BATCH_SIZE]
        if len(chunk) == 1:
            req_envelope = [[["Fbv4je", _build_garturlreq_json(chunk[0][1], chunk[0][2], chunk[0][3])]]]
            by_rpc_id: dict[str, str] = {"generic": chunk[0][0]}
        else:
            req_envelope = [
                [
                    [
                        "Fbv4je",
                        _build_garturlreq_json(n_id, n_ts, n_sg),
                        None,
                        str(idx + 1),
                    ]
                    for idx, (_url, n_id, n_ts, n_sg) in enumerate(chunk)
                ]
            ]
            by_rpc_id = {str(idx + 1): url for idx, (url, *_rest) in enumerate(chunk)}

        form_body = urllib.parse.urlencode(
            {"f.req": json.dumps(req_envelope, separators=(",", ":"))}
        ).encode("utf-8")
        rpc_req = urllib.request.Request(
            batchexecute_url,
            data=form_body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                "User-Agent": _USER_AGENT,
            },
            method="POST",
        )

        try:
            with opener.open(rpc_req, timeout=timeout) as rpc_resp:
                max_rpc_bytes = max(65536, 16384 * len(chunk))
                rpc_raw = rpc_resp.read(max_rpc_bytes)
                rpc_raw = safe_decompress_bytes(
                    rpc_raw,
                    rpc_resp.headers.get("Content-Encoding") if getattr(rpc_resp, "headers", None) else None,
                    max_rpc_bytes,
                )
                rpc_text = rpc_raw.decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                _record_gnews_rate_limit(exc, "batchexecute")
                break
            logger.warning(
                "Google News batchexecute failed status=%s reason=%r batch_size=%d",
                exc.code,
                exc.reason,
                len(chunk),
            )
            continue
        except Exception as exc:
            logger.warning(
                "Google News batchexecute failed batch_size=%d: %s", len(chunk), exc
            )
            continue

        seq_idx = 0
        for line in rpc_text.splitlines():
            if "garturlres" not in line:
                continue
            try:
                outer = json.loads(line)
            except Exception as exc:
                logger.warning("Failed to parse batchexecute line: %s", exc)
                continue
            if not isinstance(outer, list):
                continue
            for entry in outer:
                if (
                    not isinstance(entry, list)
                    or len(entry) < 3
                    or entry[0] != "wrb.fr"
                    or entry[1] != "Fbv4je"
                    or not isinstance(entry[2], str)
                ):
                    continue
                try:
                    inner = json.loads(entry[2])
                    resolved_url = inner[1] if isinstance(inner, list) and len(inner) > 1 else None
                except Exception:
                    continue

                rpc_id = str(entry[6]) if len(entry) > 6 and entry[6] is not None else ""
                orig_url = by_rpc_id.get(rpc_id)
                if not orig_url and seq_idx < len(chunk):
                    orig_url = chunk[seq_idx][0]
                seq_idx += 1

                if not orig_url:
                    continue
                if isinstance(resolved_url, str) and is_safe_fetch_url(resolved_url):
                    logger.info("Resolved Google News URL %s -> %s", orig_url, resolved_url)
                    _store_resolved_url(orig_url, resolved_url)
                    resolved_map[orig_url] = resolved_url
                else:
                    logger.warning(
                        "Rejected resolved publisher URL %r for %s", resolved_url, orig_url
                    )

    return resolved_map


def resolve_google_news_url(
    article_url: str, timeout: float = _GNEWS_RESOLVE_TIMEOUT_SECONDS
) -> str | None:
    """Resolve a Google News RSS wrapper link to the original publisher URL."""
    if not article_url:
        return None
    return resolve_google_news_urls_batch([article_url], timeout=timeout).get(article_url)


def fetch_opengraph_image(
    article_url: str, timeout: float = _REQUEST_TIMEOUT_SECONDS
) -> str | None:
    """Fetch an article webpage safely and extract og:image / twitter:image metadata."""
    if not article_url:
        return None
    if _is_negatively_cached(article_url):
        logger.info("Skipping OG fetch (negatively cached): %s", article_url)
        return None

    target_url = article_url
    if is_google_news_article_url(article_url):
        target_url = resolve_google_news_url(
            article_url, timeout=max(timeout, _GNEWS_RESOLVE_TIMEOUT_SECONDS)
        )
        if not target_url:
            if not _is_gnews_rate_limited():
                _mark_negative_cache(article_url)
            return None

    if not is_safe_fetch_url(target_url):
        logger.warning("Blocked unsafe OG fetch URL: %s", target_url)
        _mark_negative_cache(article_url)
        return None

    opener = build_safe_opener(max_redirects=_MAX_REDIRECTS)
    request = urllib.request.Request(
        target_url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
        },
        method="GET",
    )

    try:
        with opener.open(request, timeout=timeout) as response:
            status_code = getattr(response, "status", None)
            final_url = response.geturl() or target_url
            content_type = (response.headers.get("Content-Type") or "").lower()
            logger.info(
                "OG fetch HTTP response: status=%s content_type=%r final_url=%s (original=%s)",
                status_code,
                content_type,
                final_url,
                article_url,
            )
            if not is_safe_fetch_url(final_url):
                logger.warning("Blocked unsafe final URL after redirects: %s", final_url)
                _mark_negative_cache(article_url)
                return None

            if content_type and not (
                "text/html" in content_type or "application/xhtml+xml" in content_type
            ):
                logger.warning(
                    "Skipping non-HTML response (%r) for %s", content_type, final_url
                )
                _mark_negative_cache(article_url)
                return None

            raw_bytes = response.read(_MAX_HTML_BYTES)
            content_encoding = response.headers.get("Content-Encoding")
            raw_bytes = safe_decompress_bytes(raw_bytes, content_encoding, _MAX_HTML_BYTES)
            charset = "utf-8"
            if hasattr(response.headers, "get_content_charset"):
                charset = response.headers.get_content_charset() or "utf-8"
            html_text = raw_bytes.decode(charset, errors="replace")
            logger.info("Read %d bytes of HTML from %s", len(raw_bytes), final_url)
            _store_fetched_html(article_url, html_text)
    except urllib.error.HTTPError as exc:
        logger.warning(
            "OG fetch HTTPError status=%s reason=%r for url=%s",
            exc.code,
            exc.reason,
            target_url,
        )
        _mark_negative_cache(article_url)
        return None
    except Exception as exc:
        logger.warning("OG fetch failed for url=%r: %s", target_url, exc)
        _mark_negative_cache(article_url)
        return None

    image_url = extract_metadata_image_from_html(html_text, final_url)
    if not image_url:
        _mark_negative_cache(article_url)
    return image_url


def fetch_opengraph_images_batch(
    url_by_id: dict[Any, str],
    max_workers: int = 10,
    per_request_timeout: float = _REQUEST_TIMEOUT_SECONDS,
    batch_timeout: float = _BATCH_TIMEOUT_SECONDS,
    on_result: Callable[[Any, str | None], None] | None = None,
) -> dict[Any, str]:
    """Fetch Open Graph images concurrently, optionally streaming each result as it finishes."""
    if not url_by_id:
        return {}

    results: dict[Any, str] = {}
    dispatch_items: list[tuple[Any, str]] = list(url_by_id.items())

    # Batch-resolve Google News URLs first so 10-20 articles use 1-2 batchexecute POSTs
    # instead of bursting concurrent RPCs and triggering HTTP 429 on shared egress IPs.
    if (
        getattr(fetch_opengraph_image, "__module__", "") == "image_extractor"
        and getattr(resolve_google_news_url, "__module__", "") == "image_extractor"
    ):
        gnews_urls = [
            url
            for _aid, url in dispatch_items
            if url and not _is_negatively_cached(url) and is_google_news_article_url(url)
        ]
        if gnews_urls:
            resolved_gnews = resolve_google_news_urls_batch(
                gnews_urls, timeout=max(per_request_timeout, _GNEWS_RESOLVE_TIMEOUT_SECONDS)
            )
            filtered: list[tuple[Any, str]] = []
            for article_id, url in dispatch_items:
                if (
                    url
                    and is_google_news_article_url(url)
                    and url not in resolved_gnews
                    and _is_gnews_rate_limited()
                ):
                    if on_result is not None:
                        try:
                            on_result(article_id, None)
                        except Exception:
                            logger.debug("Image enrichment callback failed for %r", article_id, exc_info=True)
                    continue
                filtered.append((article_id, url))
            dispatch_items = filtered

    if not dispatch_items:
        return results

    executor = ThreadPoolExecutor(max_workers=min(max_workers, len(dispatch_items)))
    future_to_id = {
        executor.submit(fetch_opengraph_image, url, per_request_timeout): article_id
        for article_id, url in dispatch_items
    }

    try:
        for future in as_completed(future_to_id, timeout=batch_timeout):
            article_id = future_to_id[future]
            try:
                image_url = future.result()
            except Exception:
                image_url = None
            if image_url:
                results[article_id] = image_url
            if on_result is not None:
                try:
                    on_result(article_id, image_url)
                except Exception:
                    logger.debug("Image enrichment callback failed for %r", article_id, exc_info=True)
    except TimeoutError:
        logger.debug("Timed out waiting for remaining OG metadata fetches")
    finally:
        for future in future_to_id:
            if not future.done():
                future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)

    return results
