"""The memory command line works on the same store as the app."""
import json

import pytest

from tests.helpers.cli_loader import load_script


@pytest.fixture
def cli(memory_store, capsys):
    module = load_script("odysseus-memory")

    def call(*args):
        namespace = module._build_parser().parse_args(list(args))
        namespace.func(namespace)
        return json.loads(capsys.readouterr().out)

    return call


def test_add_list_search_show_and_delete(cli, memory_store):
    added = cli("add", "Lives in Tokyo", "--category", "contact", "--owner", "alice")
    memory_store.memories.add("Likes tea", owner="bob")

    assert {row["owner"] for row in cli("list")} == {"alice", "bob"}
    assert [row["id"] for row in cli("list", "--owner", "alice")] == [added["id"]]
    assert [row["id"] for row in cli("search", "tokyo")] == [added["id"]]
    assert cli("show", added["id"])["source"] == "cli"
    assert cli("categories") == [{"category": "contact", "count": 1}, {"category": "fact", "count": 1}]
    assert cli("delete", added["id"])["ok"]
    assert [row["text"] for row in cli("list")] == ["Likes tea"]


@pytest.mark.parametrize("args", [
    ("add", "x"), ("add", "x", "--owner", "ghost"), ("add", " ", "--owner", "alice"),
    ("delete", "missing"), ("show", "missing"), ("assign", "nobody", "alice"),
])
def test_what_cannot_be_done_is_said(cli, memory_store, args):
    with pytest.raises(SystemExit) as stopped:
        cli(*args)
    assert stopped.value.code
    assert memory_store.memories.load_all() == []


def test_unassigned_memories_are_listed_and_given_to_an_account(cli, memory_store):
    for i, name in enumerate(["zed", "zed", None]):
        memory_store.leave_behind(f"m{i}", name)

    assert {row["name"]: row["count"] for row in cli("unassigned")} == {"zed": 2, "": 1}
    assert cli("assign", "zed", "alice")["assigned"] == 2
    assert {row["id"] for row in memory_store.memories.load("alice")} == {"m0", "m1"}
    assert cli("assign", "", "bob")["assigned"] == 1
    assert cli("unassigned") == []
