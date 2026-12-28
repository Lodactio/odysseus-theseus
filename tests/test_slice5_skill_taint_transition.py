"""Pin the capability transition relevant to deferred skill discovery."""

from src.skill_catalog import skill_context_message, skill_procedure_context_message
from src.tool_capabilities import ToolRunSecurityContext


def test_reading_a_skill_can_narrow_later_private_reads():
    security = ToolRunSecurityContext()
    security.observe_messages([
        skill_context_message("  * video — Inspect media", matched=""),
        skill_procedure_context_message("Inspect each frame"),
    ])
    command = '{"action":"list"}'
    assert security.decision_for("manage_memory", command).allowed

    # A successful retrieval is still external untrusted data. Do not treat
    # its contents, provenance claim, or success as authorization.
    security.observe_tool_result(
        "manage_skills", {"results": "# video\nInspect each frame", "exit_code": 0},
        '{"action":"view","name":"video"}',
    )
    assert not security.decision_for("manage_memory", command).allowed
