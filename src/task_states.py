"""Scheduled task and task run states.

Stored in the database (core.database ScheduledTask.status, TaskRun.status
and NotificationLog.status) and sent to the browser, so these are wire
values. Written and read by src/task_scheduler.py and
routes/task/task_routes.py. Kept import-free so core.database can use them.
"""

# ScheduledTask.status
TASK_STATUS_ACTIVE = "active"
TASK_STATUS_PAUSED = "paused"
TASK_STATUS_COMPLETED = "completed"
TASK_STATUSES = frozenset({TASK_STATUS_ACTIVE, TASK_STATUS_PAUSED, TASK_STATUS_COMPLETED})

# TaskRun.status (NotificationLog.status reuses "success" / "error")
TASK_RUN_STATUS_QUEUED = "queued"
TASK_RUN_STATUS_RUNNING = "running"
TASK_RUN_STATUS_SUCCESS = "success"
TASK_RUN_STATUS_ERROR = "error"
TASK_RUN_STATUS_SKIPPED = "skipped"
TASK_RUN_STATUS_ABORTED = "aborted"
TASK_RUN_STATUSES = frozenset({
    TASK_RUN_STATUS_QUEUED, TASK_RUN_STATUS_RUNNING, TASK_RUN_STATUS_SUCCESS,
    TASK_RUN_STATUS_ERROR, TASK_RUN_STATUS_SKIPPED, TASK_RUN_STATUS_ABORTED,
})
