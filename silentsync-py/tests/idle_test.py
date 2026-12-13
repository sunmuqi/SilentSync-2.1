"""idle_test.py — 空闲不断线：直连空闲 70s、中继空闲 35s，之后仍能直接传

覆盖：
- 旧版本握手后有 60 秒 recv 超时（直连）→ 空闲即断
- 中继 pump 继承了 30 秒 socket 超时 → 空闲即断
"""

import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.agent import Agent            # noqa: E402
from app.controller import Controller  # noqa: E402

S_LOGS: list[str] = []
C_LOGS: list[str] = []


def sev(kind, data):
    if kind == "log":
        S_LOGS.append(data["msg"])


def cev(kind, data):
    if kind == "log":
        C_LOGS.append(data["msg"])


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_for(cond, timeout=30.0, step=0.1):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(step)
    return False


def received(out, name):
    for _c, _d, files in os.walk(out):
        if name in files:
            return True
    return False


def run_case(tag: str, relay: bool, idle: float) -> bool:
    base = tempfile.mkdtemp(prefix=f"ss_idle_{tag}_")
    share = os.path.join(base, "share")
    out = os.path.join(base, "recv")
    os.makedirs(share, exist_ok=True)
    psk = secrets.token_bytes(32)
    room = secrets.token_hex(8)
    S_LOGS.clear()
    C_LOGS.clear()

    proc = None
    try:
        if relay:
            rport = free_port()
            proc = subprocess.Popen(
                [sys.executable, os.path.join(ROOT, "relay_server.py"), "--port", str(rport)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1.2)
            ctrl = Controller(out, psk, mode="relay", relay_host="127.0.0.1",
                              relay_port=rport, room=room, on_event=cev)
            ag = Agent([share], psk, f"idle-{tag}", mode="relay", relay_host="127.0.0.1",
                       relay_port=rport, room=room, interval=1,
                       state_path=os.path.join(base, "state.json"), on_event=sev)
        else:
            port = free_port()
            ctrl = Controller(out, psk, mode="direct", port=port, on_event=cev)
            ag = Agent([share], psk, f"idle-{tag}", host="127.0.0.1", port=port, interval=1,
                       state_path=os.path.join(base, "state.json"), on_event=sev)

        ctrl.start()
        time.sleep(0.6)
        ag.start()
        open(os.path.join(share, "first.txt"), "w").write("1")
        if not wait_for(lambda: received(out, "first.txt"), 25):
            print(f"   [{tag}] 首个文件没传成功")
            return False

        connects_before = sum(1 for m in S_LOGS if "已连接接收端" in m)
        print(f"   [{tag}] 空闲 {idle:.0f}s …")
        time.sleep(idle)

        open(os.path.join(share, "after_idle.txt"), "w").write("2")
        ok = wait_for(lambda: received(out, "after_idle.txt"), 30)
        connects_after = sum(1 for m in S_LOGS if "已连接接收端" in m)
        print(f"   [{tag}] 空闲后仍能传: {ok} | 重连次数: {connects_after - connects_before}")
        ag.stop()
        ctrl.stop()
        return ok and connects_after == connects_before
    finally:
        if proc:
            proc.terminate()
        time.sleep(0.4)
        shutil.rmtree(base, ignore_errors=True)


def main() -> int:
    print("1) 直连空闲 70 秒（旧版 60s 就断）")
    a = run_case("direct", relay=False, idle=70)
    print("2) 中继空闲 35 秒（旧版 30s 就断）")
    b = run_case("relay", relay=True, idle=35)
    print("\n结果：", "通过" if (a and b) else "失败")
    return 0 if (a and b) else 1


if __name__ == "__main__":
    raise SystemExit(main())
