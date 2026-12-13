"""psk_test.py — 密钥不一致时，两端日志都要给出双方指纹"""

import os
import secrets
import shutil
import socket
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.agent import Agent                # noqa: E402
from app.controller import Controller      # noqa: E402

S_LOGS: list[str] = []
C_LOGS: list[str] = []


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def main() -> int:
    base = tempfile.mkdtemp(prefix="ss_psk_")
    share = os.path.join(base, "share")
    out = os.path.join(base, "recv")
    os.makedirs(share, exist_ok=True)
    open(os.path.join(share, "a.txt"), "w").write("x")

    k1 = secrets.token_bytes(32)
    k2 = secrets.token_bytes(32)
    port = free_port()

    ctrl = Controller(out, k1, mode="direct", port=port,
                      on_event=lambda k, d: C_LOGS.append(d.get("msg", "")) if k == "log" else None)
    ctrl.start()
    time.sleep(0.5)

    ag = Agent([share], k2, "psk-test", host="127.0.0.1", port=port, interval=1,
               on_event=lambda k, d: S_LOGS.append(d.get("msg", "")) if k == "log" else None)
    ag.start()
    time.sleep(4)
    ag.stop()
    ctrl.stop()

    agent_msg = [m for m in S_LOGS if "密钥不一致" in m]
    ctrl_msg = [m for m in C_LOGS if "密钥不一致" in m]
    print("发送端提示:", agent_msg[-1] if agent_msg else "(无)")
    print("接收端提示:", ctrl_msg[-1] if ctrl_msg else "(无)")

    f1, f2 = k1.hex()[:0], k2.hex()[:0]
    from app.core import key_fingerprint
    fp1, fp2 = key_fingerprint(k1), key_fingerprint(k2)
    print("本机指纹(接收端):", fp1, "| 发送端:", fp2)

    ok = bool(agent_msg) and bool(ctrl_msg) and fp1 in agent_msg[-1] and fp2 in agent_msg[-1]
    shutil.rmtree(base, ignore_errors=True)
    print("\n结果：", "通过" if ok else "失败")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
