"""Load the bundled library once. Overrides are scoped to a single resolution."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

import yaml

from src.runtime_paths import get_app_root

from .models import PromptModule
from .validator import validate_module


class _HeaderLoader(yaml.SafeLoader):
    """Reject ambiguous contracts instead of silently letting the last key win."""

    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise ValueError("duplicate frontmatter key")
        return mapping


def _load_module(path: Path) -> PromptModule:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise ValueError(f"{path}: missing frontmatter")
    header, delimiter, body = text[4:].partition("\n---\n")
    if not delimiter:
        raise ValueError(f"{path}: missing frontmatter terminator")
    try:
        fields = yaml.load(header, Loader=_HeaderLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: invalid YAML") from exc
    if not isinstance(fields, dict) or {"body", "source_path", "override_source"} & fields.keys():
        raise ValueError(f"{path}: invalid frontmatter")
    return validate_module(PromptModule.model_validate({
        **fields, "body": body.strip(), "source_path": str(path),
    }))


class PromptRegistry:
    def __init__(self, root: Path | None = None):
        root = Path(root) if root is not None else Path(get_app_root()) / "resources" / "prompts"
        if not root.is_dir():
            raise FileNotFoundError(root)
        modules = {}
        for path in sorted(root.rglob("*.md")):
            module = _load_module(path)
            if module.id in modules:
                raise ValueError(f"{path}: duplicate prompt ID {module.id}")
            modules[module.id] = module
        self.modules = MappingProxyType(modules)

    def get(
        self, prompt_id: str, *, user_override: str | None = None, adapter_override: str | None = None,
    ) -> PromptModule:
        module = self.modules[prompt_id]
        for source, body in (("user", user_override), ("adapter", adapter_override)):
            if body is not None:
                if not isinstance(body, str):
                    raise ValueError(f"{prompt_id}: overrides must be plain text")
                return validate_module(module.model_copy(update={"override_source": source, "body": body}))
        return module


@lru_cache(maxsize=1)
def default_registry() -> PromptRegistry:
    return PromptRegistry()
