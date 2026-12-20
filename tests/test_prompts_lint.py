"""Prompt library CI, including contracts that require application dependencies."""
from importlib import import_module

import jsonschema
import pytest

from scripts import check_prompts as lint
from scripts import check_rules


def test_registered_prompt_contracts():
    from src.prompts import PromptRegistry

    registry = PromptRegistry()
    assert registry.modules, "No built-in prompt assets found"
    for prompt in registry.modules.values():
        examples = list(lint.json_examples(prompt.body))
        ref = prompt.output_contract.schema_ref
        if ref:
            module_name, constant = ref.split(":")
            schema = getattr(import_module(module_name), constant)
            validator = jsonschema.validators.validator_for(schema)
            validator.check_schema(schema)
            for example in examples:
                validator(schema).validate(example)
        elif prompt.output_contract.kind == "json_schema" and examples:
            pytest.fail(f"{prompt.id} needs a schema_ref for JSON examples")


@pytest.mark.parametrize("invalid", [
    "## Wrong heading", "### First\n### Second", "### Title\n- wrong bullet",
    "### Title\n* rule\n   * wrong depth", "### Title\n* CRITICAL",
    "### Title\n* " + "x" * lint.BULLET_LIMIT, "### Title\n```json",
])
def test_style_guard(invalid):
    assert list(lint.style_errors(invalid))


def test_nested_markdown_and_quoted_data():
    example = '### First\n* Rule\n  * Detail\n\n***\n\n### Second\n```json\n{"status":"CRITICAL"}\n```'
    assert not list(lint.style_errors(example))
    assert list(lint.json_examples(example)) == [{"status": "CRITICAL"}]


def test_prompt_liveness_duplicates_and_examples(tmp_path):
    folder = tmp_path / "resources/prompts"
    folder.mkdir(parents=True)
    body = "---\nid: demo.fake\n---\n### Example\n```json\n{} // comment\n```"
    (folder / "a.md").write_text(body)
    (folder / "b.md").write_text(body.replace("Example", "Input"))
    errors = [err.message for err in check_rules.scan_prompt_library(tmp_path)]
    assert any("duplicate prompt id" in msg for msg in errors)
    assert any("invalid JSON" in msg for msg in errors)
    assert any("no literal caller" in msg for msg in errors)
    (tmp_path / "app.py").write_text("render_prompt('demo.fake')")
    assert not any("no literal caller" in err.message for err in check_rules.scan_prompt_library(tmp_path))


def test_inline_prompts_in_both_languages(tmp_path):
    wall = "word " * 60
    (tmp_path / "app.py").write_text(
        f"PROMPT = ('{wall[:150]}' '{wall[150:]}')\n"
        f"hint = {{'role': 'system', 'content': '{wall}'}}\n"
        f"other = '{wall}'\n"
    )
    folder = tmp_path / "static/js"
    folder.mkdir(parents=True)
    (folder / "app.js").write_text(
        f"const SYSTEM_INSTRUCTION = [ 'start', catalog.join(' '), '{wall}' ].join(' ');\n"
        "const prompt = 'short';\n"
    )
    found = check_rules.scan_inline_prompts(tmp_path)
    assert sorted((f.file, f.line) for f in found) == [
        ("app.py", 1), ("app.py", 2), ("static/js/app.js", 1)
    ]


def test_new_ratchet_uses_base_source_before_first_baseline(tmp_path):
    import subprocess

    line = "SYSTEM_PROMPT = '" + "x" * (lint.BULLET_LIMIT + 1) + "'\n"
    source = tmp_path / "app.py"
    source.write_text(line)
    check_rules.write_baseline(tmp_path, {})
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "original"]):
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.org", *command],
            cwd=tmp_path, check=True,
        )
    args = ["--rule", "inline_prompt", "--base-ref", "HEAD"]
    check_rules.write_baseline(tmp_path, {"inline_prompt": {"app.py": 1}})
    assert check_rules.main(args, root=tmp_path) == 0
    source.write_text(line * 2)
    check_rules.write_baseline(tmp_path, {"inline_prompt": {"app.py": 2}})
    assert check_rules.main(args, root=tmp_path) == 1
