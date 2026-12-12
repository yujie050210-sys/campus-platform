"""Student track endpoints; write routes own the transaction."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.academics import service as academic_service
from app.auth.service import Actor, require_student
from app.core.clock import clock, iso
from app.core.db import get_db
from app.core.errors import conflict, invalid
from app.core.upload_guard import read_json_body
from app.tracks import service

router = APIRouter(prefix="/tracks", tags=["tracks"])


@router.get("/schools")
def schools(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return service.list_schools(actor, db)


@router.get("/targets")
def targets(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return service.list_targets(actor, db)


@router.put("/targets/{kind}")
async def replace_target(kind: str, request: Request, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    if kind not in service.TARGET_KINDS:
        raise invalid("未知的赛道类型")
    target = await read_json_body(request)
    if not isinstance(target, dict):
        raise invalid("目标配置必须是 JSON 对象")
    try:
        compact = json.dumps(target, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        raw = compact.encode("utf-8")
    except (ValueError, UnicodeEncodeError, RecursionError):
        raise invalid("目标配置含非法值或结构过深")
    if len(raw) > 16384:
        raise invalid("目标配置超过 16 KiB 上限")
    try:
        row = service.put_target(actor, db, kind, raw.decode("utf-8"))
        result = {"kind": kind, "target": target, "updated_at": iso(row.updated_at)}
        db.commit()
    except OperationalError as exc:
        db.rollback()
        if academic_service.is_lock_error(exc):
            raise conflict("目标正在并发更新，请稍后重试")
        raise
    except BaseException:
        db.rollback()
        raise
    return result


@router.get("/overview")
def overview(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    today = clock.local_date()
    return service.overview(actor, db, today)
