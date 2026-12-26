#!/usr/bin/env python3
"""Create the coordination labels, and fill the GitHub Project from them.

The policy is ``docs/theseus/rules/durable-work.md``. Labels on an issue hold
its state. The board shows that state and is never read back, so a change made
on the board to one of the fields below is replaced on the next run.

Usage::

    python scripts/coordination.py labels             # create or correct the labels
    python scripts/coordination.py board              # create or refresh the board
    python scripts/coordination.py board --dry-run    # say what would change

Both commands use the signed-in GitHub CLI (``gh``). ``board`` needs a sign-in
that may use Projects: ``gh auth refresh -s project``. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote

DEFAULT_REPO = "Lodactio/odysseus-theseus"
DEFAULT_TITLE = "Theseus Development"
# The status of a closed issue. It has no label: closing the issue is the record.
COMPLETE = "Complete"
# The options that GitHub gives the Status field of a new project.
GITHUB_STATUSES = frozenset({"Todo", "In Progress", "Done"})
# The largest page GitHub returns.
PAGE_SIZE = 100


@dataclass(frozen=True)
class Option:
    label: str  # the part after "<prefix>: "
    name: str  # as shown on the board
    description: str


@dataclass(frozen=True)
class Group:
    prefix: str
    field: str  # the board's field
    color: str  # label colour, hex
    board_color: str  # GitHub's name for the option colour
    options: tuple[Option, ...]

    def label_name(self, option: Option) -> str:
        return f"{self.prefix}: {option.label}"


GROUPS: tuple[Group, ...] = (
    # "Status" is the field that GitHub's board view uses for its columns.
    Group("stage", "Status", "1d76db", "BLUE", (
        Option("research", "Research", "Being investigated or planned"),
        Option("awaiting approval", "Awaiting approval", "Waits for the owner's decision"),
        Option("implementation", "Implementation", "Being built, or approved and free to pick up"),
        Option("audit", "Audit", "Built, being checked by someone who did not build it"),
        Option("ready to merge", "Ready to merge", "Checked, waits for the merge"),
    )),
    Group("approval", "Approval state", "8250df", "PURPLE", (
        Option("not needed", "Not needed", "Within what is already decided"),
        Option("proposed", "Proposed", "Published, not approved"),
        Option("approved", "Approved", "The owner approved it; the issue says where and what"),
    )),
    Group("artifact", "Artifact readiness", "2da44e", "GREEN", (
        Option("draft", "Draft", "Published but incomplete"),
        Option("ready", "Ready for handoff", "Another agent can continue from the issue alone"),
    )),
    Group("layer", "Architectural layer", "6e7781", "GRAY", (
        Option("presentation", "Presentation", "Frontend and what the user sees"),
        Option("orchestration", "Orchestration", "Sessions, context assembly, scheduling"),
        Option("harness", "Harness execution", "The agent loop, harness contract and adapters"),
        Option("domain", "Domain services", "Mail, calendar, documents, memory and similar"),
        Option("infrastructure", "Infrastructure", "Inference, storage, tools, permissions, workers"),
        Option("development", "Development", "Tests, CI, tooling and documentation"),
    )),
    Group("priority", "Priority", "d4a72c", "YELLOW", (
        Option("P0", "P0", "Active exploitation, irreversible loss or total outage"),
        Option("P1", "P1", "Credible severe security or data-integrity problem"),
        Option("P2", "P2", "Significant correctness, security or operational problem"),
        Option("P3", "P3", "Limited impact, maintainability or polish"),
    )),
)


class GitHubError(RuntimeError):
    pass


Runner = Callable[[list[str], "str | None"], str]


def run_gh(args: list[str], stdin: str | None = None) -> str:
    try:
        proc = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise GitHubError("The GitHub CLI (gh) is not installed: https://cli.github.com") from exc
    if proc.returncode != 0:
        raise GitHubError((proc.stderr or proc.stdout).strip())
    return proc.stdout


class GitHub:
    def __init__(self, repo: str, run: Runner = run_gh, dry_run: bool = False):
        self.repo = repo
        self.owner, self.name = repo.split("/", 1)
        self._run = run
        self.dry_run = dry_run
        self.changes = 0

    def changing(self, what: str) -> bool:
        """Print a change just before it is made, and say whether to make it."""
        self.changes += 1
        print(f"would {what}" if self.dry_run else what, flush=True)
        return not self.dry_run

    def rest(self, method: str, path: str, body: dict | None = None) -> Any:
        args = ["api", "-X", method, f"repos/{self.repo}/{path}"]
        if body is not None:
            args += ["--input", "-"]
        out = self._run(args, None if body is None else json.dumps(body))
        return json.loads(out) if out.strip() else None

    def rest_pages(self, path: str) -> list[dict]:
        rows: list[dict] = []
        page = 1
        while True:
            join = "&" if "?" in path else "?"
            batch = self.rest("GET", f"{path}{join}per_page={PAGE_SIZE}&page={page}")
            rows += batch
            if len(batch) < PAGE_SIZE:
                return rows
            page += 1

    def graphql(self, query: str, **variables: Any) -> dict:
        payload = json.dumps({"query": query, "variables": variables})
        return json.loads(self._run(["api", "graphql", "--input", "-"], payload))["data"]


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------


def sync_labels(gh: GitHub) -> None:
    """Create missing labels and correct changed ones. Other labels stay as they are."""
    existing = {row["name"].casefold(): row for row in gh.rest_pages("labels")}
    for group in GROUPS:
        for option in group.options:
            name = group.label_name(option)
            wanted = {"color": group.color, "description": option.description}
            row = existing.get(name.casefold())
            if row is None:
                if gh.changing(f"create label {name}"):
                    gh.rest("POST", "labels", {"name": name, **wanted})
            elif any((row.get(key) or "") != value for key, value in wanted.items()):
                if gh.changing(f"correct label {name}"):
                    gh.rest("PATCH", f"labels/{quote(row['name'], safe='')}", wanted)


def values_from_labels(labels: list[str], closed: bool) -> tuple[dict[str, str | None], list[str]]:
    """Board field -> option name, and the conflicts.

    ``None`` means that the issue has no such label. A field with conflicting
    labels is left out, so that the board keeps what it shows.
    """
    present = {label.casefold() for label in labels}
    values: dict[str, str | None] = {}
    conflicts: list[str] = []
    for group in GROUPS:
        found = [o for o in group.options if group.label_name(o).casefold() in present]
        if group.prefix == "stage" and closed:
            values[group.field] = COMPLETE
        elif len(found) > 1:
            names = ", ".join(group.label_name(o) for o in found)
            conflicts.append(f"more than one {group.prefix} label ({names})")
        else:
            values[group.field] = found[0].name if found else None
    return values, conflicts


# ---------------------------------------------------------------------------
# Board
# ---------------------------------------------------------------------------

FIND_PROJECT = """
query($owner: String!, $name: String!, $first: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    id
    nameWithOwner
    owner {
      id
      ... on ProjectV2Owner {
        projectsV2(first: $first, after: $after) {
          nodes { id title url closed }
          pageInfo { hasNextPage endCursor }
        }
      }
    }
  }
}
"""

CREATE_PROJECT = """
mutation($owner: ID!, $repository: ID!, $title: String!) {
  createProjectV2(input: {ownerId: $owner, repositoryId: $repository, title: $title}) {
    projectV2 { id url }
  }
}
"""

READ_FIELDS = """
query($project: ID!, $first: Int!) {
  node(id: $project) {
    ... on ProjectV2 {
      fields(first: $first) {
        nodes {
          ... on ProjectV2FieldCommon { id name }
          ... on ProjectV2SingleSelectField { options { id name color description } }
        }
      }
    }
  }
}
"""

CREATE_FIELD = """
mutation($project: ID!, $name: String!, $options: [ProjectV2SingleSelectFieldOptionInput!]!) {
  createProjectV2Field(input: {
    projectId: $project, dataType: SINGLE_SELECT, name: $name, singleSelectOptions: $options
  }) {
    projectV2Field { ... on ProjectV2SingleSelectField { id name options { id name } } }
  }
}
"""

UPDATE_FIELD = """
mutation($field: ID!, $options: [ProjectV2SingleSelectFieldOptionInput!]!) {
  updateProjectV2Field(input: {fieldId: $field, singleSelectOptions: $options}) {
    projectV2Field { ... on ProjectV2SingleSelectField { id name options { id name } } }
  }
}
"""

READ_ITEMS = """
query($project: ID!, $first: Int!, $after: String) {
  node(id: $project) {
    ... on ProjectV2 {
      items(first: $first, after: $after, archivedStates: [ARCHIVED, NOT_ARCHIVED]) {
        nodes {
          id
          isArchived
          content { ... on Issue { number repository { nameWithOwner } } }
          fieldValues(first: $first) {
            nodes {
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field { ... on ProjectV2FieldCommon { name } }
              }
            }
          }
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""

ADD_ITEM = """
mutation($project: ID!, $content: ID!) {
  addProjectV2ItemById(input: {projectId: $project, contentId: $content}) { item { id } }
}
"""

SET_VALUE = """
mutation($project: ID!, $item: ID!, $field: ID!, $option: String!) {
  updateProjectV2ItemFieldValue(input: {
    projectId: $project, itemId: $item, fieldId: $field, value: {singleSelectOptionId: $option}
  }) { projectV2Item { id } }
}
"""

CLEAR_VALUE = """
mutation($project: ID!, $item: ID!, $field: ID!) {
  clearProjectV2ItemFieldValue(input: {projectId: $project, itemId: $item, fieldId: $field}) {
    projectV2Item { id }
  }
}
"""


def _find_project(gh: GitHub, title: str) -> tuple[dict | None, dict]:
    after = None
    matches: list[dict] = []
    while True:
        repository = gh.graphql(
            FIND_PROJECT, owner=gh.owner, name=gh.name, first=PAGE_SIZE, after=after
        )["repository"]
        projects = repository["owner"]["projectsV2"]
        matches += [p for p in projects["nodes"] if p["title"] == title and not p["closed"]]
        if not projects["pageInfo"]["hasNextPage"]:
            break
        after = projects["pageInfo"]["endCursor"]
    if len(matches) > 1:
        raise GitHubError(f"There are {len(matches)} open projects named {title!r}. Rename or close one.")
    return (matches[0] if matches else None), repository


def _wanted_options(group: Group) -> list[dict]:
    options = [
        {"name": o.name, "color": group.board_color, "description": o.description}
        for o in group.options
    ]
    if group.prefix == "stage":
        options.append({"name": COMPLETE, "color": "GREEN", "description": "The issue is closed"})
    return options


def _ensure_fields(gh: GitHub, project_id: str, statuses_in_use: set[str]) -> dict[str, dict]:
    nodes = gh.graphql(READ_FIELDS, project=project_id, first=PAGE_SIZE)["node"]["fields"]["nodes"]
    existing = {node["name"]: node for node in nodes if node}
    fields: dict[str, dict] = {}
    for group in GROUPS:
        wanted = _wanted_options(group)
        field = existing.get(group.field)
        if field is None:
            if not gh.changing(f"create field {group.field}"):
                continue
            field = gh.graphql(CREATE_FIELD, project=project_id, name=group.field, options=wanted)[
                "createProjectV2Field"]["projectV2Field"]
        elif "options" not in field:
            raise GitHubError(f"The board's field {group.field!r} is not a single-select field.")
        else:
            current = {option["name"]: option for option in field["options"]}
            if any(option["name"] not in current for option in wanted):
                if not gh.changing(f"add options to field {group.field}"):
                    continue
                # An option sent without its id is replaced, and every item loses that value.
                options = [
                    {**option, "id": current[option["name"]]["id"]} if option["name"] in current else option
                    for option in wanted
                ]
                replaced = {option["name"] for option in wanted}
                if group.prefix == "stage":
                    replaced |= GITHUB_STATUSES - statuses_in_use
                options += [o for name, o in current.items() if name not in replaced]
                field = gh.graphql(UPDATE_FIELD, field=field["id"], options=options)[
                    "updateProjectV2Field"]["projectV2Field"]
        fields[group.field] = {
            "id": field["id"],
            "options": {option["name"]: option["id"] for option in field["options"]},
        }
    return fields


def _read_items(gh: GitHub, project_id: str, repo: str) -> tuple[dict[int, dict], set[str]]:
    """The cards of this repository's issues, and every status that any card has."""
    items: dict[int, dict] = {}
    statuses: set[str] = set()
    after = None
    while True:
        page = gh.graphql(READ_ITEMS, project=project_id, first=PAGE_SIZE, after=after)["node"]["items"]
        for node in page["nodes"]:
            values = {v["field"]["name"]: v["name"] for v in node["fieldValues"]["nodes"] if v}
            statuses |= {values["Status"]} if "Status" in values else set()
            content = node.get("content") or {}
            if content.get("repository", {}).get("nameWithOwner") != repo:
                continue
            items[content["number"]] = {
                "id": node["id"], "values": values, "archived": node["isArchived"],
            }
        if not page["pageInfo"]["hasNextPage"]:
            return items, statuses
        after = page["pageInfo"]["endCursor"]


def sync_board(gh: GitHub, title: str) -> tuple[list[str], str | None]:
    """Returns what the board does not show and a person has to settle, and the board's address."""
    conflicts: list[str] = []
    project, repository = _find_project(gh, title)
    if project is None and gh.changing(f"create project {title}"):
        project = gh.graphql(
            CREATE_PROJECT, owner=repository["owner"]["id"], repository=repository["id"], title=title
        )["createProjectV2"]["projectV2"]
    items: dict[int, dict] = {}
    fields: dict[str, dict] = {}
    if project:
        # GitHub answers with the current name, also when --repo has an earlier one.
        items, statuses = _read_items(gh, project["id"], repository["nameWithOwner"])
        fields = _ensure_fields(gh, project["id"], statuses)

    for issue in gh.rest_pages("issues?state=all"):
        if "pull_request" in issue:
            continue
        number, closed = issue["number"], issue["state"] == "closed"
        item = items.get(number)
        if item is None and closed:
            continue  # finished before it reached the board
        if item and item["archived"]:  # GitHub refuses changes to an archived card
            if not closed:
                conflicts.append(f"#{number} is open but its card is archived")
            continue
        wanted, found = values_from_labels([label["name"] for label in issue["labels"]], closed)
        conflicts += [f"#{number} has {conflict}" for conflict in found]
        if item is None:
            if not gh.changing(f"add #{number}"):
                continue
            added = gh.graphql(ADD_ITEM, project=project["id"], content=issue["node_id"])
            item = {"id": added["addProjectV2ItemById"]["item"]["id"], "values": {}}
        for name, value in wanted.items():
            if item["values"].get(name) == value:
                continue
            if not gh.changing(f"set #{number} {name}: {value or 'none'}"):
                continue
            target = {"project": project["id"], "item": item["id"], "field": fields[name]["id"]}
            if value is None:
                gh.graphql(CLEAR_VALUE, **target)
            else:
                gh.graphql(SET_VALUE, **target, option=fields[name]["options"][value])
    return conflicts, (project or {}).get("url")


def main(argv: list[str] | None = None, run: Runner = run_gh) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("command", choices=("labels", "board"))
    parser.add_argument("--repo", default=DEFAULT_REPO, help="owner/name (default: %(default)s)")
    parser.add_argument("--title", default=DEFAULT_TITLE, help="board title (default: %(default)s)")
    parser.add_argument("--dry-run", action="store_true", help="change nothing; print what would change")
    args = parser.parse_args(argv)
    if args.repo.count("/") != 1:
        parser.error("--repo must be owner/name")
    gh = GitHub(args.repo, run, args.dry_run)
    conflicts: list[str] = []
    url = None
    try:
        if args.command == "labels":
            sync_labels(gh)
        else:
            conflicts, url = sync_board(gh, args.title)
    except GitHubError as exc:
        print(f"GitHub refused or failed: {exc}", file=sys.stderr)
        if args.command == "board":
            print("If this is about scopes, run: gh auth refresh -s project", file=sys.stderr)
        return 1
    if not gh.changes:
        print("Nothing to change.")
    for conflict in conflicts:
        print(f"Not shown: {conflict}", file=sys.stderr)
    if url:
        print(url)
    return 1 if conflicts else 0


if __name__ == "__main__":
    raise SystemExit(main())
