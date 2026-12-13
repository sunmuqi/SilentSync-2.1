"""silent_boot_test.py — 验证开机自启（--minimized）不闪窗、且自动开始工作"""

import ctypes
import ctypes.wintypes as wt
import json
import os
import secrets
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(ROOT, "dist", "SilentSync.exe")
CONF = os.path.join(ROOT, "dist", "config.json")

user32 = ctypes.windll.user32


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def windows_of(pid: int) -> list[tuple[int, bool, str]]:
    found: list[tuple[int, bool, str]] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _l):
        owner = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid:
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        found.append((hwnd, bool(user32.IsWindowVisible(hwnd)), buf.value))
        return True

    user32.EnumWindows(cb, 0)
    return found


def can_connect(port: int) -> bool:
    try:
        s = socket.create_connection(("127.0.0.1", port), 1.0)
        s.close()
        return True
    except OSError:
        return False


def main() -> int:
    port = free_port()
    out = os.path.join(ROOT, "dist", "recv_silent")
    json.dump({
        "mode": "recv", "link": "direct", "lport": str(port), "out": out,
        "psk": secrets.token_hex(32), "rhost": "", "room": secrets.token_hex(8),
        "host": "", "port": "45800", "dirs": [], "autostart": False,
        "auto_start": True,
    }, open(CONF, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    proc = subprocess.Popen([EXE, "--minimized"])
    visible_seen = []
    t0 = time.time()
    while time.time() - t0 < 7.0:
        wins = windows_of(proc.pid)
        for hwnd, vis, title in wins:
            if vis and "SilentSync" in title:
                visible_seen.append((round(time.time() - t0, 2), title))
        if windows_of(proc.pid) and can_connect(port):
            break
        time.sleep(0.06)
    time.sleep(1.0)

    listens = can_connect(port)
    final_wins = windows_of(proc.pid)
    print("采样到的可见窗口:", visible_seen or "无")
    print("进程存活:", proc.poll() is None)
    print("端口已监听(说明自动开始了):", listens)
    print("窗口总数:", len(final_wins), "| 可见数:",
          sum(1 for _h, v, _t in final_wins if v))

    ok = (not visible_seen) and proc.poll() is None and listens
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    for path in (CONF,):
        try:
            os.remove(path)
        except OSError:
            pass
    import shutil
    shutil.rmtree(out, ignore_errors=True)
    print("\n结果：", "通过（全程未出现窗口）" if ok else "失败")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
