"""SDK-18: the package connects only to its server, also when a program imports it.

Python tells an audit hook about each connection and each search for a name. The hook stays until
the end of a process, so each kind of client runs in its own one.
"""

from __future__ import annotations

import json
import unittest

import programs
from support import RealServer

PROGRAM = """
import sys
seen = []
KINDS = ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto",
    "sub" + "process.Popen", "os.sys" + "tem", "os.posix_" + "spawn", "webbrowser.open")
def hook(event, values):
    if event in KINDS:
        place = values[1] if event == "socket.connect" else values[:2]
        seen.append([event, str(place)])
sys.addaudithook(hook)
import asyncio, json, socket
import lobsterdb
url, token, kind = json.loads(sys.stdin.read())
FIELDS = [{"name": "s", "type": "string"}, {"name": "scan", "type": "file"}]
def calls(client, name):
    yield client.write([{"op": "create_collection", "collection": name, "fields": FIELDS}])
    yield client.write([{"op": "insert", "collection": name, "record": {"s": "a"}}])
    yield client.query(f"{name} | select s")
    yield client.dry_run([{"op": "delete", "collection": name, "id": 1}])
    yield client.history()
    yield client.upload_file(name, 1, "scan", name="a.txt", content=b"a")
    yield client.download_file(name, 1, "scan")
    yield client.describe()
    yield client.info()
    yield client.health()
    yield client.ready()
async def run():
    async with lobsterdb.AsyncClient(url, token) as client:
        return len([await one for one in calls(client, "second")])
if kind == "sync":
    with lobsterdb.Client(url, token) as client:
        count = len(list(calls(client, "first")))
elif kind == "async":
    count = asyncio.run(run())
else:
    # Another program that also looks for a name, to show that the hook sees it.
    count = len(socket.getaddrinfo("localhost", 1)) and 0
print(json.dumps([count, seen]))
"""


class Connections(unittest.TestCase):
    def test_sdk_18_only_the_server_gets_a_connection(self) -> None:
        server = RealServer()
        self.addCleanup(server.close)
        variables = {"PYTHONPATH": str(programs.PACKAGE / "src")}
        for kind in ("sync", "async", "other"):
            with self.subTest(kind):
                text = json.dumps([server.url, server.token, kind])
                output = programs.run("python", "-c", PROGRAM, text=text, variables=variables)
                count, seen = json.loads(output)
                if kind == "other":
                    self.assertEqual(seen, [["socket.getaddrinfo", "('localhost', 1)"]])
                    continue
                self.assertEqual(count, 11)
                # A search for a literal address asks no other computer.
                self.assertIn("socket.connect", {event for event, _ in seen})
                self.assertEqual({at for _, at in seen}, {f"('127.0.0.1', {server.port})"})


if __name__ == "__main__":
    unittest.main()
