"""系统集成：开机自启（注册表 Run 项）与可选的系统托盘。

托盘依赖 ``pystray``：未安装时优雅降级为「关闭时最小化到任务栏」，
不影响应用启动；安装后关闭窗口会收入托盘，双击托盘图标恢复。
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APP_NAME = "Dingfengbo"


def autostart_supported() -> bool:
    return sys.platform == "win32"


def _launch_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    main_py = Path(__file__).resolve().parents[2] / "main.py"
    executable = Path(sys.executable)
    windowed = executable.with_name("pythonw.exe")
    if windowed.exists():
        executable = windowed
    return f'"{executable}" "{main_py}"'


def is_autostart_enabled() -> bool:
    if not autostart_supported():
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, _APP_NAME)
            return bool(str(value).strip())
    except FileNotFoundError as exc:
        logger.debug("is_autostart_enabled：忽略 %s", type(exc).__name__)
        return False
    except OSError:
        logger.debug("读取开机自启设置失败", exc_info=True)
        return False


def set_autostart(enabled: bool) -> tuple[bool, str]:
    """写入/删除开机自启项，返回（是否成功, 提示文案）。"""
    if not autostart_supported():
        return False, "开机自启仅支持 Windows"
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                winreg.SetValueEx(key, _APP_NAME, 0, winreg.REG_SZ, _launch_command())
                return True, "已设置开机自启"
            try:
                winreg.DeleteValue(key, _APP_NAME)
            except FileNotFoundError as exc:
                logger.debug("set_autostart：忽略 %s", type(exc).__name__)
                pass
            return True, "已关闭开机自启"
    except OSError as exc:
        logger.warning("设置开机自启失败：%s", exc)
        return False, f"设置失败：{exc}"


# ------------------------------------------------------------------ 托盘


def tray_available() -> bool:
    try:
        import pystray  # noqa: F401
        from PIL import Image  # noqa: F401
    except Exception as exc:
        logger.info("托盘不可用，关闭窗口将直接退出：%s", type(exc).__name__)
        return False
    return True


_tray_icon = None
_tray_thread: threading.Thread | None = None
# pystray 的 run() 在 setup 阶段抛错（无 explorer/权限/无图标）时线程会直接退出。
# 必须把"线程已启动"和"真的跑起来了"区分开，否则主窗口会被隐藏且再也叫不回来。
_tray_failed = threading.Event()
# 托盘就绪：pystray 的 run(setup=...) 在图标真正可用时回调。没有这个信号时，
# 成功路径也只能靠「等满超时仍没失败」推断，每次关窗口都要白等一截。
_tray_ready = threading.Event()


def _icon_image():
    from PIL import Image, ImageDraw

    path = None
    try:
        from ..branding import logo_path

        path = logo_path()
    except Exception:
        logger.debug("读取应用标志失败", exc_info=True)
    if path is not None and path.is_file():
        image = Image.open(path).convert("RGBA")
        return image.resize((64, 64), Image.Resampling.LANCZOS)
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((6, 6, 58, 58), fill=(74, 124, 89, 255))
    draw.text((22, 18), "定", fill=(255, 255, 255, 255))
    return image


def start_tray(page, on_quit=None) -> bool:
    """启动托盘图标；已启动或依赖缺失返回 False。"""
    global _tray_icon, _tray_thread
    if _tray_icon is not None or not tray_available():
        return False
    _tray_failed.clear()
    _tray_ready.clear()
    try:
        import pystray
    except Exception:
        logger.info("pystray 不可用，跳过托盘")
        return False

    def show_window(icon=None, item=None):
        _schedule(lambda: _show(page))

    def sync_now(icon=None, item=None):
        _schedule(lambda: _sync(page))

    def quit_app(icon=None, item=None):
        if _tray_icon is not None:
            _tray_icon.stop()
        if on_quit is not None:
            _schedule(on_quit)

    menu = pystray.Menu(
        pystray.MenuItem("显示主窗口", show_window, default=True),
        pystray.MenuItem("立即同步", sync_now),
        pystray.MenuItem("退出", quit_app),
    )
    try:
        _tray_icon = pystray.Icon(_APP_NAME, _icon_image(), "定风波 · 个人工作台", menu)
    except Exception:
        logger.exception("创建托盘图标失败")
        _tray_icon = None
        return False

    def run() -> None:
        global _tray_icon
        try:
            _tray_icon.run(setup=lambda _icon: _tray_ready.set())
        except Exception:
            logger.exception("托盘线程异常")
            _tray_failed.set()
            _tray_icon = None
            # 窗口可能已经被隐藏：尽力把主窗口恢复出来，别让用户只能杀进程。
            try:
                _schedule(lambda: _show(page))
            except Exception:
                logger.debug("托盘失败后恢复窗口失败", exc_info=True)

    _tray_thread = threading.Thread(target=run, name="dingfengbo-tray", daemon=True)
    _tray_thread.start()
    return True


def tray_running(wait: float = 0.0) -> bool:
    """托盘是否真的可用。

    ``wait`` > 0 时最多等这么久，等到「就绪」或「失败」任一发生就返回——旧实现
    只在失败时被唤醒，成功路径每次都要白等满整个超时。
    """
    if _tray_icon is None:
        return False
    if wait > 0:
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if _tray_failed.is_set():
                return False
            if _tray_ready.is_set():
                return True
            time.sleep(0.02)
    return _tray_icon is not None and not _tray_failed.is_set() and (
        _tray_ready.is_set() or wait <= 0
    )


def stop_tray() -> None:
    global _tray_icon
    if _tray_icon is not None:
        try:
            _tray_icon.stop()
        except Exception:
            logger.debug("停止托盘失败", exc_info=True)
        _tray_icon = None


_loop = None


def bind_loop(loop) -> None:
    """由 UI 启动时注入 asyncio 事件循环，供托盘线程回主线程。"""
    global _loop
    _loop = loop


def _schedule(action) -> None:
    """从托盘线程回到 Flet 事件循环执行 UI 操作。"""
    import asyncio
    import inspect

    if _loop is None:
        logger.debug("事件循环未注入，忽略托盘操作")
        return
    try:
        result = action()
        if inspect.isawaitable(result):
            asyncio.run_coroutine_threadsafe(result, _loop)
    except Exception:
        logger.debug("托盘操作调度失败", exc_info=True)


async def _show(page) -> None:
    try:
        page.window.skip_task_bar = False
        page.window.visible = True
        page.window.to_front()
        page.update()
    except Exception:
        logger.debug("显示窗口失败", exc_info=True)


async def _sync(page) -> None:
    """托盘「立即同步」：网络请求必须在后台线程，协程里同步调用会冻结整个 UI。"""
    from .sync import sync_client

    def worker() -> None:
        try:
            sync_client.sync_once()
        except Exception:
            logger.exception("托盘同步失败")
            return

        async def apply() -> None:
            try:
                page.update()
            except Exception:
                logger.debug("托盘同步后刷新页面失败", exc_info=True)

        try:
            page.run_task(apply)
        except Exception:
            logger.debug("托盘同步结果回 UI 线程失败", exc_info=True)

    page.run_thread(worker)


# ------------------------------------------------------------------ 桌面快捷方式


def should_create_desktop_shortcut(
    *,
    frozen: bool,
    platform_name: str,
    recorded_exe: str,
    current_exe: str,
) -> bool:
    """打包后的 Windows 程序，且这个 exe 路径还没创建过快捷方式。

    源码运行 ``python main.py`` 不创建。同一路径只做一次：用户删掉快捷方式后
    不会每次启动都加回来。换了文件夹（路径变了）会再做一次，并覆盖同名快捷方式。
    """
    if not frozen or platform_name != "win32":
        return False
    if not current_exe:
        return False
    return os.path.normcase(recorded_exe) != os.path.normcase(current_exe)


def desktop_directory() -> Path | None:
    """当前用户桌面。注册表里的路径能跟上 OneDrive 重定向，失败再退回用户目录下的 Desktop。"""
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as key:
            raw, _ = winreg.QueryValueEx(key, "Desktop")
        path = Path(os.path.expandvars(str(raw)))
        if path.is_dir():
            return path
    except OSError:
        logger.debug("读取桌面目录失败", exc_info=True)
    fallback = Path.home() / "Desktop"
    return fallback if fallback.is_dir() else None


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def create_shortcut(lnk: Path, target: Path) -> bool:
    """写一个指向 target 的 .lnk。工作目录必须是 exe 所在文件夹，否则找不到旁边的 _internal。"""
    if sys.platform != "win32":
        return False
    if not target.is_file():
        logger.warning("快捷方式目标不存在：%s", target)
        return False
    script = "\n".join(
        [
            "$ws = New-Object -ComObject WScript.Shell",
            f"$sc = $ws.CreateShortcut({_ps_quote(str(lnk))})",
            f"$sc.TargetPath = {_ps_quote(str(target))}",
            f"$sc.WorkingDirectory = {_ps_quote(str(target.parent))}",
            f"$sc.IconLocation = {_ps_quote(str(target) + ',0')}",
            "$sc.WindowStyle = 1",
            "$sc.Description = '定风波'",
            "$sc.Save()",
        ]
    )
    path: Path | None = None
    completed = None
    try:
        handle = tempfile.NamedTemporaryFile(suffix=".ps1", delete=False)
        path = Path(handle.name)
        handle.close()
        # PowerShell 5.1 默认用系统 ANSI 读无 BOM 的脚本，中文路径会写错。
        path.write_text(script, encoding="utf-8-sig")
        completed = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(path),
            ],
            check=False,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("创建桌面快捷方式失败：%s", exc)
        return False
    finally:
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.debug("删除快捷方式脚本失败", exc_info=True)
    if completed is None or completed.returncode != 0 or not lnk.is_file():
        detail = ""
        if completed is not None and completed.stderr:
            detail = completed.stderr.decode("utf-8", "replace")[:300]
        code = completed.returncode if completed is not None else "none"
        logger.warning("创建桌面快捷方式失败（exit %s）：%s", code, detail)
        return False
    return True


def ensure_desktop_shortcut() -> None:
    """启动时调用。失败只记日志，不影响进主界面。"""
    try:
        _ensure_desktop_shortcut()
    except Exception:
        logger.exception("创建桌面快捷方式失败")


def _ensure_desktop_shortcut() -> None:
    from ..config import load_settings, save_settings

    frozen = bool(getattr(sys, "frozen", False))
    current = str(Path(sys.executable).resolve()) if frozen else ""
    recorded = str(load_settings().get("desktop_shortcut_exe") or "")
    if not should_create_desktop_shortcut(
        frozen=frozen,
        platform_name=sys.platform,
        recorded_exe=recorded,
        current_exe=current,
    ):
        return
    desktop = desktop_directory()
    if desktop is None:
        logger.warning("找不到桌面目录，跳过快捷方式")
        return
    if not create_shortcut(desktop / "定风波.lnk", Path(current)):
        return
    settings = load_settings()
    settings["desktop_shortcut_exe"] = current
    save_settings(settings)
    logger.info("已创建桌面快捷方式")
