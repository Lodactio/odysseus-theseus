from src import agent_runs
from src.run_status import (
    RunPhase,
    is_terminal,
    phase_from_agent_run,
    phase_from_background_tool_job,
    phase_from_bg_job,
    phase_from_task_run,
)
from src.bg_jobs import JOB_STATUSES
from src.task_states import TASK_RUN_STATUSES


def test_agent_run_statuses_map_to_canonical_phases():
    assert phase_from_agent_run("running") is RunPhase.RUNNING
    assert phase_from_agent_run("done") is RunPhase.SUCCEEDED
    assert phase_from_agent_run("error") is RunPhase.FAILED
    assert phase_from_agent_run("stopped") is RunPhase.CANCELLED


def test_every_existing_bg_job_and_task_run_status_has_a_known_phase():
    for status in JOB_STATUSES:
        assert phase_from_bg_job(status) is not RunPhase.UNKNOWN
    for status in TASK_RUN_STATUSES:
        assert phase_from_task_run(status) is not RunPhase.UNKNOWN
    for status in ("running", "ready", "delivered", "discarded"):
        assert phase_from_background_tool_job(status) is not RunPhase.UNKNOWN


def test_error_hints_refine_ambiguous_values():
    assert phase_from_task_run("aborted") is RunPhase.CANCELLED
    assert phase_from_task_run(
        "aborted", error="Server restarted while task was running"
    ) is RunPhase.INTERRUPTED
    assert phase_from_background_tool_job("ready", error=True) is RunPhase.FAILED
    assert phase_from_background_tool_job("running", error=True) is RunPhase.RUNNING


def test_unknown_values_and_terminality():
    assert phase_from_bg_job("weird") is RunPhase.UNKNOWN
    assert phase_from_agent_run(None) is RunPhase.UNKNOWN
    assert is_terminal(RunPhase.INTERRUPTED)
    assert not is_terminal(RunPhase.RUNNING)
    assert not is_terminal(RunPhase.WAITING_PERMISSION)


def test_agent_runs_reports_canonical_phase_without_changing_wire_status():
    agent_runs._RUNS.pop("phase-test", None)
    assert agent_runs.get_phase("phase-test") is None
    run = agent_runs._Run()
    agent_runs._RUNS["phase-test"] = run
    try:
        assert agent_runs.get_status("phase-test") == "running"
        assert agent_runs.get_phase("phase-test") is RunPhase.RUNNING
    finally:
        agent_runs._RUNS.pop("phase-test", None)
