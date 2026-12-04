"""习惯模块：每日打卡、连续天数、周目标与打卡日历。"""

from __future__ import annotations

import logging
from datetime import date, timedelta

import flet as ft

from .. import theme as th
from ..icons import ACTIONS, ico
from ..services.habits import (
    calendar,
    check_in,
    delete_habit,
    longest_streak,
    normalize_weekdays,
    overview,
    parse_weekdays,
    save_habit,
    set_archived,
    streak,
    week_count,
)
from .async_utils import background_section
from .widgets import (
    card,
    confirm,
    divider,
    empty,
    form_field,
    icon_button,
    modal,
    primary_button,
    snack,
    tag_chip,
)

logger = logging.getLogger(__name__)

WEEK_LABELS = ["一", "二", "三", "四", "五", "六", "日"]


def _update_if_mounted(control: ft.Control) -> None:
    """控件还没挂到页面上时，Flet 读 ``page`` 会直接抛，而不是返回 None。"""
    try:
        if control.page is None:
            return
    except RuntimeError:
        return
    control.update()


def open_habit_dialog(page: ft.Page, habit=None, on_done=None) -> ft.AlertDialog:
    name = form_field("习惯名称 *", habit.name if habit else "")
    target = form_field("每周目标次数", str(habit.target_per_week) if habit else "7", width=160)
    minutes = form_field("单次目标分钟（可选）", str(habit.target_minutes) if habit else "0",
                         width=200)
    note = form_field("备注", habit.note if habit else "", multiline=True)
    selected: set[int] = set(parse_weekdays(getattr(habit, "weekdays", "") if habit else ""))
    weekday_row = ft.Row(spacing=6, wrap=True)
    weekday_box = ft.Column(
        [
            ft.Text(
                "每周目标少于 7 次时，可以指定固定星期。不选则任意一天都算待打卡。",
                size=th.FONT_CAPTION,
                color=th.TEXT_MUTED,
            ),
            weekday_row,
        ],
        spacing=6,
        tight=True,
        visible=False,
        data="habit-weekdays",
    )

    def weekly_target() -> int:
        raw = (target.value or "").strip()
        if not raw:
            return 7
        try:
            return max(1, min(7 * 4, int(float(raw))))
        except ValueError as exc:
            logger.debug("open_habit_dialog：忽略 %s", type(exc).__name__)
            return 7

    def render_weekdays() -> None:
        # 每周 7 次已经是每天，再选星期没有意义。
        weekday_box.visible = weekly_target() < 7
        weekday_row.controls = [
            tag_chip(
                f"周{WEEK_LABELS[index]}",
                index in selected,
                lambda e, i=index: toggle_weekday(i),
            )
            for index in range(7)
        ]

    def toggle_weekday(index: int) -> None:
        if index in selected:
            selected.discard(index)
        else:
            weekly = weekly_target()
            if len(selected) >= weekly:
                snack(page, f"固定星期最多选 {weekly} 天，与每周目标一致", th.ACCENT)
                return
            selected.add(index)
        render_weekdays()
        _update_if_mounted(weekday_row)

    def on_target_change(_=None) -> None:
        render_weekdays()
        _update_if_mounted(weekday_box)

    target.on_change = on_target_change
    render_weekdays()

    def save(_) -> None:
        title = (name.value or "").strip()
        if not title:
            snack(page, "请填写习惯名称", th.ACCENT)
            return
        weekly = weekly_target()
        if weekly < 7 and len(selected) > weekly:
            snack(page, f"固定星期最多选 {weekly} 天，与每周目标一致", th.ACCENT)
            return
        try:
            mins = max(0, int(float(minutes.value or 0)))
        except ValueError as exc:
            logger.debug("open_habit_dialog：忽略 %s", type(exc).__name__)
            mins = 0
        try:
            save_habit(
                habit.id if habit else None,
                name=title,
                target_per_week=weekly,
                target_minutes=mins,
                note=note.value or "",
                weekdays=normalize_weekdays(weekly, sorted(selected)),
            )
        except Exception:
            logger.exception("保存习惯失败")
            snack(page, "保存失败，详见日志", th.ACCENT)
            return
        from .widgets import close_modal

        close_modal(page, dialog)
        if on_done is not None:
            on_done()

    dialog = modal(
        page,
        "编辑习惯" if habit else "新增习惯",
        ft.Column(
            [
                name,
                ft.Row([target, minutes], spacing=12),
                weekday_box,
                note,
                ft.Text(
                    "连续天数按自然日计算：今天没打卡时，连续记录保留到昨天为止。",
                    size=th.FONT_CAPTION,
                    color=th.TEXT_MUTED,
                ),
            ],
            spacing=10,
            tight=True,
        ),
        [ft.TextButton("取消", on_click=lambda e: _cancel()), primary_button("保存", save)],
        width=520,
    )

    def _cancel() -> None:
        from .widgets import close_modal

        close_modal(page, dialog)

    return dialog


def open_calendar_dialog(page: ft.Page, item: dict, on_change=None) -> ft.AlertDialog:
    """单习惯的 12 周打卡日历。点今天或过去的日期可以补打卡、也可以取消。"""
    columns = calendar(item["id"], weeks=12)
    today = date.today()
    total_text = ft.Text(
        f"累计 {item.get('total', 0)} 天", size=th.FONT_CARD_TITLE, color=th.PRIMARY, weight="bold",
    )
    streak_text = ft.Text(f"连续 {item['streak']} 天", size=th.FONT_CAPTION, color=th.TEXT_MUTED)
    longest_text = ft.Text(f"最长 {item['longest']} 天", size=th.FONT_CAPTION, color=th.TEXT_MUTED)
    week_text = ft.Text(
        f"本周 {item['week_done']}/{item['target_per_week']}",
        size=th.FONT_CAPTION, color=th.TEXT_MUTED,
    )

    def paint(day: date, done: bool) -> str:
        if done:
            return th.PRIMARY
        if day > today:
            return th.BG
        return th.PRIMARY_LIGHT

    def toggle_day(day: date, cell: ft.Container) -> None:
        if day > today:
            return
        done = day in item["days"]
        try:
            check_in(item["id"], day, not done)
        except Exception:
            logger.exception("补打卡失败")
            snack(page, "打卡失败，详见日志", th.ACCENT)
            return
        if done:
            item["days"].discard(day)
            item["total"] = max(0, int(item.get("total") or 0) - 1)
        else:
            item["days"].add(day)
            item["total"] = int(item.get("total") or 0) + 1
        item["streak"] = streak(item["days"], today)
        item["longest"] = longest_streak(item["days"])
        item["week_done"] = week_count(item["days"], today)
        cell.bgcolor = paint(day, not done)
        cell.tooltip = f"{day.isoformat()} {'已打卡' if not done else '未打卡'}"
        total_text.value = f"累计 {item['total']} 天"
        streak_text.value = f"连续 {item['streak']} 天"
        longest_text.value = f"最长 {item['longest']} 天"
        week_text.value = f"本周 {item['week_done']}/{item['target_per_week']}"
        try:
            cell.update()
            total_text.update()
            streak_text.update()
            longest_text.update()
            week_text.update()
        except Exception:
            logger.debug("补打卡后刷新日历失败", exc_info=True)
        if on_change is not None:
            on_change()

    grid_rows: list[ft.Control] = []
    for weekday in range(7):
        cells: list[ft.Control] = []
        for column in columns:
            day = column[weekday]
            done = day is not None and day in item["days"]
            future = day is None or day > today
            cell = ft.Container(
                width=16,
                height=16,
                bgcolor=th.BG if day is None else paint(day, done),
                border_radius=4,
                tooltip="" if day is None else f"{day.isoformat()} {'已打卡' if done else '未打卡'}",
            )
            if day is not None and not future:
                cell.on_click = lambda e, picked=day, target=cell: toggle_day(picked, target)
            cells.append(cell)
        grid_rows.append(
            ft.Row(
                [ft.Text(WEEK_LABELS[weekday], size=th.FONT_CAPTION, color=th.TEXT_MUTED,
                         width=22), *cells],
                spacing=3,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        )
    dialog = modal(
        page,
        f"{item['name']} · 打卡日历",
        ft.Column(
            [
                ft.Row(
                    [
                        total_text,
                        streak_text,
                        longest_text,
                        week_text,
                        *([ft.Text(item["weekdays_text"], size=th.FONT_CAPTION,
                                   color=th.TEXT_MUTED)] if item.get("weekdays_text") else []),
                    ],
                    spacing=16,
                    wrap=True,
                    run_spacing=6,
                ),
                *grid_rows,
                ft.Text("点今天或过去的日期可以补打卡，再点一次取消。", size=th.FONT_CAPTION,
                        color=th.TEXT_MUTED),
            ],
            spacing=6,
            tight=True,
        ),
        [ft.TextButton("关闭", on_click=lambda e: _close())],
        width=460,
    )

    def _close() -> None:
        from .widgets import close_modal

        close_modal(page, dialog)

    return dialog


def _load():
    return {"active": overview(), "archived": overview(archived=True)}


def build(page: ft.Page, refresh) -> ft.Control:
    return background_section(
        page, _load, lambda payload: _render(page, refresh, payload["active"], payload["archived"]),
    )


def _week_cells(item: dict, today: date, size: int = 10) -> list[ft.Control]:
    week_start = today - timedelta(days=today.weekday())
    scheduled = set(item.get("weekdays") or [])
    cells: list[ft.Control] = []
    for offset in range(7):
        day = week_start + timedelta(days=offset)
        done = day in item["days"]
        pinned = day.weekday() in scheduled
        if done:
            color = th.PRIMARY
            state = "已打卡"
        elif pinned:
            color = th.PRIMARY_LIGHT
            state = "计划日"
        else:
            color = th.DIVIDER
            state = "未打卡"
        cells.append(
            ft.Container(
                width=size,
                height=size,
                bgcolor=color,
                border_radius=3,
                tooltip=f"{day.isoformat()} {state}",
            )
        )
    return cells


def _mini_button(icon: str, on_click, tooltip: str) -> ft.Container:
    """窄栏用的小图标按钮：IconButton 的最小点击区在 300px 列里会挤爆布局。"""
    from ..icons import ico

    return ft.Container(
        content=ft.Icon(ico(icon), size=14, color=th.TEXT_MUTED),
        width=24,
        height=24,
        alignment=ft.Alignment.CENTER,
        border_radius=6,
        tooltip=tooltip,
        on_click=on_click,
    )


def build_panel(page: ft.Page, refresh) -> ft.Control:
    """窄栏版本（任务模块右侧），一屏放下打卡、连续天数与周进度。"""
    return background_section(
        page,
        _load,
        lambda payload: render_panel(page, refresh, payload["active"], payload["archived"]),
    )


def _habit_stats(item: dict) -> str:
    parts = [f"累计 {item.get('total', 0)} 天"]
    if item.get("streak"):
        parts.append(f"连续 {item['streak']} 天")
    if item.get("weekdays_short"):
        parts.append(item["weekdays_short"])
    return " · ".join(parts)


def render_panel(page: ft.Page, refresh, items: list[dict], archived: list[dict] | None = None) -> ft.Control:
    """纯渲染版本：任务页把习惯数据与任务一起查出来，避免嵌套后台加载。

    任务页列出全部习惯（含非今日计划、已打卡），方便管理与取消打卡。
    今日进度仍只按「今天该打」的习惯统计。
    """
    today = date.today()
    archived = archived or []
    due_items = [item for item in items if item.get("due_today", True)]
    done_count = sum(1 for item in due_items if item["done_today"])
    pending = [item["name"] for item in due_items if not item["done_today"]]

    def toggle(habit_id: str, done: bool) -> None:
        try:
            check_in(habit_id, today, not done)
        except Exception:
            logger.exception("习惯打卡失败")
            snack(page, "打卡失败，详见日志", th.ACCENT)
            return
        refresh()

    def _archive(item: dict, flag: bool) -> None:
        try:
            set_archived(item["id"], flag)
        except Exception:
            logger.exception("归档习惯失败")
            snack(page, "归档失败，详见日志", th.ACCENT)
            return
        refresh()

    rows: list[ft.Control] = []
    for item in items:
        on_target = item["week_done"] >= item["target_per_week"]
        rows.append(
            ft.Container(
                ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Checkbox(
                                    value=item["done_today"],
                                    on_change=lambda e, hid=item["id"], d=item["done_today"]: toggle(hid, d),
                                ),
                                ft.Text(
                                    item["name"], size=12, color=th.TEXT, weight="bold",
                                    max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, expand=True,
                                ),
                                ft.Text(
                                    _habit_stats(item),
                                    size=th.FONT_CAPTION,
                                    color=th.PRIMARY if item["streak"] else th.TEXT_MUTED,
                                    max_lines=1, overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                            ],
                            spacing=4,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Row(
                            [
                                ft.Row(_week_cells(item, today), spacing=2),
                                ft.Text(
                                    f"{item['week_done']}/{item['target_per_week']}",
                                    size=th.FONT_CAPTION,
                                    color=th.PRIMARY if on_target else th.TEXT_MUTED,
                                ),
                                ft.Container(expand=True),
                                _mini_button(ACTIONS["calendar"],
                                             lambda e, it=item: open_calendar_dialog(page, it, refresh),
                                             "打卡日历"),
                                _mini_button("ARCHIVE",
                                             lambda e, it=item: _archive(it, True),
                                             "归档"),
                                _mini_button(ACTIONS["edit"],
                                             lambda e, it=item: open_habit_dialog(page, it["habit"], refresh),
                                             "编辑"),
                                _mini_button(
                                    ACTIONS["delete"],
                                    lambda e, it=item: confirm(
                                        page,
                                        f"删除习惯「{it['name']}」及其打卡记录？",
                                        lambda: (delete_habit(it["id"]), refresh()),
                                    ),
                                    "删除",
                                ),
                            ],
                            spacing=4,
                        ),
                    ],
                    spacing=2,
                    tight=True,
                ),
                padding=ft.Padding.symmetric(vertical=6, horizontal=8),
                border=ft.Border.all(1, th.DIVIDER),
                border_radius=10,
            )
        )

    body: ft.Control = (
        ft.ListView(rows, spacing=6, padding=0, expand=True)
        if rows
        else empty("还没有习惯。加一个「每天阅读 30 分钟」之类的小目标。")
    )

    return card(
        ft.Column(
            [
                ft.Row(
                    [
                        ft.Text("习惯", size=th.FONT_CARD_TITLE, color=th.TEXT,
                                weight="bold"),
                        ft.Text(
                            f"{done_count}/{len(due_items)}" if due_items else "0",
                            size=th.FONT_CAPTION,
                            color=th.PRIMARY if due_items and done_count == len(due_items) else th.TEXT_MUTED,
                        ),
                        ft.Container(expand=True),
                    ],
                    spacing=6,
                ),
                divider(),
                body,
                ft.Text(
                    "待打卡：" + "、".join(pending[:3]) + ("…" if len(pending) > 3 else "")
                    if pending
                    else (
                        "今天没有安排打卡" if items and not due_items
                        else ("今天全部打卡完成" if items else "")
                    ),
                    size=th.FONT_CAPTION,
                    color=th.TEXT_MUTED,
                    max_lines=2,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
                *(_archived_block(page, refresh, archived, compact=True) if archived else []),
            ],
            spacing=8,
            expand=True,
        ),
        expand=True,
        padding=ft.Padding.symmetric(vertical=12, horizontal=12),
    )


def _archived_block(page: ft.Page, refresh, archived: list[dict], *, compact: bool) -> list[ft.Control]:
    def restore(item: dict) -> None:
        try:
            set_archived(item["id"], False)
        except Exception:
            logger.exception("取消归档失败")
            snack(page, "取消归档失败，详见日志", th.ACCENT)
            return
        refresh()

    rows = []
    for item in archived:
        label = ft.Text(
            f"{item['name']} · 累计 {item.get('total', 0)} 天",
            size=12 if compact else th.FONT_BODY,
            color=th.TEXT,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
            expand=True,
        )
        actions = [
            _mini_button("CALENDAR_MONTH", lambda e, it=item: open_calendar_dialog(page, it, refresh), "打卡日历")
            if compact
            else icon_button(ACTIONS["calendar"], lambda e, it=item: open_calendar_dialog(page, it, refresh), "打卡日历"),
            _mini_button("UNARCHIVE", lambda e, it=item: restore(it), "取消归档")
            if compact
            else icon_button("UNARCHIVE", lambda e, it=item: restore(it), "取消归档"),
        ]
        rows.append(
            ft.Row(
                [label, *actions],
                spacing=4,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        )
    return [
        divider(),
        ft.Text("已归档", size=th.FONT_CAPTION, color=th.TEXT_MUTED),
        *rows,
    ]


def _render(page: ft.Page, refresh, items: list[dict], archived: list[dict] | None = None) -> ft.Control:
    today = date.today()
    archived = archived or []
    due_items = [item for item in items if item.get("due_today", True)]
    today_done = sum(1 for item in due_items if item["done_today"])

    def toggle(habit_id: str, done: bool) -> None:
        try:
            check_in(habit_id, today, not done)
        except Exception:
            logger.exception("习惯打卡失败")
            snack(page, "打卡失败，详见日志", th.ACCENT)
            return
        refresh()

    def _archive_one(item: dict) -> None:
        try:
            set_archived(item["id"], True)
        except Exception:
            logger.exception("归档习惯失败")
            snack(page, "归档失败，详见日志", th.ACCENT)
            return
        refresh()

    rows: list[ft.Control] = []
    for item in items:
        schedule = f" · {item['weekdays_text']}" if item.get("weekdays_text") else ""
        rows.append(
            ft.Container(
                ft.Row(
                    [
                        ft.Checkbox(
                            value=item["done_today"],
                            on_change=lambda e, hid=item["id"], d=item["done_today"]: toggle(hid, d),
                        ),
                        ft.Column(
                            [
                                ft.Text(item["name"], size=th.FONT_CARD_TITLE,
                                        color=th.TEXT, weight="bold",
                                        max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                ft.Text(
                                    f"累计 {item.get('total', 0)} 天 · 连续 {item['streak']} 天 · 最长 {item['longest']} 天"
                                    + (
                                        f" · 单次目标 {item['target_minutes']} 分钟"
                                        if item["target_minutes"] else ""
                                    )
                                    + schedule,
                                    size=th.FONT_CAPTION,
                                    color=th.TEXT_MUTED,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                            ],
                            spacing=2,
                            expand=True,
                            tight=True,
                        ),
                        ft.Row(_week_cells(item, today, size=12), spacing=3),
                        ft.Text(
                            f"{item['week_done']}/{item['target_per_week']}",
                            size=th.FONT_CAPTION,
                            color=th.PRIMARY if item["week_done"] >= item["target_per_week"]
                            else th.TEXT_MUTED,
                            width=48,
                        ),
                        icon_button(ACTIONS["calendar"],
                                    lambda e, it=item: open_calendar_dialog(page, it, refresh), "打卡日历"),
                        icon_button("ARCHIVE", lambda e, it=item: _archive_one(it), "归档"),
                        icon_button(ACTIONS["edit"],
                                    lambda e, it=item: open_habit_dialog(page, it["habit"], refresh),
                                    "编辑"),
                        icon_button(
                            ACTIONS["delete"],
                            lambda e, it=item: confirm(
                                page,
                                f"删除习惯「{it['name']}」及其打卡记录？",
                                lambda: (delete_habit(it["id"]), refresh()),
                            ),
                            "删除",
                        ),
                    ],
                    spacing=10,
                ),
                padding=ft.Padding.symmetric(vertical=8, horizontal=10),
                border=ft.Border.all(1, th.DIVIDER),
                border_radius=10,
            )
        )

    body: ft.Control = (
        ft.Column(rows, spacing=8)
        if rows
        else empty("还没有习惯。先加一个「每天阅读 30 分钟」之类的小目标。")
    )

    return card(
        ft.Column(
            [
                ft.Row(
                    [
                        ft.Text(
                            f"今天已打卡 {today_done}/{len(due_items)} 个习惯"
                            if due_items else (
                                "今天没有安排打卡的习惯"
                                if items else "习惯会记录你的连续天数与周目标完成度"
                            ),
                            size=th.FONT_CAPTION,
                            color=th.TEXT_MUTED,
                            max_lines=2,
                            overflow=ft.TextOverflow.ELLIPSIS,
                            expand=True,
                        ),
                        ft.Container(expand=True),
                        primary_button("新增习惯",
                                       lambda e: open_habit_dialog(page, None, refresh),
                                       ACTIONS["add"]),
                    ]
                ),
                divider(),
                ft.Column(
                    [body, *(_archived_block(page, refresh, archived) if archived else [])],
                    scroll=ft.ScrollMode.AUTO,
                    expand=True,
                ),
            ],
            spacing=12,
            expand=True,
        ),
        expand=True,
    )
