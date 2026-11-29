"""当天要看的任务和习惯，供桌面便签使用。"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select

from ..db.models import Todo
from ..db.session import session_scope
from .habits import overview as habits_overview


def today_board(day: date | None = None) -> dict[str, Any]:
    """当天到期的任务（含已完成）和当天要打卡的习惯。未完成的排在前面。"""
    day = day or date.today()
    with session_scope() as session:
        todos = list(
            session.scalars(
                select(Todo)
                .where(
                    Todo.is_deleted.is_(False),
                    Todo.due_date == day,
                )
                .order_by(Todo.completed, Todo.due_time, Todo.id)
            )
        )
    tasks = [
        {
            "id": item.id,
            "title": item.title or "未命名任务",
            "done": bool(item.completed),
            "due_time": item.due_time or "",
        }
        for item in todos
    ]
    habits = [
        {
            "id": item["id"],
            "name": item.get("name") or "未命名习惯",
            "done": bool(item.get("done_today")),
        }
        for item in habits_overview(day)
        if item.get("due_today")
    ]
    habits.sort(key=lambda item: (item["done"], item["name"]))
    return {"date": day, "tasks": tasks, "habits": habits}
