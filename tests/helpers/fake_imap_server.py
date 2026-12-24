"""An in-memory IMAP server on 127.0.0.1 for end-to-end mail tests.

Unlike ``tests.helpers.fake_imap`` (a scripted socket pair for one
``imaplib`` client), this listens on a real TCP port, so the production
connect path runs unchanged: the policy socket, LOGIN or AUTHENTICATE
XOAUTH2, then IMAPClient or ``imaplib`` commands. It keeps a small mailbox
model and answers the subset of IMAP4rev1 the email code uses: CAPABILITY,
LOGIN, AUTHENTICATE XOAUTH2, ENABLE, LIST, CREATE, SELECT/EXAMINE, UID SEARCH, UID
FETCH, UID STORE, UID COPY, UID MOVE, EXPUNGE, UID EXPUNGE, APPEND, NOOP,
CLOSE and LOGOUT.

With ``CONDSTORE`` in ``capabilities`` every change bumps a per-folder
HIGHESTMODSEQ (RFC 7162): SELECT reports it once ``ENABLE CONDSTORE`` was
sent (or always, with ``report_modseq="always"``), and ``UID FETCH ...
(CHANGEDSINCE n)`` returns only messages changed after ``n``.
``set_flags`` and ``expunge`` change the mailbox as another client would.

    server = FakeImapServer(capabilities=("IMAP4rev1", "MOVE"))
    server.add_folder("Sent", flags=("\\\\Sent",))
    uid = server.add_message("INBOX", raw_bytes, flags=("\\\\Seen",))
    with server:
        ...  # connect to ("127.0.0.1", server.port) as user/password
    server.commands  # [b"UID FETCH 1 (BODY.PEEK[])", ...] without tags

Search understands ALL, SEEN/UNSEEN, ANSWERED/UNANSWERED, FLAGGED, DELETED,
FROM/TO/CC/SUBJECT/TEXT/BODY, HEADER, NOT, OR, UID sets and parenthesised
groups; date keys (SINCE, BEFORE, SENTSINCE...) match everything.
"""

from __future__ import annotations

import base64
import email
import email.policy
import email.utils
import re
import socket
import threading
from dataclasses import dataclass, field

_LITERAL_RE = re.compile(rb"\{(\d+)(\+?)\}\r\n$")


@dataclass
class FakeMessage:
    uid: int
    raw: bytes
    flags: set = field(default_factory=set)
    modseq: int = 1

    def header_bytes(self) -> bytes:
        head, sep, _ = self.raw.partition(b"\r\n\r\n")
        if not sep:
            head, sep, _ = self.raw.partition(b"\n\n")
        return head + sep


@dataclass
class FakeFolder:
    name: str
    flags: tuple = ()
    uidvalidity: int = 1
    uidnext: int = 1
    highestmodseq: int = 1
    messages: dict = field(default_factory=dict)

    def touch(self, msg: "FakeMessage | None" = None) -> None:
        self.highestmodseq += 1
        if msg is not None:
            msg.modseq = self.highestmodseq

    def uids(self) -> list[int]:
        return sorted(self.messages)

    def seq(self, uid: int) -> int:
        return self.uids().index(uid) + 1


class _Entity:
    """One MIME entity of a stored message, split on its own boundaries so a
    section's bytes are exactly the bytes on the wire (RFC 3501 §6.4.5)."""

    def __init__(self, raw: bytes, *, message: bool, default_type: str = "text/plain"):
        if raw.startswith(b"\r\n") or raw.startswith(b"\n"):
            # No header lines: the blank line opens the body.
            blank = 2 if raw.startswith(b"\r\n") else 1
            self.header, self.body = raw[:blank], raw[blank:]
        else:
            for sep in (b"\r\n\r\n", b"\n\n"):
                head, found, body = raw.partition(sep)
                if found:
                    self.header, self.body = head + sep, body
                    break
            else:
                self.header, self.body = raw, b""
        self.message = message
        self.parsed = email.message_from_bytes(self.header)
        if "content-type" not in self.parsed:
            self.parsed.set_default_type(default_type)
        self.mime_type = self.parsed.get_content_type()
        self.children: list[_Entity] = []
        self.inner: _Entity | None = None
        boundary = self.parsed.get_boundary()
        if self.parsed.get_content_maintype() == "multipart" and boundary:
            child_default = "message/rfc822" if self.mime_type == "multipart/digest" else "text/plain"
            for chunk in _split_multipart(self.body, boundary.encode()):
                self.children.append(_Entity(chunk, message=False, default_type=child_default))
        elif self.mime_type == "message/rfc822":
            self.inner = _Entity(self.body, message=True)

    # ── sections ──
    def numbered(self) -> list["_Entity"]:
        """The entities numbered 1..n below this one."""
        target = self.inner if self.inner is not None else self
        if target.children:
            return target.children
        return [target] if target.message else []

    def resolve(self, path: list[str]):
        node = self
        for number in path:
            kids = node.numbered()
            index = int(number) - 1
            if index < 0 or index >= len(kids):
                return None
            node = kids[index]
        return node

    # ── BODYSTRUCTURE ──
    def structure(self) -> bytes:
        if self.children:
            boundary = self.parsed.get_boundary()
            subtype = self.mime_type.split("/", 1)[1]
            return (
                b"(" + b"".join(c.structure() for c in self.children)
                + b" " + _q(subtype.upper()) + b" (" + _q("BOUNDARY") + b" " + _q(boundary) + b")"
                + b" " + self._disposition() + b" NIL NIL)"
            )
        maintype, subtype = self.mime_type.split("/", 1)
        params = [(k, v) for k, v in (self.parsed.get_params() or [])[1:]]
        param_text = (
            b"(" + b" ".join(_q(k.upper()) + b" " + _q(email.utils.collapse_rfc2231_value(v)) for k, v in params) + b")"
            if params else b"NIL"
        )
        cid = self.parsed.get("Content-ID")
        encoding = (self.parsed.get("Content-Transfer-Encoding") or "7bit").strip().upper()
        out = (
            b"(" + _q(maintype.upper()) + b" " + _q(subtype.upper()) + b" " + param_text
            + b" " + (_q(cid) if cid else b"NIL") + b" NIL " + _q(encoding) + b" %d" % len(self.body)
        )
        if self.mime_type == "message/rfc822" and self.inner is not None:
            out += b" (NIL NIL NIL NIL NIL NIL NIL NIL NIL NIL) " + self.inner.structure()
            out += b" %d" % self.body.count(b"\n")
        elif maintype == "text":
            out += b" %d" % self.body.count(b"\n")
        return out + b" NIL " + self._disposition() + b" NIL NIL)"

    def _disposition(self) -> bytes:
        value = self.parsed.get("Content-Disposition")
        if not value:
            return b"NIL"
        kind = self.parsed.get_content_disposition() or "attachment"
        filename = self.parsed.get_param("filename", header="content-disposition")
        params = b"NIL"
        if filename:
            params = b"(" + _q("FILENAME") + b" " + _q(email.utils.collapse_rfc2231_value(filename)) + b")"
        return b"(" + _q(kind.upper()) + b" " + params + b")"


def _split_multipart(body: bytes, boundary: bytes) -> list[bytes]:
    delimiter = re.compile(rb"(?:\A|\r?\n)--" + re.escape(boundary) + rb"(--)?[ \t]*(?:\r?\n|\Z)")
    parts = []
    matches = list(delimiter.finditer(body))
    for this, nxt in zip(matches, matches[1:]):
        if this.group(1):
            break
        parts.append(body[this.end():nxt.start()])
    return parts


def _q(value) -> bytes:
    text = value if isinstance(value, str) else str(value)
    return b'"' + text.encode("utf-8").replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'


class _Literal(bytes):
    """A literal's bytes inside a tokenised command."""


def _tokenize(line: bytes, literals: list[bytes]):
    """Atoms, quoted strings, literals and nested ``(...)`` lists."""
    pos = 0
    stack: list[list] = [[]]
    lit_iter = iter(literals)
    while pos < len(line):
        ch = line[pos:pos + 1]
        if ch == b" ":
            pos += 1
        elif ch == b"(":
            stack.append([])
            pos += 1
        elif ch == b")":
            group = stack.pop()
            stack[-1].append(group)
            pos += 1
        elif ch == b'"':
            out = bytearray()
            pos += 1
            while line[pos:pos + 1] != b'"':
                if line[pos:pos + 1] == b"\\":
                    pos += 1
                out += line[pos:pos + 1]
                pos += 1
            pos += 1
            stack[-1].append(bytes(out))
        elif ch == b"\x00":  # literal placeholder
            stack[-1].append(_Literal(next(lit_iter)))
            pos += 1
        else:
            match = re.match(rb"(?:[^ ()\x00\[]|\[[^\]]*\])+(<[^>]*>)?", line[pos:])
            token = match.group(0)
            stack[-1].append(token)
            pos += len(token)
    return stack[0]


def _uid_set(spec: bytes, uids: list[int]) -> list[int]:
    top = max(uids) if uids else 0
    wanted: set[int] = set()
    for part in spec.split(b","):
        if b":" in part:
            lo, hi = part.split(b":", 1)
            lo_n = top if lo == b"*" else int(lo)
            hi_n = top if hi == b"*" else int(hi)
            lo_n, hi_n = min(lo_n, hi_n), max(lo_n, hi_n)
            wanted.update(u for u in uids if lo_n <= u <= hi_n)
        elif part == b"*":
            if uids:
                wanted.add(top)
        elif part.isdigit():
            wanted.add(int(part))
    return sorted(u for u in wanted if u in uids)


def _quote(name: str) -> bytes:
    return b'"' + name.encode().replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'


def _text(value) -> str:
    return bytes(value).decode("utf-8", "replace") if isinstance(value, (bytes, bytearray)) else str(value)


class FakeImapServer:
    def __init__(
        self,
        *,
        user: str = "alice@example.com",
        password: str = "secret",
        oauth_token: str | None = None,
        capabilities=("IMAP4rev1", "AUTH=XOAUTH2", "MOVE", "UIDPLUS", "IDLE"),
        refuse: dict | None = None,
        ignore_fetch_items=(),
        report_modseq: str = "enabled",
        refuse_fetch_items=(),
    ):
        self.user = user
        self.password = password
        self.oauth_token = oauth_token
        self.capabilities = tuple(capabilities)
        # {"UID MOVE": "NO no thanks"} answers a verb with a fixed status, or
        # with what a function of its arguments returns. After None the server
        # carries the command out.
        self.refuse = dict(refuse or {})
        # Fetch items answered with nothing, as iCloud does for bare RFC822.
        self.ignore_fetch_items = {i.upper().encode() for i in ignore_fetch_items}
        self.report_modseq = report_modseq
        # Fetch items that make the whole UID FETCH fail (BAD), as some
        # servers do for BODYSTRUCTURE.
        self.refuse_fetch_items = {i.upper() for i in refuse_fetch_items}
        self.folders: dict[str, FakeFolder] = {}
        self.commands: list[bytes] = []
        # The connection breaks at this command (counted from 1 in
        # ``commands``), and before it was carried out unless ``drop_after``.
        self.drop_at = 0
        self.drop_after = False
        self.logins: list[tuple[str, str]] = []
        self.connections = 0
        self._lock = threading.RLock()
        self.add_folder("INBOX")
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(8)
        self.port = self._listener.getsockname()[1]
        self._threads: list[threading.Thread] = []
        self._client_socks: list[socket.socket] = []
        self._closed = False
        self._accept_thread = threading.Thread(target=self._accept, daemon=True)
        self._accept_thread.start()

    # ── model ──
    def add_folder(self, name: str, *, flags=(), uidvalidity: int = 1) -> FakeFolder:
        with self._lock:
            folder = FakeFolder(name=name, flags=tuple(flags), uidvalidity=uidvalidity)
            self.folders[name] = folder
            return folder

    def add_message(self, folder: str, raw: bytes, *, flags=(), uid: int | None = None) -> int:
        with self._lock:
            box = self.folders[folder]
            uid = uid if uid is not None else box.uidnext
            msg = FakeMessage(uid=uid, raw=raw, flags=set(flags))
            box.messages[uid] = msg
            box.touch(msg)
            box.uidnext = max(box.uidnext, uid + 1)
            return uid

    def set_flags(self, folder: str, uid: int, flags) -> None:
        """Replace a message's flags as another mail client would."""
        with self._lock:
            box = self.folders[folder]
            msg = box.messages[uid]
            msg.flags = set(flags)
            box.touch(msg)

    def expunge(self, folder: str, uid: int) -> None:
        """Remove a message as another mail client would."""
        with self._lock:
            box = self.folders[folder]
            del box.messages[uid]
            box.touch()

    def uids(self, folder: str) -> list[int]:
        with self._lock:
            return self.folders[folder].uids()

    def flags(self, folder: str, uid: int) -> set:
        with self._lock:
            return set(self.folders[folder].messages[uid].flags)

    # ── lifecycle ──
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._closed = True
        try:
            self._listener.close()
        except OSError:
            pass
        for sock in list(self._client_socks):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()
        for thread in self._threads:
            thread.join(timeout=5)

    def _accept(self):
        while not self._closed:
            try:
                sock, _ = self._listener.accept()
            except OSError:
                return
            self.connections += 1
            self._client_socks.append(sock)
            thread = threading.Thread(target=self._serve, args=(sock,), daemon=True)
            # Started first: close() may join from another thread.
            thread.start()
            self._threads.append(thread)

    # ── protocol ──
    def _serve(self, sock: socket.socket):
        rfile = sock.makefile("rb")
        state = {"auth": False, "folder": None, "readonly": False, "condstore": False}

        def send(data: bytes):
            sock.sendall(data)

        send(b"* OK [CAPABILITY " + " ".join(self.capabilities).encode() + b"] fake IMAP ready\r\n")
        try:
            while True:
                line = rfile.readline()
                if not line:
                    return
                literals: list[bytes] = []
                while True:
                    match = _LITERAL_RE.search(line)
                    if not match:
                        break
                    if not match.group(2):
                        send(b"+ go ahead\r\n")
                    literals.append(rfile.read(int(match.group(1))))
                    line = line[: match.start()] + b"\x00" + rfile.readline()
                line = line.rstrip(b"\r\n")
                tag, _, rest = line.partition(b" ")
                printable = rest.replace(b"\x00", b"{literal}")
                with self._lock:
                    self.commands.append(printable)
                    drop = len(self.commands) == self.drop_at
                if drop:
                    if self.drop_after:
                        self._handle(tag, rest, literals, state, lambda _data: None, rfile)
                    sock.shutdown(socket.SHUT_RDWR)
                    return
                if not self._handle(tag, rest, literals, state, send, rfile):
                    return
        except (OSError, ValueError):
            return
        finally:
            rfile.close()

    def _handle(self, tag, rest, literals, state, send, rfile) -> bool:
        tokens = _tokenize(rest, literals)
        if not tokens:
            send(tag + b" BAD empty\r\n")
            return True
        verb = tokens[0].upper()
        args = tokens[1:]
        if verb == b"UID" and args:
            verb = b"UID " + args[0].upper()
            args = args[1:]
        fixed = self.refuse.get(verb.decode())
        if callable(fixed):
            fixed = fixed(args)
        if fixed:
            send(tag + b" " + fixed.encode() + b"\r\n")
            return True
        ok = tag + b" OK " + verb + b" completed\r\n"
        if verb == b"CAPABILITY":
            send(b"* CAPABILITY " + " ".join(self.capabilities).encode() + b"\r\n" + ok)
        elif verb == b"NOOP":
            send(ok)
        elif verb == b"LOGOUT":
            send(b"* BYE logging out\r\n" + ok)
            return False
        elif verb == b"LOGIN":
            user, password = _text(args[0]), _text(args[1])
            self.logins.append(("LOGIN", user))
            if user == self.user and password == self.password:
                state["auth"] = True
                send(ok)
            else:
                send(tag + b" NO [AUTHENTICATIONFAILED] Invalid credentials (Failure)\r\n")
        elif verb == b"AUTHENTICATE":
            mech = args[0].upper()
            send(b"+ \r\n")
            response = rfile.readline().strip()
            decoded = base64.b64decode(response) if response and response != b"*" else b""
            self.logins.append((mech.decode(), decoded.decode("utf-8", "replace")))
            expected = f"user={self.user}\x01auth=Bearer {self.oauth_token}\x01\x01".encode()
            if mech == b"XOAUTH2" and self.oauth_token is not None and decoded == expected:
                state["auth"] = True
                send(ok)
            else:
                send(tag + b" NO [AUTHENTICATIONFAILED] Invalid credentials (Failure)\r\n")
        elif not state["auth"]:
            send(tag + b" BAD not authenticated\r\n")
        elif verb == b"ENABLE":
            wanted = {bytes(a).upper() for a in args if isinstance(a, bytes)}
            enabled = [c for c in (b"CONDSTORE",) if c in wanted and "CONDSTORE" in self.capabilities]
            if enabled:
                state["condstore"] = True
            send(b"* ENABLED" + b"".join(b" " + c for c in enabled) + b"\r\n" + ok)
        elif verb == b"LIST":
            out = bytearray()
            with self._lock:
                for name, folder in self.folders.items():
                    flags = " ".join(("\\HasNoChildren",) + folder.flags)
                    out += f"* LIST ({flags}) \"/\" ".encode() + _quote(name) + b"\r\n"
            send(bytes(out) + ok)
        elif verb in (b"SELECT", b"EXAMINE"):
            name = _text(args[0])
            with self._lock:
                folder = self.folders.get(name)
                if folder is None:
                    state["folder"] = None
                    send(tag + b" NO [NONEXISTENT] Unknown Mailbox\r\n")
                    return True
                state["folder"] = name
                state["readonly"] = verb == b"EXAMINE"
                mode = b"READ-ONLY" if state["readonly"] else b"READ-WRITE"
                modseq = b""
                if "CONDSTORE" in self.capabilities and (state["condstore"] or self.report_modseq == "always"):
                    modseq = f"* OK [HIGHESTMODSEQ {folder.highestmodseq}] Highest\r\n".encode()
                send(
                    modseq +
                    b"* FLAGS (\\Answered \\Flagged \\Deleted \\Seen \\Draft)\r\n"
                    + f"* {len(folder.messages)} EXISTS\r\n* 0 RECENT\r\n".encode()
                    + f"* OK [UIDVALIDITY {folder.uidvalidity}] UIDs valid\r\n".encode()
                    + f"* OK [UIDNEXT {folder.uidnext}] Predicted next UID\r\n".encode()
                    + tag + b" OK [" + mode + b"] " + verb + b" completed\r\n"
                )
        elif verb == b"CREATE":
            self.add_folder(_text(args[0]))
            send(ok)
        elif verb == b"CLOSE":
            state["folder"] = None
            send(ok)
        elif verb == b"APPEND":
            name = _text(args[0])
            flags = next((a for a in args[1:] if isinstance(a, list)), [])
            raw = bytes(next(a for a in args if isinstance(a, _Literal)))
            with self._lock:
                folder = self.folders.get(name)
                if folder is None:
                    send(tag + b" NO [TRYCREATE] Unknown Mailbox\r\n")
                    return True
                uid = self.add_message(name, raw, flags=[_text(f) for f in flags])
                send(tag + f" OK [APPENDUID {folder.uidvalidity} {uid}] APPEND completed\r\n".encode())
        elif state["folder"] is None:
            send(tag + b" BAD no mailbox selected\r\n")
        else:
            with self._lock:
                return self._handle_selected(tag, verb, args, state, send, ok)
        return True

    def _handle_selected(self, tag, verb, args, state, send, ok) -> bool:
        folder = self.folders[state["folder"]]
        if verb == b"UID SEARCH":
            if args and isinstance(args[0], bytes) and args[0].upper() == b"CHARSET":
                args = args[2:]
            uids = [u for u in folder.uids() if self._match_all(folder.messages[u], args, folder)]
            send(b"* SEARCH" + b"".join(b" %d" % u for u in uids) + b"\r\n" + ok)
        elif verb == b"UID FETCH":
            items = args[1] if isinstance(args[1], list) else args[1:]
            if any(isinstance(i, bytes) and i.upper().decode() in self.refuse_fetch_items for i in items):
                send(tag + b" BAD fetch item refused\r\n")
                return True
            changedsince = None
            if len(args) > 2 and isinstance(args[2], list) and args[2] and bytes(args[2][0]).upper() == b"CHANGEDSINCE":
                if "CONDSTORE" not in self.capabilities:
                    send(tag + b" BAD CHANGEDSINCE without CONDSTORE\r\n")
                    return True
                changedsince = int(args[2][1])
                state["condstore"] = True
            out = bytearray()
            for uid in _uid_set(args[0], folder.uids()):
                if changedsince is not None and folder.messages[uid].modseq <= changedsince:
                    continue
                out += self._fetch_line(folder, uid, items, state)
            send(bytes(out) + ok)
        elif verb == b"UID STORE":
            mode = args[1].upper()
            flags = {_text(f) for f in (args[2] if isinstance(args[2], list) else args[2:])}
            out = bytearray()
            for uid in _uid_set(args[0], folder.uids()):
                msg = folder.messages[uid]
                before = set(msg.flags)
                if mode.startswith(b"+"):
                    msg.flags |= flags
                elif mode.startswith(b"-"):
                    msg.flags -= flags
                else:
                    msg.flags = set(flags)
                if msg.flags != before:
                    folder.touch(msg)
                if not mode.endswith(b".SILENT"):
                    out += self._fetch_line(folder, uid, [b"UID", b"FLAGS"], state)
            send(bytes(out) + ok)
        elif verb in (b"UID COPY", b"UID MOVE"):
            if verb == b"UID MOVE" and "MOVE" not in self.capabilities:
                send(tag + b" BAD unknown command\r\n")
                return True
            dest = self.folders.get(_text(args[1]))
            if dest is None:
                send(tag + b" NO [TRYCREATE] Unknown Mailbox\r\n")
                return True
            out = bytearray()
            for uid in _uid_set(args[0], folder.uids()):
                msg = folder.messages[uid]
                self.add_message(dest.name, msg.raw, flags=msg.flags)
                if verb == b"UID MOVE":
                    out += b"* %d EXPUNGE\r\n" % folder.seq(uid)
                    del folder.messages[uid]
                    folder.touch()
            send(bytes(out) + ok)
        elif verb in (b"EXPUNGE", b"UID EXPUNGE"):
            if verb == b"UID EXPUNGE" and "UIDPLUS" not in self.capabilities:
                send(tag + b" BAD unknown command\r\n")
                return True
            out = bytearray()
            for uid in _uid_set(args[0], folder.uids()) if verb == b"UID EXPUNGE" else folder.uids():
                if "\\Deleted" in folder.messages[uid].flags:
                    out += b"* %d EXPUNGE\r\n" % folder.seq(uid)
                    del folder.messages[uid]
                    folder.touch()
            send(bytes(out) + ok)
        else:
            send(tag + b" BAD unsupported in fake\r\n")
        return True

    def _fetch_line(self, folder: FakeFolder, uid: int, items, state) -> bytes:
        msg = folder.messages[uid]
        parts = [b"UID %d" % uid]
        for item in items:
            name = item.upper() if isinstance(item, bytes) else b""
            if name == b"UID" or name in self.ignore_fetch_items:
                continue
            if name == b"FLAGS":
                parts.append(b"FLAGS (" + " ".join(sorted(msg.flags)).encode() + b")")
                if state.get("condstore"):
                    parts.append(b"MODSEQ (%d)" % msg.modseq)
            elif name == b"RFC822.SIZE":
                parts.append(b"RFC822.SIZE %d" % len(msg.raw))
            elif name in (b"RFC822.HEADER", b"BODY.PEEK[HEADER]", b"BODY[HEADER]"):
                body = msg.header_bytes()
                key = b"RFC822.HEADER" if name == b"RFC822.HEADER" else b"BODY[HEADER]"
                parts.append(key + b" {%d}\r\n" % len(body) + body)
            elif re.match(rb"BODY(\.PEEK)?\[HEADER\.FIELDS \(", name):
                wanted = set(re.search(rb"\(([^)]*)\)", name).group(1).decode().split())
                parsed = email.message_from_bytes(msg.header_bytes())
                body = "".join(
                    f"{h}: {v}\r\n" for h, v in parsed.items() if h.upper() in wanted
                ).encode() + b"\r\n"
                key = name.replace(b".PEEK", b"")
                parts.append(key + b" {%d}\r\n" % len(body) + body)
            elif re.match(rb"BODY(\.PEEK)?\[TEXT\]", name):
                body = msg.raw[len(msg.header_bytes()):]
                key = b"BODY[TEXT]"
                partial = re.search(rb"<(\d+)\.(\d+)>$", name)
                if partial:
                    start, count = int(partial.group(1)), int(partial.group(2))
                    body = body[start:start + count]
                    key += b"<%d>" % start
                parts.append(key + b" {%d}\r\n" % len(body) + body)
            elif name == b"BODYSTRUCTURE":
                parts.append(b"BODYSTRUCTURE " + _Entity(msg.raw, message=True).structure())
            elif re.match(rb"BODY(\.PEEK)?\[[0-9][0-9.]*(\.(MIME|HEADER|TEXT))?\](<\d+\.\d+>)?$", name):
                spec = re.match(rb"BODY(?:\.PEEK)?\[([^\]]*)\]", name).group(1).decode()
                path = spec.split(".")
                suffix = path.pop() if path[-1] in ("MIME", "HEADER", "TEXT") else ""
                node = _Entity(msg.raw, message=True).resolve(path)
                if node is None:
                    body = None
                elif suffix == "MIME":
                    body = node.header
                elif suffix in ("HEADER", "TEXT"):
                    inner = node.inner if node.inner is not None else node
                    body = inner.header if suffix == "HEADER" else inner.body
                else:
                    body = node.body
                key = b"BODY[" + spec.encode() + b"]"
                partial = re.search(rb"<(\d+)\.(\d+)>$", name)
                if body is not None and partial:
                    start, count = int(partial.group(1)), int(partial.group(2))
                    body = body[start:start + count]
                    key += b"<%d>" % start
                parts.append(key + (b" NIL" if body is None else b" {%d}\r\n" % len(body) + body))
            elif name in (b"RFC822", b"BODY[]", b"BODY.PEEK[]"):
                key = b"RFC822" if name == b"RFC822" else b"BODY[]"
                parts.append(key + b" {%d}\r\n" % len(msg.raw) + msg.raw)
                if name != b"BODY.PEEK[]" and not state["readonly"]:
                    msg.flags.add("\\Seen")
        return b"* %d FETCH (" % folder.seq(uid) + b" ".join(parts) + b")\r\n"

    # ── search ──
    def _match_all(self, msg: FakeMessage, keys: list, folder: FakeFolder) -> bool:
        pos = 0
        while pos < len(keys):
            ok, pos = self._match_one(msg, keys, pos, folder)
            if not ok:
                return False
        return True

    def _match_one(self, msg: FakeMessage, keys: list, pos: int, folder: FakeFolder):
        key = keys[pos]
        if isinstance(key, list):
            return self._match_all(msg, key, folder), pos + 1
        upper = bytes(key).upper()

        def header(name: str) -> str:
            # Decoded, as servers match: RFC 2047 words and raw UTF-8.
            text = msg.header_bytes().decode("utf-8", "replace")
            return str(email.message_from_string(text, policy=email.policy.default).get(name, ""))

        def contains(value: str, needle) -> bool:
            return _text(needle).lower() in str(value or "").lower()

        flag_keys = {
            b"SEEN": ("\\Seen", True), b"UNSEEN": ("\\Seen", False),
            b"ANSWERED": ("\\Answered", True), b"UNANSWERED": ("\\Answered", False),
            b"FLAGGED": ("\\Flagged", True), b"UNFLAGGED": ("\\Flagged", False),
            b"DELETED": ("\\Deleted", True), b"UNDELETED": ("\\Deleted", False),
        }
        if upper == b"ALL":
            return True, pos + 1
        if upper in flag_keys:
            flag, present = flag_keys[upper]
            return (flag in msg.flags) == present, pos + 1
        if upper in (b"FROM", b"TO", b"CC", b"SUBJECT"):
            return contains(header(upper.decode().title()), keys[pos + 1]), pos + 2
        if upper in (b"TEXT", b"BODY"):
            return contains(msg.raw.decode("utf-8", "replace"), keys[pos + 1]), pos + 2
        if upper == b"HEADER":
            return contains(header(_text(keys[pos + 1])), keys[pos + 2]), pos + 3
        if upper in (b"SINCE", b"BEFORE", b"ON", b"SENTSINCE", b"SENTBEFORE", b"SENTON"):
            return True, pos + 2
        if upper == b"NOT":
            ok, nxt = self._match_one(msg, keys, pos + 1, folder)
            return not ok, nxt
        if upper == b"OR":
            left, nxt = self._match_one(msg, keys, pos + 1, folder)
            right, nxt = self._match_one(msg, keys, nxt, folder)
            return left or right, nxt
        if upper == b"UID":
            return msg.uid in _uid_set(keys[pos + 1], folder.uids()), pos + 2
        raise ValueError(f"fake IMAP search key not supported: {key!r}")


def mcp_account_config(server: FakeImapServer, **overrides) -> dict:
    """An email MCP ``_load_config`` result that points at ``server``."""
    cfg = {
        "imap_host": "127.0.0.1",
        "imap_port": server.port,
        "imap_user": server.user,
        "imap_password": server.password,
        "imap_ssl": False,
        "imap_starttls": False,
        "smtp_host": "",
        "smtp_port": 465,
        "smtp_security": "ssl",
        "smtp_user": "",
        "smtp_password": "",
        "from_address": server.user,
        "archive_folder": "Archive",
        "trash_folder": "Trash",
        "account_id": "acct",
        "account_name": "Fake",
        # No summary cache: a path that does not exist.
        "cache_db": f"/nonexistent/fake-imap-{server.port}/cache.db",
    }
    cfg.update(overrides)
    return cfg


def simple_message(subject: str = "Hello", *, sender: str = "Bob <bob@example.com>",
                   message_id: str | None = None, body: str = "Body text",
                   date: str = "Mon, 01 Jun 2026 10:00:00 +0000", extra_headers: str = "",
                   to: str = "alice@example.com") -> bytes:
    message_id = message_id or f"<{abs(hash((subject, sender, body)))}@example.com>"
    return (
        f"From: {sender}\r\nTo: {to}\r\nSubject: {subject}\r\n"
        f"Date: {date}\r\nMessage-ID: {message_id}\r\n{extra_headers}"
        f"Content-Type: text/plain; charset=utf-8\r\n\r\n{body}\r\n"
    ).encode("utf-8")


def session_factory(server: FakeImapServer):
    """A stand-in for an ``_imap_connect(account)`` that logs in to ``server``
    through the production connect path (policy socket, then IMAPClient)."""
    from src import email_imap

    def connect(*_args, **_kwargs):
        return email_imap.connect(
            "127.0.0.1", server.port, security="plain", user=server.user,
            password=server.password, timeout=5, block_private=False,
        )

    return connect


def search_commands(server: FakeImapServer) -> list[bytes]:
    return [cmd for cmd in server.commands if cmd.upper().startswith(b"UID SEARCH")]


def fetch_uid_sets(server: FakeImapServer) -> list[list[int]]:
    """The UID set of each ``UID FETCH``, expanded."""
    out = []
    for cmd in server.commands:
        if cmd.upper().startswith(b"UID FETCH "):
            spec = cmd.split(b" ")[2]
            out.append(_uid_set(spec, list(range(1, 1_000_000))) if b":" in spec else [int(u) for u in spec.split(b",")])
    return out


def imaplib_factory(server: FakeImapServer):
    """A stand-in for the web app's ``_imap_connect(account_id, owner=...)``:
    a logged-in policy-socket ``imaplib`` connection to ``server``."""
    from src import email_imap

    def connect(*_args, **_kwargs):
        conn = email_imap.open_imap4(
            "127.0.0.1", server.port, security="plain", timeout=5, block_private=False,
        )
        return email_imap.authenticate(conn, server.user, password=server.password)

    return connect
