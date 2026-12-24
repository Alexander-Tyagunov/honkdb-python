# Changelog

## Unreleased

- The first version of the client: a normal and an async interface for queries, writes, files, the history and backups.
- `edit` changes a record without the loss of another program's change. `write` takes `expected`, and
  `RecordChangedError` tells that the record is another one now.
- `write` and `dry_run` refuse a change whose `expected` is empty or not a dictionary, and send nothing.
- `write_keys` is a new option, and it is off without a value. The client then sends a write again after a lost answer,
  with the same key, and the server saves it one time. `replayed` in the result tells that the answer came again.
- After Ctrl+C during a write that was already sent, the `KeyboardInterrupt` has the note `write: unknown_outcome`.
