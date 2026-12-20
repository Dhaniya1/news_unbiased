from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class Article_info(BaseModel):
    title: str
    link: str
    published: datetime
    content: str


class ArticleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: Optional[int] = None
    title: Optional[str] = None
    link: str
    published: Optional[str] = None
    content: Optional[str] = None
    img_url: Optional[str] = None
    source: Optional[str] = None


class SearchResponse(BaseModel):
    query: str
    new_articles_saved: int = 0
    total_articles: int
    skip: int
    limit: int
    articles: list[ArticleResponse]
    stale: bool = False
    cached: bool = False
    category: Optional[str] = None
    sort: Optional[str] = None
    available_publishers: list[str] = Field(default_factory=list)
    available_countries: list[str] = Field(default_factory=list)
    filters_applied: Optional[dict] = None
    corrected_query: Optional[str] = None


class CategoryItem(BaseModel):
    id: str
    name: str
    description: str


class CategoriesResponse(BaseModel):
    default_category: str = "latest"
    categories: list[CategoryItem] = Field(default_factory=list)


class ArticleTimelineRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=1000)
    link: str = Field(..., min_length=1, max_length=2048)
    published: Optional[str] = Field(default=None, max_length=128)
    content: Optional[str] = Field(default=None, max_length=50_000)
    img_url: Optional[str] = Field(default=None, max_length=2048)
    source: Optional[str] = Field(default=None, max_length=200)
    generate_context: bool = False
    force: bool = False


class CoverageCountryItem(BaseModel):
    country_code: str
    country_name: str
    publisher_count: int


class CoveragePublisherItem(BaseModel):
    name: str
    parent_organization: str
    country_code: str
    country_name: str
    is_indian: bool
    article_count: int
    ownership_known: bool = True


class CoverageRelatedArticle(BaseModel):
    title: str
    link: str
    source: str
    parent_organization: str
    country_code: str
    country_name: str
    is_indian: bool
    published: Optional[str] = None
    img_url: Optional[str] = None


class ArticleCoverageResponse(BaseModel):
    anchor_link: str
    total_articles: int
    related_article_count: int
    distinct_publishers: int
    distinct_parent_organizations: int
    indian_publishers: int
    international_publishers: int
    unknown_country_publishers: int = 0
    country_distribution: list[CoverageCountryItem] = Field(default_factory=list)
    publishers: list[CoveragePublisherItem] = Field(default_factory=list)
    related_articles: list[CoverageRelatedArticle] = Field(default_factory=list)
    earliest_published: Optional[str] = None
    latest_published: Optional[str] = None
    limited_coverage: bool = False
    notice: str = ""
    last_updated: str


class TimelineSupportArticle(BaseModel):
    title: str
    link: str
    source: str
    published: Optional[str] = None


class TimelineEventItem(BaseModel):
    event_id: str
    timestamp: Optional[str] = None
    headline: str
    summary: str = ""
    why_it_matters: str = ""
    what_changed: str = ""
    development_type: str = "new_development"
    confirmation_status: str = "single_source"
    publishers: list[str] = Field(default_factory=list)
    supporting_articles: list[TimelineSupportArticle] = Field(default_factory=list)
    is_latest: bool = False


class TimelineContextInfo(BaseModel):
    what_happened: str = ""
    why_it_matters: str = ""
    what_happened_previously: str = ""
    what_changed_recently: str = ""
    what_to_watch_next: str = ""
    unresolved_questions: list[str] = Field(default_factory=list)


class ArticleTimelineResponse(BaseModel):
    article_id: Optional[int] = None
    status: str = "completed"
    timeline_version: int = 1
    source_hash: Optional[str] = None
    source_count: int = 0
    model_name: Optional[str] = None
    error_message: Optional[str] = None
    has_ai_context: bool = False
    insufficient_data: bool = False
    notice: Optional[str] = None
    events: list[TimelineEventItem] = Field(default_factory=list)
    context: TimelineContextInfo = Field(default_factory=TimelineContextInfo)
    cached: bool = False


class ArticleAnalyzeRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=1000)
    link: str = Field(..., min_length=1, max_length=2048)
    published: Optional[str] = Field(default=None, max_length=128)
    content: Optional[str] = Field(default=None, max_length=50_000)
    img_url: Optional[str] = Field(default=None, max_length=2048)
    force: bool = False


class ArticleAnalysisResponse(BaseModel):
    article_id: int
    status: str = "completed"
    summary: Optional[str] = None
    is_political: Optional[bool] = None
    bias_leaning: Optional[str] = None
    bias_leaning_score: Optional[int] = None
    bias_score: Optional[int] = None
    bias_explanation: Optional[str] = None
    key_indicators: list[str] = Field(default_factory=list)
    analysis_source: Optional[str] = None
    analysis_version: int = 3
    model_name: Optional[str] = None
    error_message: Optional[str] = None
    cached: bool = False


class ArticleImagesResponse(BaseModel):
    images: dict[str, str] = Field(default_factory=dict)
    images_by_link: dict[str, str] = Field(default_factory=dict)
    pending_links: list[str] = Field(default_factory=list)
    failed_links: list[str] = Field(default_factory=list)


class ComparedArticleItem(BaseModel):
    title: str
    link: str
    source: Optional[str] = None
    published: Optional[str] = None
    img_url: Optional[str] = None
    content_source: str = "rss_snippet"
    summary: str = ""
    observations: str = ""


class ComparisonCommonFact(BaseModel):
    fact: str
    cited_publishers: list[str] = Field(default_factory=list)


class ComparisonCoverageDifference(BaseModel):
    publisher: str
    emphasis: str
    detail: str


class ComparisonClaimPosition(BaseModel):
    publisher: str
    claim: str


class ComparisonConflictingClaim(BaseModel):
    topic: str
    claims: list[ComparisonClaimPosition] = Field(default_factory=list)
    resolution_note: str = ""


class ComparisonHeadlineNote(BaseModel):
    publisher: str
    headline: str
    wording_and_tone: str


class ComparisonHeadlineFraming(BaseModel):
    summary: str = ""
    comparisons: list[ComparisonHeadlineNote] = Field(default_factory=list)


class ComparisonMissingContextItem(BaseModel):
    detail: str
    reported_by: list[str] = Field(default_factory=list)
    context_note: str = ""


class ArticleComparisonResponse(BaseModel):
    article_id: int
    status: str = "pending"
    comparison_version: int = 1
    analysis_version_used: int = 3
    model_name: Optional[str] = None
    error_message: Optional[str] = None
    source_context_mode: str = "rss_snippet"
    compared_urls_hash: Optional[str] = None
    compared_articles: list[ComparedArticleItem] = Field(default_factory=list)
    common_facts: list[ComparisonCommonFact] = Field(default_factory=list)
    coverage_differences: list[ComparisonCoverageDifference] = Field(default_factory=list)
    conflicting_claims: list[ComparisonConflictingClaim] = Field(default_factory=list)
    headline_framing: ComparisonHeadlineFraming = Field(default_factory=ComparisonHeadlineFraming)
    missing_context: list[ComparisonMissingContextItem] = Field(default_factory=list)
    overall_comparison: str = ""
    cached: bool = False


class EvidenceSourceItem(BaseModel):
    source_id: str
    publisher: str
    title: str
    url: str
    published: Optional[str] = None
    content_source: str = "rss_snippet"


class EvidencePassage(BaseModel):
    source_id: str
    publisher: str
    title: str
    url: str
    published: Optional[str] = None
    passage: str
    content_source: str = "rss_snippet"


class FactCheckedClaimResult(BaseModel):
    claim_id: str
    claim_text: str
    claim_type: str = "event_fact"
    importance: str = "medium"
    status: str = "insufficient_evidence"
    explanation: str = ""
    supporting_evidence: list[EvidencePassage] = Field(default_factory=list)
    contradicting_evidence: list[EvidencePassage] = Field(default_factory=list)
    source_links: list[str] = Field(default_factory=list)
    confidence: str = "low"
    limitations: str = ""


class ArticleFactCheckResponse(BaseModel):
    article_id: int
    status: str = "pending"
    fact_check_version: int = 1
    model_name: Optional[str] = None
    error_message: Optional[str] = None
    claims: list[FactCheckedClaimResult] = Field(default_factory=list)
    sources: list[EvidenceSourceItem] = Field(default_factory=list)
    overall_summary: str = ""
    coverage_note: str = ""
    source_context_mode: str = "rss_snippet"
    cached: bool = False


class BriefingGenerateRequest(BaseModel):
    duration_type: Literal["quick", "standard", "detailed"] = "standard"
    force: bool = False


class BriefingArticleItem(BaseModel):
    story_index: int
    title: str
    link: str
    source: Optional[str] = None
    published: Optional[str] = None
    img_url: Optional[str] = None
    summary: str = ""
    topic: Optional[str] = None
    content_source: str = "rss_snippet"


class BriefingSegmentItem(BaseModel):
    story_index: int
    headline: str = ""
    topic: Optional[str] = None
    spoken_text: str
    story_summary: str = ""


class AudioBriefingResponse(BaseModel):
    id: int
    briefing_date: str
    duration_type: str = "standard"
    status: str = "pending"
    briefing_version: int = 1
    model_name: Optional[str] = None
    error_message: Optional[str] = None
    estimated_duration_seconds: int = 0
    story_count: int = 0
    source_context_mode: str = "rss_snippet"
    script: str = ""
    intro: str = ""
    closing: str = ""
    segments: list[BriefingSegmentItem] = Field(default_factory=list)
    articles: list[BriefingArticleItem] = Field(default_factory=list)
    cached: bool = False
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class SignupRequest(BaseModel):
    name: str = Field(default="", max_length=100)
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=128)


class GoogleAuthRequest(BaseModel):
    credential: Optional[str] = Field(default=None, max_length=8192)
    access_token: Optional[str] = Field(default=None, max_length=4096)


class AuthConfigResponse(BaseModel):
    google_client_id: Optional[str] = None
    google_login_enabled: bool = False


class ApiKeyUpdateRequest(BaseModel):
    google_api_key: str = Field(..., min_length=10, max_length=512)


class UserResponse(BaseModel):
    id: int
    name: str
    email: str
    has_google_api_key: bool
    google_api_key_hint: Optional[str] = None


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse
