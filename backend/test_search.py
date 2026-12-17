import asyncio
from datetime import datetime, timezone
import json
import os
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import urlencode

from ai_analyzer import _article_text_cache, _gemini_thread_local
from auth import create_access_token, reset_rate_limits
from dependencies import get_db
from image_extractor import (
    _decode_legacy_google_news_url,
    _fetched_html_cache,
    _negative_cache,
    _resolved_url_cache,
    extract_metadata_image_from_html,
    fetch_opengraph_image,
    is_google_news_article_url,
    is_safe_fetch_url,
    is_valid_public_image_url,
    resolve_google_news_url,
)
from main import (
    _backfill_missing_images,
    _build_published_order_by,
    _extract_image_url,
    _normalize_published_date,
    _rss_query_cache,
    app,
)
from models import ArticleAnalysis, Articles, User
from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


def call_asgi_request_full(
    method: str,
    path: str,
    params: dict | None = None,
    body: dict | None = None,
    headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[int, dict, dict[str, str]]:
    """Invoke the FastAPI ASGI app and return (status, json_body, headers)."""
    query_string = urlencode(params or {}).encode("utf-8")
    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    req_headers: list[tuple[bytes, bytes]] = [(b"host", b"testserver")]
    if body is not None:
        req_headers.append((b"content-type", b"application/json"))
        req_headers.append((b"content-length", str(len(raw_body)).encode("utf-8")))
    if headers:
        req_headers.extend(headers)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query_string,
        "headers": req_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    messages: list[dict] = []
    body_sent = False

    async def receive():
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    asyncio.run(app(scope, receive, send))

    start_msg = next(m for m in messages if m["type"] == "http.response.start")
    resp_headers = {
        k.decode("latin1").lower(): v.decode("latin1")
        for k, v in start_msg.get("headers", [])
    }
    resp_body = b"".join(
        m.get("body", b"") for m in messages if m["type"] == "http.response.body"
    )
    return start_msg["status"], json.loads(resp_body.decode("utf-8")), resp_headers


def call_asgi_request(
    method: str,
    path: str,
    params: dict | None = None,
    body: dict | None = None,
    headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[int, dict]:
    """Invoke the FastAPI ASGI app directly without httpx."""
    status_code, parsed_body, _ = call_asgi_request_full(
        method, path, params=params, body=body, headers=headers
    )
    return status_code, parsed_body


def call_asgi_get(path: str, params: dict | None = None) -> tuple[int, dict]:
    return call_asgi_request("GET", path, params)


class SearchEndpointTests(unittest.TestCase):
    def setUp(self):
        _negative_cache.clear()
        _resolved_url_cache.clear()
        _fetched_html_cache.clear()
        _rss_query_cache.clear()
        _article_text_cache.clear()
        _gemini_thread_local.conn = None
        reset_rate_limits()
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Articles.metadata.create_all(bind=self.engine)
        self.TestingSessionLocal = sessionmaker(
            bind=self.engine, autoflush=False, autocommit=False
        )

        def override_get_db():
            db = self.TestingSessionLocal()
            try:
                yield db
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db

    def tearDown(self):
        app.dependency_overrides.clear()
        Articles.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    def _make_entry(
        self,
        title: str,
        link: str,
        published: str,
        summary: str,
        published_parsed=None,
    ):
        return {
            "title": title,
            "link": link,
            "published": published,
            "published_parsed": published_parsed,
            "summary": summary,
        }

    def test_search_stores_new_articles_and_prevents_duplicates(self):
        feed_entries = [
            self._make_entry(
                title="India economy grows rapidly",
                link="https://example.com/1",
                published="Tue, 15 Dec 2026 10:00:00 GMT",
                summary="Economic update from New Delhi.",
            ),
            self._make_entry(
                title="Tech hubs in India expand",
                link="https://example.com/2",
                published="Wed, 16 Dec 2026 08:30:00 GMT",
                summary="Software exports continue rising.",
            ),
            # Intra-feed duplicate link should not be inserted twice or double-counted.
            self._make_entry(
                title="Duplicate RSS entry",
                link="https://example.com/2",
                published="Wed, 16 Dec 2026 08:30:00 GMT",
                summary="Duplicate summary.",
            ),
        ]

        with patch(
            "main.feedparser.parse",
            return_value=SimpleNamespace(entries=feed_entries, bozo=0),
        ):
            status1, body1 = call_asgi_get("/search", {"query": "India"})

        self.assertEqual(status1, 200)
        self.assertEqual(body1["query"], "India")
        self.assertEqual(body1["new_articles_saved"], 2)
        self.assertEqual(body1["total_articles"], 2)
        self.assertEqual(body1["skip"], 0)
        self.assertEqual(body1["limit"], 20)
        self.assertEqual(len(body1["articles"]), 2)
        # Newest first: Dec 16 before Dec 15
        self.assertEqual(body1["articles"][0]["link"], "https://example.com/2")
        self.assertEqual(body1["articles"][0]["published"], "2026-12-16T08:30:00Z")
        self.assertEqual(body1["articles"][1]["link"], "https://example.com/1")
        self.assertEqual(body1["articles"][1]["published"], "2026-12-15T10:00:00Z")

        # Repeat the exact same search; nothing new should be saved.
        with patch(
            "main.feedparser.parse",
            return_value=SimpleNamespace(entries=feed_entries, bozo=0),
        ):
            status2, body2 = call_asgi_get("/search", {"query": "India"})

        self.assertEqual(status2, 200)
        self.assertEqual(body2["new_articles_saved"], 0)
        self.assertEqual(body2["total_articles"], 2)

        with self.TestingSessionLocal() as db:
            self.assertEqual(db.query(Articles).count(), 2)

    def test_existing_and_new_articles_combined_sorted_and_paginated(self):
        # Seed pre-existing DB rows (one matching, one unrelated).
        with self.TestingSessionLocal() as db:
            db.add_all(
                [
                    Articles(
                        title="Earlier India policy update",
                        link="https://example.com/old-india",
                        published="2026-12-10T12:00:00Z",
                        content="Earlier coverage.",
                    ),
                    Articles(
                        title="Unrelated space launch",
                        link="https://example.com/space",
                        published="2026-12-18T00:00:00Z",
                        content="Rocket news.",
                    ),
                ]
            )
            db.commit()

        # Weekday names deliberately out of chronological order alphabetically:
        # Fri (Dec 18) > Thu (Dec 17) > Sun (Dec 13) > Mon (Dec 14)? Wait:
        # Dec 18 (Fri), Dec 17 (Thu), Dec 14 (Mon), Dec 13 (Sun) -> Thu/Fri/Sun/Mon
        # ensures alphabetical weekday order would be completely wrong.
        feed_entries = [
            self._make_entry(
                title="Sunday summit in India",
                link="https://example.com/sun",
                published="Sun, 13 Dec 2026 09:00:00 GMT",
                summary="Summit details.",
            ),
            self._make_entry(
                title="Friday market report",
                link="https://example.com/fri",
                published="Fri, 18 Dec 2026 15:00:00 GMT",
                summary="Markets in India rally.",
            ),
            self._make_entry(
                title="Monday trade talks",
                link="https://example.com/mon",
                published="Mon, 14 Dec 2026 11:00:00 GMT",
                summary="Bilateral trade in India.",
            ),
            self._make_entry(
                title="Thursday infrastructure plan for India",
                link="https://example.com/thu",
                published="Thu, 17 Dec 2026 14:00:00 GMT",
                summary="Railways and roads.",
            ),
        ]

        with patch(
            "main.feedparser.parse",
            return_value=SimpleNamespace(entries=feed_entries, bozo=0),
        ):
            status, page1 = call_asgi_get(
                "/search", {"query": "India", "skip": 0, "limit": 2}
            )

        self.assertEqual(status, 200)
        self.assertEqual(page1["new_articles_saved"], 4)
        self.assertEqual(page1["total_articles"], 5)
        self.assertEqual(page1["skip"], 0)
        self.assertEqual(page1["limit"], 2)
        self.assertEqual(
            [a["link"] for a in page1["articles"]],
            ["https://example.com/fri", "https://example.com/thu"],
        )

        # Page 2 (no new RSS entries)
        with patch(
            "main.feedparser.parse",
            return_value=SimpleNamespace(entries=feed_entries, bozo=0),
        ):
            status2, page2 = call_asgi_get(
                "/search", {"query": "India", "skip": 2, "limit": 2}
            )

        self.assertEqual(status2, 200)
        self.assertEqual(page2["new_articles_saved"], 0)
        self.assertEqual(page2["total_articles"], 5)
        self.assertEqual(page2["skip"], 2)
        self.assertEqual(page2["limit"], 2)
        self.assertEqual(
            [a["link"] for a in page2["articles"]],
            ["https://example.com/mon", "https://example.com/sun"],
        )

        # Page 3 (final 1 item)
        with patch(
            "main.feedparser.parse",
            return_value=SimpleNamespace(entries=feed_entries, bozo=0),
        ):
            status3, page3 = call_asgi_get(
                "/search", {"query": "India", "skip": 4, "limit": 2}
            )

        self.assertEqual(status3, 200)
        self.assertEqual(page3["total_articles"], 5)
        self.assertEqual(
            [a["link"] for a in page3["articles"]],
            ["https://example.com/old-india"],
        )

    def test_pagination_and_query_validation_errors(self):
        invalid_cases = [
            {"query": "India", "skip": -1},
            {"query": "India", "limit": 0},
            {"query": "India", "limit": -5},
            {"query": "India", "limit": 101},
            {"query": ""},
            {"query": "   "},
        ]
        for params in invalid_cases:
            with self.subTest(params=params):
                status, _ = call_asgi_get("/search", params)
                self.assertEqual(status, 422)

    def test_normalize_published_date_formats(self):
        # published_parsed struct_time
        entry_parsed = {"published_parsed": (2026, 12, 15, 10, 30, 0, 1, 349, 0)}
        self.assertEqual(_normalize_published_date(entry_parsed), "2026-12-15T10:30:00Z")

        # RFC 2822 with non-UTC offset (+0530 -> 05:00Z)
        entry_offset = {"published": "Tue, 15 Dec 2026 10:30:00 +0530"}
        self.assertEqual(_normalize_published_date(entry_offset), "2026-12-15T05:00:00Z")

        # datetime object
        entry_dt = {
            "published": datetime(2026, 12, 15, 10, 30, 0, tzinfo=timezone.utc)
        }
        self.assertEqual(_normalize_published_date(entry_dt), "2026-12-15T10:30:00Z")

    def test_extract_and_store_img_url(self):
        # Extract from media_content, media_thumbnail, enclosure, and HTML summary
        self.assertEqual(
            _extract_image_url(
                {"media_content": [{"url": "https://cdn.example.com/a.jpg", "medium": "image"}]},
                "",
            ),
            "https://cdn.example.com/a.jpg",
        )
        self.assertEqual(
            _extract_image_url(
                {"media_thumbnail": [{"url": "//cdn.example.com/b.jpg"}]},
                "",
            ),
            "https://cdn.example.com/b.jpg",
        )
        self.assertEqual(
            _extract_image_url(
                {"enclosures": [{"href": "https://cdn.example.com/c.png", "type": "image/png"}]},
                "",
            ),
            "https://cdn.example.com/c.png",
        )
        self.assertEqual(
            _extract_image_url(
                {},
                '<p><img src="https://cdn.example.com/d.jpg?w=800&amp;h=450" /></p>',
            ),
            "https://cdn.example.com/d.jpg?w=800&h=450",
        )
        self.assertIsNone(_extract_image_url({}, "No image here"))

        feed_entries = [
            {
                "title": "India infrastructure milestone",
                "link": "https://example.com/img-1",
                "published": "Wed, 16 Dec 2026 09:00:00 GMT",
                "summary": "Highway project opens.",
                "media_content": [
                    {"url": "https://cdn.example.com/highway.jpg", "medium": "image"}
                ],
            },
            {
                "title": "India text only article",
                "link": "https://example.com/img-2",
                "published": "Tue, 15 Dec 2026 09:00:00 GMT",
                "summary": "Plain summary.",
            },
        ]

        with patch(
            "main.feedparser.parse",
            return_value=SimpleNamespace(entries=feed_entries, bozo=0),
        ):
            status, body = call_asgi_get("/search", {"query": "India"})

        self.assertEqual(status, 200)
        self.assertEqual(
            body["articles"][0]["img_url"], "https://cdn.example.com/highway.jpg"
        )
        self.assertIsNone(body["articles"][1]["img_url"])

        with self.TestingSessionLocal() as db:
            saved = db.query(Articles).filter(Articles.link == "https://example.com/img-1").one()
            self.assertEqual(saved.img_url, "https://cdn.example.com/highway.jpg")

    def test_og_metadata_priority_relative_urls_and_malformed_html(self):
        # 1. og:image > twitter:image > twitter:image:src
        html_all = """
        <html><head>
          <meta name="twitter:image:src" content="https://cdn.example.com/tw-src.jpg" />
          <meta name="twitter:image" content="https://cdn.example.com/tw.jpg" />
          <meta property="og:image" content="https://cdn.example.com/og.jpg" />
        </head></html>
        """
        self.assertEqual(
            extract_metadata_image_from_html(html_all, "https://news.example.com/story"),
            "https://cdn.example.com/og.jpg",
        )

        # 2. twitter:image > twitter:image:src when og:image absent
        html_tw = """
        <html><head>
          <meta name="twitter:image:src" content="https://cdn.example.com/tw-src.jpg" />
          <meta property="twitter:image" content="/images/tw-rel.jpg" />
        </head></html>
        """
        self.assertEqual(
            extract_metadata_image_from_html(html_tw, "https://news.example.com/articles/1"),
            "https://news.example.com/images/tw-rel.jpg",
        )

        # 3. twitter:image:src with protocol-relative URL and malformed HTML
        html_tw_src = """
        <html><head>
          <meta name="twitter:image:src" content="//cdn.example.com/fallback.png">
          <meta property="og:image" content="   ">
          <div broken>
        """
        self.assertEqual(
            extract_metadata_image_from_html(html_tw_src, "https://news.example.com/a"),
            "https://cdn.example.com/fallback.png",
        )

        # 4. Unsafe image schemes rejected
        html_bad_scheme = '<meta property="og:image" content="javascript:alert(1)" />'
        self.assertIsNone(
            extract_metadata_image_from_html(html_bad_scheme, "https://news.example.com/a")
        )

    def test_body_meta_jsonld_and_itemprop_fallbacks(self):
        # 1. og:image placed inside <body> after </head> must still be extracted
        html_body_og = """
        <html>
          <head><title>Story</title></head>
          <body>
            <div>Article body</div>
            <meta property="og:image" content="https://cdn.example.com/in-body.jpg" />
          </body>
        </html>
        """
        self.assertEqual(
            extract_metadata_image_from_html(html_body_og, "https://news.example.com/story"),
            "https://cdn.example.com/in-body.jpg",
        )

        # 2. Priority: twitter:image:src > JSON-LD > itemprop="image"
        html_priority = """
        <html><head>
          <meta name="twitter:image:src" content="https://cdn.example.com/tw-src.jpg" />
          <script type="application/ld+json">{"@type":"NewsArticle","image":"https://cdn.example.com/jsonld.jpg"}</script>
          <meta itemprop="image" content="https://cdn.example.com/itemprop.jpg" />
        </head></html>
        """
        self.assertEqual(
            extract_metadata_image_from_html(html_priority, "https://news.example.com/p"),
            "https://cdn.example.com/tw-src.jpg",
        )

        # 3. JSON-LD fallback (ImageObject + relative URL + malformed block + skips author/publisher)
        html_jsonld = """
        <html><head>
          <script type="application/ld+json">{bad json</script>
          <script type="application/ld+json">
          {
            "@context": "https://schema.org",
            "@type": "NewsArticle",
            "author": {"@type": "Person", "image": "https://cdn.example.com/avatar.jpg"},
            "image": [{"@type": "ImageObject", "url": "/media/hero-jsonld.jpg"}]
          }
          </script>
          <meta itemprop="image" content="https://cdn.example.com/itemprop.jpg" />
        </head></html>
        """
        self.assertEqual(
            extract_metadata_image_from_html(html_jsonld, "https://news.example.com/articles/1"),
            "https://news.example.com/media/hero-jsonld.jpg",
        )

        # 4. JSON-LD thumbnailUrl + ImageObject contentUrl
        html_jsonld_thumb = """
        <html><body>
          <script type="application/ld+json">
          {
            "@graph": [
              {
                "@type": "NewsArticle",
                "thumbnailUrl": {"@type": "ImageObject", "contentUrl": "https://cdn.example.com/thumb-content.jpg"}
              }
            ]
          }
          </script>
        </body></html>
        """
        self.assertEqual(
            extract_metadata_image_from_html(html_jsonld_thumb, "https://news.example.com/articles/3"),
            "https://cdn.example.com/thumb-content.jpg",
        )

        # 5. itemprop="image" fallback with relative URL & SSRF rejection
        html_itemprop_ssrf = """
        <html><body>
          <script type="application/ld+json">{"image": "http://127.0.0.1/private.jpg"}</script>
          <img itemprop="image" src="/images/itemprop-rel.png" />
        </body></html>
        """
        self.assertEqual(
            extract_metadata_image_from_html(html_itemprop_ssrf, "https://news.example.com/articles/2"),
            "https://news.example.com/images/itemprop-rel.png",
        )

    def test_ssrf_protection_blocks_private_and_local_targets(self):
        unsafe_urls = [
            "http://127.0.0.1/img.jpg",
            "http://localhost:8000/search",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/internal.png",
            "http://192.168.1.10/private.jpg",
            "http://[::1]/loopback.jpg",
            "http://service.internal/a.jpg",
            "file:///etc/passwd",
            "ftp://example.com/file.jpg",
        ]
        for url in unsafe_urls:
            with self.subTest(url=url):
                self.assertFalse(is_valid_public_image_url(url))
                self.assertFalse(is_safe_fetch_url(url))
                self.assertIsNone(fetch_opengraph_image(url))

        # Hostname resolving to a private IP must be rejected
        with patch(
            "image_extractor.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443))],
        ):
            self.assertFalse(is_safe_fetch_url("https://rebind.example.com/article"))

        # Hostname resolving to a public IP is allowed
        with patch(
            "image_extractor.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
        ):
            self.assertTrue(is_safe_fetch_url("https://example.com/article"))

        # Unsafe redirect targets must be blocked by _SafeRedirectHandler
        import urllib.error
        import urllib.request
        from image_extractor import _SafeRedirectHandler

        handler = _SafeRedirectHandler()
        req = urllib.request.Request("https://example.com/article")
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(
                req, None, 302, "Found", {}, "http://169.254.169.254/latest/meta-data/"
            )

    def test_search_fallback_og_extraction_and_avoids_refetch(self):
        feed_entries = [
            {
                "title": "India article with RSS image",
                "link": "https://publisher.example.com/with-rss-img",
                "published": "Wed, 16 Dec 2026 10:00:00 GMT",
                "summary": "Has RSS image.",
                "media_content": [
                    {"url": "https://cdn.publisher.example.com/rss.jpg", "medium": "image"}
                ],
            },
            {
                "title": "India article needing OG fallback",
                "link": "https://publisher.example.com/needs-og",
                "published": "Wed, 16 Dec 2026 09:00:00 GMT",
                "summary": "No RSS image.",
            },
            {
                "title": "India article whose page times out",
                "link": "https://publisher.example.com/timeout",
                "published": "Wed, 16 Dec 2026 08:00:00 GMT",
                "summary": "No RSS image and timeout.",
            },
            {
                "title": "India off-page article for background backfill",
                "link": "https://publisher.example.com/offpage-og",
                "published": "Tue, 15 Dec 2026 08:00:00 GMT",
                "summary": "Page 2 article.",
            },
        ]

        fetched_urls: list[str] = []

        class FakeResponse:
            def __init__(self, final_url: str, html_body: str):
                self._final_url = final_url
                self._body = html_body.encode("utf-8")
                self.headers = {"Content-Type": "text/html; charset=utf-8"}

            def geturl(self):
                return self._final_url

            def read(self, _n=-1):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def fake_open(self_opener, req, timeout=2.0):
            url = req.full_url
            fetched_urls.append(url)
            if "needs-og" in url:
                return FakeResponse(
                    url,
                    '<head><meta property="og:image" content="/assets/og-hero.jpg" /></head>',
                )
            if "offpage-og" in url:
                return FakeResponse(
                    url,
                    '<head><meta name="twitter:image" content="https://cdn.publisher.example.com/offpage.jpg" /></head>',
                )
            raise TimeoutError("timed out")

        with patch(
            "main.feedparser.parse",
            return_value=SimpleNamespace(entries=feed_entries, bozo=0),
        ), patch(
            "image_extractor.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
        ), patch(
            "image_extractor.urllib.request.OpenerDirector.open",
            new=fake_open,
        ):
            status, body = call_asgi_get("/search", {"query": "India", "limit": 3})

        self.assertEqual(status, 200)
        self.assertEqual(len(body["articles"]), 3)
        # RSS image is present immediately on the first response
        self.assertEqual(
            body["articles"][0]["img_url"],
            "https://cdn.publisher.example.com/rss.jpg",
        )
        # Missing images were enriched in BackgroundTasks (non-blocking)
        self.assertNotIn("https://publisher.example.com/with-rss-img", fetched_urls)
        self.assertIn("https://publisher.example.com/needs-og", fetched_urls)
        self.assertIn("https://publisher.example.com/offpage-og", fetched_urls)

        with self.TestingSessionLocal() as db:
            needs_og_row = (
                db.query(Articles)
                .filter(Articles.link == "https://publisher.example.com/needs-og")
                .one()
            )
            self.assertEqual(
                needs_og_row.img_url,
                "https://publisher.example.com/assets/og-hero.jpg",
            )
            offpage_row = (
                db.query(Articles)
                .filter(Articles.link == "https://publisher.example.com/offpage-og")
                .one()
            )
            self.assertEqual(
                offpage_row.img_url,
                "https://cdn.publisher.example.com/offpage.jpg",
            )

        # Repeat the search: RSS cache hits (feedparser not called), articles with
        # img_url are returned immediately and NOT re-fetched, and timeout URL is cached.
        fetched_urls.clear()
        with patch(
            "main.feedparser.parse",
            side_effect=AssertionError("RSS TTL cache should skip feedparser on repeat"),
        ), patch(
            "image_extractor.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
        ), patch(
            "image_extractor.urllib.request.OpenerDirector.open",
            new=fake_open,
        ):
            status2, body2 = call_asgi_get("/search", {"query": "India", "limit": 3})

        self.assertEqual(status2, 200)
        self.assertEqual(fetched_urls, [])
        self.assertEqual(
            body2["articles"][1]["img_url"],
            "https://publisher.example.com/assets/og-hero.jpg",
        )

        # Pagination beyond available rows still returns accurate total_articles
        status3, body3 = call_asgi_get(
            "/search", {"query": "India", "skip": 50, "limit": 20}
        )
        self.assertEqual(status3, 200)
        self.assertEqual(body3["articles"], [])
        self.assertEqual(body3["total_articles"], 4)

    def test_google_news_url_resolution_and_ssrf_checks(self):
        import base64

        self.assertTrue(
            is_google_news_article_url("https://news.google.com/rss/articles/CBMi123?oc=5")
        )
        self.assertFalse(
            is_google_news_article_url("https://www.bbc.com/news/world-123")
        )

        # Legacy base64-encoded Google News URL
        legacy_payload = b"\x08\x13\"\x1fhttps://publisher.example.com/a\xd2\x01\x00"
        legacy_token = base64.urlsafe_b64encode(legacy_payload).decode().rstrip("=")
        legacy_gnews = f"https://news.google.com/rss/articles/{legacy_token}?oc=5"

        with patch(
            "image_extractor.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
        ):
            self.assertEqual(
                _decode_legacy_google_news_url(legacy_gnews),
                "https://publisher.example.com/a",
            )

        # Legacy payload targeting loopback must be rejected
        ssrf_payload = b"\x08\x13\"\x19http://127.0.0.1/secret\xd2\x01\x00"
        ssrf_token = base64.urlsafe_b64encode(ssrf_payload).decode().rstrip("=")
        self.assertIsNone(
            _decode_legacy_google_news_url(
                f"https://news.google.com/rss/articles/{ssrf_token}?oc=5"
            )
        )

        # Modern AU_yqL Google News token resolved via batchexecute + OG extraction
        modern_payload = b"\x08\x13\"\x20AU_yqL_mock_encrypted_token_payload"
        modern_token = base64.urlsafe_b64encode(modern_payload).decode().rstrip("=")
        modern_gnews = f"https://news.google.com/rss/articles/{modern_token}?oc=5"

        class FakeResponse:
            def __init__(self, final_url: str, body: str):
                self._final_url = final_url
                self._body = body.encode("utf-8")
                self.headers = {"Content-Type": "text/html; charset=utf-8"}

            def geturl(self):
                return self._final_url

            def read(self, _n=-1):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def fake_open(self_opener, req, timeout=5.0):
            url = req.full_url
            if "news.google.com/rss/articles/" in url:
                return FakeResponse(
                    url,
                    f'<c-wiz data-n-a-id="{modern_token}" data-n-a-ts="1797379357" data-n-a-sg="sig123"></c-wiz>',
                )
            if "batchexecute" in url:
                rpc_line = json.dumps(
                    [
                        [
                            "wrb.fr",
                            "Fbv4je",
                            json.dumps(
                                [
                                    "garturlres",
                                    "https://publisher.example.com/story-1",
                                    1,
                                ]
                            ),
                        ]
                    ]
                )
                return FakeResponse(url, ")]}'\n\n" + rpc_line)
            if url == "https://publisher.example.com/story-1":
                return FakeResponse(
                    url,
                    '<head><meta property="og:image" content="https://cdn.publisher.example.com/pic.jpg" /></head>',
                )
            raise AssertionError(f"Unexpected URL: {url}")

        with patch(
            "image_extractor.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
        ), patch(
            "image_extractor.urllib.request.OpenerDirector.open",
            new=fake_open,
        ):
            self.assertEqual(
                resolve_google_news_url(modern_gnews),
                "https://publisher.example.com/story-1",
            )
            self.assertEqual(
                fetch_opengraph_image(modern_gnews),
                "https://cdn.publisher.example.com/pic.jpg",
            )

    def test_postgresql_order_by_casts_to_timestamptz(self):
        class FakeBind:
            dialect = postgresql.dialect()

        class FakeSession:
            def get_bind(self):
                return FakeBind()

        clauses = _build_published_order_by(FakeSession())
        sql_str = str(clauses[0].compile(dialect=postgresql.dialect()))
        self.assertIn("TIMESTAMP WITH TIME ZONE", sql_str)
        self.assertIn("DESC NULLS LAST", sql_str)

    def test_database_error_rolls_back_and_returns_500(self):
        with patch(
            "main.feedparser.parse",
            return_value=SimpleNamespace(entries=[], bozo=0),
        ), patch(
            "main._save_new_articles",
            side_effect=OperationalError("stmt", {}, Exception("db down")),
        ):
            status, body = call_asgi_get("/search", {"query": "India"})

        self.assertEqual(status, 500)
        self.assertIn("Database error", body["detail"])

    def test_integrity_error_recovery_via_savepoints(self):
        # Simulate a concurrent insert race: pre-check misses 'a', batch commit hits
        # IntegrityError, and savepoint fallback skips 'a' while saving 'b'.
        feed_entries = [
            self._make_entry(
                title="India article A",
                link="https://example.com/a",
                published="Tue, 15 Dec 2026 10:00:00 GMT",
                summary="Summary A",
            ),
            self._make_entry(
                title="India article B",
                link="https://example.com/b",
                published="Wed, 16 Dec 2026 10:00:00 GMT",
                summary="Summary B",
            ),
        ]
        with self.TestingSessionLocal() as db:
            db.add(
                Articles(
                    title="India article A",
                    link="https://example.com/a",
                    published="2026-12-15T10:00:00Z",
                    content="Summary A",
                )
            )
            db.commit()

        real_session_cls = self.TestingSessionLocal

        class RacingSession:
            def __init__(self):
                self._db = real_session_cls()
                self._skip_existing_check = True

            def __getattr__(self, name):
                return getattr(self._db, name)

            def query(self, *entities, **kwargs):
                q = self._db.query(*entities, **kwargs)
                if self._skip_existing_check and entities == (Articles.link,):
                    self._skip_existing_check = False
                    return SimpleNamespace(
                        filter=lambda *a, **kw: SimpleNamespace(all=lambda: [])
                    )
                return q

        def override_racing_db():
            db = RacingSession()
            try:
                yield db
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_racing_db

        with patch(
            "main.feedparser.parse",
            return_value=SimpleNamespace(entries=feed_entries, bozo=0),
        ):
            status, body = call_asgi_get("/search", {"query": "India"})

        self.assertEqual(status, 200)
        self.assertEqual(body["new_articles_saved"], 1)
        self.assertEqual(body["total_articles"], 2)
        self.assertEqual(
            [a["link"] for a in body["articles"]],
            ["https://example.com/b", "https://example.com/a"],
        )

    def test_analyze_article_endpoint_gemini_and_db_caching(self):
        with self.TestingSessionLocal() as db:
            art = Articles(
                title="India launches clean grid initiative - Example Times",
                link="https://publisher.example.com/clean-grid",
                published="2026-12-16T08:00:00Z",
                content="Short RSS snippet.",
            )
            db.add(art)
            db.commit()
            db.refresh(art)
            article_id = art.id

        # Unauthenticated request returns 401
        status_401, _ = call_asgi_request("POST", f"/articles/{article_id}/analyze")
        self.assertEqual(status_401, 401)

        # Sign up an account without setting an API key yet -> 403
        _, signup_body = call_asgi_request(
            "POST",
            "/auth/signup",
            body={
                "name": "Reader",
                "email": "reader@example.com",
                "password": "password123",
            },
        )
        auth_header = [
            (
                b"authorization",
                f"Bearer {signup_body['access_token']}".encode("utf-8"),
            )
        ]

        status_403, body_403 = call_asgi_request(
            "POST", f"/articles/{article_id}/analyze", headers=auth_header
        )
        self.assertEqual(status_403, 403)
        self.assertIn("Google API key", body_403["detail"])

        # Add user's Google API key -> unknown article now returns 404
        put_status, _ = call_asgi_request(
            "PUT",
            "/auth/api-key",
            body={"google_api_key": "AIzaSyAccountKey5555"},
            headers=auth_header,
        )
        self.assertEqual(put_status, 200)

        status_404, _ = call_asgi_request(
            "POST", "/articles/999999/analyze", headers=auth_header
        )
        self.assertEqual(status_404, 404)

        class FakePageResp:
            def __init__(self, final_url: str, body: str):
                self._final_url = final_url
                self._body = body.encode("utf-8")
                self.headers = {"Content-Type": "text/html; charset=utf-8"}

            def geturl(self):
                return self._final_url

            def read(self, _n=-1):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        gemini_calls = []

        def fake_gemini_urlopen(req, timeout=25.0):
            gemini_calls.append(req.full_url)
            payload = {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "summary": "India announced a grid modernization program.",
                                            "bias_leaning": "Center",
                                            "bias_leaning_score": 5,
                                            "bias_score": 18,
                                            "bias_explanation": "Report presents official figures alongside independent analyst views.",
                                            "key_indicators": ["Balanced sources", "Neutral wording"],
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ]
            }
            return FakePageResp(req.full_url, json.dumps(payload))

        article_html = (
            "<html><body><article>"
            "<p>India's power ministry outlined a multi-year grid modernization plan on Tuesday, "
            "targeting transmission bottlenecks across five regional grids with new battery storage.</p>"
            "<p>Independent energy analysts welcomed the storage targets while noting state utilities "
            "still face financing hurdles over the next three fiscal years.</p>"
            "</article></body></html>"
        )

        with patch(
            "image_extractor.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
        ), patch(
            "ai_analyzer.urllib.request.OpenerDirector.open",
            return_value=FakePageResp("https://publisher.example.com/clean-grid", article_html),
        ), patch(
            "ai_analyzer.urllib.request.urlopen",
            side_effect=fake_gemini_urlopen,
        ):
            status1, body1 = call_asgi_request(
                "POST", f"/articles/{article_id}/analyze", headers=auth_header
            )

        self.assertEqual(status1, 200)
        self.assertFalse(body1["cached"])
        self.assertEqual(body1["analysis_source"], "full_article")
        self.assertEqual(body1["bias_leaning"], "Center")
        self.assertEqual(body1["bias_leaning_score"], 5)
        self.assertEqual(body1["bias_score"], 18)
        self.assertEqual(len(gemini_calls), 1)

        # Second call with user's key returns DB-cached result without calling Gemini again
        with patch(
            "ai_analyzer.urllib.request.urlopen",
            side_effect=AssertionError("Should not call Gemini when cached"),
        ):
            status2, body2 = call_asgi_request(
                "POST", f"/articles/{article_id}/analyze", headers=auth_header
            )

        self.assertEqual(status2, 200)
        self.assertTrue(body2["cached"])
        self.assertEqual(body2["summary"], body1["summary"])

        with self.TestingSessionLocal() as db:
            self.assertEqual(
                db.query(ArticleAnalysis)
                .filter(ArticleAnalysis.article_id == article_id)
                .count(),
                1,
            )

    def test_get_article_images_endpoint(self):
        with self.TestingSessionLocal() as db:
            a1 = Articles(
                title="With image",
                link="https://example.com/with-img",
                published="2026-12-16T08:00:00Z",
                content="Body",
                img_url="https://cdn.example.com/1.jpg",
            )
            a2 = Articles(
                title="Without image",
                link="https://example.com/no-img",
                published="2026-12-16T07:00:00Z",
                content="Body",
                img_url=None,
            )
            db.add_all([a1, a2])
            db.commit()
            db.refresh(a1)
            db.refresh(a2)

        status, body = call_asgi_get(
            "/articles/images", {"ids": f"{a1.id},{a2.id}"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            body["images"], {str(a1.id): "https://cdn.example.com/1.jpg"}
        )

        status_bad, _ = call_asgi_get("/articles/images", {"ids": "abc"})
        self.assertEqual(status_bad, 422)

    def test_backfill_prioritizes_head_links_within_20_limit(self):
        # Older/off-page articles inserted first (lowest IDs), visible page link inserted last
        links_in_db_order = [
            f"https://publisher.example.com/offpage-{i}" for i in range(25)
        ]
        visible_link = "https://publisher.example.com/page1-visible"

        with self.TestingSessionLocal() as db:
            for i, url in enumerate(links_in_db_order):
                db.add(
                    Articles(
                        title=f"Offpage {i}",
                        link=url,
                        published="2026-12-15T08:00:00Z",
                        content="Body",
                        img_url=None,
                    )
                )
            db.add(
                Articles(
                    title="Page 1 Visible",
                    link=visible_link,
                    published="2026-12-16T09:00:00Z",
                    content="Body",
                    img_url=None,
                )
            )
            db.commit()

        requested_batches: list[dict[int, str]] = []

        def fake_batch(url_by_id):
            requested_batches.append(dict(url_by_id))
            return {aid: f"https://cdn.example.com/{aid}.jpg" for aid in url_by_id}

        prioritized_links = [visible_link, *links_in_db_order]
        with patch("main.fetch_opengraph_images_batch", side_effect=fake_batch):
            _backfill_missing_images(self.TestingSessionLocal, prioritized_links)

        self.assertEqual(len(requested_batches), 1)
        self.assertEqual(len(requested_batches[0]), 20)
        self.assertIn(visible_link, requested_batches[0].values())


class AuthAndApiKeyTests(unittest.TestCase):
    def setUp(self):
        _fetched_html_cache.clear()
        _article_text_cache.clear()
        _gemini_thread_local.conn = None
        reset_rate_limits()
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        User.metadata.create_all(bind=self.engine)
        self.TestingSessionLocal = sessionmaker(
            bind=self.engine, autoflush=False, autocommit=False
        )

        def override_get_db():
            db = self.TestingSessionLocal()
            try:
                yield db
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db

    def tearDown(self):
        app.dependency_overrides.clear()
        User.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    def test_signup_login_and_duplicate_email(self):
        status, signup_body = call_asgi_request(
            "POST",
            "/auth/signup",
            body={
                "name": "Asha Rao",
                "email": "Asha@Example.com",
                "password": "password123",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(signup_body["token_type"], "bearer")
        self.assertTrue(signup_body["access_token"])
        self.assertEqual(signup_body["user"]["email"], "asha@example.com")
        self.assertFalse(signup_body["user"]["has_google_api_key"])
        self.assertIsNone(signup_body["user"]["google_api_key_hint"])

        dup_status, _ = call_asgi_request(
            "POST",
            "/auth/signup",
            body={
                "name": "Another",
                "email": "asha@example.com",
                "password": "password123",
            },
        )
        self.assertEqual(dup_status, 409)

        bad_login_status, _ = call_asgi_request(
            "POST",
            "/auth/login",
            body={"email": "asha@example.com", "password": "wrongpassword"},
        )
        self.assertEqual(bad_login_status, 401)

        login_status, login_body = call_asgi_request(
            "POST",
            "/auth/login",
            body={"email": "ASHA@example.com", "password": "password123"},
        )
        self.assertEqual(login_status, 200)
        token = login_body["access_token"]

        me_status, me_body = call_asgi_request(
            "GET",
            "/auth/me",
            headers=[(b"authorization", f"Bearer {token}".encode("utf-8"))],
        )
        self.assertEqual(me_status, 200)
        self.assertEqual(me_body["email"], "asha@example.com")
        self.assertEqual(me_body["name"], "Asha Rao")

    def test_jwt_verification_rejects_missing_tampered_and_expired_tokens(self):
        missing_status, _ = call_asgi_request("GET", "/auth/me")
        self.assertEqual(missing_status, 401)

        status, signup_body = call_asgi_request(
            "POST",
            "/auth/signup",
            body={
                "name": "Token Tester",
                "email": "token@example.com",
                "password": "password123",
            },
        )
        self.assertEqual(status, 201)
        token = signup_body["access_token"]
        tampered = token[:-1] + ("A" if token[-1] != "A" else "B")

        tampered_status, _ = call_asgi_request(
            "GET",
            "/auth/me",
            headers=[(b"authorization", f"Bearer {tampered}".encode("utf-8"))],
        )
        self.assertEqual(tampered_status, 401)

        expired = create_access_token(
            user_id=signup_body["user"]["id"],
            email="token@example.com",
            expires_in=-10,
        )
        expired_status, _ = call_asgi_request(
            "GET",
            "/auth/me",
            headers=[(b"authorization", f"Bearer {expired}".encode("utf-8"))],
        )
        self.assertEqual(expired_status, 401)

    def test_save_and_delete_google_api_key_masks_value(self):
        status, signup_body = call_asgi_request(
            "POST",
            "/auth/signup",
            body={
                "name": "Key User",
                "email": "key@example.com",
                "password": "password123",
            },
        )
        self.assertEqual(status, 201)
        auth_header = [
            (
                b"authorization",
                f"Bearer {signup_body['access_token']}".encode("utf-8"),
            )
        ]

        put_status, put_body = call_asgi_request(
            "PUT",
            "/auth/api-key",
            body={"google_api_key": "AIzaSySecretKey123456"},
            headers=auth_header,
        )
        self.assertEqual(put_status, 200)
        self.assertTrue(put_body["has_google_api_key"])
        self.assertEqual(put_body["google_api_key_hint"], "••••3456")
        self.assertNotIn("AIzaSySecretKey123456", json.dumps(put_body))

        del_status, del_body = call_asgi_request(
            "DELETE",
            "/auth/api-key",
            headers=auth_header,
        )
        self.assertEqual(del_status, 200)
        self.assertFalse(del_body["has_google_api_key"])
        self.assertIsNone(del_body["google_api_key_hint"])

    def test_analyze_article_uses_logged_in_user_google_api_key(self):
        with self.TestingSessionLocal() as db:
            article = Articles(
                title="Policy Vote Scheduled Next Week",
                link="https://example.com/policy-vote",
                published="2026-12-16T08:00:00Z",
                content="Parliament committees met to finalize the amendment text.",
            )
            db.add(article)
            db.commit()
            db.refresh(article)
            article_id = article.id

        status, signup_body = call_asgi_request(
            "POST",
            "/auth/signup",
            body={
                "name": "Analyst",
                "email": "analyst@example.com",
                "password": "password123",
            },
        )
        self.assertEqual(status, 201)
        auth_header = [
            (
                b"authorization",
                f"Bearer {signup_body['access_token']}".encode("utf-8"),
            )
        ]

        put_status, _ = call_asgi_request(
            "PUT",
            "/auth/api-key",
            body={"google_api_key": "AIzaSyCustomUserKey9876"},
            headers=auth_header,
        )
        self.assertEqual(put_status, 200)

        captured_headers: dict[str, str] = {}

        class FakeGeminiResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self, _n=-1):
                return json.dumps(
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "text": json.dumps(
                                                {
                                                    "summary": "Committee members reviewed the bill ahead of next week's floor vote.",
                                                    "bias_score": 22,
                                                    "bias_leaning": "Center",
                                                    "leaning_score": 0,
                                                    "bias_explanation": "Straightforward procedural reporting.",
                                                }
                                            )
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ).encode("utf-8")

        def fake_urlopen(req, timeout=None):
            captured_headers.update(
                {k.lower(): v for k, v in req.header_items()}
            )
            return FakeGeminiResponse()

        _, keyless_signup = call_asgi_request(
            "POST",
            "/auth/signup",
            body={
                "name": "No Key User",
                "email": "nokey@example.com",
                "password": "password123",
            },
        )
        keyless_header = [
            (
                b"authorization",
                f"Bearer {keyless_signup['access_token']}".encode("utf-8"),
            )
        ]

        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "ignored-env-key"}, clear=False),
            patch(
                "main.fetch_article_text_for_analysis",
                return_value=("Committee members met to finalize the amendment text.", "rss_snippet"),
            ),
            patch("ai_analyzer.urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            no_auth_status, _ = call_asgi_request(
                "POST", f"/articles/{article_id}/analyze"
            )
            self.assertEqual(no_auth_status, 401)

            no_key_status, _ = call_asgi_request(
                "POST",
                f"/articles/{article_id}/analyze",
                headers=keyless_header,
            )
            self.assertEqual(no_key_status, 403)

            auth_status, analysis_body = call_asgi_request(
                "POST",
                f"/articles/{article_id}/analyze",
                headers=auth_header,
            )

        self.assertEqual(auth_status, 200)
        self.assertEqual(
            captured_headers.get("x-goog-api-key"), "AIzaSyCustomUserKey9876"
        )
        self.assertEqual(analysis_body["bias_leaning"], "Center")
        self.assertEqual(analysis_body["bias_score"], 22)

    def test_security_encryption_headers_normalization_ratelimit_and_sqli(self):
        status, signup_body, headers = call_asgi_request_full(
            "POST",
            "/auth/signup",
            body={
                "name": "Security Auditor",
                "email": "sec@example.com",
                "password": "password123",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(headers.get("x-frame-options"), "DENY")
        self.assertEqual(headers.get("cache-control"), "no-store")
        auth_header = [
            (b"authorization", f"Bearer {signup_body['access_token']}".encode("utf-8"))
        ]

        # Header injection / control characters rejected cleanly
        bad_key_status, _ = call_asgi_request(
            "PUT",
            "/auth/api-key",
            body={"google_api_key": "AIzaSyInjected\r\nKey123"},
            headers=auth_header,
        )
        self.assertEqual(bad_key_status, 422)

        # Pasted quotes and GEMINI_API_KEY= prefix are normalized, and key is encrypted at rest
        clean_status, clean_body = call_asgi_request(
            "PUT",
            "/auth/api-key",
            body={"google_api_key": ' "GEMINI_API_KEY=AIzaSyEncryptedKey7788" '},
            headers=auth_header,
        )
        self.assertEqual(clean_status, 200)
        self.assertTrue(clean_body["has_google_api_key"])
        self.assertEqual(clean_body["google_api_key_hint"], "••••7788")

        with self.TestingSessionLocal() as db:
            db_user = db.query(User).filter(User.email == "sec@example.com").first()
            self.assertIsNotNone(db_user)
            self.assertTrue(db_user.google_api_key.startswith("enc$v1$"))
            self.assertNotIn("AIzaSyEncryptedKey7788", db_user.google_api_key)

            article = Articles(
                title="Grid Reliability Update",
                link="https://example.com/grid",
                published="2026-12-16T08:00:00Z",
                content="Normal article body.",
            )
            db.add(article)
            db.commit()
            db.refresh(article)
            article_id = article.id

        # Gemini HTTP 400 error details are surfaced safely while redacting any API key
        err_payload = json.dumps(
            {
                "error": {
                    "code": 400,
                    "message": "API key not valid for AIzaSyEncryptedKey7788. Please pass a valid API key.",
                }
            }
        ).encode("utf-8")
        http_400 = HTTPError(
            url="https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
            code=400,
            msg="Bad Request",
            hdrs=None,
            fp=BytesIO(err_payload),
        )
        with (
            patch(
                "main.fetch_article_text_for_analysis",
                return_value=("Normal article body.", "rss_snippet"),
            ),
            patch("ai_analyzer.urllib.request.urlopen", side_effect=http_400),
        ):
            err_status, err_body = call_asgi_request(
                "POST", f"/articles/{article_id}/analyze", headers=auth_header
            )
        self.assertEqual(err_status, 400)
        self.assertIn("API key not valid", err_body["detail"])
        self.assertNotIn("AIzaSyEncryptedKey7788", err_body["detail"])
        self.assertIn("[REDACTED_KEY]", err_body["detail"])

        # SSRF blocks userinfo URLs and non-web ports
        self.assertFalse(is_valid_public_image_url("https://user:pass@example.com/a.jpg"))
        with patch(
            "image_extractor.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 22))],
        ):
            self.assertFalse(is_safe_fetch_url("https://example.com:22/ssh"))

        # SQL injection payload in search is safely treated as a literal query
        with patch("main.feedparser.parse", return_value={"entries": [], "bozo": False}):
            sqli_status, sqli_body = call_asgi_get(
                "/search", {"query": "' OR 1=1 --"}
            )
        self.assertEqual(sqli_status, 200)
        self.assertEqual(sqli_body["total_articles"], 0)

        # Rate limiting blocks repeated login brute force attempts
        for _ in range(8):
            attempt_status, _ = call_asgi_request(
                "POST",
                "/auth/login",
                body={"email": "sec@example.com", "password": "wrongpassword"},
            )
            self.assertEqual(attempt_status, 401)
        throttled_status, _ = call_asgi_request(
            "POST",
            "/auth/login",
            body={"email": "sec@example.com", "password": "wrongpassword"},
        )
        self.assertEqual(throttled_status, 429)

    def test_keepalive_gemini_connection_reuse_and_reconnect_and_text_cache(self):
        import http.client
        from ai_analyzer import analyze_article_with_gemini, fetch_article_text_for_analysis

        created_conns = []
        call_count = 0

        class FakeKeepAliveResp:
            def __init__(self, status_code: int, payload: dict):
                self.status = status_code
                self.reason = "OK"
                self._raw = json.dumps(payload).encode("utf-8")

            def read(self, _n=-1):
                return self._raw

        class FakeHTTPSConnection:
            def __init__(self, host, timeout=None, context=None):
                self.host = host
                created_conns.append(self)

            def request(self, method, path, body=None, headers=None):
                nonlocal call_count
                call_count += 1
                self._last_headers = headers
                if call_count == 2:
                    raise http.client.RemoteDisconnected("stale keep-alive")

            def getresponse(self):
                return FakeKeepAliveResp(
                    200,
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "text": json.dumps(
                                                {
                                                    "summary": "Fast neutral summary.",
                                                    "bias_leaning": "Center",
                                                    "bias_leaning_score": 0,
                                                    "bias_score": 15,
                                                    "bias_explanation": "Objective reporting.",
                                                    "key_indicators": ["Neutral"],
                                                }
                                            )
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                )

            def close(self):
                return None

        with patch(
            "ai_analyzer.http.client.HTTPSConnection",
            side_effect=FakeHTTPSConnection,
        ):
            res1 = analyze_article_with_gemini(
                title="Test Headline",
                article_text="Test body.",
                analysis_source="rss_snippet",
                api_key="AIzaSyKeepAliveKey12345",
            )
            # Second call encounters RemoteDisconnected on reused socket and reconnects cleanly
            res2 = analyze_article_with_gemini(
                title="Test Headline 2",
                article_text="Test body 2.",
                analysis_source="rss_snippet",
                api_key="AIzaSyKeepAliveKey12345",
            )

        self.assertEqual(res1["bias_leaning"], "Center")
        self.assertEqual(res2["bias_score"], 15)
        self.assertEqual(len(created_conns), 2)
        self.assertEqual(call_count, 3)

        # Verify article text cache skips second publisher fetch
        open_calls = 0

        class FakeHtmlResp:
            headers = {"Content-Type": "text/html; charset=utf-8"}

            def geturl(self):
                return "https://publisher.example.com/cached-story"

            def read(self, _n=-1):
                return (
                    b"<html><body><article><p>"
                    + b"Long policy paragraph with details about the energy transition. " * 6
                    + b"</p></article></body></html>"
                )

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def fake_open(_self, _req, timeout=None):
            nonlocal open_calls
            open_calls += 1
            return FakeHtmlResp()

        with (
            patch(
                "image_extractor.socket.getaddrinfo",
                return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
            ),
            patch("ai_analyzer.urllib.request.OpenerDirector.open", new=fake_open),
        ):
            txt1, src1 = fetch_article_text_for_analysis(
                "https://publisher.example.com/cached-story", "Title", "Snippet"
            )
            txt2, src2 = fetch_article_text_for_analysis(
                "https://publisher.example.com/cached-story", "Title", "Snippet"
            )

        self.assertEqual(src1, "full_article")
        self.assertEqual(src2, "full_article")
        self.assertEqual(txt1, txt2)
        self.assertEqual(open_calls, 1)

        # Verify fetch_opengraph_image populates _fetched_html_cache so analysis skips HTTP
        og_calls = 0

        class FakeOgAndBodyResp:
            headers = {"Content-Type": "text/html; charset=utf-8"}

            def geturl(self):
                return "https://publisher.example.com/shared-story"

            def read(self, _n=-1):
                return (
                    b'<html><head><meta property="og:image" content="https://cdn.example.com/shared.jpg" /></head>'
                    b"<body><article><p>"
                    + b"Detailed energy grid reporting for shared HTML cache validation across requests. " * 5
                    + b"</p></article></body></html>"
                )

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def fake_og_open(_self, _req, timeout=None):
            nonlocal og_calls
            og_calls += 1
            return FakeOgAndBodyResp()

        with (
            patch(
                "image_extractor.socket.getaddrinfo",
                return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
            ),
            patch("image_extractor.urllib.request.OpenerDirector.open", new=fake_og_open),
        ):
            img_url = fetch_opengraph_image("https://publisher.example.com/shared-story")
            shared_txt, shared_src = fetch_article_text_for_analysis(
                "https://publisher.example.com/shared-story", "Shared", "Snippet"
            )

        self.assertEqual(og_calls, 1)
        self.assertEqual(img_url, "https://cdn.example.com/shared.jpg")
        self.assertEqual(shared_src, "full_article")
        self.assertIn("Detailed energy grid reporting", shared_txt)


if __name__ == "__main__":
    unittest.main()
