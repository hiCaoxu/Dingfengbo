"""首页回顾笔记：聚焦和数据概览同一天用同一篇，当天不换。"""

from __future__ import annotations

import unittest
from datetime import date, timedelta

from app.config import load_settings, save_settings
from app.db.models import Note
from app.db.repo import create, soft_delete
from app.db.session import session_scope
from app.services.focus import daily_review_note, today_focus

from tests.helpers import reset_db


def _clear_saved_review() -> None:
    settings = load_settings()
    settings["daily_review_date"] = ""
    settings["daily_review_note_id"] = ""
    save_settings(settings)


def _notes(*titles: str) -> list[str]:
    ids: list[str] = []
    with session_scope() as session:
        for title in titles:
            ids.append(create(session, Note, title=title, content=title, tags="[]").id)
    return ids


class DailyReviewNoteTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_db()
        _clear_saved_review()

    def test_same_note_for_the_whole_day_including_focus(self) -> None:
        ids = _notes("甲", "乙", "丙")
        today = date(2026, 12, 4)
        first = daily_review_note(today)
        second = daily_review_note(today)
        self.assertIsNotNone(first)
        self.assertEqual(first.id, second.id)
        self.assertIn(first.id, ids)
        self.assertEqual(today_focus(today)["note"].id, first.id)

    def test_a_new_note_does_not_replace_todays_pick(self) -> None:
        _notes("甲", "乙")
        today = date(2026, 12, 4)
        chosen = daily_review_note(today).id
        _notes("丁")
        self.assertEqual(daily_review_note(today).id, chosen)

    def test_deleted_pick_is_replaced_once(self) -> None:
        _notes("甲", "乙")
        today = date(2026, 12, 4)
        chosen = daily_review_note(today)
        with session_scope() as session:
            soft_delete(session, session.get(Note, chosen.id))
        replacement = daily_review_note(today)
        self.assertIsNotNone(replacement)
        self.assertNotEqual(replacement.id, chosen.id)
        self.assertEqual(daily_review_note(today).id, replacement.id)

    def test_next_day_is_chosen_again(self) -> None:
        _notes("甲", "乙", "丙", "丁", "戊", "己", "庚", "辛")
        today = date(2026, 12, 4)
        first = daily_review_note(today).id
        tomorrow = daily_review_note(today + timedelta(days=1)).id
        self.assertEqual(daily_review_note(today).id, first)
        self.assertEqual(daily_review_note(today + timedelta(days=1)).id, tomorrow)

    def test_no_notes(self) -> None:
        self.assertIsNone(daily_review_note(date(2026, 12, 4)))


if __name__ == "__main__":
    unittest.main()
