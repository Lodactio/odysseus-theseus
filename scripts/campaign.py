#!/usr/bin/env python3
"""Compare a campaign's record with GitHub before a merge.

The policy is ``docs/theseus/rules/campaigns.md``. The record is the TOML block
in the description of the campaign's parent issue.

Usage::

    python scripts/campaign.py show 251
    python scripts/campaign.py check 251 slice_merge --into dev-example --expect-head SHA
    python scripts/campaign.py check 251 upstream_sync --into dev-example --expect-head SHA
    python scripts/campaign.py check 251 promote

``check`` exits with 0 when it found no objection, 1 when it refuses, and 2 when
it could not decide. It only reads. It cannot tell whether the owner really made
the recorded decision, so open the source that the record cites. Uses the
signed-in GitHub CLI (``gh``). Standard library only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import quote

DEFAULT_REPO = "Lodactio/odysseus-theseus"
SCHEMA = 1
MARKER = "# theseus-campaign"
BRANCH_OPERATIONS = ("slice_merge", "upstream_sync")
PROMOTE = "promote"
# What each standard profile allows, as the policy defines it. A version that is
# on dev never changes: add a new number instead, because grants refer to it.
PROFILES: dict[str, tuple[str, ...]] = {
    "research@1": (),
    "implementation@1": (),
    "campaign@1": BRANCH_OPERATIONS,
    "delivery@1": (*BRANCH_OPERATIONS, PROMOTE),
}
MODES = ("not_granted", "manual", "conditional")
# Every promotion needs these, whatever the record lists.
REQUIRED_GATES = ("independent_validation", "combined_checks")
# A check run with one of these conclusions does not object to the commit.
PASSING_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})
# The app whose check runs are the jobs of workflows.
ACTIONS_APP = "github-actions"
# The largest page GitHub returns.
PAGE_SIZE = 100

APPROVED_LABEL = "approval: approved"
PROMOTION_READY_LABEL = "stage: ready to merge"

HEADING = re.compile(r" {0,3}(#{1,6})[ \t]+(.*?)[ \t#]*")
CRITERIA_HEADING = "acceptance criteria"
# "- [x] text". Anything but an x in the box counts as open.
CRITERION = re.compile(r"\s*(?:[-*+]|\d+[.)])\s+\[(.?)\]\s+(\S.*)")
# A top-level item, or a nested one that starts with something like a checkbox. "[text](link)" is not one.
LIST_ITEM = re.compile(r" ?(?:[-*+]|\d+[.)])\s+\S.*|\s*(?:[-*+]|\d+[.)])\s+\[[^\]]*\](?![(\[]).*")
# Looks for more than GitHub shows as a checkbox, on purpose.
OPEN_BOX = re.compile(r"\[\s+\]|(?:[-*+]|\d+[.)])\s+\[[^\w\]]?\]")
# A backtick fence with a backtick after it is inline code.
FENCE = re.compile(r" {0,3}(`{3,}(?!.*`)|~{3,})[ \t]*(.*?)[ \t]*")
SHA = re.compile(r"[0-9a-f]{40}")
LINK = re.compile(r"https://[\w.-]+/\S+")

# Table -> key -> (type, required). An unknown key is an error, because a
# misspelt "revoked" must not be ignored.
FIELDS: dict[str, dict[str, tuple[type, bool]]] = {
    "": {
        "schema": (int, True),
        "campaign": (int, True),
        "branch": (str, True),
        "upstream": (str, True),
        "base": (str, True),
        "coordinator": (str, True),
        "grant": (dict, False),
        "promotion": (dict, True),
        "evidence": (dict, False),
    },
    "grant": {
        "owner": (str, True),
        "date": (dt.date, True),
        "source": (str, True),
        "decision": (str, True),
        "approves": (str, True),
        "profile": (str, False),
        "operations": (list, False),
        "expires": (dt.date, False),
        "revoked": (str, False),
    },
    "promotion": {
        "destination": (str, True),
        "mode": (str, True),
        "gates": (list, True),
        "approval": (dict, False),
    },
    "promotion.approval": {
        "date": (dt.date, True),
        "source": (str, True),
        "decision": (str, True),
        "head": (str, False),
    },
    "evidence": {
        "head": (str, True),
        "gates": (dict, True),
    },
}
SHA_FIELDS = frozenset({"base", "evidence.head", "promotion.approval.head"})


class GitHubError(RuntimeError):
    pass


class RecordError(ValueError):
    pass


def run_gh(args: list[str]) -> str:
    try:
        proc = subprocess.run(["gh", *args], capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise GitHubError("The GitHub CLI (gh) is not installed: https://cli.github.com") from exc
    if proc.returncode != 0:
        raise GitHubError((proc.stderr or proc.stdout).strip())
    return proc.stdout


class GitHub:
    def __init__(self, repo: str, run: Callable[[list[str]], str] = run_gh):
        self.repo = repo
        self.owner = repo.split("/", 1)[0]
        self._run = run

    def get(self, path: str) -> Any:
        return json.loads(self._run(["api", "-X", "GET", f"repos/{self.repo}/{path}".rstrip("/")]))

    def issue(self, number: int) -> dict:
        return self.get(f"issues/{number}")

    def default_branch(self) -> str:
        return self.get("")["default_branch"]

    def head(self, branch: str) -> str:
        return self.get(f"branches/{quote(branch, safe='')}")["commit"]["sha"]

    def missing_commits(self, wanted: str, head: str) -> int:
        """How many commits of ``wanted`` are not in ``head``."""
        return self.get(f"compare/{wanted}...{head}")["behind_by"]

    def _all(self, path: str, key: str) -> list[dict]:
        rows: list[dict] = []
        page = 1
        while True:
            join = "&" if "?" in path else "?"
            answer = self.get(f"{path}{join}per_page={PAGE_SIZE}&page={page}")
            rows += answer[key]
            if len(rows) >= answer["total_count"]:
                return rows
            if not answer[key]:
                raise GitHubError(f"GitHub returned fewer {key} than it counted")
            page += 1

    def checks(self, sha: str) -> list[dict]:
        """The latest run of every workflow on a commit, and of every check by another app.

        Workflow runs are read instead of their jobs, because GitHub adds a job
        only when the jobs before it have finished. An edited description or a
        repeated run adds another run of the same workflow.
        """
        latest: dict[tuple, dict] = {}
        for run in self._all(f"actions/runs?head_sha={sha}", "workflow_runs"):
            _keep_latest(latest, (run["workflow_id"], run["event"]), run)
        for run in self._all(f"commits/{sha}/check-runs", "check_runs"):
            if run["app"]["slug"] != ACTIONS_APP:
                _keep_latest(latest, (run["app"]["slug"], run["name"]), run)
        return list(latest.values())


def _keep_latest(latest: dict[tuple, dict], key: tuple, run: dict) -> None:
    if key not in latest or latest[key]["id"] < run["id"]:
        latest[key] = run


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------


def _check_table(name: str, table: dict) -> list[str]:
    errors = []
    known = FIELDS[name]
    for key in table.keys() - known.keys():
        errors.append(f"unknown key {_path(name, key)!r}")
    for key, (kind, required) in known.items():
        path = _path(name, key)
        if key not in table:
            if required:
                errors.append(f"{path} is missing")
            continue
        value = table[key]
        # bool is an int and datetime is a date, and neither is meant here.
        if not isinstance(value, kind) or isinstance(value, (bool, dt.datetime)):
            errors.append(f"{path} must be of type {kind.__name__}")
        elif kind is str and not value.strip():
            errors.append(f"{path} is empty")
        elif kind is list and not all(isinstance(entry, str) and entry.strip() for entry in value):
            errors.append(f"{path} must list texts")
        elif path in SHA_FIELDS and not SHA.fullmatch(value):
            errors.append(f"{path} must be a full commit id")
        elif path in FIELDS:
            errors += _check_table(path, value)
    return errors


def _path(table: str, key: str) -> str:
    return f"{table}.{key}" if table else key


def _read_page(body: str) -> tuple[list[str], list[str]]:
    """What a reader of the page sees: the lines outside code, and the text of every ```toml block."""
    page: list[str] = []
    blocks: list[str] = []
    lines: list[str] = []
    fence = ""  # the open code block's fence
    wanted = comment = False
    for line in body.replace("\r\n", "\n").split("\n"):
        mark = FENCE.fullmatch(line)
        if comment:
            comment = line.rfind("<!--") >= line.rfind("-->")
            if "-->" in line:
                page.append(line.rpartition("-->")[2])
        elif fence:
            if mark and not mark[2] and mark[1].startswith(fence):
                if wanted:
                    blocks.append("\n".join(lines))
                fence = ""
            else:
                lines.append(line)
        elif mark:
            fence, wanted, lines = mark[1], mark[2] == "toml", []
        else:
            page.append(line)
            comment = line.rfind("<!--") > line.rfind("-->")
    return page, blocks


def read_criteria(body: str) -> list[tuple[bool, str]]:
    """Every criterion under the heading "Acceptance criteria", and whether it is ticked.

    An item without a readable checkbox is not ticked, except a plain nested
    one, which explains the criterion above it.
    """
    criteria: list[tuple[bool, str]] = []
    level = 0  # of the heading whose section is being read
    for line in _read_page(body or "")[0]:
        heading = HEADING.fullmatch(line)
        if heading:
            if heading[2].casefold() == CRITERIA_HEADING:
                level = len(heading[1])
            elif len(heading[1]) <= level:
                level = 0
        elif level and (item := CRITERION.fullmatch(line)):
            criteria.append((item[1] in ("x", "X"), item[2]))
        elif level and LIST_ITEM.fullmatch(line):
            criteria.append((False, line))
    return criteria


def open_boxes(body: str) -> list[str]:
    """Every line with an open checkbox, anywhere in the text.

    Also in code, comments and other sections. Telling those apart needs a full
    Markdown parser, and a mistake would hide an unmet criterion.
    """
    return [line.strip() for line in (body or "").splitlines() if OPEN_BOX.search(line)]


def granted_operations(record: dict) -> tuple[str, ...]:
    grant = record.get("grant", {})
    return PROFILES[grant["profile"]] if "profile" in grant else tuple(grant.get("operations", ()))


def parse_record(body: str, number: int) -> dict:
    """The record in an issue description, or ``RecordError`` with every problem."""
    body = body or ""
    blocks = [text for text in _read_page(body)[1] if text.split("\n", 1)[0].strip() == MARKER]
    if body.count(MARKER) != 1:
        raise RecordError(f"the description must contain exactly one campaign record, not {body.count(MARKER)}")
    if len(blocks) != 1:
        raise RecordError(f"{MARKER!r} must be the first line of a visible, closed ```toml block")
    try:
        record = tomllib.loads(blocks[0])
    except (ValueError, RecursionError) as exc:  # also numbers and nesting that Python refuses
        raise RecordError(f"the record is not valid TOML: {exc}") from exc
    errors = _check_table("", record)
    if errors:
        raise RecordError("; ".join(errors))
    if record["schema"] != SCHEMA:
        errors.append(f"schema {record['schema']} is not supported")
    if record["campaign"] != number:
        errors.append(f"the record is for #{record['campaign']}, not #{number}")
    if record["branch"] in (record["upstream"], record["promotion"]["destination"]):
        errors.append("the campaign's branch is also its upstream or its destination")
    if record["promotion"]["mode"] not in MODES:
        errors.append(f"promotion.mode must be one of {', '.join(MODES)}")
    grant = record.get("grant", {})
    if grant and ("profile" in grant) == ("operations" in grant):
        errors.append("the grant must have either a profile or operations")
    if "profile" in grant and grant["profile"] not in PROFILES:
        errors.append(f"unknown profile {grant['profile']!r}, known are {', '.join(PROFILES)}")
    for operation in grant.get("operations", []):
        if operation not in BRANCH_OPERATIONS:
            errors.append(f"unknown operation {operation!r}")
    if errors:
        raise RecordError("; ".join(errors))
    return record


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------


@dataclass
class Verdict:
    objections: list[str] = field(default_factory=list)
    criteria: int = 0  # how many were found, for a person to compare with the page
    head: str | None = None
    target: str | None = None

    def need(self, condition: bool, objection: str) -> bool:
        if not condition:
            self.objections.append(objection)
        return condition


def _need_label(verdict: Verdict, issue: dict, wanted: str) -> None:
    """The issue must have this label and no other of its group."""
    group = wanted.split(": ", 1)[0]
    found = sorted(label["name"] for label in issue["labels"] if label["name"].startswith(f"{group}: "))
    verdict.need(found == [wanted], f"the {group} label must be {wanted!r}, found {', '.join(found) or 'none'}")


def _check_grant(verdict: Verdict, issue: dict, record: dict, gh: GitHub, today: dt.date) -> None:
    owner = gh.owner
    verdict.need("pull_request" not in issue, "the number belongs to a pull request, not to a parent issue")
    verdict.need(issue["state"] == "open", "the parent issue is closed")
    # GitHub follows a transferred issue to its new repository.
    place = issue["repository_url"].split("/repos/", 1)[-1]
    verdict.need(
        issue["number"] == record["campaign"] and place.casefold() == gh.repo.casefold(),
        f"GitHub answered with #{issue['number']} of {place!r}",
    )
    # The author of an issue can always edit its description.
    author = issue["user"]["login"]
    verdict.need(author.casefold() == owner.casefold(), f"the parent issue was opened by {author!r}, not by {owner!r}")
    _need_label(verdict, issue, APPROVED_LABEL)
    grant = record.get("grant")
    if not verdict.need(grant is not None, "the record has no grant"):
        return
    verdict.need(grant["owner"].casefold() == owner.casefold(), f"the grant is not from {owner!r}")
    verdict.need(grant["date"] <= today, "the grant is dated in the future")
    verdict.need("revoked" not in grant, "the grant is revoked")
    if "expires" in grant:
        verdict.need(today <= grant["expires"], f"the grant expired on {grant['expires']}")


def _check_branch(verdict: Verdict, gh: GitHub, record: dict) -> None:
    # The default branch can differ from what the record calls upstream.
    verdict.need(record["branch"] != gh.default_branch(), "the campaign's branch is the repository's default branch")
    verdict.head = gh.head(record["branch"])
    verdict.target = record["branch"]
    verdict.need(
        gh.missing_commits(record["base"], verdict.head) == 0,
        "the campaign's branch does not contain the recorded base",
    )


def check_branch_operation(
    gh: GitHub, number: int, operation: str, into: str, expected_head: str, today: dt.date
) -> Verdict:
    issue = gh.issue(number)
    record = parse_record(issue["body"], number)
    verdict = Verdict()
    _check_grant(verdict, issue, record, gh, today)
    if "grant" in record:
        verdict.need(operation in granted_operations(record), f"the grant does not include {operation}")
    if verdict.need(into == record["branch"], f"the campaign's branch is {record['branch']!r}, not {into!r}"):
        _check_branch(verdict, gh, record)
        verdict.need(
            verdict.head == expected_head,
            f"the branch is at {verdict.head}, not at {expected_head}: someone else changed it, or the id is not complete",
        )
    return verdict


def check_promotion(gh: GitHub, number: int, today: dt.date) -> Verdict:
    issue = gh.issue(number)
    record = parse_record(issue["body"], number)
    promotion = record["promotion"]
    verdict = Verdict()
    _check_grant(verdict, issue, record, gh, today)
    _check_branch(verdict, gh, record)
    verdict.target = promotion["destination"]
    head = verdict.head
    # Upstream is where the work came from, and need not be where it goes.
    for branch in sorted({record["upstream"], promotion["destination"]}):
        missing = gh.missing_commits(gh.head(branch), head)
        verdict.need(missing == 0, f"{missing} commits of {branch!r} are not in the campaign's branch")

    _need_label(verdict, issue, PROMOTION_READY_LABEL)
    criteria = read_criteria(issue["body"])
    verdict.criteria = len(criteria)
    verdict.need(verdict.criteria > 0, "the parent issue has no checklist under 'Acceptance criteria'")
    boxes = open_boxes(issue["body"])
    for line in boxes:
        verdict.need(False, f"open checkbox in the parent issue: {line}")
    for met, text in criteria:
        # Marked with something that is neither a tick nor an open box, such as "[n]", or with nothing.
        verdict.need(met or any(text in line for line in boxes), f"criterion not ticked: {text}")

    evidence = record.get("evidence")
    if verdict.need(evidence is not None, "the record has no evidence"):
        verdict.need(evidence["head"] == head, f"the evidence is for {evidence['head']}, the branch is at {head}")
        for gate in sorted({*REQUIRED_GATES, *promotion["gates"]}):
            link = evidence["gates"].get(gate)
            verdict.need(isinstance(link, str) and LINK.fullmatch(link) is not None, f"gate {gate!r} has no link to evidence")

    runs = gh.checks(head)
    verdict.need(bool(runs), "GitHub has run no checks on this commit")
    for run in runs:
        if run["status"] != "completed":
            verdict.need(False, f"check {run['name']!r} has not finished")
        else:
            verdict.need(run["conclusion"] in PASSING_CONCLUSIONS, f"check {run['name']!r}: {run['conclusion']}")

    approval = promotion.get("approval")
    if promotion["mode"] == "not_granted":
        verdict.need(False, "promotion is not granted")
    elif approval is None and promotion["mode"] == "conditional" and PROMOTE in granted_operations(record):
        # The owner approved it in advance, with the grant, and only for this branch.
        verdict.need(
            promotion["destination"] == gh.default_branch(),
            "the profile covers promotion into the repository's default branch only",
        )
    elif verdict.need(approval is not None, "the owner's approval of the promotion is not recorded"):
        verdict.need(approval["date"] <= today, "the approval of the promotion is dated in the future")
        if promotion["mode"] == "manual" or "head" in approval:
            verdict.need(approval.get("head") == head, "the owner's approval does not name this commit")
    return verdict


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def say(text: str, file: Any = None) -> None:
    """Print one line. Text from GitHub must not control the terminal."""
    line = "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in text)
    out = file or sys.stdout
    print(line.encode(out.encoding or "utf-8", "backslashreplace").decode(out.encoding or "utf-8"), file=out)


def show(gh: GitHub, number: int) -> None:
    issue = gh.issue(number)
    record = parse_record(issue["body"], number)
    head = gh.head(record["branch"])
    behind = gh.missing_commits(gh.head(record["upstream"]), head)
    grant = record.get("grant")
    say(f"Campaign #{number} on {record['branch']!r} at {head}")
    say(f"Coordinator: {record['coordinator']!r}")
    say(f"Commits of {record['upstream']!r} that it lacks: {behind}")
    if grant is None:
        say("Grant: none")
    else:
        state = "REVOKED" if "revoked" in grant else "recorded"
        profile = f"{grant['profile']}: " if "profile" in grant else ""
        say(f"Grant: {state}, {grant['date']}, {profile}{', '.join(granted_operations(record)) or 'no merge'}")
        say(f"  Decision: {grant['decision']!r}")
        say(f"  Source: {grant['source']!r}")
    promotion = record["promotion"]
    say(f"Promotion into {promotion['destination']!r}: {promotion['mode']}")
    stages = [label["name"] for label in issue["labels"] if label["name"].startswith("stage: ")]
    say(f"Phase: {', '.join(stages) or 'no stage label'}")
    criteria = read_criteria(issue["body"])
    say(f"Acceptance criteria ticked: {sum(met for met, _ in criteria)} of {len(criteria)}")
    validated = record.get("evidence", {}).get("head")
    say(f"Validated commit: {validated or 'none'}" + ("" if validated in (None, head) else " (stale)"))


def main(argv: list[str] | None = None, run: Callable[[list[str]], str] = run_gh) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--repo", default=DEFAULT_REPO, help="owner/name (default: %(default)s)")
    commands = parser.add_subparsers(dest="command", required=True)
    shown = commands.add_parser("show", help="print the record and the state of the branch")
    shown.add_argument("issue", type=int)
    checked = commands.add_parser("check", help="look for objections to an operation")
    checked.add_argument("issue", type=int)
    checked.add_argument("operation", choices=(*BRANCH_OPERATIONS, PROMOTE))
    checked.add_argument("--into", metavar="BRANCH", help="the branch you will merge into")
    checked.add_argument("--expect-head", metavar="SHA", help="the commit of that branch you tested with")
    args = parser.parse_args(argv)
    if args.repo.count("/") != 1:
        parser.error("--repo must be owner/name")
    if args.command == "check":
        both = args.into is not None and args.expect_head is not None
        neither = args.into is None and args.expect_head is None
        if args.operation == PROMOTE and not neither:
            parser.error("promote takes the branch from the record, without --into and --expect-head")
        if args.operation != PROMOTE and not both:
            parser.error(f"{args.operation} needs --into and --expect-head")
    gh = GitHub(args.repo, run)
    try:
        if args.command == "show":
            show(gh, args.issue)
            return 0
        today = dt.datetime.now(dt.timezone.utc).date()
        if args.operation == PROMOTE:
            verdict = check_promotion(gh, args.issue, today)
        else:
            verdict = check_branch_operation(gh, args.issue, args.operation, args.into, args.expect_head, today)
    except RecordError as exc:
        say(f"Refused: {exc}", file=sys.stderr)
        return 1
    except (GitHubError, json.JSONDecodeError, KeyError, TypeError) as exc:
        say(f"Could not decide, so do not merge: {exc}", file=sys.stderr)
        return 2
    if verdict.objections:
        for objection in verdict.objections:
            say(f"Refused: {objection}", file=sys.stderr)
        return 1
    say(f"No objection to {args.operation} for #{args.issue} into {verdict.target!r} at {verdict.head}.")
    if verdict.criteria:
        say(f"It found {verdict.criteria} ticked criteria. Compare that with the page: it sees only checkboxes.")
    say("This does not show that the owner decided it. Open the source that the record cites.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
