"""Controlled owner injection for legacy resource/transaction test datasets.

These tests deliberately retain foreign rows to exercise object ownership. The
local launch and singleton invariants are tested with real tickets, without this
override, in test_system_session/test_local_workspace. This helper validates
real persisted sessions, Origin, CSRF and workspace fencing; it only supplies the
trusted owner selection that the launcher normally supplies.
"""
from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from uuid import uuid4

from app.auth import service as auth
from app.auth.workspace import Binding, cookie_name, check_preconditions
from app.core.db import get_db, SessionLocal
from app.core.errors import unauthorized
from app.db.models import User


class Actor(auth.Actor):
    def __init__(self, *args, **kwargs):
        ident = args[0] if args else kwargs.get('user_id')
        with SessionLocal() as db:
            user = db.get(User, ident)
            if len(args) < 9 and 'school_id' not in kwargs:
                kwargs['school_id'] = user.school_id if user and user.school_id else 3442
            kwargs.setdefault('workspace_id', user.workspace_id if user and user.workspace_id else 'synthetic-owner')
            kwargs.setdefault('generation', user.workspace_generation if user else 1)
        super().__init__(*args, **kwargs)


def controlled_actor(request: Request, db: Session = Depends(get_db)):
    auth.check_origin(request)
    if request.headers.getlist('authorization'):
        raise unauthorized()
    binding = request.app.state.binding
    raw = request.cookies.get(cookie_name(binding.workspace_id))
    if not raw:
        raise unauthorized()
    user, session = auth._resolve_fresh(db, auth.token_hash(raw, binding.workspace_id))
    if user.id != binding.owner_id or user.workspace_id != binding.workspace_id:
        raise unauthorized()
    if request.method in {'POST', 'PUT', 'PATCH', 'DELETE'}:
        auth._verify_csrf(request, session)
    if request.method in {'POST', 'PUT', 'PATCH', 'DELETE'} or request.url.path.endswith('/sync/pull'):
        check_preconditions(request, user)
    request.state.session = session
    return auth.actor_from(user, session)


def login_headers(client, identity=None):
    with SessionLocal() as db:
        if hasattr(identity, 'user_id'):
            user = db.get(User, identity.user_id)
        elif hasattr(identity, 'id'):
            user = db.get(User, identity.id)
        elif isinstance(identity, str):
            user = db.scalar(select(User).where(User.username == identity))
        else:
            user = db.get(User, client.app.state.binding.owner_id)
        assert user is not None
        unused = db.scalar(select(User).where(User.username == 'local-owner', User.id != user.id))
        if unused is not None:
            db.delete(unused)
            db.flush()
        if not user.workspace_id:
            user.workspace_id = str(uuid4())
        if user.school_id is None:
            user.school_id = 3442
        raw, row = auth.create_session(db, user)
        client.app.state.binding = Binding(user.id, user.workspace_id, user.school_id, user.workspace_is_demo)
        client.cookies.clear()
        client.cookies.set(cookie_name(user.workspace_id), raw, domain='127.0.0.1', path='/api/v1')
        headers = {'Origin': str(client.base_url).rstrip('/'), 'X-CSRF-Token': row.csrf_token,
                   'X-Workspace-Id': user.workspace_id, 'X-Workspace-Generation': str(user.workspace_generation)}
        client.headers.update({key: value for key, value in headers.items() if key != 'X-CSRF-Token'})
        client.headers.pop('X-CSRF-Token', None)
        client.app.dependency_overrides[auth.require_actor] = controlled_actor
        return headers


def launch_response(client, identity=None):
    """Response-shaped adapter for old fixture bodies; no retired HTTP endpoint."""
    import httpx
    headers = login_headers(client, identity)
    with SessionLocal() as db:
        user = db.get(User, client.app.state.binding.owner_id)
        body = {'csrf_token': headers['X-CSRF-Token'], 'user': auth.public_user(user),
                'workspace_id': user.workspace_id, 'generation': user.workspace_generation}
    return httpx.Response(200, json=body)


from contextlib import contextmanager


@contextmanager
def peer_client(client):
    """A second HTTP client for the already-running app, without restarting it."""
    from fastapi.testclient import TestClient
    peer = TestClient(client.app, base_url=str(client.base_url), headers=dict(client.headers))
    try:
        yield peer
    finally:
        peer.close()
