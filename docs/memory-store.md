# Memory store

Saved memories are in the main database, in the table `memory_items`. They used
to be in `data/memory.json`.

## The move from memory.json

At the first start on this version, Theseus copies every memory from the file
into the database. IDs, dates, pins, use counts, categories and sources stay as
they were. The move is one transaction: if it is interrupted, the next start
does all of it, and starting again after it finished changes nothing.

If `memory.json` cannot be read, Theseus stops at startup, says so in the log
and leaves the file alone. Repair the file, or move it away to start without
its memories.

The file stays as a backup and is not used again. When a memory or an account
is deleted, its entries are removed from the file too. You can delete the file
once you are happy with the result.

A few things to know:

- A memory belongs to the permanent ID of an account, in `data/auth.json`. Back
  up that file together with the database.
- A memory without an owner goes to the first administrator, as before. With
  sign-in turned off, the one user sees every memory.
- Going back to an older version means going back to the file: memories added or
  changed since are only in the database.
- What a persona remembers is part of the persona, in `data/presets.json`, and
  did not move.

## Memories that no account has

A memory can carry the name of an account that no longer exists, or that was
never one. Theseus keeps it, and does not guess whose it is. While sign-in is on
nobody sees it, and a new account with that name does not get it. An
administrator can give such memories to an account on the server:

```bash
./venv/bin/python scripts/odysseus-memory unassigned
./venv/bin/python scripts/odysseus-memory assign OLD_NAME USERNAME
```

The first command lists the names and how many memories each has. Use `""` as
`OLD_NAME` for memories without a name.

## History

Tidying used to replace memories with nothing to bring back. Now a memory that
is tidied away or edited can be brought back: open Memory and choose **Past**.
A memory you bring back is left alone by later tidying.

- Deleting a memory deletes its text, its history and its search entry. Only its
  ID stays, in the list of changes that the search index follows.
- History is kept without a limit unless you set one under Memory > Settings >
  Memory History, by number or by age.
- An edit only says that the text changed. The API records a change in the world
  (`kind=transition`, with a date in `since` if known) or a correction
  (`kind=correction`) when the caller says so.
- Automatic extraction can add memories, but does not change what a person wrote.

## Search index

The index in ChromaDB is made from the store and can be rebuilt from it at any
time. It holds no text. The database itself notes every change, so the index
learns about an edit from any part of Theseus, also after a crash. Both are
compared completely at startup, and then every `memory_index_compare_hours`.

When ChromaDB or the embedding model is out of reach, memories are still found
by their words, and the reply records that the index was missing. The search
catches up by itself when they are back.
