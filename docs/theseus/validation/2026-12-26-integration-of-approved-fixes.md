# Combined run of the integrated fixes

Run on 2026-12-26 after the 13 approved pull requests were merged into `dev`, without #191. Task record: [issue 225](https://github.com/Lodactio/odysseus-theseus/issues/225).

## What was tested

- Commit: `235bc8de6798b5cae0e0cb24c5a6dd85ec4b5033` on `dev`.
- Baseline for the known failures: `dev` at `c939887b` (#192), before any of the merges below.
- Environment: Linux cloud container, Python 3.11.18, Node packages and Chromium installed. The Docker image's Python 3.14 was not used for this run.

Commits on `dev` between the baseline and the tested commit:

| Commit | Change |
| --- | --- |
| `5ad3c83c` | fix(security): refuse agent commands when Theseus' port cannot be blocked (#195) |
| `c5252216` | docs(research): evaluate code graphs for repository intelligence (#194) |
| `cfb6acf8` | docs(deps): recheck orjson and Pillow advisories (#201) |
| `66e2d228` | docs: add the December 23-25 development review (#208) |
| `a82bc1dc` | docs(research): graph-backed context assembly and handoffs (#198) |
| `c160474f` | test(redos): check parser speed by growth instead of a fixed CPU limit (#205) |
| `39b75d9b` | fix(library): deleting a file no longer removes another file's passages (#187) |
| `6bf15c5f` | fix(library): stop the fallback search treating almost any document as relevant (#188) |
| `59b865dd` | fix(agent): keep tool work when compacting in the middle of a run (#193) |
| `6197d5e8` | fix(security): take no tool permissions from an older message's attached document (#196) |
| `0d646440` | fix(agent): give the compact agent the material attached to a turn (#200) |
| `7a0cada3` | fix(settings): refresh Reminders channels when access recovers (#202) |
| `088c91dc` | fix(rag): drop a file's old passages when its folder is indexed again (#189) |
| `6e963c4e` | docs(research): compare five self-hosted AI interfaces (#204) |
| `262205f5` | fix(context): list only the memories and documents the model received (#197) |
| `a251cf00` | fix(chat): keep a long message from freezing Theseus (#118) (#203) |
| `3798ca68` | docs(security): warn that declaring an external tool is a standing permission (#211) |
| `6ce4df3e` | fix(cost): price current Claude and OpenAI models correctly (#199) |
| `50002989` | docs(coordination): make GitHub issues the place where work is handed over (#218) |
| `b599998c` | docs(coordination): say which security work is public and which is private (#224) |
| `a3dedbf1` | fix(chat): show provider-reported token counts without the estimate mark (#190) |
| `2188a0b1` | fix(context): trim old messages before instructions, memory and documents (#206) |
| `42481496` | fix(agent): read stored metadata the way message_text does (#213) |
| `235bc8de` | feat(workers): sharpen images in a supervised worker process (#184) |

The 13 approved pull requests are #205, #187, #189, #188, #193, #206, #196, #203, #200, #197, #190, #199 and #202. The other commits were merged by their own tasks.

## How it was run

`python -m pytest -n 4 -q` over every `tests/**/test_*.py` file (1,956 files). The list was run in three parts, each in its own pytest process, because one process for the whole suite was lost when the container stopped. The parts were the odd-numbered files of the sorted list, then the odd and even files of the remainder.

| Part | Passed | Failed | Skipped |
| --- | --- | --- | --- |
| 1 | 11,945 | 18 | 70 |
| 2 | 6,294 | 2 | 23 |
| 3 | 5,463 | 3 | 11 |
| **Total** | **23,702** | **23** | **104** |

## Result

The full run reported 23 failures, with the same names as on the baseline. No test outside that list failed.

12 of the 23 were caused by how the run was set up, not by the code. The tested tree was a separate Git worktree whose `venv` was a link to another directory, and sandboxed commands could not see that interpreter (`venv/bin/python: not found`). Run alone in an ordinary checkout at the same commit, all 12 pass. The baseline run had the same setup.

**11 tests fail in an ordinary checkout** (the 23 run alone at `235bc8de`: 11 failed, 12 passed). Their causes were not diagnosed here, so this does not show that they are harmless.

```text
tests/test_agent_tmux_retirement.py::test_legacy_cleanup_against_a_private_real_tmux_server
tests/test_ci_apt_cache_step.py::test_cache_apt_rejects_falls_back_to_download
tests/test_ci_apt_cache_step.py::test_cache_missing_bubblewrap_falls_back_to_download
tests/test_containment_process_tree.py::test_a_process_count_limit_is_applied_to_the_child
tests/test_css_computed_style_snapshot.py::test_computed_styles_match_the_committed_baseline
tests/test_finding_b_orphaned_tokens_and_inheritance.py::test_fail_closed_auth_configuration_scenarios
tests/test_setup_container_bootstrap.py::test_container_setup_entrypoint_invokes_setup_container_without_preseeded_password
tests/test_setup_container_bootstrap.py::test_setup_container_failed_write_rollback_and_recovery
tests/test_setup_container_bootstrap.py::test_setup_container_fresh_boot_generates_0600_credential_and_consumes_on_login
tests/test_setup_container_bootstrap.py::test_setup_container_honors_preseeded_password_and_clears_stale_orphan
tests/test_shell_routes.py::test_terminate_pty_session_escalates_past_ignored_sigterm
```

**12 tests failed only because of the linked `venv`** and pass in an ordinary checkout. They cover sandbox boundaries, so the full run above did not exercise them.

```text
tests/test_agent_bash_tmux_env.py::test_workspace_namespace_preserves_literal_paths_inside_scripts
tests/test_containment_enforcement.py::test_actual_namespace_hides_host_pid_tree_and_sibling
tests/test_containment_enforcement.py::test_default_namespace_preserves_loopback_sidecars
tests/test_containment_enforcement.py::test_explicit_network_isolation_is_established_or_refused
tests/test_containment_enforcement.py::test_setsid_daemon_cannot_survive_namespace_death[False]
tests/test_containment_enforcement.py::test_setsid_daemon_cannot_survive_namespace_death[True]
tests/test_port_guard.py::test_a_contained_command_reaches_other_servers_but_not_this_one
tests/test_workspace_artifact_tool_floor.py::test_python_emits_one_final_bare_expression_without_duplicating_print
tests/test_workspace_artifact_tool_floor.py::test_python_keeps_warning_only_stderr_successful
tests/test_workspace_artifact_tool_floor.py::test_python_surfaces_failed_child_viewer_even_when_script_exits_zero
tests/test_workspace_confine.py::test_python_virtual_workspace_path_works_for_tmp_workspace
tests/test_workspace_confine.py::test_subprocess_cwd_is_workspace_e2e
```

## Not covered

- #191 and #212 are validated separately, each merged onto `dev`.
- No real model or provider was used.
- The worker job for macOS in #184 had no runner.
- Remaining limitations are in issues #118, #219, #226, #227 and #228.
