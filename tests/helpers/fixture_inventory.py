"""Observation-only pytest plugin: how many collected items pull in each fixture.

Loaded only by name (``-p tests.helpers.fixture_inventory``), normally through
``scripts/test-capabilities inventory --collect``. It reads pytest's private
fixture information and changes no fixture, item or selection. The closure is
static: ``getfixturevalue`` and what a test body does are not visible in it.
The closures are counted per fixture and not written out per item.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest


def pytest_addoption(parser):
    parser.addoption("--fixture-inventory", metavar="PATH", help="write fixture counts to PATH")


@pytest.hookimpl(trylast=True)
def pytest_collection_finish(session):
    destination = session.config.getoption("fixture_inventory")
    if not destination:
        return
    items = Counter()
    files = {}
    definitions = {}
    nodeids = []
    per_file = Counter()
    for item in session.items:
        nodeids.append(item.nodeid)
        path = item.nodeid.split("::", 1)[0]
        per_file[path] += 1
        information = getattr(item, "_fixtureinfo", None)
        if information is None:
            continue
        for name in information.names_closure:
            candidates = information.name2fixturedefs.get(name)
            if candidates:
                definition = candidates[-1]
                key = f"{definition.baseid}::{name}"
                definitions[key] = {
                    "name": name,
                    "defined_under": definition.baseid,
                    "module": definition.func.__module__,
                    "scope": definition.scope,
                    # Private: fail loudly rather than guess if pytest moves it.
                    "autouse": definition._autouse,
                    "requests": list(definition.argnames),
                }
            else:
                key = f"::{name}"
                definitions[key] = {"name": name}
            items[key] += 1
            files.setdefault(key, set()).add(path)

    payload = {
        "items": len(nodeids),
        "files": len(per_file),
        "nodeid_sha256": hashlib.sha256("\n".join(sorted(nodeids)).encode()).hexdigest(),
        "items_by_file": dict(sorted(per_file.items())),
        "fixtures": {
            key: {**definitions[key], "items": items[key], "files": len(files[key])}
            for key in sorted(definitions)
        },
    }
    Path(destination).write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
