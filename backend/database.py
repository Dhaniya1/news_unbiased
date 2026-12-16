import os

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

load_dotenv()

database_url = os.getenv("DATABASE_URL")
sql_echo = os.getenv("SQLALCHEMY_ECHO", "").strip().lower() == "true"

engine = create_engine(database_url, echo=sql_echo, pool_pre_ping=True)

sessionLocal = sessionmaker(
    bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
)


class Base(DeclarativeBase):
    pass
