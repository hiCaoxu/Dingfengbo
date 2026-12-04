"""今日聚焦：把「今天该做什么」所需的数据一次取齐。

首页从「数据仪表盘」升级为「行动页」的数据源：今日待办/完成率、日记提醒、
健康摘要、消费与预算、习惯待打卡、写作连续天数、节日与随机回顾。
"""

from __future__ import annotations

import hashlib
import logging
import threading
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select

from ..db.models import (
    Diary,
    Exercise,
    Note,
    Sleep,
    Todo,
    Transaction,
    Weight,
)
from ..config import load_settings, save_settings
from ..db.session import session_scope
from . import budget as budget_service
from .dates import local_date_from_utc, lunar_text
from .habits import overview as habits_overview
from .habits import pending_today
from .holidays import holiday_name
from .money import to_float

logger = logging.getLogger(__name__)

# 聚焦页和数据概览会各查一次，刷新也走后台线程。不锁的话同一天可能各抽一篇再互相覆盖。
_REVIEW_LOCK = threading.Lock()

def _writing_streak(session, today: date) -> int:
    """连续写作天数：只取「有正文」的日期列，不把整篇日记搬进内存。

    旧实现 ``select(Diary)`` 全表加载后建集合，日记越写越多时每天打开首页都要把
    全部正文读一遍。
    """
    rows = session.scalars(
        select(Diary.date).where(Diary.is_deleted.is_(False), Diary.content != "")
    )
    days = set(rows.all())
    cursor = today if today in days else today - timedelta(days=1)
    count = 0
    while cursor in days:
        count += 1
        cursor -= timedelta(days=1)
    return count


def today_focus(today: date | None = None) -> dict[str, Any]:
    today = today or date.today()
    with session_scope() as session:
        todos = list(
            session.scalars(
                select(Todo).where(
                    Todo.is_deleted.is_(False),
                    Todo.completed.is_(False),
                    Todo.is_template.is_(False),
                    Todo.due_date <= today,
                ).order_by(Todo.pinned.desc(), Todo.due_date, Todo.due_time, Todo.priority)
            )
        )
        all_todos = list(
            session.scalars(
                select(Todo).where(Todo.is_deleted.is_(False), Todo.is_template.is_(False))
            )
        )
        completed_today = [
            item
            for item in all_todos
            if item.completed
            and item.completed_at
            and local_date_from_utc(item.completed_at) == today
        ]
        diary = session.scalar(
            select(Diary).where(Diary.is_deleted.is_(False), Diary.date == today)
        )
        exercise_minutes = session.scalar(
            select(func.coalesce(func.sum(Exercise.minutes), 0)).where(
                Exercise.is_deleted.is_(False), Exercise.date == today
            )
        )
        sleep = session.scalar(
            select(Sleep)
            .where(Sleep.is_deleted.is_(False), Sleep.date <= today)
            .order_by(Sleep.date.desc())
        )
        weight = session.scalar(
            select(Weight)
            .where(Weight.is_deleted.is_(False), Weight.date <= today)
            .order_by(Weight.date.desc())
        )
        spent_today = session.scalar(
            select(func.coalesce(func.sum(Transaction.amount), 0)).where(
                Transaction.is_deleted.is_(False),
                Transaction.kind == "expense",
                Transaction.date == today,
            )
        )
        streak = _writing_streak(session, today)
        pomodoro = sum(
            int(item.pomodoro_count or 0)
            for item in completed_today
            if item.pomodoro_count
        )
        overdue = [item for item in todos if item.due_date and item.due_date < today]

    budget_data = budget_service.overview(today)
    habits = habits_overview(today)
    total_today = len(todos) + len(completed_today)
    return {
        "today": today,
        "weekday_festival": holiday_name(today) or lunar_text(today).split(" ")[0],
        "todos": todos[:8],
        "overdue_count": len(overdue),
        "pending_count": len(todos),
        "completed_today": len(completed_today),
        "completion_rate": round(len(completed_today) / total_today * 100) if total_today else 0,
        "diary": diary,
        "diary_written": bool(diary and (diary.content or "").strip()),
        "writing_streak": streak,
        "exercise_minutes": int(exercise_minutes or 0),
        "sleep_hours": float(sleep.hours or 0) if sleep else 0.0,
        "sleep_quality": int(sleep.quality or 0) if sleep else 0,
        "weight": float(weight.kg) if weight else None,
        "spent_today": to_float(spent_today),
        "budget": budget_data,
        "budget_alerts": budget_service.alerts(today),
        "habits": habits,
        "habits_pending": pending_today(today),
        "pomodoro": pomodoro,
        "note": daily_review_note(today),
    }


def _review_note_id(note_ids: list[str], today: date) -> str:
    """同一天、同一批笔记，序号固定。用日期哈希，不用会随进程变的 hash()。"""
    digest = hashlib.sha256(today.isoformat().encode()).hexdigest()
    return note_ids[int(digest, 16) % len(note_ids)]


def daily_review_note(today: date | None = None) -> Note | None:
    """今天的回顾笔记。聚焦页和数据概览共用，当天刷新、重启都不换。

    记在设置里，而不是每次 ``ORDER BY RANDOM()``。笔记被删掉才在当天另选一篇，
    之后仍固定到明天。当天新写的笔记不把已经选中的那篇换掉。
    """
    today = today or date.today()
    day = today.isoformat()
    with _REVIEW_LOCK:
        settings = load_settings()
        saved_day = str(settings.get("daily_review_date") or "")
        saved_id = str(settings.get("daily_review_note_id") or "")
        with session_scope() as session:
            if saved_day == day and saved_id:
                current = session.get(Note, saved_id)
                if current is not None and not current.is_deleted:
                    return current
            note_ids = list(
                session.scalars(
                    select(Note.id)
                    .where(Note.is_deleted.is_(False))
                    .order_by(Note.id)
                )
            )
            if not note_ids:
                return None
            note = session.get(Note, _review_note_id(note_ids, today))
        if note is None:
            return None
        if saved_day != day or saved_id != note.id:
            settings["daily_review_date"] = day
            settings["daily_review_note_id"] = note.id
            save_settings(settings)
        return note


def brief_text(data: dict[str, Any]) -> str:
    """把聚焦数据压成一段纯文本，供 AI「今日建议」使用（不含正文）。"""
    lines = [
        f"日期：{data['today'].isoformat()}",
        f"今日未完成任务 {data['pending_count']} 项（已逾期 {data['overdue_count']} 项），"
        f"今天已完成 {data['completed_today']} 项，完成率 {data['completion_rate']}%。",
    ]
    titles = "、".join(item.title for item in data["todos"][:8])
    if titles:
        lines.append(f"今日任务：{titles}")
    lines.append(
        f"日记：{'已写' if data['diary_written'] else '未写'}，连续写作 {data['writing_streak']} 天。"
    )
    lines.append(
        f"健康：运动 {data['exercise_minutes']} 分钟，"
        f"睡眠 {data['sleep_hours']} 小时（质量 {data['sleep_quality']}/5）。"
    )
    lines.append(f"今日支出 ¥{data['spent_today']:.2f}。")
    if data["budget"]["total_budget"]:
        lines.append(
            f"本月预算 ¥{data['budget']['total_budget']:.2f}，已用 {data['budget']['percent']}%。"
        )
    if data["habits_pending"]:
        lines.append("待打卡习惯：" + "、".join(data["habits_pending"][:6]))
    if data["budget_alerts"]:
        lines.append("提醒：" + "；".join(data["budget_alerts"]))
    return "\n".join(lines)
