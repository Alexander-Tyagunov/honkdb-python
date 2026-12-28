# Compatibility

The client is for version 1 of the HTTP API of HonkDB. The shared cases come from the commit
`0b3d48dad8311a0af79af78004641af5276a948796ba4181f2dfb8cfe4fa3041`. The tests ran with a server of it on
Linux, without those that need IPv6. The last complete run was before the rename to HonkDB, on macOS on a Mac with an
Apple processor, with a server of the commit `ee6c5cc0e9d56a5d81ddc4c42de4628958a6f6ae848610cf1bf7281753acd209`.

| Version | All tests with this code |
| --- | --- |
| Python 3.11.3 | not run yet |
| Python 3.12.7 | not run yet |
| Python 3.13.5 | not run yet |
| Python 3.14.3 | not run yet |
| Python 3.15.2 | not run yet |

## Not in this client yet

- The content of a website: the address `/v1/content`. A write can have the operations for it.
- In a recall: `record`, `ids` and `steps`. In a note of an answer: `record` and `cites`.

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
