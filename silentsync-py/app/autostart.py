"""autostart.py — 开机自启（HKCU\\...\\Run，任务管理器里可见可关）"""

from __future__ import annotations

import os
import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "SilentSync"


def launch_command(minimized: bool = True) -> str:
    """返回写进注册表的启动命令。"""
    if getattr(sys, "frozen", False):
        cmd = f'"{os.path.abspath(sys.executable)}"'
    else:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        exe = sys.executable
        pyw = exe.replace("python.exe", "pythonw.exe")
        if not os.path.exists(pyw):
            pyw = exe
        cmd = f'"{pyw}" "{os.path.join(root, "main.pyw")}"'
    return cmd + (" --minimized" if minimized else "")


def current_value() -> str:
    try:
        import winreg
    except ImportError:
        return ""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, APP_NAME)
            return value or ""
    except OSError:
        return ""


def is_enabled() -> bool:
    return bool(current_value())


def exe_path() -> str:
    """当前程序真正的可执行文件路径。"""
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable)
    exe = sys.executable
    pyw = exe.replace("python.exe", "pythonw.exe")
    return pyw if os.path.exists(pyw) else exe


def points_to_current() -> bool:
    """注册表里的启动命令是否指向当前这份程序（换过目录就会 false）。"""
    value = current_value()
    if not value:
        return False
    target = exe_path().lower()
    return target in value.lower().replace("/", "\\")


def set_enabled(enable: bool) -> bool:
    try:
        import winreg
    except ImportError:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
            if enable:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, launch_command(True))
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False
