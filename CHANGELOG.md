# Changelog

## Unreleased

- The first version of the client: a normal and an async interface for queries, writes, files, the history and backups.
- `edit` changes a record without the loss of another program's change. `write` takes `expected`, and
  `RecordChangedError` tells that the record is another one now.
- `write` and `dry_run` refuse a change whose `expected` is empty or not a dictionary, and send nothing.
- `write_keys` is a new option, and it is off without a value. The client then sends a write again after a lost answer,
  with the same key, and the server saves it one time. `replayed` in the result tells that the answer came again.
- After Ctrl+C during a write that was already sent, the `KeyboardInterrupt` has the note `write: unknown_outcome`. An
  error that your own function for a signal raises has it too. A `ValueError` or a `TypeError` from it can become an
  error of this package, as the guide describes. An error of this package from such a function becomes the cause of an
  `UnknownOutcomeError`.
- `Client` uses no lock. After an error from your own function for a signal, at any moment, the next call still works.
  Such a function can also use the same client.
- After `os.fork` during a call, only the first process goes on with it. The copy uses none of its connections.
- A new client raises a `ConfigError` on free-threaded Python, which it does not support.
- Before each request, the client looks at two clocks of its computer. When one of them says that the time of the call
  is over, for example after the computer slept, it sends nothing and gives a `RequestTimeout`.
- An answer with too many values, lists and objects, or bytes for the client has the code `answer_too_large`, and the
  text names the limit and what helps. Before, the code was `too_many_values` or `invalid_answer`. After a write, it is
  the `reason` of the `UnknownOutcomeError`.
- An answer can have 131 levels of lists and objects, which is the most that LobsterDB sends. Before, the client
  refused an answer with a very deep value in a `json` field.
- The check of an answer before the parser needs time and memory that grow evenly with the size of the answer, for any
  bytes. The time limit of the call also ends this check, and `AsyncClient` does other work between its steps.
- A whole number in an answer can have 1,000 digits, as in LobsterDB.
- The client reads the code and the message of an error only when the answer has at most 256 KiB. The errors of
  LobsterDB are much shorter.
