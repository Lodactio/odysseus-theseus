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

## Workspace migration

Baseline at `6221796`. [Workspace modules](../../../resources/prompts/workspace/) now supply the eight fenced examples, file-domain rules, coding, artifact, media and Qwen TUI instructions. Three newly documented fences (`ls`, `glob`, `grep`) bring coverage to 70 of the 93 native names. The 23 remaining differences require individual dispatch checks. A missing fence alone does not justify exposing a tool.

| Observed issue | Change and verification |
| --- | --- |
| The parser dropped the empty `get_workspace` fence. Its description promised an absolute path, but the executor reports a logical root. | The fence carries `{}`. Native calls retain the no-argument transport. The shared description identifies the logical root. |
| Fenced instructions and native schemas described editing differently. | The [literal native catalog](../../../src/tool_schemas.py) owns each short description. Arguments remain unchanged. The example tests parse the actual prompts and validate converted arguments against the native schemas. |
| The full admin fallback could bypass current disabled-tool filters and cached old overrides. | Reassemble with the current filter, reading overrides once for all fenced sections. Compact calls do not load them. Tool authorization remains with the executor. |
| A workspace path could break its inline code span across lines. | Escape backticks and line breaks in the display label. The actual path used for file operations stays unchanged. Project instructions remain separate untrusted context. |
| The Qwen TUI router requires one call per turn, while the writer suggested parallel calls unconditionally. | Limit parallel advice to transports supporting it. Keep host commands separate from backend file operations. |

The eight native descriptions total 1,081 UTF-8 bytes, down from 1,799. Adding three missing fenced examples increases coverage and can add tokens when these tools are selected. The inline scanner falls from 41 to 40 findings in the loop. Only the Qwen router assignment was counted by that rule.

[Workspace contract tests](../../../tests/test_prompts_workspace.py) cover filtering, overrides, transport shapes, path labels and patch parsing. Existing tests exercise actual workspace confinement, exact string replacement, empty writes and patch rollback. Operational grade B pending live model trials. Structural grade A for the migrated modules. No provider token or cache measurements.

## Runtime migration

The [runtime modules](../../../resources/prompts/runtime/) distinguish the execution target, job owner and saved output. Execution permissions, timeout policy and storage remain with the existing handlers.

| Situation | Expected behavior |
|---|---|
| Host workspace | The routed tool set can select the host example. Full fallback omits it. Use the advertised host file tools and verify changes on the same machine. |
| Long host command | The standard native schema exposes only command and timeout. Leave detachment and polling to the bridge and runtime unless the advertised interface supports those fields. A running job gives no final exit code. |
| Detached backend command | Use the current chat’s job list to identify a bash job before reading output or stopping the process tree. Keep host and research IDs separate. |
| Truncated result | Use the returned result ID with character offsets starting at zero or line numbers starting at one. Report missing output if the result expires. |
| Background research | One or two rounds select a quick-pass label. All summaries use the bounded report and supplied sources as untrusted observations. The query remains in the user role. |

The three native descriptions fell from 965 to 489 UTF-8 bytes. All 93 native parameter schemas are unchanged. Fenced examples add text when selected. The inline scanner removed one finding in the background worker and remains at 40 in the loop.

[Runtime tests](../../../tests/test_prompts_runtime.py) exercise the renderer, parser, native conversion, fallback and message roles. Operational grade B pending live model trials. Structural grade A for the six migrated modules. No provider token or cache measurements.

## Web and research migration

Six [web modules](../../../resources/prompts/web/) cover routing, four tool examples and recovery after an unavailable search. Compact and fenced turns share the same citation guidance. The prompt assembly change leaves retrieval and authorization inventories intact.

| Task | Contract and failure handling |
|---|---|
| Quick lookup | Resolve short follow-ups to the prior topic. Apply publication windows only to date-sensitive publications. Separate announcements from availability. |
| Read known pages | Keep evidence tied to its URL. A batch can succeed with only one usable item. Check individual failures and partial downloads before drawing comparisons. |
| Start research | The [chat dispatcher](../../../src/tools/research.py) supplies two rounds when omitted. Explicit zero selects [automatic rounds](../../../routes/research/research_routes.py). A progress link only confirms startup. |
| Read a saved report | Match topic and completion time when the ID is missing. Read by the listed ID. A UI anchor identifies a report but cannot substantiate an external claim. |
| Recover after search is unavailable | Require a successful fetch with nonblank text and no accepted calls this round. Browser metadata alone previously triggered synthesis. The model must identify unsupported details and cite only relevant retrieved URLs. |

The four native descriptions total 673 UTF-8 bytes, down from 1,284. The parameter help for round limits changed. All 93 validation contracts remain intact. The inline scanner counts 39 findings in the loop, down from 40.

[Offline tests](../../../tests/test_prompts_web.py) exercise rendered examples, native conversion, selection and recovery. Structural grade A for the migrated modules. Operational grade B pending live trials. Nonempty text cannot establish source quality or guarantee accurate citations. No provider token or cache measurements.

## Editor document migration

The [editor modules](../../../resources/prompts/documents/) cover five tool examples, shared routing, active context, style fallback, imported PDFs and the minimal document model.

| Situation | Expected response |
|---|---|
| Edit or review | Follow the requested action. The previous keyword check could append a suggestion directive to untrusted document text even for “improve this and apply the edits”. |
| Active text | Copy exact passages without display prefixes. Titles, content and owner style stay in protected context. Instructions come from static modules. |
| Saved document | List by title, read by ID and continue at the returned character offset. Check target and version before retrying unresolved changes. |
| Imported PDF | Only validated form markers select field instructions. Check the returned ID for a Markdown derivative before describing what changed. |
| Minimal model | Keep the streaming document fence separate from edits. Reuse the three shipped edit, rewrite and suggestion examples. |

The five native descriptions fell from 1,800 to 720 UTF-8 bytes. All 93 parameter schemas are unchanged. Loop scanner findings fell from 39 to 37. [Prompt tests](../../../tests/test_prompts_documents.py) cover both transports and protected context. [SQLite tests](../../../tests/test_document_followup_integrity.py) exercise partial results, owner isolation, version checks and persisted targets.

Structural grade A for the migrated modules. Operational grade B pending live model evaluation. No provider token or cache measurements.

## Notes, calendar and task migration

Baseline at `994337c`. The [shared rules](../../../resources/prompts/organizer/) cover local time, ambiguous targets and confirmation. Full, compact and minimal native paths include the relevant tool guidance only when that tool is available. The schema-free notes model retains a separate short prompt. Its recent results remain guarded user context.

| Path | Finding and correction | Exercised behavior |
| --- | --- | --- |
| [Notes](../../../resources/prompts/notes/) | The example used `items`. The handler expects `checklist_items`. Use a full returned ID and a fresh revision before toggling. | [Checklist creation and stale edits](../../../tests/test_prompts_notes.py) |
| [Calendar](../../../resources/prompts/calendar/) | The old text claimed alarms were routed through Notes. Set or clear the alarm on the event itself. Check the destination and distinguish a recurring series from one occurrence. | [Date ranges, alarm removal and post-write checks](../../../tests/test_prompts_calendar.py) |
| [Tasks](../../../resources/prompts/tasks/) | Separate scheduled work from session checklists. A queued run confirms submission only. The Qwen follow-up parser could take `Backup` from `Digest (Backup)` as an ID. Prefer one structured row and reject ambiguous legacy text. | [Scheduled creation, identity and checklist replacement](../../../tests/test_prompts_tasks.py) |
| [Agent loop](../../../src/agent_loop.py) | The shared block previously recommended unavailable sibling tools. Select each rule separately. Keep existing model-specific candidate selection, including the Qwen router's task path for generic reminders. | [Filtering and hostile event text](../../../tests/test_prompts_organizer.py) |

The four native descriptions total 773 UTF-8 bytes, down from 2,889. This excludes parameter help, examples and routing text. All 93 validation contracts are unchanged. Loop scanner findings fell from 37 to 36. The prompt assets under `resources/prompts/tasks/` have an explicit exception to the runtime task directory exclusions.

Structural grade A for the nine modules. Operational grade B pending live model and external calendar sync trials. No provider token or cache measurements.

## Memory, skills and teacher escalation

Baseline at `49bcb4b`. The migration adds 13 [memory modules](../../../resources/prompts/memory/), 17 [skills modules](../../../resources/prompts/skills/) and three [teacher modules](../../../resources/prompts/teacher/). [Tool tests](../../../tests/test_prompts_knowledge.py) exercise native and fenced requests. The two native descriptions fell from 662 to 265 UTF-8 bytes, excluding parameter help and routing text. All 93 validation contracts remain unchanged. Repository inline prompt findings fell from 86 to 71.

| Path | Failure and recovery | Offline verification |
| --- | --- | --- |
| Persona continuity | Empty output previously risked clearing notes. An empty array means no change. A valid revision supplies a complete list of bullets and must still match the original saved target. | [General and health notes, divergent or stale input](../../../tests/test_prompts_memory_extractor.py) |
| Saved memory | An ambiguous prefix could select the first record. List and search return full IDs. Direct edits and deletions require one matching owner-local record. Bound operations check the exact approved input. | [Target isolation and unreadable stores](../../../tests/test_memory_target_safety.py) |
| Memory review | Extraction and imports produce review suggestions. A full audit requires one decision per original ID. Scheduled cleanup accepts partial decisions and preserves omitted records. Both check for changes before saving. | [Imports, malformed plans and stale writes](../../../tests/test_prompts_memory_routes.py) |
| Skill discovery | The chat preface and agent loop now format the same eligible catalog. Entries remain guarded user context, with separate source labels for each caller. | [Catalog filtering and cache refresh](../../../tests/test_prompts_skill_catalog.py) |
| Skill evaluation | Retry instructions ask for one verdict without conflicting reasoning instructions. Inconclusive or approval-blocked retries leave the stored procedure in place. A passing rewrite must still match the reviewed source. Metadata fixes cannot replace the procedure. | [Guarded scenarios, retry outcomes and publication](../../../tests/test_prompts_skills.py) |
| Teacher | Evaluation uses a short verdict. Distillation accepts a single validated draft or an explicit decline. Retrieved data cannot supply the takeover request. Saving still requires approval of the exact proposal. | [Guarded traces, invalid output and approval](../../../tests/test_prompts_teacher.py) |

Structural grade A for the migrated modules. Operational grade B pending live model evaluation. No provider token or cache measurements. The read-before-save checks detect changes during inference but do not lock out simultaneous writers. Existing deterministic duplicate cleanup still runs independently of model decisions.

## Next pass

Trace persona selection and behavioral instructions through profile composition, overrides, switching and context assembly. Check that persona-specific context stays isolated when switching profiles.
