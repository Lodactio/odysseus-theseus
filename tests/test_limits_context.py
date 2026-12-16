"""Limits audit steps 5 and 6: the unknown context window is a setting, a
reported window beats the name table, and input budgets scale with context."""

import sys
import types

import pytest

import src.model_context as model_context
import src.settings as settings
from src.settings import DEFAULT_SETTINGS


@pytest.fixture(autouse=True)
def _clean_caches():
    model_context._context_cache.clear()
    model_context._catalog_ctx_cache.clear()
    model_context._context_source.clear()
    yield
    model_context._context_cache.clear()
    model_context._catalog_ctx_cache.clear()
    model_context._context_source.clear()


def _set(monkeypatch, values):
    real = settings.get_setting

    def fake(key, default=None):
        if key in values:
            return values[key]
        return real(key, default)

    monkeypatch.setattr(settings, "get_setting", fake)


class _Resp:
    def __init__(self, payload, ok=True):
        self._payload = payload
        self.is_success = ok

    def json(self):
        return self._payload


def _serve_models(monkeypatch, entries):
    monkeypatch.setattr(model_context.httpx, "get", lambda url, *a, **k: _Resp({"data": entries}))


# ── Step 5: unknown context window ──────────────────────────────────────────

def test_default_lives_in_default_settings_only():
    assert DEFAULT_SETTINGS["unknown_context_window"] == 32768
    assert not hasattr(model_context, "DEFAULT_CONTEXT")


def test_unknown_window_reads_setting_at_call_time(monkeypatch):
    _set(monkeypatch, {"unknown_context_window": 8192})
    assert model_context.unknown_context_window() == 8192
    _set(monkeypatch, {"unknown_context_window": 65536})
    assert model_context.unknown_context_window() == 65536


def test_unknown_window_clamps_and_survives_bad_values(monkeypatch):
    _set(monkeypatch, {"unknown_context_window": 10})
    assert model_context.unknown_context_window() == model_context.MIN_UNKNOWN_CONTEXT_WINDOW
    _set(monkeypatch, {"unknown_context_window": "lots"})
    assert model_context.unknown_context_window() == DEFAULT_SETTINGS["unknown_context_window"]


def test_unreported_model_is_unknown_and_uses_setting(monkeypatch):
    _set(monkeypatch, {"unknown_context_window": 12000})
    _serve_models(monkeypatch, [{"id": "mystery-model"}])
    url = "https://api.example.invalid/v1/chat/completions"
    ctx, known = model_context.get_context_length_known(url, "mystery-model")
    assert (ctx, known) == (12000, False)
    assert isinstance(ctx, model_context.UnknownContextWindow)
    assert model_context.get_context_info(url, "mystery-model") == (12000, "unknown")
    assert model_context.budget_context_for_model(url, "mystery-model") == 0


def test_cached_unknown_follows_setting_change(monkeypatch):
    # Configured proxies cache "unknown" to avoid re-fetching the catalog; a
    # changed setting must still apply without a restart.
    mod = types.ModuleType("core.database")

    class _Col:
        def __eq__(self, other):
            return True

    mod.ModelEndpoint = types.SimpleNamespace(is_enabled=_Col())
    row = types.SimpleNamespace(base_url="https://proxy.example.invalid/v1", endpoint_kind="proxy",
                                api_key="k", is_enabled=True)

    class _Db:
        def query(self, _m):
            return self

        def filter(self, *_a):
            return self

        def all(self):
            return [row]

        def close(self):
            pass

    mod.SessionLocal = _Db
    monkeypatch.setitem(sys.modules, "core.database", mod)
    _serve_models(monkeypatch, [])
    url = "https://proxy.example.invalid/v1/chat/completions"
    _set(monkeypatch, {"unknown_context_window": 9000})
    assert model_context.get_context_length_known(url, "nobody-knows") == (9000, False)
    assert (url, "nobody-knows") in model_context._context_cache
    _set(monkeypatch, {"unknown_context_window": 20000})
    assert model_context.get_context_length_known(url, "nobody-knows") == (20000, False)


def test_reported_window_beats_larger_table_entry(monkeypatch):
    # gpt-4o is 128000 in the table; a capped endpoint reporting 8192 wins.
    _serve_models(monkeypatch, [{"id": "gpt-4o", "context_length": 8192}])
    url = "https://capped.example.invalid/v1/chat/completions"
    assert model_context.get_context_info(url, "gpt-4o") == (8192, "server")


def test_reported_window_beats_smaller_table_entry(monkeypatch):
    _serve_models(monkeypatch, [{"id": "gpt-4", "context_length": 32768}])
    url = "https://big.example.invalid/v1/chat/completions"
    assert model_context.get_context_info(url, "gpt-4") == (32768, "server")


def test_table_applies_only_when_nothing_reported(monkeypatch):
    _serve_models(monkeypatch, [{"id": "gpt-4o"}])
    url = "https://silent.example.invalid/v1/chat/completions"
    assert model_context.get_context_info(url, "gpt-4o") == (128000, "table")


def test_override_source(monkeypatch):
    monkeypatch.setattr(model_context, "_configured_context_window", lambda u, m: 16384)
    assert model_context.get_context_info("http://x/v1", "m") == (16384, "override")


@pytest.mark.parametrize("field", ["max_input_tokens", "inputTokenLimit"])
def test_provider_input_limit_fields_are_read(field):
    assert model_context._model_ctx_from_entry({"id": "m", field: 200000}) == 200000


def test_ollama_builder_tells_fallback_from_equal_real_window(monkeypatch):
    from src import llm_core

    _set(monkeypatch, {"unknown_context_window": 32768})
    fallback = model_context.unknown_context_window()
    msgs = [{"role": "user", "content": "x"}]
    assert "num_ctx" not in llm_core._build_ollama_payload("m", msgs, 0.5, 10, num_ctx=fallback).get("options", {})
    assert llm_core._build_ollama_payload("m", msgs, 0.5, 10, num_ctx=32768)["options"]["num_ctx"] == 32768


def test_hwfit_unreported_context_uses_setting(monkeypatch):
    from services.hwfit import fit

    _set(monkeypatch, {"unknown_context_window": 24576})
    assert fit._unknown_model_context() == 24576
    assert not hasattr(fit, "_DEFAULT_MODEL_CONTEXT")


def test_context_info_route_reports_source():
    import inspect
    from routes import session_routes

    assert '"context_source": ctx_source' in inspect.getsource(session_routes)


# ── Step 6: input budgets scale with the context window ─────────────────────

from src import context_share  # noqa: E402


def test_context_share_equals_old_value_at_reference_and_grows():
    for old in (24000, 15000, 10000, 8000, 6000):
        share = context_share.share_at_reference(old)
        assert context_share.context_share_chars(128_000, share, old) == old
        assert context_share.scaled_chars(128_000, old) == old
        assert context_share.scaled_chars(1_000_000, old) == int(1_000_000 * share * 4)
        # Small or unknown windows keep the old value as the floor.
        assert context_share.scaled_chars(8192, old) == old
        assert context_share.scaled_chars(0, old) == old
        assert context_share.scaled_chars(None, old) == old


def test_tool_output_share_follows_bound_tool_output_limit():
    from src.tool_output_limit import bind_tool_output_limit, reset_tool_output_limit

    assert context_share.tool_output_share_chars(8000) == 8000  # unbound
    token = bind_tool_output_limit(128_000)
    try:
        assert context_share.tool_output_share_chars(8000) == 8000
    finally:
        reset_tool_output_limit(token)
    token = bind_tool_output_limit(1_000_000)
    try:
        assert context_share.tool_output_share_chars(8000) == 8000 * 80_000 // 10_240
    finally:
        reset_tool_output_limit(token)


def test_model_context_tokens_only_trusts_discovered_windows(monkeypatch):
    monkeypatch.setattr(model_context, "get_context_length_known", lambda u, m: (32768, False))
    assert context_share.model_context_tokens("http://x/v1", "m") == 0
    monkeypatch.setattr(model_context, "get_context_length_known", lambda u, m: (400_000, True))
    assert context_share.model_context_tokens("http://x/v1", "m") == 400_000
    assert context_share.model_context_tokens("", "m") == 0


def test_inline_attachment_budget_scales_with_window(tmp_path):
    from src import document_processor as dp

    body = "x" * 200_000
    path = tmp_path / "big.txt"
    path.write_text(body)

    class _Handler:
        def resolve_upload(self, fid, owner=None):
            return {"path": str(path), "name": "big.txt", "mime": "text/plain"}

        def _inside_upload_dir(self, p):
            return True

        def is_image_file(self, *a):
            return False

        def is_audio_file(self, *a):
            return False

        def is_document_file(self, *a):
            return True

    def inline_len(window):
        content = dp.build_user_content("hi", ["f"], str(tmp_path), _Handler(), context_tokens=window)
        text = content if isinstance(content, str) else content[0]["text"]
        return text.count("x")

    at_ref = inline_len(128_000)
    # The shared budget (24,000 at 128k) also holds the file header.
    assert dp.MAX_INLINE_ATTACHMENT_CHARS - 500 < at_ref <= dp.MAX_INLINE_ATTACHMENT_CHARS
    assert inline_len(0) == at_ref
    assert inline_len(1_000_000) > 100_000
    # The budget is per call: nothing leaks into the next call.
    assert dp._INLINE_CONTEXT_TOKENS.get() == 0


def test_youtube_caps_accept_scaled_limits():
    from services.youtube import youtube_handler as yt

    data = {"success": True, "transcript": "t", "video_id": "v",
            "segments": [{"timestamp": "00:01", "text": "w" * 20_000}]}
    small = yt.format_transcript_for_context(data, "u")
    big = yt.format_transcript_for_context(data, "u", max_chars=50_000)
    assert "Timestamped Transcript" not in small
    assert "Timestamped Transcript" in big


def test_read_file_cap_is_old_value_at_reference_window():
    from src.agent_tools import filesystem_tools
    from src.constants import MAX_READ_CHARS
    from src.tool_output_limit import bind_tool_output_limit, reset_tool_output_limit

    assert filesystem_tools.read_file_chars() == MAX_READ_CHARS
    token = bind_tool_output_limit(2_000_000)
    try:
        assert filesystem_tools.read_file_chars() > MAX_READ_CHARS
    finally:
        reset_tool_output_limit(token)


def test_converted_sites_use_shared_helper():
    import inspect
    from routes.email import email_pollers, email_routes
    from routes.memory import memory_routes
    from services.skills import evaluation
    from src import chat_processor, deep_research

    for module, name in (
        (chat_processor, "_MAX_RAG_CONTEXT_CHARS"),
        (deep_research, "DEFAULT_MAX_CONTENT_CHARS"),
        (evaluation, "_TRANSCRIPT_CLIP_CHARS"),
        (memory_routes, "_IMPORT_MAX_CHARS"),
        (email_pollers, "_ATTACHMENT_TEXT_MAX_CHARS"),
        (email_routes, "_ATTACHMENT_TEXT_MAX_CHARS"),
    ):
        source = inspect.getsource(module)
        assert f"scaled_chars(" in source and name in source, module.__name__


def test_deep_research_content_budget_scales(monkeypatch):
    from src import deep_research

    monkeypatch.setattr(context_share, "model_context_tokens", lambda u, m: 1_000_000)
    researcher = deep_research.DeepResearcher("http://x/v1", "m")
    assert researcher.max_content_chars == context_share.scaled_chars(1_000_000, 15000)
    monkeypatch.setattr(context_share, "model_context_tokens", lambda u, m: 0)
    assert deep_research.DeepResearcher("http://x/v1", "m").max_content_chars == 15000
    assert deep_research.DeepResearcher("http://x/v1", "m", max_content_chars=500).max_content_chars == 500


# ── Context window "Auto" in the settings UI ────────────────────────────────


def test_auto_context_info_ignores_pinned_value(monkeypatch):
    _serve_models(monkeypatch, [{"id": "gpt-4o", "context_length": 8192}])
    monkeypatch.setattr(model_context, "_configured_context_window", lambda u, m: 16384)
    url = "https://pinned.example.invalid/v1/chat/completions"
    assert model_context.get_context_info(url, "gpt-4o") == (16384, "override")
    assert model_context.auto_context_info(url, "gpt-4o") == (8192, "server")


def test_auto_context_info_falls_back_to_unknown_setting(monkeypatch):
    _serve_models(monkeypatch, [])
    _set(monkeypatch, {"unknown_context_window": 32768})
    url = "https://silent.example.invalid/v1/chat/completions"
    assert model_context.auto_context_info(url, "nobody-knows") == (32768, "unknown")


def test_detected_context_never_raises_for_unknown_endpoint(monkeypatch):
    from src import model_customization

    def boom():
        raise RuntimeError("no database")

    monkeypatch.setattr(model_customization, "_session_factory", boom)
    assert model_customization.detected_context("ep", "m") is None
    assert model_customization.detected_context("ep", "") is None


def test_unknown_context_window_row_is_a_slider():
    from pathlib import Path

    html = (Path(__file__).resolve().parent.parent / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="set-unknownContextWindowRange" class="preset-range"' in html
    assert ">Context window when unknown<" in html
    assert 'id="adm-mc-num_ctx" type="text" inputmode="numeric" placeholder="Auto"' in html
