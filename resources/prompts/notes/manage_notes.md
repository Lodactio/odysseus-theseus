---
id: notes.manage_notes
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```manage_notes
{"action": "add", "title": "Packing", "note_type": "checklist", "checklist_items": [{"text": "Charger", "done": false}]}
```

### Note operations

* {{contract}}
* Use `list` with optional `label` or `archived`, or `search` with `query`. Use the full returned `id` with `view` or a change.
* Use `add` with a title and either `content` for prose or structured items for a checklist.
  * For a one-off reminder, pair the title with `due_date` such as “tomorrow at 9am” in the user's time zone. Ask if the time is unclear. Keep event alarms on the event.
* Use `update` to change fields such as `archived`. A new `checklist_items` array replaces the entire list. Preserve remaining items and their checked states.
  * For `toggle_item`, copy the zero-based `index` and `body_revision` from `view`. Set `done` explicitly. On conflict, read again and verify the item.
* For partial prose edits use `append` with `content`, `replace_text` with a unique `find` and `replace`, or `section_edit` with the returned `heading` and requested `mode`.
* `delete` moves a note to Trash. Use `restore` with its ID to bring it back.
