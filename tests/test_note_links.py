"""笔记 @ 引用：模糊查找、插入语法、被引用记录、预览里可点开。"""

from __future__ import annotations

import unittest

import flet as ft

from app.db.models import Note
from app.db.repo import create, soft_delete
from app.db.session import session_scope
from app.services.markdown import inline_spans
from app.services.note_links import (
    active_mention,
    backlinks_for,
    find_backlinks,
    insert_mention,
    mention_anchor,
    mention_plain,
    mention_token,
    rank_notes,
)
from app.ui.notes import render_markdown
from tests.helpers import reset_db

_NOTE = "11111111-1111-1111-1111-111111111111"


def _spans(control):
    found = []
    stack = [control]
    while stack:
        current = stack.pop()
        spans = getattr(current, "spans", None)
        if spans:
            found.extend(spans)
        for name in ("controls", "content"):
            value = getattr(current, name, None)
            if isinstance(value, list):
                stack.extend(item for item in value if item is not None)
            elif value is not None and not isinstance(value, (str, int, float, bool)):
                stack.append(value)
    return found


class MentionSyntaxTests(unittest.TestCase):
    def test_token_keeps_id_and_strips_brackets(self) -> None:
        token = mention_token(_NOTE, "周[报]\n草稿")
        self.assertEqual(token, f"@[周报 草稿](note:{_NOTE})")
        self.assertEqual(mention_plain(f"见 {token}"), "见 @周报 草稿")

    def test_empty_title_uses_placeholder(self) -> None:
        self.assertIn("@[未命名笔记]", mention_token(_NOTE, "  "))

    def test_active_query_is_the_text_after_at(self) -> None:
        text = "见 @定"
        found = active_mention(text, len(text))
        self.assertIsNotNone(found)
        start, query = found
        self.assertEqual(query, "定")
        self.assertEqual(text[start], "@")

    def test_fullwidth_at_counts(self) -> None:
        text = "见 ＠定"
        start, query = active_mention(text, len(text))
        self.assertEqual(query, "定")
        self.assertEqual(text[start], "＠")

    def test_email_and_finished_mention_do_not_open(self) -> None:
        self.assertIsNone(active_mention("a@b", 3))
        token = mention_token(_NOTE, "周报")
        self.assertIsNone(active_mention(token, 1))

    def test_at_inside_code_fence_is_not_a_query(self) -> None:
        fenced = "```\n@定"
        self.assertIsNone(active_mention(fenced, len(fenced)))
        closed = "```\ncode\n```\n@定"
        self.assertEqual(active_mention(closed, len(closed))[1], "定")

    def test_insert_replaces_the_query_and_leaves_a_space(self) -> None:
        updated, caret = insert_mention("见 @定尾", len("见 @定"), _NOTE, "定风波")
        self.assertTrue(updated.startswith(f"见 {mention_token(_NOTE, '定风波')} "))
        self.assertTrue(updated.endswith("尾"))
        self.assertEqual(updated[caret:], "尾")


class MentionAnchorTests(unittest.TestCase):
    def test_at_the_start_is_the_origin(self) -> None:
        self.assertEqual(mention_anchor("@定", 0, font_size=10, line_factor=1.6), (0.0, 0.0))

    def test_newline_moves_to_the_next_line(self) -> None:
        left, top = mention_anchor("甲\n@", 2, font_size=10, line_factor=1.6)
        self.assertEqual(left, 0.0)
        self.assertEqual(top, 16.0)

    def test_wraps_when_the_line_is_full(self) -> None:
        # 字号 10 的西文宽 6.2，行宽 20：第三个字放不下就换行。
        left, top = mention_anchor("abcd@", 4, width=20, font_size=10, line_factor=1.6)
        self.assertGreater(top, 0)
        self.assertLess(left, 20)


class RankTests(unittest.TestCase):
    def test_fuzzy_order_and_exclude(self) -> None:
        notes = [("1", "定风波"), ("2", "其他"), ("3", "定风波笔记")]
        self.assertEqual([item[0] for item in rank_notes(notes, "定波")], ["1", "3"])
        self.assertEqual(rank_notes(notes, "波定"), [])
        self.assertEqual(rank_notes(notes, "定风波")[0][0], "1")
        self.assertEqual([item[0] for item in rank_notes(notes, "", exclude_id="1", limit=1)], ["2"])

    def test_casefold_exact_match(self) -> None:
        self.assertEqual(rank_notes([("1", "Hello")], "hello")[0], ("1", "Hello"))


class BacklinkTests(unittest.TestCase):
    def test_find_keeps_order_and_skips_bare_id(self) -> None:
        rows = [
            ("a", "甲", f"见 {mention_token(_NOTE, '目标')}"),
            ("b", "乙", _NOTE),
            ("c", "丙", f"又见 {mention_token(_NOTE, '目标')} 在这一行"),
            (_NOTE, "自己", f"见 {mention_token(_NOTE, '目标')}"),
        ]
        found = find_backlinks(rows, _NOTE)
        self.assertEqual([item["id"] for item in found], ["a", "c"])
        self.assertEqual(found[0]["title"], "甲")
        self.assertIn("@目标", found[1]["excerpt"])

    def test_database_backlinks_ignore_deleted_and_plain_text(self) -> None:
        reset_db()
        with session_scope() as session:
            target = create(session, Note, title="目标", content="", tags="[]")
            target_id = target.id
            source = create(
                session,
                Note,
                title="索引",
                content=f"见 {mention_token(target_id, '目标')}",
                tags="[]",
            )
            source_id = source.id
            removed = create(
                session,
                Note,
                title="已删",
                content=f"见 {mention_token(target_id, '目标')}",
                tags="[]",
            )
            soft_delete(session, removed)
            create(session, Note, title="只是提到 id", content=target_id, tags="[]")
        links = backlinks_for(target_id)
        self.assertEqual([item["id"] for item in links], [source_id])
        self.assertIn("@目标", links[0]["excerpt"])


class PreviewTests(unittest.TestCase):
    def test_mention_renders_as_clickable_title(self) -> None:
        opened: list[str] = []
        control = render_markdown(
            f"见 {mention_token(_NOTE, '周报')}",
            on_mention=opened.append,
        )
        matched = [span for span in _spans(control) if span.text == "@周报"]
        self.assertEqual(len(matched), 1)
        self.assertIsNot(matched[0].style.weight, None)
        matched[0].on_click(None)
        self.assertEqual(opened, [_NOTE])

    def test_heading_hides_the_id(self) -> None:
        control = render_markdown(f"# {mention_token(_NOTE, '周报')}")
        values = [text.value for text in _texts(control)]
        self.assertIn("@周报", values)
        self.assertFalse(any(_NOTE in (value or "") for value in values))

    def test_code_block_keeps_the_raw_token(self) -> None:
        token = mention_token(_NOTE, "周报")
        control = render_markdown(f"```\n{token}\n```")
        copied = [button.data for button in _buttons(control)]
        self.assertIn(token, copied)

    def test_bold_italic_and_code_still_split(self) -> None:
        spans = inline_spans("**粗** *斜* `码`")
        texts = [span.text for span in spans]
        self.assertIn("粗", texts)
        self.assertIn("斜", texts)
        self.assertIn("码", texts)
        italic = next(span for span in spans if span.text == "斜")
        self.assertTrue(italic.style.italic)


def _texts(control):
    found = []
    stack = [control]
    while stack:
        current = stack.pop()
        if isinstance(current, ft.Text):
            found.append(current)
        for name in ("controls", "content"):
            value = getattr(current, name, None)
            if isinstance(value, list):
                stack.extend(item for item in value if item is not None)
            elif isinstance(value, ft.Control):
                stack.append(value)
    return found


def _buttons(control):
    return [item for item in _walk(control) if isinstance(item, ft.TextButton)]


def _walk(control):
    stack = [control]
    while stack:
        current = stack.pop()
        yield current
        for name in ("controls", "content"):
            value = getattr(current, name, None)
            if isinstance(value, list):
                stack.extend(item for item in value if item is not None)
            elif isinstance(value, ft.Control):
                stack.append(value)


if __name__ == "__main__":
    unittest.main()
