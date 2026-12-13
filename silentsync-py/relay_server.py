"""relay_server.py — 一键部署在公网 VPS 上的中继（无需公网 IP 也能互传）

用法：
    python relay_server.py --port 9000
两端都主动连接它，按“房间号”配对，中继只转发密文，看不到内容。

自建/公网部署后，GUI 里连接方式选“中继”，填 VPS 地址 + 端口 + 同一个房间号即可。
"""

from __future__ import annotations

import argparse
import socket
import threading
import time

MAGIC = b"SSR1"
ROOM_TTL = 300  # 秒


class Room:
    __slots__ = ("agent", "controller", "created")

    def __init__(self) -> None:
        self.agent: socket.socket | None = None
        self.controller: socket.socket | None = None
        self.created = time.time()


_lock = threading.Lock()
_rooms: dict[str, Room] = {}


def pump(src: socket.socket, dst: socket.socket) -> None:
    try:
        src.settimeout(None)      # 空闲多久都不主动断开
        dst.settimeout(None)
        src.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        dst.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for s in (src, dst):
            try:
                s.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 30000, 5000))
            except (OSError, AttributeError):
                pass
    except OSError:
        pass
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def handle(conn: socket.socket, addr) -> None:
    try:
        conn.settimeout(30)
        head = b""
        while len(head) < 21:
            b = conn.recv(21 - len(head))
            if not b:
                conn.close()
                return
            head += b
        if head[:4] != MAGIC:
            conn.close()
            return
        role = head[4:5]
        room_id = head[5:21].decode("ascii", "ignore").strip("\x00 ").lower()
        if role not in (b"A", b"C") or not room_id:
            conn.close()
            return

        with _lock:
            room = _rooms.setdefault(room_id, Room())
            if role == b"A":
                if room.agent is not None:
                    conn.close()
                    return
                room.agent = conn
            else:
                if room.controller is not None:
                    conn.close()
                    return
                room.controller = conn

            if room.agent and room.controller:
                _rooms.pop(room_id, None)
                a, c = room.agent, room.controller
                print(f"[+] 房间 {room_id[:8]} 配对成功 {addr[0]}", flush=True)
                threading.Thread(target=pump, args=(a, c), daemon=True).start()
                threading.Thread(target=pump, args=(c, a), daemon=True).start()
            else:
                print(f"[.] 房间 {room_id[:8]} 等待对端（{role.decode()}）", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[!] {addr[0]} 处理失败：{exc}", flush=True)
        try:
            conn.close()
        except OSError:
            pass


def janitor() -> None:
    while True:
        time.sleep(30)
        now = time.time()
        with _lock:
            for rid, room in list(_rooms.items()):
                if now - room.created > ROOM_TTL:
                    for s in (room.agent, room.controller):
                        if s:
                            try:
                                s.close()
                            except OSError:
                                pass
                    _rooms.pop(rid, None)
                    print(f"[-] 房间 {rid[:8]} 超时清理", flush=True)


def serve(port: int) -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", port))
    srv.listen(32)
    print(f"SilentSync 中继已启动，监听 0.0.0.0:{port}")
    print("两端在 GUI 里都选“中继”，填同一房间号即可。")
    threading.Thread(target=janitor, daemon=True).start()
    while True:
        conn, addr = srv.accept()
        threading.Thread(target=handle, args=(conn, addr), daemon=True).start()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="SilentSync 中继服务器")
    ap.add_argument("--port", type=int, default=9000)
    args = ap.parse_args()
    try:
        serve(args.port)
    except KeyboardInterrupt:
        print("\n已停止")
