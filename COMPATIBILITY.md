# Compatibility

The client is for version 1 of the HTTP API of LobsterDB. The tests use a server of the commit
`53f76d83ab85d01c16a49db8d714403e9bb116c5e588160e3fbdf5682c4ffc3b`, on macOS on a Mac with an Apple processor.

| Version | All tests with this code |
| --- | --- |
| Python 3.11 | not run yet |
| Python 3.12 | not run yet |
| Python 3.13 | not run yet |
| Python 3.14 | not run yet |
| Python 3.15 | not run yet |

## Not tested

- Some of the conformance cases of LobsterDB in `conformance`. The client has no way to send them, such as one with a
  damaged request. The test prints how many it leaves out, and why.
- Linux and Windows.
- A server of another commit of LobsterDB. An older one does not support `Lobster-Request-Check`, and the client refuses
  its answers.
- The free-threaded build of Python, and other implementations such as PyPy.
