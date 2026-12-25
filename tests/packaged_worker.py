"""Sharpen a picture with the packaged program as the worker.

    python tests/packaged_worker.py dist/Odysseus/Odysseus.exe

CI builds the program from ``launcher.py`` without the app, so a worker that
fell through to the splash screen and the app would not answer in time.
"""
import io
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from src import constants, worker_supervisor  # noqa: E402


def main(program: Path) -> None:
    sys.frozen, sys.executable = True, str(program)
    # A frozen app runs its workers from the bundle's folder.
    sys._MEIPASS = str(program.parent)
    picture = io.BytesIO()
    Image.effect_noise((400, 300), 60).convert("RGB").save(picture, "PNG")
    with tempfile.TemporaryDirectory() as data:
        constants.WORKERS_DIR = data
        compute = worker_supervisor.compute
        try:
            for _ in range(2):  # a new worker, then the same one again
                result = compute.start("image.sharpen", params={"percent": 100}, changes=False, time_limit=60,
                                       inputs={"input": picture.getvalue()}).future.result(120)
                assert Image.open(io.BytesIO(result.files["output"])).size == (400, 300)
            state = compute.snapshot()
        finally:
            compute.shutdown()
        assert (state["workers_started"], state["workers_ended_unexpectedly"]) == (1, 0), state
    print("The packaged program works as a worker.")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
