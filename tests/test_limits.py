"""The limits of a real server for a write, and numbers in a ``json`` field."""

from __future__ import annotations

import unittest

import lobsterdb
from support import RealServer, both

FIELDS = [
    {"name": "n", "type": "int"},
    {"name": "s", "type": "string"},
    {"name": "j", "type": "json"},
]
COLLECTION = {"op": "create_collection", "collection": "things", "fields": FIELDS}


def insert(**record: object) -> dict[str, object]:
    return {"op": "insert", "collection": "things", "record": record}


class Limits(unittest.TestCase):
    def start(self, *options: str) -> RealServer:
        server = RealServer(*options)
        self.addCleanup(server.close)
        with lobsterdb.Client(server.url, server.token) as client:
            client.write([COLLECTION])
        return server

    def count(self, client: lobsterdb.Client, query: str) -> int:
        return client.query(f"things | {query} | agg count()").rows[0][0]

    @both
    def test_a_server_with_little_memory_takes_smaller_requests(self, kind) -> None:
        server = self.start("--memory", "256")
        for write_keys in (False, True):
            with (
                self.subTest(write_keys=write_keys),
                kind(server.url, server.token, write_keys=write_keys) as client,
            ):
                with self.assertRaises(lobsterdb.RequestError) as caught:
                    client.write([insert(s="x" * (2 << 20))])
                self.assertEqual(caught.exception.code, "request_too_large")
                self.assertEqual(self.count(client, "where id > 0"), 0)
                # The connection or a new one works for the next call.
                [id] = client.write([insert(s="x" * (1 << 19))]).inserted_ids
                client.write([{"op": "delete", "collection": "things", "id": id}])

    @both
    def test_a_write_with_too_much_work_saves_nothing(self, kind) -> None:
        server = self.start()
        for write_keys in (False, True):
            with (
                self.subTest(write_keys=write_keys),
                kind(server.url, server.token, write_keys=write_keys) as client,
            ):
                [id] = client.write([insert(n=0, s="x" * (1 << 20))]).inserted_ids
                # Each change reads and writes the large record.
                changes = [
                    {"op": "update", "collection": "things", "id": id, "record": {"n": n}}
                    for n in range(1, 201)
                ]
                with self.assertRaises(lobsterdb.RequestError) as caught:
                    client.write(changes)
                self.assertEqual(caught.exception.code, "write_too_large")
                self.assertEqual(self.count(client, f"where id = {id} and n = 0"), 1)
                client.write(changes[:2])
                self.assertEqual(self.count(client, f"where id = {id} and n = 2"), 1)

    @both
    def test_a_whole_number_in_json_keeps_all_digits(self, kind) -> None:
        server = self.start()
        value = {"n": [2**64 + 1, -(10**40) - 1, 0.1, 1.5e300, "1.0"]}
        with kind(server.url, server.token) as client:
            [id] = client.write([insert(j=value)]).inserted_ids
            [[got]] = client.query(f"things | where id = {id} | select j").rows
            self.assertEqual(got, value)
            self.assertEqual([type(one) for one in got["n"]], [int, int, float, float, str])
            # It is above the largest float.
            with self.assertRaises(lobsterdb.RequestError) as caught:
                client.write([insert(j=10**400)])
            self.assertEqual(caught.exception.code, "invalid_request")


if __name__ == "__main__":
    unittest.main()
