"""Versioned synthetic samples for an explicitly selected demo workspace.

The caller owns the transaction. No accounts, passwords or implicit startup seed.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date

from sqlalchemy import delete, select, update

from app.core.storage import storage
from app.db.models import (Document, DocumentVersion, DocumentChunk, MutationRecord,
                           User, UserPreference, UserSession)
from app.rag.embedding import HashEmbeddingProvider

SEED_VERSION = 'v1'
SAMPLES = (
    ('credits-2023', '学分管理规定（合成示例）', '2023级',
     '每学期原则上最多修读30学分。学业预警学生每学期最多修读24学分。', 'published'),
    ('credits-2024', '学分管理规定（合成示例）', '2024级',
     '每学期原则上最多修读32学分。学业预警学生每学期最多修读24学分。', 'published'),
    ('second-class', '第二课堂管理规定（合成待审示例）', '',
     '第二课堂学分须经材料审核后认定。本合成示例尚未发布。', 'ready'),
)


def seed_demo_data(db):
    users = list(db.scalars(select(User)))
    if len(users) != 1 or not users[0].workspace_is_demo:
        raise RuntimeError('Demo seed requires the bound demo workspace')
    user = users[0]
    receipt = db.get(MutationRecord, (user.id, 'system.demo.seed', SEED_VERSION))
    if receipt:
        manifest = json.loads(receipt.result_json)
        for item in manifest['samples']:
            version = db.get(DocumentVersion, item['version_id'])
            if version is None or not version.is_demo or version.file_hash != item['sha256']:
                raise RuntimeError('Demo manifest mismatch; use an explicit reset')
            if hashlib.sha256(storage.resolve(version.file_path).read_bytes()).hexdigest() != item['sha256']:
                raise RuntimeError('Demo original checksum mismatch')
        return manifest
    user.display_name, user.department, user.grade = '同学', '人工智能学院', '2023级'
    embedding = HashEmbeddingProvider()
    manifest = {'version': SEED_VERSION, 'samples': []}
    written = []
    try:
        for key, title, grade, content, status in SAMPLES:
            raw = content.encode('utf-8')
            digest = hashlib.sha256(raw).hexdigest()
            path = storage.put_bytes(raw, suffix='.txt')
            written.append(path)
            document = Document(title=title, category='合成校规', scope='campus', owner_id=None,
                                school_id=user.school_id, is_demo=True)
            db.add(document)
            db.flush()
            version = DocumentVersion(document_id=document.id, version_no=1, status=status,
                file_name=key + '.txt', file_path=path, file_hash=digest, file_type='txt',
                publisher='合成示例，非学校官方规定', published_at=date(2026, 1, 1),
                effective_at=date(2026, 1, 1), grades_json=json.dumps([grade] if grade else [], ensure_ascii=False),
                chunk_count=1, embedding_dimension=embedding.dimension, build_state='succeeded',
                embedding_model=embedding.model, uploaded_by=user.id, is_demo=True)
            db.add(version)
            db.flush()
            db.add(DocumentChunk(version_id=version.id, chunk_index=0, content=content,
                heading_path=title, locator_json=json.dumps({'type': 'text', 'paragraph': 1}),
                content_hash=digest, embedding_json=json.dumps(embedding.embed([content])[0])))
            manifest['samples'].append({'key': key, 'version_id': version.id, 'sha256': digest})
        db.add(MutationRecord(user_id=user.id, action='system.demo.seed', key=SEED_VERSION,
            request_hash=hashlib.sha256(SEED_VERSION.encode()).hexdigest(), result_json=json.dumps(manifest)))
        db.flush()
    except Exception:
        for path in written:
            storage.delete(path)
        raise
    db.info.setdefault('demo_written_files', []).extend(written)
    return manifest


def reset_demo_data(db, user, session_id):
    if not user.workspace_is_demo:
        raise RuntimeError('Cannot reset a personal workspace')
    from app.core.db import Base
    from app.db.models import DEFAULT_PROJECT_NAME, Project, ConversationTurn

    # Turn rows restrict project deletion and must precede message cleanup.
    db.execute(delete(ConversationTurn))
    # Reverse FK order; retain identity, school dictionary, current session and reset receipts.
    for table in reversed(Base.metadata.sorted_tables):
        if table.name not in {'user', 'school', 'user_session', 'mutation_record', 'conversation_turn'}:
            db.execute(delete(table))
    db.execute(delete(MutationRecord).where(MutationRecord.user_id == user.id,
        MutationRecord.action.notin_(('system.demo.reset', 'system.demo.gc'))))
    db.execute(delete(UserSession).where(UserSession.id != session_id))
    user.display_name, user.department, user.grade, user.major = '同学', '', '', ''
    user.graduation_year, user.target_track = None, ''
    db.add(UserPreference(user_id=user.id))
    db.add(Project(owner_id=user.id, name=DEFAULT_PROJECT_NAME, is_default=True))
    db.flush()
    seed_demo_data(db)
