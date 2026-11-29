"""定风波 MCP：让外部助手读写本机工作台数据。

传输用 stdio。协议帧占 stdout，所以这里不 print；日志沿用应用自己的
文件滚动日志，控制台 handler 默认写 stderr，不会冲掉协议帧。

写操作走和手机端同一套录入（``app.mobile.records`` / 各 services），
落库后标脏，桌面端下次同步会带上。不暴露设置、令牌和 AI Key。
"""

from __future__ import annotations

import json
import logging
from datetime import date

from sqlalchemy import select

from app.db.models import Entertainment, Note, Todo
from app.db.repo import create, update
from app.db.session import init_db, session_scope
from app.mobile import records
from app.mobile.records import RecordError
from app.services import budget as budget_service
from app.services import finance, habits as habits_service, life, reports, search
from app.services.expense_rules import parse_transaction
from app.services.focus import brief_text, today_focus
from app.services.sync import mark_pending_write

logger = logging.getLogger(__name__)

INSTRUCTIONS = (
    "定风波个人工作台的本机数据（任务、日记、笔记、健康、记账、习惯、娱乐、人生大事）。"
    "先用 today 或 search 拿到记录 id，再改具体一条。"
    "金额单位是元。写操作会进入同步队列。删除仍在应用里做，这里不提供删除。"
)

_READY = False


def _ready() -> None:
    global _READY
    if _READY:
        return
    init_db()
    _READY = True


def _dump(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False, default=_json_default)


def _json_default(value: object) -> str:
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _fail(message: str) -> str:
    return _dump({"ok": False, "error": message})


def _ok(**fields: object) -> str:
    return _dump({"ok": True, **fields})


def today() -> str:
    """今天的摘要：未完成任务（含 id）、日记、健康、支出、预算和待打卡习惯。"""
    _ready()
    data = today_focus()
    todos = [
        {
            "id": item.id,
            "title": item.title,
            "due_date": item.due_date.isoformat() if item.due_date else "",
            "due_time": item.due_time or "",
            "priority": item.priority or "",
            "pinned": bool(item.pinned),
            "overdue": bool(item.due_date and item.due_date < data["today"]),
        }
        for item in data["todos"]
    ]
    habits = [
        {
            "id": item["id"],
            "name": item["name"],
            "done_today": item["done_today"],
            "due_today": item["due_today"],
            "streak": item["streak"],
            "week_done": item["week_done"],
            "target_per_week": item["target_per_week"],
        }
        for item in data["habits"]
    ]
    return _dump(
        {
            "brief": brief_text(data),
            "date": data["today"].isoformat(),
            "todos": todos,
            "pending_count": data["pending_count"],
            "overdue_count": data["overdue_count"],
            "completed_today": data["completed_today"],
            "diary_written": data["diary_written"],
            "writing_streak": data["writing_streak"],
            "exercise_minutes": data["exercise_minutes"],
            "diet_calories": data["diet_calories"],
            "sleep_hours": data["sleep_hours"],
            "weight_kg": data["weight"],
            "spent_today": data["spent_today"],
            "budget_alerts": data["budget_alerts"],
            "habits": habits,
        }
    )


def search_records(query: str, limit: int = 8) -> str:
    """跨任务、笔记、日记、收支、娱乐检索。

    query 可用自然语言，例如「待办 今天 高优先级」「笔记 周报」「日记 本月」。
    """
    _ready()
    text = (query or "").strip()
    if not text:
        return _fail("请提供检索词")
    grouped = search.search(text, limit_per_table=max(1, min(int(limit), 20)))
    hits = [
        {
            "table": hit.table,
            "label": hit.label,
            "id": hit.record_id,
            "title": hit.title,
            "subtitle": hit.subtitle,
            "snippet": hit.snippet,
            "date": hit.date.isoformat() if hit.date else "",
        }
        for hit in search.flatten(grouped)
    ]
    return _dump({"query": text, "hits": hits})


def add_todo(
    title: str,
    due: str = "",
    priority: str = "",
    note: str = "",
    due_time: str = "",
) -> str:
    """新建任务。due 为 YYYY-MM-DD，留空表示没有到期日。priority 用 高/中/低 或 high/medium/low。"""
    _ready()
    when = (due_time or "").strip()
    if when and (len(when) != 5 or when[2] != ":" or not when.replace(":", "").isdigit()):
        return _fail("到期时间应为 HH:MM")
    try:
        day = records.parse_day(due) if (due or "").strip() else None
        record_id = records.create_todo(title, day, priority)
    except RecordError as exc:
        return _fail(str(exc))
    extra: dict[str, object] = {}
    if (note or "").strip():
        extra["note"] = note.strip()
    if when:
        extra["due_time"] = when
    if extra:
        with session_scope() as session:
            row = session.get(Todo, record_id)
            if row is not None:
                update(session, row, **extra)
        mark_pending_write()
    return _ok(id=record_id)


def complete_todo(todo_id: str) -> str:
    """把任务标为完成。todo_id 来自 today 或 search_records。"""
    _ready()
    with session_scope() as session:
        row = session.get(Todo, (todo_id or "").strip())
        if row is None or row.is_deleted:
            return _fail("任务不存在")
        if row.completed:
            return _ok(id=row.id, already=True)
    records.complete_todo(todo_id.strip())
    return _ok(id=todo_id.strip())


def read_diary(day: str = "") -> str:
    """读某一天的日记。day 留空表示今天。没有日记时 content 为空，不会新建。"""
    _ready()
    try:
        when = records.parse_day(day)
    except RecordError as exc:
        return _fail(str(exc))
    payload = records.load_diary(when)
    payload["date"] = when.isoformat()
    return _dump(payload)


def write_diary(content: str, day: str = "") -> str:
    """写入某一天的日记，覆盖当天正文。空正文且当天还没有日记时不落库。"""
    _ready()
    try:
        when = records.parse_day(day)
    except RecordError as exc:
        return _fail(str(exc))
    record_id = records.save_diary(content or "", when)
    return _ok(id=record_id, date=when.isoformat(), saved=bool(record_id))


def list_notes(limit: int = 30) -> str:
    """笔记标题，不含正文。置顶的排在前面，其余按最近更新。"""
    _ready()
    rows = records.list_notes()[: max(1, min(int(limit), 100))]
    return _dump({"notes": rows})


def read_note(note_id: str) -> str:
    """读一篇笔记的标题和正文。"""
    _ready()
    row = records.read_note((note_id or "").strip())
    if row is None:
        return _fail("笔记不存在")
    return _dump(row)


def save_note(title: str, content: str = "", note_id: str = "", tags: str = "") -> str:
    """新建或覆盖一篇笔记。tags 用逗号分隔；编辑时留空表示不改标签。"""
    _ready()
    text = (title or "").strip()
    if not text:
        return _fail("请填写标题")
    tag_list = [item.strip() for item in (tags or "").split(",") if item.strip()]
    target = (note_id or "").strip()
    with session_scope() as session:
        if target:
            row = session.get(Note, target)
            if row is None or row.is_deleted:
                return _fail("笔记不存在")
            fields: dict[str, object] = {"title": text, "content": content or ""}
            if (tags or "").strip():
                fields["tags"] = json.dumps(tag_list, ensure_ascii=False)
            update(session, row, **fields)
            record_id = row.id
        else:
            record_id = create(
                session,
                Note,
                title=text,
                content=content or "",
                tags=json.dumps(tag_list, ensure_ascii=False),
            ).id
    mark_pending_write()
    return _ok(id=record_id)


def record_transaction(
    text: str = "",
    kind: str = "",
    amount: float = 0,
    category: str = "",
    account_name: str = "",
    day: str = "",
    note: str = "",
) -> str:
    """记一笔账。可传一句话（如「今天午饭花了 32 元」），或传 kind/amount/category。

    kind 为 expense 或 income。只有一个账户时可以不填 account_name。
    """
    _ready()
    sentence = (text or "").strip()
    if sentence and not amount:
        draft = parse_transaction(sentence)
        if draft is None:
            return _fail("这句话里没有可用的金额")
        kind = str(draft["kind"])
        amount = float(draft["amount"])
        category = str(draft["category"])
        day = str(draft["date"])
        note = note or str(draft["note"])
    kind = (kind or "expense").strip()
    allowed = records.INCOME_CATEGORIES if kind == "income" else records.EXPENSE_CATEGORIES
    if kind not in ("income", "expense"):
        return _fail("kind 应为 expense 或 income")
    if category not in allowed:
        category = "其他"
    try:
        when = records.parse_day(day)
        account_id = _account_id(account_name)
        record_id = records.save_transaction(kind, amount, category, account_id, when, note)
    except RecordError as exc:
        return _fail(str(exc))
    return _ok(id=record_id, kind=kind, amount=amount, category=category, date=when.isoformat())


def _account_id(name: str) -> str:
    accounts = records.list_accounts()
    if not accounts:
        raise RecordError("还没有账户，请先在应用里建一个")
    wanted = (name or "").strip()
    if not wanted:
        if len(accounts) == 1:
            return accounts[0]["id"]
        names = "、".join(item["name"] for item in accounts)
        raise RecordError(f"有多个账户，请指定 account_name：{names}")
    for item in accounts:
        if item["name"] == wanted:
            return item["id"]
    raise RecordError("找不到这个账户")


def finance_month(month: str = "") -> str:
    """某月收支、账户余额和预算。month 为 YYYY-MM，留空表示本月。"""
    _ready()
    text = (month or "").strip()
    today = date.today()
    if text:
        try:
            year_text, month_text = text.split("-", 1)
            year, month_number = int(year_text), int(month_text)
            anchor = date(year, month_number, 1)
        except (TypeError, ValueError):
            return _fail("月份应为 YYYY-MM")
    else:
        year, month_number, anchor = today.year, today.month, today
    with session_scope() as session:
        summary = finance.month_summary(session, year, month_number)
        balances = finance.account_balances(session)
        names = {item["id"]: item["name"] for item in records.list_accounts()}
        assets = finance.total_assets(session)
    named = [
        {"name": names.get(account_id, account_id), "balance": balance}
        for account_id, balance in balances.items()
    ]
    overview = budget_service.overview(anchor)
    return _dump(
        {
            "month": f"{year:04d}-{month_number:02d}",
            "income": summary["income"],
            "expense": summary["expense"],
            "balance": summary["balance"],
            "categories": summary["categories"],
            "accounts": named,
            "total_assets": assets,
            "budget": {
                "total": overview["total_budget"],
                "expense": overview["expense"],
                "remaining": overview["remaining"],
                "percent": overview["percent"],
                "alerts": budget_service.alerts(anchor),
            },
        }
    )


def log_health(
    kind: str,
    day: str = "",
    exercise_kind: str = "跑步",
    minutes: float = 30,
    distance_km: float | None = None,
    calories: float | None = None,
    meal: str = "午餐",
    food: str = "",
    grams: float = 100,
    kg: float = 0,
    waist_cm: float | None = None,
    body_fat: float | None = None,
    bedtime: str = "23:00",
    wake_time: str = "07:00",
    quality: int = 3,
    note: str = "",
) -> str:
    """记一条健康数据。kind 取 exercise、diet、weight、sleep。

    运动类型：跑步、快走、骑行、游泳、力量训练、瑜伽、跳绳、爬楼。
    餐次：早餐、午餐、晚餐、加餐。热量留空时按内置食物库或运动估算。
    """
    _ready()
    try:
        when = records.parse_day(day)
        name = (kind or "").strip()
        if name == "exercise":
            record_id = records.save_exercise(
                when, exercise_kind, minutes, distance_km, calories, note
            )
        elif name == "diet":
            record_id = records.save_diet(when, meal, food, grams, calories, note)
        elif name == "weight":
            record_id = records.save_weight(when, kg, waist_cm, body_fat)
        elif name == "sleep":
            record_id = records.save_sleep(when, bedtime, wake_time, quality)
        else:
            return _fail("kind 应为 exercise、diet、weight 或 sleep")
    except RecordError as exc:
        return _fail(str(exc))
    return _ok(id=record_id, kind=name, date=when.isoformat())


def habits(name: str = "", done: bool = True, day: str = "") -> str:
    """不传 name 时列出习惯进度；传入 name 时按名称打卡（done=false 取消）。"""
    _ready()
    label = (name or "").strip()
    if not label:
        rows = [
            {
                "id": item["id"],
                "name": item["name"],
                "done_today": item["done_today"],
                "due_today": item["due_today"],
                "streak": item["streak"],
                "week_done": item["week_done"],
                "target_per_week": item["target_per_week"],
            }
            for item in habits_service.overview()
        ]
        return _dump({"habits": rows})
    try:
        when = records.parse_day(day)
    except RecordError as exc:
        return _fail(str(exc))
    matches = [item for item in habits_service.overview(when) if item["name"] == label]
    if not matches:
        return _fail("找不到这个习惯")
    if len(matches) > 1:
        return _fail("有多条同名习惯，请先在应用里改名")
    record_id = habits_service.check_in(matches[0]["id"], when, done=bool(done))
    return _ok(id=record_id, name=label, date=when.isoformat(), done=bool(done))


def report(period: str = "week") -> str:
    """周/月/年回顾，Markdown。period 取 week、month、year。"""
    _ready()
    name = (period or "week").strip()
    if name not in ("week", "month", "year"):
        return _fail("period 应为 week、month 或 year")
    data = reports.build_report(name)
    return reports.render_markdown(data)


def life_events(title: str = "", target_date: str = "", note: str = "") -> str:
    """不传 title 时列出人生大事。传入 title 时新增，标题最多 15 个字。"""
    _ready()
    text = (title or "").strip()
    if not text:
        rows = [
            {
                "id": item["id"],
                "title": item["title"],
                "target_date": item["target_date"].isoformat() if item["target_date"] else "",
                "note": item["note"] or "",
            }
            for item in life.list_events()
        ]
        return _dump({"events": rows})
    try:
        when = life.parse_target_date(target_date)
    except ValueError as exc:
        return _fail(str(exc))
    record_id = life.add_event(text, when, note or "")
    if not record_id:
        return _fail("标题为空")
    return _ok(id=record_id, title=text[: life.MAX_TITLE])


def watchlist(
    title: str = "",
    kind: str = "电影",
    status: str = "",
    note: str = "",
) -> str:
    """不传 title 时列出待看清单，可用 status（想看/在看/看完）过滤。传入 title 时新增，状态默认想看。"""
    _ready()
    text = (title or "").strip()
    chosen = (status or "").strip()
    if chosen and chosen not in ("想看", "在看", "看完"):
        return _fail("status 应为 想看、在看 或 看完")
    if not text:
        with session_scope() as session:
            rows = session.scalars(
                select(Entertainment)
                .where(Entertainment.is_deleted.is_(False))
                .order_by(Entertainment.updated_at.desc())
            ).all()
        items = [
            {
                "id": row.id,
                "title": row.title,
                "kind": row.kind,
                "status": row.status,
                "rating": row.rating,
                "note": row.note or "",
            }
            for row in rows
            if not chosen or row.status == chosen
        ]
        return _dump({"items": items})
    kind_name = (kind or "电影").strip() or "电影"
    with session_scope() as session:
        record_id = create(
            session,
            Entertainment,
            title=text,
            kind=kind_name,
            status=chosen or "想看",
            note=(note or "").strip(),
        ).id
    mark_pending_write()
    return _ok(id=record_id, title=text, status=chosen or "想看")


TOOLS = (
    today,
    search_records,
    add_todo,
    complete_todo,
    read_diary,
    write_diary,
    list_notes,
    read_note,
    save_note,
    record_transaction,
    finance_month,
    log_health,
    habits,
    report,
    life_events,
    watchlist,
)


def main() -> None:
    # 协议帧在 stdout。setup_logging 的控制台 handler 写 stderr，文件另记一份。
    from app.config import LOGS_DIR
    from app.logging_setup import setup_logging

    setup_logging(LOGS_DIR)
    _ready()
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("定风波", instructions=INSTRUCTIONS)
    for fn in TOOLS:
        server.tool()(fn)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
