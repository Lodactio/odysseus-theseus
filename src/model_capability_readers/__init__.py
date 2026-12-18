"""Vendor-specific model capability reader registry."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.model_capability_readers import generic_openai, google, llamacpp, lmstudio, ollama, openai, openrouter
from src.model_capability_readers.base import (
    ModelCapabilityRecord,
    VENDOR_ANTHROPIC,
    VENDOR_GENERIC_OPENAI,
    VENDOR_GOOGLE,
    VENDOR_HUGGINGFACE,
    VENDOR_LLAMACPP,
    VENDOR_LMSTUDIO,
    VENDOR_OLLAMA,
    VENDOR_OPENAI,
    VENDOR_OPENROUTER,
    VENDOR_SGLANG,
    VENDOR_UNKNOWN,
    VENDOR_VLLM,
    detect_vendor,
    stable_model_id_for,
)


READER_MODULES = {
    VENDOR_GENERIC_OPENAI: generic_openai,
    VENDOR_OPENAI: openai,
    VENDOR_OPENROUTER: openrouter,
    VENDOR_GOOGLE: google,
    VENDOR_LLAMACPP: llamacpp,
    VENDOR_OLLAMA: ollama,
    VENDOR_LMSTUDIO: lmstudio,
}


PLACEHOLDER_VENDOR_IDS = frozenset(
    {
        VENDOR_ANTHROPIC,
        VENDOR_HUGGINGFACE,
        VENDOR_SGLANG,
        VENDOR_VLLM,
    }
)


def reader_for_vendor(vendor: Any):
    vendor_id = str(vendor or "").strip().lower().replace("-", "_")
    return READER_MODULES.get(vendor_id, generic_openai)


def records_from_payload(
    payload: Mapping[str, Any],
    *,
    vendor: str | None = None,
    base_url: str = "",
    endpoint_kind: str = "",
    endpoint_id: str = "",
) -> tuple[ModelCapabilityRecord, ...]:
    vendor_id = vendor or detect_vendor(base_url, endpoint_kind)
    reader = reader_for_vendor(vendor_id)
    if reader is generic_openai:
        record_vendor = vendor_id if vendor_id not in {VENDOR_UNKNOWN, ""} else VENDOR_GENERIC_OPENAI
        return reader.records_from_payload(
            payload,
            vendor_id=record_vendor,
            endpoint_id=endpoint_id,
            base_url=base_url,
        )
    return reader.records_from_payload(payload, endpoint_id=endpoint_id, base_url=base_url)


def limits_by_model(
    payload: Mapping[str, Any],
    *,
    vendor: str | None = None,
    base_url: str = "",
    endpoint_kind: str = "",
) -> dict[str, dict[str, Any]]:
    """``{model_id: limits}`` from a fetched model-list payload, via the
    vendor's reader. Models whose reader reports no limits are left out.

    Best effort: a payload the reader cannot parse gives an empty map, so the
    caller falls back to its own field parsing.
    """
    try:
        records = records_from_payload(payload, vendor=vendor, base_url=base_url, endpoint_kind=endpoint_kind)
    except Exception:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for record in records:
        limits = dict(record.capability.limits)
        if record.model_id and limits:
            out[record.model_id] = limits
    return out


__all__ = [
    "ModelCapabilityRecord",
    "PLACEHOLDER_VENDOR_IDS",
    "READER_MODULES",
    "VENDOR_ANTHROPIC",
    "VENDOR_GENERIC_OPENAI",
    "VENDOR_GOOGLE",
    "VENDOR_HUGGINGFACE",
    "VENDOR_LLAMACPP",
    "VENDOR_LMSTUDIO",
    "VENDOR_OLLAMA",
    "VENDOR_OPENAI",
    "VENDOR_OPENROUTER",
    "VENDOR_SGLANG",
    "VENDOR_UNKNOWN",
    "VENDOR_VLLM",
    "detect_vendor",
    "limits_by_model",
    "reader_for_vendor",
    "records_from_payload",
    "stable_model_id_for",
]
