from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Ecomr"
    secret_key: str = "dev-change-me-in-production"
    database_url: str = "sqlite+aiosqlite:///./data/ecomr.db"
    session_cookie: str = "ecomr_session"
    session_max_age: int = 60 * 60 * 24 * 14
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    host: str = "0.0.0.0"
    port: int = 8000
    data_dir: Path = Path("./data")


@lru_cache
def get_settings() -> Settings:
    return Settings()
