"""Shared information types (docs/theseus/decisions/0006-information-contract.md)."""
import json
import subprocess
import sys

import pytest

from src.information.access import ItemFacts, Origin, may_see
from src.information.ref import ItemCheck, ItemRef, ItemState, content_version


@pytest.mark.parametrize("ref", [
    ItemRef("memory", "8f14e45f", content_version("Sister lives in Bergen")),
    ItemRef("message", "c9f0f895", content_version("hello")),
    ItemRef("note", "45c48cce", content_version({"title": "Trip", "content": "Pack"})),
    ItemRef("document", "d3d94468", content_version("# Draft")),
    ItemRef("library_file", "6512bd43", content_version("Rent"), "passage:3"),
    ItemRef("mail", "account-1/<a+b@example.com>", content_version(b"raw")),
    ItemRef("repo_file", "theseus/src/app.py", content_version("x = 1"), "lines:10-20"),
    ItemRef("artifact", "a1", content_version(b"\x00\xff")),
    ItemRef("note", "45c48cce"),
    ItemRef("instructions", version=content_version("Be brief")),
])
def test_a_reference_survives_json(ref):
    assert ItemRef.from_dict(json.loads(json.dumps(ref.to_dict()))) == ref


@pytest.mark.parametrize("fields", [
    {"kind": ""}, {"kind": "Note"}, {"kind": "note\n"}, {"kind": None},
    {"kind": "note", "id": None}, {"kind": "note", "id": 7},
])
def test_malformed_references_are_refused(fields):
    with pytest.raises(ValueError):
        ItemRef(**fields)


def test_version_depends_on_content_and_not_on_field_order():
    assert content_version({"a": 1, "b": 2}) == content_version({"b": 2, "a": 1})
    assert content_version({"a": 1}) != content_version({"a": 2})
    assert content_version("x") == content_version(b"x")
    assert content_version("\ud800")


def test_checking_a_reference():
    pinned = ItemRef("note", "n1", "v1", "lines:1-2")
    assert ItemCheck.compare(pinned, "v1").state is ItemState.SAME
    assert ItemCheck.compare(pinned, "v1").current == pinned
    assert ItemCheck.compare(pinned, None).state is ItemState.GONE
    assert ItemCheck.compare(pinned, None).current is None

    changed = ItemCheck.compare(pinned, "v2")
    assert changed.state is ItemState.CHANGED
    # The passage has to be found again in the new version.
    assert changed.current == ItemRef("note", "n1", "v2")


def test_a_reference_without_a_version_reports_the_one_it_found():
    check = ItemCheck.compare(ItemRef("note", "n1"), "v2")
    assert check.state is ItemState.SAME
    assert check.current == ItemRef("note", "n1", "v2")


@pytest.mark.parametrize("state, version", [
    ("same", ""), ("changed", ""), ("gone", "v1"), ("unavailable", "v1"),
])
def test_only_a_found_item_has_a_version(state, version):
    with pytest.raises(ValueError):
        ItemCheck(ItemRef("note", "n1"), state, version)


@pytest.mark.parametrize("owner, user, shared, sign_in_on, expected", [
    ("ann", "ann", False, True, True),
    ("ann", "bob", False, True, False),
    ("ann", "bob", True, True, True),
    ("", "ann", False, True, False),
    ("", "ann", True, True, False),
    ("ann", "", False, True, False),
    ("", "", False, True, False),
    ("", "", False, False, True),
    ("ann", "", False, False, True),
])
def test_who_may_see_an_item(owner, user, shared, sign_in_on, expected):
    facts = ItemFacts(owner=owner)
    assert may_see(facts, user, sign_in_on=sign_in_on, shared_with_user=shared) is expected


def test_outside_content_is_always_untrusted():
    assert ItemFacts("ann", origin=Origin.OUTSIDE).untrusted
    assert ItemFacts("ann", origin="model", untrusted=True).untrusted
    assert not ItemFacts("ann", origin=Origin.PERSON).untrusted


def test_the_package_uses_only_the_standard_library():
    """The execution and context packages import it, so it must load nothing of theirs."""
    script = (
        "import sys; before = set(sys.modules)\n"
        "import src.information.ref, src.information.access\n"
        "print('\\n'.join({m.split('.')[0] for m in set(sys.modules) - before}))\n"
        "print('\\n'.join(m for m in sys.modules if m.startswith('src.')))"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True,
    ).stdout.split()
    outside = {m for m in loaded if m.split(".")[0] not in sys.stdlib_module_names}
    assert outside == {"src", "src.information", "src.information.ref", "src.information.access"}
