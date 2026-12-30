"""Contracts for memory suggestions and scheduled consolidation."""

import json
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, TypeAdapter

from src.prompts import PromptAssembler, render_messages
from src.prompts.responses import proposal_decoder


ImportCategory = Literal["identity", "preference", "fact", "contact", "project", "goal"]
TidyCategory = Literal["fact", "preference", "identity", "event", "contact", "project", "instruction", "goal"]


class Suggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_min_length=1, str_strip_whitespace=True)
    text: str


class ImportedSuggestion(Suggestion):
    category: ImportCategory


class Keep(Suggestion):
    id: str
    category: TidyCategory


class Drop(BaseModel):
    model_config = ConfigDict(extra="forbid", str_min_length=1, str_strip_whitespace=True)
    id: str
    reason: str


class TidyDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keep: list[Keep]
    drop: list[Drop]


EXTRACT_SCHEMA = TypeAdapter(list[Suggestion]).json_schema()
IMPORT_SCHEMA = TypeAdapter(list[ImportedSuggestion]).json_schema()
TIDY_SCHEMA = TidyDecision.model_json_schema()


def _messages(task, source, **inputs):
    assembler = PromptAssembler()
    return render_messages(assembler.assemble([
        assembler.slot(task, **inputs),
        assembler.slot("memory.route_source", memory_source=source),
    ]), mode="auxiliary", merge_system=True)


def extract_messages(history):
    # Preserve attribution without replaying roles, hidden reasoning or metadata.
    turns = []
    for message in history:
        content = message.get("content")
        if isinstance(content, list):
            content = "\n".join(
                part["text"] for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
        if isinstance(content, str) and content.strip():
            turns.append({"role": message.get("role"), "content": content})
    return _messages("memory.route_extract", json.dumps(turns, ensure_ascii=False))


def import_messages(filename, text):
    return _messages("memory.route_import", f"Document: {filename}\n\n{text}",
                     categories=", ".join(get_args(ImportCategory)))


def tidy_messages(items):
    return _messages("memory.action_tidy", json.dumps(items, ensure_ascii=False),
                     categories=", ".join(get_args(TidyCategory)))


def parse_tidy(raw, items):
    """Validate the complete plan before any writes. Ignore invisible or partial rows."""
    decision = TidyDecision.model_validate(proposal_decoder().decode(raw), strict=True)
    ids = [row.id for row in (*decision.keep, *decision.drop)]
    if len(ids) != len(set(ids)):
        raise ValueError("Repeated or conflicting memory IDs")
    if len({item["id"] for item in items}) != len(items):
        raise ValueError("Ambiguous stored memory IDs")
    if {item["id"] for item in items}.issubset({row.id for row in decision.drop}):
        raise ValueError("A cleanup cannot discard every memory")
    editable = {item["id"] for item in items if not item["truncated"]}
    return (
        {row.id: row for row in decision.keep if row.id in editable},
        {row.id: row.reason for row in decision.drop if row.id in editable},
    )
