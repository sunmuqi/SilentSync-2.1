"""incremental_test.py — 验证三件事

1) 重启后不重传（同步记录持久化）
2) 断点续传（.part 保留 + resume 偏移）
3) 扫到即传的延迟（1 秒间隔下的端到端时延）
"""

import os
import secrets
import shutil
import socket
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.agent import Agent                       # noqa: E402
from app.controller import Controller             # noqa: E402
from app.core import Channel, sha256_file         # noqa: E402
from app.transport import connect_direct          # noqa: E402

LOGS: list[str] = []


def ev(kind, data):
    if kind == "log":
        LOGS.append(f"[{data['level']}] {data['msg']}")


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


def main() -> int:
    base = tempfile.mkdtemp(prefix="ss_inc_")
    share = os.path.join(base, "share")
    out = os.path.join(base, "recv")
    os.makedirs(share, exist_ok=True)
    psk = secrets.token_bytes(32)
    port = free_port()
    ok = True

    ctrl = Controller(out, psk, mode="direct", port=port, on_event=ev)
    ctrl.start()
    time.sleep(0.6)

    print("=" * 46)
    print("1) 重启后不重传")
    state = os.path.join(base, "state.json")
    with open(os.path.join(share, "a.txt"), "w", encoding="utf-8") as f:
        f.write("hello\n")

    a1 = Agent([share], psk, "t1", host="127.0.0.1", port=port, interval=1,
               state_path=state, on_event=ev)
    a1.start()
    wait_for(lambda: ctrl.recv_count >= 1)
    a1.stop()
    time.sleep(0.6)
    first = ctrl.recv_count
    print(f"   首轮接收: {first}")

    a2 = Agent([share], psk, "t1", host="127.0.0.1", port=port, interval=1,
               state_path=state, on_event=ev)
    a2.start()
    time.sleep(3.0)
    second = ctrl.recv_count
    a2.stop()
    print(f"   重启后再接收: {second}（应等于首轮）")
    ok = ok and first >= 1 and second == first

    print("=" * 46)
    print("2) 断点续传")
    big = os.path.join(share, "big.bin")
    blob = os.urandom(3 * 1024 * 1024)
    with open(big, "wb") as f:
        f.write(blob)
    sha = sha256_file(big)
    size = len(blob)

    # 手工模拟"传到一半断线"
    sock = connect_direct("127.0.0.1", port)
    ch = Channel(sock)
    from app.core import client_handshake
    client_handshake(ch, psk, "manual")
    ch.send({"t": "file_begin", "path": "share/big.bin", "size": size, "sha": sha})
    ch.recv()
    for i in range(0, 1024 * 1024, 64 * 1024):
        ch.send({"t": "chunk", "n": 65536}, blob[i:i + 65536])
    ch.close()
    time.sleep(0.8)

    part = None
    for cur, _d, files in os.walk(out):
        for fn in files:
            if fn.endswith(".part"):
                part = os.path.join(cur, fn)
    print("   断线后残留 .part:", bool(part),
          os.path.getsize(part) if part else 0)

    state2 = os.path.join(base, "state2.json")
    a3 = Agent([share], psk, "t1", host="127.0.0.1", port=port, interval=1,
               state_path=state2, on_event=ev)
    a3.start()
    got = wait_for(lambda: ctrl.recv_count >= first + 2, timeout=30)
    a3.stop()
    resumed = any("断点续传" in line for line in LOGS)
    final = None
    for cur, _d, files in os.walk(out):
        for fn in files:
            if fn == "big.bin":
                final = os.path.join(cur, fn)
    same = bool(final) and sha256_file(final) == sha
    print("   续传日志:", resumed, "| 完成:", got, "| 内容一致:", same)
    ok = ok and bool(part) and resumed and got and same

    print("=" * 46)
    print("3) 扫到即传的延迟")
    state3 = os.path.join(base, "state3.json")
    a4 = Agent([share], psk, "t1", host="127.0.0.1", port=port, interval=1,
               state_path=state3, on_event=ev)
    a4.start()
    time.sleep(1.2)          # 让首轮扫描先跑掉
    before = ctrl.recv_count
    t0 = time.time()
    with open(os.path.join(share, "latency.txt"), "w", encoding="utf-8") as f:
        f.write("ping\n")
    appeared = wait_for(lambda: ctrl.recv_count >= before + 1, timeout=10, step=0.05)
    delay = time.time() - t0
    a4.stop()
    print(f"   文件出现到接收完成: {delay:.2f}s（应 < 2.5s）")
    ok = ok and appeared and delay < 2.5

    ctrl.stop()
    time.sleep(0.3)
    shutil.rmtree(base, ignore_errors=True)
    print("\n结果：", "通过" if ok else "失败")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
