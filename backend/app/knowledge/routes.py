"""学习资料：校园资料只读浏览，个人资料上传与删除。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Header, UploadFile
from sqlalchemy.orm import Session

from app.auth.service import Actor, require_student
from app.core.db import get_db
from app.knowledge import service

router = APIRouter(tags=["library"])


@router.get("/library")
def get_library(scope: str = "campus", actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    items = service.list_library(actor, db, scope)
    if scope == "campus":
        items = [item for item in items if item["published_count"] > 0]
    return {"scope": scope, "items": items}


@router.post("/personal-documents")
async def upload_personal_document(
    file: UploadFile = File(...),
    title: str = Form(default=""),
    category: str = Form(default="课程资料"),
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    content = await file.read()
    return service.ingest_document(
        actor,
        db,
        filename=file.filename or "upload.txt",
        content=content,
        title=title or (file.filename or "未命名资料"),
        category=category,
        scope="personal",
        document_id=None,
        publisher="本人上传",
        source_url="",
        published_at=None,
        effective_at=None,
        expires_at=None,
        departments=[],
        grades=[],
    )


@router.delete("/personal-documents/{document_id}")
def delete_personal_document(
    document_id: int,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    return service.delete_personal_document(actor, db, document_id, idempotency_key)


@router.get("/library/meta")
def library_meta(actor: Actor = Depends(require_student)):
    return {
        "departments": [
            "文化与传媒学院",
            "数学与大数据学院",
            "人工智能学院",
            "电子信息与电气工程学院",
            "材料科学与工程学院",
            "经济管理学院",
            "外国语学院",
            "教育学院",
            "体育学院",
            "音乐学院",
            "美术与设计学院",
        ],
        "grades": ["2022级", "2023级", "2024级", "2025级"],
        "categories": ["教务制度", "学籍管理", "奖助学金", "培养方案", "毕业设计", "课程资料", "综合"],
        "accept": [".pdf", ".docx", ".md", ".txt"],
        "max_mb": service.settings.upload_max_mb,
    }
