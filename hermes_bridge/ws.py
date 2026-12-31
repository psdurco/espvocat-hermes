"""Hand-rolled RFC6455 WebSocket helpers (server side) - stdlib only.

Only what the xiaozhi protocol needs: text/binary frames, ping/pong, close.
No extensions, no fragmentation on send, fragmentation tolerated on receive.
"""

from __future__ import annotations

import base64
import hashlib
import socket
import struct
import threading

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BIN = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class WSError(ConnectionError):
    pass


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise WSError("peer closed")
        buf += chunk
    return bytes(buf)


class WSConnection:
    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self._send_lock = threading.Lock()
        self.closed = False

    # ---------- receive ----------
    def recv(self) -> tuple[int, bytes] | None:
        """Return (opcode, payload) or None when the peer closed."""
        frag_opcode = None
        frag = bytearray()
        while True:
            try:
                hdr = _recv_exact(self.sock, 2)
            except (WSError, OSError):
                return None
            b1, b2 = hdr[0], hdr[1]
            fin = b1 & 0x80
            opcode = b1 & 0x0F
            masked = b2 & 0x80
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack(">H", _recv_exact(self.sock, 2))[0]
            elif length == 127:
                length = struct.unpack(">Q", _recv_exact(self.sock, 8))[0]
            mask = _recv_exact(self.sock, 4) if masked else None
            payload = _recv_exact(self.sock, length) if length else b""
            if mask:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))

            if opcode == OP_PING:
                self.send_binary(payload, opcode=OP_PONG)
                continue
            if opcode == OP_PONG:
                continue
            if opcode == OP_CLOSE:
                self.close()
                return None
            if opcode == OP_CONT:
                frag += payload
                if fin:
                    out = (frag_opcode, bytes(frag))
                    frag_opcode, frag = None, bytearray()
                    return out
                continue
            if not fin:
                frag_opcode = opcode
                frag = bytearray(payload)
                continue
            return opcode, payload

    # ---------- send ----------
    def _frame(self, opcode: int, payload: bytes) -> bytes:
        header = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header.append(n)
        elif n < 65536:
            header.append(126)
            header += struct.pack(">H", n)
        else:
            header.append(127)
            header += struct.pack(">Q", n)
        return bytes(header) + payload

    def send_binary(self, payload: bytes, opcode: int = OP_BIN) -> None:
        if self.closed:
            return
        try:
            with self._send_lock:
                self.sock.sendall(self._frame(opcode, payload))
        except OSError:
            self.closed = True

    def send_text(self, text: str) -> None:
        self.send_binary(text.encode("utf-8"), opcode=OP_TEXT)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            with self._send_lock:
                self.sock.sendall(self._frame(OP_CLOSE, b"\x03\xe8"))
        except OSError:
            pass
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
