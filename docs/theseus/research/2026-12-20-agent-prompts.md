# Agent Loop and tool prompts

Baseline at `4124f43`, following [ADR 0003](../decisions/0003-prompt-architecture.md). This first pass covers the common instructions and Bash. The remaining descriptions have been inventoried but have not been evaluated individually.

## What reaches the model

[The loop](../../../src/agent_loop.py) subtracts disabled tools before choosing a path in `_assemble_prompt`.

* Fenced calls receive the preamble, selected sections, base rules and applicable domain and link rules. A nonempty user override wins. Keep the opening Bash fence first because the section collector checks the leading characters.
* Native calls receive compact guidance and applicable domain rules. [The schema catalog](../../../src/tool_schemas.py) supplies the descriptions and parameter contracts separately. The narrow media-to-file path receives only the artifact instructions.
* `_minimal_native_tool_prompt`, model-specific routers and runtime context builders are separate paths. Migrating the common preambles does not change their selection logic.

The audit estimated 48 fenced sections. Counting distinct literal keys in `TOOL_SECTIONS` at this revision gives 67. All 67 have entries among the 93 distinct native function names. These 26 have no matching fenced section key. Check actual dispatch and intended surface before adding any section.

| Area | Native names without matching section keys |
| --- | --- |
| Workspace and runtime | `glob`, `grep`, `ls`, `host_shell`, `manage_bg_jobs`, `read_tool_output`, `api_call` |
| Media and editor | `ai_edit_image`, `edit_image`, `extract_text`, `get_editor_screenshot`, `inspect_media`, `pdf_extract`, `plan_edit`, `run_editor_command`, `transcribe_media` |
| Email | `draft_email`, `draft_email_reply`, `scan_email_unsubscribes`, `search_emails`, `unsubscribe_email` |
| Serving and research | `adopt_served_model`, `list_cookbook_servers`, `list_serve_presets`, `serve_preset`, `trigger_research` |

## First migration

Three assignments immediately replaced before use contributed 25,197 UTF-8 bytes of dead string values. Removing them saves no model tokens. The active base, native, artifact and link instructions now live in the [agent registry](../../../resources/prompts/agent/).

The old Bash section both prohibited and demonstrated writing a file with a heredoc. Fenced and native descriptions now share one shell contract. The native description stays literal so the static tool index can read it without executing Python. Multiline computation goes to the Python tool when offered. File creation and changes stay with dedicated file tools. This is guidance. Authorization and execution policy remain in code.

| Measurement | Baseline | First migration |
| --- | ---: | ---: |
| Default Bash section, UTF-8 bytes | 2,442 | 1,164 |
| Sum of 93 native descriptions, UTF-8 bytes | 31,434 | 31,314 |
| Agent Loop inline prompt scanner findings | 41 | 41 |

The scanner misses these constant names and tool dictionary entries. Count rendered content separately. No provider token, cache or live-model measurements were collected.

[Contract tests](../../../tests/test_prompts_agent.py) exercise both parsers, tool filtering, user overrides and the compact artifact branch. Operational grade B for the migrated paths given offline coverage. Structural grade A for the scoped modules with shared rules and explicit call formats.

## Next pass

Trace workspace read, search and write tools through the 13 domain blocks, compact routing, descriptions and actual parsers. Test partial edits, missing tools, workspace boundaries and conflicting guidance before moving the next group. Keep schemas and permissions under their existing owners.
