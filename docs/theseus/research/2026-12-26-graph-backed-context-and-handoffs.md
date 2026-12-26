# Graph-backed context assembly and handoffs

Research for [#65](https://github.com/Lodactio/odysseus-theseus/issues/65), 26 December 2026, on `dev` at `6f91965c`. No code changes. No real model was run, so nothing here shows that any strategy completes tasks better than another.

Code graphs are [#64](https://github.com/Lodactio/odysseus-theseus/issues/64) ([PR #194](https://github.com/Lodactio/odysseus-theseus/pull/194)). Rotating model sessions is [#66](https://github.com/Lodactio/odysseus-theseus/issues/66). This note does not repeat either.

## Recommendation

- **Keep the order of work in [record 0005](../decisions/0005-context-assembly-contract.md).** It already covers most of what #65 asks for.
- **Do not add a graph database.** Keep typed stores and add one table of links, as [record 0006](../decisions/0006-information-contract.md) decision 12 describes. Follow links only from required items.
- **Before anything calls the handoff builder, give it pinned requirements.** Today a constraint stated in the middle of a long chat is left out of the note.
- **Test retention before testing models.** Which required facts survive each strategy can be measured without model cost.

## What exists

| Part | State |
| --- | --- |
| Context manifest: what each request held and left out (0005 step 1) | Built (`src/context/`) |
| References, versions, eligibility (0006) | Types built; memories use them |
| Links between items (0006 decision 12) | Designed. No table or code found in `src/information/` or `core/database.py` |
| Deterministic handoff note (`src/harness/handoff.py`, [record 0002](../decisions/0002-transcript-and-handoff.md)) | Built, with settings. No caller outside `src/harness/` |
| Compaction | A model summarizes the older half. It reads 2,000 characters of each message and writes at most 1,024 tokens, both fixed in code. The stored transcript is kept |
| Deep research checkpoint (`DeepResearcher.checkpoint_state`) | Structured state (findings, queries, URLs read), a natural first input for 0005 step 6 |

## The handoff note drops mid-conversation requirements

`build_handoff` keeps the first user request and then the newest records that fit. A test transcript had one constraint from the user after 100 exchanges, followed by 300 more:

| Target window | Note budget (tokens) | Records kept | Records left out | Constraint in the note |
| --- | --- | --- | --- | --- |
| 8,000 | 2,400 | 8 | 794 | No |
| 32,000 | 9,600 | 36 | 766 | No |
| 128,000 | 38,400 | 142 | 660 | No |
| 1,000,000 | 100,000 | 370 | 432 | No |

This is the designed behavior, not a fault, and nothing calls the builder today. It matters at 0005 step 6. A history tool does not fully cover it, because a model cannot search for a constraint it does not know exists.

## Outside evidence

These are recent preprints; I read their abstracts only. Their tasks differ from Theseus.

| Finding | Source |
| --- | --- |
| Model summaries kept at most 16.0% of recurring details; mechanical extraction kept 79.1% | [Compact-Bench](https://arxiv.org/abs/2610.31710) |
| A short state plus evidence that can be brought back raised first-try success from 80.0% to 86.9% on 150 coding tasks | [Semantic Context Handoff](https://arxiv.org/abs/2611.24357) |
| With a searchable record, four models scored 81-94% on questions about earlier work, against 22-35% with the compacted context alone. Without an instruction to search, agents often did not | [You Don't Need Long Context](https://arxiv.org/abs/2611.39334) |
| Handoffs can keep a blocker visible while losing its force as a blocker | [Handoff erosion](https://arxiv.org/abs/2608.24569) |
| Quoted requirement lists protect transfer between agents, but a poisoned extraction step defeats them | [Requirement integrity](https://arxiv.org/abs/2611.07483) |
| No handoff format held up across task sets. One agent reading the whole request was cheapest and never dominated | [Preregistered handoff tests](https://arxiv.org/abs/2612.04274) |
| An extraction-based knowledge graph did worse than flat vector search (token F1 0.417 against 0.468), most on recalling earlier assistant turns | [Selective forgetting](https://arxiv.org/abs/2608.28978) |
| Many differences between memory designs come from basic settings, not graph structure | [Does Memory Need Graphs?](https://arxiv.org/abs/2601.01280) |

I found no controlled comparison of all six strategies #65 lists.

## Graph options

| Option | Licence (PyPI) | Needs | Verdict |
| --- | --- | --- | --- |
| Links table in the main database | Theseus's own | Nothing new | **Adopt** when the first source needs it |
| [Graphiti](https://pypi.org/project/graphiti-core/) | Apache-2.0 | Neo4j or another graph server, and model extraction | Inspiration: validity times on facts, which 0006 already takes |
| [GraphRAG](https://pypi.org/project/graphrag/) | MIT | Model-built index over a corpus | Skip for chat and tasks |
| [LightRAG](https://pypi.org/project/lightrag-hku/) | MIT | Model extraction, its own vector and graph stores | Skip; revisit for large research libraries |
| [Cognee](https://pypi.org/project/cognee/), [Mem0](https://pypi.org/project/mem0ai/) | Apache-2.0 | Their own memory stores | Skip: a second owner of information Theseus already stores |

I compared packaging metadata and design, not running systems.

## Proposed links table

One row per link, using the kinds in 0006:

| Column | Meaning |
| --- | --- |
| `kind` | `derived_from`, `supports`, `contradicts`, `about` or `replaces` |
| `from_kind`, `from_id`, `from_version` | One end, as an `ItemRef` |
| `to_kind`, `to_id`, `to_version` | The other end |
| `on_change` | `remake`, `review` or `none` |
| `writer` | `software`, `person` or `model`. A model link is a claim and cannot be `replaces` |
| `owner` | Account ID |

Expansion starts at required items and runs to a depth that is a setting. Both ends pass the eligibility filter before a link is followed. A link whose version no longer matches is shown as out of date, never silently followed. The manifest trace records the links followed. Code links stay in the repository graph (step 7).

Start with links software can write without guessing: a summary to its messages (`derived_from`), a research finding to its page (`supports`), a note or artifact to the item it was made from.

## Proposed handoff contract

Three parts, in this order:

1. **Pinned.** Objective, acceptance criteria and standing constraints, each an `ItemRef` with its exact quoted text. Never trimmed. If they do not fit, stop and say so (0005 decision 6).
2. **Record.** What `build_handoff` produces today: work ledger, fitted replay, gap markers.
3. **Claims.** Findings, reasons, open questions and next steps written by the outgoing model. Each links to evidence or says `unverified`. Absent after a crash.

Example of parts 1 and 3:

```text
Pinned
- objective [message m12]: "Refactor the exporter."
- constraint [message m101]: "the CSV column order must not change."
Claims (written by the previous model)
- The column order is set in one place [evidence: tool result t88].
- The tests cover the header row (unverified).
```

Who pins is the open design question. A person can pin a message. A model can propose a pin, and software accepts it only when the quote occurs verbatim in a user's message. That check stops invented requirements but not missed ones. Approvals are never pinned or carried (0002).

## Proof of concept and evaluation

**First, retention without a model.** Take fixed transcripts with marked facts: an early requirement, a mid-conversation constraint, a later correction, a failed attempt, an exact value from a tool result and a blocker. Build the request under full history, trimming, handoff, handoff with pins, and retrieval over links. Report which facts each request holds, its size, and build time. Corrections must appear without the superseded statement presented as current. Manifests from step 1 give the record of what was sent.

**Then tasks with a model,** adding rolling summaries. Use a fixed set of past Theseus bugs with held-out tests, at pinned revisions and one model and settings per comparison, repeated runs. Measure success, input, cached and output tokens, latency, repeated tool calls, constraint violations and recall of evidence. Write the pass marks first. This costs real money and needs the owner's go-ahead.

Also test: a stale link, two sources that contradict each other, a deleted artifact, an item another account owns, and a switch of provider mid-task.

## Phases

| 0005 step | Add from this research |
| --- | --- |
| 2, one budget and trimmer | Required items include pinned constraints |
| 4, more sources and summary tree | The links table, with `derived_from` for summaries |
| 6, handoffs and fresh contexts | The three-part contract and the retention test |
| 7, repository graph | As #64 recommends |

## Risks and open questions

- Pins can go stale. A correction needs to replace the pin, not sit beside it.
- A model-written link or claim can carry injected text forward. It stays marked as untrusted and as a claim.
- Parallel branches, hot-seat agents, roleplay knowledge (what each character saw) and recovery after a provider's allowance runs out were not investigated beyond what 0005 and #66 say.
- Should pins be a person's action only, or may a model propose them?
