from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

settings = get_settings()

engine_options: dict[str, object] = {
    "pool_pre_ping": True,
    "echo": settings.sql_echo,
    "hide_parameters": True,
}
if settings.database_url.startswith("sqlite"):
    engine_options["connect_args"] = {"check_same_thread": False}
elif settings.database_url.startswith("mysql"):
    engine_options["connect_args"] = {"connect_timeout": 5, "read_timeout": 15, "write_timeout": 15}
    engine_options["pool_timeout"] = 5
    # Resource locks serialize writes; subsequent eligibility reads must observe
    # the previous lock holder's commit, not an authentication-time RR snapshot.
    engine_options["isolation_level"] = "READ COMMITTED"

engine = create_engine(settings.database_url, **engine_options)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()

