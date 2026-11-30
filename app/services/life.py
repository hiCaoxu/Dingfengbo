"""人生大事：长期目标与里程碑清单。

和任务的区别：不参与每天的待办流转，没有到期催办，只记录「这辈子要做成的事」。
只支持新增、编辑、删除，不做完成状态流转；列表按事件日期倒序，没填日期的沉底。
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from sqlalchemy import func, select

from ..db.models import LifeEvent
from ..db.repo import create, soft_delete, update
from ..db.session import session_scope
from .dates import parse_entry_date
from .sync import mark_pending_write

logger = logging.getLogger(__name__)

MAX_TITLE = 15  # 一行放下，不缩成两行
# 与日记「历史上的今天」同一窗口：选中年往前 5 年，不含选中年当年。
HISTORY_YEARS = 5


def _row(event: LifeEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "title": event.title,
        "note": event.note,
        "target_date": event.target_date,
    }


def parse_target_date(text: str) -> date | None:
    """把手工录入的日期文本解析成日期。

    空文本返回 ``None``（表示不填日期）。接受 ``2026-11-21``、``26/11/21``、
    ``11-21``、``20261121`` 这类写法；格式或日期本身不合法时抛 ``ValueError``，
    异常消息可以直接展示给用户。
    """
    text = (text or "").strip()
    if not text:
        return None
    return parse_entry_date(text)


def list_events() -> list[dict[str, Any]]:
    """按事件日期倒序（新的在上），没填日期的排在最后。"""
    with session_scope() as session:
        events = session.scalars(
            select(LifeEvent)
            .where(LifeEvent.is_deleted.is_(False))
            .order_by(
                LifeEvent.target_date.is_(None),
                LifeEvent.target_date.desc(),
                LifeEvent.created_at.desc(),
            )
        ).all()
        return [_row(event) for event in events]


def on_this_day(selected: date) -> list[dict[str, Any]]:
    """「历史上的今天」：往年同一月日、已填日期的人生大事。

    规则对齐日记月历：窗口是 ``selected.year - 5`` 至 ``selected.year``（不含当年），
    按月日匹配，按事件日期倒序。没填日期的不进入历史。
    """
    history_start = date(selected.year - HISTORY_YEARS, 1, 1)
    history_end = date(selected.year, 1, 1)
    mm_dd = selected.strftime("%m-%d")
    with session_scope() as session:
        events = session.scalars(
            select(LifeEvent)
            .where(
                LifeEvent.is_deleted.is_(False),
                LifeEvent.target_date.is_not(None),
                LifeEvent.target_date >= history_start,
                LifeEvent.target_date < history_end,
                func.strftime("%m-%d", LifeEvent.target_date) == mm_dd,
            )
            .order_by(LifeEvent.target_date.desc())
        ).all()
        return [_row(event) for event in events]


def add_event(
    title: str,
    target_date: date | None = None,
    note: str = "",
) -> str | None:
    """新增一件人生大事，返回 id；标题为空则忽略。"""
    title = title.strip()[:MAX_TITLE]
    if not title:
        return None
    with session_scope() as session:
        event = create(session, LifeEvent, title=title, target_date=target_date, note=note)
        event_id = event.id
    # 写操作后立刻触发同步：漏掉这一步只能等 5 分钟的周期同步兜底。
    mark_pending_write()
    return event_id


def update_event(event_id: str, title: str, target_date: date | None) -> bool:
    """编辑标题和日期；标题为空或记录不存在返回 False。"""
    title = title.strip()[:MAX_TITLE]
    if not title:
        return False
    with session_scope() as session:
        event = session.get(LifeEvent, event_id)
        if event is None or event.is_deleted:
            return False
        update(session, event, title=title, target_date=target_date)
    mark_pending_write()
    return True


def delete_event(event_id: str) -> bool:
    with session_scope() as session:
        event = session.get(LifeEvent, event_id)
        if event is None or event.is_deleted:
            return False
        soft_delete(session, event)
    mark_pending_write()
    return True
