# Compatibility

The client is for version 1 of the HTTP API of HonkDB. All tests ran with HonkDB 0.4.1, commit
`e3293df071407a8ef33d81de34f1b87ef18ac74fa86b739382afa2fae6274286`, on Linux on x86-64. The shared cases come from the
commit `4332b492988cf1ffb2a193590e5095aea196536ab8b3c69ce7508ddfd84cd887`. An earlier version also passed on macOS, on a
Mac with an Apple processor.

| Version | All tests with this code |
| --- | --- |
| Python 3.11.18 | passed |
| Python 3.12.16 | passed |
| Python 3.13.18 | passed |
| Python 3.14.11 | passed |
| Python 3.15.3 | passed |

## Not supported

- Free-threaded Python, because the client relies on the global lock. A new client then raises a `ConfigError` with the
  code `free_threaded`. With `PYTHON_GIL=1`, that build has the lock, but the tests did not run on it.

## Not tested

- Some of the conformance cases of HonkDB in `conformance`. The client has no way to send them, such as one with a
  damaged request. The test prints how many it leaves out, and why.
- Windows.
- A server of another commit of HonkDB. One without `Honk-Request-Check` does not work, because the client refuses
  its answers.
- Other implementations of Python, such as PyPy.
