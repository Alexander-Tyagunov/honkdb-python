# Compatibility

The client is for version 1 of the HTTP API of LobsterDB. The tests use a server of the commit
`74d095e0aa5919ca8b28f1647ce701feb037b0a99406daeccd40a968667dfac8`, on macOS on a Mac with an Apple processor.

| Version | All tests with this code |
| --- | --- |
| Python 3.11 | not run yet |
| Python 3.12 | not run yet |
| Python 3.13 | not run yet |
| Python 3.14 | not run yet |
| Python 3.15 | not run yet |

## Not tested

- The conformance cases of LobsterDB. The folder `conformance` does not have them yet.
- Linux and Windows.
- A server of another commit of LobsterDB.
- The free-threaded build of Python, and other implementations such as PyPy.
