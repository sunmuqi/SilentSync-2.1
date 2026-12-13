"""core.py — 协议、握手与端到端加密通道

帧格式（加密后）：
    [4B total][8B seq][12B nonce][ciphertext + 16B tag]
    AAD = seq(8) || total(4)
明文消息：JSON + 可选二进制 body
"""

from __future__ import annotations

import hashlib
import hmac as hmaclib
import json
import os
import socket
import struct
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAX_FRAME = 8 * 1024 * 1024
CHUNK = 64 * 1024
PROTO_VERSION = 1
RELAY_MAGIC = b"SSR1"


def hmac256(key: bytes, msg: bytes) -> bytes:
    return hmaclib.new(key, msg, hashlib.sha256).digest()


def key_fingerprint(psk: bytes) -> str:
    """密钥指纹：给两端比对用，一眼看出是不是同一个密钥。"""
    return hashlib.sha256(psk).hexdigest()[:8]


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def human_size(n: float) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    while n >= 1024 and i < len(units) - 1:
        n /= 1024.0
        i += 1
    return f"{n:.1f} {units[i]}" if i else f"{int(n)} B"


class Channel:
    """已认证的加密通道。"""

    def __init__(self, sock: socket.socket):
        self.s = sock
        self.aead: AESGCM | None = None
        self.send_seq = 0
        self.recv_seq = 0
        self.peer_id = ""

    # ---------- 底层读写 ----------
    def _recv_exact(self, n: int) -> bytes:
        chunks = []
        got = 0
        while got < n:
            b = self.s.recv(n - got)
            if not b:
                raise ConnectionError("连接已断开")
            chunks.append(b)
            got += len(b)
        return b"".join(chunks)

    def _send_frame(self, payload: bytes) -> None:
        self.s.sendall(struct.pack("<I", len(payload)) + payload)

    def _recv_frame(self) -> bytes:
        (n,) = struct.unpack("<I", self._recv_exact(4))
        if n == 0 or n > MAX_FRAME:
            raise ConnectionError("帧长度非法")
        return self._recv_exact(n)

    # ---------- 明文（仅握手阶段） ----------
    def send_plain(self, obj: dict) -> None:
        self._send_frame(json.dumps(obj).encode("utf-8"))

    def recv_plain(self) -> dict:
        return json.loads(self._recv_frame().decode("utf-8"))

    # ---------- 加密帧 ----------
    def send(self, obj: dict, body: bytes = b"") -> None:
        head = json.dumps(obj).encode("utf-8")
        payload = struct.pack("<I", len(head)) + head + body
        seq = self.send_seq
        self.send_seq += 1
        nonce = os.urandom(12)
        total = 8 + 12 + len(payload) + 16
        aad = struct.pack("<Q", seq) + struct.pack("<I", total)
        ct = self.aead.encrypt(nonce, payload, aad)
        self.s.sendall(struct.pack("<I", total) + struct.pack("<Q", seq) + nonce + ct)

    def recv(self) -> tuple[dict, bytes]:
        (total,) = struct.unpack("<I", self._recv_exact(4))
        if total < 36 or total > MAX_FRAME:
            raise ConnectionError("帧长度非法")
        rest = self._recv_exact(total)
        (seq,) = struct.unpack("<Q", rest[:8])
        if seq != self.recv_seq:
            raise ConnectionError("帧序号异常（疑似重放）")
        nonce, ct = rest[8:20], rest[20:]
        aad = struct.pack("<Q", seq) + struct.pack("<I", total)
        payload = self.aead.decrypt(nonce, ct, aad)
        self.recv_seq += 1
        (jlen,) = struct.unpack("<I", payload[:4])
        obj = json.loads(payload[4:4 + jlen].decode("utf-8"))
        return obj, payload[4 + jlen:]

    @property
    def valid(self) -> bool:
        try:
            return self.s is not None and self.s.fileno() != -1
        except OSError:
            return False

    def close(self) -> None:
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.s.close()
        except OSError:
            pass


def keepalive(sock: socket.socket, idle_ms: int = 30000, interval_ms: int = 5000) -> None:
    """握手完成后切换成"永久在线"模式：

    - 不再有 recv 超时（空闲多久都不断线）
    - 打开 TCP keepalive，真正断网/对方掉电时才由系统探测出来
    """
    sock.settimeout(None)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, "SIO_KEEPALIVE_VALS"):   # Windows
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, idle_ms, interval_ms))
        else:                                       # Linux/macOS
            for opt, val in ((socket.TCP_KEEPIDLE, idle_ms // 1000),
                             (socket.TCP_KEEPINTVL, max(1, interval_ms // 1000)),
                             (socket.TCP_KEEPCNT, 5)):
                if hasattr(socket, opt):
                    sock.setsockopt(socket.IPPROTO_TCP, opt, val)
    except OSError:
        pass


def client_handshake(ch: Channel, psk: bytes, agent_id: str, timeout: float = 20.0) -> None:
    ch.s.settimeout(timeout)
    na = os.urandom(16)
    ch.send_plain({"t": "hello", "v": PROTO_VERSION, "id": agent_id, "na": na.hex()})
    msg = ch.recv_plain()
    if msg.get("t") != "auth":
        raise PermissionError("握手失败：对方未返回认证信息")
    nb = bytes.fromhex(msg.get("nb", ""))
    if len(nb) != 16:
        raise PermissionError("握手失败：随机数非法")
    expect = hmac256(psk, b"controller" + na + nb)
    if not hmaclib.compare_digest(msg.get("mac", ""), expect.hex()):
        mine = key_fingerprint(psk)
        theirs = msg.get("fp") or "未知（对方版本较旧）"
        raise PermissionError(
            f"认证失败：两端密钥不一致（本机 {mine}，对方 {theirs}）——请把一端的密钥复制到另一端")
    ch.send_plain({"t": "authok", "mac": hmac256(psk, b"agent" + na + nb).hex(),
                   "fp": key_fingerprint(psk)})
    ch.aead = AESGCM(hmac256(psk, b"session" + na + nb))
    keepalive(ch.s)


def server_handshake(ch: Channel, psk: bytes, timeout: float = 20.0) -> str:
    ch.s.settimeout(timeout)
    hello = ch.recv_plain()
    if hello.get("t") != "hello":
        raise PermissionError("握手失败：对方未发送 HELLO")
    if hello.get("v") != PROTO_VERSION:
        raise PermissionError(f"协议版本不匹配：对方 {hello.get('v')}")
    na = bytes.fromhex(hello.get("na", ""))
    if len(na) != 16:
        raise PermissionError("握手失败：随机数非法")
    nb = os.urandom(16)
    ch.send_plain({"t": "auth", "nb": nb.hex(),
                   "mac": hmac256(psk, b"controller" + na + nb).hex(),
                   "fp": key_fingerprint(psk)})
    ok = None
    try:
        ok = ch.recv_plain()
    except (ConnectionError, ValueError, OSError):
        # 客户端校验我们的 AUTH 失败后会直接断开，这里给个可判断的提示
        raise PermissionError(
            f"对方在认证阶段断开：通常是两端密钥不一致"
            f"（本机指纹 {key_fingerprint(psk)}，请和对方比对）") from None
    if ok.get("t") != "authok":
        raise PermissionError("握手失败：客户端未确认")
    expect = hmac256(psk, b"agent" + na + nb)
    if not hmaclib.compare_digest(ok.get("mac", ""), expect.hex()):
        mine = key_fingerprint(psk)
        theirs = ok.get("fp") or "未知（对方版本较旧）"
        raise PermissionError(
            f"认证失败：两端密钥不一致（本机 {mine}，对方 {theirs}）——请把一端的密钥复制到另一端")
    ch.aead = AESGCM(hmac256(psk, b"session" + na + nb))
    ch.peer_id = hello.get("id", "unknown")
    keepalive(ch.s)
    return ch.peer_id
