"""受控 Agent：白名单工具、结构化草案、确认后事务写入。

Mock 模式不调用外部模型：规则解析目标与可用时间，产出结构化草案。
无论哪种模式，写操作都只能经由确认事务调用业务服务。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.auth.service import Actor, audit
from app.conversations.snapshots import require_legacy_context
from app.core.clock import clock, iso
from app.core.config import settings
from app.core.errors import conflict, invalid, not_found
from app.core.idempotency import claim, finish, replay
from app.projects.service import owned_project
from app.db.models import AgentAction, AgentRun, Conversation, MutationRecord, StudyTask
from app.study import service as study
from app.study.summary import study_summary

ALLOWED_TOOLS = {"study.summary", "study.tasks", "plan.draft", "task.reschedule"}
READ_ONLY_TOOLS = {"study.summary", "study.tasks"}


def _hash(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _bound_preview_hash(
    user_id: int,
    action_type: str,
    payload: dict,
    expected_version: int | None,
    expires_at,
) -> str:
    """草案预览指纹：绑定用户、动作类型、完整 payload、版本快照与过期时刻。

    run_agent 生成草案与 confirm_action 校验共用本函数（冻结 §2.4）。旧草案只对
    payload 做 hash，确认时必然与这里不一致，按冻结明确拒绝，不做兼容降级。
    ``expires_at`` 统一截到秒再经 ``iso()`` 序列化：SQLite 之外的 DateTime 列默认
    可能丢微秒，截到秒可保证落库—重读—重建三段字节一致，不会误报 PREVIEW_MISMATCH。
    """
    expires_key = iso(expires_at.replace(microsecond=0)) if expires_at is not None else None
    return _hash(
        {
            "user_id": user_id,
            "action_type": action_type,
            "payload": payload,
            "expected_version": expected_version,
            "expires_at": expires_key,
        }
    )


def _stored_preview_hash(action: AgentAction) -> str:
    """从 AgentAction 行重建与生成时一致的绑定指纹；payload 损坏按篡改处理。"""
    try:
        payload = json.loads(action.payload_json or "{}")
    except (TypeError, ValueError) as exc:
        raise conflict("预览内容已变化，请重新核对", "PREVIEW_MISMATCH") from exc
    return _bound_preview_hash(
        action.user_id,
        action.action_type,
        payload,
        action.expected_version,
        action.expires_at,
    )


def _clarify_view(candidates: list[StudyTask], reason: str) -> dict:
    """澄清候选只暴露本人可见字段，最多 5 条（冻结 §2.7）。"""
    return {
        "candidates": [
            {"id": task.id, "title": task.title, "scheduled_date": task.scheduled_date.isoformat()}
            for task in candidates[:5]
        ],
        "reason": reason,
    }


def _transient_run_view(intent: str, reply: str, tools: list[str], rounds: int = 1) -> dict:
    """澄清路径零写入：返回不落库的 run 视图，形状与正常 run 一致。"""
    return {
        "id": None,
        "intent": intent,
        "status": "completed",
        "reply": reply,
        "tools": tools,
        "rounds": rounds,
        "created_at": iso(clock.now()),
    }


def _pick_reschedule_target(tasks: list[StudyTask], text: str) -> StudyTask | None:
    """不默选：消息里恰好点名一个任务标题才选定，否则交给澄清。"""
    matched = [task for task in tasks if task.title and task.title in text]
    if len(matched) == 1:
        return matched[0]
    if matched:
        return None
    if len(tasks) == 1:
        return tasks[0]
    return None


def _extract_deadline(message: str) -> date:
    today = clock.local_date()
    iso_match = re.search(r"(\d{4})-(\d{2})-(\d{2})", message)
    if iso_match:
        return date(int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3)))
    cn_match = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", message)
    if cn_match:
        candidate = date(today.year, int(cn_match.group(1)), int(cn_match.group(2)))
        if candidate < today:
            candidate = date(today.year + 1, candidate.month, candidate.day)
        return candidate
    weeks = re.search(r"(\d+)\s*(周|星期)", message)
    if weeks:
        return today + timedelta(days=7 * int(weeks.group(1)))
    days = re.search(r"(\d+)\s*天", message)
    if days:
        return today + timedelta(days=int(days.group(1)))
    return today + timedelta(days=7)


def _extract_minutes(message: str) -> int:
    match = re.search(r"每天\s*(\d+)\s*分钟", message)
    if match:
        return max(10, min(480, int(match.group(1))))
    hours = re.search(r"每天\s*(\d+(?:\.\d+)?)\s*小时", message)
    if hours:
        return max(10, min(480, int(float(hours.group(1)) * 60)))
    return 60


def _topics(message: str) -> list[str]:
    cleaned = re.sub(r"帮我|请|制定|做|一个|一份|计划|安排|学习|复习|准备|每天.*", " ", message)
    parts = [p.strip(" ，,。；;：:") for p in re.split(r"[、，,；;]|和|与", cleaned)]
    parts = [p for p in parts if len(p) >= 2]
    return parts[:8]


def run_agent(actor: Actor, db: Session, message: str, conversation_id: int | None, key: str | None, *, project_id: int | None = None) -> dict:
    payload_key = {"message": message, "conversation_id": conversation_id}
    text = (message or "").strip()
    if not text:
        raise invalid("请输入你的学习需求")

    if project_id is not None and conversation_id is None:
        raise invalid("指定项目时必须关联会话")
    conversation = _visible_conversation(actor, db, conversation_id) if conversation_id is not None else None
    if conversation is not None:
        _check_project(actor, db, conversation, project_id)
        require_legacy_context(conversation)

    # 保留 B03-02 §2.2 的顺序，幂等键判定先于来源不可访问的 404。
    # 已有同 key 记录时先按指纹/状态裁决（指纹不符 → 409 MUTATION_KEY_CONFLICT；
    # status != active（含隐私清理后 invalidated）→ 409 MUTATION_KEY_INVALID），
    # 不能被来源会话的 404 掩盖。未命中不写任何行（澄清要求零写入）。
    if key:
        existing = db.get(MutationRecord, (actor.user_id, "agent.run", key))
        if existing is not None:
            cached = replay(db, key, actor.user_id, "agent.run", payload_key)
            if cached:
                run = db.get(AgentRun, cached["run"]["id"], populate_existing=True)
                if (run is None or run.user_id != actor.user_id or run.conversation_id != conversation_id
                        or conversation_id is not None and conversation is None):
                    raise not_found()
                if cached.get("action"):
                    action = db.get(AgentAction, cached["action"]["id"], populate_existing=True)
                    if (action is None or action.user_id != actor.user_id or action.run_id != run.id
                            or cached["action"].get("run_id") != run.id):
                        raise not_found()
                return cached

    if conversation_id is not None and conversation is None:
        raise not_found("会话不存在或已不可访问")

    today = clock.local_date()
    summary = study_summary(actor, db, today - timedelta(days=6), today)
    tasks = study.list_tasks(actor, db, local_date=today)

    intent = "chat"
    if re.search(r"计划|安排|规划|复习|备考|冲刺", text):
        intent = "plan"
    elif re.search(r"改期|推迟|调整|挪到|延后", text):
        intent = "reschedule"

    target: StudyTask | None = None
    if intent == "reschedule":
        candidates = db.scalars(
            select(StudyTask)
            .where(StudyTask.owner_id == actor.user_id, StudyTask.deleted_at.is_(None), StudyTask.status == "todo")
            .order_by(StudyTask.scheduled_date, StudyTask.id)
        ).all()
        if not candidates:
            raise invalid("当前没有可以调整的待办任务")
        target = _pick_reschedule_target(candidates, text)
        if target is None:
            # 多候选必须澄清，不默认选第一个；本分支不 claim、不建 AgentRun、不写业务行。
            matched = [task for task in candidates if task.title and task.title in text]
            visible = matched if len(matched) > 1 else candidates
            if len(candidates) > 5 or len(visible) > 5:
                reason = "匹配到多个可调整的待办任务，请补充更多条件后重试"
            else:
                reason = "匹配到多个可调整的待办任务，请指定要调整的任务标题"
            clarify = _clarify_view(visible, reason)
            return {
                "run": _transient_run_view("clarify", clarify["reason"], ["study.summary", "study.tasks"]),
                "action": None,
                "clarify": clarify,
            }

    claimed = claim(db, key, actor.user_id, "agent.run", payload_key)
    if claimed.kind == "replay":
        return claimed.result

    run = AgentRun(user_id=actor.user_id, conversation_id=conversation_id, message=text, rounds=1)
    db.add(run)
    db.flush()

    action_payload: dict | None = None
    tool_used: list[str] = ["study.summary", "study.tasks"]

    if intent == "plan":
        deadline = _extract_deadline(text)
        if deadline <= today:
            raise invalid("截止日期需要晚于今天")
        minutes = _extract_minutes(text)
        topics = _topics(text) or ["基础知识", "重点章节", "习题巩固"]
        total_days = (deadline - today).days + 1
        per_day = max(1, min(3, round(minutes / 25)))
        tasks_payload: list[dict] = []
        cursor = today
        topic_index = 0
        day_index = 1
        while cursor <= deadline and len(tasks_payload) < 60:
            for slot in range(per_day):
                topic = topics[topic_index % len(topics)]
                tasks_payload.append(
                    {
                        "title": f"{topic}（第 {day_index} 天）" if per_day == 1 else f"{topic} · 第 {slot + 1} 段",
                        "scheduled_date": cursor.isoformat(),
                        "estimated_minutes": max(15, min(60, round(minutes / per_day))),
                        "priority": "high" if cursor <= today + timedelta(days=2) else "normal",
                    }
                )
                topic_index += 1
            cursor += timedelta(days=1)
            day_index += 1

        action_payload = {
            "action_type": "plan.create",
            "plan": {
                "title": f"{topics[0]}学习计划"[:60],
                "goal": text[:500],
                "start_date": today.isoformat(),
                "end_date": deadline.isoformat(),
                "daily_minutes": minutes,
                "tasks": tasks_payload,
            },
            "affected_dates": sorted({t["scheduled_date"] for t in tasks_payload}),
            "task_count": len(tasks_payload),
            "total_days": total_days,
        }
        tool_used.append("plan.draft")
        run.intent = "plan"
        run.reply = (
            f"已生成计划草案：共 {len(tasks_payload)} 个任务，覆盖 {total_days} 天，"
            f"每天可用 {minutes} 分钟。请核对日期与负荷后确认，确认前不会写入任何计划。"
        )
    elif intent == "reschedule":
        if target is None:  # pragma: no cover - 澄清分支已提前返回
            raise invalid("无法确定要调整的任务")
        new_date = today + timedelta(days=1)
        explicit = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
        if explicit:
            new_date = date(int(explicit.group(1)), int(explicit.group(2)), int(explicit.group(3)))
        action_payload = {
            "action_type": "task.reschedule",
            "task_id": target.id,
            "title": target.title,
            "from_date": target.scheduled_date.isoformat(),
            "to_date": new_date.isoformat(),
            "expected_version": target.version,
            "affected_dates": [target.scheduled_date.isoformat(), new_date.isoformat()],
        }
        tool_used.append("task.reschedule")
        run.intent = "reschedule"
        run.reply = f"准备把「{target.title}」从 {target.scheduled_date.isoformat()} 调整到 {new_date.isoformat()}。确认后才会修改。"
    else:
        run.intent = "chat"
        totals = summary["totals"]
        run.reply = (
            f"最近 7 天：完成任务 {totals['tasks_done']} 个，专注 {totals['focus_seconds'] // 60} 分钟，"
            f"完整番茄 {totals['full_pomodoros']} 个。今天还有 {len([t for t in tasks if t['status'] == 'todo'])} 个待办。\n\n"
            "我可以帮你把目标拆成计划草案，或调整某条任务的日期；这两类写操作都需要你确认。"
        )

    action_view = None
    if action_payload:
        expires_at = clock.now().replace(tzinfo=None) + timedelta(seconds=settings.agent_preview_ttl_seconds)
        preview_hash = _bound_preview_hash(
            actor.user_id,
            action_payload["action_type"],
            action_payload,
            action_payload.get("expected_version"),
            expires_at,
        )
        action = AgentAction(
            run_id=run.id,
            user_id=actor.user_id,
            action_type=action_payload["action_type"],
            payload_json=json.dumps(action_payload, ensure_ascii=False),
            summary=run.reply,
            preview_hash=preview_hash,
            expected_version=action_payload.get("expected_version"),
            status="pending",
            expires_at=expires_at,
            mutation_key=f"run:{run.id}",
        )
        db.add(action)
        db.flush()
        action_view = _action_view(action)

    run.tools_json = json.dumps(tool_used, ensure_ascii=False)
    run.status = "completed"
    run.finished_at = clock.now().replace(tzinfo=None)
    db.flush()

    result = {
        "run": {
            "id": run.id,
            "intent": run.intent,
            "status": run.status,
            "reply": run.reply,
            "tools": tool_used,
            "rounds": run.rounds,
            "created_at": iso(run.created_at),
        },
        "action": action_view,
    }
    finish(db, key, actor.user_id, "agent.run", payload_key, result)
    db.flush()
    return result


def _visible_conversation(actor: Actor, db: Session, conversation_id: int) -> Conversation | None:
    if not 0 < conversation_id < 2**63:
        return None
    return db.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == actor.user_id,
            Conversation.deleted_at.is_(None),
        ).execution_options(populate_existing=True)
    )


def _check_project(actor, db, conversation, project_id):
    if project_id is not None and project_id != conversation.project_id:
        raise not_found()
    if conversation.project_id is not None:
        owned_project(db, actor, conversation.project_id)


def _ensure_action_context(actor: Actor, db: Session, action: AgentAction, *, project_id=None, replaying=False) -> None:
    """Check the legacy mode of any visible source before executing or replaying an action."""
    run = db.get(AgentRun, action.run_id, populate_existing=True) if action.run_id else None
    if run is not None and run.user_id != actor.user_id:
        raise not_found()
    if action.run_id is None or run is not None and run.conversation_id is None:
        if project_id is not None:
            raise not_found()
        return
    conversation = _visible_conversation(actor, db, run.conversation_id) if run is not None else None
    if conversation is not None:
        _check_project(actor, db, conversation, project_id)
        require_legacy_context(conversation)
    elif replaying:
        raise not_found()
    else:
        raise conflict("来源会话已清理，该操作已失效", "ACTION_CONTEXT_UNAVAILABLE")


def _action_view(action: AgentAction) -> dict:
    preview = json.loads(action.payload_json or "{}")
    return {
        "id": action.id,
        "run_id": action.run_id,
        "action_type": action.action_type,
        "status": action.status,
        "summary": action.summary,
        "preview_hash": action.preview_hash,
        "expected_version": action.expected_version,
        "expires_at": iso(action.expires_at),
        "preview": preview,
        "result": json.loads(action.result_json or "{}"),
        "created_at": iso(action.created_at),
    }


def confirm_action(actor: Actor, db: Session, action_id: int, preview_hash: str, key: str | None, *, project_id: int | None = None) -> dict:
    """原子确认（B03-03 冻结 §2.3–§2.6）。

    单一外层事务：本函数只 flush，不 commit/rollback；失败一律 raise，由 HTTP
    路由 ``except: db.rollback(); raise`` 收口。claim 先于一切状态/业务/审计写入；
    成功路径在同一事务内完成业务、action 条件迁移、审计与 finish。
    """
    payload_key = {"action_id": action_id, "preview_hash": preview_hash}
    target = f"agent_action:{action_id}"
    claimed = claim(
        db, key, actor.user_id, "agent.confirm", payload_key,
        target=target, expires_at=None,
    )
    from app.core.db_locks import acquire_user_write_lock_in_tx
    acquire_user_write_lock_in_tx(db, actor.user_id)
    if claimed.kind == "replay":
        # claim read before the user lock may have observed pre-purge MVCC data.
        # Refresh even a resident identity-map row, then apply the frozen
        # fingerprint/status/expiry/result rules to the locked current record.
        from app.core.idempotency import _fingerprint, _judge_existing
        record = db.get(MutationRecord, (actor.user_id, "agent.confirm", key), populate_existing=True)
        if record is None:
            raise conflict("幂等键已失效，请重新发起", "MUTATION_KEY_INVALID")
        current = _judge_existing(record, _fingerprint(payload_key, target))
        if not isinstance(current.result, dict) or current.result.get("scrubbed"):
            raise conflict("幂等结果已清理，请重新发起", "MUTATION_KEY_INVALID")
        action = db.get(AgentAction, action_id, populate_existing=True)
        if action is None or action.user_id != actor.user_id:
            raise not_found()
        saved = current.result.get("action", {})
        if saved.get("id") != action.id or saved.get("run_id") != action.run_id:
            raise not_found()
        _ensure_action_context(actor, db, action, project_id=project_id, replaying=True)
        return current.result

    action = db.get(AgentAction, action_id, populate_existing=True)
    if action is None or action.user_id != actor.user_id:
        raise not_found("操作不存在或已不可访问")
    _ensure_action_context(actor, db, action, project_id=project_id)
    if action.status == "cancelled":
        if json.loads(action.payload_json or "{}").get("scrubbed"):
            raise conflict("Wiki 或来源已清理，请重新生成预览", "SOURCE_BINDING_CHANGED")
        raise conflict("该操作已取消", "ACTION_CANCELLED")
    if action.status == "succeeded":
        result = {"action": _action_view(action), "replayed": True}
        finish(db, key, actor.user_id, "agent.confirm", payload_key, result, target=target)
        db.flush()
        return result
    now = clock.now().replace(tzinfo=None)
    if action.expires_at <= now:
        # 仅在同一外层事务内置为 expired；由外层提交或随失败回滚，绝不自行 commit。
        action.status = "expired"
        db.flush()
        raise conflict("预览已过期，请重新生成", "ACTION_EXPIRED")
    if action.status != "pending":
        raise conflict("该操作当前不可确认", "ACTION_INVALID_STATE")
    if preview_hash != action.preview_hash:
        raise conflict("预览内容已变化，请重新核对", "PREVIEW_MISMATCH")
    if _stored_preview_hash(action) != action.preview_hash:
        # 草案落库后被篡改：重算绑定指纹与存储值不一致。
        raise conflict("预览内容已变化，请重新核对", "PREVIEW_MISMATCH")

    preview = json.loads(action.payload_json or "{}")
    if "source_binding" in preview:
        _validate_wiki_binding(actor, db, preview["source_binding"])
    if action.action_type == "task.reschedule":
        task = db.get(StudyTask, preview.get("task_id"))
        if task is None or task.owner_id != actor.user_id or task.deleted_at is not None:
            raise not_found("任务不存在或已不可访问")
        if action.expected_version is not None and task.version != action.expected_version:
            raise conflict("任务已被修改，预览失效，请重新生成", "VERSION_CONFLICT")

    # 条件认领 pending → executing：跨连接只有一个事务能成功；executing 只在未提交
    # 事务内可见，绝不跨事务暴露。
    started = db.execute(
        update(AgentAction)
        .where(
            AgentAction.id == action_id,
            AgentAction.user_id == actor.user_id,
            AgentAction.status == "pending",
            AgentAction.preview_hash == preview_hash,
        )
        .values(status="executing")
        .execution_options(synchronize_session=False)
    ).rowcount
    if started != 1:
        db.expire(action)
        fresh = db.get(AgentAction, action_id)
        if fresh is None or fresh.user_id != actor.user_id:
            raise not_found("操作不存在或已不可访问")
        if fresh.status == "succeeded":
            result = {"action": _action_view(fresh), "replayed": True}
            finish(db, key, actor.user_id, "agent.confirm", payload_key, result, target=target)
            db.flush()
            return result
        raise conflict("该操作当前不可确认", "ACTION_INVALID_STATE")

    if action.action_type == "plan.create":
        result = study.create_plan(actor, db, preview["plan"], key=None)
        result_view = {
            "plan_id": result["plan"]["id"],
            "task_count": len(result["tasks"]),
            "href": f"/plans/{result['plan']['id']}",
        }
    elif action.action_type == "task.reschedule":
        updated = study.update_task(
            actor,
            db,
            preview["task_id"],
            {"scheduled_date": preview["to_date"], "expected_version": action.expected_version},
            key=None,
        )
        result_view = {
            "task_id": updated["id"],
            "scheduled_date": updated["scheduled_date"],
            "href": f"/plans/{updated['plan_id'] or ''}",
        }
    else:
        raise invalid("未知的操作类型")

    confirmed_at = clock.now().replace(tzinfo=None)
    finalized = db.execute(
        update(AgentAction)
        .where(AgentAction.id == action_id, AgentAction.status == "executing")
        .values(
            status="succeeded",
            result_json=json.dumps(result_view, ensure_ascii=False),
            confirmed_at=confirmed_at,
        )
        .execution_options(synchronize_session=False)
    ).rowcount
    if finalized != 1:  # pragma: no cover - 同一事务内状态只由本函数迁移
        raise conflict("该操作当前不可确认", "ACTION_INVALID_STATE")

    db.expire(action)
    action = db.get(AgentAction, action_id)
    audit(db, actor.user_id, "agent.confirmed", "agent_action", action.id, json.dumps(result_view, ensure_ascii=False))
    result = {"action": _action_view(action), "replayed": False}
    finish(db, key, actor.user_id, "agent.confirm", payload_key, result, target=target)
    db.flush()
    return result


def _validate_wiki_binding(actor, db, binding):
    from app.wiki import service as wiki
    try:
        row = wiki.owned(db, actor.user_id, binding["wiki_id"])
        if (binding.get("kind") != "personal_wiki_page" or row.client_uuid != binding["wiki_client_uuid"]
                or row.version != binding["wiki_version"] or row.status == "stale"
                or row.status != binding["wiki_status"] or row.source_snapshot_hash != binding["source_snapshot_hash"]
                or wiki.bound_sources(db, row) != binding["sources"]):
            raise ValueError()
        wiki.validate_sources(db, actor.user_id, binding["sources"])
    except (wiki.AppError, KeyError, ValueError, TypeError):
        raise conflict("Wiki 或来源已变化，请重新生成计划预览", "SOURCE_BINDING_CHANGED") from None


def draft_wiki_review_plan(actor, db, wiki_id, payload, key=None):
    from app.wiki import service as wiki
    today = clock.local_date()
    try:
        deadline = date.fromisoformat(payload["exam_date"])
    except (ValueError, TypeError, KeyError):
        raise invalid("考试日期格式应为 YYYY-MM-DD") from None
    minutes = payload["daily_minutes"]
    if not today < deadline <= today + timedelta(days=180) or type(minutes) is not int or not 10 <= minutes <= 480:
        raise invalid("考试日期须在未来 180 天内，每日时间须在 10–480 分钟内")
    payload_key = {"wiki_id": wiki_id, **payload}
    target = f"personal_wiki:{wiki_id}"
    claimed = claim(db, key, actor.user_id, "agent.run", payload_key, target=target)
    if claimed.kind == "replay":
        return claimed.result
    row = wiki.owned(db, actor.user_id, wiki_id)
    if row.status == "stale":
        raise conflict("请先更新 Wiki 来源", "SOURCE_BINDING_CHANGED")
    sources = wiki.bound_sources(db, row)
    wiki.validate_sources(db, actor.user_id, sources)
    binding = dict(kind="personal_wiki_page", wiki_id=row.id, wiki_client_uuid=row.client_uuid,
                   wiki_version=row.version, wiki_status=row.status, source_snapshot_hash=row.source_snapshot_hash,
                   sources=sources)
    headings = [m.group(1).strip() for m in re.finditer(r"^#{1,6}\s+(.+)$", row.body_md, re.M)] or [row.title]
    per_day = max(1, min(3, minutes // 25))
    tasks = []
    for offset in range((deadline - today).days + 1):
        for slot in range(per_day):
            if len(tasks) >= 60:
                break
            tasks.append(dict(title=headings[len(tasks) % len(headings)][:160],
                              scheduled_date=(today + timedelta(days=offset)).isoformat(),
                              estimated_minutes=max(5, min(480, minutes // per_day)), priority="normal"))
        if len(tasks) >= 60:
            break
    preview = dict(action_type="plan.create", source_binding=binding,
                   plan=dict(title=(payload.get("title") or row.title + "复习计划")[:120], goal="Wiki 复习计划",
                             start_date=today.isoformat(), end_date=deadline.isoformat(), daily_minutes=minutes, tasks=tasks),
                   task_count=len(tasks), affected_dates=sorted({t["scheduled_date"] for t in tasks}),
                   covered_start=tasks[0]["scheduled_date"], covered_end=tasks[-1]["scheduled_date"],
                   truncated=((deadline - today).days + 1) * per_day > 60,
                   notice="确认后计划归入学习数据域；清理个人资料不删除已确认计划及其派生标题，需同时清理学习数据。")
    run = AgentRun(user_id=actor.user_id, intent="plan", message=json.dumps({"wiki_id": row.id, "instruction": "review_plan"}),
                   reply=f"生成 {len(tasks)} 条复习任务", tools_json='["plan.draft"]', rounds=1, status="completed",
                   finished_at=clock.now().replace(tzinfo=None))
    db.add(run)
    db.flush()
    expires = clock.now().replace(tzinfo=None) + timedelta(seconds=settings.agent_preview_ttl_seconds)
    action = AgentAction(user_id=actor.user_id, run_id=run.id, action_type="plan.create",
                         payload_json=json.dumps(preview, ensure_ascii=False), summary=run.reply,
                         preview_hash=_bound_preview_hash(actor.user_id, "plan.create", preview, None, expires),
                         status="pending", expires_at=expires, mutation_key=f"wiki:{run.id}")
    db.add(action)
    db.flush()
    result = {"run": {"id": run.id, "intent": run.intent, "status": run.status, "reply": run.reply,
                      "tools": ["plan.draft"], "rounds": 1, "created_at": iso(run.created_at)}, "action": _action_view(action)}
    finish(db, key, actor.user_id, "agent.run", payload_key, result, target=target)
    if key:
        record = db.get(MutationRecord, (actor.user_id, "agent.run", key))
        record.resource_refs_json = json.dumps([target, f"agent_action:{action.id}"])
    db.flush()
    return result


def scrub_wiki_agent_records(db, user_id, *, document_ids=None, wiki_ids=None,
                            all_personal_wiki=False, reason="source_deleted"):
    """Erase derivations in ALL action states and both mutation replay caches."""
    from app.db.models import PersonalWikiPage
    document_ids, wiki_ids = set(document_ids or ()), set(wiki_ids or ())
    action_ids, run_ids = set(), set()
    marker = json.dumps({"scrubbed": True, "reason": reason})
    if all_personal_wiki:
        wiki_ids.update(db.scalars(select(PersonalWikiPage.id).where(PersonalWikiPage.owner_id == user_id)))
    actions = list(db.scalars(select(AgentAction).where(AgentAction.user_id == user_id)))
    for action in actions:
        payload = json.loads(action.payload_json or "{}")
        if all_personal_wiki and payload.get("scrubbed") and (action.mutation_key or "").startswith("wiki:"):
            action_ids.add(action.id)
        binding = payload.get("source_binding", {})
        if not binding or binding.get("kind") != "personal_wiki_page":
            continue
        hit = (all_personal_wiki or binding.get("wiki_id") in wiki_ids
               or any(s.get("document_id") in document_ids for s in binding.get("sources", [])))
        if not hit:
            continue
        wiki_ids.add(binding["wiki_id"])
        action_ids.add(action.id)
    records = list(db.scalars(select(MutationRecord).where(MutationRecord.user_id == user_id,
                                                         MutationRecord.action.in_(("agent.run", "agent.confirm")))))
    # A prior deletion has already erased source_binding. Follow the minimal
    # resource refs on preview records to find later confirmation replay rows.
    wiki_refs = {f"personal_wiki:{i}" for i in wiki_ids}
    for record in records:
        refs = set(json.loads(record.resource_refs_json or "[]"))
        if refs & wiki_refs:
            action_ids.update(action.id for action in actions if f"agent_action:{action.id}" in refs)
    for action in actions:
        if action.id not in action_ids:
            continue
        if action.run_id:
            run_ids.add(action.run_id)
        action.payload_json, action.summary = marker, ""
        if action.status == "pending":
            action.status = "cancelled"
    for run_id in run_ids:
        run = db.get(AgentRun, run_id)
        if run is not None and run.user_id == user_id:
            run.message = run.reply = ""
    wanted_refs = {f"personal_wiki:{i}" for i in wiki_ids} | {f"agent_action:{i}" for i in action_ids}
    for record in records:
        refs = set(json.loads(record.resource_refs_json or "[]"))
        if refs & wanted_refs:
            record.result_json, record.status = marker, "invalidated"
    db.flush()


def cancel_action(actor: Actor, db: Session, action_id: int, *, project_id: int | None = None) -> dict:
    from app.core.db_locks import acquire_user_write_lock_in_tx
    acquire_user_write_lock_in_tx(db, actor.user_id)
    action = db.get(AgentAction, action_id, populate_existing=True)
    if action is None or action.user_id != actor.user_id:
        raise not_found()
    if project_id is not None:
        _ensure_action_context(actor, db, action, project_id=project_id, replaying=True)
    db.execute(update(AgentAction).where(AgentAction.id == action_id, AgentAction.user_id == actor.user_id,
        AgentAction.status == 'pending').values(status='cancelled').execution_options(synchronize_session=False))
    action = db.get(AgentAction, action_id, populate_existing=True)
    if action is None or action.user_id != actor.user_id:
        raise not_found("操作不存在或已不可访问")
    return {"action": _action_view(action)}


def list_actions(actor: Actor, db: Session, limit: int = 10, *, project_id: int | None = None) -> list[dict]:
    stmt = select(AgentAction).where(AgentAction.user_id == actor.user_id)
    if project_id is not None:
        owned_project(db, actor, project_id)
        stmt = stmt.join(AgentRun, AgentRun.id == AgentAction.run_id).join(
            Conversation, Conversation.id == AgentRun.conversation_id
        ).where(AgentRun.user_id == actor.user_id, Conversation.user_id == actor.user_id,
                Conversation.project_id == project_id, Conversation.deleted_at.is_(None),
                Conversation.context_mode == "legacy")
    actions = db.scalars(
        stmt
        .order_by(AgentAction.created_at.desc())
        .limit(limit)
    ).all()
    return [_action_view(a) for a in actions]
