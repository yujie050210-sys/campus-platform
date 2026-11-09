"""幂等键工具。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy.orm import Session

from app.core.errors import conflict
from app.db.models import MutationRecord


def _hash(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def replay(db: Session, key: str | None, user_id: int, action: str, payload: Any) -> dict | None:
    if not key:
        return None
    record = db.get(MutationRecord, key)
    if record is None:
        return None
    if record.user_id != user_id or record.action != action:
        raise conflict("幂等键已用于其他操作", "MUTATION_KEY_CONFLICT")
    if record.request_hash != _hash(payload):
        raise conflict("同一幂等键提交了不同内容", "MUTATION_KEY_CONFLICT")
    return json.loads(record.result_json or "{}")


def remember(db: Session, key: str | None, user_id: int, action: str, payload: Any, result: dict) -> None:
    if not key:
        return
    existing = db.get(MutationRecord, key)
    if existing is not None:
        return
    db.add(
        MutationRecord(
            key=key,
            user_id=user_id,
            action=action,
            request_hash=_hash(payload),
            result_json=json.dumps(result, ensure_ascii=False, default=str),
        )
    )
