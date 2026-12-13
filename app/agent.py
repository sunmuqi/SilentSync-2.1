"""agent.py — 发送端（被控端）

- 扫描线程：按间隔扫描目录，把「变化的文件」丢进队列（不阻塞上传）
- 上传线程：消费队列，支持断点续传
- 状态持久化：已发送的文件指纹写盘，重启后不会重传
"""

from __future__ import annotations

import json
import os
import queue
import socket
import threading
import time
from typing import Callable

from .core import CHUNK, Channel, client_handshake, human_size, sha256_file
from .drives import SKIP_DIRS, removable_drives
from .transport import (connect_direct, connect_relay, describe_host_error,
                        normalize_host)

Event = Callable[[str, dict], None]


def _log(on_event: Event, level: str, msg: str) -> None:
    on_event("log", {"level": level, "msg": msg})


class Agent:
    def __init__(
        self,
        dirs: list[str],
        psk: bytes,
        agent_id: str,
        *,
        mode: str = "direct",
        host: str = "",
        port: int = 45800,
        relay_host: str = "",
        relay_port: int = 9000,
        room: str = "",
        interval: int = 2,
        max_mb: int = 512,
        auto_usb: bool = False,
        state_path: str = "",
        on_event: Event | None = None,
    ) -> None:
        self.dirs = [os.path.abspath(d) for d in dirs]
        self.psk = psk
        self.agent_id = agent_id
        self.mode = mode
        self.host = host
        self.port = port
        self.relay_host = relay_host
        self.relay_port = relay_port
        self.room = room
        self.interval = max(1, interval)
        self.max_bytes = max_mb * 1024 * 1024
        self.auto_usb = auto_usb
        self._usb_seen: dict[str, str] = {}
        self.state_path = state_path
        self.on_event: Event = on_event or (lambda k, d: None)

        self._stop = threading.Event()
        self._paused = threading.Event()
        self._wake = threading.Event()

        self._lock = threading.Lock()
        self._known: dict[str, tuple[int, int]] = {}
        self._pending: dict[str, tuple[str, int, int]] = {}
        self._work: queue.Queue[str] = queue.Queue()
        self._state_dirty = False
        self._last_save = 0.0

        self._ch: Channel | None = None
        self._ch_lock = threading.Lock()
        self._last_err = ""
        self._retry_delay = 1.0

        self._scan_thread: threading.Thread | None = None
        self._send_thread: threading.Thread | None = None

        self.sent_count = 0
        self.sent_bytes = 0
        self.resume_count = 0

    # ---------- 目标标识（换了对端就不复用旧状态） ----------
    @property
    def target(self) -> str:
        if self.mode == "relay":
            return f"relay:{self.relay_host}:{self.relay_port}/{self.room}"
        return f"direct:{self.host}:{self.port}"

    # ---------- 生命周期 ----------
    def start(self) -> None:
        self._stop.clear()
        self._load_state()
        self._scan_thread = threading.Thread(target=self._scan_loop, name="scan", daemon=True)
        self._send_thread = threading.Thread(target=self._send_loop, name="send", daemon=True)
        self._scan_thread.start()
        self._send_thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._close()
        self._save_state(force=True)

    def sync_now(self) -> None:
        self._wake.set()

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()
        self._wake.set()

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    def forget_history(self) -> int:
        """清空已发送记录（下次开始会全量重发）。"""
        with self._lock:
            n = len(self._known)
            self._known.clear()
            self._pending.clear()
            self._state_dirty = True
        try:
            if self.state_path and os.path.exists(self.state_path):
                os.remove(self.state_path)
        except OSError:
            pass
        return n

    # ---------- 状态 ----------
    def _load_state(self) -> None:
        if not self.state_path:
            return
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        if data.get("target") != self.target:
            _log(self.on_event, "info", "目标已变化，忽略旧的同步记录")
            return
        files = data.get("files") or {}
        with self._lock:
            for key, pair in files.items():
                try:
                    self._known[key] = (int(pair[0]), int(pair[1]))
                except (TypeError, ValueError, IndexError):
                    continue
        if self._known:
            _log(self.on_event, "info",
                 f"已载入 {len(self._known)} 条同步记录（重启不会重传）")

    def _save_state(self, force: bool = False) -> None:
        if not self.state_path:
            return
        now = time.time()
        with self._lock:
            if not self._state_dirty:
                return
            if not force and now - self._last_save < 1.0:
                return
            files = {k: list(v) for k, v in self._known.items()}
            self._state_dirty = False
            self._last_save = now
        tmp = self.state_path + ".tmp"
        try:
            parent = os.path.dirname(self.state_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"target": self.target, "files": files}, f, ensure_ascii=False)
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    # ---------- 连接 ----------
    def _close(self) -> None:
        with self._ch_lock:
            if self._ch:
                self._ch.close()
                self._ch = None

    def _ensure(self) -> bool:
        with self._ch_lock:
            if self._ch and self._ch.valid:
                return True
        sock = None
        note = ""
        try:
            if self.mode == "relay":
                sock = connect_relay(self.relay_host, self.relay_port, self.room, b"A")
                note = f"中继 {self.relay_host}:{self.relay_port}"
            else:
                sock = connect_direct(self.host, self.port)
                note = f"{self.host}:{self.port}"
            ch = Channel(sock)
            client_handshake(ch, self.psk, self.agent_id)
        except PermissionError as exc:
            _log(self.on_event, "err", str(exc))
            self.on_event("status", {"state": "error", "detail": str(exc)})
            if sock:
                sock.close()
            return False
        except socket.gaierror as exc:
            raw = self.relay_host if self.mode == "relay" else self.host
            h, _p = normalize_host(raw)
            self._note_error(f"地址解析失败：{describe_host_error(h)}（{exc}）", 5.0)
            if sock:
                sock.close()
            return False
        except OSError as exc:
            if isinstance(exc, ConnectionRefusedError):
                msg = "对方拒绝连接：接收端程序没开，或端口填错了"
            elif isinstance(exc, TimeoutError) or isinstance(exc, socket.timeout):
                msg = "连接超时：对方不在线、IP 不对，或被防火墙拦了"
            else:
                msg = f"连接失败：{exc}"
            self._note_error(msg, 2.0)
            if sock:
                sock.close()
            return False
        with self._ch_lock:
            self._ch = ch
        self._last_err = ""
        self._retry_delay = 1.0
        _log(self.on_event, "ok", f"已连接接收端（{note}），通道已加密")
        self.on_event("status", {"state": "connected", "detail": note})
        return True

    def _note_error(self, msg: str, delay: float = 1.0) -> None:
        """同样的错误只提示一次，避免每秒刷屏。"""
        self._retry_delay = delay
        if msg != getattr(self, "_last_err", ""):
            self._last_err = msg
            _log(self.on_event, "warn", msg)
            self.on_event("status", {"state": "offline", "detail": msg})

    # ---------- 扫描 ----------
    def _roots(self) -> list[tuple[str, str, bool]]:
        """返回 [(目录, 根名, 是否U盘)]；U 盘每次扫描时动态枚举。"""
        out: list[tuple[str, str, bool]] = []
        seen: dict[str, int] = {}
        for root in self.dirs:
            if not os.path.isdir(root):
                continue
            name = os.path.basename(root.rstrip("\\/")) or "root"
            seen[name] = seen.get(name, 0) + 1
            if seen[name] > 1:
                name = f"{name}_{seen[name]}"
            out.append((root, name, False))

        if self.auto_usb:
            for path, label in removable_drives():
                letter = path[0].upper()
                name = f"USB_{letter}"
                if name in seen:
                    continue
                seen[name] = 1
                out.append((path, name, True))
        return out

    def _scan(self) -> tuple[dict[str, tuple[str, int, int]], set[str]]:
        found: dict[str, tuple[str, int, int]] = {}
        active: set[str] = set()
        now = time.time()
        for root, name, is_usb in self._roots():
            active.add(name)
            for cur, subdirs, files in os.walk(root, followlinks=False):
                subdirs[:] = [d for d in subdirs
                              if not os.path.islink(os.path.join(cur, d))
                              and d not in SKIP_DIRS]
                for fn in files:
                    full = os.path.join(cur, fn)
                    try:
                        if os.path.islink(full):
                            continue
                        st = os.stat(full)
                    except OSError:
                        continue
                    if st.st_size > self.max_bytes:
                        continue
                    # U 盘里刚写入的文件先跳过，避免传到一半的内容
                    if is_usb and now - st.st_mtime < 2.0:
                        continue
                    rel = os.path.relpath(full, root).replace("\\", "/")
                    found[f"{name}/{rel}"] = (full, st.st_size, st.st_mtime_ns)
        return found, active

    def _drop_pending_root(self, root_name: str) -> int:
        """某个根目录不可用了（U盘拔出），把它队列里的文件全部撤下。"""
        prefix = root_name + "/"
        with self._lock:
            keys = [k for k in self._pending if k.startswith(prefix)]
            for k in keys:
                self._pending.pop(k, None)
        return len(keys)

    def _note_usb(self, active: set[str]) -> None:
        """记录 U 盘插拔，插上时在日志里提示一次。"""
        if not self.auto_usb:
            return
        current = {p[0]: p[1] for p in removable_drives()}
        for path, label in current.items():
            letter = path[0].upper()
            name = f"USB_{letter}"
            if name not in self._usb_seen:
                self._usb_seen[name] = label
                tip = f"（{label}）" if label else ""
                _log(self.on_event, "ok", f"检测到U盘 {path}{tip}，开始上传其中的文件")
                self.on_event("status", {"state": "connected",
                                         "detail": f"U盘 {path} 已接入"})
        for name in list(self._usb_seen):
            letter = name.split("_", 1)[1]
            if not any(p[0][0].upper() == letter for p in current):
                self._usb_seen.pop(name, None)
                dropped = self._drop_pending_root(name)
                extra = f"，队列里 {dropped} 个未传文件已暂停" if dropped else ""
                _log(self.on_event, "info",
                     f"U盘 {letter}: 已移除{extra}；其它目录的同步不受影响")

    def _scan_loop(self) -> None:
        _log(self.on_event, "info",
             f"开始监控 {len(self.dirs)} 个目录，扫描间隔 {self.interval}s")
        self.on_event("status", {"state": "idle", "detail": "等待连接"})
        while not self._stop.is_set():
            if self._paused.is_set():
                time.sleep(0.3)
                continue
            try:
                found, active = self._scan()
            except Exception as exc:  # noqa: BLE001
                _log(self.on_event, "warn", f"扫描失败：{exc}")
                found, active = {}, set()

            self._note_usb(active)

            queued = 0
            with self._lock:
                for key, (path, size, mtime) in found.items():
                    if self._known.get(key) == (size, mtime):
                        continue
                    if self._pending.get(key) == (path, size, mtime):
                        continue
                    self._pending[key] = (path, size, mtime)
                    self._work.put(key)
                    queued += 1
                # 只清理"目录还在、文件没了"的记录；U 盘拔掉时保留记录，插回来不重传
                gone_known = [k for k in self._known
                              if k not in found and k.split("/", 1)[0] in active]
                for key in gone_known:
                    self._known.pop(key, None)
                    self._state_dirty = True
                gone_pending = [k for k in self._pending
                                if k not in found and k.split("/", 1)[0] in active]
                for key in gone_pending:
                    self._pending.pop(key, None)

            if queued:
                _log(self.on_event, "info", f"检测到 {queued} 个变化，排队上传")
            if gone_pending:
                _log(self.on_event, "warn",
                     f"{len(gone_pending)} 个排队中的文件已消失，跳过："
                     + "、".join(sorted(gone_pending)[:3])
                     + ("…" if len(gone_pending) > 3 else ""))

            self._save_state()
            self._wake.wait(self.interval)
            self._wake.clear()

    # ---------- 上传 ----------
    def _push(self, key: str, path: str) -> bool:
        with self._ch_lock:
            ch = self._ch
        if ch is None:
            return False

        st = os.stat(path)
        size = st.st_size
        sha = sha256_file(path)
        started = time.time()

        ch.send({"t": "file_begin", "path": key, "size": size, "sha": sha})
        reply, _ = ch.recv()
        kind = reply.get("t")
        if kind == "resume":
            offset = int(reply.get("n", 0) or 0)
            if offset > size:
                offset = 0
            if offset:
                self.resume_count += 1
                _log(self.on_event, "info",
                     f"断点续传：{key} 从 {human_size(offset)} 继续")
        elif kind == "ack" and reply.get("ok"):
            offset = 0
        else:
            _log(self.on_event, "warn", f"接收端拒绝：{reply.get('msg', '未知原因')}")
            return False

        sent = offset
        with open(path, "rb") as f:
            f.seek(offset)
            while chunk := f.read(CHUNK):
                ch.send({"t": "chunk", "n": len(chunk)}, chunk)
                sent += len(chunk)
                self.on_event("progress", {
                    "name": os.path.basename(path), "sent": sent, "total": size,
                    "speed": (sent - offset) / max(1e-6, time.time() - started),
                })

        ch.send({"t": "file_end", "sha": sha})
        obj, _ = ch.recv()
        if obj.get("t") != "ack" or not obj.get("ok"):
            _log(self.on_event, "warn",
                 f"接收端校验失败：{key}（{obj.get('msg', '')}）")
            return False

        self.sent_count += 1
        self.sent_bytes += size
        _log(self.on_event, "ok", f"已发送 {key}（{human_size(size)}）")
        self.on_event("file", {"name": key, "size": size, "ok": True})
        return True

    def _send_loop(self) -> None:
        while not self._stop.is_set():
            try:
                key = self._work.get(timeout=0.3)
            except queue.Empty:
                continue
            if self._paused.is_set():
                self._work.put(key)   # 暂停期间不发送，保留在队列
                time.sleep(0.3)
                continue

            with self._lock:
                info = self._pending.get(key)
            if not info:
                continue
            path, size, mtime = info
            if not os.path.exists(path):
                with self._lock:
                    self._pending.pop(key, None)
                continue

            if not self._ensure():
                if self._stop.wait(getattr(self, "_retry_delay", 1.0)):
                    break
                self._work.put(key)   # 稍后重试
                continue

            try:
                ok = self._push(key, path)
            except FileNotFoundError:
                # 源文件没了（U盘拔了/被删了）：直接放弃这个文件，别死循环重试
                with self._lock:
                    self._pending.pop(key, None)
                _log(self.on_event, "warn",
                     f"源文件已消失，跳过：{key}（U盘可能已拔出）")
                continue
            except (OSError, ConnectionError, ValueError) as exc:
                _log(self.on_event, "warn", f"发送中断：{exc}")
                self._close()
                self.on_event("status", {"state": "offline",
                                         "detail": "连接中断，正在重连"})
                if self._stop.wait(1.0):
                    break
                self._work.put(key)   # 保留，重连后从断点续传
                continue

            with self._lock:
                self._pending.pop(key, None)
                if ok:
                    self._known[key] = (size, mtime)
                    self._state_dirty = True
            self._save_state()

        self._close()
        _log(self.on_event, "info", "发送端已停止")
        self.on_event("status", {"state": "stopped", "detail": "已停止"})
