"""Editor plan guard and browser contract regression tests."""
import json
import subprocess

from routes import editor_agent_routes as routes
from scripts.build_editor_prompts import OUTPUT
from src import editor_guards as guards
from src.editor_agent_model import _parse_self_check


def test_offline_contract_matches_installed_registry():
    script = f"import {{defaults}} from {json.dumps(OUTPUT.as_uri())}; console.log(JSON.stringify(defaults))"
    actual = subprocess.check_output(["node", "--input-type=module", "-e", script], text=True)
    assert json.loads(actual) == json.loads(json.dumps(routes.browser_contract()))
    assert guards.MEASURE not in routes.BROWSER_OPS
    assert "run_editor_script" not in routes._ALLOWED_PLAN_OPS


def test_portrait_and_title_guards():
    steps = [{"op": "photo.autoTone"}, {"op": "filters.apply", "params": {"id": "blur-gaussian"}}]
    request = "smooth skin and whiten teeth"
    guarded = guards.guard_plan(request, steps, {"bright": 0.1})
    assert [s["op"] for s in guarded] == ["retouch.skin", "retouch.teeth"]
    assert guards.guard_plan(request, steps, {"dark": 0.5})[0]["op"] == "photo.autoTone"
    title = guards.guard_plan("add title BEACH", [{"op": "text.add"}])
    assert title[-1]["op"] == "text.layout"
    assert guards.guard_plan("add title BEACH", title) == title
    assert guards.guard_plan(request, []) == []


def test_pixel_guard_requires_current_document_and_new_undo_entries():
    before = {"key": "a", "mark": 4, "clip": 0.01}
    after = {"key": "a", "mark": 5, "clip": 0.2, "delta": 0.01}
    assert guards.clipped(before, after)
    for invalid in (None, {**after, "key": "b"}, {**after, "mark": 4}, {**after, "clip": 2}):
        assert not guards.clipped(before, invalid)
    steps = [{"op": "photo.autoTone", "params": {}}]
    assert guards.strengthen("make it pop", steps, before, after) == []
    after["clip"] = 0.01
    additions = guards.strengthen("make it pop", steps, before, after)
    assert additions and all(s["op"] != "photo.autoTone" for s in additions)
    assert not guards.strengthen("add title", steps, before, after)
    assert not guards.strengthen("make it pop", [{"op": "document.crop"}], before, after)


def test_judge_and_dimensions():
    assert _parse_self_check("FAIL")["done"] is False
    assert _parse_self_check("OK")["done"] is True
    assert routes._format_target("Instagram story") == (1080, 1920)
    assert routes._format_target("Instagram") == (1080, 1350)
    assert routes._format_target("Instagram 1080x1080") == (1080, 1080)
