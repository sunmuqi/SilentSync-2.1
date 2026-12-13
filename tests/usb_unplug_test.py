"""usb_unplug_test.py — 拔 U 盘时：队列里消失的文件只跳过、其它文件照传"""

import os
import secrets
import shutil
import socket
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app.agent as agent_mod                 # noqa: E402
from app.agent import Agent                   # noqa: E402
from app.controller import Controller         # noqa: E402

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


def wait_for(cond, timeout=25.0, step=0.1):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(step)
    return False


def old(path, sec=30):
    t = time.time() - sec
    os.utime(path, (t, t))


def received(out, name):
    for cur, _d, files in os.walk(out):
        if name in files:
            return True
    return False


def main() -> int:
    agent_mod.removable_drives = fake_drives

    base = tempfile.mkdtemp(prefix="ss_unplug_")
    usb = os.path.join(base, "USB")
    normal = os.path.join(base, "正常目录")
    out = os.path.join(base, "recv")
    os.makedirs(usb, exist_ok=True)
    os.makedirs(normal, exist_ok=True)
    psk = secrets.token_bytes(32)
    port = free_port()
    ok = True

    # 三个文件：U盘两个（其中一个稍后删除）+ 普通目录一个
    for name, root in (("good.txt", usb), ("gone.txt", usb), ("n1.txt", normal)):
        p = os.path.join(root, name)
        open(p, "w", encoding="utf-8").write(name + "\n")
        old(p)

    STATE["drives"] = [(usb + os.sep, "TESTUSB")]
    a = Agent([normal], psk, "unplug", host="127.0.0.1", port=port, interval=1,
              auto_usb=True, state_path=os.path.join(base, "state.json"), on_event=ev)
    a.start()
    time.sleep(3.0)   # 接收端没开，文件先排队
    queued = len(a._pending)
    print(f"1) 断开状态下已排队: {queued} 个（应 >= 3）")
    ok = ok and queued >= 3

    # 模拟"这个文件随U盘拔掉消失了"
    os.remove(os.path.join(usb, "gone.txt"))
    time.sleep(1.5)

    ctrl = Controller(out, psk, mode="direct", port=port, on_event=ev)
    ctrl.start()

    got_other = wait_for(lambda: received(out, "good.txt") and received(out, "n1.txt"), 30)
    skip_msg = [m for m in LOGS if "已消失" in m or "源文件已消失" in m]
    print(f"2) 其它文件照传: {got_other} | 跳过提示 {len(skip_msg)} 次（应 <=2）")
    print("   ", skip_msg[0] if skip_msg else "(无跳过提示)")
    ok = ok and got_other and 0 < len(skip_msg) <= 2

    print("3) 整个U盘拔出，其它目录继续")
    STATE["drives"] = []
    shutil.rmtree(usb, ignore_errors=True)
    time.sleep(1.5)
    p = os.path.join(normal, "n3.txt")
    open(p, "w", encoding="utf-8").write("after unplug\n")
    old(p)
    got_n3 = wait_for(lambda: received(out, "n3.txt"), 20)
    remove_log = [m for m in LOGS if "已移除" in m]
    print("   拔出后新增文件到达:", got_n3)
    print("   拔出日志:", remove_log[-1] if remove_log else "(无)")
    ok = ok and got_n3 and bool(remove_log)

    a.stop()
    ctrl.stop()
    time.sleep(0.3)
    shutil.rmtree(base, ignore_errors=True)
    print("\n结果：", "通过" if ok else "失败")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
