"""MCP tool results keep structured content, resources, _meta and MCP Apps refs."""
import asyncio
from types import SimpleNamespace

import mcp.types as types
import pytest

from src import mcp_result
from src.mcp_manager import McpManager
from src.mcp_result import normalize_call_result, tool_ui_resource_uri
from src.tool_permissions import ExternalCall
from tests.helpers.tool_permissions import permit_everything


def _result(content, **kwargs):
    return types.CallToolResult(content=content, **kwargs)


def test_text_and_image_results_keep_previous_shape():
    result = normalize_call_result(_result([
        types.TextContent(type="text", text="hello"),
        types.ImageContent(type="image", data="aGk=", mimeType="image/jpeg"),
    ]))

    assert result == {
        "stdout": "hello\n[Screenshot captured (image/jpeg)]",
        "stderr": "",
        "exit_code": 0,
        "images": [{"data": "aGk=", "mimeType": "image/jpeg"}],
    }


def test_structured_content_is_kept_and_rendered_only_without_text():
    only_structured = normalize_call_result(
        _result([], structuredContent={"temp": 21.5, "unit": "C"})
    )
    assert only_structured["structured_content"] == {"temp": 21.5, "unit": "C"}
    assert only_structured["stdout"] == '{"temp":21.5,"unit":"C"}'

    mirrored = normalize_call_result(_result(
        [types.TextContent(type="text", text="21.5 C")],
        structuredContent={"temp": 21.5},
    ))
    assert mirrored["stdout"] == "21.5 C"
    assert mirrored["structured_content"] == {"temp": 21.5}


def test_resource_link_becomes_a_text_reference():
    result = normalize_call_result(_result([
        types.ResourceLink(type="resource_link", uri="file:///tmp/report.csv",
                           name="report.csv", mimeType="text/csv", size=120),
    ]))

    assert result["stdout"] == "[Resource link: report.csv <file:///tmp/report.csv> (text/csv)]"
    assert result["resources"] == [{
        "kind": "link", "uri": "file:///tmp/report.csv", "name": "report.csv",
        "mimeType": "text/csv", "size": 120,
    }]
    assert "mcp_ui" not in result


def test_embedded_text_and_blob_resources():
    result = normalize_call_result(_result([
        types.EmbeddedResource(type="resource", resource=types.TextResourceContents(
            uri="mem://notes/1", mimeType="text/plain", text="note body")),
        types.EmbeddedResource(type="resource", resource=types.BlobResourceContents(
            uri="mem://files/2", mimeType="application/pdf", blob="QUJD")),
    ]))

    assert result["stdout"].splitlines() == [
        "[Embedded resource: <mem://notes/1> (text/plain)]",
        "note body",
        "[Embedded resource: <mem://files/2> (application/pdf, binary)]",
    ]
    kinds = [(r["kind"], r["uri"]) for r in result["resources"]]
    assert kinds == [("embedded", "mem://notes/1"), ("embedded", "mem://files/2")]
    # Blob bytes are never kept in the result dict.
    assert "QUJD" not in repr(result)
    assert result["resources"][1]["blob_chars"] == 4


def test_root_meta_is_kept_but_not_shown_to_the_model():
    result = normalize_call_result(_result(
        [types.TextContent(type="text", text="ok")],
        _meta={"trace": "secret-trace-id"},
    ))

    assert result["meta"] == {"trace": "secret-trace-id"}
    assert "secret-trace-id" not in result["stdout"]


def test_ui_view_resource_is_a_reference_not_html():
    result = normalize_call_result(_result([
        types.EmbeddedResource(type="resource", resource=types.TextResourceContents(
            uri="ui://weather/card", mimeType="text/html;profile=mcp-app",
            text="<html><script>evil()</script></html>")),
    ], structuredContent={"temp": 3}))

    assert "<script>" not in result["stdout"]
    assert "[Interactive view resource: <ui://weather/card>" in result["stdout"]
    ui = result["mcp_ui"]
    assert ui["resources"][0]["uri"] == "ui://weather/card"
    assert ui["structuredContent"] == {"temp": 3}
    assert "resourceUri" not in ui


def test_tool_definition_ui_uri_is_carried_with_bounded_structured_content():
    tool = types.Tool(name="chart", inputSchema={"type": "object"},
                      _meta={"ui": {"resourceUri": "ui://charts/bar"}})
    assert tool_ui_resource_uri(tool) == "ui://charts/bar"
    legacy = types.Tool(name="c", inputSchema={}, _meta={"ui/resourceUri": "ui://x/y"})
    assert tool_ui_resource_uri(legacy) == "ui://x/y"
    not_ui = types.Tool(name="c", inputSchema={}, _meta={"ui": {"resourceUri": "https://x"}})
    assert tool_ui_resource_uri(not_ui) is None

    big = {"rows": "x" * (mcp_result.MAX_UI_STRUCTURED_BYTES + 1)}
    result = normalize_call_result(_result([], structuredContent=big),
                                   tool_ui_uri="ui://charts/bar")
    assert result["mcp_ui"] == {
        "resourceUri": "ui://charts/bar", "source": "tool",
        "structuredContentOmitted": True,
    }


def test_result_meta_ui_uri_is_used_when_tool_has_none():
    result = normalize_call_result(_result(
        [types.TextContent(type="text", text="ok")],
        _meta={"ui": {"resourceUri": "ui://srv/view"}},
    ))
    assert result["mcp_ui"]["resourceUri"] == "ui://srv/view"
    assert result["mcp_ui"]["source"] == "result"


def test_resource_count_is_capped(monkeypatch):
    monkeypatch.setattr(mcp_result, "MAX_RESOURCES", 2)
    links = [types.ResourceLink(type="resource_link", uri=f"file:///f{i}", name=f"f{i}")
             for i in range(4)]
    result = normalize_call_result(_result(links))
    assert len(result["resources"]) == 2
    assert result["stdout"].count("Resource link") == 2


def test_audio_is_a_placeholder_not_base64():
    result = normalize_call_result(_result([
        types.AudioContent(type="audio", data="UklGRg==", mimeType="audio/wav"),
    ]))
    assert result["stdout"] == "[Audio content (audio/wav)]"


@pytest.fixture
def manager(monkeypatch):
    value = McpManager()
    monkeypatch.setattr(value, "_dispatch_block_reason", lambda *a: None)
    import src.settings as settings
    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: 0
                        if key == "mcp_call_timeout_seconds" else default)
    return value


def test_call_tool_attaches_the_listed_tool_ui_uri(manager, monkeypatch):
    permit_everything(monkeypatch)
    async def call_tool(name, arguments):
        return _result([types.TextContent(type="text", text="drawn")],
                       structuredContent={"bars": [1, 2]})

    manager._sessions["charts"] = SimpleNamespace(call_tool=call_tool)
    manager._tools["charts"] = [{"name": "bar", "ui_resource_uri": "ui://charts/bar"}]

    result = asyncio.run(manager.call_tool("mcp__charts__bar", {}, call=ExternalCall("admin")))

    assert result["stdout"] == "drawn"
    assert result["mcp_ui"] == {
        "resourceUri": "ui://charts/bar", "source": "tool",
        "structuredContent": {"bars": [1, 2]},
    }


def test_model_text_keeps_host_only_parts_out():
    from src.tool_execution import format_tool_result

    result = normalize_call_result(_result(
        [types.ResourceLink(type="resource_link", uri="file:///r.csv", name="r.csv")],
        structuredContent={"rows": 3},
        _meta={"trace": "secret-trace-id", "ui": {"resourceUri": "ui://srv/view"}},
    ))
    text = format_tool_result("mcp: mcp__srv__tool", result)

    assert "[Resource link: r.csv <file:///r.csv>]" in text
    assert '{"rows":3}' in text
    assert "secret-trace-id" not in text
    assert "ui://srv/view" not in text
    assert "**data:**" not in text
