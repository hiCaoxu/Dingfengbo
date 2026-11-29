"""桌面便签的当天清单：只要今天到期的任务和今天要打卡的习惯。"""

from __future__ import annotations

import json
import unittest
from datetime import date, timedelta

from app.db.models import Habit, Todo
from app.db.repo import create
from app.db.session import session_scope
from app.services.today_board import today_board

from tests.helpers import reset_db


class TodayBoardTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_db()
        self.today = date(2026, 11, 29)

    def test_lists_today_tasks_and_due_habits_only(self) -> None:
        other_day = (self.today.weekday() + 1) % 7
        with session_scope() as session:
            create(session, Todo, title="今天写", due_date=self.today, completed=False)
            create(session, Todo, title="今天做完", due_date=self.today, completed=True, due_time="09:00")
            create(session, Todo, title="明天写", due_date=self.today + timedelta(days=1))
            create(session, Habit, name="每天阅读", target_per_week=7)
            create(
                session,
                Habit,
                name="只在明天",
                target_per_week=1,
                weekdays=json.dumps([other_day]),
            )

        board = today_board(self.today)
        self.assertEqual([item["title"] for item in board["tasks"]], ["今天写", "今天做完"])
        self.assertFalse(board["tasks"][0]["done"])
        self.assertTrue(board["tasks"][1]["done"])
        self.assertEqual([item["name"] for item in board["habits"]], ["每天阅读"])
