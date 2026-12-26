---
title: Rule documents and the rules index
when: Before adding or changing a rule document, or the rules lookup script.
paths:
  - docs/theseus/rules/**
  - scripts/rules_for.py
---

# Rule documents and the rules index

Each rule document in `docs/theseus/rules/` starts with front matter that
says when to read it and which paths it governs:

```markdown
---
title: Short title
when: One line: the change that should make you read this.
paths:
  - routes/**/*.py
  - app.py
---
```

Globs are relative to the repository root. `*` matches within one path
segment, `**` matches any number of segments, `?` matches one character.
Use `paths: []` for a topic rule that no path can select; the index then
lists it under "Topic rules" and the reader decides from `when`.

`docs/theseus/rules/INDEX.md` is generated; do not edit it by hand:

```bash
python scripts/rules_for.py routes/auth_routes.py tests/test_x.py  # rules to read
python scripts/rules_for.py --write-index                          # regenerate
python scripts/rules_for.py --check                                # CI check
```

`--check` fails when the index is stale, when a rule document has no valid
front matter, or when a glob matches no tracked file (a dead glob means a
rule silently stopped applying). Add new rules as documents here; do not add
entries to `AGENTS.md`. The exception is a rule that every task must follow
and that no path can select, such as
[durable work](durable-work.md), [who may merge](campaigns.md) or
[what counts as evidence](acceptance.md): `AGENTS.md` states it briefly and links to
the document here, which holds the details.
