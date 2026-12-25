"""The clients against a real server."""

from __future__ import annotations

import dataclasses
import datetime
import threading
import time
import unittest
from decimal import Decimal

import lobsterdb
from support import RealServer, both, idle_of

COLLECTION = {
    "op": "create_collection",
    "collection": "things",
    "fields": [
        {"name": "n", "type": "int"},
        {"name": "d", "type": "decimal"},
        {"name": "f", "type": "float"},
        {"name": "j", "type": "json"},
        {"name": "s", "type": "string"},
        {"name": "m", "type": "money EUR"},
        {"name": "day", "type": "date"},
        {"name": "at", "type": "timestamp"},
        {"name": "scan", "type": "file"},
    ],
}
HOSTILE = [
    "\"; drop | things # ' \\",
    '" or true or s = "',
    "line\r\nHost: other\r\n\r\n",
    "\x00\x01\x7f\x85\u2028\u202e",
    "é 😀 \U0010ffff ﷽",
    "__proto__",
]


def insert(**record: object) -> dict[str, object]:
    return {"op": "insert", "collection": "things", "record": record}


class Real(unittest.TestCase):
    def setUp(self) -> None:
        self.server = RealServer()
        self.addCleanup(self.server.close)
        with lobsterdb.Client(self.server.url, self.server.token) as client:
            client.write([COLLECTION])

    @both
    def test_values_come_back_without_a_loss(self, kind) -> None:
        zone = datetime.timezone(datetime.timedelta(hours=2))
        record = {
            "n": 2**63 - 1,
            "d": Decimal("123456789012345678.123456789"),
            "f": 1.0,
            "j": {"__proto__": {"a": 1.5}, "big": 2**60},
            "m": Decimal("19.90"),
            "day": datetime.date(2026, 12, 24),
            "at": datetime.datetime(2026, 1, 2, 5, 4, 5, 123456, zone),
        }
        shown = {**record, "day": "2026-12-24", "at": "2026-01-02T03:04:05.123456Z"}
        with kind(self.server.url, self.server.token) as client:
            saved = client.write([insert(**record), insert(d=Decimal("1E+3"), f=1e300)])
            first, second = saved.inserted_ids
            row = next(client.query(f"things | where id = {first}").records())
            self.assertEqual({name: row[name] for name in shown}, shown)
            types = [type(row[name]) for name in "ndfm"]
            self.assertEqual(types, [int, Decimal, float, Decimal])
            result = client.query(f"things | where id = {second} | select d, f")
            self.assertEqual(result.rows, [[Decimal(1000), 1e300]])

    @both
    def test_hostile_text_is_only_a_value(self, kind) -> None:
        with kind(self.server.url, self.server.token) as client:
            before = len(client.query("things"))
            ids = client.write([insert(s=text) for text in HOSTILE]).inserted_ids
            rows = client.query(f"things | where id >= {ids[0]} | sort id | select s").rows
            self.assertEqual([row[0] for row in rows], HOSTILE)
            self.assertEqual(len(client.query("things")), before + len(HOSTILE))

    @both
    def test_a_value_in_params_is_only_a_value(self, kind) -> None:
        with kind(self.server.url, self.server.token) as client:
            client.write([insert(s=text, n=2**53 + 1, d="0.10", f=1.5) for text in HOSTILE])
            for text in HOSTILE:
                rows = client.query("things | where s = $s | select s", {"s": text}).rows
                self.assertEqual({row[0] for row in rows}, {text})
            for query, value in [
                ("n = $v", 2**53 + 1),
                ("d = $v", Decimal("0.1")),
                ("f = $v", 1.5),
                ("s in $v", HOSTILE),
            ]:
                found = client.query(f"things | where {query}", {"v": value})
                self.assertGreaterEqual(len(found), len(HOSTILE), query)

    @both
    def test_files_keep_their_bytes_and_names(self, kind) -> None:
        content = bytes(range(256)) * 5000
        with kind(self.server.url, self.server.token) as client:
            [id] = client.write([insert(s="file")]).inserted_ids
            for name in ["März & 1+1 #?.pdf", "100%25.txt", "a;b=c.txt"]:
                client.upload_file("things", id, "scan", name=name, content=content)
                got = client.download_file("things", id, "scan")
                self.assertEqual((got.name, got.size, got.content), (name, len(content), content))
            to = self.server.folder / f"copy-{kind.__name__}"
            got = client.download_file("things", id, "scan", to=to)
            self.assertEqual((to.read_bytes(), got.content), (content, None))
            self.assertEqual(to.stat().st_mode & 0o777, 0o600)
            to.write_bytes(b"mine")
            with self.assertRaises(lobsterdb.ConfigError) as caught:
                client.download_file("things", id, "scan", to=to)
            self.assertEqual((caught.exception.code, to.read_bytes()), ("file_exists", b"mine"))
            missing = self.server.folder / "missing"
            with self.assertRaises(lobsterdb.RequestError):
                client.download_file("things", 99999, "scan", to=missing)
            self.assertFalse(missing.exists())

    @both
    def test_dry_run_history_and_paging(self, kind) -> None:
        with kind(self.server.url, self.server.token) as client:
            [id] = client.write([insert(d="0.1")]).inserted_ids
            change = {"op": "update", "collection": "things", "id": id, "record": {"d": "0.3"}}
            tried = client.dry_run([change])
            self.assertEqual(tried.records[0]["after"], {"d": Decimal("0.3")})
            saved = client.write([change], reason="a unique reason")
            newest = client.history(limit=1).entries[0]
            self.assertEqual(
                (newest["reason"], newest["change"]), ("a unique reason", saved.change)
            )
            self.assertEqual(len(client.history(collection="things", id=id).entries), 2)
            self.assertEqual(len(client.history(change=saved.change).entries), 1)
            numbers = [entry["change"] for entry in client.iter_history(page_size=2)]
            self.assertEqual(numbers, sorted(set(numbers), reverse=True))
            self.assertEqual(numbers[0], saved.change)

    @both
    def test_errors_have_no_data_in_their_text(self, kind) -> None:
        reader = self.server.add_token(f"reader-{kind.__name__}", "read")
        with kind(self.server.url, self.server.token) as client:
            with self.assertRaises(lobsterdb.RequestError) as caught:
                client.write([insert(n="PRIVATE")])
            error = caught.exception
            self.assertEqual((error.status, error.operation), (400, "write"))
            self.assertNotIn("PRIVATE", str(error) + repr(error) + repr(vars(error)))
            # The client never asks the server to put values into its text.
            self.assertNotIn("PRIVATE", str(dataclasses.astuple(error.server_message())))
            query = 'things | where s = "é😀" and nope = 1'
            with self.assertRaises(lobsterdb.RequestError) as caught:
                client.query(query)
            start, end = caught.exception.server_message().place_in(query)
            self.assertEqual(query[start:end], "nope")
        with kind(self.server.url, reader) as client:
            with self.assertRaises(lobsterdb.AuthError) as caught:
                client.write([insert(n=1)])
            self.assertEqual(caught.exception.status, 403)
        with kind(self.server.url, "lob_not-a-token") as client:
            with self.assertRaises(lobsterdb.AuthError) as caught:
                client.query("things")
            self.assertEqual(caught.exception.code, "unauthorized")
            self.assertTrue(client.health() and client.ready())

    @both
    def test_a_write_after_a_pause_uses_a_new_connection(self, kind) -> None:
        with kind(self.server.url, self.server.token) as client:
            client.query("things")
            # The server closes after 10 s.
            time.sleep(10.5)
            client.write([insert(n=1)])

    @both
    def test_one_connection_serves_all_operations(self, kind) -> None:
        with kind(self.server.url, self.server.token) as client:
            [id] = client.write([insert(s="a")]).inserted_ids
            idle = idle_of(client)
            [first] = idle
            calls = {
                "query": lambda: client.query("things | select s"),
                "wrong query": lambda: self.assertRaises(
                    lobsterdb.RequestError, client.query, "things |"
                ),
                "dry run": lambda: client.dry_run([insert(s="b")]),
                "history": lambda: client.history(),
                "upload": lambda: client.upload_file(
                    "things", id, "scan", name="a.txt", content=b"a"
                ),
                "download": lambda: client.download_file("things", id, "scan"),
                "describe": lambda: client.describe(),
                "info": lambda: client.info(),
                "health": lambda: client.health(),
                "ready": lambda: client.ready(),
            }
            for name, call in calls.items():
                with self.subTest(name):
                    call()
                    self.assertEqual(idle, [first])

    @both
    def test_describe_and_truncated(self, kind) -> None:
        with kind(self.server.url, self.server.token) as client:
            self.assertIn("things", client.describe())
            client.write([insert(n=at) for at in range(3)])
            self.assertTrue(client.query("things", max_rows=1).stats.truncated)

    @both
    def test_a_backup_without_a_folder(self, kind) -> None:
        with kind(self.server.url, self.server.token) as client:
            with self.assertRaises(lobsterdb.RequestError) as caught:
                client.backup()
            self.assertEqual(caught.exception.status, 409)

    def test_threads_share_a_client_and_get_their_own_answers(self) -> None:
        wrong = []
        with lobsterdb.Client(self.server.url, self.server.token, max_connections=4) as client:

            def work(number: int) -> None:
                for step in range(20):
                    value = number * 1000 + step
                    [id] = client.write([insert(n=value)]).inserted_ids
                    if client.query(f"things | where id = {id} | select n").rows != [[value]]:
                        wrong.append(value)

            threads = [threading.Thread(target=work, args=(number,)) for number in range(16)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual((wrong, len(client.query("things"))), ([], 320))
            self.assertLessEqual(len(idle_of(client)), 4)


if __name__ == "__main__":
    unittest.main()
