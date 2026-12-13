"""usb_test.py — 用假"U盘"验证：插入自动上传 / 拔出保留记录 / 再插不重传"""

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

LOGS: list[str] = []
STATE = {"drives": []}


def ev(kind, data):
    if kind == "log":
        LOGS.append(f"[{data['level']}] {data['msg']}")


def fake_drives():
    return STATE["drives"]


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_for(cond, timeout=20.0, step=0.1):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(step)
    return False


def old(path: str, seconds: float = 30) -> None:
    t = time.time() - seconds
    os.utime(path, (t, t))


def main() -> int:
    agent_mod.removable_drives = fake_drives   # 打桩：把临时目录当 U 盘

    base = tempfile.mkdtemp(prefix="ss_usb_")
    usb = os.path.join(base, "USB")
    out = os.path.join(base, "recv")
    os.makedirs(os.path.join(usb, "照片"), exist_ok=True)
    psk = secrets.token_bytes(32)
    port = free_port()
    ok = True

    ctrl = Controller(out, psk, mode="direct", port=port, on_event=ev)
    ctrl.start()
    time.sleep(0.6)

    STATE["drives"] = [(usb + os.sep, "TESTUSB")]
    a = Agent([], psk, "usb-pc", host="127.0.0.1", port=port, interval=1,
              auto_usb=True, state_path=os.path.join(base, "state.json"), on_event=ev)
    a.start()
    time.sleep(1.2)
    print("1) 插入U盘日志:", any("检测到U盘" in line for line in LOGS))

    f1 = os.path.join(usb, "a.txt")
    f2 = os.path.join(usb, "照片", "b.jpg")
    open(f1, "w", encoding="utf-8").write("hello usb\n")
    open(f2, "wb").write(os.urandom(300 * 1024))
    old(f1)
    old(f2)

    got = wait_for(lambda: ctrl.recv_count >= 2, timeout=25)
    print(f"2) 自动上传: {got}（已接收 {ctrl.recv_count}）")
    ok = ok and got

    print("3) 模拟拔出")
    STATE["drives"] = []
    time.sleep(2.5)
    removed_log = any("已移除" in line for line in LOGS)
    before = ctrl.recv_count
    print("   拔出日志:", removed_log)

    print("4) 重新插入同样内容，应不重传")
    STATE["drives"] = [(usb + os.sep, "TESTUSB")]
    time.sleep(3.0)
    print(f"   接收数: {before} -> {ctrl.recv_count}（应不变）")
    ok = ok and removed_log and ctrl.recv_count == before

    print("5) U盘里新增文件，应自动传")
    f3 = os.path.join(usb, "c.txt")
    open(f3, "w", encoding="utf-8").write("new file\n")
    old(f3)
    got3 = wait_for(lambda: ctrl.recv_count >= before + 1, timeout=20)
    print("   新增上传:", got3)

    print("6) 刚写入的文件先跳过（避免传半截）")
    f4 = os.path.join(usb, "d.txt")
    open(f4, "w", encoding="utf-8").write("fresh\n")
    time.sleep(1.0)
    early = ctrl.recv_count
    settled = wait_for(lambda: ctrl.recv_count >= early + 1, timeout=15)
    print(f"   1秒内未传(接收数 {early})，2秒后传了: {settled}")
    ok = ok and got3 and settled

    a.stop()
    ctrl.stop()
    time.sleep(0.3)
    shutil.rmtree(base, ignore_errors=True)
    print("\n结果：", "通过" if ok else "失败")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
