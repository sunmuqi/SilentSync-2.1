"""tray.py — 系统托盘图标与菜单（pystray）

菜单里的动作一律通过 App 提供的回调切回 Tk 主线程执行，避免跨线程操作界面。
"""

from __future__ import annotations

import threading
from typing import Callable

import pystray
from PIL import Image, ImageDraw

ACCENT = (37, 99, 235, 255)


def make_icon(size: int = 64) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((3, 3, size - 4, size - 4), radius=15, fill=ACCENT)

    w = float(size)
    bar = max(3, size // 10)
    # 向上箭头
    d.line((w * 0.32, w * 0.66, w * 0.32, w * 0.34), fill="white", width=bar)
    d.polygon([(w * 0.32, w * 0.20), (w * 0.20, w * 0.38), (w * 0.44, w * 0.38)], fill="white")
    # 向下箭头
    d.line((w * 0.63, w * 0.34, w * 0.63, w * 0.66), fill="white", width=bar)
    d.polygon([(w * 0.63, w * 0.80), (w * 0.51, w * 0.62), (w * 0.75, w * 0.62)], fill="white")
    return img


class TrayIcon:
    """托盘封装：菜单每次弹出前按当前状态重建，保证勾选状态正确。"""

    def __init__(self, state: Callable[[], dict], actions: dict[str, Callable[[], None]],
                 title: str = "SilentSync") -> None:
        self._state = state
        self._actions = actions
        self._title = title
        self._icon = pystray.Icon("SilentSync", make_icon(), title, self._build_menu())
        self._started = False

    # ---------- 菜单 ----------
    def _run(self, name: str):
        def handler(icon=None, item=None):
            fn = self._actions.get(name)
            if fn:
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass
        return handler

    def _build_menu(self) -> pystray.Menu:
        st = self._state()
        items: list = [
            pystray.MenuItem("显示主窗口", self._run("show"), default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(st.get("task_label", "开始"), self._run("toggle_task")),
        ]
        if st.get("pausable"):
            items.append(pystray.MenuItem(
                "暂停同步", self._run("toggle_pause"),
                checked=lambda item: bool(self._state().get("paused"))))
        items.extend([
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "开机自启", self._run("toggle_autostart"),
                checked=lambda item: bool(self._state().get("autostart"))),
            pystray.MenuItem("打开保存目录", self._run("open_dir")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(f"退出 {self._title}", self._run("quit")),
        ])
        return pystray.Menu(*items)

    # ---------- 生命周期 ----------
    def start(self) -> None:
        if self._started:
            return
        try:
            self._icon.run_detached()
            self._started = True
        except Exception:  # noqa: BLE001  托盘创建失败不应影响主功能
            threading.Thread(target=self._safe_run, daemon=True).start()

    def _safe_run(self) -> None:
        try:
            self._icon.run()
        except Exception:  # noqa: BLE001
            pass

    def refresh(self) -> None:
        if not self._started:
            return
        try:
            self._icon.menu = self._build_menu()
            self._icon.update_menu()
        except Exception:  # noqa: BLE001
            pass

    def set_tooltip(self, text: str) -> None:
        try:
            self._icon.title = text
        except Exception:  # noqa: BLE001
            pass

    def notify(self, message: str, title: str = "SilentSync") -> None:
        try:
            self._icon.notify(message, title)
        except Exception:  # noqa: BLE001
            pass

    def stop(self) -> None:
        try:
            self._icon.stop()
        except Exception:  # noqa: BLE001
            pass
        self._started = False
