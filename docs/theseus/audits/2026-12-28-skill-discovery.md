# Skill discovery and automatic procedures (#291)

The native skill matcher already combines lexical and semantic scores. A semantic
score can surface a useful paraphrase, but can also nominate an unrelated skill
for a short follow-up. The agent now treats a semantic-only match as a discovery
candidate when that exact skill is in the supplied catalog and `manage_skills`
is available. The model can view the procedure on demand; no extra inference or
tool call is imposed on an ordinary turn. Lexically matched procedures and
explicitly activated eligible skills continue to be supplied directly, within
the existing count and authorization limits. When the skill is absent from the
catalog or discovery is unavailable or disabled, automatic procedure selection
falls back to the earlier behavior rather than silently hiding the skill.

This is a bounded mitigation, not proof that semantic relevance is perfect:
lexical matches can also be unrelated, and the fallback can still inject a
semantic false positive. A useful semantic-only match may now require an
on-demand view. The deterministic tests cover greeting, document-creation and
classifier-follow-up inputs with a simulated semantic false positive, explicit
selection, lexical matching, catalog absence and disabled discovery. They do
not measure actual embedding quality or show that a live model chooses to view
a relevant skill. Configuration and tool permissions remain authoritative.
