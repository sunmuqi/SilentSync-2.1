"""gui_live.py — 在进程内启动真实 GUI，自动点“开始接收”，再由无界面发送端推送文件

用于验证：界面状态灯、日志、进度条、计数是否随真实传输更新。
"""

import json
import os
import secrets
import shutil
import socket
import sys
import tempfile
import time
import tkinter as tk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.agent import Agent      # noqa: E402
from app.gui import App          # noqa: E402
from tests.shot import capture   # noqa: E402


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def main() -> int:
    base = tempfile.mkdtemp(prefix="ss_gui_")
    share = os.path.join(base, "share")
    out = os.path.join(base, "recv")
    os.makedirs(share, exist_ok=True)
    with open(os.path.join(share, "报告.txt"), "w", encoding="utf-8") as f:
        f.write("GUI 联动测试文件\n")
    with open(os.path.join(share, "data.bin"), "wb") as f:
        f.write(os.urandom(900 * 1024))

    psk = secrets.token_hex(32)
    port = free_port()
    cfg_path = os.path.join(ROOT, "config.json")
    json.dump({
        "mode": "recv", "link": "direct", "lport": str(port), "out": out,
        "psk": psk, "rhost": "", "room": secrets.token_hex(8),
        "host": "127.0.0.1", "port": "45800", "dirs": [share],
        "auto_start": False,
    }, open(cfg_path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    root = tk.Tk()
    app = App(root)
    agent_box = {}

    def start_sender():
        a = Agent([share], bytes.fromhex(psk), "gui-test", mode="direct",
                  host="127.0.0.1", port=port, interval=1,
                  on_event=lambda k, d: None)
        a.start()
        agent_box["a"] = a

    def snap():
        try:
            capture(root.winfo_id(), os.path.join(ROOT, "tests", "shot_live.png"))
            print("已截图：tests/shot_live.png")
        except Exception as exc:  # noqa: BLE001
            print("截图失败：", exc)

    def finish():
        if "a" in agent_box:
            agent_box["a"].stop()
        app._quit_app()

    root.after(800, app._start)      # 点“开始接收”
    root.after(2500, start_sender)   # 发送端开始推文件
    root.after(9500, snap)           # 传输完成后截图
    root.after(11000, finish)

    root.mainloop()

    got = []
    for cur, _d, files in os.walk(out):
        got.extend(files)
    print("接收目录文件：", got)
    shutil.rmtree(base, ignore_errors=True)

    ok = len(got) == 2
    print("结果：", "通过" if ok else "失败")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
