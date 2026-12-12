"""个人设置、多校目录和用户模型配置；密钥仅以密文持久化。"""
from __future__ import annotations

import json
from datetime import date
from http.client import HTTPException
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request as OutboundRequest

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.service import Actor, require_actor
from app.core.clock import clock
from app.core.crypto import decrypt_secret, encrypt_secret, mask_secret
from app.core.db import get_db
from app.core.errors import AppError, invalid
from app.core.redis_bus import MemoryBus
from app.core.ssrf import safe_opener, validate_outbound_url
from app.db.models import School, User, UserLlmSetting, UserPreference, utcnow
from app.study.service import _next_sync_seq, _sync_write_guard

router = APIRouter(tags=["settings"])
_LLM_TEST_THROTTLE = MemoryBus()
PREFERENCE_FIELDS = (
    "current_term", "term_start_monday", "gpa_scale", "custom_period_times_json",
    "weekly_focus_target_minutes", "pomodoro_minutes", "short_break_minutes", "long_break_minutes",
    "auto_start_break", "sound_enabled", "default_task_minutes", "conflict_alert_enabled",
    "theme_mode", "ui_density", "notify_before_class_minutes", "notify_ddl_enabled",
    "default_rag_scope", "web_search_policy", "answer_style",
)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfilePatch(Input):
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    department: str | None = Field(default=None, max_length=64)
    grade: str | None = Field(default=None, max_length=16)
    major: str | None = Field(default=None, max_length=64)
    graduation_year: StrictInt | None = Field(default=None, ge=1900, le=2100)
    target_track: Literal["", "kaoyan", "competition", "cert"] | None = None
    school_id: StrictInt | None = None

    @model_validator(mode="after")
    def no_null_columns(self):
        if any(getattr(self, key) is None for key in self.model_fields_set - {"graduation_year"}):
            raise ValueError("field cannot be null")
        return self


class Period(Input):
    section_no: StrictInt = Field(ge=1, le=16)
    start_time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    end_time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")

    @model_validator(mode="after")
    def ordered(self):
        if self.end_time <= self.start_time:
            raise ValueError("end_time must follow start_time")
        return self


class PreferencesPatch(Input):
    current_term: str | None = Field(default=None, max_length=32)
    term_start_monday: date | None = None
    gpa_scale: Literal["4.0", "5.0"] | None = None
    custom_period_times_json: list[Period] | None = Field(default=None, max_length=16)
    weekly_focus_target_minutes: StrictInt | None = Field(default=None, ge=1, le=10080)
    pomodoro_minutes: StrictInt | None = Field(default=None, ge=1, le=1440)
    short_break_minutes: StrictInt | None = Field(default=None, ge=1, le=1440)
    long_break_minutes: StrictInt | None = Field(default=None, ge=1, le=1440)
    auto_start_break: bool | None = None
    sound_enabled: bool | None = None
    default_task_minutes: StrictInt | None = Field(default=None, ge=1, le=1440)
    conflict_alert_enabled: bool | None = None
    theme_mode: Literal["system", "light", "dark"] | None = None
    ui_density: Literal["comfortable", "compact"] | None = None
    notify_before_class_minutes: StrictInt | None = Field(default=None, ge=0, le=120)
    notify_ddl_enabled: bool | None = None
    default_rag_scope: Literal["all", "campus", "personal"] | None = None
    web_search_policy: Literal["ask", "always", "never"] | None = None
    answer_style: Literal["concise", "detailed"] | None = None

    @model_validator(mode="after")
    def no_null_columns(self):
        if any(getattr(self, key) is None for key in self.model_fields_set - {"term_start_monday"}):
            raise ValueError("field cannot be null")
        return self


class LlmInput(Input):
    mode: Literal["mock", "byok", "local_gateway"]
    provider_preset: str | None = Field(default=None, max_length=32)
    base_url: str | None = Field(default=None, max_length=300)
    model_name: str | None = Field(default=None, max_length=120)
    api_key: str | None = None


class LlmTestInput(Input):
    mode: Literal["mock", "byok", "local_gateway"] | None = None
    base_url: str | None = Field(default=None, max_length=300)
    model_name: str | None = Field(default=None, max_length=120)
    api_key: str | None = None


@router.get("/schools")
def schools(q: str = "", limit: int = Query(default=20, gt=0),
            actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    rows = db.scalars(select(School).where(School.is_active.is_(True), School.name.contains(q))
                      .order_by(School.id).limit(min(limit, 50))).all()
    return {"items": [{key: getattr(row, key) for key in ("id", "name", "province", "city", "has_campus_kb")}
                      for row in rows]}


def _profile(user: User, db: Session) -> dict:
    school = db.get(School, user.school_id) if user.school_id is not None else None
    result = {key: getattr(user, key) for key in (
        "username", "display_name", "department", "grade", "role", "school_id", "major",
        "graduation_year", "school_verified_type", "target_track")}
    return {**result, "school_name": school.name if school else None}


@router.get("/settings/profile")
def get_profile(actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    return _profile(db.get(User, actor.user_id), db)


@router.patch("/settings/profile")
def patch_profile(payload: ProfilePatch, actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    if db.get_bind().dialect.name=='sqlite':
        _sync_write_guard(db,actor.user_id)
    user = db.scalar(select(User).where(User.id == actor.user_id).with_for_update())
    previous_school = user.school_id or 3442
    updates = payload.model_dump(exclude_unset=True)
    school_changed = "school_id" in updates and updates["school_id"] != user.school_id
    if "school_id" in updates and updates["school_id"] != user.school_id:
        school = db.get(School, updates["school_id"])
        if school is None or not school.is_active:
            raise invalid("学校不存在或已停用", "SCHOOL_NOT_FOUND")
        user.school_changed_at = utcnow()
        user.school_verified_type = "self_selected"
        from app.study.focus import revoke_user_focus
        revoke_user_focus(db, user.id, previous_school)
    for key, value in updates.items():
        setattr(user, key, value)
    db.commit()
    if school_changed:
        from app.community.ws import close_user_connections
        close_user_connections(user.id, reason="school", school_id=previous_school)
    return _profile(user, db)


def _preferences(actor: Actor, db: Session) -> UserPreference:
    row = db.scalar(select(UserPreference).where(UserPreference.user_id == actor.user_id))
    if row is None:
        _sync_write_guard(db, actor.user_id)
        row = db.scalar(select(UserPreference).where(UserPreference.user_id == actor.user_id))
        if row is None:
            _next_sync_seq(db, actor.user_id)
            row = db.scalar(select(UserPreference).where(UserPreference.user_id == actor.user_id))
            db.commit()
    return row


def _preference_view(row: UserPreference):
    result = {key: getattr(row, key) for key in PREFERENCE_FIELDS}
    result["custom_period_times_json"] = json.loads(row.custom_period_times_json)
    result["version"] = row.version
    return result


@router.get("/settings/preferences")
def get_preferences(actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    return _preference_view(_preferences(actor, db))


@router.patch("/settings/preferences")
def patch_preferences(payload: PreferencesPatch, actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    _sync_write_guard(db, actor.user_id)
    seq = _next_sync_seq(db, actor.user_id)[0]
    row = db.scalar(select(UserPreference).where(UserPreference.user_id == actor.user_id))
    for key, value in payload.model_dump(exclude_unset=True).items():
        if key == "custom_period_times_json":
            value = json.dumps(value, ensure_ascii=False)
        setattr(row, key, value)
    row.version += 1
    row.sync_seq = seq
    row.updated_at = utcnow()
    db.commit()
    return _preference_view(row)


def _llm_row(actor: Actor, db: Session):
    return db.scalar(select(UserLlmSetting).where(UserLlmSetting.user_id == actor.user_id))


def _llm_view(row: UserLlmSetting | None):
    if row is None:
        return dict(mode="mock", provider_preset="deepseek", base_url="", model_name="",
                    api_key_mask="", key_version=1, has_key=False)
    return {**{key: getattr(row, key) for key in (
        "mode", "provider_preset", "base_url", "model_name", "api_key_mask", "key_version")},
        "has_key": bool(row.api_key_ciphertext)}


def _url(raw: str, local: bool) -> str:
    target = validate_outbound_url(raw, allow_loopback=local)
    if local:
        parts = urlsplit(target)
        if parts.hostname not in {"127.0.0.1", "localhost", "::1"} or parts.port is None:
            raise ValueError("local gateway requires explicit loopback host and port")
    return target


@router.get("/settings/llm")
def get_llm_settings(actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    return _llm_view(_llm_row(actor, db))


@router.put("/settings/llm")
def put_llm(payload: LlmInput, actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    row = _llm_row(actor, db)
    preset = payload.provider_preset if payload.provider_preset is not None else (row.provider_preset if row else "deepseek")
    base_url = payload.base_url if payload.base_url is not None else (row.base_url if row else "")
    model = payload.model_name if payload.model_name is not None else (row.model_name if row else "")
    encrypted = None
    if preset not in {"deepseek", "qwen", "siliconflow", "openai", "custom", "magpie", "ollama", "lmstudio"}:
        raise invalid("模型预设无效", "INVALID_PROVIDER_PRESET")
    if payload.mode != "mock":
        allowed = {"magpie", "ollama", "lmstudio"} if payload.mode == "local_gateway" else {"deepseek", "qwen", "siliconflow", "openai", "custom"}
        if preset not in allowed:
            raise invalid("模型预设无效", "INVALID_PROVIDER_PRESET")
        try:
            base_url = _url(base_url, payload.mode == "local_gateway")
        except ValueError:
            raise invalid("模型地址无效", "INVALID_BASE_URL") from None
    if payload.mode == "byok":
        if not model.strip():
            raise invalid("模型名称不能为空", "INVALID_MODEL_NAME")
        if "api_key" in payload.model_fields_set:
            if not payload.api_key or not payload.api_key.strip():
                raise invalid("密钥不能为空", "INVALID_API_KEY")
            secret = payload.api_key.strip()
            encrypted = (*encrypt_secret(secret), mask_secret(secret))
        elif row is None or not row.api_key_ciphertext:
            raise invalid("请提供模型密钥", "API_KEY_REQUIRED")
    if row is None:
        row = UserLlmSetting(user_id=actor.user_id)
        db.add(row)
    row.mode, row.provider_preset, row.base_url, row.model_name = payload.mode, preset, base_url, model
    if payload.mode != "byok":
        row.api_key_ciphertext = row.api_key_nonce = row.api_key_mask = ""
    elif encrypted is not None:
        row.api_key_ciphertext, row.api_key_nonce, row.key_version, row.api_key_mask = encrypted
    row.updated_at = utcnow()
    db.commit()
    return _llm_view(row)


@router.delete("/settings/llm")
def delete_llm(actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    db.query(UserLlmSetting).filter_by(user_id=actor.user_id).delete()
    db.commit()
    return {"ok": True}


@router.post("/settings/llm/test")
def test_llm(payload: LlmTestInput | None = Body(default=None), actor: Actor = Depends(require_actor),
             db: Session = Depends(get_db)):
    now = clock.now().timestamp()
    retry = _LLM_TEST_THROTTLE.window_blocked((actor.user_id,), limit=10, window_seconds=60, now=now)
    if retry:
        error = AppError("RATE_LIMITED", "测试过于频繁", 429)
        error.headers = {"Retry-After": str(retry)}
        raise error
    _LLM_TEST_THROTTLE.window_hit((actor.user_id,), window_seconds=60, now=now)
    row = _llm_row(actor, db)
    payload = payload or LlmTestInput()
    mode = payload.mode or (row.mode if row else "mock")
    if mode == "mock":
        return {"ok": True, "model": "mock-extractive-v1"}
    base_url = payload.base_url if payload.base_url is not None else (row.base_url if row else "")
    model = payload.model_name if payload.model_name is not None else (row.model_name if row else "")
    try:
        base_url = _url(base_url, mode == "local_gateway")
    except ValueError:
        return {"ok": False, "code": "SSRF_BLOCKED"}
    if mode == "local_gateway":
        return {"ok": True, "mode": mode, "client_check_required": True}
    key = payload.api_key.strip() if payload.api_key else ""
    if not key and row is not None and row.api_key_ciphertext:
        key = decrypt_secret(row.api_key_ciphertext, row.api_key_nonce, row.key_version)
    if not key:
        return {"ok": False, "code": "API_KEY_MISSING"}
    request = OutboundRequest(base_url + "/chat/completions", method="POST",
        data=json.dumps({"model": model, "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 1}).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with safe_opener().open(request, timeout=5.0) as response:
            status = response.status
            if status < 200 or status >= 300:
                return {"ok": False, "code": "UPSTREAM_REJECTED"}
            result = json.loads(response.read())
        return {"ok": True, "model": result.get("model") or model}
    except HTTPError as error:
        error.close()
        return {"ok": False, "code": "UPSTREAM_REJECTED"}
    except (URLError, OSError, HTTPException, ValueError, TypeError, AttributeError):
        return {"ok": False, "code": "UPSTREAM_UNREACHABLE"}
