
import os
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

load_dotenv()

_LOCAL_DB_HOSTS = {"localhost", "127.0.0.1", "::1"}


def normalize_database_url(raw_url: str) -> str:
    """Strip whitespace and ensure SQLAlchemy uses the psycopg 3 driver."""
    url = raw_url.strip()
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def build_connect_args(database_url: str) -> dict:
    """Build psycopg 3 connection options with SSL for remote hosts."""
    parsed = urlparse(database_url)
    query_params = {k.lower(): v for k, v in parse_qs(parsed.query).items()}
    host = (parsed.hostname or "").lower()

    connect_args: dict = {
        "prepare_threshold": None,
        "connect_timeout": 5,
    }
    if "sslmode" not in query_params and host and host not in _LOCAL_DB_HOSTS:
        connect_args["sslmode"] = "require"

    return connect_args


_raw_database_url = (os.getenv("DATABASE_URL") or "").strip()
if not _raw_database_url:
    raise RuntimeError("DATABASE_URL is missing from .env")

DATABASE_URL = normalize_database_url(_raw_database_url)

# Create the database connection manager.
engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=5,
    connect_args=build_connect_args(DATABASE_URL),
)

# Each request can create its own database session.
SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
)


# FastAPI will use this dependency to manage sessions.
def get_db():
    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()
