# Library upload folders

Files uploaded to the library are in `data/personal_uploads/<account ID>/`. The
ID is the account's permanent `id` in `data/auth.json`, so renaming an account
moves nothing. Uploads made with sign-in turned off are in
`data/personal_uploads/local/`.

## The move from the old folders

Folders used to be named after the username without accents and characters of
other scripts. "josé" and "jose" shared a folder, and so did all names without
Latin letters. At the first start on this version, Theseus moves the files:

- A file goes to the account that its passages in the search index name.
- A file without passages, such as a scan with no readable text, goes to the
  account the folder is named after, if only one account can have used it.
- Any other file stays where it is, and a warning in the log gives the number.

Nothing is deleted or overwritten. An interrupted move is finished at the next
start. ChromaDB must be running. If it is not, the files wait in the old
folders, stay searchable, and are moved at the next start or library upload.

## Files that were left in place

The admin library list shows these as `unassigned/<old folder>/<file>`. They
have no passages of their own, or passages of more than one account or of an
account that no longer exists. Often they are second copies of a file that was
uploaded twice. Theseus does not guess, because a wrong guess would give one
person's file to another.

If you know whose a file is, have that person upload it again, then delete the
old copy from `data/personal_uploads/<old folder>/` on the server. The files
are deleted with the last account they can belong to.

`data/library_folders.json` records which accounts each old folder can belong
to. Keep it as long as it exists, and include it in backups.
