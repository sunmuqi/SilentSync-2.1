"""transport.py — 地址解析、直连 / 中继（NAT 穿透）连接与监听"""

from __future__ import annotations

import ipaddress
import socket
import unicodedata

from .core import RELAY_MAGIC


def normalize_host(raw: str, default_port: int | None = None) -> tuple[str, int | None]:
    """把用户可能填错的东西尽量修正：

    - 前后空格、引号
    - 全角字符（：１２７．０．０．１）
    - 带协议头 http:// / https:// / tcp://
    - 末尾斜杠、路径
    - 顺手把 "192.168.1.5:45800" 拆成 host + port
    """
    s = unicodedata.normalize("NFKC", raw or "").strip().strip("\"'").strip()
    for prefix in ("http://", "https://", "tcp://", "TCP://"):
        if s.lower().startswith(prefix):
            s = s[len(prefix):]
    s = s.split("/", 1)[0].strip()

    port: int | None = None
    if s.startswith("["):            # [IPv6]:port
        end = s.find("]")
        if end > 0:
            host = s[1:end]
            rest = s[end + 1:].lstrip(":")
            if rest.isdigit():
                port = int(rest)
            return host, port
    if s.count(":") == 1:            # host:port（IPv4/域名）
        host, _, maybe = s.partition(":")
        if maybe.strip().isdigit():
            return host.strip(), int(maybe.strip())
    return s, port


def describe_host_error(host: str) -> str:
    if not host:
        return "地址是空的"
    if any("\u4e00" <= ch <= "\u9fff" for ch in host):
        return f"地址里有中文：「{host}」，请填 IP（如 192.168.1.5）或英文域名"
    if host.count(":") > 1 and not host.startswith("["):
        return f"「{host}」看起来是 IPv6，请用 [地址] 包裹，或改用 IPv4"
    return f"解析不出「{host}」，请检查是不是打错了、或者这台机器能不能访问到它"


def _tune(s: socket.socket) -> socket.socket:
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    s.settimeout(30)
    return s


def connect_direct(host: str, port: int, timeout: float = 8.0) -> socket.socket:
    h, p = normalize_host(host)
    s = socket.create_connection((h, p or port), timeout)
    return _tune(s)


def connect_relay(relay_host: str, relay_port: int, room: str, role: bytes,
                  timeout: float = 10.0) -> socket.socket:
    """role: b'A' 发送端 / b'C' 接收端；中继按房间号把两条连接对接。

    握手头固定 21 字节：MAGIC(4) + role(1) + room_ascii(16)
    """
    h, p = normalize_host(relay_host)
    room_bytes = (room or "").strip().encode("ascii", "ignore")[:16].ljust(16, b"0")
    s = socket.create_connection((h, p or relay_port), timeout)
    s.sendall(RELAY_MAGIC + role + room_bytes)
    # 配对成功后中继才开始转发，这里不读，后续握手会自然阻塞等待
    return _tune(s)


def probe(host: str, port: int, timeout: float = 4.0) -> tuple[bool, str]:
    """「测试」按钮用：先解析再连，返回人能看懂的结果。"""
    h, p = normalize_host(host)
    port = p or port
    if not h:
        return False, "地址是空的"
    try:
        infos = socket.getaddrinfo(h, port, proto=socket.IPPROTO_TCP)
        addr = infos[0][4][0]
    except socket.gaierror as exc:
        return False, f"解析失败：{describe_host_error(h)}（{exc}）"

    try:
        s = socket.create_connection((addr, port), timeout)
        s.close()
        return True, f"解析到 {addr}，端口 {port} 可以连通"
    except socket.timeout:
        return False, f"解析到 {addr}，但 {port} 端口连不上（超时，可能被防火墙拦了）"
    except OSError as exc:
        return False, f"解析到 {addr}，但 {port} 端口连不上：{exc.strerror or exc}"


def listen(port: int, backlog: int = 8) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", port))
    s.listen(backlog)
    s.settimeout(1.0)
    return s
