"""Answers and requests as in the HTTP API of HonkDB. They need no real server."""

from __future__ import annotations

import datetime
import inspect
import itertools
import json
import re
import unittest
from decimal import Decimal
from pathlib import Path

import honkdb
import programs
from honkdb import Param, _call, _requests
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
                        self.fails(honkdb.ProtocolError, lambda c=client: c.query("things"))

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
                        honkdb.ConfigError, lambda wrong=wrong: client.query("things", wrong)
                    )
                    self.assertNotIn("PRIVATE", str(error))
            self.assertEqual(len(server.requests), 1)
        self.assertNotIn("PRIVATE", repr(Param("int", "PRIVATE")))

    @both
    def test_errors_have_the_code_of_the_server(self, kind) -> None:
        cases = {
            (400, "unknown_name"): honkdb.RequestError,
            (401, "unauthorized"): honkdb.AuthError,
            (403, "not_allowed"): honkdb.AuthError,
            (404, "record_not_found"): honkdb.RequestError,
            (408, "request_timeout"): honkdb.RequestTimeout,
            (409, "not_unique"): honkdb.RequestError,
            (413, "request_too_large"): honkdb.RequestError,
            (421, "wrong_host"): honkdb.RequestError,
            (422, "check_failed"): honkdb.RequestError,
            (429, "rate_limited"): honkdb.BusyError,
            (503, "busy"): honkdb.BusyError,
            (507, "disk_full"): honkdb.ServerError,
        }
        for (status, code), expected in cases.items():
            body = {"error": {"code": code, "message": "PRIVATE", "position": 2}}
            server = self.false(answer(body, status, "Retry-After: 0"))
            # A proxy between them can answer without a word from the server.
            proxy = self.false(answer(body, status, "Retry-After: 0", is_honk=False))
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
                    self.fails(honkdb.UnknownOutcomeError, lambda c=client: c.write(WRITE))
                self.assertEqual(len(wrong.requests), 1)
        body = {"error": {"code": "PRIVATE text", "message": "x"}}
        server = self.false(answer(body, 500, "Honk-Request-Id: PRIVATE", is_honk=False))
        with kind(server.url, MARKER) as client:
            error = self.fails(honkdb.ServerError, lambda: client.query("things"))
            self.assertEqual((error.code, error.request_id), ("internal", None))

    @both
    def test_a_write_that_another_request_still_does(self, kind) -> None:
        server = self.false(answer({"error": {"code": "in_progress", "message": "x"}}, 409))
        with kind(server.url, MARKER) as client:
            self.fails(honkdb.UnknownOutcomeError, lambda: client.write(WRITE))
        self.assertEqual(len(server.requests), 1)

    @both
    def test_only_a_read_is_sent_again(self, kind) -> None:
        busy = {"error": {"code": "busy", "message": "x"}}
        calls = {
            "query": (lambda c: c.query("things"), 3),
            "describe": (lambda c: c.describe(), 3),
            "info": (lambda c: c.info(), 3),
            "history": (lambda c: c.history(), 3),
            "download": (lambda c: c.download_file("a", 1, "f"), 3),
            "recall": (lambda c: c.recall(), 3),
            "content": (lambda c: c.content("pages"), 3),
            "try_pattern": (lambda c: c.try_pattern("a"), 3),
            "schema": (lambda c: c.schema(), 3),
            "export": (lambda c: c.export("things"), 3),
            "load": (lambda c: c.load(WRITE), 1),
            "dry_run_load": (lambda c: c.dry_run_load(WRITE), 1),
            "write": (lambda c: c.write(WRITE), 1),
            "remember": (lambda c: c.remember("a", "b"), 1),
            "forget": (lambda c: c.forget(1, 1), 1),
            "dry_run": (lambda c: c.dry_run(WRITE), 1),
            "upload": (lambda c: c.upload_file("a", 1, "f", name="n", content=b""), 1),
            "backup": (lambda c: c.backup(), 1),
        }
        for name, (call, count) in calls.items():
            server = self.false(answer(busy, 503, "Retry-After: 0"))
            with self.subTest(name), kind(server.url, MARKER, retries=2) as client:
                self.fails(honkdb.BusyError, lambda c=client, call=call: call(c))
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
    def test_only_a_repeated_answer_has_the_id_0(self, kind) -> None:
        body = {"committed": True, "inserted_ids": ["7", "0", "9"], "defaults_complete": False}
        info = answer({"version": "9", "idempotency": {"seconds": 3600}})

        def server(data: bytes) -> str:
            return self.false(lambda one, _: info if one.startswith(b"GET ") else data).url

        repeated = server(answer(body, 200, "Honk-Replayed: yes"))
        with kind(repeated, MARKER, write_keys=True) as client:
            got = client.write(WRITE)
        self.assertIs(got.replayed, True)
        # The server cannot know a write without a key again, so nobody believes this header.
        with kind(repeated, MARKER) as client:
            self.fails(honkdb.UnknownOutcomeError, lambda: client.write(WRITE))
        self.assertEqual(got.inserted_ids, [7, None, 9])
        self.assertEqual((got.defaults, got.defaults_complete), ([], False))
        for headers in ([], ["Honk-Replayed: no"]):
            with kind(self.false(answer(body, 200, *headers)).url, MARKER) as client:
                self.fails(honkdb.UnknownOutcomeError, lambda c=client: c.write(WRITE))
        # In a repeated answer, only the text "0" means that there is no id.
        for wrong in ("00", "-0", "07", 0, None, ""):
            data = answer(body | {"inserted_ids": [wrong]}, 200, "Honk-Replayed: yes")
            with kind(server(data), MARKER, write_keys=True) as client:
                self.fails(honkdb.UnknownOutcomeError, lambda c=client: c.write(WRITE))
        plain = answer({"committed": True, "inserted_ids": ["7"]}, 200, "Honk-Replayed: yes")
        with kind(server(plain), MARKER) as client:
            self.assertIs(client.write(WRITE).replayed, False)

    @both
    def test_a_code_of_another_version_of_the_api(self, kind) -> None:
        good = answer({"error": {"code": "not_unique", "message": "x"}}, 409)
        for value in (b"2", b"", b"1, 1", b"10"):
            other = good.replace(b"Honk-Api-Version: 1", b"Honk-Api-Version: " + value)
            self.assertNotEqual(other, good)
            with kind(self.false(other).url, MARKER) as client:
                self.fails(honkdb.UnknownOutcomeError, lambda c=client: c.write(WRITE))
        with kind(self.false(good).url, MARKER) as client:
            self.fails(honkdb.RequestError, lambda: client.write(WRITE))

    @both
    def test_defaults_can_leave_out_a_record(self, kind) -> None:
        entry = {"collection": "orders", "id": "9", "record": {"n": "0"}}
        body = {"committed": True, "inserted_ids": ["7", "9"], "defaults": [entry]}
        body["types"] = {"orders": {"n": "int"}}
        with kind(self.false(answer(body)).url, MARKER) as client:
            got = client.write(WRITE)
        self.assertEqual(got.inserted_ids, [7, 9])
        self.assertEqual(got.defaults, [entry | {"id": 9, "record": {"n": 0}}])

    @both
    def test_ids_and_links_in_an_answer(self, kind) -> None:
        types = {"orders": {"customer": "link customers", "n": "int"}}
        wrong_ids = ["0", "01", "+1", "-1", "", 1, None, str(1 << 63)]
        good = [("1", "2"), ("1", None), (str((1 << 63) - 1), "1")]
        # A link can be empty, but the id of a record cannot.
        wrong = [(id, "1") for id in wrong_ids]
        wrong += [("1", link) for link in wrong_ids if link is not None]
        for id, link in good + wrong:
            record = {"customer": link, "n": "0"}
            new = {"collection": "orders", "id": id, "record": record}
            state = {"collection": "orders", "id": id, "before": None, "after": record}
            saved = {"committed": True, "inserted_ids": ["1"], "defaults": [new]}
            tried = {"committed": False, "dry_run": True, "more": 0, "records": [state]}
            jobs = [
                (saved, "record", lambda c: c.write(WRITE).defaults),
                (tried, "after", lambda c: c.dry_run(WRITE).records),
                ({"states": [state], "more": 0}, "after", lambda c: c.history(change=3).entries),
            ]
            for body, name, call in jobs:
                with (
                    self.subTest(id=id, link=link, name=name),
                    kind(self.false(answer(body | {"types": types})).url, MARKER) as client,
                ):
                    if (id, link) in good:
                        [entry] = call(client)
                        self.assertEqual(entry["id"], int(id))
                        expected = {"customer": link and int(link), "n": 0}
                        self.assertEqual(entry[name], expected)
                        continue
                    is_write = body is saved
                    error = honkdb.UnknownOutcomeError if is_write else honkdb.ProtocolError
                    self.fails(error, lambda c=client, call=call: call(c))

    @both
    def test_a_query_can_give_a_link_of_0(self, kind) -> None:
        data = answer(result([["0", "0", "-1"]], "link a", "int", "int", columns=["l", "id", "n"]))
        with kind(self.false(data).url, MARKER) as client:
            self.assertEqual(client.query("x").rows, [[0, 0, -1]])
        for wrong in ("01", "-1", "+1", "", 1):
            with kind(self.false(answer(result([[wrong]], "link a"))).url, MARKER) as client:
                self.fails(honkdb.ProtocolError, lambda c=client: c.query("x"))

    @both
    def test_an_id_in_a_request_has_no_sign_and_no_zeros_before_it(self, kind) -> None:
        def changes(id: object) -> list[dict[str, Any]]:
            return [
                {"op": "update", "collection": "a", "id": id, "record": {}},
                {"op": "delete", "collection": "a", "id": id},
                {"op": "insert", "collection": "a", "record": {"id": id}},
            ]

        saved = answer({"committed": True, "inserted_ids": []})
        server = self.false(saved)
        largest = (1 << 63) - 1
        with kind(server.url, MARKER) as client:
            for wrong in ("01", "+1", "-1", "-0", "00", " 1", "1\n", "", "x", "\u0661"):
                self.fails(honkdb.ConfigError, lambda v=wrong: self.param(client, v))
                for change in changes(wrong):
                    self.fails(honkdb.ConfigError, lambda c=change: client.write([c]))
                    self.fails(honkdb.ConfigError, lambda c=change: client.dry_run([c]))
            for wrong in (-1, 1.0, True, largest + 1, str(largest + 1)):
                self.fails(honkdb.ConfigError, lambda v=wrong: self.param(client, v))
                for change in changes(wrong):
                    self.fails(honkdb.ConfigError, lambda c=change: client.write([c]))
            self.assertEqual(server.requests, [])
            for good in (0, "0", 1, "1", largest, str(largest)):
                for change in changes(good):
                    client.write([change])
                    self.assertEqual(self.sent(server)["changes"], [change])
            # Another field can have any text, also with the name of an operation.
            client.write([{"op": "insert", "collection": "a", "id": "01", "record": {"n": "01"}}])
        server = self.false(answer(result([], "int")))
        with kind(server.url, MARKER) as client:
            for good in (0, "0", 7, str(largest), None):
                self.param(client, good)
                sent = self.sent(server)["params"]["x"]["value"]
                self.assertEqual(sent, None if good is None else str(good))
            client.query("x", {"x": "01"})

    def sent(self, server: Any) -> Any:
        return json.loads(server.requests.pop().partition(b"\r\n\r\n")[2])

    def param(self, client: Any, value: object) -> None:
        client.query("a | where l = $x", {"x": honkdb.Param("link a", value)})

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
            if isinstance(got, honkdb.HistoryPage):
                self.assertNotIn("24.50", repr(got))
                self.assertEqual(got.types, types)
                self.assertEqual(got.entries, [change | {"before": new}])
            else:
                self.assertEqual(got[0], state | {"id": 10, "before": new})
                self.assertEqual(got[1], other | {"id": 11})
            # Without types, a client cannot know them.
            with kind(self.false(answer(body)).url, MARKER) as client:
                got = call(client)
                got = got.entries if isinstance(got, honkdb.HistoryPage) else got
                self.assertEqual(got[0]["before"], old)
        for wrong in [{"orders": {"total": "int"}}, {"orders": 1}, {"orders": {"n": 1}}, []]:
            with kind(self.false(answer(dry | {"types": wrong})).url, MARKER) as client:
                self.fails(honkdb.ProtocolError, lambda c=client: c.dry_run(WRITE))

    def test_the_client_knows_each_code_of_the_contract(self) -> None:
        source = (programs.PACKAGE / "conformance/openapi.yaml").read_text()
        lines = source.partition("x-known-codes:\n")[2].splitlines()
        lists = [re.fullmatch(r' +"[0-9]{3}": \[(.*)\]', line) for line in lines]
        lists = [found[1].split(", ") for found in itertools.takewhile(bool, lists)]
        codes = list(itertools.chain(*lists))
        self.assertGreater(len(codes), 30)
        self.assertEqual(_call._NOT_SAVED | _call._OPEN, set(codes))
        # The contract promises for all others that nothing was saved. After the second one, the
        # write is saved, so it must never come into that list.
        others = {"internal", "saved_answer_unavailable"}
        self.assertEqual(set(codes) - _call._NOT_SAVED, others)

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
        self.assertEqual((sum(contract.values()), len(contract)), (16, 25))
        requests = {
            "query": _requests.query("things", None, None, None),
            "write": _requests.write(WRITE, None),
            "dry_run": _requests.dry_run(WRITE),
            "remember": _requests.remember("a", "b", {}, None),
            "forget": _requests.forget(1, 1, None),
            "recall": _requests.recall({}),
            "try_pattern": _requests.try_pattern("a", [], "b", "c"),
            "schema": _requests.schema(),
            "export": _requests.export("things", None, None),
            "load": _requests.load(WRITE, {"collection": "a"}, None),
            "dry_run_load": _requests.dry_run_load(WRITE, {"collection": "a"}),
            "history": _requests.history(None, None, None, None, None),
            "upload_file": _requests.upload_file("a", 1, "f", "n", b"", None),
            "download_file": _requests.download_file("a", 1, "f"),
            "describe": _requests.describe(),
            "info": _requests.info(),
            "content": _requests.content("pages", None),
            "backup": _requests.backup(),
            "is_up": _requests.is_up("health"),
            "key_time": _requests.key_time("write"),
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

    def test_the_client_has_each_part_of_the_list(self) -> None:
        lines = (programs.PACKAGE / "conformance/parts.ndjson").read_text().splitlines()
        parts = [json.loads(line) for line in lines]
        wanted = {part["name"] for part in parts if part.get("sdk") == "yes"}
        later = {part["name"] for part in parts if part.get("sdk", "").startswith("later")}
        calls = {
            "insert": "insert update delete".split(),
            "remember": ["remember"],
            "forget": ["forget"],
            "health": ["/healthz"],
            "ready": ["/readyz"],
            "info": ["/v1/info"],
            "describe": ["/v1/describe"],
            "query": ["/v1/query"],
            "write": ["/v1/write"],
            "history": ["/v1/history"],
            "backup": ["/v1/backup"],
            "download_file": ["/v1/file"],
            "recall": ["/v1/recall"],
            "try_pattern": ["/v1/pattern"],
            "schema": ["/v1/schema"],
            "export": ["/v1/export"],
            "load": ["/v1/load"],
            "content": ["/v1/content"],
        }
        has = set(itertools.chain(*calls.values()))
        for kind in (honkdb.Client, honkdb.AsyncClient):
            for name in calls:
                self.assertTrue(name == "insert" or callable(getattr(kind, name)), name)
        # The list can be older than this client, so it says "later" for the newest calls.
        self.assertLessEqual(wanted, has)
        self.assertLessEqual(has - wanted, later)
        self.assertLessEqual(later, has)


if __name__ == "__main__":
    unittest.main()
