# Skill discovery experiment (#291)

Status: **reverted**, not an implemented mitigation.

A candidate deferred semantic-only skill procedures to `manage_skills` when
the skill appeared in the catalog and the routed tool set. Independent review
found that later policy, delegated-credential and provider-surface filtering can
remove the actual `manage_skills` offering. The procedure could therefore become
unavailable. The candidate was reverted to preserve existing behavior. The
lexical and semantic matcher still admits potential irrelevant procedures;
greeting, document and follow-up relevance need further work. A future change
must prove availability against the final permitted tool surface, account for
textual and native transports and fallbacks, and preserve explicitly selected
skills and permission checks.
