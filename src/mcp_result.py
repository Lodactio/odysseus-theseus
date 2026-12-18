"""Normalise an MCP ``CallToolResult`` into the agent tool result dict.

The model sees text: text content, a compact JSON rendering of
``structuredContent`` when the server sent no text, and one reference line per
resource link or embedded resource. The result dict also keeps the parts the
text cannot carry, for the host and the UI:

- ``structured_content``: the server's ``structuredContent`` object.
- ``resources``: metadata of resource links and embedded resources (uri,
  name, title, description, mimeType, size). Blob bytes are never kept.
- ``meta``: the result's root ``_meta``. It is never shown to the model.
- ``mcp_ui``: the MCP Apps view reference (``ui://`` resource) of the tool or
  result, if any, for the frontend. Nothing is fetched or rendered here.

Duck typing is kept so plain objects with ``text``/``data`` still work.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

UI_SCHEME = "ui://"

# Payload guards, not model limits: they cap what a third-party server can
# push into the tool event and the saved history. Fixed on purpose.
MAX_RESOURCES = 32
MAX_FIELD_CHARS = 2048
MAX_UI_STRUCTURED_BYTES = 64 * 1024

_RESOURCE_FIELDS = ("uri", "name", "title", "description", "mimeType")


def _plain(value: Any) -> Any:
    """Return a JSON-safe copy of a pydantic model or plain value."""
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            return dump(mode="json", by_alias=True, exclude_none=True)
        except Exception:
            pass
    try:
        return json.loads(json.dumps(value, default=str))
    except Exception:
        return str(value)


def _short(value: Any) -> str:
    text = str(value)
    return text if len(text) <= MAX_FIELD_CHARS else text[: MAX_FIELD_CHARS - 3] + "..."


def _meta_of(obj: Any) -> Optional[Dict[str, Any]]:
    meta = getattr(obj, "meta", None)
    if meta is None and isinstance(obj, dict):
        meta = obj.get("_meta", obj.get("meta"))
    if not isinstance(meta, dict) or not meta:
        return None
    plain = _plain(meta)
    return plain if isinstance(plain, dict) else None


def ui_resource_uri(meta: Any) -> Optional[str]:
    """The ``ui://`` view uri of an MCP Apps ``_meta`` block, if any.

    Accepts ``_meta.ui.resourceUri`` and the older flat ``_meta["ui/resourceUri"]``.
    """
    if not isinstance(meta, dict):
        return None
    ui = meta.get("ui")
    uri = ui.get("resourceUri") if isinstance(ui, dict) else None
    if not uri:
        uri = meta.get("ui/resourceUri")
    if isinstance(uri, str) and uri.startswith(UI_SCHEME) and len(uri) <= MAX_FIELD_CHARS:
        return uri
    return None


def tool_ui_resource_uri(tool: Any) -> Optional[str]:
    """The ``ui://`` view uri declared on an MCP tool definition, if any."""
    return ui_resource_uri(_meta_of(tool))


def _resource_entry(kind: str, source: Any) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"kind": kind}
    for field in _RESOURCE_FIELDS:
        value = getattr(source, field, None)
        if value not in (None, ""):
            entry[field] = _short(value)
    size = getattr(source, "size", None)
    if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
        entry["size"] = size
    if str(entry.get("uri", "")).startswith(UI_SCHEME):
        entry["ui"] = True
    return entry


def _reference_line(label: str, entry: Dict[str, Any], extra: str = "") -> str:
    parts = [label + ":"]
    name = entry.get("title") or entry.get("name")
    if name:
        parts.append(str(name))
    parts.append(f"<{entry.get('uri', '')}>")
    details = [d for d in (entry.get("mimeType"), extra) if d]
    if details:
        parts.append(f"({', '.join(details)})")
    return "[" + " ".join(parts) + "]"


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def normalize_call_result(result: Any, *, tool_ui_uri: Optional[str] = None) -> Dict[str, Any]:
    """Build the agent tool result dict from an MCP call result."""
    output_parts: List[str] = []
    images: List[Dict[str, Any]] = []
    resources: List[Dict[str, Any]] = []
    has_text = False

    def add_resource(entry: Dict[str, Any]) -> bool:
        if len(resources) >= MAX_RESOURCES:
            return False
        resources.append(entry)
        return True

    for content in getattr(result, "content", None) or []:
        ctype = getattr(content, "type", "")
        if ctype == "resource_link":
            entry = _resource_entry("link", content)
            if add_resource(entry):
                output_parts.append(_reference_line("Resource link", entry))
        elif ctype == "resource" and hasattr(content, "resource"):
            inner = content.resource
            entry = _resource_entry("embedded", inner)
            text = getattr(inner, "text", None)
            blob = getattr(inner, "blob", None)
            if isinstance(blob, str):
                entry["blob_chars"] = len(blob)
            if not add_resource(entry):
                continue
            if entry.get("ui"):
                # An interactive view: its HTML is for the host, not the model.
                output_parts.append(_reference_line("Interactive view resource", entry))
            elif isinstance(text, str):
                output_parts.append(_reference_line("Embedded resource", entry))
                output_parts.append(text)
                has_text = True
            else:
                output_parts.append(_reference_line("Embedded resource", entry, "binary"))
        elif hasattr(content, "text"):
            output_parts.append(content.text)
            has_text = True
        elif ctype == "image" and hasattr(content, "data"):
            # Image content (e.g. Playwright screenshots)
            mime = getattr(content, "mimeType", "image/png")
            images.append({"data": content.data, "mimeType": mime})
            output_parts.append(f"[Screenshot captured ({mime})]")
        elif ctype == "audio":
            # Base64 audio is useless to the model as text.
            output_parts.append(f"[Audio content ({getattr(content, 'mimeType', '') or 'audio'})]")
        elif hasattr(content, "data"):
            output_parts.append(str(content.data))

    structured = getattr(result, "structuredContent", None)
    if structured is not None:
        structured = _plain(structured)
        if not has_text:
            # The spec asks servers to mirror structured content as text;
            # when one does not, give the model the JSON. Length is bounded
            # later by the normal tool output limit.
            output_parts.append(compact_json(structured))

    output = "\n".join(output_parts)
    is_error = bool(getattr(result, "isError", False))
    result_dict: Dict[str, Any] = {
        "stdout": output if not is_error else "",
        "stderr": output if is_error else "",
        "exit_code": 1 if is_error else 0,
    }
    if is_error and output:
        result_dict["untrusted_content"] = True
    if images:
        result_dict["images"] = images
    if structured is not None:
        result_dict["structured_content"] = structured
    if resources:
        result_dict["resources"] = resources
    meta = _meta_of(result)
    if meta:
        result_dict["meta"] = meta

    ui = _ui_reference(tool_ui_uri, meta, resources, structured)
    if ui:
        result_dict["mcp_ui"] = ui
    return result_dict


def _ui_reference(
    tool_ui_uri: Optional[str],
    meta: Optional[Dict[str, Any]],
    resources: List[Dict[str, Any]],
    structured: Any,
) -> Optional[Dict[str, Any]]:
    """The MCP Apps reference forwarded to the frontend, or None."""
    uri = tool_ui_uri if isinstance(tool_ui_uri, str) and tool_ui_uri.startswith(UI_SCHEME) else None
    source = "tool" if uri else None
    if not uri:
        uri = ui_resource_uri(meta)
        source = "result" if uri else None
    ui_resources = [r for r in resources if r.get("ui")]
    if not uri and not ui_resources:
        return None
    ref: Dict[str, Any] = {}
    if uri:
        ref["resourceUri"] = uri
        ref["source"] = source
    if ui_resources:
        ref["resources"] = ui_resources
    if structured is not None:
        encoded = compact_json(structured)
        if len(encoded.encode("utf-8")) <= MAX_UI_STRUCTURED_BYTES:
            ref["structuredContent"] = structured
        else:
            ref["structuredContentOmitted"] = True
    return ref
