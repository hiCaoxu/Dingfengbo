"""习惯：打卡、连续天数、周目标进度与日历热力图。"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import date, timedelta
from typing import Any, Iterable

from sqlalchemy import func, select

from ..db.models import Habit, HabitLog
from ..db.repo import create, soft_delete, update
from ..db.session import session_scope

logger = logging.getLogger(__name__)

LOOKBACK_DAYS = 400
WEEKDAY_SHORT = ["一", "二", "三", "四", "五", "六", "日"]


def parse_weekdays(raw: str | None) -> list[int]:
    """解析固定星期。非法项丢掉，去重后按周一到周日排序。"""
    if not raw or not str(raw).strip():
        return []
    try:
        data = json.loads(raw)
    except (ValueError, TypeError) as exc:
        logger.debug("parse_weekdays：忽略 %s", type(exc).__name__)
        return []
    if not isinstance(data, list):
        return []
    days: list[int] = []
    for item in data:
        try:
            day = int(item)
        except (TypeError, ValueError) as exc:
            logger.debug("parse_weekdays：忽略非法星期 %s", type(exc).__name__)
            continue
        if 0 <= day <= 6 and day not in days:
            days.append(day)
    return sorted(days)


def normalize_weekdays(target_per_week: int, raw: str | Iterable[int] | None) -> str:
    """落库前的固定星期。

    每周 7 次（或更多）等于每天都打，固定星期没有意义，一律清空。
    选中的天数超过周目标时只保留靠前的几天，避免「目标 3 次、却排了 5 天」。
    """
    if isinstance(raw, str) or raw is None:
        days = parse_weekdays(raw)
    else:
        days = parse_weekdays(json.dumps(list(raw)))
    target = int(target_per_week or 7)
    if target >= 7 or not days:
        return ""
    return json.dumps(days[:target])


def weekday_text(days: Iterable[int]) -> str:
    ordered = [day for day in days if 0 <= int(day) <= 6]
    if not ordered:
        return ""
    return "、".join(f"周{WEEKDAY_SHORT[int(day)]}" for day in ordered)


def weekday_marks(days: Iterable[int]) -> str:
    """窄栏用的紧凑写法，例如「一三五」。"""
    return "".join(WEEKDAY_SHORT[int(day)] for day in days if 0 <= int(day) <= 6)


def due_on(days: Iterable[int], day: date) -> bool:
    """没指定固定星期时，每天都算该打卡。"""
    scheduled = [int(item) for item in days]
    return not scheduled or day.weekday() in scheduled


def streak(days: Iterable[date], today: date | None = None) -> int:
    """连续天数：从今天（或昨天）往前数连续打卡。"""
    today = today or date.today()
    done = set(days)
    cursor = today if today in done else today - timedelta(days=1)
    count = 0
    while cursor in done:
        count += 1
        cursor -= timedelta(days=1)
    return count


def longest_streak(days: Iterable[date]) -> int:
    ordered = sorted(set(days))
    best = current = 0
    previous: date | None = None
    for day in ordered:
        current = current + 1 if previous and (day - previous).days == 1 else 1
        best = max(best, current)
        previous = day
    return best


def week_bounds(today: date | None = None) -> tuple[date, date]:
    today = today or date.today()
    start = today - timedelta(days=today.weekday())
    return start, start + timedelta(days=6)


def week_count(days: Iterable[date], today: date | None = None) -> int:
    start, end = week_bounds(today)
    return sum(1 for day in set(days) if start <= day <= end)


def overview(today: date | None = None, *, archived: bool = False) -> list[dict[str, Any]]:
    """习惯的当日/周进度、连续天数和累计打卡天数。

    ``archived=False`` 只返回还在用的习惯；归档的另查一次，避免混进今日待打卡。
    连续天数仍看近一年，累计天数按全部打卡记录计，不受这个窗口限制。
    """
    today = today or date.today()
    edge = today - timedelta(days=LOOKBACK_DAYS)
    with session_scope() as session:
        habits = list(
            session.scalars(
                select(Habit)
                .where(Habit.is_deleted.is_(False), Habit.archived.is_(archived))
                .order_by(Habit.created_at)
            )
        )
        logs = list(
            session.scalars(
                select(HabitLog).where(
                    HabitLog.is_deleted.is_(False),
                    HabitLog.done.is_(True),
                    HabitLog.date >= edge,
                )
            )
        )
        totals = {
            habit_id: int(count)
            for habit_id, count in session.execute(
                select(HabitLog.habit_id, func.count())
                .where(HabitLog.is_deleted.is_(False), HabitLog.done.is_(True))
                .group_by(HabitLog.habit_id)
            ).all()
        }
    by_habit: dict[str, set[date]] = defaultdict(set)
    for log in logs:
        by_habit[log.habit_id].add(log.date)
    result = []
    for habit in habits:
        days = by_habit.get(habit.id, set())
        done_today = today in days
        weekly = week_count(days, today)
        target = int(habit.target_per_week or 7)
        scheduled = parse_weekdays(normalize_weekdays(target, habit.weekdays))
        result.append(
            {
                "habit": habit,
                "id": habit.id,
                "name": habit.name,
                "target_per_week": target,
                "target_minutes": int(habit.target_minutes or 0),
                "note": habit.note or "",
                "weekdays": scheduled,
                "weekdays_text": weekday_text(scheduled),
                "weekdays_short": weekday_marks(scheduled),
                "due_today": due_on(scheduled, today),
                "done_today": done_today,
                "streak": streak(days, today),
                "total": int(totals.get(habit.id, 0)),
                "longest": longest_streak(days),
                "week_done": weekly,
                "week_percent": round(weekly / max(1, target) * 100),
                "days": days,
            }
        )
    return result


def check_in(habit_id: str, day: date | None = None, done: bool = True) -> str:
    """打卡/取消打卡（按 habit+date 幂等），返回记录 ID。

    日期可以是今天或过去，用来补打卡。未来的日期不记。
    """
    from ..services.sync import mark_pending_write

    day = day or date.today()
    if day > date.today():
        raise ValueError("不能给还没到的日期打卡")
    with session_scope() as session:
        row = session.scalar(
            select(HabitLog).where(
                HabitLog.is_deleted.is_(False),
                HabitLog.habit_id == habit_id,
                HabitLog.date == day,
            )
        )
        if row is None:
            if not done:
                return ""
            row = create(session, HabitLog, habit_id=habit_id, date=day, done=True)
        else:
            update(session, row, done=done)
        record_id = row.id
    mark_pending_write()
    return record_id


def save_habit(
    habit_id: str | None,
    *,
    name: str,
    target_per_week: int,
    target_minutes: int = 0,
    note: str = "",
    weekdays: str | Iterable[int] | None = "",
) -> None:
    from ..services.sync import mark_pending_write

    stored_days = normalize_weekdays(target_per_week, weekdays)
    with session_scope() as session:
        if habit_id:
            habit = session.get(Habit, habit_id)
            if habit is None:
                return
            update(
                session,
                habit,
                name=name,
                target_per_week=target_per_week,
                target_minutes=target_minutes,
                note=note,
                weekdays=stored_days,
            )
        else:
            create(
                session,
                Habit,
                name=name,
                target_per_week=target_per_week,
                target_minutes=target_minutes,
                note=note,
                weekdays=stored_days,
            )
    mark_pending_write()


def set_archived(habit_id: str, archived: bool) -> None:
    """归档后不再出现在待打卡里，打卡记录保留，累计天数还在。"""
    from ..services.sync import mark_pending_write

    with session_scope() as session:
        habit = session.get(Habit, habit_id)
        if habit is None or habit.is_deleted:
            return
        update(session, habit, archived=bool(archived))
    mark_pending_write()


def delete_habit(habit_id: str) -> None:
    from ..services.sync import mark_pending_write

    with session_scope() as session:
        habit = session.get(Habit, habit_id)
        if habit is not None:
            soft_delete(session, habit)
        for log in session.scalars(
            select(HabitLog).where(
                HabitLog.is_deleted.is_(False), HabitLog.habit_id == habit_id
            )
        ):
            soft_delete(session, log)
    mark_pending_write()


def calendar(habit_id: str, weeks: int = 12, today: date | None = None) -> list[list[date | None]]:
    """按周分列的打卡日历（列=周，行=周一..周日），用于习惯热力图。"""
    today = today or date.today()
    start, _ = week_bounds(today)
    start -= timedelta(weeks=weeks - 1)
    with session_scope() as session:
        days = {
            log.date
            for log in session.scalars(
                select(HabitLog).where(
                    HabitLog.is_deleted.is_(False),
                    HabitLog.done.is_(True),
                    HabitLog.habit_id == habit_id,
                    HabitLog.date >= start,
                )
            )
        }
    columns: list[list[date | None]] = []
    for index in range(weeks):
        column: list[date | None] = []
        for weekday in range(7):
            day = start + timedelta(days=index * 7 + weekday)
            column.append(day if day in days else (None if day > today else day))
        columns.append(column)
    return columns


def pending_today(today: date | None = None) -> list[str]:
    """今天还没打卡、并且今天在计划内的习惯名（供今日聚焦）。

    指定了固定星期时，不在这些日子里的习惯不算「待打卡」，避免非计划日一直挂在首页。
    """
    return [
        item["name"]
        for item in overview(today)
        if item["due_today"] and not item["done_today"]
    ]
