from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BASALAM_", env_file=".env", extra="ignore")
    database_url: SecretStr
    jwt_secret: SecretStr | None = None
    jwt_issuer: str = "basalam"
    jwt_audience: str = "basalam-api"
    access_token_minutes: int = 60
    argon2_workers: int = Field(default=3, ge=1)
    argon2_queue_size: int = Field(default=8, ge=0)
    argon2_queue_timeout_seconds: float = Field(default=0.5, gt=0, le=10)
    database_pool_size: int = Field(default=15, ge=1)
    database_max_overflow: int = Field(default=0, ge=0)
    server_max_workers: int = Field(default=8, ge=1)
    server_db_connection_budget: int = Field(default=60, ge=1)
    redis_url: SecretStr | None = None
    redis_cache_namespace: str = Field(default="basalam", pattern=r"^[a-zA-Z0-9_-]+$")
    shop_cache_ttl_seconds: int = Field(default=30, ge=0, le=60)
    category_cache_ttl_seconds: int = Field(default=60, ge=0)
    product_page_cache_ttl_seconds: int = Field(default=0, ge=0, le=60)

    @field_validator("database_url")
    @classmethod
    def configured_postgres(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if "replace-me" in raw:
            raise ValueError("Configure BASALAM_DATABASE_URL before using database routes.")
        try:
            url = make_url(raw)
        except ValueError as exc:
            raise ValueError("BASALAM_DATABASE_URL must be a valid PostgreSQL URL.") from exc
        if url.drivername != "postgresql+psycopg" or not url.database:
            raise ValueError("BASALAM_DATABASE_URL must use postgresql+psycopg and name a database.")
        return value


@lru_cache
def settings() -> Settings:
    return Settings()
