"""Pin the auth exemption for task webhook-trigger URLs.

The task router exposes ``POST /api/tasks/{task_id}/webhook/{token}`` as a
public webhook entrypoint — the path-embedded ``webhook_token`` is the
credential, and the route handler in ``routes/task_routes.py`` validates
it against the row and returns 404 on mismatch. The UI advertises the
URL as "no auth needed" because external callers (Zapier, n8n, curl)
can't supply a session cookie.

Without an entry in ``AUTH_EXEMPT_PATTERNS`` ``AuthMiddleware`` rejected
every POST with 401 before the token was ever checked (issue #621).
These tests confirm that a representative webhook path is exempt, while
neighbouring non-public task paths are NOT.
"""

import os


def _read_app_source() -> str:
    app_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "app.py",
    )
    with open(app_path, encoding="utf-8") as fh:
        return fh.read()


def test_webhook_trigger_path_is_in_exempt_patterns():
    """One pattern lets the webhook through, with login on and with login off."""
    from src.local_operator import TASK_WEBHOOK

    assert "AUTH_EXEMPT_PATTERNS = [local_operator.TASK_WEBHOOK]" in _read_app_source()
    sample = "/api/tasks/abc123/webhook/" + "x" * 43
    assert TASK_WEBHOOK.match(sample), f"webhook trigger path {sample!r} must be auth-exempt - issue #621"

    # Negative: routes that are NOT meant to be public must not match.
    for not_public in (
        "/api/tasks",
        "/api/tasks/abc123",
        "/api/tasks/abc123/webhook-regenerate",
        "/api/tasks/abc123/webhook/token/more",
        "/api/tasks/abc123/run",
    ):
        assert not TASK_WEBHOOK.match(not_public), f"{not_public!r} must NOT be auth-exempt"


def test_webhook_trigger_handler_still_validates_token():
    """The exemption is only safe because the route handler in
    routes/task_routes.py still checks the token against the row and
    returns 404 on mismatch. Pin that behaviour so a refactor of the
    handler doesn't quietly make the endpoint truly anonymous. Read the
    source directly — importing task_routes pulls in SQLAlchemy and
    fails under the conftest stubs."""
    routes_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "routes",
        "task",
        "task_routes.py",
    )
    with open(routes_path, encoding="utf-8") as fh:
        src = fh.read()
    assert "ScheduledTask.webhook_token == token" in src
    assert '@router.post("/{task_id}/webhook/{token}")' in src
