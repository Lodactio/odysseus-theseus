"""A worker whose operations fail in the ways a real one can.

``tests/test_worker_supervisor.py`` starts it through the real supervisor.
"""
import os
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.execution import wire, worker  # noqa: E402

VERSION = 1
FOREVER = 600


def echo(work):
    return {"params": dict(work.params), "pid": os.getpid()}


def echo_length(work):
    return {"length": len(work.params["text"])}


def copy(work):
    work.write("output", lambda out: out.write(work.input("input").read_bytes() * work.params.get("times", 1)))
    return {}


def environment(work):
    return {"names": sorted(os.environ)}


def hang(work):
    Path(work.params["started"]).write_text(str(os.getpid()))
    threading.Event().wait(FOREVER)


def hang_without_releasing_python(work):
    """The reading thread gets no turn, so neither a message nor a closed pipe is seen."""
    Path(work.params["started"]).write_text(str(os.getpid()))
    sum(range(10**15))  # one call into C that runs for days


def finish_after_stop(work):
    Path(work.params["started"]).write_text(str(os.getpid()))
    work.stopping.wait(FOREVER)
    return {}


def crash(work):
    os._exit(9)


def start_program(work):
    """A program of its own session, which ending the group would miss."""
    child = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({FOREVER})"],
                             start_new_session=os.name != "nt")
    Path(work.params["started"]).write_text(str(child.pid))
    threading.Event().wait(FOREVER)


def memory_error(work):
    raise MemoryError


def gpu_memory_error(work):
    error = type("OutOfMemoryError", (RuntimeError,), {"__module__": "torch"})
    raise error("CUDA out of memory")


def error_with_private_text(work):
    raise RuntimeError(work.params["text"])


def print_natively(work):
    os.write(1, b"library output\n" * 5)
    print("python output")
    subprocess.run([sys.executable, "-c", "print('program output')"], check=True)
    return {"input_is_empty": os.read(0, 1) == b""}


def half_a_file(work):
    def save(out):
        out.write(b"half")
        out.flush()
        os._exit(9)

    work.write("output", save)


def wrong_hash(work):
    work.write("output", lambda out: out.write(b"one"))
    (work.folder / "output").write_bytes(b"two")
    return {}


def full_disk(work):
    (work.folder / ".output.partial").symlink_to("/dev/full")
    work.write("output", lambda out: out.write(b"x" * 1_000_000))


def link_outside(work):
    work.write("output", lambda out: out.write(b"secret"))
    outside = work.folder.parent / "outside"
    outside.write_bytes(b"secret")
    (work.folder / "output").unlink()
    (work.folder / "output").symlink_to(outside)
    return {}


def large_answer(work):
    return {"text": "x" * wire.MAX_MESSAGE_BYTES}


OPERATIONS = {f.__name__: f for f in (
    echo, echo_length, copy, environment, hang, hang_without_releasing_python, finish_after_stop, crash,
    start_program, memory_error, gpu_memory_error, error_with_private_text, print_natively,
    half_a_file, wrong_hash, full_disk, link_outside, large_answer)}

if __name__ == "__main__":
    worker.main("test", VERSION, OPERATIONS, sys.argv[1:])
