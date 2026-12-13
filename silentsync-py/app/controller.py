"""controller.py — 接收端（主控端）：监听或走中继，解密落盘"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Callable

from .core import Channel, human_size, server_handshake
from .transport import connect_relay, listen

Event = Callable[[str, dict], None]


def _log(on_event: Event, level: str, msg: str) -> None:
    on_event("log", {"level": level, "msg": msg})


def safe_join(base: str, rel: str) -> str:
    """把相对路径安全地拼到 base 下，拒绝 .. / 盘符 / 绝对路径。"""
    parts: list[str] = []
    for part in rel.replace("\\", "/").split("/"):
        part = part.strip()
        if not part or part in (".", ".."):
            continue
        if ":" in part:          # 去掉盘符
            continue
        parts.append(part)
    path = os.path.join(base, *parts) if parts else base
    base_abs = os.path.abspath(base)
    if not os.path.abspath(path).startswith(base_abs):
        raise ValueError("目标路径越界")
    return path


def _unique(path: str) -> str:
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    for i in range(1, 1000):
        cand = f"{stem}.{i}{ext}"
        if not os.path.exists(cand):
            return cand
    return path


class Controller:
    def __init__(
        self,
        out_dir: str,
        psk: bytes,
        *,
        mode: str = "direct",
        port: int = 45800,
        relay_host: str = "",
        relay_port: int = 9000,
        room: str = "",
        on_event: Event | None = None,
    ) -> None:
        self.out_dir = os.path.abspath(out_dir)
        self.psk = psk
        self.mode = mode
        self.port = port
        self.relay_host = relay_host
        self.relay_port = relay_port
        self.room = room
        self.on_event: Event = on_event or (lambda k, d: None)

        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._srv = None
        self._sessions: list[Channel] = []
        self._sess_lock = threading.Lock()
        self.recv_count = 0
        self.recv_bytes = 0

    # ---------- 生命周期 ----------
    def start(self) -> None:
        self._stop.clear()
        os.makedirs(self.out_dir, exist_ok=True)
        target = self._serve_relay if self.mode == "relay" else self._serve_direct
        self._thread = threading.Thread(target=target, name="controller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._srv is not None:
            try:
                self._srv.close()
            except OSError:
                pass
        # 会话现在是无限等待的，停止时主动 shutdown 才能把线程叫醒
        with self._sess_lock:
            sessions = list(self._sessions)
        for ch in sessions:
            ch.close()

    # ---------- 直连模式 ----------
    def _serve_direct(self) -> None:
        try:
            self._srv = listen(self.port)
        except OSError as exc:
            _log(self.on_event, "err", f"端口 {self.port} 监听失败：{exc}")
            self.on_event("status", {"state": "error", "detail": f"端口 {self.port} 被占用"})
            return
        _log(self.on_event, "ok", f"已监听 0.0.0.0:{self.port}，等待发送端连接")
        self.on_event("status", {"state": "listening", "detail": f"端口 {self.port}"})
        while not self._stop.is_set():
            try:
                sock, addr = self._srv.accept()
            except OSError:
                continue
            _log(self.on_event, "info", f"收到连接：{addr[0]}")
            threading.Thread(target=self._handle, args=(sock,), daemon=True).start()

    # ---------- 中继模式 ----------
    def _serve_relay(self) -> None:
        while not self._stop.is_set():
            try:
                sock = connect_relay(self.relay_host, self.relay_port, self.room, b"C")
            except OSError as exc:
                _log(self.on_event, "warn", f"连接中继失败：{exc}")
                self.on_event("status", {"state": "offline", "detail": "中继不可达"})
                if self._stop.wait(5):
                    break
                continue
            _log(self.on_event, "info", f"已连上中继 {self.relay_host}:{self.relay_port}，等待发送端…")
            self.on_event("status", {"state": "listening", "detail": "已连接中继"})
            self._handle(sock)
            if self._stop.wait(2):
                break

    # ---------- 会话 ----------
    def _handle(self, sock) -> None:
        ch = Channel(sock)
        try:
            peer = server_handshake(ch, self.psk)
            _log(self.on_event, "ok", f"发送端 {peer} 认证通过（端到端加密）")
            self.on_event("status", {"state": "connected", "detail": f"已连接 {peer}"})
        except (PermissionError, ConnectionError, ValueError, OSError) as exc:
            _log(self.on_event, "warn", f"握手失败：{exc}")
            ch.close()
            return

        with self._sess_lock:
            self._sessions.append(ch)

        cur_file = None
        tmp_path = ""
        meta_path = ""
        final_path = ""
        declared = 0
        written = 0
        started = 0.0

        try:
            while not self._stop.is_set():
                obj, body = ch.recv()
                kind = obj.get("t")

                if kind == "file_begin":
                    if cur_file:
                        cur_file.close()   # 保留 .part，留给断点续传
                        cur_file = None
                    rel = obj.get("path", "")
                    want_sha = obj.get("sha", "")
                    declared = int(obj.get("size", 0))
                    final_path = _unique(safe_join(self.out_dir, rel))
                    os.makedirs(os.path.dirname(final_path), exist_ok=True)
                    tmp_path = final_path + ".part"
                    meta_path = tmp_path + ".json"

                    offset = 0
                    if os.path.exists(tmp_path) and os.path.exists(meta_path):
                        try:
                            with open(meta_path, "r", encoding="utf-8") as f:
                                meta = json.load(f)
                            if (meta.get("sha") == want_sha
                                    and int(meta.get("size", -1)) == declared):
                                offset = os.path.getsize(tmp_path)
                            else:
                                _cleanup(tmp_path)
                                _cleanup(meta_path)
                        except (OSError, ValueError):
                            offset = 0

                    if offset > 0:
                        cur_file = open(tmp_path, "ab")
                        written = offset
                        ch.send({"t": "resume", "n": offset})
                        _log(self.on_event, "info",
                             f"续传 {rel}：已有 {human_size(offset)}")
                    else:
                        _cleanup(tmp_path)
                        cur_file = open(tmp_path, "wb")
                        written = 0
                        try:
                            with open(meta_path, "w", encoding="utf-8") as f:
                                json.dump({"sha": want_sha, "size": declared}, f)
                        except OSError:
                            pass
                        ch.send({"t": "ack", "ok": True, "n": 0})
                        _log(self.on_event, "info", f"接收 {rel}（{human_size(declared)}）")
                    started = time.time()

                elif kind == "chunk" and cur_file:
                    cur_file.write(body)
                    written += len(body)
                    self.on_event("progress", {
                        "name": os.path.basename(final_path), "sent": written, "total": declared,
                        "speed": written / max(1e-6, time.time() - started),
                    })

                elif kind == "file_end" and cur_file:
                    cur_file.close()
                    cur_file = None
                    from .core import sha256_file
                    digest = sha256_file(tmp_path) if os.path.exists(tmp_path) else ""
                    if written == declared and digest == obj.get("sha"):
                        os.replace(tmp_path, final_path)
                        _cleanup(meta_path)
                        self.recv_count += 1
                        self.recv_bytes += written
                        ch.send({"t": "ack", "ok": True})
                        _log(self.on_event, "ok", f"已保存 {final_path}")
                        self.on_event("file", {"name": final_path, "size": written, "ok": True})
                    elif written < declared:
                        # 数据不完整：保留 .part 与 meta，下次连接可续传
                        ch.send({"t": "ack", "ok": False, "msg": "数据不完整，保留断点"})
                        _log(self.on_event, "warn",
                             f"数据不完整，已保留断点：{final_path}")
                    else:
                        _cleanup(tmp_path)
                        _cleanup(meta_path)
                        ch.send({"t": "ack", "ok": False, "msg": "摘要校验失败"})
                        _log(self.on_event, "err", f"校验失败已丢弃：{final_path}")
        except (ConnectionError, ValueError, OSError) as exc:
            _log(self.on_event, "warn", f"会话结束：{exc}")
        finally:
            if cur_file:
                cur_file.close()   # 断线时保留 .part 供续传
            with self._sess_lock:
                if ch in self._sessions:
                    self._sessions.remove(ch)
            ch.close()
            self.on_event("status", {"state": "listening" if self.mode == "direct" else "idle",
                                     "detail": "等待连接"})


def _cleanup(path: str) -> None:
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass
