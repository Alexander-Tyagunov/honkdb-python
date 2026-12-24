"""Answers and requests as in the HTTP API of LobsterDB. They need no real server."""

from __future__ import annotations

import datetime
import inspect
import json
import re
import unittest
from decimal import Decimal
from pathlib import Path

import lobsterdb
import programs
from lobsterdb import Param, _requests
from support import MARKER, REQUEST_ID, WRITE, Attack, answer, both, result

STATS = {"rows": 1, "truncated": False}


class Contract(Attack):
    @both
    def test_values_have_the_types_of_the_contract(self, kind) -> None:
        columns = {
            "int": ("9007199254740993", 9007199254740993),
            "link customers": ("981", 981),
            "decimal": ("1234567890123.123456789", Decimal("1234567890123.123456789")),
            "money EUR": ("24.50", Decimal("24.50")),
            "float": (1, 1.0),
            "bool": (True, True),
            "string": ("7", "7"),
            "timestamp": ("2026-12-24T04:33:42.5Z", "2026-12-24T04:33:42.5Z"),
            "file": ({"name": "a", "size": 3}, {"name": "a", "size": 3}),
            "json": ({"a": [1.5, "2"]}, {"a": [1.5, "2"]}),
        }
        body = {
            "columns": [f"c{at}" for at in range(len(columns))],
            "types": list(columns),
            "rows": [[value[0] for value in columns.values()], [None] * len(columns)],
            # A token with a role of the database gets no more than this.
            "stats": STATS,
            "a_new_member": 1,
        }
        with kind(self.false(answer(body)).url, MARKER) as client:
            got = client.query("things")
            self.assertEqual(got.rows[0], [value[1] for value in columns.values()])
            self.assertIs(type(got.rows[0][4]), float)
            self.assertEqual(got.rows[1], [None] * len(columns))
            self.assertEqual((got.stats.plan, got.stats.scanned), (None, None))
        wrong = {
            "int": ["1.0", "x", " 1", "1_0", "9223372036854775808", "٣", True, 1.5, ""],
            "decimal": ["NaN", "Infinity", "1e5", "", " 1", "1_0", True, []],
            "money EUR": ["24.50 EUR", {}],
            "float": ["1.5", True, []],
        }
        for name, values in wrong.items():
            for value in values:
                body = {"columns": ["a"], "types": [name], "rows": [[value]], "stats": STATS}
                with self.subTest(name, value=value):
                    with kind(self.false(answer(body)).url, MARKER) as client:
                        self.fails(lobsterdb.ProtocolError, lambda c=client: c.query("things"))

    @both
    def test_values_go_into_params_and_never_into_the_text(self, kind) -> None:
        body = {"columns": [], "types": [], "rows": [], "stats": STATS}
        server = self.false(answer(body))
        berlin = datetime.timezone(datetime.timedelta(hours=1))
        params = {
            "s": '" or true; $x',
            "i": 2**63 - 1,
            "b": True,
            "n": None,
            "f": 1.5,
            "d": Decimal("99.50"),
            "day": datetime.date(2026, 12, 24),
            "at": datetime.datetime(2026, 12, 24, 5, tzinfo=berlin),
            "typed": Param("appointment", "2027-05-03T09:00[Europe/Paris]"),
            "price": Param("money EUR", Decimal("12.50")),
            "owner": Param("link customers", 2**53 + 1),
            "state": Param("choice", "new"),
            "list": ["a", 1, Decimal("0.1")],
            "empty": [],
        }
        with kind(server.url, MARKER) as client:
            client.query("things | where a = $s", params, max_rows=5)
            sent = json.loads(server.requests[0].split(b"\r\n\r\n", 1)[1])
            self.assertEqual(sent["query"], "things | where a = $s")
            self.assertEqual(
                sent["params"],
                {
                    "s": '" or true; $x',
                    "i": 2**63 - 1,
                    "b": True,
                    "n": None,
                    "f": {"type": "float", "value": 1.5},
                    "d": {"type": "decimal", "value": "99.50"},
                    "day": {"type": "date", "value": "2026-12-24"},
                    "at": {"type": "timestamp", "value": "2026-12-24T04:00:00Z"},
                    "typed": {"type": "appointment", "value": "2027-05-03T09:00[Europe/Paris]"},
                    "price": {"type": "money EUR", "value": "12.50"},
                    "owner": {"type": "link customers", "value": "9007199254740993"},
                    "state": {"type": "choice", "value": "new"},
                    "list": ["a", 1, {"type": "decimal", "value": "0.1"}],
                    "empty": [],
                },
            )
            for wrong in [
                {"a": float("nan")},
                {"a": Decimal("NaN")},
                {"a": datetime.datetime(2026, 1, 1)},
                {"a": object()},
                {"a": b"PRIVATE"},
                {"a": {"type": "int", "value": "PRIVATE"}},
                {"a": [["PRIVATE"]]},
                {"a": Param("money", "PRIVATE")},
                {"a": Param("money EUR", 1.5)},
                {"a": Param("decimal", 0.1)},
                {"a": Param("link customers", True)},
                {"a": Param("link", "PRIVATE")},
                {"a": Param("json", "PRIVATE")},
                {"a": Param("file", "PRIVATE")},
                {"a": Param(["int"], "PRIVATE")},
                {"a": Param("int", ["PRIVATE"])},
                {"$a": 1},
                {1: 1},
                ["PRIVATE"],
            ]:
                with self.subTest(wrong=wrong):
                    error = self.fails(
                        lobsterdb.ConfigError, lambda wrong=wrong: client.query("things", wrong)
                    )
                    self.assertNotIn("PRIVATE", str(error))
            self.assertEqual(len(server.requests), 1)
        self.assertNotIn("PRIVATE", repr(Param("int", "PRIVATE")))

    @both
    def test_errors_have_the_code_of_the_server(self, kind) -> None:
        cases = {
            (400, "unknown_name"): lobsterdb.RequestError,
            (401, "unauthorized"): lobsterdb.AuthError,
            (403, "not_allowed"): lobsterdb.AuthError,
            (404, "record_not_found"): lobsterdb.RequestError,
            (408, "request_timeout"): lobsterdb.RequestTimeout,
            (409, "not_unique"): lobsterdb.RequestError,
            (413, "request_too_large"): lobsterdb.RequestError,
            (421, "wrong_host"): lobsterdb.RequestError,
            (422, "a_code_of_the_future"): lobsterdb.RequestError,
            (429, "rate_limited"): lobsterdb.BusyError,
            (503, "busy"): lobsterdb.BusyError,
            (507, "disk_full"): lobsterdb.ServerError,
        }
        for (status, code), expected in cases.items():
            body = {"error": {"code": code, "message": "PRIVATE", "position": 2}}
            server = self.false(answer(body, status, "Retry-After: 0"))
            # A proxy between them can answer without a word from the server.
            proxy = self.false(answer(body, status, "Retry-After: 0", is_lobster=False))
            other = self.false(answer({"error": {"message": "x"}}, status))
            with self.subTest(status=status), kind(server.url, MARKER, retries=1) as client:
                error = self.fails(expected, lambda c=client: c.write(WRITE))
                self.assertEqual(
                    (error.code, error.status, error.request_id), (code, status, REQUEST_ID)
                )
                self.assertEqual(error.server_message().position, 2)
                self.assertEqual(len(server.requests), 1)
                error = self.fails(expected, lambda c=client: c.query("things"))
                self.assertEqual(len(server.requests), 3 if status in (429, 503) else 2)
            for wrong in (proxy, other):
                with kind(wrong.url, MARKER) as client:
                    self.fails(lobsterdb.UnknownOutcomeError, lambda c=client: c.write(WRITE))
                self.assertEqual(len(wrong.requests), 1)
        body = {"error": {"code": "PRIVATE text", "message": "x"}}
        server = self.false(answer(body, 500, "Lobster-Request-Id: PRIVATE", is_lobster=False))
        with kind(server.url, MARKER) as client:
            error = self.fails(lobsterdb.ServerError, lambda: client.query("things"))
            self.assertEqual((error.code, error.request_id), ("internal", None))

    @both
    def test_a_write_that_another_request_still_does(self, kind) -> None:
        server = self.false(answer({"error": {"code": "in_progress", "message": "x"}}, 409))
        with kind(server.url, MARKER) as client:
            self.fails(lobsterdb.UnknownOutcomeError, lambda: client.write(WRITE))
        self.assertEqual(len(server.requests), 1)

    @both
    def test_only_a_read_is_sent_again(self, kind) -> None:
        busy = {"error": {"code": "busy", "message": "x"}}
        calls = {
            "query": (lambda c: c.query("things"), 3),
            "describe": (lambda c: c.describe(), 3),
            "history": (lambda c: c.history(), 3),
            "download": (lambda c: c.download_file("a", 1, "f"), 3),
            "write": (lambda c: c.write(WRITE), 1),
            "dry_run": (lambda c: c.dry_run(WRITE), 1),
            "upload": (lambda c: c.upload_file("a", 1, "f", name="n", content=b""), 1),
            "backup": (lambda c: c.backup(), 1),
        }
        for name, (call, count) in calls.items():
            server = self.false(answer(busy, 503, "Retry-After: 0"))
            with self.subTest(name), kind(server.url, MARKER, retries=2) as client:
                self.fails(lobsterdb.BusyError, lambda c=client, call=call: call(c))
                self.assertEqual(len(server.requests), count)

    @both
    def test_the_answer_to_a_write(self, kind) -> None:
        body = {
            "committed": True,
            "inserted_ids": ["10"],
            "change": 41,
            "types": {"orders": {"total": "money EUR"}},
            "defaults": [{"collection": "orders", "id": "10", "record": {"total": "0.00"}}],
            "defaults_complete": False,
        }
        with kind(self.false(answer(body)).url, MARKER) as client:
            got = client.write(WRITE)
            self.assertEqual((got.inserted_ids, got.change), ([10], 41))
            record = {"total": Decimal("0.00")}
            self.assertEqual(
                got.defaults, [{"collection": "orders", "id": 10, "record": record}]
            )
            self.assertEqual(got.types, body["types"])
            self.assertIs(got.defaults_complete, False)

    @both
    def test_the_id_0_is_no_id(self, kind) -> None:
        types = {"orders": {"n": "int", "customer": "link customers"}}
        zeros = {"n": "0", "customer": "0"}
        body = {"committed": True, "inserted_ids": ["7", "0", "9"], "types": types}
        body["defaults"] = [
            {"collection": "orders", "id": id, "record": dict(zeros)} for id in ("7", "0")
        ]
        kept = {"n": 0, "customer": 0}
        with kind(self.false(answer(body)).url, MARKER) as client:
            got = client.write(WRITE)
        self.assertEqual(got.inserted_ids, [7, None, 9])
        self.assertEqual([entry["id"] for entry in got.defaults], [7, None])
        self.assertEqual([entry["record"] for entry in got.defaults], [kept, kept])

        state = {"collection": "orders", "id": "0", "before": None, "after": zeros}
        dry = {"committed": False, "dry_run": True, "more": 0, "records": [state], "types": types}
        with kind(self.false(answer(dry)).url, MARKER) as client:
            self.assertEqual(client.dry_run(WRITE).records, [state | {"id": None, "after": kept}])
        page = {"states": [state], "more": 0, "types": types}
        with kind(self.false(answer(page)).url, MARKER) as client:
            entries = client.history(change=3).entries
            self.assertEqual(entries, [state | {"id": None, "after": kept}])

        # A column with the name id can have any whole number.
        rows = answer(result([["0", "0"]], "int", "link customers"))
        with kind(self.false(rows).url, MARKER) as client:
            self.assertEqual(client.query("x").rows, [[0, 0]])

    @both
    def test_records_have_the_types_next_to_them(self, kind) -> None:
        types = {"orders": {"total": "money EUR", "customer": "link customers", "n": "int"}}
        old = {"total": "24.50", "customer": "981", "n": None, "gone": "007"}
        new = {"total": Decimal("24.50"), "customer": 981, "n": None, "gone": "007"}
        state = {"collection": "orders", "id": "10", "before": old, "after": "purged"}
        # No type for the collection, so the values stay as they are.
        other = {"collection": "__proto__", "id": "11", "before": None, "after": old}
        dry = {"committed": False, "dry_run": True, "more": 0, "records": [state, other]}
        change = {"change": 3, "at": "x", "records": 1, "before": old, "after": None}
        calls = [
            (dry, lambda c: c.dry_run(WRITE).records),
            ({"states": [state, other], "more": 0}, lambda c: c.history(change=3).entries),
            ({"changes": [change], "more": 0}, lambda c: c.history(collection="orders", id=10)),
        ]
        for body, call in calls:
            with kind(self.false(answer(body | {"types": types})).url, MARKER) as client:
                got = call(client)
            if isinstance(got, lobsterdb.HistoryPage):
                self.assertNotIn("24.50", repr(got))
                self.assertEqual(got.types, types)
                self.assertEqual(got.entries, [change | {"before": new}])
            else:
                self.assertEqual(got[0], state | {"id": 10, "before": new})
                self.assertEqual(got[1], other | {"id": 11})
            # Without types, a client cannot know them.
            with kind(self.false(answer(body)).url, MARKER) as client:
                got = call(client)
                got = got.entries if isinstance(got, lobsterdb.HistoryPage) else got
                self.assertEqual(got[0]["before"], old)
        for wrong in [{"orders": {"total": "int"}}, {"orders": 1}, {"orders": {"n": 1}}, []]:
            with kind(self.false(answer(dry | {"types": wrong})).url, MARKER) as client:
                self.fails(lobsterdb.ProtocolError, lambda c=client: c.dry_run(WRITE))

    def test_only_the_reads_of_the_contract_are_sent_again(self) -> None:
        source = programs.PACKAGE / "conformance/openapi.yaml"
        contract = {}
        path = method = None
        for line in source.read_text().split("\ncomponents:")[0].splitlines():
            if found := re.fullmatch(r"  (/\S+):", line):
                path = found[1]
            elif found := re.fullmatch(r"    (get|put|post|delete|patch):", line):
                method = found[1].upper()
            elif found := re.fullmatch(r"      x-read: (true|false)", line):
                contract[method, path] = found[1] == "true"
        self.assertEqual((sum(contract.values()), len(contract)), (10, 14))
        requests = {
            "query": _requests.query("things", None, None, None),
            "write": _requests.write(WRITE, None),
            "dry_run": _requests.dry_run(WRITE),
            "history": _requests.history(None, None, None, None, None),
            "upload_file": _requests.upload_file("a", 1, "f", "n", b"", None),
            "download_file": _requests.download_file("a", 1, "f"),
            "describe": _requests.describe(),
            "backup": _requests.backup(),
            "is_up": _requests.is_up("health"),
        }
        # A new operation must come into this list.
        makers = {
            name
            for name, value in vars(_requests).items()
            if inspect.isfunction(value)
            and str(value.__annotations__.get("return")).startswith("Request[")
        }
        self.assertEqual(set(requests), makers)
        for name, request in requests.items():
            route = request.method, request.target.split("?")[0]
            self.assertIs(request.can_retry, contract[route], name)


if __name__ == "__main__":
    unittest.main()
