"""Keep model-driven processes away from this server's own HTTP port.

A contained command shares the host network, so installs, git and the user's
own local services keep working. Theseus' HTTP port is the exception. With
login turned off (``AUTH_ENABLED=false``, or ``LOCALHOST_BYPASS=true``) the app
trusts a direct loopback caller as the person at the machine, and that includes
``/api/shell/exec`` and ``/api/email/send``: one request would leave the sandbox
and skip every approval.

Linux Landlock (network rules, kernel 6.7 and later) closes it. The kernel
refuses the TCP connection for the process and everything it starts, on every
address of this machine, and the process cannot undo it. The rule only knows
port numbers, so the same port on another computer is refused too.

Where the kernel cannot do that and login is off, nothing keeps the process
away, so it does not start (:func:`must_refuse`). With login on the port asks
for a login itself, and the process runs without the block.

Runnable as a launcher, for processes that another library starts::

    python port_guard.py 7000,7001 -- npx ...

The launcher must stay free of imports from this repository.
"""

from __future__ import annotations

import ctypes
import functools
import logging
import os
import struct
import sys
import threading
from typing import Callable, Iterable

logger = logging.getLogger(__name__)

# Landlock has the same syscall numbers on every Linux architecture.
_SYS_CREATE_RULESET = 444
_SYS_ADD_RULE = 445
_SYS_RESTRICT_SELF = 446
_CREATE_RULESET_VERSION = 1
_RULE_NET_PORT = 2
_ACCESS_NET_CONNECT_TCP = 1 << 1
_NETWORK_ABI = 4
_PR_SET_NO_NEW_PRIVS = 38
_PORTS = 65536
_TCP_LISTEN = "0A"

REMEDY = ("With login turned off, a process of the agent could act as you through Theseus' own port, and "
          "this system cannot block that port. Turn login on (AUTH_ENABLED=true and LOCALHOST_BYPASS=false) "
          "or use Linux 6.7 or later with Landlock enabled.")


class PortUnprotected(RuntimeError):
    """The process was not started: nothing would keep it from Theseus' port."""

    def __init__(self, what: str) -> None:
        super().__init__(f"{what} was not started. {REMEDY}")


_rulesets: dict[tuple[int, ...], int] = {}
_rulesets_lock = threading.Lock()


@functools.lru_cache(maxsize=1)
def _libc():
    return ctypes.CDLL(None, use_errno=True)


def _check(result: int) -> int:
    if result < 0:
        code = ctypes.get_errno()
        raise OSError(code, "landlock: " + os.strerror(code))
    return result


@functools.lru_cache(maxsize=1)
def available() -> bool:
    """True when this kernel can refuse TCP connections by port."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        return _libc().syscall(_SYS_CREATE_RULESET, None, 0, _CREATE_RULESET_VERSION) >= _NETWORK_ABI
    except (OSError, AttributeError):
        return False


def _build_ruleset(blocked: Iterable[int]) -> int:
    """A ruleset that allows every TCP port except ``blocked``.

    Landlock has allow rules only, so each other port gets one. That takes
    about 60 ms, which is why :func:`_ruleset` keeps the result.
    """
    libc = _libc()
    attributes = ctypes.create_string_buffer(struct.pack("QQ", 0, _ACCESS_NET_CONNECT_TCP), 16)
    ruleset = _check(libc.syscall(_SYS_CREATE_RULESET, attributes, 16, 0))
    try:
        refused = frozenset(blocked)
        rule = ctypes.create_string_buffer(16)
        for port in range(_PORTS):
            if port not in refused:
                struct.pack_into("QQ", rule, 0, _ACCESS_NET_CONNECT_TCP, port)
                _check(libc.syscall(_SYS_ADD_RULE, ruleset, _RULE_NET_PORT, rule, 0))
    except BaseException:
        os.close(ruleset)
        raise
    return ruleset


def _ruleset(blocked: tuple[int, ...]) -> int:
    with _rulesets_lock:
        if blocked not in _rulesets:
            _rulesets[blocked] = _build_ruleset(blocked)
        return _rulesets[blocked]


def _restrict_self(ruleset: int) -> None:
    libc = _libc()
    _check(libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0))
    _check(libc.syscall(_SYS_RESTRICT_SELF, ruleset, 0))


def child_hook(blocked: Iterable[int]) -> Callable[[], None]:
    """A ``preexec_fn`` that refuses ``blocked`` in the child it runs in.

    The ruleset is built here, in the parent, so the child makes two system
    calls. A failure in the child aborts the spawn.
    """
    ruleset = _ruleset(tuple(sorted(set(blocked))))
    return lambda: _restrict_self(ruleset)


def _listening_ports_of_this_process() -> set[int]:
    inodes = set()
    for name in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink("/proc/self/fd/" + name)
        except OSError:
            continue
        if target.startswith("socket:["):
            inodes.add(target[len("socket:["):-1])
    ports = set()
    for table in ("/proc/self/net/tcp", "/proc/self/net/tcp6"):
        try:
            with open(table, encoding="ascii") as handle:
                rows = [line.split() for line in handle.readlines()[1:]]
        except OSError:
            continue
        ports.update(int(row[1].rsplit(":", 1)[1], 16) for row in rows
                     if row[3] == _TCP_LISTEN and row[9] in inodes)
    return ports


def app_ports() -> tuple[int, ...]:
    """The TCP ports this server answers on.

    What the process listens on is the truth. The configured port is added for
    the moments before the server has opened it.
    """
    from src.constants import DEFAULT_APP_PORT

    ports = set()
    try:
        ports |= _listening_ports_of_this_process()
    except OSError:
        logger.debug("port guard: cannot list listening ports", exc_info=True)
    try:
        ports.add(int(os.environ.get("APP_PORT") or DEFAULT_APP_PORT))
    except ValueError:
        ports.add(int(DEFAULT_APP_PORT))
    return tuple(sorted(port for port in ports if 0 < port < _PORTS))


def must_refuse() -> bool:
    """True when the port is open to anyone on this machine and cannot be blocked."""
    from src.owner_identity import loopback_is_trusted

    return loopback_is_trusted() and not available()


def spawn_hook(what: str) -> Callable[[], None] | None:
    """The ``preexec_fn`` for a model-driven process outside the sandbox.

    None without Landlock while login protects the port.

    :raises PortUnprotected: nothing protects the port. Do not start ``what``.
    """
    if must_refuse():
        raise PortUnprotected(what)
    return child_hook(app_ports()) if available() else None


def guarded_command(command: str, args: Iterable[str]) -> tuple[str, list[str]]:
    """``command`` started through the launcher, for a library that spawns it.

    Unchanged without Landlock while login protects the port.

    :raises PortUnprotected: nothing protects the port. Do not start it.
    """
    if must_refuse():
        raise PortUnprotected(os.path.basename(command))
    if not available():
        logger.warning("port guard: this system cannot keep %s away from Theseus' own port", command)
        return command, list(args)
    ports = ",".join(str(port) for port in app_ports())
    return sys.executable, ["-I", os.path.abspath(__file__), ports, "--", command, *args]


def main(argv: list[str]) -> None:
    if len(argv) < 3 or argv[1] != "--":
        raise SystemExit("usage: port_guard.py PORT[,PORT...] -- COMMAND [ARG...]")
    ruleset = _build_ruleset(int(port) for port in argv[0].split(",") if port)
    _restrict_self(ruleset)
    os.close(ruleset)
    os.execvp(argv[2], argv[2:])


if __name__ == "__main__":
    main(sys.argv[1:])
