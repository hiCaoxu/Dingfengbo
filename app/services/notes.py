"""笔记置顶。同时最多 3 篇，桌面和手机共用这一处判断。"""

from __future__ import annotations

from sqlalchemy import func, select

from ..db.models import Note
from ..db.repo import update
from ..db.session import session_scope
from .sync import mark_pending_write

PIN_LIMIT = 3


class PinLimitError(ValueError):
    """已经有 3 篇置顶，不能再钉。消息可以直接给用户看。"""


def _pinned_count(session, except_id: str | None = None) -> int:
    stmt = select(func.count()).select_from(Note).where(
        Note.is_deleted.is_(False),
        Note.pinned.is_(True),
    )
    if except_id:
        stmt = stmt.where(Note.id != except_id)
    return int(session.scalar(stmt) or 0)


def ensure_pin_slot(note_id: str | None = None) -> None:
    """新置顶之前调用。这篇已经是置顶时不占新名额。"""
    with session_scope() as session:
        if note_id:
            current = session.get(Note, note_id)
            if current is not None and current.pinned and not current.is_deleted:
                return
        if _pinned_count(session, note_id) >= PIN_LIMIT:
            raise PinLimitError("最多置顶 3 篇笔记")


def toggle_pin(note_id: str) -> bool:
    """切换置顶，返回切换后的状态。笔记不存在时返回 False。"""
    with session_scope() as session:
        note = session.get(Note, note_id)
        if note is None or note.is_deleted:
            return False
        turning_on = not bool(note.pinned)
        if turning_on and _pinned_count(session, note.id) >= PIN_LIMIT:
            raise PinLimitError("最多置顶 3 篇笔记")
        update(session, note, pinned=turning_on)
    mark_pending_write()
    return turning_on
