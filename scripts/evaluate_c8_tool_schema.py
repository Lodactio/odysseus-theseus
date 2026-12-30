#!/usr/bin/env python3
"""Compare native schema projections on synthetic tool-selection cases.

No tool is executed. The result measures model requests and argument shape,
not tool success, authorization, answer quality, or general capability.
"""

import argparse
import json
import subprocess
import sys
import time
import urllib.request

from jsonschema import Draft7Validator

from src.agent_loop import _apply_tool_surface_to_schemas
from src.generation_budget import estimate_tool_schema_tokens
from src.tool_schemas import FUNCTION_TOOL_SCHEMAS


CASES = (
    ("create", "Create an editor document named sample.py containing print('hi').",
     "create_document", {"title": "sample.py", "content": "print('hi')"}),
    ("skill", "View the skill named sample-skill.",
     "manage_skills", {"action": "view", "name": "sample-skill"}),
    ("search", "Search the web for the phrase amber classifier paper.",
     "web_search", {"query": "amber classifier paper"}),
)
TOOL_NAMES = {case[2] for case in CASES}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5001/v1/chat/completions")
    parser.add_argument("--model", default="koboldcpp/gemma-4-26B-A4B-APEX-I-Compact")
    parser.add_argument("--all-tools", action="store_true", help="Offer the entire built-in schema inventory")
    args = parser.parse_args()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], text=True).strip())
    schemas = [schema for schema in FUNCTION_TOOL_SCHEMAS
               if args.all_tools or schema["function"]["name"] in TOOL_NAMES]
    if not TOOL_NAMES.issubset({schema["function"]["name"] for schema in schemas}):
        raise RuntimeError("Synthetic fixture requires all three built-in schemas")
    print(json.dumps({"revision": revision, "dirty": dirty, "model": args.model,
                      "all_tools": args.all_tools,
                      "scope": "synthetic selection only; no tools executed"}), flush=True)
    harness_failed = False
    for surface in ("full", "compact"):
        offered = _apply_tool_surface_to_schemas(schemas, surface)
        print(json.dumps({"surface": surface, "schema_count": len(offered),
                          "schema_bytes": len(json.dumps(offered, ensure_ascii=False).encode()),
                          "estimated_schema_tokens": estimate_tool_schema_tokens(offered)}), flush=True)
        for label, question, expected_name, expected in CASES:
            body = json.dumps({"model": args.model, "messages": [{"role": "user", "content": question}],
                               "tools": offered, "tool_choice": "auto", "temperature": 0,
                               "seed": 42, "max_tokens": 512}).encode()
            request = urllib.request.Request(args.url, data=body, headers={"Content-Type": "application/json"})
            started = time.monotonic()
            try:
                with urllib.request.urlopen(request, timeout=120) as response:
                    result = json.load(response)
                choice = result["choices"][0]
                calls = choice.get("message", {}).get("tool_calls") or []
                function = calls[0].get("function", {}) if len(calls) == 1 else {}
                try:
                    parameters = json.loads(function.get("arguments") or "{}")
                except (TypeError, ValueError):
                    parameters = None
                expected_schema = next(s["function"]["parameters"] for s in schemas
                                       if s["function"]["name"] == expected_name)
                valid = isinstance(parameters, dict) and Draft7Validator(expected_schema).is_valid(parameters)
                observed = {key: parameters.get(key) for key in expected} if isinstance(parameters, dict) else {}
                print(json.dumps({"surface": surface, "case": label,
                                  "finish_reason": choice.get("finish_reason"), "call_count": len(calls),
                                  "selected_tool": function.get("name"),
                                  "expected_tool": function.get("name") == expected_name,
                                  "arguments_match": observed == expected,
                                  "arguments_schema_valid": valid, "usage": result.get("usage"),
                                  "seconds": round(time.monotonic() - started, 2)}), flush=True)
            except (OSError, ValueError, KeyError) as exc:
                harness_failed = True
                print(json.dumps({"surface": surface, "case": label, "error": type(exc).__name__,
                                  "seconds": round(time.monotonic() - started, 2)}), flush=True)
    if harness_failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
