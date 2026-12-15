# Theseus architecture

## Current evidence and baseline

The fork began at upstream `dev` commit [0c0309a](https://github.com/Lodactio/odysseus-theseus/tree/0c0309a147b96bdae32bd158464147be22be5c75). The original [Phase 0 reconnaissance](validation/upstream-main-9d0d372/RECONNAISSANCE.md) examined upstream `main` at `9d0d3720f4ca181d87bef94da826d730acc6d483`. GitHub's compare endpoint reports the fork base is 499 commits ahead and zero behind that revision. The old graph, test counts and timing measurements are historical evidence only.

### Verified source anchors on the fork

Static inspection at `93d086df06b5f7958b01a1f437cf6f18520556fb` confirms:

- `routes/chat_routes.py` (5,552 lines in the retrieved file, including final blank line) owns request parsing and per-turn agent budget selection; `_effective_agent_rounds` and `_effective_native_output_tokens` remain in the route.
- `routes/auth_routes.py` clamps settings writes; `src/settings.py` owns defaults; `src/agent_tools/__init__.py` exports the default agent round limit. These independently encode matching round-budget values.
- `src/agent_runtime/` already contains authority, identity, resources, binding, effects, journal, completion, context resolution and runtime selection modules, plus local-model, owned-resource, path, process and remote-resource modules. Reuse upstream contracts rather than creating parallel abstractions.
- `src/agent_runtime/__init__.py` is a docstring-only module at the inspected revision. A dependency-free policy module can be added under that package without introducing an eager import chain through its initializer.
- The existing native and compact route-selection seam remains referenced by `routes/chat_routes.py`. Full caller inventory and execution characterization must be refreshed against the fork base.

## Target architecture

See [EXECUTION_PLAN.md](EXECUTION_PLAN.md). Proposed boundaries are not evidence that those boundaries exist today.

## Open Phase 0 qualification

The complete checkout and dependency-backed runtime were not available in this chat: the attempted Git remote query failed DNS resolution. GitHub API source reads and comparison remain available. Re-run dependency inventory, current test baseline, route/event characterization and performance checks on a checkout of the actual fork before accepting behavioral-parity claims. Do not relabel upstream-main results as fork results.

Architectural decisions are retained in [decisions/](decisions/).
