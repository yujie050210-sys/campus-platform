"""The local launch protocol. No public ticket issuer or identity selector."""
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.auth.service import Actor, audit, create_session, require_actor
from app.auth.workspace import check_preconditions, cookie_name, verify_binding
from app.core.clock import clock
from app.core.config import settings
from app.core.db import get_db
from app.core.db_locks import enter_user_write_tx
from app.core.errors import AppError
from app.core import idempotency
from app.core.resource_limits import ResourceLimiter
from app.db.models import User, UserSession, UserLlmSetting

router = APIRouter(prefix='/system', tags=['system'])
ticket_limiter = ResourceLimiter('launch-tickets', 10)


class SessionInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    ticket: str = Field(max_length=128)


class ResetInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    confirm: StrictBool

    @model_validator(mode='after')
    def confirmed(self):
        if self.confirm is not True:
            raise ValueError('Explicit confirmation required')
        return self


@router.post('/session')
def session(payload: SessionInput, request: Request, response: Response, db: Session = Depends(get_db)):
    ticket_limiter.consume((request.client.host if request.client else '',))
    if request.headers.getlist('authorization'):
        raise AppError('UNAUTHORIZED', '原生通道尚未启用', 401)
    binding = request.app.state.binding
    enter_user_write_tx(db, binding.owner_id)
    user = verify_binding(db, binding)
    request.app.state.tickets.consume(payload.ticket, user.workspace_id, user.workspace_generation)
    raw, row = create_session(db, user, request, commit=False)
    audit(db, user.id, 'system.session', 'user', user.id)
    db.commit()
    response.set_cookie(cookie_name(user.workspace_id), raw, httponly=True, samesite='strict',
                        secure=False, path='/api/v1', max_age=settings.session_ttl_hours * 3600)
    response.headers['Cache-Control'] = 'no-store'
    return {'workspace_id': user.workspace_id, 'generation': user.workspace_generation,
            'csrf_token': row.csrf_token, 'expires_at': row.expires_at.isoformat() + 'Z'}


def _generation_model(db, owner_id):
    # Resolve metadata without decrypting a key or issuing a model request.
    row = db.scalar(select(UserLlmSetting).where(UserLlmSetting.user_id == owner_id))
    if row and row.mode == 'byok' and row.api_key_ciphertext and settings.llm_key_master_secret:
        return {'provider': row.provider_preset, 'model': row.model_name}
    if row and row.mode == 'mock':
        return {'provider': 'mock', 'model': 'mock-extractive-v1'}
    return {'provider': settings.model_provider,
            'model': 'mock-extractive-v1' if settings.model_provider == 'mock' else settings.llm_model}


@router.get('/bootstrap')
def bootstrap(request: Request, response: Response, actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    from app.settings.routes import _profile
    from app.rag.embedding import get_embedding_provider, HashEmbeddingProvider
    user = verify_binding(db, request.app.state.binding)
    profile = _profile(user, db)
    fields = ('display_name', 'department', 'grade', 'major', 'graduation_year', 'school_id', 'school_name')
    embedding = get_embedding_provider()
    row = request.state.session
    response.headers['Cache-Control'] = 'no-store'
    return {'auth_mode': 'local', 'workspace_id': user.workspace_id,
            'generation': user.workspace_generation, 'owner_id': user.id, 'is_demo': user.workspace_is_demo,
            'profile': {key: profile[key] for key in fields},
            'capabilities': {'study': True, 'govern': True, 'sync': True, 'demo_reset': user.workspace_is_demo, 'desktop_gateway': False},
            'generation_model': _generation_model(db, user.id),
            'embedding_model': {'provider': 'hash' if isinstance(embedding, HashEmbeddingProvider) else 'openai',
                                'model': embedding.model, 'dimension': embedding.dimension},
            'csrf_token': row.csrf_token, 'expires_at': row.expires_at.isoformat() + 'Z'}


@router.post('/demo/reset')
def reset(payload: ResetInput, request: Request, actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    from app.admin.eval_candidates import export_lock, get_export_dir
    with export_lock(get_export_dir()):
        return _reset(payload, request, actor, db, get_export_dir())


def _reset(payload, request, actor, db, export_dir):
    if not request.app.state.binding.is_demo:
        raise AppError('DEMO_ONLY', '只能重置示例工作区', 403)
    keys = request.headers.getlist('x-idempotency-key')
    ids = request.headers.getlist('x-workspace-id')
    generations = request.headers.getlist('x-workspace-generation')
    if (len(keys) != 1 or not 1 <= len(keys[0]) <= 80 or len(ids) != 1 or not ids[0]
            or len(generations) != 1
            or not generations[0].isascii() or not generations[0].isdigit() or len(generations[0]) > 19):
        raise AppError('VALIDATION_ERROR', '重置需要幂等键与工作区前置条件', 422)
    enter_user_write_tx(db, actor.user_id)
    user = verify_binding(db, request.app.state.binding)
    if ids[0] != user.workspace_id:
        raise AppError('WORKSPACE_STALE', '工作区已变化', 409)
    fingerprint = {'workspace_id': ids[0], 'generation': int(generations[0]), 'confirm': True}
    from app.db.models import MutationRecord
    existing = db.get(MutationRecord, (user.id, 'system.demo.reset', keys[0]))
    if existing:
        receipt = idempotency.claim(db, keys[0], user.id, 'system.demo.reset', fingerprint)
        from app.system.cleanup import recover_cleanup
        request.app.state.demo_cleanup_pending = recover_cleanup(db, export_dir)
        return {**receipt.result, 'replayed': True}
    check_preconditions(request, user)
    idempotency.claim(db, keys[0], user.id, 'system.demo.reset', fingerprint)
    from app.db.seed import reset_demo_data
    from app.system.cleanup import plan_cleanup, recover_cleanup
    from app.core.storage import storage
    plan_cleanup(db, user, keys[0], export_dir)
    try:
        reset_demo_data(db, user, actor.session_id)
        user.workspace_generation += 1
        result = {'ok': True, 'workspace_id': user.workspace_id, 'generation': user.workspace_generation,
                  'is_demo': True, 'replayed': False}
        idempotency.finish(db, keys[0], user.id, 'system.demo.reset', fingerprint, result)
        db.commit()
    except Exception:
        db.rollback()
        for key in db.info.pop('demo_written_files', []):
            storage.delete(key)
        raise
    request.app.state.demo_cleanup_pending = recover_cleanup(db, export_dir)
    return result
