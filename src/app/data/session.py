from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from app.core.config import settings


@lru_cache
def engine() -> Engine:
    config = settings()
    return create_engine(
        config.database_url.get_secret_value(),
        pool_pre_ping=True,
        hide_parameters=True,
        pool_size=config.database_pool_size,
        max_overflow=config.database_max_overflow,
    )


def get_session() -> Iterator[Session]:
    with Session(engine()) as session:
        yield session
