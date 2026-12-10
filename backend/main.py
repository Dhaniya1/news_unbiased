from urllib.parse import quote

import feedparser
from dependencies import get_db
from fastapi import Depends, FastAPI
from models import Articles
from sqlalchemy import or_
from sqlalchemy.orm import Session

app = FastAPI()


@app.get("/search")
def search(query: str, skip: int = 0, limit: int = 20, db: Session = Depends(get_db)):

    rss_url = f"https://news.google.com/rss/search?q={quote(query)}"

    feed = feedparser.parse(rss_url)

    saved_article = 0

    for article in feed.entries:
        existing_article = (
            db.query(Articles).filter(Articles.link == article.link).first()
        )

        if existing_article:
            continue

        db_article = Articles(
            title=article.title,
            link=article.link,
            published=article.published,
            content=article.summary,
        )
        db.add(db_article)
        saved_article += 1

    db.commit()

    articles = (
        (
            db.query(Articles).filter(
                or_(
                    Articles.title.ilike(f"%{query}"),
                    Articles.content.ilike(f"%{query}"),
                )
            )
        )
        .order_by(Articles.published.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )

    return {
        "query": query,
        "new_articles_saved": saved_article,
        "total_articles": len(articles),
        "articles": [],
    }
