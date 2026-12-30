# Context serialization: Slice 2 working design

Status: **proposed and in progress**, issue [#291](https://github.com/Lodactio/odysseus-theseus/issues/291). This is not an accepted contract or evidence of completion. The Slice 1 source audit is `2026-12-28-c1-chat-context-assembly.md`.

## Boundaries

Authoritative artifacts retain their actual author, kind, content, provenance, instructional authority and association to a turn or execution. Context selection chooses artifacts for one objective without changing those artifacts. Rendering marks server-origin material explicitly, beneath its associated input or execution result. Provider-specific conversion operates on disposable rendered copies, then transport sends them. A provider role is a wire representation, not the full semantic identity of an artifact. Auxiliary inference is a server task and need not be a conversation.

For ordinary chat, selected context must not become a separate purported user or assistant turn. Tool results and image evidence must remain causally after their corresponding native call, with IDs and image content preserved. Formatting that cannot preserve the request must produce an explicit incompatibility. A provider's required post-processing may consolidate compatible consecutive messages or represent system instructions differently only in a disposable request; it must not alter stored artifacts or change their authority.

## Necessary work and dependencies

- Identify server context at production, retain source and trust metadata through compaction and rendering, and test real normal, compact, group, regeneration and continuation paths. Review verification, execution authority and memory consumers before changing shared roles or evidence.
- Treat tool output and visual evidence as execution-associated material rather than moving them before the call. Preserve multi-call batches and test provider-specific image and tool support.
- Distinguish server-authored auxiliary task objectives, genuinely authored inputs and source evidence. Existing `PromptSlot.role` values do not make this distinction. An explicit auxiliary request mode can describe task input without inventing a conversational user; callers must opt in and retain provenance. A provider user field used as an input channel must not become an authoritative conversation record. Validate system-only and source-only requests on each supported adapter.
- Record the emitted provider payload and do not let test providers filter out malformed trailing injections. The existing context recorder must match escaped injected material against actual wire content.

Scope is limited to the approved campaign: no storage migration, authorization expansion, user-interface redesign or automatic `dev` promotion. Configuration authority belongs to Slice 3; receipt and continuation diagnosis belongs to Slice 4. The inspector and model comparisons belong to later slices, but should eventually show artifacts, selection, rendered prompt and final payload separately.

## Future provider profile extension

Provider post-processing needs an explicit, versionable capability profile selected by model, endpoint and harness, with overrides and unknown capability handling owned in one place. It may describe required role alternation, system representation, native tool and multimodal input support, and formatting rules. It must operate after rendering and before transport, preserve semantic associations and security boundaries, and reject unsupported shapes rather than fabricate dialogue or silently discard content. A profile UI or inferred hardware/model limits are not part of this slice. Until this extension is implemented and validated, no provider capability should be inferred merely from this document.

## Current evidence and remaining work

Independent review of `98b68527` found that an authored or tool message
could imitate the exact server-injection delimiter; context between a native
call and its result was moved after the result; an empty assistant message
and some Responses content blocks could be silently dropped; and system
consolidation could move an in-conversation system message to the front.
The candidate reports unsupported shapes as incompatible rather than changing
their order or content. This includes legitimate quotations of the reserved
delimiter, which are currently rejected: a future provider profile must
support an unambiguous representation before those requests can be accepted.
Delimiter rejection does not prevent semantically similar instructions, and
authorization remains enforced by software. A subsequent independent review
of the revised commit is still required.

The implementation under review uses typed source messages and an explicit auxiliary task input, renders tagged context on disposable messages, and rejects unsupported tool or image shapes. The provider, authority and context regression run passed 939 tests; a separate group, continuation and live-context run passed 154 tests. The broader changed-file run had 859 passes and two fallback-routing test failures caused by an internal route marker; both cases passed after the test checked the sanitized provider input. Targeted security, search and verifier tests passed 160 cases. These results use a temporary Python 3.14 environment and do not substitute for independent validation on the final commit or a live Gemma/KoboldCpp comparison. Browser tests requiring Playwright were not run successfully.

Current-turn contexts placed immediately before a user turn now carry an
explicit following-user association in the agent, volatile chat and preview
paths; a missing or intervening anchor is rejected. Tool visual evidence is
attached to its specific native call result, including multi-call batches, and
an editor refresh is recorded after its modifying tool result rather than
rewriting the earlier editor snapshot. These fixes address reproduced cases,
not a complete audit of associations from every producer. Other legacy context
still uses positional association and requires further review.

Agent recovery can add a later system control during a turn. OpenAI-compatible
and native Ollama request shaping retains that message in place and consolidates
only the initial system prefix. Anthropic and Responses adapters currently
reject late system controls explicitly because their existing representation
cannot preserve that ordering. A synthetic local KoboldCpp probe accepted the
shape with HTTP 200; it did not establish final-answer instruction adherence.
Actual model/endpoint support and failover behavior still require validation.

Configuration authority and removal of the blanket preamble remain Slice 3; execution receipt and continuation diagnosis remain Slice 4. Relevance and discovery, the owner-scoped inspector, cross-model evaluation, and combined independent validation remain later campaign work. The source audit's native tool-only failure characterization remains a characterization until Slice 4 changes it. No promotion to `dev` is implied.

## Slice 3 working scope

Chat assembly should not add the blanket policy that explicitly overrides the selected preset and treats all skill text as non-instructional. External source wrappers and their delimiter protections remain in use. The skill catalog stays guarded reference data; procedures that pass the existing eligibility and selection checks are separately identified as task-scoped guidance. Their `skills` source and existing untrusted tool-gate metadata remain unchanged so this rendering change creates no new operation grant. Prompt wording cannot authorize an action; software admission, owner scope, approvals and revocation still decide. Auxiliary transport roles describe a request channel and do not assert the authorship of stored conversational artifacts.

This is an implementation-in-progress description, not a claim that #278's independent shared-contract review or C4/C5 is complete. Existing controls and adversarial cases must be checked on the resulting commit; no changes to the security campaign's branch or policy are in scope.

Local evidence so far: the targeted skill, scheduler and authority run passed 337 tests. An expanded prompt/context run exited 1 with 520 passes and two tests that still looked for the previous role and combined skill wrapper; the affected agent cases passed after their assertions were adapted to the typed source and separate scoped procedure. A malicious procedure test checks delimiter escaping and the same denied tool decision as before. `check_rules.py` passed. These are local tests on Python 3.14, not independent acceptance or a live-model evaluation.

The same conflict was independently found in interactive and background email
reply drafting. The candidate treats the caller-selected writing styles as
scoped style guidance, while preserving the prior untrusted tool-gate metadata.
Incoming mail, contacts, correspondence and mailbox data remain guarded source
material. The reply builder no longer adds the blanket preset-overriding
policy; other prompt builders keep their existing default. The email tests
compare the software gate with the earlier guarded-style representation and
exercise hostile source and style content. This does not establish #278
shared-contract acceptance, and email sending permissions are unchanged.
