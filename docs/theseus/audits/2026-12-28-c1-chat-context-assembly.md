# C1 audit: chat context assembly and provider payload map

Status: proposed working artifact for issue #291, campaign Slice 1 (C1). No production behavior is changed by this audit.

Pinned base: `216dc8714237988b934fe69bddb53c469aec07c8` (`fix(group): separate client detach from cancel and add reconnect replay (#281) (#282)`), branch `dev-chat-context`.

Source evidence: repository source at the pinned revision, existing tests listed below, and the reproduction text in issue #291. Private provider captures and user logs were unavailable. The fixtures under `tests/fixtures/c1/` are sanitized reconstructions, not verbatim private payloads.

## Entrypoints that assemble chat or agent context

| Entry | Location | Assembly path | Notes |
| --- | --- | --- | --- |
| Web chat (`POST /api/chat`) | `routes/chat_routes.py:2342` | `build_chat_context(...)` | History, system/preface, client runtime context, active document, memory/web options and agent-mode assembly feed the same model call. |
| Streaming chat (`POST /api/chat/stream`) | `routes/chat_routes.py:2566` | `build_chat_context(...)` and streaming agent path | Native document streaming and live events use this path. |
| Resume/stop/finish/status | `routes/chat_routes.py:5434`, `5469`, `5476`, `5487` | Runtime/session state and stored messages | Resume replays or continues an existing run; stop/finish change lifetime, not context assembly. |
| Inject context | `routes/chat_routes.py:5510` | Context injection into an active session | Adds context to subsequent turns. |
| Chat search/rewrite | `routes/chat_routes.py:5525`, `5549` | History search/rewrite requests | Uses message history; not a full agent turn. |
| Shared chat helper | `routes/chat_helpers.py:1334` (`build_chat_context`) | Volatile placement (`before_history` default, optional `before_latest_user`, helpers at `1192-1335`, placement at `1556-1563`) → context resolution (`1595-1604`) → compaction (`1607`) → trimming (`1619`) | Primary chat/agent context assembly entrypoint. |
| Agent system/context assembly | `src/agent_loop.py:14377` (`_build_system_prompt`), `14959-15002` | System prompt, runtime helpers, active document, email, skills and datetime messages | Also inserts runtime/document/skill/datetime context around the latest user message. |
| Tool result continuation | `src/agent_loop.py:15654` (`_append_tool_results`) | Appends assistant tool calls and tool results; metadata/capabilities at `15858-15870` | This is where native tool-call evidence enters the next model request. |
| Agent completion gate | `src/agent_loop.py:24911-24919` | `requirements_from_runtime_context` → evidence ledger → completion gate | Couples the route-supplied runtime context to completion requirements. |
| Group orchestration | `routes/group_routes.py:439`; `services/group/orchestrator.py:26-35`, `51` | `_peer_message_payload`, peer synchronization | Peer messages are wrapped as group payloads rather than ordinary chat history. |
| Deep Research | `src/deep_research.py:522`, `794`, `848-851`, `879-899`, `939-957`, `1022-1035`, `1945-2036`; `src/research_handler.py:362-408` | Dedicated research prompts and staged messages | Separate assembly path; see comparison below. |
| Auxiliary prompts | `src/memory.py:659`; `routes/memory/memory_routes.py:26`, `278`, `305`; `routes/history/history_routes.py:980-1025`; `routes/editor_agent_routes.py:790`; `src/background_tool_jobs.py:75`, `140`; `src/request_models.py:115` | Per-feature prompt messages | Not all route through `build_chat_context`; each feature owns its prompt text. |

## Context and injection inventory

| Source | Origin and trust | Rendered role/form | Placement | Authority and relevance | Budget/consumer |
| --- | --- | --- | --- | --- | --- |
| Base agent/system prompt and preset | Application/user preset; trusted system authority | `system` text | `_build_system_prompt` (`src/agent_loop.py:14377`); chat preset arrives through `build_context_preface` | Instructions for the turn | Model system budget; chat and agent paths. |
| Prompt-safety policy | Application constant `UNTRUSTED_CONTEXT_POLICY` (`src/prompt_security.py:8`) | `system` text appended in `build_context_preface` (`src/chat_processor.py:496`) | Usually merged with the first system message during provider payload consolidation (`src/llm_core.py:2744-2755`) | Declares untrusted sources as data, not instructions | Model context; chat preface. |
| Untrusted wrappers | `untrusted_context_message` (`src/prompt_security.py:64`) | `user` message containing `UNTRUSTED SOURCE DATA\n...\n<<<UNTRUSTED_SOURCE_DATA>>>\nSource: ...` and closing guard | Wherever a caller adds contextual data, including chat preface and agent injections | Reference data only; wrapper is not an instruction authority | Counts toward model context; all consumers. |
| Memory/context retrieval | Stored memories, retrieved snippets; user/imported data is untrusted (`src/chat_processor.py:499-558`) | Wrapped untrusted `user` context | Preface / history assembly | Background reference; may be irrelevant or stale | Context budget; chat and agent. |
| Web/research snippets | External web content; untrusted (`src/chat_processor.py:686-703`) | Wrapped untrusted `user` context | Preface | Reference data only | Context budget; chat path. |
| Current date/time | Runtime clock; trusted metadata but rendered untrusted (`_datetime_message`, `src/agent_loop.py:14541`, insertion `14959-15002`) | Wrapped untrusted `user` context | Injected near the latest user turn | Temporal reference | Context budget; agent path. |
| Skill inventory/index | Local skill catalog; skills are user-editable, so untrusted (`src/skill_catalog.py:10`, `33`; chat assembly; agent section `src/agent_loop.py:14840-14878`, security comment `14862-14876`) | Wrapped untrusted `user` context | Chat preface and agent injection can both add inventory | Discovery reference; not a trusted system instruction | Context budget; chat and agent. The agent comment explicitly says skills must not be concatenated into the trusted system role. |
| Matched skill text/procedure | Local skill modules; untrusted | Wrapped untrusted `user` context | Agent skill injection (`src/agent_loop.py:14959-15002`) | Procedural reference only; can include irrelevant procedures | Context budget; agent path. |
| Active editor document | Editor/session state; untrusted rendered context (`src/agent_loop.py:14600-14608`) | Wrapped untrusted `user` context | Injected near latest user turn | Reference for editing | Context budget; agent path. |
| Client runtime context | Browser-supplied metadata parsed by `_parse_legacy_client_runtime_context` (`routes/chat_routes.py:436`) or `_parse_client_runtime_context` (`742`), including `completion_requirements` (`199`, `599`, `626`, `633`) | Runtime system/user context helpers in `src/agent_loop.py:4432-4536`; `_client_runtime_context_message` at `4437` | Agent runtime context messages | Operational metadata and completion requirements | Model context and completion gate. Browser fields are not independently verified evidence. |
| Uploaded files | User uploads; untrusted content, metadata separate | Uploaded-files context (`src/agent_loop.py:8693`) | Agent turn context | Reference material | Context budget; agent path. |
| Email/transcript context | User mailbox/imported content; untrusted (`src/agent_loop.py:14621-14695`) | Wrapped context | Agent turn context | Reference material | Context budget; agent path. |
| Group peer message | Peer agent/group message; wrapped by orchestrator (`services/group/orchestrator.py:26-35`) | Group payload/message | Group route and peer sync | Peer communication, not chat system authority | Group conversation budget. |
| Deep Research task/stage prompts | Application templates and research state (`src/deep_research.py`) | Dedicated system/user prompts | Research stages (`src/research_handler.py:362-408`) | Research instructions and observations | Research call budget; separate from chat preface. |
| History summary/compaction | Derived conversation summary; treated as prior conversation context (`routes/chat_helpers.py:1607`) | History/system or user context depending on caller | Before trimmed history | Conversation continuity | Context budget; chat/agent history. |

## Provenance of the distrust preamble and U+2063 separators

- The distrust policy and `UNTRUSTED SOURCE DATA` wrapper are present in the inherited Odysseus line; history records `e5c99a5e` (`Odysseus v1.0`). The exact repository wording is in `src/prompt_security.py` (`UNTRUSTED_CONTEXT_POLICY` at line 8, `UNTRUSTED_CONTEXT_HEADER` at line 19, guard markers and `untrusted_context_message` at line 64).
- `_REFERENCE_CONTEXT_BOUNDARY = "\u2063"` is defined at `src/llm_core.py:2383`. `_is_untrusted_context_content` (`2360-2373`) treats text as untrusted when it starts with `UNTRUSTED SOURCE DATA\n`, contains `<<<UNTRUSTED_SOURCE_DATA>>>`, or has a content block with those markers.
- `_sanitize_llm_messages` (`src/llm_core.py:2386`) inserts an assistant message whose entire content is U+2063 between consecutive user messages when the preceding message is untrusted. Call sites include `src/llm_core.py:2742`, `3135`, and `3550`. Provider payloads then consolidate system messages into one at the start (`2744-2755`).
- History: `681cd0b8` (`Isolate untrusted context from visible user prompts (#3584)`) introduced the isolation behavior. The sanitizer is a transport-level separator, not a context contract: it does not label message provenance, deduplicate skill inventory, or prevent a genuine user question followed by untrusted injections from merging into the same provider user message.
- The reconstructed follow-up fixture demonstrates the observed failure class: a genuine question followed by an untrusted skill block becomes one user message beginning with the genuine question; remaining untrusted blocks are separated by synthetic assistant `"\u2063"` messages; the skill inventory appears twice; and the final provider message is an injected untrusted date/time block rather than the genuine question. This matches the issue's report of synthetic user messages, synthetic assistant U+2063 separators, duplicate skill inventory, an irrelevant multimodal procedure, and a trailing injected user message.

## Native tool-call ID trace for `create_document`

1. The user instruction (`create hello_world.py`) is part of chat/agent history and is transformed by `_build_system_prompt`/preface assembly.
2. The model returns a native tool call for `create_document` (schema at `src/tool_schemas.py:676`; tool-type handling at `2330`; registration at `src/agent_tools/__init__.py:62`).
3. Tool execution reaches `CreateDocumentTool.execute` (`src/agent_tools/document_tools.py:525`). It parses the command content, creates `Document` and `DocumentVersion` rows through the database session, calls `set_active_document(doc_id)`, and returns a dict with `action`, `doc_id`, `title`, `language`, `content`, `version`, and `source_doc_id`. It does not perform a workspace file mutation through the file-edit tools.
4. The runtime records an `ActionReceipt` (`src/agent_runtime/journal.py:17-32`) via `record_action` (`240`). `ActionJournal.evidence_events` (`135-143`) exposes the tool event and receipt into model metrics (`metrics["evidence_events"]`, `src/agent_loop.py:38352`) and into the completion ledger.
5. `EvidenceLedger.from_tool_events` (`src/agent_evidence.py:787`) consumes the event. `_explicit_tool_paths` (`509`) covers only workspace mutation tools such as `write_file`, `edit_file`, and `apply_patch`; `command_has_mutation_effect` (`623`) classifies command effects. A successful `create_document` therefore yields a completed operation but no `ARTIFACT_MUTATION` event (`ARTIFACT_MUTATION` at line 56).
6. Completion requirements enter at `routes/chat_routes.py` from `client_runtime_context`. `requirements_from_runtime_context` (`src/agent_evidence.py:425`) uses the supplied `completion_requirements` mapping as authoritative when it is a mapping; an empty mapping (`{"required_artifacts": [], ...}`) does not fall back to `infer_completion_requirements` (line 322). With `None` context, inference extracts `hello_world.py` from the instruction.
7. The completion gate runs at `src/agent_loop.py:24911-24919`. The post-tool native document branch (`36238-36253`, deterministic terminal branch `36531`) can finish tool-only turns without another model inference call. In the failing case, the model prose asserts creation, but the gate finds no matching artifact mutation:
   - With empty browser-supplied requirements: `requirements` are empty, decision is `UNVERIFIED` (`can_complete=True`, reason `no declared artifact or executable verifier was available`), and `_completion_answer` (`src/agent_runtime/completion.py:173`) emits the unsupported-claim notice while preserving the completed-operation fact.
   - With no runtime context: inference requires `hello_world.py`; the decision is `BLOCKED` (reason `required artifacts lack successful mutation evidence`), and the answer is `The task is incomplete: required artifacts lack successful mutation evidence. Missing artifacts: hello_world.py.`

Observed distinction:
- **Tool-only success:** the tool ran and the editor/UI saved the document; the receipt exists and `create_document` is a completed operation.
- **Empty completion contract:** browser-supplied `completion_requirements: {}` suppresses artifact inference and declares no required artifact or verifier.
- **Failed tool:** a nonzero/error receipt does not count as a successful operation or mutation and follows the existing failure/retry paths.

The issue's quoted notice matches the first case; its trailing sentence `Completed this turn: create_document.` appears when the receipt has an `action_id` and may have been truncated in the report. The fixture records both the observed prefix and the reconstruction note.

## Deep Research comparison

Deep Research does not call `routes.chat_helpers.build_chat_context`; it builds dedicated system/task prompts and stage messages in `src/deep_research.py` (`522`, `794`, `848-851`, `879-899`, `939-957`, `1022-1035`, `1945-2036`) and runs them through `src/research_handler.py` (`362-408`). Consequently, the mapped Deep Research path does not inherit the chat preface's skill/active-document/client-runtime injection pipeline, the U+2063 synthetic separator mechanism, or the agent completion gate. This is a comparison of current wiring, not a request to change Deep Research in Slice 1.

## Contract gaps and proposed follow-up (not implemented here)

- `completion_requirements` needs an explicit distinction between “not supplied” and “supplied as empty”; the browser sending an empty mapping currently overrides inference and turns an artifact-producing request into an unverified/no-obligation turn.
- `create_document` creates durable editor documents, but the evidence model only recognizes workspace file-tool mutations as `ARTIFACT_MUTATION`. A document save and the completion gate need one shared, typed artifact-mutation contract (or an explicit document-artifact evidence kind).
- A tool-only terminal path can return without a model continuation while the visible response is filtered independently of the saved document state; the turn's completion contract, evidence ledger and editor state must agree on the same artifact identity.
- Context assembly currently represents trusted instructions, untrusted references, and synthetic separators as ordinary system/user/assistant messages. There is no single provenance-bearing message contract; duplicate skill inventory and user/untrusted merging are observable consequences.
- The chat, group, Deep Research and auxiliary prompt paths are separate contracts; only chat/agent currently share the chat helper and completion gate.

## Pinned fixtures and checks

### Slice 4 correction to the reconstructed receipt

The original fixture's successful `exit_code: 0` was a hypothetical normalized event, not a captured dispatcher receipt. At the pinned base, `CreateDocumentTool.execute` returned document fields after commit without an exit code; the journal required an integer exit code for an authoritative success. A temporary-database test reproduced that discrepancy through the native-call parser, dispatcher and journal. The Slice 4 work adds a producer success code and records the committed editor document's ID, title, version, action, execution and native call identity separately from filesystem mutation evidence. A document title is not evidence that a workspace file exists. The original fixture stays a negative case because it has no document receipt; it does not demonstrate a live provider trace.

Fixtures (sanitized reconstructions, no private data):

- `tests/fixtures/c1/native_tool_only_create_document.json` — native `create_document` receipt with empty `client_runtime_context.completion_requirements`, exact current notice, and alternate inferred-requirements result.
- `tests/fixtures/c1/follow_up_context_provider_payload.json` — assembled and provider-role payload with duplicate skill inventory, unrelated multimodal procedure, synthetic U+2063 assistant messages, merged genuine/untrusted first user message, and trailing injected date/time message.

Characterization tests:

- `tests/test_c1_chat_context_assembly.py` uses the real `requirements_from_runtime_context`, `EvidenceLedger.from_tool_events`, `completion_answer`, `_sanitize_llm_messages`, and provider system-message consolidation. Both tests pass on the pinned base and pin the observed failing behavior; repair slices should update them to the desired contract.

Verification performed while preparing this artifact:

- `python scripts/rules_for.py docs/theseus/audits/2026-12-28-c1-chat-context-assembly.md tests/fixtures/c1/*.json tests/test_c1_chat_context_assembly.py` — engineering guards required for the test file; acceptance and durable-work topic rules apply.
- `python scripts/check_rules.py` — `OK`.
- `PYTHONPATH=/tmp/pydeps:$PWD python -m pytest tests/test_c1_chat_context_assembly.py -q` — `2 passed` using locally installed test dependencies in `/tmp/pydeps` (the repository has no `./venv` checkout here; system Python lacks pytest/httpx).

## Remaining work and risks

- Private original provider payloads were not available; ordering and wording beyond the issue report are reconstructed from the pinned source and explicitly marked in the fixtures.
- Line references are pinned to base `216dc871` and will drift after repair slices.
- Slice 1 intentionally does not change any route, prompt, sanitizer, tool, or completion-gate behavior.
- Next slices need owner/campaign decisions on the completion-requirements presence semantics, document-artifact evidence, terminal continuation behavior, and the shared provenance-aware context contract.
