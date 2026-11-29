"""桌面便签：独立小窗，置顶显示当天的任务和习惯。"""

from __future__ import annotations

import atexit
import ctypes
import logging
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import flet as ft

from .. import theme as th
from ..config import DATA_DIR, LOGS_DIR, load_settings, save_settings
from ..db.session import init_db
from ..logging_setup import setup_logging
from ..services.dates import weekday_cn
from ..services.habits import check_in
from ..services.today_board import today_board
from .todo import toggle as toggle_todo

logger = logging.getLogger(__name__)

_TITLE = "今日 · 定风波"
_PID_PATH = DATA_DIR / "sticky.pid"
_NOTE = "#FFF6D8"
_INK = "#3E3428"
_MUTED = "#8A7B62"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def sticky_running() -> bool:
    try:
        pid = int(_PID_PATH.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    if _pid_alive(pid):
        return True
    _PID_PATH.unlink(missing_ok=True)
    return False


def _remember_pid() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    _PID_PATH.write_text(str(os.getpid()), encoding="utf-8")

    def _forget() -> None:
        try:
            current = int(_PID_PATH.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return
        if current == os.getpid():
            _PID_PATH.unlink(missing_ok=True)

    atexit.register(_forget)


def _focus_existing() -> None:
    if sys.platform != "win32":
        return
    hwnd = ctypes.windll.user32.FindWindowW(None, _TITLE)
    if not hwnd:
        return
    ctypes.windll.user32.ShowWindow(hwnd, 9)
    ctypes.windll.user32.SetForegroundWindow(hwnd)


def _command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--sticky"]
    root = Path(__file__).resolve().parents[2]
    return [sys.executable, str(root / "main.py"), "--sticky"]


def open_sticky() -> str:
    """打开便签。已经开着就把它带到前面，返回 already 或 started。"""
    if sticky_running():
        _focus_existing()
        return "already"
    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(_command(), creationflags=flags)
    return "started"


def _save_geometry(page: ft.Page) -> None:
    window = page.window
    try:
        left, top = int(window.left or 0), int(window.top or 0)
        width, height = int(window.width or 0), int(window.height or 0)
    except (TypeError, ValueError):
        return
    if width < 200 or height < 160:
        return
    save_settings(
        {
            "sticky_left": left,
            "sticky_top": top,
            "sticky_width": width,
            "sticky_height": height,
        }
    )


def run_sticky() -> None:
    setup_logging(LOGS_DIR)
    init_db()
    _remember_pid()
    if hasattr(ft, "run"):
        ft.run(_main)
    else:
        ft.app(target=_main)


def _main(page: ft.Page) -> None:
    settings = load_settings()
    th.set_mode(settings.get("theme_mode", "light"))
    th.apply_fonts()
    page.title = _TITLE
    page.padding = 12
    page.spacing = 8
    page.bgcolor = _NOTE
    page.window.width = int(settings.get("sticky_width") or 300)
    page.window.height = int(settings.get("sticky_height") or 460)
    page.window.min_width = 240
    page.window.min_height = 200
    page.window.always_on_top = True
    page.window.title_bar_hidden = True
    page.window.maximizable = False
    page.window.resizable = True
    page.window.bgcolor = _NOTE
    left = settings.get("sticky_left")
    top = settings.get("sticky_top")
    if isinstance(left, (int, float)) and isinstance(top, (int, float)):
        page.window.left = int(left)
        page.window.top = int(top)

    def render(_=None) -> None:
        board = today_board()
        day = board["date"]
        page.controls.clear()
        page.add(_view(page, board, day, render))
        page.update()

    def on_window(event: ft.WindowEvent) -> None:
        if event.type in (ft.WindowEventType.MOVED, ft.WindowEventType.RESIZED):
            _save_geometry(page)
        elif event.type == ft.WindowEventType.FOCUS:
            render()

    page.window.on_event = on_window
    render()


def _view(page: ft.Page, board: dict, day: date, render) -> ft.Control:
    header = ft.WindowDragArea(
        content=ft.Row(
            [
                ft.Text(
                    f"{day.month}月{day.day}日 {weekday_cn(day)}",
                    size=16,
                    weight="bold",
                    color=_INK,
                    expand=True,
                ),
                ft.TextButton(
                    "关闭",
                    style=ft.ButtonStyle(color=_MUTED),
                    on_click=lambda e: page.window.close(),
                ),
            ],
            spacing=4,
        ),
        maximizable=False,
    )
    body: list[ft.Control] = [header]
    tasks = board["tasks"]
    habits = board["habits"]
    if not tasks and not habits:
        body.append(ft.Text("今天没有任务，也没有要打卡的习惯。", size=13, color=_MUTED))
    if tasks:
        body.append(ft.Text("任务", size=12, color=_MUTED, weight="bold"))
        body.extend(_task_row(page, item, render) for item in tasks)
    if habits:
        body.append(ft.Text("习惯", size=12, color=_MUTED, weight="bold"))
        body.extend(_habit_row(item, render) for item in habits)
    return ft.Column(body, spacing=6, scroll=ft.ScrollMode.AUTO, expand=True)


def _task_row(page: ft.Page, item: dict, render) -> ft.Control:
    title = item["title"]
    if item["due_time"]:
        title = f"{item['due_time']}  {title}"

    def flip(_) -> None:
        toggle_todo(page, item["id"], render)

    return _check_row(title, item["done"], flip)


def _habit_row(item: dict, render) -> ft.Control:
    def flip(_) -> None:
        check_in(item["id"], date.today(), not item["done"])
        render()

    return _check_row(item["name"], item["done"], flip)


def _check_row(title: str, done: bool, flip) -> ft.Control:
    return ft.Row(
        [
            ft.Checkbox(value=done, on_change=flip),
            ft.Text(
                title,
                size=13,
                color=_MUTED if done else _INK,
                expand=True,
                max_lines=2,
                overflow=ft.TextOverflow.ELLIPSIS,
                style=ft.TextStyle(
                    decoration=ft.TextDecoration.LINE_THROUGH if done else None,
                    decoration_color=_MUTED,
                ),
            ),
        ],
        spacing=4,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )
