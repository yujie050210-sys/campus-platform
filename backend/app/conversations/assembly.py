"""Explicit turn inputs, frozen evidence and live visibility checks."""
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re

from pydantic import ConfigDict, Field, model_validator
from sqlalchemy import select

from app.conversations import snapshots
from app.core.clock import clock, iso
from app.core.errors import AppError, conflict, invalid, not_found
from app.db.models import (Conversation, ConversationTurn, Document, DocumentChunk, DocumentSection,
                           DocumentVersion, Message, MessageCitation)
from app.knowledge.sources import knowledge_access_reason
from app.projects import candidates
from app.projects.schemas import RevisionInput, SourceIntent
from app.rag import retrieval

MAX_BYTES = 262144
PROMPT_VERSION = "turn-evidence-v1"


class TurnInput(RevisionInput):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=2000)
    client_request_id: str = Field(min_length=4, max_length=64)
    sources: list[SourceIntent] = Field(max_length=100)

    @model_validator(mode="after")
    def normalize(self):
        self.content = self.content.strip()
        if not self.content or self.client_request_id.strip() != self.client_request_id:
            raise ValueError("空正文或无效请求标识")
        if "\x00" in self.content or "\x00" in self.client_request_id:
            raise ValueError("无效字符")
        self.content.encode()
        self.client_request_id.encode()
        seen = set()
        for item in self.sources:
            identity = item.kind, item.source_id
            if identity in seen:
                raise ValueError("重复来源")
            seen.add(identity)
            if item.kind == "pack":
                if not candidates._PACK_ID.fullmatch(item.source_id) or not re.fullmatch(
                        "[0-9a-f]{64}", item.version):
                    raise ValueError("知识包标识无效")
            elif not candidates._ROW_ID.fullmatch(item.source_id):
                raise ValueError("来源标识无效")
            elif item.kind == "file":
                if not candidates._ROW_ID.fullmatch(item.version):
                    raise ValueError("版本标识无效")
            elif not item.version.endswith("Z") or iso(datetime.fromisoformat(item.version)) != item.version:
                raise ValueError("会话版本无效")
        self.sources.sort(key=lambda item: (item.kind, item.source_id))
        return self


def unavailable():
    return conflict("资料已变化，请刷新后重试", "SOURCE_UNAVAILABLE")


def too_large():
    return invalid("所选资料超出本轮容量", "CONTEXT_TOO_LARGE")


def canonical(data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(raw.encode()) > MAX_BYTES:
        raise too_large()
    return raw


def _message_text(db, actor, conversation, message):
    if message.reason_code == "rag_pending" or not message.content.strip():
        return None
    if message.role == "user":
        return message.content
    if message.role != "assistant" or message.answer_status != "answered":
        return None
    from app.conversations.service import message_view
    if conversation.context_mode == "per_turn":
        turn = db.scalar(select(ConversationTurn).where(ConversationTurn.assistant_message_id == message.id))
        snapshot = read_snapshot(turn)
        if not snapshot or any(item["kind"] == "session" for item in snapshot["evidence"]):
            return None
    view = message_view(db, message, actor)
    return view["content"] if view["citations"] and all(c["accessible"] for c in view["citations"]) else None


def _message_hash(message, text):
    return retrieval.digest([message.conversation_id, message.id, message.role, text])


def _session(db, actor, ident):
    conversation = db.get(Conversation, ident, populate_existing=True)
    rows = db.scalars(select(Message).where(Message.conversation_id == ident,
                      Message.role.in_(("user", "assistant"))).order_by(Message.id.desc())
                      .execution_options(populate_existing=True))
    selected, remaining = [], 1500
    for message in rows:
        text = _message_text(db, actor, conversation, message)
        if not text:
            continue
        excerpt = text[:min(500, remaining)]
        selected.append(({"kind": "session", "conversation_id": ident, "message_id": message.id,
                          "role": message.role, "message_hash": _message_hash(message, text),
                          "start": 0, "end": len(excerpt), "input_hash": retrieval.digest(excerpt)}, excerpt))
        remaining -= len(excerpt)
        if not remaining or len(selected) == 10:
            break
    if not selected:
        raise invalid("来源会话没有可用消息", "NO_EVIDENCE")
    return list(reversed(selected))


def _document(db, actor, ident):
    version = db.get(DocumentVersion, ident, populate_existing=True)
    document = db.get(Document, version.document_id, populate_existing=True) if version else None
    if knowledge_access_reason(actor, db, document, version) or (
            version.published_at and version.published_at > clock.local_date()):
        raise not_found()
    if version.build_state != "succeeded" or version.chunk_count <= 0 or version.error_message:
        raise unavailable()
    return {"document_id": document.id, "version_id": ident, "version_no": version.version_no,
            "build_id": ident, "version_hash": retrieval.row_digest(version),
            "document_hash": retrieval.row_digest(document)}


def _pack(db, batch):
    versions = db.scalars(select(DocumentVersion).where(
        DocumentVersion.file_path.startswith(f"packages/{batch}/")).order_by(DocumentVersion.id)
        .execution_options(populate_existing=True))
    return [v.id for v in versions if candidates._PACK_PATH.fullmatch(v.file_path)]


def _pack_hash(ids):
    return hashlib.sha256(",".join(map(str, ids)).encode("ascii")).hexdigest()


@dataclass
class Inputs:
    sources: list
    documents: list
    sessions: list


def resolve(db, actor, project_id, payload, *, lock=False):
    if not payload.sources:
        raise invalid("请选择本轮资料", "CONTEXT_REQUIRED")
    candidates.for_intents(actor, db, project_id, payload.sources, lock=True, acquire_locks=lock)
    sources, sessions, versions = [], [], set()
    for item in payload.sources:
        source = item.model_dump()
        if item.kind == "session":
            sessions.extend(_session(db, actor, int(item.source_id)))
        else:
            ids = [int(item.version)] if item.kind == "file" else _pack(db, item.source_id)
            if item.kind == "pack" and _pack_hash(ids) != item.version:
                raise unavailable()
            source["resolved_version_ids"] = ids
            versions.update(ids)
        sources.append(source)
    if sum(len(text) for _, text in sessions) > 2500:
        raise too_large()
    documents = []
    for ident in sorted(versions):
        documents.append(_document(db, actor, ident))
        chunks = db.scalars(select(DocumentChunk).where(DocumentChunk.version_id == ident)
                            .order_by(DocumentChunk.id).execution_options(populate_existing=True)).all()
        if not chunks or not any(chunk.content.strip() for chunk in chunks):
            raise unavailable()
        for chunk in chunks:
            if chunk.section_id:
                parent = db.get(DocumentSection, chunk.section_id, populate_existing=True)
                if parent is None or parent.version_id != ident or not parent.content.strip():
                    raise unavailable()
    return Inputs(sources, documents, sessions)


def _fingerprint(db, entry):
    return snapshots.evidence_fingerprint(db, {
        **entry, "matched_spans": [{"chunk_id": ident} for ident in entry["matched_chunk_ids"]]
    })


def assemble(db, inputs, question, before_rerank):
    ids = [doc["version_id"] for doc in inputs.documents]
    remaining = 3500 - sum(len(text) for _, text in inputs.sessions)
    evidence, passages, hits = [], [], {}
    if ids:
        results = retrieval.retrieve(db, question, ids, before_rerank=before_rerank)
        for hit in results:
            if not remaining:
                break
            if hit["version_id"] not in ids or hit["build_id"] != hit["version_id"]:
                raise unavailable()
            text = hit["llm_context"][:remaining]
            if not text.strip():
                continue
            entry = {"kind": "document", "version_id": hit["version_id"], "chunk_id": hit["chunk_id"],
                     "section_id": hit["section_id"], "matched_chunk_ids": [
                         span["chunk_id"] for span in hit["matched_spans"]],
                     "fingerprint": hit["_fingerprint"], "input_hash": retrieval.digest(text),
                     "no": len(evidence) + 1}
            if _fingerprint(db, entry) != entry["fingerprint"]:
                raise unavailable()
            hits[entry["no"]] = hit
            evidence.append(entry)
            passages.append(text)
            remaining -= len(text)
    for entry, text in inputs.sessions:
        evidence.append({**entry, "no": len(evidence) + 1})
        passages.append(text)
    if not evidence:
        raise invalid("没有可用证据", "NO_EVIDENCE")
    used = {hit["version_id"] for hit in hits.values()}
    sources = [{**item, "used": item["kind"] == "session" or bool(used.intersection(
        item.get("resolved_version_ids", ())))} for item in inputs.sources]
    return sources, evidence, passages, hits


def read_snapshot(turn):
    if turn is None or turn.assembly_version != 1:
        return None
    try:
        data = json.loads(turn.assembly_json)
        if (data.keys() != {"schema_version", "workspace_id", "generation", "project_id", "conversation_id",
                           "project_revision", "sources", "documents", "evidence", "citations",
                           "input_order_hash", "prompt_version", "model"}
                or not all(isinstance(data[key], list) for key in ("sources", "documents", "evidence", "citations"))
                or not all(isinstance(item, dict) for key in ("sources", "documents", "evidence", "citations")
                           for item in data[key])
                or canonical(data) != turn.assembly_json or retrieval.digest(data) != turn.assembly_hash
                or data["schema_version"] != 1 or data["prompt_version"] != PROMPT_VERSION
                or (data["project_id"], data["conversation_id"], data["project_revision"]) != (
                    turn.project_id, turn.conversation_id, turn.project_revision)
                or retrieval.digest(data["evidence"]) != data["input_order_hash"]):
            return None
        return data
    except (AppError, AttributeError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
        return None


def _session_excerpt(db, actor, project_id, item):
    conversation = db.get(Conversation, item["conversation_id"], populate_existing=True)
    if not conversation or conversation.deleted_at or (conversation.user_id, conversation.project_id) != (
            actor.user_id, project_id):
        raise unavailable()
    message = db.get(Message, item["message_id"], populate_existing=True)
    if not message or message.conversation_id != conversation.id or message.role != item["role"]:
        raise unavailable()
    text = _message_text(db, actor, conversation, message)
    if not text or _message_hash(message, text) != item["message_hash"]:
        raise unavailable()
    quote = text[item["start"]:item["end"]]
    if not quote or retrieval.digest(quote) != item["input_hash"]:
        raise unavailable()
    return quote


def _source_visible(db, actor, item, documents):
    if item["kind"] == "session":
        return True
    ids = item["resolved_version_ids"]
    if not ids or (item["kind"] == "pack" and _pack_hash(ids) != item["version"]):
        return False
    try:
        for ident in ids:
            doc = _document(db, actor, ident)
            if doc != documents[ident]:
                return False
            if item["kind"] == "file" and (str(doc["document_id"]), str(ident)) != (
                    item["source_id"], item["version"]):
                return False
            if item["kind"] == "pack":
                version = db.get(DocumentVersion, ident)
                match = candidates._PACK_PATH.fullmatch(version.file_path)
                if not match or match[1] != item["source_id"] or db.get(Document, doc["document_id"]).scope != "campus":
                    return False
        return True
    except AppError:
        return False


def _project(db, actor, turn, message, data):
    from app.conversations.service import citation_view
    if (not data or not actor or turn.owner_id != actor.user_id or turn.conversation_id != message.conversation_id
            or turn.assistant_message_id != message.id or message.request_id != turn.client_request_id
            or message.answer_status != "answered" or data["workspace_id"] != actor.workspace_id):
        raise unavailable()
    conversation = db.get(Conversation, turn.conversation_id, populate_existing=True)
    if not conversation or conversation.deleted_at or (conversation.project_id, conversation.user_id) != (
            turn.project_id, actor.user_id):
        raise unavailable()
    documents = {doc["version_id"]: doc for doc in data["documents"]}
    if len(documents) != len(data["documents"]):
        raise unavailable()
    source_keys = set()
    evidence, quotes, sources = {}, {}, []
    used_versions, used_sessions = set(), set()
    for source in data["sources"]:
        key = source["kind"], source["source_id"]
        if key in source_keys or source["kind"] not in ("file", "pack", "session") or type(source["used"]) is not bool:
            raise unavailable()
        source_keys.add(key)
        if not _source_visible(db, actor, source, documents):
            if source["used"]:
                raise unavailable()
            continue
        if source["used"]:
            if source["kind"] == "session":
                used_sessions.add(int(source["source_id"]))
            else:
                used_versions.update(source["resolved_version_ids"])
        sources.append({key: source[key] for key in ("kind", "source_id", "version", "mode", "used")})
    for no, item in enumerate(data["evidence"], 1):
        if item["no"] != no:
            raise unavailable()
        evidence[no] = item
        if item["kind"] == "session" and item["conversation_id"] in used_sessions:
            if item["conversation_id"] == turn.conversation_id:
                raise unavailable()
            quotes[no] = _session_excerpt(db, actor, turn.project_id, item)
        elif item["kind"] != "document" or item["version_id"] not in used_versions or (
                _fingerprint(db, item) != item["fingerprint"]):
            raise unavailable()
    for source in data["sources"]:
        if not source["used"]:
            continue
        if source["kind"] == "session":
            present = any(item["kind"] == "session" and item["conversation_id"] == int(source["source_id"])
                          for item in evidence.values())
        else:
            present = any(item["kind"] == "document" and item["version_id"] in source["resolved_version_ids"]
                          for item in evidence.values())
        if not present:
            raise unavailable()
    citations, seen = [], set()
    for mapping in data["citations"]:
        no = mapping["no"]
        item = evidence[no]
        if no in seen or item["kind"] != mapping["kind"]:
            raise unavailable()
        seen.add(no)
        if item["kind"] == "session":
            if mapping["message_id"] != item["message_id"]:
                raise unavailable()
            citations.append({"kind": "session", "citation_id": f"s-{turn.id}-{no}", "citation_no": no,
                              "title": "会话资料", "scope": "project", "locator_text": "会话消息",
                              "source_conversation_id": item["conversation_id"],
                              "source_message_id": item["message_id"], "role": item["role"], "accessible": True})
        else:
            citation = db.get(MessageCitation, mapping["citation_id"], populate_existing=True)
            if not citation or (citation.message_id, citation.citation_no, citation.version_id, citation.chunk_id) != (
                    message.id, no, item["version_id"], item["chunk_id"]):
                raise unavailable()
            projected = citation_view(citation, db, actor)
            if not projected["accessible"]:
                raise unavailable()
            citations.append({"kind": "document", **projected})
    if not seen or seen != {int(n) for n in re.findall(r"\[([0-9]+)\]", message.content)}:
        raise unavailable()
    return {"sources": sources}, citations, quotes


def project(db, actor, turn, message):
    try:
        return _project(db, actor, turn, message, read_snapshot(turn))
    except (AppError, KeyError, ValueError, TypeError, OverflowError, AttributeError, RecursionError):
        return None, [], {}
