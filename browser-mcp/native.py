#!/usr/local/bin/python3
"""Chrome native messaging host. Only one profile owns the private socket."""
import base64
import fcntl
import json
import os
from pathlib import Path
import select
import socket
import struct
import sys
import uuid

from settings import authorize

STATE = Path(__file__).resolve().parent / "state"
SOCKET = str(STATE / "reader.sock")
MAX_REQUEST = 4 * 1024 * 1024
MAX_FRAME = 12 * 1024 * 1024


def frame(obj):
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
    return struct.pack("=I", len(raw)) + raw


def receive(stream, limit=MAX_FRAME):
    def take(n):
        buf = stream.read(n)
        if len(buf) != n:
            raise EOFError()
        return buf

    length, = struct.unpack("=I", take(4))
    if not 0 < length <= limit:
        raise ValueError("invalid_frame")
    return json.loads(take(length))


def send_request(out, key, request):
    # Native Messaging limits each host-to-extension message to 1 MiB.
    packet = frame({"id": key, "request": request})
    if len(packet) <= 1024 * 1024:
        out.write(packet)
    else:
        payload = base64.b64encode(frame(request)[4:]).decode("ascii")
        step = 768 * 1024
        for offset in range(0, len(payload), step):
            out.write(frame(dict(id=key, offset=offset, chunk=payload[offset:offset + step],
                                 last=offset + step >= len(payload))))
    out.flush()


def exchange(conn, browser, out):
    conn.settimeout(3)
    with conn.makefile("rb") as stream:
        request = receive(stream, MAX_REQUEST)
    if not isinstance(request, dict):
        raise ValueError("invalid_request")
    authorize(request)
    key = uuid.uuid4().hex
    send_request(out, key, request)
    # 超时后退出，使扩展重连，避免迟到的回复被下一次调用接收。
    if not select.select([browser], [], [], 23)[0]:
        raise SystemExit(1)
    reply = receive(browser)
    if reply.pop("id", None) != key:
        raise SystemExit(1)
    conn.sendall(frame(reply))


def serve():
    os.umask(0o077)
    STATE.mkdir(mode=0o700, exist_ok=True)
    if STATE.is_symlink() or STATE.stat().st_uid != os.getuid() or STATE.stat().st_mode & 0o077:
        raise SystemExit("Unsafe state directory")
    browser = sys.stdin.buffer
    with (STATE / "host.lock").open("a") as lock, socket.socket(socket.AF_UNIX) as listener:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        Path(SOCKET).unlink(missing_ok=True)
        listener.bind(SOCKET)
        listener.listen(8)
        try:
            while True:
                readable = select.select([browser, listener], [], [])[0]
                if browser in readable:
                    return
                conn, _ = listener.accept()
                with conn:
                    try:
                        exchange(conn, browser, sys.stdout.buffer)
                    except (OSError, EOFError, ValueError):
                        continue
        finally:
            Path(SOCKET).unlink(missing_ok=True)


if __name__ == "__main__":
    serve()
