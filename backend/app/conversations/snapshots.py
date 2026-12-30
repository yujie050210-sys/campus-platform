"""Plain-value generation inputs and their commit-time integrity checks.

This module stores no provider secrets. A version id identifies a row, not a
build: actual version, child and parent values are hashed together.
"""
from __future__ import annotations

import json
import math
import re

from sqlalchemy import select

from app.auth.service import Actor, actor_from
from app.core.clock import clock
from app.core.errors import AppError, conflict, not_found, unauthorized
from app.db.models import (Conversation, Document, DocumentChunk, DocumentSection,
                           DocumentVersion, User, UserSession)
from app.rag import chunking, retrieval
from app.rag.answering import PROMPT_VERSION
from app.rag.retrieval import digest, evidence_digest, row_digest

CONFIG_KEYS = ("provider", "model_name", "scope", "embedding_model", "embedding_dimension",
               "top_k", "candidate_k", "chunking", "thresholds", "reranker", "prompt_version")


def plain(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def json_object(raw):
    try:
        value = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def safe_label(value):
    # Keep identifiers such as org/model and model:tag out of free-form text.
    if not isinstance(value, str) or not 1 <= len(value) <= 160:
        return None
    if value.lower().startswith(("sk-", "sk_")) or ":/" in value:
        return None
    return value if re.fullmatch(r"\w[\w.:+-]*(?:/\w[\w.:+-]*)?", value) else None


def evidence_fingerprint(db, item):
    version = db.get(DocumentVersion, item["version_id"], populate_existing=True)
    chunk_ids = list(dict.fromkeys([item["chunk_id"], *[
        span["chunk_id"] for span in item.get("matched_spans", [])]]))
    children = [db.get(DocumentChunk, cid, populate_existing=True) for cid in chunk_ids]
    if version is None or any(c is None or c.version_id != version.id for c in children):
        return None
    primary = children[0]
    section_id = item.get("section_id", primary.section_id)
    parent = db.get(DocumentSection, section_id, populate_existing=True) if section_id else None
    if section_id and (parent is None or parent.version_id != version.id):
        return None
    document = db.get(Document, version.document_id, populate_existing=True)
    if document is None or any(child.section_id != section_id for child in children):
        return None
    return evidence_digest((row_digest(version), row_digest(document)), children, parent)


def freeze_evidence(db, evidence):
    frozen = plain(list(evidence))
    for item in frozen:
        if not item.get("_fingerprint") or item["_fingerprint"] != evidence_fingerprint(db, item):
            raise AppError("SOURCE_UNAVAILABLE", "检索资料已变化", 409)
    return frozen


def pending_references(evidence):
    # Staging needs only immutable identities, ranks and checksums. The live
    # citation text and locator are reconstructed under the version locks.
    fields = ("source_id", "chunk_id", "version_id", "build_id", "section_id",
              "matched_spans", "rank", "raw_distance", "_fingerprint")
    return [{key: item[key] for key in fields} for item in evidence]


def profile(actor, user=None):
    return {"user_id": actor.user_id, "session_id": actor.session_id,
            "school_id": actor.school_id, "department": actor.department, "grade": actor.grade,
            "role": actor.role, "generation": getattr(user, "workspace_generation", 1),
            "workspace_id": getattr(user, "workspace_id", None)}


def require_legacy_context(conversation):
    if conversation.context_mode != "legacy":
        raise conflict("该会话需要按轮发送", "CONTEXT_MODE_UNSUPPORTED")


def _fresh_identity(actor, db, *, lock=False):
    """Lock order: user, session, conversation, then input versions in caller."""
    pg_lock = lock and db.get_bind().dialect.name == "postgresql"
    def get(model, ident):
        statement = select(model).where(model.id == ident).execution_options(populate_existing=True)
        if pg_lock:
            statement = statement.with_for_update(read=model is not Conversation)
        return db.scalar(statement)
    user = get(User, actor.user_id)
    if user is None or user.status != "active":
        raise unauthorized()
    if actor.session_id and (user.workspace_id != actor.workspace_id or user.workspace_generation != actor.generation):
        raise AppError('WORKSPACE_STALE', '工作区已变化，请重新初始化', 409)
    # session_id=0 is the established internal service/test actor convention.
    # Authenticated HTTP actors always carry a persisted, positive session id.
    session_id = getattr(actor, "session_id", 0)
    session = get(UserSession, session_id) if session_id else None
    if session_id and (session is None or session.user_id != actor.user_id
            or session.revoked_at is not None or session.expires_at <= clock.now().replace(tzinfo=None)):
        raise unauthorized()
    if "trusted_binding" in db.info:
        from app.auth.workspace import verify_binding
        verify_binding(db, db.info["trusted_binding"])
    return user, session


def fresh_actor(actor, db, *, lock=False):
    user, session = _fresh_identity(actor, db, lock=lock)
    return actor_from(user, session) if session is not None else actor


def fresh_context(actor, db, conversation_id, *, lock=False):
    user, session = _fresh_identity(actor, db, lock=lock)
    statement = select(Conversation).where(Conversation.id == conversation_id).execution_options(populate_existing=True)
    if lock:
        statement = statement.with_for_update()
    conversation = db.scalar(statement)
    if conversation is None or conversation.user_id != actor.user_id or conversation.deleted_at is not None:
        raise not_found("会话不存在或已不可访问")
    require_legacy_context(conversation)
    if session is not None:
        live = actor_from(user, session)
    else:
        live = Actor(user.id, user.role, 0, user.status, user.username, user.display_name,
                     user.department, user.grade, user.school_id)
    return live, conversation, profile(live, user)


def config_snapshot(scope, metrics, *, provider=None, model=None):
    executed = bool(metrics.get("retrieval_executed"))
    return {"snapshot_version": "rag-v2", "provider": safe_label(provider), "model_name": safe_label(model),
            "scope": scope,
            "embedding_model": safe_label(metrics.get("embedding_model")) if executed else None,
            "embedding_dimension": metrics.get("embedding_dimension") if executed else None,
            "top_k": metrics.get("top_k") if executed else None,
            "candidate_k": metrics.get("candidate_k") if executed else None,
            "chunking": {"parent_target": chunking.PARENT_TARGET, "parent_max": chunking.PARENT_MAX,
                         "child_target": chunking.CHILD_TARGET, "child_overlap": chunking.CHILD_OVERLAP,
                         "child_hard_limit": chunking.CHILD_HARD_LIMIT} if executed else None,
            "thresholds": {"coverage_strong": retrieval.COVERAGE_STRONG,
                           "coverage_min": retrieval.COVERAGE_MIN, "sim_min": retrieval.SIM_MIN,
                           "coverage_with_sim": retrieval.COVERAGE_WITH_SIM,
                           "sim_with_coverage": retrieval.SIM_WITH_COVERAGE,
                           "long_phrase": retrieval.LONG_PHRASE,
                           "rerank": retrieval.RERANK_SCORE_THRESHOLD,
                           "min_similarity": metrics.get("min_similarity")} if executed else None,
            "reranker": {"provider": safe_label(metrics.get("reranker")),
                         "model": safe_label(metrics.get("rerank_model")),
                         "fallback": metrics.get("rerank_fallback")} if executed else None,
            "prompt_version": PROMPT_VERSION if provider else None}


def config_summary(raw):
    saved = json_object(raw)
    # Pre-v2 snapshots included invented top_k/chunk_target and are not evidence.
    if saved.get("snapshot_version") != "rag-v2":
        return {**dict.fromkeys(CONFIG_KEYS), "historical_unknown": True}

    def scalar(name, value):
        if name in ("provider", "model_name", "model", "scope", "embedding_model", "prompt_version"):
            return safe_label(value)
        if type(value) in (int, bool) or (type(value) is float and math.isfinite(value)):
            return value
        return None

    result = {key: scalar(key, saved.get(key)) for key in CONFIG_KEYS}
    # Nested projections must also be allowlists, never a recursive passthrough.
    for key, keys in {"chunking": ("parent_target", "parent_max", "child_target", "child_overlap", "child_hard_limit"),
                      "thresholds": ("coverage_strong", "coverage_min", "sim_min", "coverage_with_sim", "sim_with_coverage", "long_phrase", "rerank", "min_similarity"),
                      "reranker": ("provider", "model", "fallback")}.items():
        value = saved.get(key)
        result[key] = {k: scalar(k, value.get(k)) for k in keys} if isinstance(value, dict) else None
    return result


def require_current_workspace(snapshot, latest):
    old = snapshot.get("_profile")
    if old and (old.get("generation") != latest.get("generation")
                or old.get("workspace_id") != latest.get("workspace_id")):
        raise AppError("WORKSPACE_STALE", "工作区代次已变化", 409)


def validate_inputs(actor, db, scope, evidence):
    from app.knowledge import service as knowledge

    if not evidence:
        return True
    allowed = set(knowledge.resolve_access(actor, db, scope)["usable_version_ids"])
    for item in evidence:
        if item["version_id"] not in allowed:
            return False
        current = evidence_fingerprint(db, item)
        if current is None or current != item.get("_fingerprint"):
            return False
    return True
