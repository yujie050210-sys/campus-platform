"""应用配置：全部通过环境变量覆盖，密钥不落库、不进前端。"""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, model_validator

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "校园知识服务平台"
    target_school: str = "重庆文理学院"
    auth_mode: Literal["local"] = "local"
    school_id: int = 3442
    demo_mode: bool = False
    listen_host: Literal["127.0.0.1"] = "127.0.0.1"
    listen_port: int = Field(default=8000, ge=1, le=65535)
    proxy_headers: Literal[False] = False

    # 默认 SQLite 仅用于零依赖本地演示；生产以 DATABASE_URL 指向 MySQL 8。
    database_url: str = f"sqlite:///{(BACKEND_DIR / 'data' / 'app.db').as_posix()}"
    file_storage_root: str = str(BACKEND_DIR / "data" / "files")

    session_cookie: str = "campus_session"
    cookie_secure: bool = False
    session_ttl_hours: int = 12
    allowed_origins: str = ""

    redis_url: str = ""
    worker_max_jobs: int = Field(default=2, ge=1, le=4)
    llm_key_master_secret: str = ""
    desktop_origins: str = ""

    model_provider: str = "mock"
    llm_base_url: str = "http://127.0.0.1:1234/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 30.0
    embedding_dimension: int = 256
    embedding_base_url: str = ''
    embedding_api_key: str = ''
    embedding_model: str = 'BAAI/bge-m3'
    rag_top_k: int = 5
    rag_candidate_k: int = 30
    upload_max_mb: int = 25

    agent_max_rounds: int = 5
    agent_preview_ttl_seconds: int = 600

    @model_validator(mode='after')
    def local_release_only(self):
        allowed = f'http://127.0.0.1:{self.listen_port}'
        if self.allowed_origins not in {'', allowed} or self.desktop_origins:
            raise ValueError('Local release accepts only its exact listener Origin')
        return self

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def desktop_origins_list(self) -> list[str]:
        return [o.strip() for o in self.desktop_origins.split(",") if o.strip()]

    @property
    def upload_max_bytes(self) -> int:
        return self.upload_max_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    return settings


settings = get_settings()
os.environ.setdefault("APP_NAME", settings.app_name)
