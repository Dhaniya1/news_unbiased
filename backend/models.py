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
    status = Column(String(32), nullable=False, default="completed")
    analysis_version = Column(Integer, nullable=False, default=1)
    model_name = Column(String(64), nullable=True)
    error_message = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    bias_leaning = Column(String, nullable=True)
    bias_leaning_score = Column(Integer, nullable=True)
    bias_score = Column(Integer, nullable=True)
    bias_explanation = Column(Text, nullable=True)
    key_indicators = Column(Text, nullable=False, default="[]")
    analysis_source = Column(String, nullable=False, default="rss_snippet")
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class ArticleComparison(Base):
    __tablename__ = "article_comparisons"

    id = Column(Integer, primary_key=True, index=True)
    article_id = Column(
        Integer,
        ForeignKey("articles.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    status = Column(String(32), nullable=False, default="pending")
    comparison_version = Column(Integer, nullable=False, default=1)
    analysis_version_used = Column(Integer, nullable=False, default=3)
    model_name = Column(String(64), nullable=True)
    error_message = Column(Text, nullable=True)
    source_context_mode = Column(String(32), nullable=False, default="rss_snippet")
    compared_urls_hash = Column(String(64), nullable=True)
    compared_articles_json = Column(Text, nullable=False, default="[]")
    comparison_json = Column(Text, nullable=False, default="{}")
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class ArticleFactCheck(Base):
    __tablename__ = "article_fact_checks"

    id = Column(Integer, primary_key=True, index=True)
    article_id = Column(
        Integer,
        ForeignKey("articles.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    status = Column(String(32), nullable=False, default="pending")
    fact_check_version = Column(Integer, nullable=False, default=1)
    model_name = Column(String(64), nullable=True)
    error_message = Column(Text, nullable=True)
    claims_json = Column(Text, nullable=False, default="[]")
    sources_json = Column(Text, nullable=False, default="[]")
    overall_summary = Column(Text, nullable=True)
    coverage_note = Column(Text, nullable=True)
    source_context_mode = Column(String(32), nullable=False, default="rss_snippet")
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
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
