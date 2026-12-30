"""Live authorization and metadata for project source selection."""
from collections import defaultdict
from dataclasses import asdict, dataclass
import hashlib
import hmac
import json
import re
import secrets

from sqlalchemy import and_, func, or_, select

from app.auth.service import effective_school_id
from app.core.clock import clock, iso
from app.core.errors import conflict, invalid, not_found
from app.db.models import Conversation, Document, DocumentVersion, Message, School
from app.knowledge.sources import knowledge_access_reason
from app.projects.schemas import SOURCE_KINDS

# Existing package imports persist batch membership in managed original keys.
_PACK_PATH = re.compile(r"packages/([0-9a-f]{32})/[0-9a-f]{32}\.(pdf|docx|md|markdown|txt)")
_PACK_ID = re.compile(r"[0-9a-f]{32}")
_ROW_ID = re.compile(r"[1-9][0-9]{0,9}")
# The local launcher serves one process. Pagination restarts after a process restart.
_CURSOR_KEY = secrets.token_bytes(32)


@dataclass(frozen=True)
class Candidate:
    kind: str
    source_id: str
    version: str
    title: str
    scope: str
    preview: str


def ref(item):
    return item.kind, item.source_id, item.version


def _row_ids(values):
    return [int(value) for value in values if _ROW_ID.fullmatch(value) and int(value) < 2**31]


def _file_preview(version):
    publisher = re.sub(r"<[^>]*>", "", version.publisher or "")
    publisher = "".join(char for char in publisher if (char.isprintable() or char.isspace()) and char not in "<>")
    publisher = " ".join(publisher.split())
    label = f"版本 {version.version_no}"
    return f"{publisher[:120 - len(label) - 3]} · {label}" if publisher else label


def _document_candidates(actor, db, kinds, identities, *, lock):
    school_id = effective_school_id(actor)
    personal = and_(Document.scope == "personal", Document.owner_id == actor.user_id)
    campus = and_(Document.scope == "campus", Document.school_id == school_id)
    branches = []
    if "file" in kinds:
        branch = or_(personal, campus)
        if identities is not None:
            branch = and_(branch, Document.id.in_(_row_ids(identities["file"])))
        branches.append(branch)
    if "pack" in kinds:
        if identities is None:
            branches.append(DocumentVersion.file_path.startswith("packages/"))
        else:
            branches.extend(DocumentVersion.file_path.startswith(f"packages/{batch}/")
                            for batch in identities["pack"] if _PACK_ID.fullmatch(batch))
    if not branches:
        return
    school = db.get(School, school_id, populate_existing=True, with_for_update={"read": True} if lock else None)
    today = clock.local_date()
    stmt = (select(Document, DocumentVersion)
            .join(DocumentVersion, DocumentVersion.document_id == Document.id)
            .where(or_(*branches)).order_by(Document.id, DocumentVersion.version_no.desc(), DocumentVersion.id.desc()))
    if lock:
        # Separate the two row locks so the database cannot invert the L1 order.
        document_ids = db.scalars(select(Document.id).join(DocumentVersion).where(or_(*branches))
                                  .distinct()).all()
        db.scalars(select(Document.id).where(Document.id.in_(document_ids))
                   .order_by(Document.id).with_for_update(read=True)).all()
        version_ids = db.scalars(select(DocumentVersion.id).where(DocumentVersion.document_id.in_(document_ids))
                                 .order_by(DocumentVersion.id).with_for_update(read=True)).all()
        stmt = stmt.where(DocumentVersion.id.in_(version_ids))
    packs = defaultdict(list)
    for document, version in db.execute(stmt.execution_options(populate_existing=True)):
        local_campus = document.scope == "campus" and document.school_id == school_id
        owned_file = document.scope == "personal" and document.owner_id == actor.user_id
        usable = (local_campus or owned_file) and knowledge_access_reason(
            actor, db, document, version, today=today, school=school,
        ) is None
        usable = usable and (not version.published_at or version.published_at <= today)
        if usable and "file" in kinds:
            yield Candidate("file", str(document.id), str(version.id), document.title,
                            document.scope, _file_preview(version))
        if "pack" in kinds and (match := _PACK_PATH.fullmatch(version.file_path)):
            packs[match[1]].append((version.id, document.id, document.title, local_campus and usable))

    # A pack selects a whole batch, so a single revoked member hides the pack.
    for batch, members in packs.items():
        if not all(member[3] for member in members):
            continue
        versions = ",".join(str(ident) for ident in sorted(member[0] for member in members))
        version = hashlib.sha256(versions.encode("ascii")).hexdigest()
        documents = {member[1] for member in members}
        title = members[0][2]
        if len(documents) > 1:
            title = f"{title}等 {len(documents)} 份资料"
        yield Candidate("pack", batch, version, title, "campus", f"含 {len(documents)} 份资料")


def _available(actor, db, project_id, kinds, identities=None, *, lock=False):
    if "session" in kinds:
        stmt = select(Conversation).where(
            Conversation.user_id == actor.user_id,
            Conversation.project_id == project_id,
            Conversation.deleted_at.is_(None),
        )
        if identities is not None:
            stmt = stmt.where(Conversation.id.in_(_row_ids(identities["session"])))
            if lock:
                stmt = stmt.order_by(Conversation.id).with_for_update(read=True)
            for session in db.scalars(stmt.execution_options(populate_existing=True)):
                yield Candidate("session", str(session.id), iso(session.last_message_at), session.title, "project", "")
        else:
            count = select(func.count(Message.id)).where(
                Message.conversation_id == Conversation.id,
                Message.role.in_(("user", "assistant")), Message.reason_code != "rag_pending",
            ).scalar_subquery()
            for session, messages in db.execute(stmt.add_columns(count).execution_options(populate_existing=True)):
                yield Candidate("session", str(session.id), iso(session.last_message_at), session.title,
                                "project", f"{messages} 条消息")
    if "file" in kinds or "pack" in kinds:
        yield from _document_candidates(actor, db, kinds, identities, lock=lock)


def for_intents(actor, db, project_id, items, *, lock=False, acquire_locks=None):
    identities = defaultdict(set)
    for item in items:
        identities[item.kind].add(item.source_id)
    if acquire_locks is None:
        acquire_locks = lock
    options = list(_available(actor, db, project_id, identities, identities, lock=acquire_locks))
    latest = {}
    available = {ref(option) for option in options}
    for option in options:
        latest.setdefault((option.kind, option.source_id), option.version)
    allowed = set()
    for item in items:
        current = latest.get((item.kind, item.source_id))
        if current == item.version or (item.kind == "file" and item.mode == "fixed" and ref(item) in available):
            allowed.add(ref(item))
        elif lock:
            if current is None or (item.kind == "file" and ref(item) not in available):
                raise not_found()
            raise conflict("来源版本已变化，请刷新后重试", "SOURCE_UNAVAILABLE")
    return allowed


def _cursor_token(position, binding):
    payload = json.dumps([position, binding], ensure_ascii=True, separators=(",", ":")).encode("ascii")
    signature = hmac.digest(_CURSOR_KEY, payload, "sha256").hex()
    return f"{position}.{signature}"


def context_options(actor, db, project_id, *, q, kinds, cursor, limit):
    """Page authorized matches by lexical (kind, source_id) order."""
    kinds = set(SOURCE_KINDS) if kinds is None else {part.strip() for value in kinds for part in value.split(",")}
    if not kinds <= set(SOURCE_KINDS):
        raise invalid("未知的项目来源类型")
    needle = (q or "").strip().casefold()
    binding = (actor.user_id, actor.workspace_id, actor.generation, project_id, sorted(kinds), needle)
    after = ()
    if cursor is not None:
        position = cursor.partition(".")[0]
        kind, sep, ident = position.partition(":")
        if (not sep or kind not in kinds or not (_PACK_ID if kind == "pack" else _ROW_ID).fullmatch(ident)
                or not cursor.isascii() or not hmac.compare_digest(cursor, _cursor_token(position, binding))):
            raise invalid("来源分页游标无效")
        after = (kind, ident)
    latest = {}
    for option in _available(actor, db, project_id, kinds):
        # The file query orders eligible versions newest first per document.
        latest.setdefault((option.kind, option.source_id), option)
    page = [key for key in sorted(latest) if key > after and needle in latest[key].title.casefold()][:limit + 1]
    return {
        "items": [asdict(latest[key]) for key in page[:limit]],
        "next_cursor": _cursor_token(":".join(page[limit - 1]), binding) if len(page) > limit else None,
    }
