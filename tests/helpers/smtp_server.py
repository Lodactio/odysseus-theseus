"""A small SMTP server on 127.0.0.1 that can refuse recipients and break the
connection at a chosen moment."""

from __future__ import annotations

import email
import socket
import threading
from email import policy
from typing import NamedTuple


class Delivery(NamedTuple):
    sender: str
    recipients: list[str]
    raw: bytes

    @property
    def message(self):
        return email.message_from_bytes(self.raw, policy=policy.default)


def _address(line: bytes) -> str:
    return line.decode().split("<", 1)[1].split(">", 1)[0]


class SmtpServer:
    """``messages`` holds what arrived, also when the answer to it was lost.

    ``after_data`` is the reply to a message, or None to hang up instead.
    ``drop_at`` is a command (``b"MAIL"``) at which to hang up. ``refuse`` are
    addresses that do not exist. ``gate``, when set, is waited for before the
    reply to a message."""

    def __init__(self, after_data=b"250 ok\r\n", on_quit=b"221 bye\r\n", drop_at=b"", refuse=()):
        self.after_data, self.on_quit, self.drop_at, self.refuse = after_data, on_quit, drop_at, set(refuse)
        self.messages: list[Delivery] = []
        self.gate: threading.Event | None = None
        self.receiving = threading.Event()
        self.logins = 0
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    @property
    def account(self) -> dict:
        """The fields of an account that sends through this server."""
        return {"smtp_host": "127.0.0.1", "smtp_port": self.port, "smtp_security": "none", "smtp_user": "alice",
                "smtp_password": "secret"}

    def _serve(self):
        while True:
            try:
                sock, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._session, args=(sock,), daemon=True).start()

    def _session(self, sock):
        try:
            with sock, sock.makefile("rb") as lines:
                self._talk(sock, lines)
        except OSError:
            pass

    def _talk(self, sock, lines):
        sender, recipients = "", []
        sock.sendall(b"220 ready\r\n")
        for line in lines:
            verb = line[:4].strip().upper()
            if self.drop_at and verb == self.drop_at:
                return
            if verb == b"EHLO":
                sock.sendall(b"250-localhost\r\n250 AUTH PLAIN\r\n")
            elif verb == b"AUTH":
                self.logins += 1
                sock.sendall(b"235 ok\r\n")
            elif verb == b"MAIL":
                sender, recipients = _address(line), []
                sock.sendall(b"250 ok\r\n")
            elif verb == b"RCPT":
                known = _address(line) not in self.refuse
                if known:
                    recipients.append(_address(line))
                sock.sendall(b"250 ok\r\n" if known else b"550 no such user\r\n")
            elif verb == b"DATA":
                sock.sendall(b"354 go on\r\n")
                body = []
                for part in lines:
                    if part == b".\r\n":
                        break
                    body.append(part[1:] if part.startswith(b"..") else part)
                self.messages.append(Delivery(sender, recipients, b"".join(body)))
                self.receiving.set()
                if self.gate is not None:
                    self.gate.wait(10)
                if self.after_data is None:
                    return
                sock.sendall(self.after_data)
            elif verb == b"QUIT":
                sock.sendall(self.on_quit)
                return
            else:
                sock.sendall(b"250 ok\r\n")

    def close(self):
        self._listener.close()
