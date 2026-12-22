"""Persistent single-owner binding and process-local launch tickets."""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import select

from app.core.config import settings
from app.core.db_locks import begin_write_tx
from app.core.errors import AppError
from app.core.schema_contract import has_owner_credentials, has_workspace_binding
from app.db.models import DEFAULT_PROJECT_NAME, Project, School, User, UserPreference


@dataclass(frozen=True)
class Binding:
    owner_id: int
    workspace_id: str
    school_id: int
    is_demo: bool


def initialize_owner(db, mode, *, allow_create=False):
    """Create only for a trusted new directory; existing ambiguous DBs fail closed."""
    demo = mode == 'demo'
    if mode not in {'personal', 'demo'}:
        raise RuntimeError('Unknown workspace mode')
    db.rollback()
    begin_write_tx(db)
    users = list(db.scalars(select(User).with_for_update()))
    school = db.get(School, settings.school_id)
    if school is None or not school.is_active:
        db.rollback()
        raise RuntimeError('Instance school must exist and be active')
    if not users and allow_create:
        user = User(username='local-owner', password_hash='!', role='student', status='active',
                    school_id=school.id, workspace_id=str(uuid4()), workspace_generation=1,
                    workspace_is_demo=demo)
        db.add(user)
        db.flush()
        db.add(UserPreference(user_id=user.id))
        db.add(Project(owner_id=user.id, name=DEFAULT_PROJECT_NAME, is_default=True))
        users = [user]
    if len(users) != 1:
        db.rollback()
        raise RuntimeError('OWNER_IMPORT_REQUIRED: workspace must contain exactly one owner')
    user = users[0]
    if (not has_owner_credentials(user.username, user.password_hash, user.status, user.school_id, school.id)
            or not has_workspace_binding(user.workspace_id, user.workspace_generation, user.workspace_is_demo, demo)):
        db.rollback()
        raise RuntimeError('OWNER_BINDING_INVALID: explicit offline activation required')
    binding = Binding(user.id, user.workspace_id, school.id, demo)
    db.commit()
    return binding


def verify_binding(db, binding):
    users = list(db.scalars(select(User).execution_options(populate_existing=True)))
    if len(users) != 1:
        raise AppError('UNAUTHORIZED', '工作区绑定无效，请从启动器重连', 401)
    user = users[0]
    if (user.id != binding.owner_id or user.workspace_id != binding.workspace_id
            or user.school_id != binding.school_id or user.workspace_is_demo != binding.is_demo
            or user.status != 'active' or user.workspace_generation < 1):
        raise AppError('UNAUTHORIZED', '工作区绑定无效，请从启动器重连', 401)
    return user


def cookie_name(workspace_id):
    return 'campus_local_' + workspace_id.replace('-', '')


class LaunchTickets:
    """Only digests survive issue(); one outstanding Web ticket, 60 seconds."""
    def __init__(self, monotonic=time.monotonic):
        self._clock, self._lock, self._entry = monotonic, threading.Lock(), None

    def issue(self, workspace_id, generation, *, channel='web'):
        if channel != 'web':
            raise RuntimeError('Native bridge is disabled')
        raw = secrets.token_urlsafe(32)
        with self._lock:
            self._entry = (hashlib.sha256(raw.encode()).digest(), channel, workspace_id,
                           generation, self._clock() + 60)
        return raw

    def consume(self, raw, workspace_id, generation):
        digest = hashlib.sha256(raw.encode()).digest()
        with self._lock:
            entry = self._entry
            if (entry is None or not secrets.compare_digest(entry[0], digest)
                    or entry[1:4] != ('web', workspace_id, generation) or self._clock() >= entry[4]):
                raise AppError('TICKET_INVALID', '启动票据无效，请从启动器重新打开', 401)
            self._entry = None


def check_preconditions(request, user):
    ids = request.headers.getlist('x-workspace-id')
    generations = request.headers.getlist('x-workspace-generation')
    if (len(ids) != 1 or len(generations) != 1 or not ids[0]
            or not generations[0].isascii() or not generations[0].isdigit()
            or len(generations[0]) > 19):
        raise AppError('VALIDATION_ERROR', '需要唯一的工作区和代次前置条件', 422)
    if ids[0] != user.workspace_id or int(generations[0]) != user.workspace_generation:
        raise AppError('WORKSPACE_STALE', '工作区已变化，请重新初始化', 409)
