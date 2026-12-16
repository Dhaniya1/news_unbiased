from html.parser import HTMLParser
import json
import logging
import os
from pathlib import Path
import urllib.error
import urllib.request
from typing import Any

from dotenv import load_dotenv

from image_extractor import (
    _SafeRedirectHandler,
    is_google_news_article_url,
    is_safe_fetch_url,
    resolve_google_news_url,
)

logger = logging.getLogger(__name__)

_DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
_MAX_ARTICLE_HTML_BYTES = 524_288
_MAX_ANALYSIS_TEXT_CHARS = 12_000
_FETCH_TIMEOUT_SECONDS = 4.0
_GEMINI_TIMEOUT_SECONDS = 25.0
_ALLOWED_LEANINGS = ("Left", "Center-Left", "Center", "Center-Right", "Right")
_SKIP_TEXT_TAGS = {"script", "style", "noscript", "nav", "footer", "header", "aside", "svg"}


class _PlainTextParser(HTMLParser):
    """Strip HTML tags cleanly for RSS snippets."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        cleaned = data.strip()
        if cleaned:
            self.parts.append(cleaned)

    def error(self, message: str) -> None:
        return


class _ArticleBodyParser(HTMLParser):
    """Extract readable paragraph text from publisher article HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_paragraph = False
        self._in_article_depth = 0
        self._article_paragraphs: list[str] = []
        self._all_paragraphs: list[str] = []
        self._current_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _SKIP_TEXT_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in ("article", "main"):
            self._in_article_depth += 1
        if t in ("p", "h1", "h2", "h3"):
            self._in_paragraph = True
            self._current_chunks = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _SKIP_TEXT_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t in ("p", "h1", "h2", "h3") and self._in_paragraph:
            self._in_paragraph = False
            paragraph = " ".join("".join(self._current_chunks).split())
            self._current_chunks = []
            if len(paragraph) >= 30:
                self._all_paragraphs.append(paragraph)
                if self._in_article_depth > 0:
                    self._article_paragraphs.append(paragraph)
        if t in ("article", "main") and self._in_article_depth > 0:
            self._in_article_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and self._in_paragraph and data:
            self._current_chunks.append(data)

    def error(self, message: str) -> None:
        return

    def get_text(self) -> str:
        chosen = (
            self._article_paragraphs
            if len(" ".join(self._article_paragraphs)) >= 200
            else self._all_paragraphs
        )
        return "\n\n".join(chosen)[:_MAX_ANALYSIS_TEXT_CHARS]


def strip_html_text(raw_html: str | None) -> str:
    """Convert an HTML snippet into plain text."""
    if not raw_html:
        return ""
    parser = _PlainTextParser()
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:
        pass
    return " ".join(parser.parts)


def fetch_article_text_for_analysis(
    article_url: str | None, fallback_title: str | None, fallback_content: str | None
) -> tuple[str, str]:
    """Fetch publisher article body text, falling back to RSS title + snippet."""
    snippet_text = strip_html_text(fallback_content)
    fallback_text = "\n".join(
        part for part in ((fallback_title or "").strip(), snippet_text) if part
    )

    if not article_url:
        return fallback_text, "rss_snippet"

    target_url = article_url
    if is_google_news_article_url(article_url):
        resolved = resolve_google_news_url(article_url)
        if not resolved:
            return fallback_text, "rss_snippet"
        target_url = resolved

    if not is_safe_fetch_url(target_url):
        return fallback_text, "rss_snippet"

    opener = urllib.request.build_opener(_SafeRedirectHandler())
    opener.max_redirections = 5
    request = urllib.request.Request(
        target_url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        },
        method="GET",
    )

    try:
        with opener.open(request, timeout=_FETCH_TIMEOUT_SECONDS) as response:
            final_url = response.geturl() or target_url
            if not is_safe_fetch_url(final_url):
                return fallback_text, "rss_snippet"
            ctype = (response.headers.get("Content-Type") or "").lower()
            if ctype and not ("text/html" in ctype or "application/xhtml+xml" in ctype):
                return fallback_text, "rss_snippet"
            raw_bytes = response.read(_MAX_ARTICLE_HTML_BYTES)
            charset = "utf-8"
            if hasattr(response.headers, "get_content_charset"):
                charset = response.headers.get_content_charset() or "utf-8"
            html_text = raw_bytes.decode(charset, errors="replace")
    except Exception as exc:
        logger.info("Article body fetch unavailable for %s (%s); using RSS snippet", target_url, exc)
        return fallback_text, "rss_snippet"

    parser = _ArticleBodyParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        pass

    extracted_body = parser.get_text()
    if len(extracted_body) >= 200:
        combined = f"Title: {fallback_title or ''}\n\n{extracted_body}"
        return combined[:_MAX_ANALYSIS_TEXT_CHARS], "full_article"

    return fallback_text, "rss_snippet"


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _normalize_leaning(raw: Any, score: int) -> str:
    if score <= -50:
        return "Left"
    if score <= -15:
        return "Center-Left"
    if score < 15:
        return "Center"
    if score < 50:
        return "Center-Right"
    return "Right"


def analyze_article_with_gemini(
    title: str | None,
    article_text: str,
    analysis_source: str,
) -> dict[str, Any]:
    """Call Google Gemini API to generate a neutral summary and bias metrics."""
    if "GEMINI_API_KEY" not in os.environ:
        load_dotenv(Path(__file__).resolve().parent / ".env", override=False)

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    model = os.getenv("GEMINI_MODEL", _DEFAULT_GEMINI_MODEL).strip() or _DEFAULT_GEMINI_MODEL
    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    )

    source_note = (
        "full article text"
        if analysis_source == "full_article"
        else "headline and RSS snippet only (publisher page was inaccessible)"
    )
    prompt = (
        "You are a media-literacy and political-framing analyst (similar to AllSides / Ad Fontes Media).\n"
        f"Analyze the following news item (based on {source_note}) and return a JSON object with:\n"
        "- summary: a concise, neutral 2-3 sentence factual summary without taking sides.\n"
        "- bias_leaning: one of 'Left', 'Center-Left', 'Center', 'Center-Right', 'Right'.\n"
        "- bias_leaning_score: integer from -100 (strong Left / progressive / anti-right framing) "
        "to +100 (strong Right / conservative / nationalist / anti-left framing), 0 = genuinely apolitical or evenly balanced.\n"
        "  IMPORTANT scoring rules:\n"
        "  * Do NOT default to 0 merely because an article uses quotes or straight-news tone.\n"
        "  * Evaluate which political side, party narrative, or ideological framing the headline, story selection, "
        "and quoted sources amplify or criticize across global/regional politics (e.g., progressive/labor/welfare/"
        "criticism of conservative or right-wing parties leans Left or Center-Left; conservative/nationalist/"
        "market-deregulation/criticism of left-liberal or opposition parties leans Right or Center-Right).\n"
        "  * Reserve 0 and 'Center' for non-political topics (science, tech, weather, sports) or coverage giving "
        "roughly equal weight to opposing political perspectives.\n"
        "  * Score ranges: Left (-100 to -50), Center-Left (-49 to -15), Center (-14 to +14), "
        "Center-Right (+15 to +49), Right (+50 to +100).\n"
        "- bias_score: integer from 0 (completely neutral/objective reporting) to 100 "
        "(heavily biased, loaded language, or one-sided framing).\n"
        "- bias_explanation: 1-2 sentences explaining both the political leaning and bias intensity.\n"
        "- key_indicators: array of up to 4 short phrases highlighting framing, loaded words, "
        "source balance, or neutral factual tone.\n\n"
        f"Headline: {title or 'Untitled'}\n\n"
        f"Content:\n{article_text or (title or '')}"
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {
                    "summary": {"type": "STRING"},
                    "bias_leaning": {
                        "type": "STRING",
                        "enum": list(_ALLOWED_LEANINGS),
                    },
                    "bias_leaning_score": {"type": "INTEGER"},
                    "bias_score": {"type": "INTEGER"},
                    "bias_explanation": {"type": "STRING"},
                    "key_indicators": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                },
                "required": [
                    "summary",
                    "bias_leaning",
                    "bias_leaning_score",
                    "bias_score",
                    "bias_explanation",
                    "key_indicators",
                ],
            },
        },
    }

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=_GEMINI_TIMEOUT_SECONDS) as resp:
            resp_data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        logger.warning("Gemini API HTTPError status=%s reason=%r", exc.code, exc.reason)
        raise ValueError(f"Gemini API returned HTTP {exc.code}.") from exc
    except Exception as exc:
        logger.warning("Gemini API request failed: %s", exc)
        raise ValueError("Failed to contact Gemini API.") from exc

    try:
        raw_text = resp_data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(raw_text)
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
        logger.warning("Unexpected Gemini API response structure: %s", exc)
        raise ValueError("Gemini API returned an invalid response format.") from exc

    leaning_score = _clamp_int(parsed.get("bias_leaning_score"), -100, 100, 0)
    bias_score = _clamp_int(parsed.get("bias_score"), 0, 100, 25)
    leaning_label = _normalize_leaning(parsed.get("bias_leaning"), leaning_score)

    raw_indicators = parsed.get("key_indicators") or []
    indicators = [
        str(item).strip()
        for item in raw_indicators
        if isinstance(item, str) and item.strip()
    ][:4]

    summary = str(parsed.get("summary") or "").strip() or (title or "Summary unavailable.")
    explanation = (
        str(parsed.get("bias_explanation") or "").strip()
        or "No additional bias details provided."
    )

    return {
        "summary": summary,
        "bias_leaning": leaning_label,
        "bias_leaning_score": leaning_score,
        "bias_score": bias_score,
        "bias_explanation": explanation,
        "key_indicators": indicators,
    }
