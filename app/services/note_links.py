"""笔记互链：正文里的 @ 引用，以及「谁引用了这篇」。

引用写成 ``@[标题](note:<id>)``，而不是只写标题。标题会改、会重名，
id 不会；被引用记录和预览跳转都认 id。链接存在正文里，跟着笔记一起同步，
不再单开一张表。
"""

from __future__ import annotations

import re

from sqlalchemy import select

from ..db.models import Note
from ..db.session import session_scope

# 标题放在方括号里，所以标题本身不能含 ]。id 用笔记主键。
MENTION_RE = re.compile(r"@\[([^\]]+)\]\(note:([0-9a-fA-F-]{36})\)")
# 光标左侧、一行尚未完成的 @查询。@ 必须在行首或空白之后，避免把邮箱当成引用。
_ACTIVE = re.compile(r"(?:^|\s)(@([^\s@\[\]()（）]{0,40}))$")
_EXCERPT_LIMIT = 80


def mention_token(note_id: str, title: str) -> str:
    """写成正文里的引用。方括号会打断语法，写进去之前去掉。"""
    label = (title or "").replace("[", "").replace("]", "").replace("\n", " ").strip()
    if not label:
        label = "未命名笔记"
    return f"@[{label}](note:{note_id})"


def mention_plain(text: str) -> str:
    """预览里不露出 id，只显示 @标题。"""
    return MENTION_RE.sub(lambda match: "@" + match.group(1), text or "")


def mentioned_ids(content: str) -> list[str]:
    return [note_id for _title, note_id in MENTION_RE.findall(content or "")]


def _glyph_width(char: str, font_size: float) -> float:
    """没有排版引擎时的近似：Consolas 里西文窄、汉字接近方块。"""
    if char == "\t":
        return font_size * 2
    if ord(char) <= 0x7F:
        return font_size * 0.62
    return font_size


def mention_anchor(
    text: str,
    index: int,
    *,
    width: float = 10_000,
    font_size: float = 14,
    line_factor: float = 1.65,
) -> tuple[float, float]:
    """@ 这个字左上角在文本框里的大致 (left, top)。

    候选要贴着 @，而不是固定在编辑区顶部。文本框会折行，这里按字宽累加，
    超过一行可用宽度就换行。
    """
    index = max(0, min(index, len(text or "")))
    line_height = font_size * line_factor
    usable = width if width >= font_size else 10_000
    left = 0.0
    top = 0.0
    for char in (text or "")[:index]:
        if char == "\n":
            left = 0.0
            top += line_height
            continue
        advance = _glyph_width(char, font_size)
        if left > 0 and left + advance > usable:
            left = 0.0
            top += line_height
        left += advance
    return left, top


def active_mention(text: str, caret: int) -> tuple[int, str] | None:
    """光标正停在一个未完成的 @查询上时，返回 (@ 的位置, 查询词)。

    查询只取到光标：人一般是在末尾接着打。已经写成 ``@[标题](note:…)`` 的不再弹出。
    代码块里的 @ 是源码，不当成引用。
    """
    if not text:
        return None
    if caret < 0 or caret > len(text):
        caret = len(text)
    if text[:caret].count("```") % 2 == 1:
        return None
    # 光标夹在 @ 和 [ 之间，说明这是一条已经插入的引用，不是正在输入的查询。
    if caret < len(text) and text[caret] in "[［":
        return None
    head = text[:caret].replace("＠", "@")
    match = _ACTIVE.search(head)
    if match is None:
        return None
    return match.start(1), match.group(2)


def insert_mention(text: str, caret: int, note_id: str, title: str) -> tuple[str, int] | None:
    """用正式引用替换光标前的 @查询，返回新正文和新光标。没有进行中的查询时返回 None。"""
    active = active_mention(text, caret)
    if active is None:
        return None
    start, _query = active
    token = mention_token(note_id, title) + " "
    caret = max(start, min(caret if caret >= 0 else len(text), len(text)))
    updated = text[:start] + token + text[caret:]
    return updated, start + len(token)


def _fold(value: str) -> str:
    return "".join((value or "").casefold().split())


def _subsequence(title: str, query: str) -> bool:
    """查询的每个字按顺序出现在标题里即可，中间允许隔着别的字（「定波」命中「定风波」）。"""
    index = 0
    for char in query:
        found = title.find(char, index)
        if found < 0:
            return False
        index = found + 1
    return True


def rank_notes(
    notes: list[tuple[str, str]],
    query: str,
    *,
    exclude_id: str | None = None,
    limit: int = 8,
) -> list[tuple[str, str]]:
    """按标题模糊排序。空查询保持传入顺序（调用方已按置顶、最近编辑排过）。

    同档里仍按传入顺序，所以置顶和最近编辑不会被字母序打乱。
    """
    folded_query = _fold(query)
    ranked: list[tuple[int, int, str, str]] = []
    for index, (note_id, title) in enumerate(notes):
        if exclude_id and note_id == exclude_id:
            continue
        label = (title or "").strip() or "未命名笔记"
        if not folded_query:
            ranked.append((0, index, note_id, label))
            continue
        folded = _fold(label)
        if folded == folded_query:
            tier = 0
        elif folded.startswith(folded_query):
            tier = 1
        elif folded_query in folded:
            tier = 2
        elif _subsequence(folded, folded_query):
            tier = 3
        else:
            continue
        ranked.append((tier, index, note_id, label))
    ranked.sort()
    return [(note_id, label) for _tier, _index, note_id, label in ranked[:limit]]


def _excerpt(content: str, target_id: str) -> str:
    for line in (content or "").splitlines():
        if target_id not in line:
            continue
        if not any(note_id == target_id for note_id in mentioned_ids(line)):
            continue
        shown = mention_plain(line).strip()
        if len(shown) <= _EXCERPT_LIMIT:
            return shown
        return shown[:_EXCERPT_LIMIT] + "…"
    return ""


def find_backlinks(
    rows: list[tuple[str, str, str]],
    target_id: str,
) -> list[dict[str, str]]:
    """从 (id, 标题, 正文) 里找出引用了 target_id 的笔记，保持传入顺序。

    正文里碰巧出现同一串 id、但不是引用语法的，不算。
    """
    if not target_id:
        return []
    found: list[dict[str, str]] = []
    for note_id, title, content in rows:
        if note_id == target_id:
            continue
        if target_id not in mentioned_ids(content or ""):
            continue
        found.append(
            {
                "id": note_id,
                "title": (title or "").strip() or "未命名笔记",
                "excerpt": _excerpt(content or "", target_id),
            }
        )
    return found


def backlinks_for(note_id: str) -> list[dict[str, str]]:
    """这篇笔记被哪些未删除的笔记引用过。最近改过的排在前面。"""
    if not note_id:
        return []
    with session_scope() as session:
        rows = session.execute(
            select(Note.id, Note.title, Note.content)
            .where(
                Note.is_deleted.is_(False),
                Note.id != note_id,
                Note.content.contains(note_id),
            )
            .order_by(Note.updated_at.desc())
        ).all()
    return find_backlinks([(row.id, row.title, row.content) for row in rows], note_id)
