---
id: F-1207-test-expects-a-freed-port-to-stay-free
kind: finding
title: 'Test expects a freed port to stay free'
date: '2026-12-07'
bin: '2'
---
### F-1207-test-expects-a-freed-port-to-stay-free — Test expects a freed port to stay free
- **Date:** 2026-12-07 (seen during SV-02)
- **Bin:** 2
- **Claim:** a test binds port 0, closes the socket, then expects a connection to that port to be refused; under pytest-xdist another worker's fake server can take the port in between. Checkable: a test that closes a bound socket and then connects to its port.
- **Action:** soft — noted, no control yet. `tests/test_slack.py::test_refused_connection` failed once in one full `make check`, passed in five later runs.
- **Notes:** flaky, not caused by SV-02. A fix would hold the socket open without listening.
