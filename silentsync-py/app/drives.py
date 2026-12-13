"""drives.py — 识别可移动磁盘（U 盘 / 移动硬盘 / 读卡器）"""

from __future__ import annotations

import ctypes
import string

DRIVE_REMOVABLE = 2
# 这些系统目录不传
SKIP_DIRS = {
    "System Volume Information",
    "$RECYCLE.BIN",
    "RECYCLER",
    "found.000",
    ".Trash-1000",
    ".Trashes",
    "LOST.DIR",
}


def removable_drives() -> list[tuple[str, str]]:
    """返回 [(根路径 "E:\\", 卷标)]，只包含可移动磁盘。"""
    out: list[tuple[str, str]] = []
    try:
        k32 = ctypes.windll.kernel32
        mask = k32.GetLogicalDrives()
    except Exception:  # noqa: BLE001
        return out

    for i, letter in enumerate(string.ascii_uppercase):
        if not (mask >> i) & 1:
            continue
        root = f"{letter}:\\"
        try:
            if k32.GetDriveTypeW(ctypes.c_wchar_p(root)) != DRIVE_REMOVABLE:
                continue
            label_buf = ctypes.create_unicode_buffer(261)
            fs_buf = ctypes.create_unicode_buffer(261)
            ok = k32.GetVolumeInformationW(
                ctypes.c_wchar_p(root), label_buf, 261,
                None, None, None, fs_buf, 261)
            label = label_buf.value if ok else ""
            out.append((root, label))
        except Exception:  # noqa: BLE001
            continue
    return out
