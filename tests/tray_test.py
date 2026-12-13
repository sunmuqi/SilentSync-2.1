"""tray_test.py — 验证托盘、隐藏/恢复、开机自启开关（真实注册表）"""

import os
import sys
import time
import tkinter as tk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import autostart          # noqa: E402
from app.gui import App            # noqa: E402


def main() -> int:
    ok = True
    original = autostart.is_enabled()

    print("=" * 46)
    print("1) 开机自启写入/关闭")
    before = original
    print("   初始状态:", before)
    assert autostart.set_enabled(True), "写入失败"
    on = autostart.is_enabled()
    val = autostart.current_value()
    print("   写入后:", on)
    print("   注册表值:", val)
    ok = ok and on and val and "--minimized" in val
    assert autostart.set_enabled(False), "删除失败"
    off = autostart.is_enabled()
    print("   关闭后:", off)
    ok = ok and not off
    autostart.set_enabled(before)   # 还原

    print("=" * 46)
    print("2) 托盘图标 + 隐藏到托盘 + 恢复")
    root = tk.Tk()
    app = App(root)
    root.update()
    time.sleep(1.0)
    print("   托盘对象:", type(app.tray).__name__ if app.tray else "None")
    print("   托盘可见:", getattr(getattr(app, "tray", None), "_started", False))
    ok = ok and app.tray is not None

    root.after(600, app._hide_to_tray)
    root.after(1800, app._show_window)
    root.after(2600, app._quit_app)
    root.mainloop()
    print("   隐藏/恢复/退出流程执行完毕")
    autostart.set_enabled(original)   # 测试可能触发首次运行自动登记，最后还原
    print("   已还原自启状态:", autostart.is_enabled())
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
