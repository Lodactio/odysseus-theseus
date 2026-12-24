"""A foreground call takes a local model from a background call, which is repeated."""
import asyncio

import pytest

import src.llm_core as core
from src import model_workload
from src.model_workload import background_model_work

LOCAL = "http://127.0.0.1:19300/v1/chat/completions"
OTHER_LOCAL = "http://127.0.0.1:19301/v1/chat/completions"


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    monkeypatch.setenv("ODYSSEUS_LOCAL_MODEL_GATE", "true")
    monkeypatch.setenv("BACKGROUND_TASK_FOREGROUND_GATE", "false")
    for name in ("LOCKS", "CURRENT", "WAITING_FOREGROUND", "LAST_FOREGROUND"):
        monkeypatch.setattr(core, f"_LOCAL_MODEL_{name}", {})
    monkeypatch.setattr(core, "_BACKGROUND_GATE_POLL_SECONDS", 0.001)
    settings = {"restarts": 3, "idle": 0.0}
    monkeypatch.setattr(core, "max_restarts", lambda: settings["restarts"])
    monkeypatch.setattr(core, "idle_seconds", lambda: settings["idle"])
    return settings


class Call:
    """A model call that stays open until the test finishes it."""

    def __init__(self, url=LOCAL, workload="background"):
        self.url, self.workload = url, workload
        self.starts = 0
        self.started = asyncio.Event()
        self.finish = asyncio.Event()

    async def _body(self):
        self.starts += 1
        self.started.set()
        await self.finish.wait()
        return "reply"

    def run(self):
        return asyncio.create_task(core._run_model_call(self.url, "m", self.workload, self._body))

    async def next_start(self):
        await asyncio.wait_for(self.started.wait(), 2)
        self.started.clear()


async def _chat_once(url=LOCAL):
    chat = Call(url, "foreground")
    task = chat.run()
    await chat.next_start()
    chat.finish.set()
    assert await task == "reply"


@pytest.mark.asyncio
async def test_interrupted_call_is_repeated_and_its_caller_goes_on():
    background = Call()
    run = background.run()
    await background.next_start()

    await _chat_once()

    await background.next_start()
    background.finish.set()
    assert await asyncio.wait_for(run, 2) == "reply"
    assert background.starts == 2
    assert run.cancelling() == 0


@pytest.mark.asyncio
async def test_chat_goes_ahead_of_background_calls_already_in_line():
    first, second = Call(), Call()
    runs = [first.run()]
    await first.next_start()
    runs.append(second.run())
    await asyncio.sleep(0.01)

    chat = Call(workload="foreground")
    chat_run = chat.run()
    await chat.next_start()
    assert second.starts == 0
    chat.finish.set()
    await chat_run

    first.finish.set()
    second.finish.set()
    assert await asyncio.wait_for(asyncio.gather(*runs), 2) == ["reply", "reply"]


@pytest.mark.asyncio
async def test_call_may_finish_after_the_set_number_of_restarts(gate):
    gate["restarts"] = 2
    background = Call()
    run = background.run()
    await background.next_start()
    for _ in range(2):
        await _chat_once()
        await background.next_start()

    chat = Call(workload="foreground")
    chat_run = chat.run()
    await asyncio.sleep(0.02)
    assert chat.starts == 0 and background.starts == 3
    background.finish.set()
    assert await run == "reply"
    await chat.next_start()
    chat.finish.set()
    await chat_run


@pytest.mark.asyncio
async def test_background_call_waits_only_for_its_own_model_server():
    chat = Call(workload="foreground")
    chat_run = chat.run()
    await chat.next_start()

    elsewhere, same = Call(OTHER_LOCAL), Call()
    runs = [elsewhere.run(), same.run()]
    await elsewhere.next_start()
    assert same.starts == 0

    for call in (chat, elsewhere, same):
        call.finish.set()
    await asyncio.wait_for(asyncio.gather(chat_run, *runs), 2)


@pytest.mark.asyncio
async def test_background_call_waits_until_the_server_was_free_for_a_while(gate):
    gate["idle"] = 3600.0
    await _chat_once()
    background = Call()
    run = background.run()
    await asyncio.sleep(0.02)
    assert background.starts == 0

    gate["idle"] = 0.0
    background.finish.set()
    assert await asyncio.wait_for(run, 2) == "reply"


@pytest.mark.asyncio
@pytest.mark.parametrize("while_interrupted", [False, True])
async def test_stop_ends_the_run_and_the_call_is_not_repeated(while_interrupted):
    background = Call()
    run = background.run()
    await background.next_start()
    if while_interrupted:
        chat = Call(workload="foreground")
        chat_run = chat.run()
        # The chat ends the background call and Stop arrives before that settles.
        while not core._LOCAL_MODEL_CURRENT[core._local_model_gate_key(LOCAL)].preempted:
            await asyncio.sleep(0)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run, 2)
    if while_interrupted:
        await chat.next_start()
        chat.finish.set()
        await chat_run
    assert background.starts == 1
    assert not core._LOCAL_MODEL_LOCKS[core._local_model_gate_key(LOCAL)].locked()


@pytest.mark.asyncio
async def test_stream_is_repeated_without_the_interrupted_half(monkeypatch):
    attempts = []
    half_sent = asyncio.Event()

    async def fake_stream(*_args, **_kwargs):
        attempts.append(1)
        yield 'data: {"delta": "half"}\n\n'
        if len(attempts) == 1:
            half_sent.set()
            await asyncio.Event().wait()
        yield 'data: {"delta": " whole"}\n\n'

    monkeypatch.setattr(core, "_stream_llm_inner", fake_stream)

    async def read():
        with background_model_work():
            return [chunk async for chunk in core.stream_llm(LOCAL, "m", [])]

    run = asyncio.create_task(read())
    await asyncio.wait_for(half_sent.wait(), 2)
    await _chat_once()
    assert await asyncio.wait_for(run, 2) == [
        'data: {"delta": "half"}\n\n', 'data: {"delta": " whole"}\n\n']
    assert len(attempts) == 2


@pytest.mark.asyncio
async def test_failed_background_call_is_not_repeated():
    calls = []

    async def fail():
        calls.append(1)
        raise ValueError("bad request")

    with pytest.raises(ValueError):
        await core._run_model_call(LOCAL, "m", "background", fail)
    assert calls == [1]


@pytest.mark.asyncio
async def test_calls_inside_background_work_are_background_calls():
    async def workload():
        return model_workload.resolve_workload("foreground")

    with background_model_work():
        assert await asyncio.create_task(workload()) == "background"
        assert await asyncio.to_thread(model_workload.resolve_workload, None) == "background"
    assert await workload() == "foreground"


@pytest.mark.parametrize("value, expected", [(5, 5), (-1, 0), ("many", 3), (float("nan"), 3)])
def test_restart_setting_is_bounded(monkeypatch, value, expected):
    import src.settings

    monkeypatch.setattr(src.settings, "load_settings", lambda: {"background_model_restarts_max": value})
    assert model_workload.max_restarts() == expected
