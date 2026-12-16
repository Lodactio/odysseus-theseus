"""Cookbook serve/download task states.

The "status" strings stored on each task in the cookbook state file
(COOKBOOK_STATE_FILE) and reported to the browser. Written and read by
routes/cookbook_routes.py, src/cookbook_serve_lifecycle.py and
src/tools/cookbook.py. The browser also posts tasks back with these values,
so they are wire values: change them only together with the frontend.
"""

COOKBOOK_STATUS_READY = "ready"
COOKBOOK_STATUS_RUNNING = "running"
COOKBOOK_STATUS_STOPPED = "stopped"
COOKBOOK_STATUS_DONE = "done"
COOKBOOK_STATUS_COMPLETED = "completed"
COOKBOOK_STATUS_CRASHED = "crashed"
COOKBOOK_STATUS_ERROR = "error"
COOKBOOK_STATUS_FAILED = "failed"
COOKBOOK_STATUS_ENDED = "ended"
COOKBOOK_STATUS_KILLED = "killed"
COOKBOOK_STATUS_UNKNOWN = "unknown"

COOKBOOK_TASK_STATUSES = frozenset({
    COOKBOOK_STATUS_READY, COOKBOOK_STATUS_RUNNING, COOKBOOK_STATUS_STOPPED,
    COOKBOOK_STATUS_DONE, COOKBOOK_STATUS_COMPLETED, COOKBOOK_STATUS_CRASHED,
    COOKBOOK_STATUS_ERROR, COOKBOOK_STATUS_FAILED, COOKBOOK_STATUS_ENDED,
    COOKBOOK_STATUS_KILLED, COOKBOOK_STATUS_UNKNOWN,
})

# A task in one of these states will not change on its own: the state route
# stops probing it, and the scheduled-stop loop does not try to stop it again.
COOKBOOK_TERMINAL_STATUSES = frozenset({
    COOKBOOK_STATUS_STOPPED, COOKBOOK_STATUS_DONE, COOKBOOK_STATUS_COMPLETED,
    COOKBOOK_STATUS_CRASHED, COOKBOOK_STATUS_ERROR, COOKBOOK_STATUS_FAILED,
    COOKBOOK_STATUS_ENDED, COOKBOOK_STATUS_KILLED,
})
