"""A scripted IMAP server for tests, driven by the real ``imaplib`` client.

The client talks to the server over a socket pair, so tests see the exact
bytes ``imaplib`` puts on the wire, including literals (``{n}`` followed by a
continuation and the raw bytes). Only what the email tests need is answered:
CAPABILITY, SELECT/EXAMINE, LOGOUT and UID SEARCH; SEARCH replies come from a callback.

    def on_search(criteria: bytes, literal: bytes | None) -> list[int] | str:
        ...  # UIDs, or a tagged status line like "NO [BADCHARSET (US-ASCII)]"

    with fake_imap(on_search, capabilities=("IMAP4rev1",)) as (conn, commands):
        conn.uid("SEARCH", None, "ALL")
"""

from __future__ import annotations

import contextlib
import imaplib
import re
import socket
import threading
from typing import Callable, Iterator

_LITERAL_RE = re.compile(rb"\{(\d+)\}$")


class _Client(imaplib.IMAP4):
    def __init__(self, sock: socket.socket):
        self._test_sock = sock
        super().__init__("fake-imap", 143)

    # Only the socket is swapped. ``open`` stays imaplib's own: the reader it
    # sets up is named differently from Python 3.14 on.
    def _create_socket(self, timeout):
        return self._test_sock


def _serve(sock: socket.socket, on_search, capabilities, commands: list) -> None:
    rfile = sock.makefile("rb")
    caps = " ".join(capabilities)
    sock.sendall(f"* PREAUTH [CAPABILITY {caps}] fake ready\r\n".encode())
    try:
        while True:
            line = rfile.readline()
            if not line:
                return
            line = line.rstrip(b"\r\n")
            literal = None
            match = _LITERAL_RE.search(line)
            if match:
                sock.sendall(b"+ go ahead\r\n")
                literal = rfile.read(int(match.group(1)))
                rfile.readline()  # the CRLF that ends the command
                line = line[: match.start()].rstrip()
            tag, _, rest = line.partition(b" ")
            verb = rest.split(b" ", 1)[0].upper()
            if verb != b"LOGOUT":
                commands.append((rest, literal))
            if verb == b"CAPABILITY":
                sock.sendall(f"* CAPABILITY {caps}\r\n".encode() + tag + b" OK done\r\n")
            elif verb in (b"SELECT", b"EXAMINE"):
                sock.sendall(b"* 3 EXISTS\r\n" + tag + b" OK [READ-WRITE] selected\r\n")
            elif verb == b"LOGOUT":
                sock.sendall(b"* BYE bye\r\n" + tag + b" OK bye\r\n")
                return
            elif rest.upper().startswith(b"UID SEARCH"):
                result = on_search(rest[len(b"UID SEARCH "):], literal)
                if isinstance(result, str):
                    sock.sendall(tag + b" " + result.encode() + b"\r\n")
                else:
                    uids = " ".join(str(u) for u in result)
                    sock.sendall(f"* SEARCH {uids}".rstrip().encode() + b"\r\n" + tag + b" OK done\r\n")
            else:
                sock.sendall(tag + b" BAD unsupported in fake\r\n")
    except OSError:
        return
    finally:
        rfile.close()


@contextlib.contextmanager
def fake_imap(
    on_search: Callable[[bytes, bytes | None], "list[int] | str"],
    *,
    capabilities=("IMAP4rev1",),
) -> Iterator[tuple[imaplib.IMAP4, list]]:
    """Yield ``(selected imaplib connection, recorded commands)``.

    Each recorded command is ``(command without tag, literal bytes or None)``.
    """
    client_sock, server_sock = socket.socketpair()
    client_sock.settimeout(5)
    commands: list = []
    thread = threading.Thread(
        target=_serve, args=(server_sock, on_search, capabilities, commands), daemon=True
    )
    thread.start()
    conn = _Client(client_sock)
    try:
        conn.select("INBOX")
        commands.clear()
        yield conn, commands
    finally:
        with contextlib.suppress(Exception):
            conn.logout()
        with contextlib.suppress(OSError):
            client_sock.shutdown(socket.SHUT_RDWR)  # ends the server's read
        client_sock.close()
        server_sock.close()
        thread.join(timeout=5)
