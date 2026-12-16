"""B11: the webhook route's 5 s timeout is named for what it bounds (a /models probe)."""
from routes.webhook import webhook_routes


def test_models_probe_timeout_is_named_for_the_probe():
    assert webhook_routes._MODELS_PROBE_TIMEOUT_SECONDS == 5
    assert not hasattr(webhook_routes, "_DELIVERY_TIMEOUT_SECONDS")
