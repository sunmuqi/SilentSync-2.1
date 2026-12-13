"""shot.py — 启动 GUI 并截取窗口图像（仅用于自检）"""

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
import time

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "gui_shot.png")

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
user32.SetProcessDPIAware()


def find_window(title_part: str, timeout: float = 15.0):
    deadline = time.time() + timeout
    hwnd = 0
    while time.time() < deadline:
        found = []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def cb(h, _l):
            n = user32.GetWindowTextLengthW(h)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(h, buf, n + 1)
                if title_part in buf.value and user32.IsWindowVisible(h):
                    found.append(h)
            return True

        user32.EnumWindows(cb, 0)
        if found:
            hwnd = found[0]
            break
        time.sleep(0.3)
    return hwnd


def capture(hwnd: int, path: str) -> None:
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    hdc = user32.GetWindowDC(hwnd)
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mem, bmp)
    user32.PrintWindow(hwnd, mem, 2)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                    ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                    ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                    ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

    bi = BITMAPINFOHEADER()
    bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bi.biWidth, bi.biHeight = w, -h
    bi.biPlanes, bi.biBitCount = 1, 32
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0)
    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1)
    img.convert("RGB").save(path)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(hwnd, hdc)


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "send"
    link = sys.argv[2] if len(sys.argv) > 2 else "direct"
    conf = os.path.join(ROOT, "config.json")
    import json
    import secrets
    try:
        cfg = json.load(open(conf, encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    cfg.update({"mode": mode, "link": link, "rhost": "relay.example.com",
                "room": secrets.token_hex(8), "psk": secrets.token_hex(32),
                "auto_start": False})
    json.dump(cfg, open(conf, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    py = sys.executable
    proc = subprocess.Popen([py, os.path.join(ROOT, "main.pyw")],
                            stderr=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        hwnd = find_window("SilentSync")
        if not hwnd:
            err = proc.communicate(timeout=5)[1].decode("utf-8", "ignore")
            print("窗口未出现：", err)
            return 1
        time.sleep(1.2)
        out = os.path.join(ROOT, "tests", f"shot_{mode}_{link}.png")
        capture(hwnd, out)
        print("saved", out)
        return 0
    finally:
        proc.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
