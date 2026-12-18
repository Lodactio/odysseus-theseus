"""Layer order and clamping of the context-window / max-output resolver.

Layers, highest first: per-model user value (num_ctx) > curated
``model_limit_overrides`` overlay > live discovery (server / catalog, read
through the capability readers) > known-model table > the unknown setting.
"""
import asyncio
from types import SimpleNamespace

import pytest

import src.model_context as model_context
import src.model_output_limit as model_output_limit
from src import model_capabilities as mc
from src import model_customization
from src import settings


@pytest.fixture(autouse=True)
def _clean_caches():
    def clear():
        model_context._context_cache.clear()
        model_context._catalog_ctx_cache.clear()
        model_context._context_source.clear()
        model_output_limit._catalog_cache.clear()

    clear()
    yield
    clear()


class _Resp:
    def __init__(self, payload, ok=True):
        self._payload = payload
        self.is_success = ok

    def json(self):
        return self._payload


def _serve(monkeypatch, entries, calls=None):
    def fake_get(url, *a, **k):
        if calls is not None:
            calls.append(url)
        if url.endswith("/slots") or url.endswith("/props"):
            return _Resp({}, ok=False)
        return _Resp({"data": entries})

    monkeypatch.setattr(model_context.httpx, "get", fake_get)
    monkeypatch.setattr(model_output_limit.httpx, "get", fake_get)


def _settings(monkeypatch, values):
    real = settings.get_setting

    def fake(key, default=None):
        return values[key] if key in values else real(key, default)

    monkeypatch.setattr(settings, "get_setting", fake)


def _pin(monkeypatch, value):
    monkeypatch.setattr(model_context, "_configured_context_window", lambda u, m: value)


def _kind(monkeypatch, kind):
    monkeypatch.setattr(model_context, "_configured_endpoint_kind", lambda url: kind)


URL = "https://layers.example.invalid/v1/chat/completions"


# ── Discovery vs table ──────────────────────────────────────────────────────


def test_reported_window_below_table_wins_on_api_endpoint(monkeypatch):
    # gpt-4o is 128000 in the table; a capped proxy reports less.
    _kind(monkeypatch, "api")
    _pin(monkeypatch, None)
    _serve(monkeypatch, [{"id": "gpt-4o", "context_length": 64000}])
    assert model_context.get_context_info(URL, "gpt-4o") == (64000, "catalog")


def test_table_used_when_catalog_does_not_list_model(monkeypatch):
    _kind(monkeypatch, "api")
    _pin(monkeypatch, None)
    _serve(monkeypatch, [{"id": "other", "context_length": 9999}])
    value, source = model_context.get_context_info(URL, "gpt-4o")
    assert source == "table"
    assert value == model_context._lookup_known("gpt-4o")


def test_api_catalog_fetched_once_per_endpoint(monkeypatch):
    _kind(monkeypatch, "proxy")
    _pin(monkeypatch, None)
    calls = []
    _serve(monkeypatch, [{"id": "a", "context_length": 1000}, {"id": "b", "context_length": 2000}], calls)
    assert model_context.get_context_length(URL, "a") == 1000
    assert model_context.get_context_length(URL, "b") == 2000
    assert model_context.get_context_length(URL, "gpt-4o") == model_context._lookup_known("gpt-4o")
    assert len(calls) == 1


def test_unknown_when_nothing_reports(monkeypatch):
    _pin(monkeypatch, None)
    _serve(monkeypatch, [])
    _settings(monkeypatch, {"unknown_context_window": 32768})
    resolved = model_context.resolve_context_window(URL, "nobody-knows-this")
    assert resolved.window.value == 32768
    assert resolved.window.source == "unknown"
    assert resolved.window.confidence == mc.CONFIDENCE_UNKNOWN
    assert model_context.get_context_length_known(URL, "nobody-knows-this") == (32768, False)


# ── Capability readers wired into discovery ─────────────────────────────────


def test_openrouter_reader_supplies_window_and_max_output(monkeypatch):
    # Only top_provider carries the limits: the generic field parser does not
    # read top_provider.context_length, the OpenRouter reader does.
    url = "https://openrouter.ai/api/v1/chat/completions"
    _kind(monkeypatch, "api")
    _pin(monkeypatch, None)
    _serve(monkeypatch, [{
        "id": "vendor/brand-new-model",
        "top_provider": {"context_length": 300000, "max_completion_tokens": 12000},
    }])
    assert model_context.get_context_info(url, "vendor/brand-new-model") == (300000, "catalog")
    resolved = model_output_limit.resolve_max_output_tokens(url, "vendor/brand-new-model")
    assert (resolved.value, resolved.source) == (12000, "catalog")
    assert resolved.confidence == mc.CONFIDENCE_PROVIDER_REPORTED


def test_limits_by_model_tolerates_garbage():
    from src.model_capability_readers import limits_by_model

    assert limits_by_model({"data": "not a list"}) == {}
    assert limits_by_model({}) == {}


# ── Curated overlay ─────────────────────────────────────────────────────────


def test_force_override_beats_reported_window(monkeypatch):
    _pin(monkeypatch, None)
    _serve(monkeypatch, [{"id": "gpt-4o", "context_length": 8192}])
    _settings(monkeypatch, {"model_limit_overrides": {"gpt-4o": {"context_window": 100000}}})
    resolved = model_context.resolve_context_window(URL, "openai/gpt-4o")
    assert (resolved.window.value, resolved.window.source) == (100000, "force_override")
    assert resolved.window.confidence == mc.CONFIDENCE_EXPLICIT
    assert model_context.auto_context_info(URL, "openai/gpt-4o") == (100000, "force_override")


def test_force_override_parsing(monkeypatch):
    _settings(monkeypatch, {"model_limit_overrides": '{"Org/Model-X": {"context_window": 50000, '
                                                     '"max_output_tokens": 100}, "bare": 70000}'})
    assert model_context.force_override("org/model-x", "context_window") == 50000
    assert model_context.force_override("other/model-x", "context_window") == 50000
    # Below the floor: ignored.
    assert model_context.force_override("org/model-x", "max_output_tokens") is None
    # A bare number is a context window.
    assert model_context.force_override("bare", "context_window") == 70000
    assert model_context.force_override("unlisted", "context_window") is None
    _settings(monkeypatch, {"model_limit_overrides": "{not json"})
    assert model_context.force_override("bare", "context_window") is None
    _settings(monkeypatch, {"model_limit_overrides": {}})
    assert model_context.force_override("bare", "context_window") is None


# ── User value and clamping ─────────────────────────────────────────────────


def test_user_value_within_ceiling_wins(monkeypatch):
    _pin(monkeypatch, 4096)
    _serve(monkeypatch, [{"id": "gpt-4o", "context_length": 8192}])
    resolved = model_context.resolve_context_window(URL, "gpt-4o")
    assert (resolved.window.value, resolved.window.source) == (4096, "override")
    assert (resolved.ceiling.value, resolved.ceiling.source) == (8192, "server")
    assert not resolved.clamped


def test_user_value_above_reported_ceiling_is_clamped(monkeypatch):
    _pin(monkeypatch, 16384)
    _serve(monkeypatch, [{"id": "gpt-4o", "context_length": 8192}])
    resolved = model_context.resolve_context_window(URL, "gpt-4o")
    assert (resolved.window.value, resolved.window.source) == (8192, "server")
    assert resolved.clamped and resolved.requested == 16384
    assert model_context.get_context_length(URL, "gpt-4o") == 8192


def test_unlock_lets_user_value_exceed_ceiling(monkeypatch):
    _pin(monkeypatch, 16384)
    _serve(monkeypatch, [{"id": "gpt-4o", "context_length": 8192}])
    _settings(monkeypatch, {"context_window_unlocked": True})
    resolved = model_context.resolve_context_window(URL, "gpt-4o")
    assert (resolved.window.value, resolved.window.source) == (16384, "override")
    assert not resolved.clamped
    _settings(monkeypatch, {"context_window_unlocked": "false"})
    assert model_context.get_context_length(URL, "gpt-4o") == 8192


def test_user_value_clamped_to_force_override(monkeypatch):
    _pin(monkeypatch, 500000)
    _serve(monkeypatch, [])
    _settings(monkeypatch, {"model_limit_overrides": {"m": {"context_window": 200000}}})
    resolved = model_context.resolve_context_window(URL, "m")
    assert (resolved.window.value, resolved.window.source) == (200000, "force_override")
    assert resolved.clamped


def test_user_value_not_lowered_to_a_guess(monkeypatch):
    # The table and the unknown setting are guesses: they never clamp.
    _pin(monkeypatch, 500000)
    _serve(monkeypatch, [])
    assert model_context.get_context_info(URL, "gpt-4o") == (500000, "override")
    assert model_context.get_context_info(URL, "nobody-knows-this") == (500000, "override")
    assert model_context.get_context_length_known(URL, "nobody-knows-this") == (500000, True)


def test_resolution_to_dict(monkeypatch):
    _pin(monkeypatch, 16384)
    _serve(monkeypatch, [{"id": "gpt-4o", "context_length": 8192}])
    data = model_context.resolve_context_window(URL, "gpt-4o").to_dict()
    assert data == {
        "window": {"value": 8192, "source": "server", "confidence": mc.CONFIDENCE_PROVIDER_REPORTED},
        "ceiling": {"value": 8192, "source": "server", "confidence": mc.CONFIDENCE_PROVIDER_REPORTED},
        "requested": 16384,
        "clamped": True,
    }


# ── Max output ──────────────────────────────────────────────────────────────


def test_max_output_layers(monkeypatch):
    url = "https://out.example.invalid/v1/chat/completions"
    _serve(monkeypatch, [{"id": "m", "max_output_tokens": 4000}])
    _settings(monkeypatch, {"default_max_output_tokens": 2048})
    assert model_output_limit.resolve_max_output_tokens(url, "m").to_dict() == {
        "value": 4000, "source": "catalog", "confidence": mc.CONFIDENCE_PROVIDER_REPORTED,
    }
    assert model_output_limit.resolve_max_output_tokens(url, "unlisted").source == "default"
    assert model_output_limit.max_output_tokens(url, "unlisted") == 2048
    _settings(monkeypatch, {"default_max_output_tokens": 2048,
                            "model_limit_overrides": {"m": {"max_output_tokens": 30000}}})
    resolved = model_output_limit.resolve_max_output_tokens(url, "m")
    assert (resolved.value, resolved.source) == (30000, "force_override")
    assert model_output_limit.bound_output_tokens(url, "m", 50000) == 30000
    assert model_output_limit.bound_output_tokens(url, "m", 0) == 0


# ── num_ctx accepts typed counts ────────────────────────────────────────────


@pytest.mark.parametrize("text, expected", [
    ("32768", 32768), ("128k", 128000), ("1m", 1000000), ("1.5K", 1500),
    (" 200,000 tokens ", 200000), (4096, 4096),
])
def test_parse_token_count(text, expected):
    assert model_customization.parse_token_count(text) == expected


def test_num_ctx_validation_accepts_suffixes():
    assert model_customization.validate_settings({"num_ctx": "128k"}) == {"num_ctx": 128000}
    with pytest.raises(ValueError):
        model_customization.validate_settings({"num_ctx": "lots"})
    with pytest.raises(ValueError):
        model_customization.validate_settings({"num_ctx": "2m"})  # above the stored range


# ── Session context_info route exposes the source ───────────────────────────


def test_context_info_route_reports_window_ceiling_and_source(monkeypatch):
    import routes.session_routes as routes
    from fastapi import APIRouter

    _pin(monkeypatch, 16384)
    _serve(monkeypatch, [{"id": "gpt-4o", "context_length": 8192}])
    monkeypatch.setattr(routes, "_verify_session_owner", lambda *args: None)
    monkeypatch.setattr("src.tool_security.blocked_tools_for_owner", lambda owner: set())
    monkeypatch.setattr(routes, "router", APIRouter(prefix="/api"))
    session = SimpleNamespace(endpoint_url=URL, model="gpt-4o", cwd="")
    router = routes.setup_session_routes(SimpleNamespace(get_session=lambda sid: session), {})
    endpoint = next(r.endpoint for r in router.routes if r.path == "/api/session/{session_id}/context_info")
    request = SimpleNamespace(state=SimpleNamespace(api_token=False, api_token_owner="admin",
                                                    api_token_scopes=["chat"], current_user="admin"))
    out = asyncio.run(endpoint(request, "s1", cwd=None))
    assert out["context_length"] == 8192
    assert out["context_source"] == "server"
    assert out["context_confidence"] == mc.CONFIDENCE_PROVIDER_REPORTED
    assert out["context_ceiling"] == 8192
    assert out["context_ceiling_source"] == "server"
    assert out["context_clamped"] is True
