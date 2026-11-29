"""MCP 工具直接调用仓储，不启动 stdio。"""

from __future__ import annotations

import json
import unittest
from datetime import date

from sqlalchemy import select

from app.db.models import Entertainment, Note, Todo, Transaction
from app.db.session import session_scope
import mcp_server

from tests.helpers import reset_db, seed


def _load(raw: str) -> dict:
    return json.loads(raw)


class McpToolTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_db()
        self.ids = seed()

    def test_today_lists_open_todo(self) -> None:
        payload = _load(mcp_server.today())
        titles = [item["title"] for item in payload["todos"]]
        self.assertIn("写周报", titles)
        self.assertNotIn("已完成的整理", titles)
        self.assertIn("brief", payload)

    def test_search_note(self) -> None:
        payload = _load(mcp_server.search_records("笔记 AI"))
        self.assertTrue(any(hit["id"] == self.ids["note_id"] for hit in payload["hits"]))

    def test_add_and_complete_todo(self) -> None:
        created = _load(mcp_server.add_todo("买菜", due="2026-11-29", priority="高", note="超市"))
        self.assertTrue(created["ok"])
        done = _load(mcp_server.complete_todo(created["id"]))
        self.assertTrue(done["ok"])
        with session_scope() as session:
            row = session.get(Todo, created["id"])
            self.assertTrue(row.completed)
            self.assertEqual(row.note, "超市")
            self.assertEqual(row.priority, "high")

    def test_diary_roundtrip(self) -> None:
        written = _load(mcp_server.write_diary("下午写完了", "2026-11-28"))
        self.assertTrue(written["ok"])
        loaded = _load(mcp_server.read_diary("2026-11-28"))
        self.assertEqual(loaded["content"], "下午写完了")

    def test_save_and_read_note(self) -> None:
        created = _load(mcp_server.save_note("会议记录", "三点开会", tags="工作,会议"))
        loaded = _load(mcp_server.read_note(created["id"]))
        self.assertEqual(loaded["content"], "三点开会")
        titles = [item["title"] for item in _load(mcp_server.list_notes())["notes"]]
        self.assertIn("会议记录", titles)
        with session_scope() as session:
            row = session.get(Note, created["id"])
            self.assertIn("会议", row.tags)

    def test_record_sentence_uses_only_account(self) -> None:
        result = _load(mcp_server.record_transaction("今天午饭花了 32 元"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["category"], "餐饮")
        self.assertEqual(result["amount"], 32)
        with session_scope() as session:
            row = session.get(Transaction, result["id"])
            self.assertEqual(row.account_id, self.ids["account_id"])
            self.assertEqual(row.kind, "expense")

    def test_finance_month_includes_seed_expense(self) -> None:
        payload = _load(mcp_server.finance_month())
        self.assertGreaterEqual(payload["expense"], 32.5)
        self.assertEqual(payload["accounts"][0]["name"], "招商银行")

    def test_log_health_and_habit(self) -> None:
        logged = _load(mcp_server.log_health("weight", kg=70))
        self.assertTrue(logged["ok"], logged)
        checked = _load(mcp_server.habits("阅读", done=False))
        self.assertTrue(checked["ok"], checked)
        names = [item["name"] for item in _load(mcp_server.habits())["habits"]]
        self.assertIn("阅读", names)

    def test_report_life_and_watchlist(self) -> None:
        text = mcp_server.report("week")
        self.assertIn("周回顾", text)
        added = _load(mcp_server.life_events("跑完半马", "2026-12-01"))
        self.assertTrue(added["ok"])
        titles = [item["title"] for item in _load(mcp_server.life_events())["events"]]
        self.assertIn("跑完半马", titles)
        created = _load(mcp_server.watchlist("三体", kind="书", status="想看"))
        self.assertTrue(created["ok"])
        items = _load(mcp_server.watchlist(status="在看"))["items"]
        self.assertTrue(any(item["title"] == "电影测试" for item in items))
        with session_scope() as session:
            row = session.scalar(select(Entertainment).where(Entertainment.title == "三体"))
            self.assertEqual(row.kind, "书")

    def test_rejects_blank_todo(self) -> None:
        payload = _load(mcp_server.add_todo("  "))
        self.assertFalse(payload["ok"])

    def test_tools_are_registered_by_name(self) -> None:
        names = {fn.__name__ for fn in mcp_server.TOOLS}
        self.assertIn("today", names)
        self.assertIn("record_transaction", names)
        self.assertEqual(len(names), len(mcp_server.TOOLS))


if __name__ == "__main__":
    unittest.main()
