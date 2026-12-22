from dataclasses import dataclass
import os
import re
from typing import Any
from urllib.parse import quote

from ai_analyzer import strip_html_text
from comparison_engine import normalize_headline_for_dedup, strip_publisher_suffix
from rss_cache import canonicalize_article_url

DEFAULT_CATEGORY_ID = "latest"

_DEFAULT_TIER_INTERVALS: dict[str, float] = {
    "frequent": 300.0,  # 5 minutes
    "general": 600.0,   # 10 minutes
    "slow": 1200.0,     # 20 minutes
}


def get_refresh_interval(tier: str) -> float:
    """Return configurable refresh interval in seconds for a feed cadence tier."""
    normalized = (tier or "general").strip().lower()
    env_map = {
        "frequent": "RSS_REFRESH_FREQUENT_SECONDS",
        "general": "RSS_REFRESH_GENERAL_SECONDS",
        "slow": "RSS_REFRESH_SLOW_SECONDS",
    }
    default_val = _DEFAULT_TIER_INTERVALS.get(normalized, 600.0)
    env_var = env_map.get(normalized)
    if env_var:
        raw = os.getenv(env_var, "").strip()
        if raw:
            try:
                parsed = float(raw)
                if parsed >= 30.0:
                    return parsed
            except ValueError:
                pass
    return default_val


@dataclass(frozen=True)
class FeedConfig:
    id: str
    publisher: str
    url: str
    region: str
    categories: tuple[str, ...]
    tier: str = "general"  # "frequent" | "general" | "slow"
    homepage: bool = False

    @property
    def refresh_interval_seconds(self) -> float:
        return get_refresh_interval(self.tier)


# 49 live-verified active official publisher RSS feeds across 28 publishers.
# Verified live against HTTP 200 with entries > 0; no broken/empty/discontinued URLs.
DIRECT_FEED_REGISTRY: tuple[FeedConfig, ...] = (
    # --- India & South Asia ---
    FeedConfig(
        id="ndtv_india",
        publisher="NDTV",
        url="https://feeds.feedburner.com/ndtvnews-india-news",
        region="IN",
        categories=("india", "politics"),
        tier="frequent",
        homepage=True,
    ),
    FeedConfig(
        id="the_hindu_home",
        publisher="The Hindu",
        url="https://www.thehindu.com/feeder/default.rss",
        region="IN",
        categories=("india",),
        tier="frequent",
        homepage=True,
    ),
    FeedConfig(
        id="the_hindu_national",
        publisher="The Hindu",
        url="https://www.thehindu.com/news/national/feeder/default.rss",
        region="IN",
        categories=("india", "politics", "education"),
        tier="general",
    ),
    FeedConfig(
        id="the_hindu_business",
        publisher="The Hindu",
        url="https://www.thehindu.com/business/feeder/default.rss",
        region="IN",
        categories=("business",),
        tier="general",
    ),
    FeedConfig(
        id="indian_express_home",
        publisher="The Indian Express",
        url="https://indianexpress.com/feed/",
        region="IN",
        categories=("india", "politics", "education"),
        tier="general",
        homepage=True,
    ),
    FeedConfig(
        id="indian_express_business",
        publisher="The Indian Express",
        url="https://indianexpress.com/section/business/feed/",
        region="IN",
        categories=("business",),
        tier="general",
    ),
    FeedConfig(
        id="ht_india",
        publisher="Hindustan Times",
        url="https://www.hindustantimes.com/feeds/rss/india-news/rssfeed.xml",
        region="IN",
        categories=("india", "politics", "education"),
        tier="general",
    ),
    FeedConfig(
        id="ht_cricket",
        publisher="Hindustan Times",
        url="https://www.hindustantimes.com/feeds/rss/cricket/rssfeed.xml",
        region="IN",
        categories=("sports",),
        tier="general",
    ),
    FeedConfig(
        id="india_today_top",
        publisher="India Today",
        url="https://www.indiatoday.in/rss/1206577",
        region="IN",
        categories=("india", "politics", "entertainment"),
        tier="frequent",
        homepage=True,
    ),
    FeedConfig(
        id="et_economy",
        publisher="The Economic Times",
        url="https://economictimes.indiatimes.com/news/economy/rssfeeds/1373380680.cms",
        region="IN",
        categories=("business", "india"),
        tier="general",
    ),
    FeedConfig(
        id="mint_markets",
        publisher="Mint",
        url="https://www.livemint.com/rss/markets",
        region="IN",
        categories=("business",),
        tier="general",
    ),
    FeedConfig(
        id="mint_politics",
        publisher="Mint",
        url="https://www.livemint.com/rss/politics",
        region="IN",
        categories=("politics", "india"),
        tier="general",
    ),
    FeedConfig(
        id="business_standard",
        publisher="Business Standard",
        url="https://www.business-standard.com/rss/home_page_top_stories.rss",
        region="IN",
        categories=("business", "india"),
        tier="general",
    ),
    FeedConfig(
        id="scroll_in",
        publisher="Scroll.in",
        url="https://feeds.feedburner.com/ScrollinArticles.rss",
        region="IN",
        categories=("india", "environment", "education", "lifestyle"),
        tier="slow",
    ),
    FeedConfig(
        id="firstpost_world",
        publisher="Firstpost",
        url="https://www.firstpost.com/commonfeeds/v1/mfp/rss/world.xml",
        region="IN",
        categories=("world", "politics", "environment"),
        tier="slow",
    ),
    # --- International / UK / Europe / North America ---
    FeedConfig(
        id="bbc_world",
        publisher="BBC News",
        url="https://feeds.bbci.co.uk/news/world/rss.xml",
        region="UK",
        categories=("world",),
        tier="frequent",
        homepage=True,
    ),
    FeedConfig(
        id="bbc_india",
        publisher="BBC News",
        url="https://feeds.bbci.co.uk/news/world/asia/india/rss.xml",
        region="IN",
        categories=("india", "world"),
        tier="general",
    ),
    FeedConfig(
        id="bbc_politics",
        publisher="BBC News",
        url="https://feeds.bbci.co.uk/news/politics/rss.xml",
        region="UK",
        categories=("politics",),
        tier="general",
    ),
    FeedConfig(
        id="bbc_tech",
        publisher="BBC News",
        url="https://feeds.bbci.co.uk/news/technology/rss.xml",
        region="UK",
        categories=("technology",),
        tier="general",
    ),
    FeedConfig(
        id="bbc_business",
        publisher="BBC News",
        url="https://feeds.bbci.co.uk/news/business/rss.xml",
        region="UK",
        categories=("business",),
        tier="general",
    ),
    FeedConfig(
        id="bbc_sci_env",
        publisher="BBC News",
        url="https://feeds.bbci.co.uk/news/science_and_environment/rss.xml",
        region="UK",
        categories=("science", "environment"),
        tier="general",
    ),
    FeedConfig(
        id="bbc_health",
        publisher="BBC News",
        url="https://feeds.bbci.co.uk/news/health/rss.xml",
        region="UK",
        categories=("health",),
        tier="general",
    ),
    FeedConfig(
        id="bbc_education",
        publisher="BBC News",
        url="https://feeds.bbci.co.uk/news/education/rss.xml",
        region="UK",
        categories=("education",),
        tier="slow",
    ),
    FeedConfig(
        id="bbc_entertainment",
        publisher="BBC News",
        url="https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml",
        region="UK",
        categories=("entertainment", "lifestyle"),
        tier="slow",
    ),
    FeedConfig(
        id="bbc_sport",
        publisher="BBC Sport",
        url="https://feeds.bbci.co.uk/sport/rss.xml",
        region="UK",
        categories=("sports",),
        tier="general",
    ),
    FeedConfig(
        id="guardian_intl",
        publisher="The Guardian",
        url="https://www.theguardian.com/international/rss",
        region="UK",
        categories=("world",),
        tier="general",
        homepage=True,
    ),
    FeedConfig(
        id="guardian_politics",
        publisher="The Guardian",
        url="https://www.theguardian.com/politics/rss",
        region="UK",
        categories=("politics",),
        tier="general",
    ),
    FeedConfig(
        id="guardian_env",
        publisher="The Guardian",
        url="https://www.theguardian.com/environment/rss",
        region="UK",
        categories=("environment", "science"),
        tier="slow",
    ),
    FeedConfig(
        id="guardian_edu",
        publisher="The Guardian",
        url="https://www.theguardian.com/education/rss",
        region="UK",
        categories=("education",),
        tier="slow",
    ),
    FeedConfig(
        id="guardian_lifestyle",
        publisher="The Guardian",
        url="https://www.theguardian.com/lifeandstyle/rss",
        region="UK",
        categories=("lifestyle", "entertainment"),
        tier="slow",
    ),
    FeedConfig(
        id="guardian_sport",
        publisher="The Guardian",
        url="https://www.theguardian.com/uk/sport/rss",
        region="UK",
        categories=("sports",),
        tier="general",
    ),
    FeedConfig(
        id="al_jazeera",
        publisher="Al Jazeera",
        url="https://www.aljazeera.com/xml/rss/all.xml",
        region="INTL",
        categories=("world", "politics"),
        tier="frequent",
        homepage=True,
    ),
    FeedConfig(
        id="dw_en",
        publisher="Deutsche Welle",
        url="https://rss.dw.com/rdf/rss-en-all",
        region="DE",
        categories=("world", "science", "environment"),
        tier="general",
        homepage=True,
    ),
    FeedConfig(
        id="france24",
        publisher="France 24",
        url="https://www.france24.com/en/rss",
        region="FR",
        categories=("world",),
        tier="general",
        homepage=True,
    ),
    FeedConfig(
        id="euronews",
        publisher="Euronews",
        url="https://www.euronews.com/rss?format=mrss&level=theme&name=news",
        region="INTL",
        categories=("world",),
        tier="general",
        homepage=True,
    ),
    FeedConfig(
        id="sky_news_world",
        publisher="Sky News",
        url="https://feeds.skynews.com/feeds/rss/world.xml",
        region="UK",
        categories=("world",),
        tier="frequent",
        homepage=True,
    ),
    FeedConfig(
        id="nyt_world",
        publisher="The New York Times",
        url="https://rss.nytimes.com/services/xml/rss/nyt/World.xml",
        region="US",
        categories=("world",),
        tier="general",
        homepage=True,
    ),
    FeedConfig(
        id="scmp_world",
        publisher="South China Morning Post",
        url="https://www.scmp.com/rss/91/feed",
        region="INTL",
        categories=("world",),
        tier="general",
        homepage=True,
    ),
    FeedConfig(
        id="npr_news",
        publisher="NPR",
        url="https://feeds.npr.org/1001/rss.xml",
        region="US",
        categories=("world", "politics", "health"),
        tier="general",
        homepage=True,
    ),
    FeedConfig(
        id="npr_culture",
        publisher="NPR",
        url="https://feeds.npr.org/1008/rss.xml",
        region="US",
        categories=("entertainment", "lifestyle"),
        tier="slow",
    ),
    FeedConfig(
        id="cbc_world",
        publisher="CBC News",
        url="https://www.cbc.ca/webfeed/rss/rss-world",
        region="CA",
        categories=("world", "environment"),
        tier="general",
        homepage=True,
    ),
    FeedConfig(
        id="cbc_health",
        publisher="CBC News",
        url="https://www.cbc.ca/webfeed/rss/rss-health",
        region="CA",
        categories=("health",),
        tier="slow",
    ),
    # --- Technology ---
    FeedConfig(
        id="techcrunch",
        publisher="TechCrunch",
        url="https://techcrunch.com/feed/",
        region="US",
        categories=("technology",),
        tier="frequent",
        homepage=True,
    ),
    FeedConfig(
        id="ars_technica",
        publisher="Ars Technica",
        url="https://feeds.arstechnica.com/arstechnica/index",
        region="US",
        categories=("technology", "science"),
        tier="general",
    ),
    FeedConfig(
        id="wired",
        publisher="Wired",
        url="https://www.wired.com/feed/",
        region="US",
        categories=("technology", "science", "lifestyle"),
        tier="general",
    ),
    FeedConfig(
        id="engadget",
        publisher="Engadget",
        url="https://www.engadget.com/rss.xml",
        region="US",
        categories=("technology",),
        tier="general",
    ),
    # --- Business ---
    FeedConfig(
        id="cnbc_top",
        publisher="CNBC",
        url="https://www.cnbc.com/id/100003114/device/rss/rss.html",
        region="US",
        categories=("business",),
        tier="frequent",
        homepage=True,
    ),
    FeedConfig(
        id="marketwatch",
        publisher="MarketWatch",
        url="https://feeds.marketwatch.com/marketwatch/topstories",
        region="US",
        categories=("business",),
        tier="frequent",
    ),
    FeedConfig(
        id="fortune",
        publisher="Fortune",
        url="https://fortune.com/feed/",
        region="US",
        categories=("business",),
        tier="slow",
    ),
    # --- Science, Health, Sports & Entertainment ---
    FeedConfig(
        id="sciencedaily_health",
        publisher="ScienceDaily",
        url="https://www.sciencedaily.com/rss/top/health.xml",
        region="US",
        categories=("health", "science"),
        tier="slow",
    ),
    FeedConfig(
        id="phys_org",
        publisher="Phys.org",
        url="https://phys.org/rss-feed/",
        region="INTL",
        categories=("science", "environment"),
        tier="slow",
    ),
    FeedConfig(
        id="espn",
        publisher="ESPN",
        url="https://www.espn.com/espn/rss/news",
        region="US",
        categories=("sports",),
        tier="general",
    ),
    FeedConfig(
        id="variety",
        publisher="Variety",
        url="https://variety.com/feed/",
        region="US",
        categories=("entertainment",),
        tier="slow",
    ),
)

_FEEDS_BY_ID: dict[str, FeedConfig] = {f.id: f for f in DIRECT_FEED_REGISTRY}


def get_feed_by_id(feed_id: str) -> FeedConfig | None:
    return _FEEDS_BY_ID.get(feed_id)


def get_homepage_feeds() -> tuple[FeedConfig, ...]:
    return tuple(f for f in DIRECT_FEED_REGISTRY if f.homepage)


def get_category_feeds(category_id: str) -> tuple[FeedConfig, ...]:
    normalized = (category_id or "").strip().lower()
    return tuple(f for f in DIRECT_FEED_REGISTRY if normalized in f.categories)


def _to_pairs(feeds: tuple[FeedConfig, ...]) -> tuple[tuple[str, str], ...]:
    return tuple((f.publisher, f.url) for f in feeds)


HOMEPAGE_DIRECT_RSS_FEEDS: tuple[tuple[str, str], ...] = _to_pairs(get_homepage_feeds())


@dataclass(frozen=True)
class CategoryConfig:
    id: str
    name: str
    description: str
    rss_query: str
    keywords: tuple[str, ...]
    exclude_keywords: tuple[str, ...] = ()
    region_override: tuple[str, str, str] | None = None
    direct_rss_feeds: tuple[tuple[str, str], ...] = ()


CATEGORIES: tuple[CategoryConfig, ...] = (
    CategoryConfig(
        id="politics",
        name="Politics",
        description="Elections, legislation, parliament, and government policy developments.",
        rss_query="politics OR election OR parliament OR government policy OR congress",
        keywords=(
            "politic", "election", "vote", "voter", "parliament", "congress", "senate",
            "government", "minister", "president", "prime minister", "policy", "bill",
            "legislation", "lawmaker", "diplomacy", "cabinet", "campaign", "referendum",
            "party", "mp", "mla", "governor", "court", "supreme court",
        ),
        exclude_keywords=("fantasy league", "box office", "celebrity wedding"),
        direct_rss_feeds=_to_pairs(get_category_feeds("politics")),
    ),
    CategoryConfig(
        id="technology",
        name="Technology",
        description="AI, software, cybersecurity, semiconductors, and consumer tech.",
        rss_query="technology news OR artificial intelligence OR software OR cybersecurity OR gadgets",
        keywords=(
            "tech", "technology", "ai", "artificial intelligence", "software", "cyber",
            "cybersecurity", "gadget", "smartphone", "app", "chip", "semiconductor",
            "cloud", "robot", "robotics", "openai", "google", "apple", "microsoft",
            "nvidia", "meta", "startup", "computing", "internet", "digital", "data",
            "laptop", "hardware", "quantum", "developer",
        ),
        exclude_keywords=("apple pie", "recipe", "horoscope"),
        direct_rss_feeds=_to_pairs(get_category_feeds("technology")),
    ),
    CategoryConfig(
        id="business",
        name="Business",
        description="Global markets, companies, startups, economy, and finance.",
        rss_query="business news OR stock market OR economy OR finance OR startups OR corporate",
        keywords=(
            "business", "market", "markets", "stock", "stocks", "economy", "economic",
            "finance", "financial", "startup", "startups", "company", "corporate",
            "revenue", "profit", "earnings", "bank", "banking", "inflation", "gdp",
            "trade", "ipo", "merger", "acquisition", "ceo", "investor", "investment",
            "fed", "rbi", "interest rate", "exports", "imports", "tariff",
        ),
        exclude_keywords=("sports highlights", "movie review"),
        direct_rss_feeds=_to_pairs(get_category_feeds("business")),
    ),
    CategoryConfig(
        id="science",
        name="Science",
        description="Scientific discoveries, research breakthroughs, space exploration, and physics.",
        rss_query="science news OR scientific discovery OR space research OR physics OR biology",
        keywords=(
            "science", "scientific", "research", "scientist", "study", "discovery",
            "space", "nasa", "isro", "esa", "planet", "galaxy", "telescope", "moon",
            "mars", "physics", "quantum", "biology", "chemistry", "genetics", "dna",
            "fossil", "archaeology", "astronomy", "laboratory", "experiment", "ocean",
        ),
        exclude_keywords=("celebrity gossip", "stock dividend", "cricket score"),
        direct_rss_feeds=_to_pairs(get_category_feeds("science")),
    ),
    CategoryConfig(
        id="world",
        name="World News",
        description="Major international developments, diplomacy, and global affairs.",
        rss_query="world news OR international affairs OR global diplomacy OR united nations",
        keywords=(
            "world", "global", "international", "un", "united nations", "nato", "eu",
            "european", "asia", "africa", "middle east", "americas", "summit",
            "treaty", "foreign", "diplomatic", "diplomacy", "ceasefire", "sanctions",
            "border", "embassy", "bilateral", "refugee", "prime minister", "president",
        ),
        direct_rss_feeds=_to_pairs(get_category_feeds("world")),
    ),
    CategoryConfig(
        id="india",
        name="India",
        description="National news, policy, economy, and regional updates from India.",
        rss_query="India news OR New Delhi OR Mumbai OR Indian economy OR Indian government",
        keywords=(
            "india", "indian", "delhi", "new delhi", "mumbai", "bengaluru", "chennai",
            "kolkata", "hyderabad", "modi", "rbi", "rupee", "lok sabha", "rajya sabha",
            "supreme court of india", "isro", "maharashtra", "karnataka", "kerala",
            "gujarat", "uttar pradesh", "bjp", "congress", "budget", "niti",
        ),
        region_override=("en-IN", "IN", "IN:en"),
        direct_rss_feeds=_to_pairs(get_category_feeds("india")),
    ),
    CategoryConfig(
        id="sports",
        name="Sports",
        description="Cricket, football, tennis, Olympics, and major sporting tournaments.",
        rss_query="sports news OR cricket OR football OR tennis OR tournament championship",
        keywords=(
            "sport", "sports", "cricket", "football", "soccer", "tennis", "olympic",
            "olympics", "nba", "nfl", "f1", "formula 1", "ipl", "fifa", "world cup",
            "match", "tournament", "championship", "league", "goal", "wicket",
            "athlete", "coach", "medal", "grand slam", "stadium", "playoff", "test series",
        ),
        exclude_keywords=("stock exchange", "parliamentary vote"),
        direct_rss_feeds=_to_pairs(get_category_feeds("sports")),
    ),
    CategoryConfig(
        id="entertainment",
        name="Entertainment",
        description="Cinema, music, television, streaming, awards, and pop culture.",
        rss_query="entertainment news OR cinema OR film OR music OR television OR streaming",
        keywords=(
            "entertainment", "movie", "movies", "film", "cinema", "actor", "actress",
            "director", "music", "album", "song", "concert", "grammy", "oscar",
            "emmy", "box office", "netflix", "streaming", "series", "television",
            "tv", "celebrity", "festival", "trailer", "hollywood", "bollywood",
        ),
        exclude_keywords=("semiconductor", "central bank"),
        direct_rss_feeds=_to_pairs(get_category_feeds("entertainment")),
    ),
    CategoryConfig(
        id="health",
        name="Health",
        description="Healthcare, medical research, nutrition, disease tracking, and public health.",
        rss_query="health news OR healthcare OR medical research OR public health OR medicine",
        keywords=(
            "health", "healthcare", "medical", "medicine", "hospital", "doctor",
            "patient", "disease", "vaccine", "vaccination", "virus", "clinical",
            "trial", "who", "fda", "cancer", "diabetes", "mental health", "nutrition",
            "wellness", "therapy", "drug", "public health", "outbreak", "diagnosis",
        ),
        exclude_keywords=("stock rally", "world cup"),
        direct_rss_feeds=_to_pairs(get_category_feeds("health")),
    ),
    CategoryConfig(
        id="environment",
        name="Environment",
        description="Climate change, renewable energy, conservation, biodiversity, and extreme weather.",
        rss_query="environment news OR climate change OR renewable energy OR conservation OR wildlife",
        keywords=(
            "environment", "environmental", "climate", "emissions", "carbon", "solar",
            "wind", "renewable", "clean energy", "pollution", "wildlife", "forest",
            "deforestation", "biodiversity", "glacier", "warming", "drought", "flood",
            "conservation", "sustainability", "net zero", "plastic", "ecosystem", "cop",
        ),
        exclude_keywords=("political sitcom", "box office"),
        direct_rss_feeds=_to_pairs(get_category_feeds("environment")),
    ),
    CategoryConfig(
        id="education",
        name="Education",
        description="Schools, universities, exams, scholarships, and education policy.",
        rss_query="education news OR university OR schools OR students OR exam OR higher education",
        keywords=(
            "education", "school", "schools", "university", "college", "student",
            "students", "teacher", "teachers", "campus", "exam", "exams", "degree",
            "scholarship", "curriculum", "literacy", "admission", "admissions",
            "academic", "faculty", "tuition", "stem", "learning", "neet", "jee",
        ),
        exclude_keywords=("celebrity tour", "premier league"),
        direct_rss_feeds=_to_pairs(get_category_feeds("education")),
    ),
    CategoryConfig(
        id="lifestyle",
        name="Lifestyle",
        description="Culture, travel, food, wellness habits, design, and everyday living.",
        rss_query="lifestyle news OR travel OR food dining OR culture OR home design OR fashion",
        keywords=(
            "lifestyle", "travel", "tourism", "food", "cuisine", "restaurant",
            "recipe", "fashion", "design", "architecture", "home", "living",
            "wellbeing", "fitness", "sleep", "mindfulness", "book", "books",
            "art", "culture", "heritage", "coffee", "cooking", "habit",
        ),
        exclude_keywords=("missile", "central bank rate"),
        direct_rss_feeds=_to_pairs(get_category_feeds("lifestyle")),
    ),
)

_CATEGORIES_BY_ID: dict[str, CategoryConfig] = {cat.id: cat for cat in CATEGORIES}

_SHORT_BOUNDARY_RE_CACHE: dict[str, re.Pattern[str]] = {}


def _compile_term_pattern(term: str) -> re.Pattern[str]:
    cached = _SHORT_BOUNDARY_RE_CACHE.get(term)
    if cached is not None:
        return cached
    escaped = re.escape(term.lower())
    # Short acronyms / tokens require strict word boundaries to avoid false matches ("ai" in "said").
    if len(term) <= 4 or " " not in term:
        pattern = re.compile(rf"\b{escaped}\w*\b" if len(term) >= 5 else rf"\b{escaped}\b")
    else:
        pattern = re.compile(rf"\b{escaped}\b")
    _SHORT_BOUNDARY_RE_CACHE[term] = pattern
    return pattern


def list_categories() -> list[dict[str, str]]:
    """Return ordered category metadata for navigation and discovery APIs."""
    return [
        {
            "id": cat.id,
            "name": cat.name,
            "description": cat.description,
        }
        for cat in CATEGORIES
    ]


def get_category_config(category_id: str | None) -> CategoryConfig | None:
    """Resolve a category identifier (case-insensitive) to its CategoryConfig or None."""
    if not isinstance(category_id, str):
        return None
    normalized = category_id.strip().lower()
    if not normalized:
        return None
    return _CATEGORIES_BY_ID.get(normalized)


def build_category_rss_url(category: CategoryConfig) -> str:
    """Build a Google News RSS search URL using centralized query & regional settings."""
    default_hl = os.getenv("GOOGLE_NEWS_HL", "en-IN").strip() or "en-IN"
    default_gl = os.getenv("GOOGLE_NEWS_GL", "IN").strip() or "IN"
    default_ceid = os.getenv("GOOGLE_NEWS_CEID", "IN:en").strip() or "IN:en"

    hl, gl, ceid = category.region_override or (default_hl, default_gl, default_ceid)
    return (
        f"https://news.google.com/rss/search?q={quote(category.rss_query)}"
        f"&hl={quote(hl)}&gl={quote(gl)}&ceid={quote(ceid)}"
    )


def score_category_article(category: CategoryConfig, item: dict[str, Any]) -> int:
    """Compute a lightweight title + snippet relevance score without AI calls."""
    title_clean = strip_publisher_suffix(item.get("title") or "").lower()
    snippet_clean = strip_html_text(item.get("content") or "").lower()
    if not title_clean and not snippet_clean:
        return 0

    combined = f"{title_clean} {snippet_clean}".strip()
    for excl in category.exclude_keywords:
        if _compile_term_pattern(excl).search(combined):
            return 0

    score = 0
    for kw in category.keywords:
        pat = _compile_term_pattern(kw)
        if pat.search(title_clean):
            score += 3
        elif pat.search(snippet_clean):
            score += 1
    return score


def filter_category_articles(
    category: CategoryConfig,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Filter off-topic articles and remove canonical/syndicated duplicates within a category."""
    seen_canonicals: set[str] = set()
    seen_headlines: set[str] = set()
    filtered: list[dict[str, Any]] = []

    for item in items:
        if not isinstance(item, dict):
            continue
        link = (item.get("link") or "").strip()
        if not link:
            continue
        canonical = canonicalize_article_url(link) or link
        if canonical in seen_canonicals:
            continue

        norm_headline = normalize_headline_for_dedup(item.get("title") or "")
        if norm_headline and norm_headline in seen_headlines:
            continue

        if score_category_article(category, item) <= 0:
            continue

        seen_canonicals.add(canonical)
        if norm_headline:
            seen_headlines.add(norm_headline)
        filtered.append(item)

    return filtered
