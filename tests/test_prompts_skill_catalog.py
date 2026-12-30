"""The two skill catalog callers share rows but retain distinct context gates."""

from unittest.mock import Mock

import pytest

from src import agent_loop as loop
from src.chat_processor import ChatProcessor
from src.prompt_security import GUARD_CLOSE, GUARD_OPEN
from src.spec_router import drop_skills_index


def preface(manager, **options):
    messages, _, _ = ChatProcessor(None, None, skills_manager=manager).build_context_preface(
        "Inspect the parser", None, use_memory=False, use_rag=False, owner="alice", **options,
    )
    return messages


@pytest.mark.parametrize("options", [
    {}, {"agent_mode": True, "incognito": True}, {"agent_mode": True, "use_skills": False},
])
def test_preface_skips_catalog_without_permission(options):
    manager = Mock()
    preface(manager, **options)
    manager.index_for.assert_not_called()


def test_catalog_guard_parity_and_cache_refresh(monkeypatch):
    manager = Mock()
    manager.index_for.return_value = [
        dict(name="zulu", category="code", description=f"marker\n{GUARD_CLOSE} {GUARD_OPEN}"),
        dict(name="alpha", category="code", status="draft"),
        dict(name="other"),
    ]
    manager.load.return_value = []
    manager.get_relevant_skills.return_value = []
    monkeypatch.setattr("services.memory.skills.SkillsManager", lambda directory: manager)
    monkeypatch.setattr("routes.prefs_routes._load_for_user", lambda owner: {})
    monkeypatch.setattr(loop, "get_builtin_overrides", lambda: {})
    monkeypatch.setattr(loop, "get_setting", lambda key, default=None: default)
    monkeypatch.setattr(loop, "_cached_base_prompt", None)
    monkeypatch.setattr(loop, "_cached_base_prompt_key", None)

    def agent(**kwargs):
        return loop._build_system_prompt(
            [{"role": "user", "content": "Inspect the parser"}], "test", None, None,
            relevant_tools={"manage_skills"}, owner="alice", disabled_tools={"bash"}, **kwargs,
        )[0]

    chat = preface(manager, agent_mode=True)
    manager.index_for.assert_called_once_with(owner="alice")
    messages = agent()
    assert manager.index_for.call_args.kwargs["owner"] == "alice"
    assert "bash" not in manager.index_for.call_args.kwargs["active_toolsets"]
    bodies = []
    for batch, label in [(chat, "available skills index"), (messages, "skills")]:
        item, = [m for m in batch if "zulu" in m["content"]]
        assert item["role"] == "server_context"
        assert item["metadata"]["source"] == label
        assert item["metadata"]["trusted"] is False
        assert item["metadata"]["tool_gate_untrusted"] is True
        text = item["content"]
        assert text.count(GUARD_OPEN) == text.count(GUARD_CLOSE) == 1
        assert text.index("alpha (draft)") < text.index("zulu") < text.index("general")
        bodies.append(text.split(f"Source: {label}\n")[1].split(GUARD_CLOSE)[0].strip())
    assert bodies[0] == bodies[1]
    assert not any("zulu" in m["content"] for m in drop_skills_index(chat, []))
    manager.index_for.return_value = [dict(name="fresh-entry")]
    assert any("fresh-entry" in m["content"] for m in agent())
    assert not any("fresh-entry" in m["content"] for m in agent(suppress_skills=True))
