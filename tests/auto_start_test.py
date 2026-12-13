"""auto_start_test.py — 验证「启动后自动开始」以及静默失败不弹窗"""

import json
import os
import secrets
import socket
import sys
import tempfile
import tkinter as tk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import autostart   # noqa: E402
from app.gui import App, CONF_PATH  # noqa: E402


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def write_cfg(cfg: dict) -> None:
    json.dump(cfg, open(CONF_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def run_case(cfg: dict) -> tuple[App, tk.Tk]:
    write_cfg(cfg)
    root = tk.Tk()
    app = App(root)
    return app, root


def main() -> int:
    original = autostart.is_enabled()
    out = tempfile.mkdtemp(prefix="ss_auto_")
    ok = True

    print("1) 接收端：启动即自动监听")
    app, root = run_case({
        "mode": "recv", "link": "direct", "lport": str(free_port()), "out": out,
        "psk": secrets.token_hex(32), "rhost": "", "room": secrets.token_hex(8),
        "host": "", "port": "45800", "dirs": [], "auto_start": True,
        "autostart": False,
    })
    root.after(2200, root.quit)
    root.mainloop()
    print("   running:", app.running, "| worker:", type(app.worker).__name__)
    print("   日志含自动开始:", "自动开始" in app.log.get("1.0", "end"))
    ok = ok and app.running and type(app.worker).__name__ == "Controller"
    app._quit_app()

    print("2) 发送端：配置不全时静默失败（不弹模态框）")
    app2, root2 = run_case({
        "mode": "send", "link": "direct", "host": "", "port": "45800",
        "dirs": [out], "psk": secrets.token_hex(32), "rhost": "", "room": "",
        "out": out, "lport": "45800", "auto_start": True, "autostart": False,
    })
    root2.after(2200, root2.quit)
    root2.mainloop()
    text = app2.log.get("1.0", "end")
    print("   running:", app2.running)
    print("   日志含缺少地址:", "缺少地址" in text)
    ok = ok and (not app2.running) and ("缺少地址" in text)
    app2._quit_app()

    print("3) 取消勾选后不自动开始")
    app3, root3 = run_case({
        "mode": "recv", "link": "direct", "lport": str(free_port()), "out": out,
        "psk": secrets.token_hex(32), "rhost": "", "room": secrets.token_hex(8),
        "host": "", "port": "45800", "dirs": [], "auto_start": False,
        "autostart": False,
    })
    root3.after(2200, root3.quit)
    root3.mainloop()
    print("   running:", app3.running)
    ok = ok and not app3.running
    app3._quit_app()

    autostart.set_enabled(original)
    for f in (CONF_PATH,):
        try:
            os.remove(f)
        except OSError:
            pass
    print("\n结果：", "通过" if ok else "失败")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
