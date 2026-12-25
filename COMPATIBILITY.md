# Compatibility

The client is for version 1 of the HTTP API of LobsterDB. The tests use a server of the commit
`ce315873711b0bd667dfb547d84c36c5141f3409703c345561d63214a71f82ae`, on macOS on a Mac with an Apple processor.

| Version | All tests with this code |
| --- | --- |
| Python 3.11.3 | not run yet |
| Python 3.12.7 | not run yet |
| Python 3.13.5 | not run yet |
| Python 3.14.3 | not run yet |
| Python 3.15.2 | not run yet |

## Not supported

- Free-threaded Python, because the client relies on the global lock. A new client then raises a `ConfigError` with the
  code `free_threaded`. With `PYTHON_GIL=1`, that build has the lock, but the tests did not run on it.

## Not tested

- Some of the conformance cases of LobsterDB in `conformance`. The client has no way to send them, such as one with a
  damaged request. The test prints how many it leaves out, and why.
- Linux and Windows.
- A server of another commit of LobsterDB. An older one does not support `Lobster-Request-Check`, and the client refuses
  its answers.
- Other implementations of Python, such as PyPy.
