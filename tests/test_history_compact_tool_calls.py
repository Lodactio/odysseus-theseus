from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from core.models import ChatMessage
import routes.history_routes as history_routes
import routes.session_routes as session_routes


class _FakeSessionManager:
    def __init__(self, session):
        self.session = session
        self.saved = False
        self.inserted = None

    def get_session(self, session_id):
        if session_id != self.session.id:
            raise KeyError(session_id)
        return self.session

    def save_sessions(self):
        self.saved = True

    def insert_message_at(self, session_id, index, message):
        if session_id != self.session.id:
            return False
        self.inserted = (index, message)
        self.session.history.insert(index, message)
        self.session.message_count = len(self.session.history)
        return True


class _FakeSession:
    id = "session-1"
    name = "Tool session"
    endpoint_url = "http://example.test/v1"
    model = "test-model"
    headers = {}
    owner = "session-owner"

    def __init__(self, history):
        self.history = history
        self.message_count = len(history)

    def get_context_messages(self):
        return [
            msg.to_dict() if isinstance(msg, ChatMessage) else msg
            for msg in self.history
        ]


def _compact_prompt_for(monkeypatch, history):
    # The live POST /api/session/{id}/compact is session_routes' route; the
    # shadowed duplicate in history_routes was removed (Magic Begone B5).
    response, captured, manager = _registered_compact_response(monkeypatch, history)
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert manager.inserted is not None
    assert any(
        kind == "utility"
        and kwargs.get("fallback_url") == manager.session.endpoint_url
        and kwargs.get("fallback_model") == manager.session.model
        and kwargs.get("fallback_headers") == manager.session.headers
        for kind, _owner, kwargs in captured.get("fallback_calls", [])
    )
    return captured["messages"][1]["content"]


def test_history_router_no_longer_defines_compact():
    app = FastAPI()
    app.include_router(history_routes.setup_history_routes(_FakeSessionManager(_FakeSession([]))))
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/api/session/{session_id}/compact" not in paths


def _registered_compact_response(monkeypatch, history, active_run=False):
    captured = {}

    async def fake_llm_call_async(endpoint_url, model, messages, **kwargs):
        captured["messages"] = messages
        return "Summary text"

    monkeypatch.setattr(
        session_routes,
        "router",
        APIRouter(prefix="/api", tags=["sessions"]),
    )
    monkeypatch.setattr(session_routes, "_verify_session_owner", lambda request, session_id: None)

    import src.agent_runs as agent_runs
    import src.endpoint_resolver as endpoint_resolver
    import src.llm_core as llm_core

    monkeypatch.setattr(agent_runs, "is_active", lambda session_id: active_run)
    def fake_resolve_endpoint(kind, owner=None, **kwargs):
        captured.setdefault("resolve_calls", []).append((kind, owner))
        if "fallback_url" in kwargs:
            captured.setdefault("fallback_calls", []).append(
                (kind, owner, kwargs)
            )
        return None, None, {}

    monkeypatch.setattr(endpoint_resolver, "resolve_endpoint", fake_resolve_endpoint)
    monkeypatch.setattr(llm_core, "llm_call_async", fake_llm_call_async)

    session = _FakeSession(history)
    manager = _FakeSessionManager(session)
    app = FastAPI()
    app.include_router(session_routes.setup_session_routes(manager, {}))

    response = TestClient(app).post("/api/session/session-1/compact")
    return response, captured, manager


def test_manual_compact_tolerates_chatmessage_with_none_content(monkeypatch):
    compact_prompt = _compact_prompt_for(
        monkeypatch,
        [
            ChatMessage(role="user", content="start"),
            ChatMessage(role="assistant", content=None),
            ChatMessage(role="tool", content="tool result"),
            ChatMessage(role="assistant", content="done"),
            ChatMessage(role="user", content="next"),
            ChatMessage(role="assistant", content="final"),
        ],
    )
    assert "ASSISTANT: None" not in compact_prompt
    assert "ASSISTANT: " in compact_prompt


def test_manual_compact_tolerates_dict_message_with_none_content(monkeypatch):
    compact_prompt = _compact_prompt_for(
        monkeypatch,
        [
            {"role": "user", "content": "start"},
            {"role": "assistant", "content": None},
            ChatMessage(role="tool", content="tool result"),
            ChatMessage(role="assistant", content="done"),
            ChatMessage(role="user", content="next"),
            ChatMessage(role="assistant", content="final"),
        ],
    )
    assert "ASSISTANT: None" not in compact_prompt
    assert "ASSISTANT: " in compact_prompt


def test_registered_manual_compact_route_tolerates_none_content(monkeypatch):
    response, captured, manager = _registered_compact_response(
        monkeypatch,
        [
            ChatMessage(role="user", content="start"),
            ChatMessage(role="assistant", content=None),
            ChatMessage(role="tool", content="tool result"),
            ChatMessage(role="assistant", content="done"),
            ChatMessage(role="user", content="next"),
            ChatMessage(role="assistant", content="final"),
        ],
    )

    assert response.status_code == 200
    assert response.json()["ok"] is True
    compact_prompt = captured["messages"][1]["content"]
    assert "ASSISTANT: None" not in compact_prompt
    assert "ASSISTANT: " in compact_prompt
    assert manager.inserted is not None


def test_registered_manual_compact_route_uses_session_owner(monkeypatch):
    response, captured, manager = _registered_compact_response(
        monkeypatch,
        [
            ChatMessage(role="user", content="start"),
            ChatMessage(role="assistant", content="tool call"),
            ChatMessage(role="tool", content="tool result"),
            ChatMessage(role="assistant", content="done"),
            ChatMessage(role="user", content="next"),
            ChatMessage(role="assistant", content="final"),
        ],
    )

    assert response.status_code == 200
    assert manager.inserted is not None
    assert ("utility", "session-owner") in captured["resolve_calls"]
    assert any(
        kind == "utility"
        and owner == "session-owner"
        and kwargs.get("fallback_url") == manager.session.endpoint_url
        and kwargs.get("fallback_model") == manager.session.model
        and kwargs.get("fallback_headers") == manager.session.headers
        for kind, owner, kwargs in captured.get("fallback_calls", [])
    )


def test_registered_manual_compact_route_rejects_active_agent_run(monkeypatch):
    response, captured, manager = _registered_compact_response(
        monkeypatch,
        [
            ChatMessage(role="user", content="start"),
            ChatMessage(role="assistant", content="tool call"),
            ChatMessage(role="tool", content="tool result"),
            ChatMessage(role="assistant", content="done"),
            ChatMessage(role="user", content="next"),
            ChatMessage(role="assistant", content="final"),
        ],
        active_run=True,
    )

    assert response.status_code == 409
    assert "active run" in response.text
    assert captured == {}
    assert manager.inserted is None


def test_manual_compact_keeps_every_stored_message(monkeypatch):
    history = [
        ChatMessage(role="user", content=f"turn {i}") if i % 2 == 0
        else ChatMessage(role="assistant", content=f"reply {i}")
        for i in range(12)
    ]
    original = list(history)
    response, _captured, manager = _registered_compact_response(monkeypatch, history)

    assert response.status_code == 200
    body = response.json()
    # 12 // 4 = 3 -> kept tail is clamped to the 4-message minimum.
    assert body["summarized"] == 8 and body["kept"] == 4
    stored = manager.session.history
    index, record = manager.inserted
    assert index == 8
    assert [m for m in stored if m is not record] == original
    assert record.metadata["compacted"] is True
    assert record.metadata["compaction"]["number"] == 1
    assert body["message_count"] == 13
