"""Behaviour of scripts/coordination.py against a small in-memory GitHub."""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from scripts import coordination as co

REPO = "octo/repo"
POLICY = Path(__file__).resolve().parent.parent / "docs/theseus/rules/durable-work.md"


class FakeGitHub:
    """Answers the calls the script makes, in pages of ``page_size``."""

    def __init__(self, issues=(), labels=(), projects=()):
        self._next = 0
        self.repo = REPO
        self.fail_on = None
        self.issues = list(issues)
        self.labels = {row["name"]: row for row in labels}
        self.projects = list(projects)
        self.fields: dict[str, dict] = {
            "Title": {"id": "f-title", "name": "Title"},
            "Status": self._field("Status", [{"name": "Todo"}, {"name": "Done"}]),
        }
        self.items: dict[str, dict] = {}
        self.writes: list[str] = []

    def _id(self, prefix):
        self._next += 1
        return f"{prefix}{self._next}"

    def _field(self, name, options):
        rows = [
            {"color": "GRAY", "description": "", **o, "id": o.get("id") or self._id("o")} for o in options
        ]
        return {"id": f"f-{name}", "name": name, "options": rows}

    def run(self, args, stdin=None):
        assert args[0] == "api"
        if args[1] == "graphql":
            payload = json.loads(stdin)
            return json.dumps({"data": self._graphql(payload["query"], payload["variables"])})
        method, url = args[2], urlsplit(args[3])
        path = url.path.removeprefix(f"repos/{REPO}/")
        if method == "GET":
            query = parse_qs(url.query)
            size, page = int(query["per_page"][0]), int(query["page"][0])
            rows = list(self.labels.values())
            if path == "issues":
                state = query.get("state", ["open"])[0]
                rows = [i for i in self.issues if state in ("all", i["state"])]
            return json.dumps(rows[(page - 1) * size : page * size])
        self.writes.append(f"{method} {path}")
        body = json.loads(stdin)
        name = body["name"] if method == "POST" else unquote(path.removeprefix("labels/"))
        self.labels[name] = {**self.labels.get(name, {}), "name": name, **body}
        return "{}"

    def _graphql(self, query, v):
        page = {"hasNextPage": False, "endCursor": None}
        if query == co.FIND_PROJECT:
            at = int(v["after"] or 0)
            page = {"hasNextPage": at + 1 < len(self.projects), "endCursor": str(at + 1)}
            projects = {"nodes": self.projects[at : at + 1], "pageInfo": page}
            return {"repository": {"id": "R", "nameWithOwner": self.repo, "owner": {"id": "O", "projectsV2": projects}}}
        if query == co.READ_FIELDS:
            return {"node": {"fields": {"nodes": list(self.fields.values())}}}
        if query == co.READ_ITEMS:
            nodes = [
                {
                    "id": key,
                    "content": item["content"],
                    "isArchived": item.get("archived", False),
                    "fieldValues": {
                        "nodes": [{}]
                        + [{"name": val, "field": {"name": f}} for f, val in item["values"].items()]
                    },
                }
                for key, item in self.items.items()
                if "archivedStates: [ARCHIVED, NOT_ARCHIVED]" in query or not item.get("archived")
            ]
            start = int(v["after"] or 0)
            more = start + 2 < len(nodes)
            info = {"hasNextPage": more, "endCursor": str(start + 2)}
            return {"node": {"items": {"nodes": nodes[start : start + 2], "pageInfo": info}}}

        call = re.search(r"\n  (\w+)\(", query)[1]
        if call == self.fail_on:
            raise co.GitHubError("connection lost")
        self.writes.append(call)
        if query == co.CREATE_PROJECT:
            project = {"id": "P", "title": v["title"], "url": "https://example.test/p", "closed": False}
            self.projects.append(project)
            return {"createProjectV2": {"projectV2": project}}
        if query == co.CREATE_FIELD:
            self.fields[v["name"]] = field = self._field(v["name"], v["options"])
            return {"createProjectV2Field": {"projectV2Field": field}}
        if query == co.UPDATE_FIELD:
            name = v["field"].removeprefix("f-")
            kept = {o["id"] for o in v["options"] if "id" in o}
            lost = {o["name"] for o in self.fields[name]["options"] if o["id"] not in kept}
            for item in self.items.values():
                if item["values"].get(name) in lost:
                    del item["values"][name]
            self.fields[name] = field = self._field(name, v["options"])
            return {"updateProjectV2Field": {"projectV2Field": field}}
        if query == co.ADD_ITEM:
            key = self._id("i")
            number = next(i["number"] for i in self.issues if i["node_id"] == v["content"])
            content = {"number": number, "repository": {"nameWithOwner": self.repo}}
            self.items[key] = {"content": content, "values": {}}
            return {"addProjectV2ItemById": {"item": {"id": key}}}
        name = v["field"].removeprefix("f-")
        values = self.items[v["item"]]["values"]
        if query == co.SET_VALUE:
            values[name] = next(o["name"] for o in self.fields[name]["options"] if o["id"] == v["option"])
        else:
            assert query == co.CLEAR_VALUE
            values.pop(name, None)
        return {}

    def shown(self, number):
        return next(i["values"] for i in self.items.values() if i["content"].get("number") == number)


def _issue(number, *labels, state="open", **extra):
    return {
        "number": number, "node_id": f"I{number}", "state": state,
        "labels": [{"name": name} for name in labels], **extra,
    }


def _run(fake, *argv):
    return co.main([*argv, "--repo", REPO], fake.run)


def test_labels_are_created_corrected_and_then_left_alone():
    fake = FakeGitHub(labels=[
        {"name": "bug", "color": "d73a4a", "description": "Something"},
        {"name": "stage: awaiting approval", "color": "000000", "description": None},
    ])
    assert _run(fake, "labels") == 0
    assert "PATCH labels/stage%3A%20awaiting%20approval" in fake.writes
    assert len(fake.labels) == 1 + sum(len(g.options) for g in co.GROUPS)
    assert fake.labels["bug"]["color"] == "d73a4a"

    fake.writes.clear()
    assert _run(fake, "labels") == 0
    assert fake.writes == []


def test_board_is_created_and_filled_from_labels_and_a_second_run_changes_nothing(capsys):
    fake = FakeGitHub(issues=[
        _issue(1, "stage: audit", "layer: domain", "priority: P1", "approval: approved", "artifact: ready"),
        _issue(2),
        _issue(3, state="closed"),
        _issue(4, "stage: audit", pull_request={}),
    ])
    assert _run(fake, "board") == 0
    assert "https://example.test/p" in capsys.readouterr().out
    assert fake.shown(1) == {
        "Status": "Audit", "Approval state": "Approved", "Artifact readiness": "Ready for handoff",
        "Architectural layer": "Domain services", "Priority": "P1",
    }
    assert fake.shown(2) == {}
    assert len(fake.items) == 2  # neither the closed issue nor the pull request
    assert [o["name"] for o in fake.fields["Status"]["options"]] == [
        "Research", "Awaiting approval", "Implementation", "Audit", "Ready to merge", "Complete",
    ]

    fake.writes.clear()
    assert _run(fake, "board") == 0
    assert fake.writes == []


def test_labels_win_over_the_board_and_closing_completes():
    fake = FakeGitHub(issues=[_issue(1, "stage: audit"), _issue(2, "stage: research"), _issue(3, "stage: audit")])
    _run(fake, "board")
    for item in fake.items.values():
        item["values"]["Status"] = "Implementation"
    fake.issues[1] = _issue(2)
    fake.issues[2] = _issue(3, "stage: audit", state="closed")

    assert _run(fake, "board") == 0
    assert fake.shown(1)["Status"] == "Audit"
    assert "Status" not in fake.shown(2)
    assert fake.shown(3)["Status"] == "Complete"


def test_conflicting_labels_are_reported_and_only_that_field_is_left_alone(capsys):
    fake = FakeGitHub(issues=[_issue(1, "stage: audit"), _issue(3, "stage: audit", "priority: P1")])
    _run(fake, "board")
    fake.issues[0] = _issue(1, "stage: audit", "stage: research", "priority: P2")
    fake.issues[1] = _issue(3, "stage: audit", "stage: research", "priority: P1", "priority: P2", state="closed")
    fake.issues.append(_issue(2, "stage: audit", "stage: research", "layer: domain"))

    assert _run(fake, "board") == 1
    err = capsys.readouterr().err
    assert "#1 has more than one stage label" in err and "#2 has more than one stage label" in err
    assert "#3 has more than one priority label" in err and "#3 has more than one stage" not in err
    assert fake.shown(1) == {"Status": "Audit", "Priority": "P2"}
    assert fake.shown(2) == {"Architectural layer": "Domain services"}
    assert fake.shown(3) == {"Status": "Complete", "Priority": "P1"}


def test_an_interrupted_first_run_is_completed_by_the_next(capsys):
    fake = FakeGitHub(issues=[_issue(1, "stage: audit")])
    fake.fail_on = "updateProjectV2Field"
    assert _run(fake, "board") == 1
    assert "create project" in capsys.readouterr().out
    fake.fail_on = None

    assert _run(fake, "board") == 0
    assert fake.shown(1)["Status"] == "Audit"
    assert not {o["name"] for o in fake.fields["Status"]["options"]} & {"Todo", "Done"}
    assert len(fake.projects) == 1


def test_a_renamed_repository_and_other_case_still_match_their_cards():
    fake = FakeGitHub(issues=[_issue(1, "stage: audit")])
    fake.repo = "Octo/New-Name"
    _run(fake, "board")
    fake.writes.clear()
    assert _run(fake, "board") == 0
    assert fake.writes == []


def test_archived_cards_and_closed_projects_are_left_alone(capsys):
    old = {"id": "old", "title": co.DEFAULT_TITLE, "url": "old", "closed": True}
    fake = FakeGitHub(issues=[_issue(1, "stage: audit")], projects=[old])
    _run(fake, "board")
    assert len(fake.projects) == 2
    next(iter(fake.items.values()))["archived"] = True
    fake.issues[0] = _issue(1, "stage: research")
    fake.writes.clear()
    assert _run(fake, "board") == 1
    assert "#1 is open but its card is archived" in capsys.readouterr().err
    fake.issues[0] = _issue(1, state="closed")
    assert _run(fake, "board") == 0
    assert fake.writes == []


def test_more_issues_than_fit_on_one_page():
    fake = FakeGitHub(issues=[_issue(n, "stage: audit") for n in range(1, co.PAGE_SIZE + 3)])
    assert _run(fake, "board") == 0
    assert len(fake.items) == co.PAGE_SIZE + 2


def test_a_field_of_another_kind_stops_the_run(capsys):
    fake = FakeGitHub(issues=[_issue(1, "priority: P1")])
    fake.fields["Priority"] = {"id": "f-Priority", "name": "Priority"}
    assert _run(fake, "board") == 1
    assert "not a single-select field" in capsys.readouterr().err


def test_dry_run_against_a_drifted_board_writes_nothing(capsys):
    fake = FakeGitHub(issues=[_issue(1, "stage: audit", "priority: P1")])
    _run(fake, "labels")
    _run(fake, "board")
    del fake.fields["Architectural layer"]
    fake.fields["Priority"]["options"].pop()
    fake.labels["stage: audit"]["color"] = "000000"
    fake.issues[0] = _issue(1, "stage: research")
    fake.issues.append(_issue(2))
    fake.writes.clear()
    capsys.readouterr()

    assert _run(fake, "board", "--dry-run") == 0
    assert _run(fake, "labels", "--dry-run") == 0
    assert fake.writes == []
    assert capsys.readouterr().out.splitlines() == [
        "would create field Architectural layer", "would add options to field Priority",
        "would set #1 Status: Research", "would set #1 Priority: none", "would add #2",
        "https://example.test/p", "would correct label stage: audit",
    ]


def test_a_missing_option_is_added_without_losing_values_or_own_options():
    fake = FakeGitHub(issues=[_issue(1, "priority: P1")])
    _run(fake, "board")
    options = fake.fields["Priority"]["options"]
    fake.fields["Priority"]["options"] = [o for o in options if o["name"] != "P3"] + [
        {"id": "mine", "name": "Someday", "color": "PINK", "description": ""}
    ]
    fake.writes.clear()

    assert _run(fake, "board") == 0
    assert fake.writes == ["updateProjectV2Field"]
    assert fake.shown(1)["Priority"] == "P1"
    assert [o["name"] for o in fake.fields["Priority"]["options"]] == ["P0", "P1", "P2", "P3", "Someday"]


def test_cards_from_elsewhere_are_not_touched():
    fake = FakeGitHub(issues=[_issue(1, "stage: audit")])
    fake.projects.append({"id": "P", "title": co.DEFAULT_TITLE, "url": "u", "closed": False})
    fake.items["other"] = {
        "content": {"number": 1, "repository": {"nameWithOwner": "octo/other"}}, "values": {"Status": "Done"},
    }
    fake.items["draft"] = {"content": {}, "values": {"Status": "Done"}}
    assert _run(fake, "board") == 0
    assert fake.items["other"]["values"] == {"Status": "Done"}
    assert len(fake.items) == 3


@pytest.mark.parametrize("command", ["labels", "board"])
def test_dry_run_writes_nothing(command, capsys):
    fake = FakeGitHub(issues=[_issue(1, "stage: audit")])
    assert _run(fake, command, "--dry-run") == 0
    assert fake.writes == []
    assert "would create" in capsys.readouterr().out


def test_two_boards_with_the_same_name_stop_the_run(capsys):
    project = {"id": "P", "title": co.DEFAULT_TITLE, "url": "u", "closed": False}
    fake = FakeGitHub(projects=[project, {**project, "id": "Q"}])
    assert _run(fake, "board") == 1
    assert fake.writes == []


def test_a_refusal_is_reported_with_the_way_out(capsys):
    def refuse(args, stdin=None):
        raise co.GitHubError("missing required scopes")

    assert co.main(["board"], refuse) == 1
    err = capsys.readouterr().err
    assert "missing required scopes" in err and "gh auth refresh -s project" in err


def test_the_policy_names_exactly_the_labels_the_script_defines():
    documented = set(re.findall(r"`((?:%s): [^`]+)`" % "|".join(g.prefix for g in co.GROUPS),
                                POLICY.read_text(encoding="utf-8")))
    assert documented == {g.label_name(o) for g in co.GROUPS for o in g.options}
