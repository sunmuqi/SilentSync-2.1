"""usb_resume_test.py — U盘传到一半拔掉，插回来后从断点续传"""

import os
import secrets
import shutil
import socket
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app.agent as agent_mod                    # noqa: E402
from app.agent import Agent                      # noqa: E402
from app.controller import Controller            # noqa: E402
from app.core import sha256_file                 # noqa: E402

LOGS: list[str] = []
STATE = {"drives": []}


def ev(kind, data):
    if kind == "log":
        LOGS.append(data["msg"])


def fake_drives():
    return STATE["drives"]


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_for(cond, timeout=60.0, step=0.1):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(step)
    return False


def part_files(out):
    found = []
    for cur, _d, files in os.walk(out):
        for fn in files:
            if fn.endswith(".part"):
                found.append(os.path.join(cur, fn))
    return found


def main() -> int:
    agent_mod.removable_drives = fake_drives

    base = tempfile.mkdtemp(prefix="ss_resume_")
    usb = os.path.join(base, "USB")
    hold = os.path.join(base, "USB_HOLD")
    out = os.path.join(base, "recv")
    os.makedirs(usb, exist_ok=True)
    psk = secrets.token_bytes(32)
    port = free_port()

    big = os.path.join(usb, "big.bin")
    blob = os.urandom(64 * 1024 * 1024)
    with open(big, "wb") as f:
        f.write(blob)
    src_sha = sha256_file(big)
    t = time.time() - 30
    os.utime(big, (t, t))

    ctrl = Controller(out, psk, mode="direct", port=port, on_event=ev)
    ctrl.start()
    time.sleep(0.5)

    STATE["drives"] = [(usb + os.sep, "TESTUSB")]
    a = Agent([], psk, "resume", host="127.0.0.1", port=port, interval=1,
              auto_usb=True, state_path=os.path.join(base, "state.json"), on_event=ev)
    a.start()

    started = wait_for(lambda: bool(part_files(out)), timeout=20)
    size_at_pull = os.path.getsize(part_files(out)[0]) if part_files(out) else 0
    print(f"1) 开始接收并已写入 {size_at_pull/1024/1024:.1f}MB: {started}")

    # 断电式中断：直接停掉发送端（相当于拔盘/断网）
    a.stop()
    time.sleep(1.0)
    left = part_files(out)
    remain = os.path.getsize(left[0]) / 1024 / 1024 if left else 0
    print(f"2) 中断后 .part 保留 {remain:.1f}MB，未重来: {bool(left)}")

    # 重新连（模拟插回U盘、重新开始）
    STATE["drives"] = [(usb + os.sep, "TESTUSB")]
    a2 = Agent([], psk, "resume", host="127.0.0.1", port=port, interval=1,
               auto_usb=True, state_path=os.path.join(base, "state.json"), on_event=ev)
    a2.start()
    done = wait_for(lambda: ctrl.recv_count >= 1, timeout=90)
    resumed = any("断点续传" in m for m in LOGS)
    final = [os.path.join(cur, fn) for cur, _d, fs in os.walk(out) for fn in fs
             if fn == "big.bin"]
    same = bool(final) and sha256_file(final[0]) == src_sha
    print(f"3) 重连后: 接收完成 {done} | 走了续传 {resumed} | 内容一致 {same}")
    print("   ", [m for m in LOGS if "续传" in m][-1:] or "(无续传日志)")

    a2.stop()
    ctrl.stop()
    time.sleep(0.3)
    ok = started and bool(left) and done and resumed and same
    shutil.rmtree(base, ignore_errors=True)
    print("\n结果：", "通过" if ok else "失败")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
