"""应用配置：全部通过环境变量覆盖，密钥不落库、不进前端。"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "校园知识服务平台"
    target_school: str = "重庆文理学院"
    demo_mode: bool = True

    # 默认 SQLite 仅用于零依赖本地演示；生产以 DATABASE_URL 指向 MySQL 8。
    database_url: str = f"sqlite:///{(BACKEND_DIR / 'data' / 'app.db').as_posix()}"
    file_storage_root: str = str(BACKEND_DIR / "data" / "files")

    session_cookie: str = "campus_session"
    cookie_secure: bool = False
    session_ttl_hours: int = 12
    allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173"

    model_provider: str = "mock"
    embedding_dimension: int = 256
    rag_top_k: int = 5
    rag_candidate_k: int = 30
    upload_max_mb: int = 25

    agent_max_rounds: int = 5
    agent_preview_ttl_seconds: int = 600

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def upload_max_bytes(self) -> int:
        return self.upload_max_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    Path(settings.file_storage_root).mkdir(parents=True, exist_ok=True)
    if settings.database_url.startswith("sqlite"):
        db_path = settings.database_url.split("///", 1)[1]
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    return settings


settings = get_settings()
os.environ.setdefault("APP_NAME", settings.app_name)
