from datetime import datetime, timezone

from database import Base
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text


class Articles(Base):
    __tablename__ = "articles"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String)
    link = Column(String, unique=True)
    published = Column(String)
    content = Column(String)
    img_url = Column(String, nullable=True)


class ArticleAnalysis(Base):
    __tablename__ = "article_analyses"

    id = Column(Integer, primary_key=True, index=True)
    article_id = Column(
        Integer,
        ForeignKey("articles.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    summary = Column(Text, nullable=False)
    bias_leaning = Column(String, nullable=False)
    bias_leaning_score = Column(Integer, nullable=False)
    bias_score = Column(Integer, nullable=False)
    bias_explanation = Column(Text, nullable=False)
    key_indicators = Column(Text, nullable=False, default="[]")
    analysis_source = Column(String, nullable=False, default="rss_snippet")
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False, default="")
    email = Column(String, unique=True, nullable=False, index=True)
    password_hash = Column(String, nullable=False)
    google_api_key = Column(Text, nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
