"""gui.py — SilentSync 图形界面（tkinter）

左侧：角色切换 + 配置表单；右侧：运行日志 + 进度。
"""

from __future__ import annotations

import json
import os
import queue
import socket
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .agent import Agent
from .controller import Controller
from .core import human_size, key_fingerprint
from .transport import normalize_host, probe
from . import autostart
from .tray import TrayIcon

BG = "#F4F5F7"
CARD = "#FFFFFF"
FG = "#111827"
MUTED = "#6B7280"
BORDER = "#E2E5EA"
ACCENT = "#2563EB"
ACCENT_HOVER = "#1D4ED8"
OK = "#059669"
WARN = "#D97706"
ERR = "#DC2626"
SOFT = "#F8FAFC"

FONT = ("Microsoft YaHei UI", 9)
FONT_SM = ("Microsoft YaHei UI", 8)
FONT_MD = ("Microsoft YaHei UI", 10, "bold")
FONT_LG = ("Microsoft YaHei UI", 15, "bold")

if getattr(sys, "frozen", False):
    # 打包成 EXE 后，配置放在 exe 同目录，避免写进临时解包目录
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONF_PATH = os.path.join(APP_DIR, "config.json")


def new_psk() -> str:
    return os.urandom(32).hex()


class App:
    def __init__(self, root: tk.Tk, start_hidden: bool = False) -> None:
        self.root = root
        self.start_hidden = start_hidden
        self.q: queue.Queue = queue.Queue()
        self.worker = None
        self.running = False
        self.mode = "send"
        self._sent = 0
        self._recv = 0
        self.paused = False
        # 开机静默启动时不再弹"已收进托盘"气泡，避免打扰
        self._tray_hint_shown = bool(start_hidden)
        self._closing = False
        self._drain_id = None
        self._first_run = not os.path.exists(CONF_PATH)
        self.cfg = self._load_cfg()

        root.title("SilentSync · 加密文件同步")
        root.geometry("1010x800")
        root.minsize(940, 760)
        root.configure(bg=BG)
        if start_hidden:
            root.withdraw()   # 建窗即隐藏，开机不会闪一下

        self._init_vars()
        self._style()
        self._header()
        self._body()
        self._apply_mode(self.cfg.get("mode", "send"))
        self._save_cfg()  # 首次启动即落盘，配置不因强制结束而丢失
        self._init_autostart()
        self._init_tray()
        root.after(700, self._auto_begin)

        self._drain_id = root.after(80, self._drain)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------------- 变量 ----------------
    def _init_vars(self) -> None:
        c = self.cfg
        self.var_dirs: list[str] = list(c.get("dirs", []))
        self.var_host = tk.StringVar(value=c.get("host", ""))
        self.var_port = tk.StringVar(value=str(c.get("port", 45800)))
        self.var_mode = tk.StringVar(value=c.get("link", "direct"))
        self.var_lport = tk.StringVar(value=str(c.get("lport", 45800)))
        self.var_mode_r = tk.StringVar(value=c.get("link", "direct"))
        self.var_rhost = tk.StringVar(value=c.get("rhost", ""))
        self.var_rport = tk.StringVar(value=str(c.get("rport", 9000)))
        self.var_room = tk.StringVar(value=c.get("room") or os.urandom(8).hex())
        self.var_psk = tk.StringVar(value=c.get("psk") or new_psk())
        self.var_fp = tk.StringVar()
        self.var_psk.trace_add("write", lambda *a: self._refresh_fp())
        self._refresh_fp()
        self.var_interval = tk.StringVar(value=str(c.get("interval", 2)))
        self.var_auto_start = tk.BooleanVar(value=bool(c.get("auto_start", True)))
        self.var_usb = tk.BooleanVar(value=bool(c.get("auto_usb", False)))
        self.var_out = tk.StringVar(
            value=c.get("out") or os.path.join(os.path.expanduser("~"), "SilentSync"))

    def _style(self) -> None:
        st = ttk.Style()
        st.theme_use("clam")
        st.configure("P.Horizontal.TProgressbar", troughcolor=SOFT, background=ACCENT,
                     bordercolor=SOFT, lightcolor=ACCENT, darkcolor=ACCENT, thickness=6)

    # ---------------- 顶栏 ----------------
    def _header(self) -> None:
        bar = tk.Frame(self.root, bg=CARD)
        bar.pack(fill="x")
        left = tk.Frame(bar, bg=CARD)
        left.pack(side="left", padx=24, pady=14)
        tk.Label(left, text="SilentSync", bg=CARD, fg=FG, font=FONT_LG).pack(anchor="w")
        tk.Label(left, text="只同步你指定的目录 · 端到端 AES-256-GCM 加密 · 支持外网中继",
                 bg=CARD, fg=MUTED, font=FONT_SM).pack(anchor="w", pady=(3, 0))

        self.pill = tk.Label(bar, text="待机", bg=SOFT, fg=MUTED, font=FONT_SM,
                             padx=14, pady=6)
        self.pill.pack(side="right", padx=24)

        self.var_auto = tk.BooleanVar(value=autostart.is_enabled())
        tk.Checkbutton(bar, text="开机自启", variable=self.var_auto,
                       command=self._toggle_autostart, bg=CARD, fg=MUTED,
                       activebackground=CARD, activeforeground=FG, selectcolor=CARD,
                       font=FONT_SM, cursor="hand2", highlightthickness=0,
                       bd=0).pack(side="right", padx=(0, 12))
        self._chip(bar, "退出", self._quit_app).pack(side="right", padx=(0, 10))

        tk.Frame(self.root, bg=BORDER, height=1).pack(fill="x")

    # ---------------- 主体 ----------------
    def _body(self) -> None:
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=18, pady=16)

        left = tk.Frame(body, bg=CARD, width=478, highlightthickness=1,
                        highlightbackground=BORDER)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        right = tk.Frame(body, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        right.pack(side="left", fill="both", expand=True, padx=(16, 0))

        self._left(left)
        self._right(right)

    def _left(self, parent: tk.Frame) -> None:
        tabs = tk.Frame(parent, bg=CARD)
        tabs.pack(fill="x", padx=22, pady=(18, 8))
        self.tab_send = tk.Label(tabs, text="发送端（被控）", bg=CARD, fg=ACCENT,
                                 font=FONT_MD, cursor="hand2")
        self.tab_send.pack(side="left")
        self.tab_recv = tk.Label(tabs, text="接收端（主控）", bg=CARD, fg=MUTED,
                                 font=FONT_MD, cursor="hand2")
        self.tab_recv.pack(side="left", padx=(24, 0))
        self.tab_send.bind("<Button-1>", lambda e: self._apply_mode("send"))
        self.tab_recv.bind("<Button-1>", lambda e: self._apply_mode("recv"))
        self.tab_underline = tk.Frame(parent, bg=BORDER, height=2)
        self.tab_underline.pack(fill="x", padx=22)

        self.panes = tk.Frame(parent, bg=CARD)
        self.panes.pack(fill="both", expand=True, padx=22, pady=(16, 0))
        self.pane_send = self._pane_send(self.panes)
        self.pane_recv = self._pane_recv(self.panes)

        opt = tk.Frame(parent, bg=CARD)
        opt.pack(fill="x", padx=22, pady=(12, 0))
        tk.Checkbutton(opt, text="启动后自动开始（开机自启时无人值守直接同步）",
                       variable=self.var_auto_start, bg=CARD, fg=MUTED,
                       activebackground=CARD, activeforeground=FG, selectcolor=CARD,
                       font=FONT_SM, cursor="hand2", highlightthickness=0,
                       bd=0).pack(side="left")
        self._chip(opt, "清除同步记录", self._forget_history).pack(side="right")

        bar = tk.Frame(parent, bg=CARD)
        bar.pack(fill="x", padx=22, pady=(10, 18))
        self.btn_main = tk.Button(bar, text="开始同步", command=self._toggle, bg=ACCENT,
                                  fg="white", activebackground=ACCENT_HOVER,
                                  activeforeground="white", relief="flat", bd=0,
                                  font=FONT_MD, cursor="hand2", pady=9)
        self.btn_main.pack(fill="x")
        self.btn_main.bind("<Enter>", lambda e: self.btn_main.configure(bg=ACCENT_HOVER))
        self.btn_main.bind("<Leave>", lambda e: self.btn_main.configure(
            bg=ACCENT_HOVER if self.running else ACCENT))

    # ---------------- 表单组件 ----------------
    def _label(self, parent: tk.Frame, text: str) -> tk.Label:
        return tk.Label(parent, text=text, bg=CARD, fg=MUTED, font=FONT_SM, width=10,
                        anchor="w")

    def _entry(self, parent: tk.Frame, var: tk.StringVar, width: int = 0) -> tk.Entry:
        kw = dict(textvariable=var, bg=SOFT, fg=FG, font=FONT, relief="flat", bd=0,
                  highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
                  insertbackground=FG)
        if width:
            kw["width"] = width
        return tk.Entry(parent, **kw)

    def _chip(self, parent: tk.Frame, text: str, cmd) -> tk.Button:
        return tk.Button(parent, text=text, command=cmd, bg="#EEF2FF", fg=ACCENT,
                         activebackground="#E0E7FF", activeforeground=ACCENT, relief="flat",
                         bd=0, font=FONT_SM, cursor="hand2", padx=8, pady=3)

    def _row(self, parent: tk.Frame, label: str, widget: tk.Widget | None = None) -> tk.Frame:
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=(0, 11))
        self._label(row, label).pack(side="left")
        if widget is not None:
            widget.pack(in_=row, side="left", fill="x", expand=True)
        return row

    def _mode_row(self, parent: tk.Frame, var: tk.StringVar) -> tk.Frame:
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=(0, 11))
        self._label(row, "连接方式").pack(side="left")
        for text, val in (("直连", "direct"), ("中继", "relay")):
            tk.Radiobutton(row, text=text, variable=var, value=val, bg=CARD, fg=FG,
                           activebackground=CARD, selectcolor=CARD, font=FONT,
                           cursor="hand2", highlightthickness=0, bd=0,
                           command=self._sync_relay).pack(side="left", padx=(0, 12))
        return row

    def _relay_box(self, parent: tk.Frame) -> tk.Frame:
        box = tk.Frame(parent, bg=CARD)

        r1 = tk.Frame(box, bg=CARD)
        r1.pack(fill="x", pady=(0, 9))
        self._label(r1, "中继地址").pack(side="left")
        self._entry(r1, self.var_rhost).pack(side="left", fill="x", expand=True)
        tk.Label(r1, text="端口", bg=CARD, fg=MUTED, font=FONT_SM).pack(side="left", padx=(8, 4))
        self._entry(r1, self.var_rport, 6).pack(side="left")
        self._chip(r1, "测试", self._test_conn).pack(side="left", padx=(6, 0))

        r2 = tk.Frame(box, bg=CARD)
        r2.pack(fill="x", pady=(0, 11))
        self._label(r2, "房间号").pack(side="left")
        self._entry(r2, self.var_room).pack(side="left", fill="x", expand=True)
        self._chip(r2, "复制", lambda: self._copy(self.var_room.get())).pack(side="left", padx=(8, 0))
        return box

    def _psk_row(self, parent: tk.Frame) -> tk.Frame:
        box = tk.Frame(parent, bg=CARD)
        box.pack(fill="x", pady=(0, 11))
        top = tk.Frame(box, bg=CARD)
        top.pack(fill="x")
        self._label(top, "加密密钥").pack(side="left")
        self._entry(top, self.var_psk).pack(side="left", fill="x", expand=True)
        acts = tk.Frame(box, bg=CARD)
        acts.pack(fill="x", padx=(0, 0))
        self._chip(acts, "复制密钥", lambda: self._copy(self.var_psk.get())).pack(side="right")
        self._chip(acts, "重新生成", self._regen_psk).pack(side="right", padx=(0, 6))
        tk.Label(box, textvariable=self.var_fp, bg=CARD, fg="#9CA3AF", font=FONT_SM,
                 anchor="w").pack(fill="x", pady=(4, 0))
        return box

    def _refresh_fp(self) -> None:
        try:
            psk = bytes.fromhex(self.var_psk.get().strip())
        except ValueError:
            self.var_fp.set("密钥指纹：格式错误（应为 64 位十六进制）")
            return
        if len(psk) != 32:
            self.var_fp.set("密钥指纹：长度不对（应为 64 位十六进制）")
            return
        self.var_fp.set(f"密钥指纹 {key_fingerprint(psk)} — 两端必须一致")

    def _hint(self, parent: tk.Frame, title: str, lines: list[str]) -> tk.Frame:
        box = tk.Frame(parent, bg=SOFT, highlightthickness=1, highlightbackground=BORDER)
        tk.Label(box, text=title, bg=SOFT, fg=FG, font=FONT_SM, anchor="w").pack(
            fill="x", padx=12, pady=(10, 4))
        for i, line in enumerate(lines, 1):
            tk.Label(box, text=f"{i}. {line}", bg=SOFT, fg=MUTED, font=FONT_SM,
                     anchor="w", justify="left").pack(fill="x", padx=12, pady=(0, 3))
        tk.Frame(box, bg=SOFT, height=6).pack(fill="x")
        return box

    # ---------------- 发送端 ----------------
    def _pane_send(self, parent: tk.Frame) -> tk.Frame:
        f = tk.Frame(parent, bg=CARD)

        row = tk.Frame(f, bg=CARD)
        row.pack(fill="x", pady=(0, 11))
        self._label(row, "同步目录").pack(side="left", anchor="n", pady=(4, 0))
        box = tk.Frame(row, bg=CARD)
        box.pack(side="left", fill="x", expand=True)
        self.dirs_list = tk.Listbox(box, height=3, bg=SOFT, fg=FG, font=FONT, relief="flat",
                                    bd=0, highlightthickness=1, highlightbackground=BORDER,
                                    selectbackground="#DBEAFE", selectforeground=FG)
        self.dirs_list.pack(side="left", fill="x", expand=True)
        side = tk.Frame(box, bg=CARD)
        side.pack(side="left", padx=(8, 0))
        self._chip(side, "添加", self._add_dir).pack(pady=(0, 5))
        self._chip(side, "移除", self._del_dir).pack()
        for d in self.var_dirs:
            self.dirs_list.insert("end", d)

        usb = tk.Frame(f, bg=CARD)
        usb.pack(fill="x", pady=(0, 11))
        tk.Checkbutton(usb, text="U盘插入后自动上传（插上就传，不修改U盘内容）",
                       variable=self.var_usb, bg=CARD, fg=FG,
                       activebackground=CARD, activeforeground=FG, selectcolor=CARD,
                       font=FONT_SM, cursor="hand2", highlightthickness=0,
                       bd=0).pack(anchor="w")

        r = tk.Frame(f, bg=CARD)
        r.pack(fill="x", pady=(0, 11))
        self._label(r, "接收端").pack(side="left")
        self._entry(r, self.var_host).pack(side="left", fill="x", expand=True)
        tk.Label(r, text="端口", bg=CARD, fg=MUTED, font=FONT_SM).pack(side="left", padx=(8, 4))
        self._entry(r, self.var_port, 6).pack(side="left")
        self._chip(r, "测试", self._test_conn).pack(side="left", padx=(6, 0))

        self._mode_row(f, self.var_mode)
        self.relay_send = self._relay_box(f)
        self.psk_send = self._psk_row(f)

        r2 = tk.Frame(f, bg=CARD)
        r2.pack(fill="x", pady=(0, 3))
        self._label(r2, "扫描间隔").pack(side="left")
        tk.Spinbox(r2, from_=1, to=600, textvariable=self.var_interval, width=6,
                   bg=SOFT, fg=FG, font=FONT, relief="flat", bd=0, highlightthickness=1,
                   highlightbackground=BORDER, highlightcolor=ACCENT).pack(side="left")
        tk.Label(r2, text="秒", bg=CARD, fg=MUTED, font=FONT_SM).pack(side="left", padx=4)

        self._hint(f, "快速开始", [
            "选择要同步的目录（只同步这里面的文件）",
            "点“复制密钥”，粘贴到接收端的密钥框",
            "填接收端地址；跨外网就选“中继”并填中继地址",
            "点下方按钮开始同步",
        ]).pack(side="bottom", fill="x", pady=(14, 0))
        return f

    # ---------------- 接收端 ----------------
    def _pane_recv(self, parent: tk.Frame) -> tk.Frame:
        f = tk.Frame(parent, bg=CARD)

        r = tk.Frame(f, bg=CARD)
        r.pack(fill="x", pady=(0, 11))
        self._label(r, "保存到").pack(side="left")
        self._entry(r, self.var_out).pack(side="left", fill="x", expand=True)
        self._chip(r, "浏览", self._pick_out).pack(side="left", padx=(8, 0))

        r2 = tk.Frame(f, bg=CARD)
        r2.pack(fill="x", pady=(0, 11))
        self._label(r2, "监听端口").pack(side="left")
        self._entry(r2, self.var_lport, 7).pack(side="left")
        tk.Label(r2, text="直连模式下需在防火墙放行", bg=CARD, fg=MUTED,
                 font=FONT_SM).pack(side="left", padx=8)

        self._mode_row(f, self.var_mode_r)
        self.relay_recv = self._relay_box(f)
        self.psk_recv = self._psk_row(f)

        tk.Label(f, text="直连：发送端填本机公网 IP（或同内网 IP），跨外网需做端口映射。\n"
                         "中继：两端都填同一台中继服务器 + 同一房间号，无需公网 IP。",
                 bg=CARD, fg=MUTED, font=FONT_SM, justify="left", anchor="w").pack(
            fill="x", pady=(4, 0))

        self._hint(f, "外网怎么连", [
            "同上内网：直连 + 填内网 IP",
            "有公网 IP：路由器把端口映射到本机",
            "没有公网 IP：在 VPS 上跑 relay_server.py，两端选“中继”",
        ]).pack(side="bottom", fill="x", pady=(14, 0))
        return f

    # ---------------- 日志区 ----------------
    def _right(self, parent: tk.Frame) -> None:
        head = tk.Frame(parent, bg=CARD)
        head.pack(fill="x", padx=16, pady=(14, 8))
        tk.Label(head, text="运行日志", bg=CARD, fg=FG, font=FONT_MD).pack(side="left")
        self._chip(head, "清空", self._clear_log).pack(side="right")
        self._chip(head, "打开目录", self._open_dir).pack(side="right", padx=(0, 6))

        wrap = tk.Frame(parent, bg=CARD)
        wrap.pack(fill="both", expand=True, padx=16)
        self.log = tk.Text(wrap, bg=SOFT, fg=FG, font=("Consolas", 9), relief="flat", bd=0,
                           highlightthickness=1, highlightbackground=BORDER, wrap="word",
                           state="disabled", padx=10, pady=8)
        sb = tk.Scrollbar(wrap, command=self.log.yview, relief="flat", bd=0)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        for tag, color in (("info", MUTED), ("ok", OK), ("warn", WARN), ("err", ERR),
                           ("time", "#9CA3AF")):
            self.log.tag_configure(tag, foreground=color)

        foot = tk.Frame(parent, bg=CARD)
        foot.pack(fill="x", padx=16, pady=(10, 14))
        self.lbl_file = tk.Label(foot, text="空闲", bg=CARD, fg=MUTED, font=FONT_SM, anchor="w")
        self.lbl_file.pack(fill="x")
        self.progress = ttk.Progressbar(foot, style="P.Horizontal.TProgressbar",
                                        maximum=100, mode="determinate")
        self.progress.pack(fill="x", pady=(5, 7))
        self.lbl_stat = tk.Label(foot, text="已发送 0 个 · 已接收 0 个", bg=CARD, fg=MUTED,
                                 font=FONT_SM, anchor="w")
        self.lbl_stat.pack(fill="x")

    # ---------------- 模式 ----------------
    def _apply_mode(self, mode: str) -> None:
        if self.running:
            messagebox.showinfo("提示", "请先停止当前任务，再切换角色。")
            return
        self.mode = mode
        self.pane_send.pack_forget()
        self.pane_recv.pack_forget()
        if mode == "send":
            self.pane_send.pack(fill="both", expand=True)
            self.tab_send.configure(fg=ACCENT)
            self.tab_recv.configure(fg=MUTED)
            self.btn_main.configure(text="开始同步" if not self.running else "停止")
        else:
            self.pane_recv.pack(fill="both", expand=True)
            self.tab_recv.configure(fg=ACCENT)
            self.tab_send.configure(fg=MUTED)
            self.btn_main.configure(text="开始接收" if not self.running else "停止")
        self._sync_relay()
        if getattr(self, "tray", None):
            self._refresh_tray()

    def _sync_relay(self) -> None:
        for var, box, anchor in ((self.var_mode, self.relay_send, self.psk_send),
                                 (self.var_mode_r, self.relay_recv, self.psk_recv)):
            if var.get() == "relay":
                if not box.winfo_ismapped():
                    box.pack(fill="x", before=anchor)
            else:
                box.pack_forget()

    # ---------------- 交互 ----------------
    def _add_dir(self) -> None:
        d = filedialog.askdirectory(title="选择要同步的目录")
        if not d:
            return
        d = os.path.abspath(d)
        if d not in self.dirs_list.get(0, "end"):
            self.dirs_list.insert("end", d)

    def _del_dir(self) -> None:
        for i in reversed(self.dirs_list.curselection()):
            self.dirs_list.delete(i)

    def _pick_out(self) -> None:
        d = filedialog.askdirectory(title="选择保存目录")
        if d:
            self.var_out.set(os.path.abspath(d))

    def _regen_psk(self) -> None:
        if messagebox.askyesno("重新生成密钥", "生成新密钥后，另一端必须同步更新，否则无法连接。继续？"):
            self.var_psk.set(new_psk())
            self._log("warn", "已生成新密钥，请复制到另一端")

    def _copy(self, text: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._log("info", "已复制到剪贴板")

    def _clear_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def _open_dir(self) -> None:
        path = self.var_out.get() if self.mode == "recv" else (
            self.dirs_list.get(0) if self.dirs_list.size() else "")
        if path and os.path.isdir(path):
            os.startfile(path)  # noqa: S606
        else:
            messagebox.showinfo("提示", "还没有可打开的目录。")

    # ---------------- 启停 ----------------
    def _psk_bytes(self) -> bytes:
        try:
            psk = bytes.fromhex(self.var_psk.get().strip())
        except ValueError:
            raise ValueError("密钥必须是 64 位十六进制字符") from None
        if len(psk) != 32:
            raise ValueError("密钥长度不对，应为 64 位十六进制（32 字节）")
        return psk

    def _test_conn(self) -> None:
        """测试地址：先解析再试着连一下，把结果写进日志。"""
        if self.mode == "send":
            use_relay = self.var_mode.get() == "relay"
            raw = self.var_rhost.get() if use_relay else self.var_host.get()
            port = int((self.var_rport.get() if use_relay else self.var_port.get()) or 45800)
        else:
            if self.var_mode_r.get() != "relay":
                self._log("info", "接收端是监听方，没有要连的对端；用发送端那台的「测试」。")
                return
            raw, port = self.var_rhost.get(), int(self.var_rport.get() or 9000)

        h, p = normalize_host(raw)
        port = p or port
        if not h:
            self._log("warn", "地址是空的，先填上再测。")
            return
        self._log("info", f"正在测试 {h}:{port} …")

        def run():
            ok, msg = probe(h, port)
            self._post("log", {"level": "ok" if ok else "warn", "msg": msg})

        threading.Thread(target=run, daemon=True).start()

    def _warn(self, title: str, msg: str, silent: bool) -> None:
        """silent 模式（开机自启/自动开始）只写日志和托盘提示，不弹模态框。"""
        self._log("err", f"{title}：{msg}")
        if silent:
            tray = getattr(self, "tray", None)
            if tray:
                tray.notify(msg, f"SilentSync 未自动启动")
        else:
            messagebox.showerror(title, msg)

    def _auto_begin(self) -> None:
        if not bool(self.var_auto_start.get()) or self.running:
            return
        self._log("info", "自动开始：无需再点按钮（可在下方取消勾选）")
        self._start(silent=True)

    def _start(self, silent: bool = False) -> None:
        if self.running:
            return
        try:
            psk = self._psk_bytes()
        except ValueError as exc:
            self._warn("密钥无效", str(exc), silent)
            return

        try:
            if self.mode == "send":
                dirs = list(self.dirs_list.get(0, "end"))
                if not dirs and not self.var_usb.get():
                    self._warn("缺少目录",
                               "请先添加要同步的目录，或勾选「U盘插入后自动上传」。", silent)
                    return
                if self.var_mode.get() == "direct" and not self.var_host.get().strip():
                    self._warn("缺少地址", "请填写接收端地址（IP 或域名）。", silent)
                    return
                host, hport = normalize_host(self.var_host.get())
                if not host:
                    self._warn("地址无效", "接收端地址看起来是空的。", silent)
                    return
                if hport:
                    self.var_port.set(str(hport))
                    self.var_host.set(host)
                self.worker = Agent(
                    dirs, psk, socket.gethostname(),
                    mode=self.var_mode.get(),
                    host=host,
                    port=int(self.var_port.get() or 45800),
                    relay_host=self.var_rhost.get().strip(),
                    relay_port=int(self.var_rport.get() or 9000),
                    room=self.var_room.get().strip(),
                    interval=int(self.var_interval.get() or 2),
                    auto_usb=self.var_usb.get(),
                    state_path=os.path.join(APP_DIR, "sync_state.json"),
                    on_event=self._post,
                )
            else:
                if self.var_mode_r.get() == "relay" and not self.var_rhost.get().strip():
                    self._warn("缺少地址", "请填写中继服务器地址。", silent)
                    return
                self.worker = Controller(
                    self.var_out.get().strip() or ".",
                    psk,
                    mode=self.var_mode_r.get(),
                    port=int(self.var_lport.get() or 45800),
                    relay_host=self.var_rhost.get().strip(),
                    relay_port=int(self.var_rport.get() or 9000),
                    room=self.var_room.get().strip(),
                    on_event=self._post,
                )
            self.worker.start()
        except OSError as exc:
            self._warn("启动失败", str(exc), silent)
            self.worker = None
            return
        except ValueError as exc:
            self._warn("参数错误", str(exc), silent)
            self.worker = None
            return

        self.running = True
        self.paused = False
        self.btn_main.configure(text="停止", bg=ERR, activebackground="#B91C1C")
        self._pill("运行中", "#065F46", "#D1FAE5")
        self._save_cfg()
        self._refresh_tray()

    def _stop(self) -> None:
        if self.worker:
            self._sent = max(self._sent, getattr(self.worker, "sent_count", 0))
            self._recv = max(self._recv, getattr(self.worker, "recv_count", 0))
            self.worker.stop()
            self.worker = None
        self.running = False
        self.paused = False
        self.btn_main.configure(text="开始同步" if self.mode == "send" else "开始接收",
                                bg=ACCENT, activebackground=ACCENT_HOVER)
        self._pill("已停止", MUTED, SOFT)
        self._update_counts()
        self._save_cfg()
        self._refresh_tray()

    def _toggle(self) -> None:
        if self.running:
            self._stop()
        else:
            self._start()

    # ---------------- 事件泵 ----------------
    def _post(self, kind: str, data: dict) -> None:
        self.q.put((kind, data))

    def _drain(self) -> None:
        if self._closing:
            return
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "log":
                    self._log(data.get("level", "info"), data.get("msg", ""))
                elif kind == "status":
                    self._on_status(data)
                elif kind == "progress":
                    self._on_progress(data)
                elif kind == "file":
                    self.progress["value"] = 100
                    self._update_counts()
        except queue.Empty:
            pass
        except tk.TclError:
            return
        self._drain_id = self.root.after(90, self._drain)

    def _on_status(self, data: dict) -> None:
        state = data.get("state")
        detail = data.get("detail", "")
        if state == "connected":
            self._pill("已连接", "#065F46", "#D1FAE5")
        elif state == "listening":
            self._pill("监听中", "#1E40AF", "#DBEAFE")
        elif state == "offline":
            self._pill("重连中", "#92400E", "#FEF3C7")
        elif state == "error":
            self._pill("出错", "#991B1B", "#FEE2E2")
        elif state == "stopped":
            self._pill("已停止", MUTED, SOFT)
        if detail:
            self.lbl_file.configure(text=f"状态：{detail}")

    def _on_progress(self, data: dict) -> None:
        total = max(1, data.get("total", 1))
        pct = min(100.0, data.get("sent", 0) * 100.0 / total)
        self.progress["value"] = pct
        self.lbl_file.configure(
            text=f"{data.get('name', '')} · {pct:.0f}% · {human_size(data.get('speed', 0))}/s")
        self._update_counts()

    def _update_counts(self) -> None:
        sent = max(self._sent, getattr(self.worker, "sent_count", 0) if self.worker else 0)
        recv = max(self._recv, getattr(self.worker, "recv_count", 0) if self.worker else 0)
        self.lbl_stat.configure(text=f"已发送 {sent} 个 · 已接收 {recv} 个")

    def _log(self, level: str, msg: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", time.strftime("%H:%M:%S  "), "time")
        self.log.insert("end", f"{msg}\n", level)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _pill(self, text: str, fg: str, bg: str) -> None:
        self.pill.configure(text=text, fg=fg, bg=bg)

    # ---------------- 托盘 / 自启 / 窗口 ----------------
    def _init_autostart(self) -> None:
        """按配置里的「意愿」对齐注册表：缺失或指向旧路径就补登记。

        注意：配置里 autostart=false 表示用户明确关过，不强行打开；
        但如果配置说"要"，而注册表里没有（被清理/换目录），这里会自愈。
        """
        want = bool(self.cfg.get("autostart", True))
        actual = autostart.is_enabled()
        stale = actual and not autostart.points_to_current()

        if want and (not actual or stale):
            if autostart.set_enabled(True):
                if stale:
                    self._log("info", "开机自启项指向旧路径，已修正为当前程序")
                elif not self._first_run:
                    self._log("info", "开机自启项丢失，已自动补登记")
                else:
                    self._log("info", "已开启开机自启，可在右上角或托盘菜单随时关闭")
        self.var_auto.set(autostart.is_enabled())

    def _init_tray(self) -> None:
        try:
            self.tray = TrayIcon(self._tray_state, self._tray_actions(), "SilentSync")
            self.tray.start()
            self.tray.set_tooltip("SilentSync · 待机")
        except Exception as exc:  # noqa: BLE001
            self.tray = None
            self._log("warn", f"托盘初始化失败：{exc}")

    def _tray_state(self) -> dict:
        if self.mode == "send":
            label = "停止同步" if self.running else "开始同步"
        else:
            label = "停止接收" if self.running else "开始接收"
        return {
            "task_label": label,
            "paused": bool(self.paused),
            "pausable": self.mode == "send" and self.running,
            "autostart": autostart.is_enabled(),
            "tip": "已暂停" if self.paused else ("运行中" if self.running else "待机"),
        }

    def _tray_actions(self) -> dict:
        return {
            "show": self._ui(self._show_window),
            "toggle_task": self._ui(self._toggle),
            "toggle_pause": self._ui(self._toggle_pause),
            "toggle_autostart": self._ui(self._toggle_autostart),
            "open_dir": self._ui(self._open_dir),
            "quit": self._ui(self._quit_app),
        }

    def _ui(self, fn):
        def call(*_a, **_k):
            try:
                self.root.after(0, fn)
            except (RuntimeError, tk.TclError):
                pass
        return call

    def _refresh_tray(self) -> None:
        tray = getattr(self, "tray", None)
        if not tray:
            return
        tray.refresh()
        tray.set_tooltip(f"SilentSync · {self._tray_state()['tip']}")

    def _toggle_autostart(self) -> None:
        want = bool(self.var_auto.get())
        if not autostart.set_enabled(want):
            self.var_auto.set(autostart.is_enabled())
            self._log("err", "开机自启设置失败（注册表写入被拒绝）")
            return
        if want:
            self._log("info", "已开启开机自启：下次登录会自动启动并缩到托盘；"
                              "可在任务管理器「启动」里关闭")
        else:
            self._log("info", "已关闭开机自启")
        self._refresh_tray()

    def _toggle_pause(self) -> None:
        if not (self.running and isinstance(self.worker, Agent)):
            self._log("warn", "接收端不支持暂停，请用「停止」。")
            return
        if self.worker.paused:
            self.worker.resume()
            self.paused = False
            self._pill("运行中", "#065F46", "#D1FAE5")
            self._log("info", "已恢复同步")
        else:
            self.worker.pause()
            self.paused = True
            self._pill("已暂停", "#92400E", "#FEF3C7")
            self._log("info", "已暂停同步（不会再发送新文件）")
        self._refresh_tray()

    def _forget_history(self) -> None:
        """清空已发送记录：下次开始会把这些文件重新发一遍。"""
        if not messagebox.askyesno(
                "清除同步记录",
                "清除后，下次开始会把配置目录里的文件全部重新发送一次（接收端已存在的会另存副本）。\n"
                "通常在“接收端文件丢了”时才需要。继续？"):
            return
        if isinstance(self.worker, Agent):
            n = self.worker.forget_history()
            self._log("info", f"已清除 {n} 条同步记录（运行中立即生效）")
        else:
            path = os.path.join(APP_DIR, "sync_state.json")
            try:
                os.remove(path)
                self._log("info", "已删除同步记录文件，下次开始会全量发送")
            except FileNotFoundError:
                self._log("info", "还没有同步记录，无需清除")
            except OSError as exc:
                self._log("err", f"删除失败：{exc}")

    def _hide_to_tray(self) -> None:
        self._save_cfg()
        try:
            self.root.withdraw()
        except tk.TclError:
            return
        tray = getattr(self, "tray", None)
        if tray and not self._tray_hint_shown:
            self._tray_hint_shown = True
            tray.notify("程序仍在托盘运行：双击图标打开，右键可暂停、关闭自启或退出。")

    def _show_window(self) -> None:
        try:
            self.root.deiconify()
            self.root.state("normal")
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass

    def _quit_app(self) -> None:
        self._closing = True
        self._save_cfg()
        if self._drain_id:
            try:
                self.root.after_cancel(self._drain_id)
            except tk.TclError:
                pass
        if self.worker:
            self.worker.stop()
            self.worker = None
        self.running = False
        tray = getattr(self, "tray", None)
        if tray:
            tray.stop()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    # ---------------- 配置持久化 ----------------
    def _load_cfg(self) -> dict:
        try:
            with open(CONF_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save_cfg(self) -> None:
        cfg = {
            "mode": self.mode,
            "dirs": list(self.dirs_list.get(0, "end")),
            "host": self.var_host.get(),
            "port": self.var_port.get(),
            "link": self.var_mode.get(),
            "lport": self.var_lport.get(),
            "rhost": self.var_rhost.get(),
            "rport": self.var_rport.get(),
            "room": self.var_room.get(),
            "psk": self.var_psk.get(),
            "interval": self.var_interval.get(),
            "out": self.var_out.get(),
            "autostart": bool(self.var_auto.get()),
            "auto_start": bool(self.var_auto_start.get()),
            "auto_usb": bool(self.var_usb.get()),
        }
        try:
            with open(CONF_PATH, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def _on_close(self) -> None:
        # 点 X 只收进托盘，真正退出走托盘菜单或右上角「退出」
        self._hide_to_tray()


_MUTEX = None


def _acquire_single_instance() -> bool:
    """用命名互斥体防止重复启动（两个实例会抢端口 + 两个托盘图标）。"""
    global _MUTEX
    try:
        import ctypes
        _MUTEX = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\SilentSyncSingle")
        return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    except Exception:  # noqa: BLE001
        return True


def main() -> None:
    # 开机自启带 --minimized：只要已经配置过（有 config.json）就完全静默进托盘
    silent = "--minimized" in sys.argv and os.path.exists(CONF_PATH)
    if not _acquire_single_instance():
        if not silent:
            messagebox.showinfo("SilentSync", "程序已经在运行了，看右下角托盘图标。")
        return
    root = tk.Tk()
    if silent:
        root.withdraw()          # 先隐藏再建控件，杜绝开机闪窗
    App(root, start_hidden=silent)
    root.mainloop()


if __name__ == "__main__":
    main()
