"""笔记置顶最多 3 篇，置顶的排在列表前面。"""

from __future__ import annotations

import unittest

from app.db.models import Note
from app.db.repo import create
from app.db.session import session_scope
from app.mobile import records
from app.services.notes import PinLimitError, toggle_pin

from tests.helpers import reset_db


class NotePinTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_db()

    def _note(self, title: str) -> str:
        with session_scope() as session:
            note = create(session, Note, title=title, content="", tags="[]")
            return note.id

    def test_fourth_pin_is_rejected_and_unpin_frees_a_slot(self) -> None:
        ids = [self._note(f"笔记{index}") for index in range(4)]
        for note_id in ids[:3]:
            self.assertTrue(toggle_pin(note_id))
        with self.assertRaises(PinLimitError):
            toggle_pin(ids[3])
        with session_scope() as session:
            self.assertFalse(session.get(Note, ids[3]).pinned)
        self.assertFalse(toggle_pin(ids[0]))
        self.assertTrue(toggle_pin(ids[3]))

    def test_pinned_notes_lead_the_mobile_list(self) -> None:
        earlier = self._note("较早")
        self._note("较晚")
        toggle_pin(earlier)
        listed = records.list_notes()
        self.assertEqual([item["title"] for item in listed], ["较早", "较晚"])
        self.assertTrue(listed[0]["pinned"])
        self.assertFalse(listed[1]["pinned"])

    def test_mobile_toggle_reports_the_limit(self) -> None:
        ids = [self._note(str(index)) for index in range(4)]
        for note_id in ids[:3]:
            self.assertTrue(records.toggle_note_pin(note_id))
        with self.assertRaises(records.RecordError) as caught:
            records.toggle_note_pin(ids[3])
        self.assertIn("3", str(caught.exception))
