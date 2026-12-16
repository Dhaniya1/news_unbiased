from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict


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
