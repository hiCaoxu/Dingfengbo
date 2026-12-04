"""打包后的 exe 首次运行才在桌面放快捷方式。源码运行不放。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from app.services import system_integration


class ShortcutDecisionTests(unittest.TestCase):
    def test_source_run_does_not_create(self) -> None:
        self.assertFalse(
            system_integration.should_create_desktop_shortcut(
                frozen=False,
                platform_name="win32",
                recorded_exe="",
                current_exe=r"C:\app\定风波.exe",
            )
        )

    def test_same_exe_is_not_created_again(self) -> None:
        path = r"C:\app\定风波.exe"
        self.assertFalse(
            system_integration.should_create_desktop_shortcut(
                frozen=True,
                platform_name="win32",
                recorded_exe=path.upper(),
                current_exe=path,
            )
        )

    def test_new_folder_creates_again(self) -> None:
        self.assertTrue(
            system_integration.should_create_desktop_shortcut(
                frozen=True,
                platform_name="win32",
                recorded_exe=r"C:\old\定风波.exe",
                current_exe=r"D:\new\定风波.exe",
            )
        )

    def test_non_windows_does_not_create(self) -> None:
        self.assertFalse(
            system_integration.should_create_desktop_shortcut(
                frozen=True,
                platform_name="linux",
                recorded_exe="",
                current_exe="/opt/定风波",
            )
        )


@unittest.skipUnless(sys.platform == "win32", "快捷方式只在 Windows 上创建")
class ShortcutFileTests(unittest.TestCase):
    def test_writes_lnk_in_the_given_folder(self) -> None:
        import tempfile

        target = Path(sys.executable)
        with tempfile.TemporaryDirectory() as folder:
            lnk = Path(folder) / "定风波.lnk"
            self.assertTrue(system_integration.create_shortcut(lnk, target))
            self.assertTrue(lnk.is_file())
            self.assertGreater(lnk.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
