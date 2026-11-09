"""受控 Agent：白名单工具、结构化草案、确认后事务写入。

Mock 模式不调用外部模型：规则解析目标与可用时间，产出结构化草案。
无论哪种模式，写操作都只能经由确认事务调用业务服务。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.service import Actor, audit
from app.core.clock import clock, iso
from app.core.config import settings
from app.core.errors import conflict, invalid, not_found
from app.core.idempotency import remember, replay
from app.db.models import AgentAction, AgentRun, StudyTask
from app.study import service as study
from app.study.summary import study_summary

ALLOWED_TOOLS = {"study.summary", "study.tasks", "plan.draft", "task.reschedule"}
READ_ONLY_TOOLS = {"study.summary", "study.tasks"}


def _hash(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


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


def run_agent(actor: Actor, db: Session, message: str, conversation_id: int | None, key: str | None) -> dict:
    payload_key = {"message": message, "conversation_id": conversation_id}
    cached = replay(db, key, actor.user_id, "agent.run", payload_key)
    if cached:
        return cached

    text = (message or "").strip()
    if not text:
        raise invalid("请输入你的学习需求")

    today = clock.local_date()
    summary = study_summary(actor, db, today - timedelta(days=6), today)
    tasks = study.list_tasks(actor, db, local_date=today)

    run = AgentRun(user_id=actor.user_id, conversation_id=conversation_id, message=text, rounds=1)
    db.add(run)
    db.flush()

    action_payload: dict | None = None
    tool_used: list[str] = ["study.summary", "study.tasks"]

    if re.search(r"计划|安排|规划|复习|备考|冲刺", text):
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
    elif re.search(r"改期|推迟|调整|挪到|延后", text):
        target = db.scalar(
            select(StudyTask)
            .where(StudyTask.owner_id == actor.user_id, StudyTask.status == "todo")
            .order_by(StudyTask.scheduled_date)
        )
        if target is None:
            raise invalid("当前没有可以调整的待办任务")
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
        preview_hash = _hash(action_payload)
        action = AgentAction(
            run_id=run.id,
            user_id=actor.user_id,
            action_type=action_payload["action_type"],
            payload_json=json.dumps(action_payload, ensure_ascii=False),
            summary=run.reply,
            preview_hash=preview_hash,
            expected_version=action_payload.get("expected_version"),
            status="pending",
            expires_at=clock.now().replace(tzinfo=None) + timedelta(seconds=settings.agent_preview_ttl_seconds),
            mutation_key=f"run:{run.id}",
        )
        db.add(action)
        db.flush()
        action_view = _action_view(action)

    run.tools_json = json.dumps(tool_used, ensure_ascii=False)
    run.status = "completed"
    run.finished_at = clock.now().replace(tzinfo=None)
    db.commit()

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
    remember(db, key, actor.user_id, "agent.run", payload_key, result)
    db.commit()
    return result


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


def confirm_action(actor: Actor, db: Session, action_id: int, preview_hash: str, key: str | None) -> dict:
    payload_key = {"action_id": action_id, "preview_hash": preview_hash}
    cached = replay(db, key, actor.user_id, "agent.confirm", payload_key)
    if cached:
        return cached

    action = db.get(AgentAction, action_id)
    if action is None or action.user_id != actor.user_id:
        raise not_found("操作不存在或已不可访问")

    if action.status == "succeeded":
        return {"action": _action_view(action), "replayed": True}
    if action.status == "cancelled":
        raise conflict("该操作已取消", "ACTION_CANCELLED")
    if action.expires_at <= clock.now().replace(tzinfo=None):
        action.status = "expired"
        db.commit()
        raise conflict("预览已过期，请重新生成", "ACTION_EXPIRED")
    if action.status != "pending":
        raise conflict("该操作当前不可确认", "ACTION_INVALID_STATE")
    if preview_hash != action.preview_hash:
        raise conflict("预览内容已变化，请重新核对", "PREVIEW_MISMATCH")

    preview = json.loads(action.payload_json or "{}")
    action.status = "executing"
    db.flush()
    try:
        if action.action_type == "plan.create":
            result = study.create_plan(actor, db, preview["plan"], f"agent-action-{action.id}")
            result_view = {
                "plan_id": result["plan"]["id"],
                "task_count": len(result["tasks"]),
                "href": f"/plans/{result['plan']['id']}",
            }
        elif action.action_type == "task.reschedule":
            task = db.get(StudyTask, preview["task_id"])
            if task is None or task.owner_id != actor.user_id:
                raise not_found("任务不存在")
            if preview.get("expected_version") is not None and task.version != preview["expected_version"]:
                db.rollback()
                action = db.get(AgentAction, action_id)
                action.status = "pending"
                db.commit()
                raise conflict("任务已被修改，预览失效，请重新生成", "VERSION_CONFLICT")
            updated = study.update_task(
                actor, db, task.id, {"scheduled_date": preview["to_date"], "expected_version": task.version}
            )
            result_view = {"task_id": updated["id"], "scheduled_date": updated["scheduled_date"], "href": f"/plans/{updated['plan_id'] or ''}"}
        else:
            raise invalid("未知的操作类型")
    except Exception:
        db.rollback()
        fresh = db.get(AgentAction, action_id)
        if fresh is not None and fresh.status == "executing":
            fresh.status = "failed"
            db.commit()
        raise

    action = db.get(AgentAction, action_id)
    action.status = "succeeded"
    action.result_json = json.dumps(result_view, ensure_ascii=False)
    action.confirmed_at = clock.now().replace(tzinfo=None)
    audit(db, actor.user_id, "agent.confirmed", "agent_action", action.id, json.dumps(result_view, ensure_ascii=False))
    db.commit()

    result = {"action": _action_view(action), "replayed": False}
    remember(db, key, actor.user_id, "agent.confirm", payload_key, result)
    db.commit()
    return result


def cancel_action(actor: Actor, db: Session, action_id: int) -> dict:
    action = db.get(AgentAction, action_id)
    if action is None or action.user_id != actor.user_id:
        raise not_found("操作不存在或已不可访问")
    if action.status == "pending":
        action.status = "cancelled"
        db.commit()
    return {"action": _action_view(action)}


def list_actions(actor: Actor, db: Session, limit: int = 10) -> list[dict]:
    actions = db.scalars(
        select(AgentAction)
        .where(AgentAction.user_id == actor.user_id)
        .order_by(AgentAction.created_at.desc())
        .limit(limit)
    ).all()
    return [_action_view(a) for a in actions]
