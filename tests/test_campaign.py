"""Behaviour of scripts/campaign.py against a small in-memory GitHub."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from scripts import campaign as ca

REPO = "octo/repo"
NUMBER = 7
BRANCH = "dev-example"
BASE, HEAD, OLD, UPSTREAM = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
TODAY = dt.date(2026, 12, 26)
POLICY = Path(__file__).resolve().parent.parent / "docs/theseus/rules/campaigns.md"

RECORD = f"""# theseus-campaign
schema = 1
campaign = {NUMBER}
branch = "{BRANCH}"
upstream = "dev"
base = "{BASE}"
coordinator = "someone"

[grant]
owner = "octo"
date = 2026-12-20
source = "chat"
decision = "You may merge validated slices"
approves = "the plan of 2026-12-20"
operations = ["slice_merge", "upstream_sync"]

[promotion]
destination = "dev"
mode = "manual"
gates = ["docs"]

[promotion.approval]
date = 2026-12-26
source = "chat"
decision = "Merge it"
head = "{HEAD}"

[evidence]
head = "{HEAD}"

[evidence.gates]
independent_validation = "https://example.test/1"
combined_checks = "https://example.test/2"
docs = "https://example.test/3"
"""


def described(record: str) -> str:
    return f"Objective\n\n```toml\n{record}```\n\nSlices"


class FakeGitHub:
    def __init__(self, record: str = RECORD):
        self.issue = {
            "state": "open",
            "user": {"login": "Octo"},
            "labels": [{"name": "approval: approved"}, {"name": "stage: implementation"}],
            "body": described(record),
        }
        self.default = "dev"
        self.heads = {BRANCH: HEAD, "dev": UPSTREAM}
        self.missing: dict[str, int] = {}
        self.runs = [
            {"name": "tests", "status": "completed", "conclusion": "success"},
            {"name": "image", "status": "completed", "conclusion": "skipped"},
        ]
        self.refuse = False

    def run(self, args: list[str]) -> str:
        assert args[:3] == ["api", "-X", "GET"], "the checker must only read"
        if self.refuse:
            raise ca.GitHubError("HTTP 404")
        url = urlsplit(args[3])
        path = url.path.removeprefix(f"repos/{REPO}").removeprefix("/")
        kind, _, rest = path.partition("/")
        if not path:
            answer = {"default_branch": self.default}
        elif kind == "issues":
            answer = self.issue
        elif kind == "branches":
            answer = {"commit": {"sha": self.heads[unquote(rest)]}}
        elif kind == "compare":
            wanted, head = rest.split("...")
            assert head == self.heads[BRANCH]
            answer = {"behind_by": self.missing.get(wanted, 0)}
        else:
            assert rest == f"{self.heads[BRANCH]}/check-runs"
            query = parse_qs(url.query)
            size, page = int(query["per_page"][0]), int(query["page"][0])
            rows = [{"id": at, "app": {"slug": "ci"}, **run} for at, run in enumerate(self.runs)]
            answer = {"total_count": len(rows), "check_runs": rows[(page - 1) * size : page * size]}
        return json.dumps(answer)


def merge(hub: FakeGitHub, operation="slice_merge", into=BRANCH, head=HEAD, today=TODAY) -> list[str]:
    return ca.check_branch_operation(ca.GitHub(REPO, hub.run), NUMBER, operation, into, head, today).objections


def promote(hub: FakeGitHub) -> list[str]:
    return ca.check_promotion(ca.GitHub(REPO, hub.run), NUMBER, TODAY).objections


def refused_for(objections: list[str], reason: str) -> bool:
    """The one expected reason, and no other."""
    return len(objections) == 1 and re.search(reason, objections[0]) is not None


def without(record: str, table: str) -> str:
    return re.sub(rf"\[{re.escape(table)}\]\n(?:[^\[\n].*\n|\n)*", "", record)


def test_granted_operations_are_allowed():
    assert merge(FakeGitHub()) == []
    assert merge(FakeGitHub(), "upstream_sync") == []


def test_a_complete_record_can_be_promoted():
    assert promote(FakeGitHub()) == []


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ('operations = ["slice_merge", "upstream_sync"]', 'operations = ["upstream_sync"]', "does not include"),
        ('approves = ', 'revoked = "2026-12-21, chat"\napproves = ', "revoked"),
        ('approves = ', 'expires = 2026-12-25\napproves = ', "expired"),
        ('date = 2026-12-20', 'date = 2026-12-27', "future"),
        ('owner = "octo"', 'owner = "mallory"', "not from"),
    ],
)
def test_a_grant_that_does_not_cover_the_merge_is_refused(old, new, reason):
    assert old in RECORD
    assert refused_for(merge(FakeGitHub(RECORD.replace(old, new, 1))), reason)


def test_a_grant_is_valid_on_its_last_day():
    assert merge(FakeGitHub(RECORD.replace("approves = ", "expires = 2026-12-26\napproves = ", 1))) == []


def test_no_grant_allows_nothing():
    record = without(RECORD, "grant")
    assert "[grant]" not in record
    assert refused_for(merge(FakeGitHub(record)), "no grant")
    assert refused_for(promote(FakeGitHub(record)), "no grant")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"state": "closed"}, "closed"),
        ({"user": {"login": "mallory"}}, "opened by"),
        ({"pull_request": {}}, "pull request"),
        ({"labels": []}, "found none"),
        ({"labels": [{"name": "approval: proposed"}]}, "found approval: proposed"),
        ({"labels": [{"name": "approval: approved"}, {"name": "approval: proposed"}]}, "approval label"),
    ],
)
def test_an_issue_that_contradicts_the_grant_is_refused(change, reason):
    hub = FakeGitHub()
    hub.issue.update(change)
    assert refused_for(merge(hub), reason)
    assert refused_for(promote(hub), reason)


def test_only_the_campaigns_own_branch_is_a_target():
    assert refused_for(merge(FakeGitHub(), into="dev"), "not 'dev'")


def test_the_default_branch_is_never_a_campaigns_branch():
    hub = FakeGitHub()
    hub.default = BRANCH
    assert refused_for(merge(hub), "default branch")


def test_a_concurrent_change_is_refused():
    assert refused_for(merge(FakeGitHub(), head=OLD), "someone else")
    assert refused_for(merge(FakeGitHub(), head=HEAD[:12]), "not complete")


def test_a_branch_that_lost_its_base_is_refused():
    hub = FakeGitHub()
    hub.missing[BASE] = 1
    assert refused_for(merge(hub), "recorded base")


@pytest.mark.parametrize(
    ("record", "reason"),
    [
        ("", "exactly one"),
        (RECORD + "```\n\n```toml\n" + RECORD, "exactly one"),
        (RECORD.replace("schema = 1", "schema = "), "not valid TOML"),
        (RECORD.replace("schema = 1", "schema = 2"), "not supported"),
        (RECORD.replace("schema = 1", "schema = true"), "schema must be"),
        (RECORD.replace(f"campaign = {NUMBER}", "campaign = 8"), "record is for #8"),
        (RECORD.replace("approves = ", 'revokd = "yes"\napproves = '), "unknown key 'grant.revokd'"),
        (RECORD.replace('source = "chat"', 'source = " "', 1), "grant.source is empty"),
        (RECORD.replace('decision = "You may merge validated slices"\n', ""), "grant.decision is missing"),
        (RECORD.replace("date = 2026-12-20", 'date = "yesterday"'), "grant.date must be"),
        (RECORD.replace(BASE, "9e227d3c"), "full commit id"),
        (RECORD.replace(f'branch = "{BRANCH}"', 'branch = "dev"'), "also its upstream"),
        (RECORD.replace('mode = "manual"', 'mode = "automatic"'), "promotion.mode"),
        (RECORD.replace('"slice_merge", ', '"promote", '), "unknown operation 'promote'"),
    ],
)
def test_a_malformed_record_is_refused(record, reason, capsys):
    hub = FakeGitHub(record)
    with pytest.raises(ca.RecordError, match=reason):
        merge(hub)
    assert ca.main(["--repo", REPO, "check", str(NUMBER), "promote"], hub.run) == 1
    assert "Refused" in capsys.readouterr().err


def test_a_record_quoted_beside_the_real_one_is_refused():
    hub = FakeGitHub()
    hub.issue["body"] += "\n> # theseus-campaign\n"
    with pytest.raises(ca.RecordError, match="exactly one"):
        merge(hub)


def test_windows_line_ends_are_read():
    hub = FakeGitHub()
    hub.issue["body"] = hub.issue["body"].replace("\n", "\r\n")
    assert merge(hub) == []


def test_promotion_needs_current_evidence():
    stale = RECORD.replace(f'[evidence]\nhead = "{HEAD}"', f'[evidence]\nhead = "{OLD}"')
    assert refused_for(promote(FakeGitHub(stale)), "evidence is for")
    none = without(without(RECORD, "evidence.gates"), "evidence")
    assert refused_for(promote(FakeGitHub(none)), "no evidence")


@pytest.mark.parametrize("gate", ["independent_validation", "combined_checks", "docs"])
def test_every_gate_needs_a_link(gate):
    """``docs`` is required by this record, the other two by the policy."""
    assert refused_for(promote(FakeGitHub(re.sub(rf"{gate} = .*\n", "", RECORD))), gate)
    assert refused_for(promote(FakeGitHub(re.sub(rf"{gate} = .*\n", f'{gate} = "passed"\n', RECORD))), gate)


def test_promotion_needs_the_current_destination():
    hub = FakeGitHub()
    hub.missing[UPSTREAM] = 3
    assert refused_for(promote(hub), "3 commits of 'dev'")


@pytest.mark.parametrize(
    ("run", "reason"),
    [
        ({"status": "completed", "conclusion": "failure"}, "failure"),
        ({"status": "completed", "conclusion": "cancelled"}, "cancelled"),
        ({"status": "in_progress", "conclusion": None}, "not finished"),
    ],
)
def test_promotion_needs_every_github_check(run, reason):
    hub = FakeGitHub()
    hub.runs = hub.runs * ca.PAGE_SIZE + [{"name": "last", **run}]  # on a later page
    assert refused_for(promote(hub), rf"'last'.*{reason}")


def test_the_latest_run_of_a_check_counts():
    passed = {"name": "tests", "status": "completed", "conclusion": "success"}
    failed = {**passed, "conclusion": "failure"}
    hub = FakeGitHub()
    hub.runs = [failed, passed]
    assert promote(hub) == []
    hub.runs = [passed, failed]
    assert refused_for(promote(hub), "'tests': failure")
    hub.runs = [failed, {**passed, "app": {"slug": "other"}}]
    assert refused_for(promote(hub), "'tests': failure")


def test_promotion_without_any_github_check_is_refused():
    hub = FakeGitHub()
    hub.runs = []
    assert refused_for(promote(hub), "no checks")


def test_promotion_needs_the_owners_approval():
    record = without(RECORD, "promotion.approval")
    assert refused_for(promote(FakeGitHub(record)), "not recorded")
    conditional = record.replace('mode = "manual"', 'mode = "conditional"')
    assert refused_for(promote(FakeGitHub(conditional)), "not recorded")
    assert refused_for(promote(FakeGitHub(RECORD.replace('mode = "manual"', 'mode = "not_granted"'))), "not granted")
    later = RECORD.replace("date = 2026-12-26", "date = 2026-12-27")
    assert refused_for(promote(FakeGitHub(later)), "future")


def test_only_a_conditional_approval_may_leave_the_commit_out():
    record = RECORD.replace(f'decision = "Merge it"\nhead = "{HEAD}"', 'decision = "Merge it"')
    assert refused_for(promote(FakeGitHub(record)), "does not name this commit")
    assert promote(FakeGitHub(record.replace('mode = "manual"', 'mode = "conditional"'))) == []
    other = RECORD.replace(f'decision = "Merge it"\nhead = "{HEAD}"', f'decision = "Merge it"\nhead = "{OLD}"')
    assert refused_for(promote(FakeGitHub(other)), "does not name this commit")


def test_command_line_results(capsys):
    hub = FakeGitHub()
    command = ["--repo", REPO, "check", str(NUMBER), "slice_merge", "--into", BRANCH, "--expect-head"]
    assert ca.main([*command, HEAD], hub.run) == 0
    assert "does not show that the owner decided it" in capsys.readouterr().out
    assert ca.main([*command, OLD], hub.run) == 1
    hub.refuse = True
    assert ca.main([*command, HEAD], hub.run) == 2
    with pytest.raises(SystemExit):
        ca.main(["check", str(NUMBER), "slice_merge", "--into", BRANCH], hub.run)
    with pytest.raises(SystemExit):
        ca.main(["check", str(NUMBER), "promote", "--expect-head", HEAD], hub.run)


def test_show_marks_a_revoked_grant_and_stale_evidence(capsys):
    record = RECORD.replace("approves = ", 'revoked = "chat"\napproves = ', 1)
    hub = FakeGitHub(record)
    hub.heads[BRANCH] = OLD
    assert ca.main(["--repo", REPO, "show", str(NUMBER)], hub.run) == 0
    out = capsys.readouterr().out
    assert "REVOKED" in out and "(stale)" in out


def test_the_example_in_the_policy_is_a_valid_record():
    text = POLICY.read_text(encoding="utf-8")
    ca.parse_record(text, 251)
    complete = re.sub(r"^# (?=\[|\w+ = )", "", text, flags=re.MULTILINE)
    complete = re.sub(r'"the commit that was (?:validated|approved)"', f'"{HEAD}"', complete)
    record = ca.parse_record(complete, 251)
    assert {"evidence", "grant"} <= record.keys() and "approval" in record["promotion"]
    assert "revoked" in record["grant"]


def test_the_policy_lists_every_operation():
    rows = re.findall(r"^\| `(\w+)` \|", POLICY.read_text(encoding="utf-8"), re.MULTILINE)
    assert tuple(rows) == ca.BRANCH_OPERATIONS
