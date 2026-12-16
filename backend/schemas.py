from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class Article_info(BaseModel):
    title: str
    link: str
    published: datetime
    content: str


class ArticleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: Optional[str] = None
    link: str
    published: Optional[str] = None
    content: Optional[str] = None
    img_url: Optional[str] = None


class SearchResponse(BaseModel):
    query: str
    new_articles_saved: int
    total_articles: int
    skip: int
    limit: int
    articles: list[ArticleResponse]


class ArticleAnalysisResponse(BaseModel):
    article_id: int
    summary: str
    bias_leaning: str
    bias_leaning_score: int
    bias_score: int
    bias_explanation: str
    key_indicators: list[str]
    analysis_source: str
    cached: bool = False


class ArticleImagesResponse(BaseModel):
    images: dict[int, str]


class SignupRequest(BaseModel):
    name: str = Field(default="", max_length=100)
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=128)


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
