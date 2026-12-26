"""Behaviour of scripts/campaign.py against a small in-memory GitHub."""

from __future__ import annotations

import datetime as dt
import io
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


OPERATIONS = 'operations = ["slice_merge", "upstream_sync"]'
READY = {"name": "stage: ready to merge"}
CRITERIA = "## Acceptance criteria\n\n- [x] It starts\n- [X] It is fast\n"


def with_profile(profile: str) -> str:
    assert OPERATIONS in RECORD
    return RECORD.replace(OPERATIONS, f'profile = "{profile}"')


def described(record: str, criteria: str = CRITERIA) -> str:
    return f"Objective\n\n{criteria}\n```toml\n{record}```\n\n## Slices\n\n- [x] not a criterion"


def workflow(name, conclusion="success", number=1, event="pull_request"):
    status = "completed" if conclusion else "in_progress"
    return {
        "id": number, "workflow_id": name, "event": event,
        "name": name, "status": status, "conclusion": conclusion,
    }


def check(name, app, conclusion):
    status = "completed" if conclusion else "queued"
    return {"id": 1, "app": {"slug": app}, "name": name, "status": status, "conclusion": conclusion}


class FakeGitHub:
    def __init__(self, record: str = RECORD):
        self.issue = {
            "number": NUMBER,
            "repository_url": f"https://api.github.com/repos/{REPO}",
            "state": "open",
            "user": {"login": "Octo"},
            "labels": [{"name": "approval: approved"}, {"name": "stage: ready to merge"}],
            "body": described(record),
        }
        self.default = "dev"
        self.heads = {BRANCH: HEAD, "dev": UPSTREAM}
        self.missing: dict[str, int] = {}
        self.workflows = [workflow("tests"), workflow("image", "skipped")]
        # A job of a workflow, which its workflow run already covers, and another app's check.
        self.checks = [check("job", "github-actions", None), check("scan", "scanner", "neutral")]
        self.short = False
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
            query = parse_qs(url.query)
            size, page = int(query["per_page"][0]), int(query["page"][0])
            if kind == "actions":
                assert query["head_sha"] == [self.heads[BRANCH]]
                key, rows = "workflow_runs", self.workflows
            else:
                assert rest == f"{self.heads[BRANCH]}/check-runs"
                key, rows = "check_runs", self.checks
            total = len(rows) + self.short
            answer = {"total_count": total, key: rows[(page - 1) * size : page * size]}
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


@pytest.mark.parametrize(
    ("profile", "allowed"),
    [("research@1", False), ("implementation@1", False), ("campaign@1", True), ("delivery@1", True)],
)
def test_a_profile_allows_what_the_policy_says(profile, allowed):
    hub = FakeGitHub(with_profile(profile))
    for operation in ca.BRANCH_OPERATIONS:
        assert merge(hub, operation) == [] if allowed else refused_for(merge(hub, operation), "does not include")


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
        ({"number": 99}, "answered with #99"),
        ({"repository_url": "https://api.github.com/repos/octo/other"}, "octo/other"),
        ({"labels": [READY]}, "approval label.*found none"),
        ({"labels": [READY, {"name": "approval: proposed"}]}, "found approval: proposed"),
        ({"labels": [READY, {"name": "approval: approved"}, {"name": "approval: proposed"}]}, "approval label"),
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
    assert refused_for(promote(hub), "default branch")


def test_a_concurrent_change_is_refused():
    assert refused_for(merge(FakeGitHub(), head=OLD), "someone else")
    assert refused_for(merge(FakeGitHub(), head=HEAD[:12]), "not complete")


def test_a_branch_that_lost_its_base_is_refused():
    hub = FakeGitHub()
    hub.missing[BASE] = 1
    assert refused_for(merge(hub), "recorded base")
    assert refused_for(promote(hub), "recorded base")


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
        (RECORD.replace("date = 2026-12-20", "date = 2026-12-20T10:00:00Z"), "grant.date must be"),
        (RECORD.replace("schema = 1", "schema = " + "[" * 5000), "not valid TOML"),
        (RECORD.replace("schema = 1", "schema = " + "1" * 5000), "not valid TOML"),
        (RECORD.replace(BASE, "9e227d3c"), "full commit id"),
        (RECORD.replace('destination = "dev"', f'destination = "{BRANCH}"'), "or its destination"),
        (RECORD.replace(f'branch = "{BRANCH}"', 'branch = "dev"'), "also its upstream"),
        (RECORD.replace('mode = "manual"', 'mode = "automatic"'), "promotion.mode"),
        (RECORD.replace('"slice_merge", ', '"promote", '), "unknown operation 'promote'"),
        (RECORD.replace(OPERATIONS, ""), "either a profile or operations"),
        (RECORD.replace(OPERATIONS, f'profile = "campaign@1"\n{OPERATIONS}'), "either a profile or operations"),
        (RECORD.replace(OPERATIONS, 'profile = "campaign"'), "unknown profile 'campaign'"),
        (RECORD.replace(OPERATIONS, 'profile = "campaign@2"'), "unknown profile 'campaign@2'"),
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


@pytest.mark.parametrize(
    "body",
    [
        "<!--\n```toml\n{}```\n-->",
        "````markdown\n```toml\n{}```\n````",
        "<!-- one\n--> <!-- two\n```toml\n{}```\n-->",
        "````markdown <!-- example -->\n```toml\n{}```\n````",
        "`````\n```\n```toml\n{}```\n`````",
        "```text\n``` not closed\n```toml\n{}```",
        "```\n{}```",
        "```toml\n\n{}",
    ],
)
def test_a_record_that_the_page_does_not_show_as_one_is_refused(body):
    hub = FakeGitHub()
    hub.issue["body"] = body.replace("{}", RECORD)
    with pytest.raises(ca.RecordError, match="visible"):
        merge(hub)


def test_other_blocks_and_comments_do_not_hide_the_record():
    hub = FakeGitHub()
    before = "<!-- one line --> text\n<!--\n```\n-->\n~~~\n```toml\n~~~\n"
    hub.issue["body"] = before + hub.issue["body"] + "\n```toml\nother = 1\n```\n"
    assert merge(hub) == []


def test_branch_names_are_quoted():
    name = "campaign/a b#1"
    hub = FakeGitHub(RECORD.replace(BRANCH, name))
    hub.heads[name] = HEAD
    assert merge(hub, into=name) == []


def test_text_from_github_cannot_control_the_terminal(capsys):
    hub = FakeGitHub()
    hub.issue["labels"] = [{"name": "approval: \x1b[2J"}]
    assert ca.main(["--repo", REPO, "check", str(NUMBER), "promote"], hub.run) == 1
    assert "\x1b" not in capsys.readouterr().err


def test_a_console_that_lacks_a_character_still_gets_the_line():
    out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    ca.say("Entwürfe", out)
    out.flush()
    assert out.buffer.getvalue().split() == [b"Entw\\xfcrfe"]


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
    assert refused_for(promote(FakeGitHub(re.sub(rf"{gate} = .*\n", f'{gate} = "https:// failed"\n', RECORD))), gate)
    assert refused_for(promote(FakeGitHub(re.sub(rf"{gate} = .*\n", f'{gate} = "https://x.test/1 failed"\n', RECORD))), gate)


def test_promotion_needs_the_current_destination():
    hub = FakeGitHub()
    hub.missing[UPSTREAM] = 3
    assert refused_for(promote(hub), "3 commits of 'dev'")


@pytest.mark.parametrize("behind", ["dev", "next"])
def test_upstream_and_destination_can_differ(behind):
    hub = FakeGitHub(RECORD.replace('upstream = "dev"', 'upstream = "next"'))
    hub.heads["next"] = OLD
    assert promote(hub) == []
    hub.missing[hub.heads[behind]] = 1
    assert refused_for(promote(hub), f"1 commits of '{behind}'")


@pytest.mark.parametrize(
    "conclusion", ["failure", "cancelled", "timed_out", "action_required", "stale", "startup_failure", None]
)
def test_promotion_needs_every_github_check(conclusion):
    reason = conclusion or "not finished"
    hub = FakeGitHub()
    hub.workflows = [workflow(f"w{at}") for at in range(ca.PAGE_SIZE)] + [workflow("last", conclusion)]
    assert refused_for(promote(hub), rf"'last'.*{reason}")
    hub = FakeGitHub()
    hub.checks.append(check("other", "scanner", conclusion))
    assert refused_for(promote(hub), rf"'other'.*{reason}")


def test_the_latest_run_of_a_workflow_counts():
    hub = FakeGitHub()
    hub.workflows = [workflow("tests", "success", 2), workflow("tests", "cancelled", 1)]
    assert promote(hub) == []
    hub.workflows = [workflow("tests", "failure", 2), workflow("tests", "success", 1)]
    assert refused_for(promote(hub), "'tests': failure")
    hub.workflows = [workflow("tests", "failure", 1), workflow("tests", "success", 2, event="push")]
    assert refused_for(promote(hub), "'tests': failure")


def test_checks_of_different_apps_with_one_name_both_count():
    hub = FakeGitHub()
    hub.checks = [check("scan", "one", "failure"), {**check("scan", "two", "success"), "id": 2}]
    assert refused_for(promote(hub), "'scan': failure")


def test_promotion_without_any_github_check_is_refused():
    hub = FakeGitHub()
    hub.workflows, hub.checks = [], []
    assert refused_for(promote(hub), "no checks")


def test_an_incomplete_list_of_checks_decides_nothing():
    hub = FakeGitHub()
    hub.short = True
    assert ca.main(["--repo", REPO, "check", str(NUMBER), "promote"], hub.run) == 2


def test_promotion_needs_the_owners_approval():
    record = without(RECORD, "promotion.approval")
    assert refused_for(promote(FakeGitHub(record)), "not recorded")
    conditional = record.replace('mode = "manual"', 'mode = "conditional"')
    assert refused_for(promote(FakeGitHub(conditional)), "not recorded")
    assert refused_for(promote(FakeGitHub(RECORD.replace('mode = "manual"', 'mode = "not_granted"'))), "not granted")
    later = RECORD.replace("date = 2026-12-26", "date = 2026-12-27")
    assert refused_for(promote(FakeGitHub(later)), "future")


def test_a_delivery_grant_is_an_approval_in_advance():
    record = without(with_profile("delivery@1"), "promotion.approval")
    conditional = record.replace('mode = "manual"', 'mode = "conditional"')
    assert promote(FakeGitHub(conditional)) == []
    # It replaces the owner's answer, and none of the gates.
    unfinished = FakeGitHub(conditional)
    unfinished.workflows = [workflow("tests", None)]
    assert refused_for(promote(unfinished), "not finished")
    assert refused_for(promote(FakeGitHub(record)), "not recorded")
    assert refused_for(promote(FakeGitHub(record.replace('"manual"', '"not_granted"'))), "not granted")
    elsewhere = FakeGitHub(conditional.replace('destination = "dev"', 'destination = "main"'))
    elsewhere.heads["main"] = UPSTREAM
    assert refused_for(promote(elsewhere), "default branch only")
    lesser = conditional.replace("delivery@1", "campaign@1")
    assert refused_for(promote(FakeGitHub(lesser)), "not recorded")
    revoked = conditional.replace("approves = ", 'revoked = "chat"\napproves = ', 1)
    assert refused_for(promote(FakeGitHub(revoked)), "revoked")


@pytest.mark.parametrize(
    "labels", [[], ["stage: implementation"], ["stage: audit"], ["stage: ready to merge", "stage: audit"]]
)
def test_only_a_promotion_ready_campaign_can_be_promoted(labels):
    hub = FakeGitHub()
    hub.issue["labels"] = [{"name": name} for name in ["approval: approved", *labels]]
    assert refused_for(promote(hub), "stage label")
    assert merge(hub) == [], "the phase must not stop corrections"


@pytest.mark.parametrize(
    "criteria",
    [
        "",
        "## Acceptance criteria\n\nAll good.\n",
        "## Acceptance criteria\n\n```\n- [x] quoted\n```\n",
        "## Acceptance criteria\n\n<!--\n- [x] hidden\n-->\n",
        "## Acceptance criteria\n\n## Notes\n\n- [x] elsewhere\n",
    ],
)
def test_promotion_needs_a_visible_list_of_criteria(criteria):
    hub = FakeGitHub()
    hub.issue["body"] = described(RECORD, criteria)
    assert refused_for(promote(hub), "no checklist")


@pytest.mark.parametrize(
    "item",
    [
        "- [ ] Works on a phone",
        "* [] Works on a phone",
        "  1. [-] Works on a phone",
        "### On devices\n\n- [ ] Works on a phone",
    ],
)
def test_an_open_criterion_blocks_promotion(item):
    hub = FakeGitHub()
    hub.issue["body"] = described(RECORD, f"{CRITERIA}{item}\n")
    assert refused_for(promote(hub), "open checkbox.*Works on a phone")


@pytest.mark.parametrize(
    "text",
    [
        "- [x] No `<!--` is left\n- [ ] Open\n",
        "```gh api``` works\n\n- [ ] Open\n",
        "- [x] Run:\n  ```\n  x\n- [ ] Open\n",
        "> - [ ] Open\n",
        "- - [ ] Open\n",
        "- [ ]\n  Open\n",
        "- [\t] Open\n",
        "- [  ] Open\n",
        "Text with [   ] a box\n",
        "- [x] Closed\r- [ ] Open\n",
        "### Acceptance criteria\n\n- [x] One\n\n### More\n\n- [ ] Open\n",
        "- [x] One\n\n  # Note\n\n- [ ] Open\n",
        "## Acceptance criteria:\n\n- [ ] Open\n",
        "Acceptance criteria\n---\n\n- [ ] Open\n",
        "| [ ] | Open |\n",
        "<!-- - [ ] Hidden -->\n",
    ],
)
def test_an_open_box_blocks_wherever_it_is(text):
    """Better to refuse for a box that the page hides than to miss one that it shows."""
    hub = FakeGitHub()
    hub.issue["body"] += f"\n\n{CRITERIA}{text}"
    assert refused_for(promote(hub), "open checkbox")


@pytest.mark.parametrize("item", ["- [n] ", "- [P] ", "- [0] ", "- [todo] ", "- [ x] ", "- [x]", "* ", "2. ", " - ", "  - [todo] ", "    1. [n] "])
def test_a_criterion_without_a_readable_tick_is_not_met(item):
    hub = FakeGitHub()
    hub.issue["body"] = described(RECORD, f"{CRITERIA}{item}Works on a phone\n")
    assert refused_for(promote(hub), "not ticked: .*Works on a phone")


def test_a_note_below_a_criterion_is_not_a_criterion():
    hub = FakeGitHub()
    hub.issue["body"] = described(RECORD, f"{CRITERIA}  - Waived by the owner\n  - [Report](https://example.test)\n")
    assert promote(hub) == []


def test_every_criteria_section_is_counted():
    comment = "<!-- note -->\n    + [x] Deeper\n"
    assert ca.read_criteria(f"{CRITERIA}{comment}\n## Notes\n\n- [x] no\n\n{CRITERIA}") == [
        (True, "It starts"), (True, "It is fast"), (True, "Deeper"), (True, "It starts"), (True, "It is fast"),
    ]


def test_a_line_of_inline_code_does_not_hide_the_record():
    hub = FakeGitHub()
    hub.issue["body"] = "```gh api``` works\n\n" + hub.issue["body"]
    assert promote(hub) == []


# What happened in the dev-thin campaign, and must not pass as promotable. See
# docs/theseus/validation/2026-12-26-dev-thin-campaign-case-study.md.


def test_dev_thin_a_documented_gap_is_not_a_met_criterion():
    gap = "- [ ] Checked with a real provider. Not verified: needs a real provider, see the report\n"
    hub = FakeGitHub()
    hub.issue["body"] = described(RECORD, CRITERIA + gap)
    assert refused_for(promote(hub), "open checkbox.*Checked with a real provider")


def test_dev_thin_a_correction_after_the_validation_makes_it_stale():
    hub = FakeGitHub(with_profile("delivery@1").replace('mode = "manual"', 'mode = "conditional"').replace(HEAD, OLD))
    objections = promote(hub)
    assert len(objections) == 2 and "evidence is for" in objections[0] and "this commit" in objections[1]


def test_dev_thin_local_results_do_not_replace_githubs_checks():
    """Selected tests passed while the application could not start, and later while three shards were red."""
    hub = FakeGitHub()
    hub.workflows = [workflow("tests", "failure", 1), workflow("browser", None, 2), workflow("docs", "success", 3)]
    objections = promote(hub)
    assert len(objections) == 2 and "failure" in objections[0] and "not finished" in objections[1]


def test_dev_thin_a_campaign_without_a_record_is_not_authorized():
    """Its authority was only in a conversation, and its issue said "proposed"."""
    hub = FakeGitHub()
    hub.issue["body"] = "The owner approved this in the chat. All gates are green."
    for ask in (merge, promote):
        with pytest.raises(ca.RecordError, match="exactly one"):
            ask(hub)


def test_only_a_conditional_approval_may_leave_the_commit_out():
    record = RECORD.replace(f'decision = "Merge it"\nhead = "{HEAD}"', 'decision = "Merge it"')
    assert refused_for(promote(FakeGitHub(record)), "does not name this commit")
    assert promote(FakeGitHub(record.replace('mode = "manual"', 'mode = "conditional"'))) == []
    # A commit that is named must be the right one.
    other = RECORD.replace(f'decision = "Merge it"\nhead = "{HEAD}"', f'decision = "Merge it"\nhead = "{OLD}"')
    assert refused_for(promote(FakeGitHub(other)), "does not name this commit")
    assert refused_for(promote(FakeGitHub(other.replace('"manual"', '"conditional"'))), "does not name this commit")


def test_command_line_results(capsys):
    hub = FakeGitHub()
    command = ["--repo", REPO, "check", str(NUMBER), "slice_merge", "--into", BRANCH, "--expect-head"]
    assert ca.main([*command, HEAD], hub.run) == 0
    assert "does not show that the owner decided it" in capsys.readouterr().out
    assert ca.main([*command, OLD], hub.run) == 1
    assert ca.main(["--repo", REPO, "check", str(NUMBER), "promote"], hub.run) == 0
    assert "found 2 ticked criteria" in capsys.readouterr().out
    hub.issue = {"body": hub.issue["body"]}  # an answer without the expected content
    assert ca.main([*command, HEAD], hub.run) == 2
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
    assert "Phase: stage: ready to merge" in out and "ticked: 2 of 2" in out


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


def test_the_policy_and_the_checker_agree_on_the_profiles():
    rows = re.findall(r"^\| `(\w+@\d+)` \| .* \| (.*) \|$", POLICY.read_text(encoding="utf-8"), re.MULTILINE)
    assert {name: tuple(re.findall(r"`(\w+)`", operations)) for name, operations in rows} == ca.PROFILES
