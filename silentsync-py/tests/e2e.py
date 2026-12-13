"""e2e.py — 端到端自测（不启动 GUI）

    python tests/e2e.py direct     # 直连
    python tests/e2e.py relay      # 经中继
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.agent import Agent          # noqa: E402
from app.controller import Controller  # noqa: E402


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def build_fixture(base: str) -> list[tuple[str, str]]:
    share = os.path.join(base, "share")
    os.makedirs(os.path.join(share, "sub"), exist_ok=True)
    a = os.path.join(share, "hello.txt")
    with open(a, "w", encoding="utf-8") as f:
        f.write("hello silentsync 2.0\n")
    b = os.path.join(share, "sub", "blob.bin")
    with open(b, "wb") as f:
        f.write(os.urandom(700 * 1024))
    return [(a, "hello.txt"), (b, "blob.bin")]


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "direct"
    base = tempfile.mkdtemp(prefix="ss_e2e_")
    out = os.path.join(base, "recv")
    files = build_fixture(base)
    psk = os.urandom(32)
    room = os.urandom(8).hex()

    logs: list[str] = []

    def on_event(kind: str, data: dict) -> None:
        if kind == "log":
            logs.append(f"[{data['level']}] {data['msg']}")
        elif kind == "file":
            logs.append(f"[file] {data['name']} {data['size']}")

    relay_proc = None
    relay_port = free_port()
    try:
        if mode == "relay":
            relay_proc = subprocess.Popen(
                [sys.executable, os.path.join(ROOT, "relay_server.py"), "--port", str(relay_port)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            time.sleep(1.2)
            ctrl = Controller(out, psk, mode="relay", relay_host="127.0.0.1",
                              relay_port=relay_port, room=room, on_event=on_event)
            agent = Agent([os.path.join(base, "share")], psk, "e2e-pc", mode="relay",
                          relay_host="127.0.0.1", relay_port=relay_port, room=room,
                          interval=1, on_event=on_event)
        else:
            port = free_port()
            ctrl = Controller(out, psk, mode="direct", port=port, on_event=on_event)
            agent = Agent([os.path.join(base, "share")], psk, "e2e-pc", mode="direct",
                          host="127.0.0.1", port=port, interval=1, on_event=on_event)

        ctrl.start()
        time.sleep(0.8)
        agent.start()

        deadline = time.time() + 30
        while time.time() < deadline and ctrl.recv_count < len(files):
            time.sleep(0.3)

        agent.stop()
        ctrl.stop()
        time.sleep(0.5)

        ok = True
        for src, name in files:
            found = None
            for cur, _d, fs in os.walk(out):
                if name in fs:
                    found = os.path.join(cur, name)
            if not found:
                print(f"  [x] 缺失 {name}")
                ok = False
                continue
            same = open(src, "rb").read() == open(found, "rb").read()
            print(f"  {'[ok]' if same else '[x]'} {name} -> {found}")
            ok = ok and same

        print(f"\n接收数量：{ctrl.recv_count}/{len(files)}")
        for line in logs[-12:]:
            print("   ", line)
        print("\n结果：", "通过" if ok and ctrl.recv_count == len(files) else "失败")
        return 0 if ok and ctrl.recv_count == len(files) else 1
    finally:
        if relay_proc:
            relay_proc.terminate()
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
