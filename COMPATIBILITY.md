# Compatibility

The client is for version 1 of the HTTP API of LobsterDB. The tests use a server of the commit
`f64fd026909e30c5711dd6b1e92c1af4191413b7594e523552e15187ab6cf766`, on macOS on a Mac with an Apple processor.

| Version | All tests with this code |
| --- | --- |
| Python 3.11.3 | pass |
| Python 3.12.7 | pass |
| Python 3.13.5 | pass |
| Python 3.14.3 | pass |
| Python 3.15.2 | pass |

## Not supported

- Free-threaded Python, because the client relies on the global lock. A new client then raises a `ConfigError` with the
  code `free_threaded`. With `PYTHON_GIL=1`, that build has the lock, but the tests did not run on it.

## Not tested

- Some of the conformance cases of LobsterDB in `conformance`. The client has no way to send them, such as one with a
  damaged request. The test prints how many it leaves out, and why.
- Linux and Windows.
- A server of another commit of LobsterDB. One without `Lobster-Request-Check` does not work, because the client refuses
  its answers. One without `add_fields` refuses this operation and an upload with `expected`, saves nothing then, and
  tells no hash of a file. One without the renames refuses them and saves nothing.
- Other implementations of Python, such as PyPy.
