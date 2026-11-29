"""番茄钟只列出当天的未完成任务和当天要打卡的习惯。"""

from __future__ import annotations

import json
import unittest
from datetime import date, timedelta

from app.db.models import Habit, Todo
from app.db.repo import create
from app.db.session import session_scope
from app.ui.pomodoro import today_focus

from tests.helpers import reset_db


class PomodoroFocusTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_db()
        self.today = date(2026, 11, 29)  # 周日

    def test_only_today_open_tasks_and_due_habits(self) -> None:
        other_day = (self.today.weekday() + 1) % 7
        with session_scope() as session:
            create(session, Todo, title="今天写", due_date=self.today, completed=False)
            create(session, Todo, title="今天做完", due_date=self.today, completed=True)
            create(session, Todo, title="明天写", due_date=self.today + timedelta(days=1), completed=False)
            create(session, Todo, title="昨天没做", due_date=self.today - timedelta(days=1), completed=False)
            create(session, Habit, name="每天阅读", target_per_week=7)
            create(
                session,
                Habit,
                name="只在明天",
                target_per_week=1,
                weekdays=json.dumps([other_day]),
            )

        labels = [label for _id, label in today_focus(self.today)]
        self.assertEqual(labels, ["今天写", "习惯 · 每天阅读"])
