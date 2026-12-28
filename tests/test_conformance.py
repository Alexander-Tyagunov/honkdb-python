"""The cases of HonkDB in ``conformance``, sent with the clients.

The README of ``tests/conformance`` in HonkDB has the form of a case. A client cannot send each
case: it has no way to write a wrong header, for example. Such a case is left out for a reason of
``Left``, and the test prints how many. From the answer, a test sees only what the client gives to
its caller, so it writes the body again from that.
"""

from __future__ import annotations

import hashlib
import json
import re
import unittest
from collections import Counter
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl, unquote

import honkdb
import programs
from support import Person, RealServer, both

CASES = programs.PACKAGE / "conformance"
MEMBERS = set("name method path token signed json parts headers raw times answer".split())
ANSWER_MEMBERS = set("status code json has lacks headers text same_as".split())
# The client has no operation for these. A new address must be here or in ``action_of``.
OTHER_PATHS = {"/v1/none", "/metrics", "/v1/join", "/v1/sign", "/v1/renew", "/v1/users"}
# The cases of this file select the key themselves, and a client does not let its caller do that.
OTHER_FILES = {"repeat"}
# Later cases need these changes, which have a key.
CHANGES = {
    "add fields: a fill",
    "labels with a key",
    "rename: a field, and a record with the new name",
    "rename: a write before the next renames",
}
# What the client fills in when the server leaves it out.
EMPTY = {"types": {}, "defaults": [], "triggers": [], "defaults_complete": True}


ONLY_DRY_RUN = ("roles_changed", "outside", "older_versions", "reuse_risk")


class Left(Exception):
    """The client cannot send this case. The text is the reason."""


def read(name: str) -> dict[str, Any]:
    return json.loads((CASES / f"{name}.json").read_text("utf-8"))


def body_of(case: dict[str, Any]) -> str:
    parts = case.get("parts", [])
    return "".join(p if isinstance(p, str) else p["repeat"] * p["times"] for p in parts)


def only(body: dict[str, Any], *names: str) -> dict[str, Any]:
    if not set(body) <= set(names):
        raise Left("a member that the client never sends")
    return body


def number_of(id: Any) -> int:
    if str(int(id)) != str(id):
        raise Left("an id that the client never writes")
    return int(id)


def token_of(case: dict[str, Any], tokens: dict[str, str]) -> str:
    """Takes the header out of the case when it has only another token."""
    for header in case.get("headers", []):
        if header[0] == "Authorization" and header[1].startswith("Bearer hnk_"):
            case["headers"].remove(header)
            return header[1].removeprefix("Bearer ")
    if "token" not in case:
        raise Left("no token")
    return tokens[case["token"]]


def load_of(case: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Returns the first line of a load and its changes."""

    def once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        if len(dict(pairs)) != len(pairs):
            raise ValueError
        return dict(pairs)

    lines = body_of(case).removesuffix("\n").split("\n")
    try:
        head, *changes = [json.loads(line, object_pairs_hook=once) for line in lines]
    except ValueError:
        raise Left("a line that the client never writes") from None
    return only(head, "dry_run", "reason", "create"), changes


def param(value: Any) -> Any:
    if isinstance(value, dict):
        return honkdb.Param(value["type"], value["value"])
    if isinstance(value, float):
        raise Left("the client gives this value a type")
    return [param(one) for one in value] if isinstance(value, list) else value


Action = Callable[[Any], dict[str, Any]]


def action_of(case: dict[str, Any]) -> Action:
    """Returns the call of the client for a case. The call returns the body, written again."""
    path, _, query = case["path"].partition("?")
    method, headers = case.get("method", "POST"), dict(case.get("headers", []))
    if path == "/v1/file":
        return file_action(case, method, query, headers)
    if case["name"] in CHANGES:
        # The client selects its keys itself.
        del headers["Idempotency-Key"]
    if headers:
        raise Left("a header that the client never sends")
    if (method, path) == ("GET", "/v1/info"):
        return lambda client: of_info(client.info())
    if (method, path) == ("POST", "/v1/backup"):
        return lambda client: with_others(client.backup())
    if (method, path) == ("GET", "/v1/schema"):
        return lambda client: of_schema(client.schema())
    if method == "POST" and path == "/v1/schema":
        raise Left("another method")
    if path == "/v1/load":
        head, changes = load_of(case)
        if head.pop("dry_run", False):
            return lambda client: of_dry_load(client.dry_run_load(changes, **head))
        return lambda client: of_load(client.load(changes, **head))
    if method != "POST":
        raise Left("another method")
    if "json" not in case:
        raise Left("a body that the client never writes")
    body = case["json"]
    if path == "/v1/query":
        only(body, "query", "params", "max_rows", "zone")
        params = {name: param(value) for name, value in body.get("params", {}).items()}
        more = {name: body[name] for name in ("max_rows", "zone") if name in body}
        return lambda client: of_query(client.query(body["query"], params, **more))
    if case["name"].startswith("numbers in json: read "):
        raise Left("a case after a write that the client never sends")
    if path == "/v1/export":
        only(body, "query", "params", "zone")
        params = {name: param(value) for name, value in body.get("params", {}).items()}
        return lambda client: of_export(client.export(body["query"], params))
    if path == "/v1/write" and body.get("dry_run"):
        only(body, "changes", "dry_run")
        return lambda client: of_dry_run(client.dry_run(body["changes"]))
    if path == "/v1/write":
        only(body, "changes", "reason")
        more = {"reason": body["reason"]} if "reason" in body else {}
        return lambda client: of_write(client.write(body["changes"], **more))
    if path == "/v1/recall":
        names = "text vector topic about space pinned from_others limit max_bytes".split()
        names += ["record", "ids", "steps"]
        if None in only(body, *names).values():
            raise Left("a null that the client never sends")
        more = dict(body)
        if "vector" in more:
            more["vector"] = honkdb.Vector(**more["vector"])
        return lambda client: of_recall(client.recall(**more))
    if path == "/v1/pattern":
        column = only(body, "pattern", "values", "column").get("column", {})
        texts = body.get("values", [])
        return lambda client: of_pattern(client.try_pattern(body["pattern"], texts, **column))
    if path == "/v1/history":
        more = dict(only(body, "collection", "id", "change", "before", "limit"))
        if "id" in more:
            more["id"] = number_of(more["id"])
        return lambda client: of_history(client.history(**more))
    raise AssertionError(f"no rule for the address {path}")


def file_action(case: dict[str, Any], method: str, query: str, headers: dict[str, str]) -> Action:
    parts = parse_qsl(query)
    expected = {}
    if method == "PUT" and parts[-1:] == [("expected", "null")]:
        expected = {"expected": honkdb.NO_FILE}
    elif parts[-1:] == [("expected", "sha256")] and "Honk-File-Expected" in headers:
        expected = {"expected": headers.pop("Honk-File-Expected")}
    if expected:
        parts.pop()
    if [name for name, _ in parts] != ["collection", "id", "field"]:
        raise Left("an address that the client never writes")
    collection, id, field = (value for _, value in parts)
    place = (collection, number_of(id), field)
    if method == "GET":
        if headers:
            raise Left("a header that the client never sends")
        return lambda client: of_download(client.download_file(*place))
    if method != "PUT" or "Honk-File-Name" not in headers:
        raise Left("a file without a name")
    name, kind = unquote(headers.pop("Honk-File-Name")), headers.pop("Content-Type", None)
    if headers:
        raise Left("a header that the client never sends")
    more = {"name": name, "content": body_of(case).encode(), "media_type": kind}
    more |= expected
    return lambda client: of_change(client.upload_file(*place, **more))


# The body, written again from what the client returns.


def vars_of(value: Any) -> dict[str, Any]:
    return {name: getattr(value, name) for name in value.__slots__}


def with_others(value: Any) -> dict[str, Any]:
    """The members of an object, and next to them the ones that the client does not read."""
    found = {name: part for name, part in vars_of(value).items() if part is not None}
    others = found.pop("other")
    assert not found.keys() & others.keys()
    return found | dict(others)


def of_info(info: honkdb.ServerInfo) -> dict[str, Any]:
    body = with_others(info)
    if not body["schema_changes"]:
        del body["schema_changes"]
    if "key_seconds" in body:
        body["idempotency"] = {"seconds": body.pop("key_seconds")}
    if not body["memory"]:
        del body["memory"]
    return body


def of_added(result: Any) -> dict[str, Any]:
    """The client has an empty list, or None after a repeated answer, for a missing member."""
    parts = {name: getattr(result, name) for name in ("added_fields", "second_links")}
    found = {name: [with_others(one) for one in part] for name, part in parts.items() if part}
    if result.renamed:
        found["renamed"] = [with_others(one) | {"field": one.field} for one in result.renamed]
    for name in ("schema_kept", "note", *ONLY_DRY_RUN):
        if getattr(result, name, None):
            found[name] = getattr(result, name)
    if result.notes:
        notes = [with_others(note) | {"id": text_of(note.id, "int")} for note in result.notes]
        found["notes"] = notes
    return found


def text_of(value: Any, kind: str) -> Any:
    """Writes a value as the server does. It also shows that the client gave it the right type."""
    if value is None:
        return None
    if kind == "int" or kind.startswith("link "):
        assert type(value) is int, kind
        return str(value)
    if kind == "decimal" or kind.startswith("money "):
        assert type(value) is Decimal, kind
        return format(value, "f")
    return value


def of_query(result: honkdb.Result) -> dict[str, Any]:
    rows = [[text_of(v, k) for v, k in zip(row, result.types, strict=True)] for row in result.rows]
    columns, types = list(result.columns), list(result.types)
    body = {"columns": columns, "types": types, "rows": rows, "stats": with_others(result.stats)}
    return body | dict(result.other)


def of_export(export: Any) -> dict[str, Any]:
    lines = [{"columns": list(export.columns), "types": list(export.types)}]
    with export:
        for row in export:
            lines.append([text_of(v, k) for v, k in zip(row, export.types, strict=True)])
    lines.append({"end": True, "rows": len(lines) - 1})
    return {"$text": "".join(json.dumps(one, separators=(",", ":")) + "\n" for one in lines)}


def of_dry_load(result: honkdb.LoadDryRun) -> dict[str, Any]:
    return with_others(result) | {"committed": False, "dry_run": True}


def of_load(result: honkdb.LoadResult) -> dict[str, Any]:
    body = with_others(result) | {"committed": True}
    assert body.pop("replayed") is False
    refs = {label: text_of(id, "int") for label, id in body.pop("refs").items()}
    return body | ({"refs": refs} if refs else {})


def of_schema(schema: honkdb.Schema) -> dict[str, Any]:
    body = with_others(schema)
    if body.pop("is_history_told"):
        days = {"days": schema.history.days} if schema.history else None
        body["history"] = days and with_others(schema.history) | days
    role = {"database_role": schema.caller.database_role}
    body["caller"] = without_empty(with_others(schema.caller) | role, "can_remember")
    collections = []
    for one in schema.collections:
        parts = with_others(one) | {"count": one.count}
        parts["fields"] = [without_empty(with_others(field), "choices") for field in one.fields]
        parts["computed"] = [with_others(part) for part in one.computed]
        parts["checks"] = [with_others(part) for part in one.checks]
        collections.append(without_empty(parts, "memory"))
    return body | {"collections": collections}


def without_empty(body: dict[str, Any], *names: str) -> dict[str, Any]:
    """The client fills these members in when the server leaves them out."""
    return {name: value for name, value in body.items() if value or name not in names}


def of_entries(entries: list[dict], types: dict, collection: str | None = None) -> list[dict]:
    found = []
    for entry in entries:
        entry = dict(entry)
        if entry.get("id") is not None:
            entry["id"] = text_of(entry["id"], "int")
        fields = types.get(entry.get("collection", collection), {})
        for state in ("before", "after", "record"):
            if isinstance(entry.get(state), dict):
                values = entry[state].items()
                entry[state] = {name: text_of(v, fields.get(name, "")) for name, v in values}
        found.append(entry)
    return found


def of_change(change: int | None) -> dict[str, Any]:
    return {"committed": True} | ({} if change is None else {"change": change})


def of_write(result: honkdb.WriteResult) -> dict[str, Any]:
    more = of_added(result) | dict(result.other)
    return of_change(result.change) | more | {
        "inserted_ids": [text_of(id, "int") for id in result.inserted_ids],
        "types": result.types,
        "defaults": of_entries(result.defaults, result.types),
        "defaults_complete": result.defaults_complete,
        "triggers": result.triggers,
    }


def of_dry_run(result: honkdb.DryRunResult) -> dict[str, Any]:
    records = of_entries(result.records, result.types)
    body = {"types": result.types, "records": records, "more": result.more}
    body |= of_added(result) | dict(result.other)
    return body | {"committed": False, "dry_run": True, "triggers": result.triggers}


def of_recall(result: honkdb.RecallResult) -> dict[str, Any]:
    notes = []
    for note in result.notes:
        body = with_others(note) | {"id": text_of(note.id, "int")}
        links = [text_of(id, "int") for id in body.pop("links")]
        body |= {"links": links} if links else {}
        if note.record is not None:
            body["record"] = text_of(note.record, "int")
        if not note.cites:
            del body["cites"]
        notes.append({n: v for n, v in body.items() if n != "pinned" or v})
    body = {"notes": notes, "more": result.more, "from_others": result.from_others}
    steps = [with_others(step) for step in result.steps]
    for step in steps:
        if "note" in step:
            step["note"] = text_of(step["note"], "int")
        if "from_step" in step:
            step["from"] = step.pop("from_step")
    body |= {"steps": steps} if steps else {}
    return body | dict(result.other)


def of_pattern(result: honkdb.PatternResult) -> dict[str, Any]:
    body = with_others(result)
    body |= {name: [with_others(one) for one in body[name]] for name in ("parts", "values")}
    if result.column:
        examples = [with_others(one) for one in result.column.examples]
        examples = [one | {"id": text_of(one["id"], "int")} for one in examples]
        body["column"] = with_others(result.column) | {"examples": examples}
    return body


def of_history(page: honkdb.HistoryPage) -> dict[str, Any]:
    # For one record, the entries do not have its collection, but ``types`` has only that one.
    collection = next(iter(page.types)) if len(page.types) == 1 else None
    entries = of_entries(page.entries, page.types, collection)
    return {"types": page.types, "changes": entries, "more": page.more} | dict(page.other)


def of_download(download: honkdb.Download) -> dict[str, Any]:
    text = download.content.decode()
    return {"$text": text, "$name": download.name, "$sha256": download.sha256}


def of_error(error: honkdb.HonkError) -> dict[str, Any]:
    message = error.server_message()
    assert message, f"the client has no message of the server: {error}"
    found = {name: value for name, value in vars_of(message).items() if value is not None}
    return {"error": {"code": error.code, **found}}


# The comparison.


def fits(wanted: Any, got: Any, is_part: bool) -> bool:
    if wanted == "$any":
        return True
    if wanted == "$count":
        return type(got) is int and got >= 0
    if wanted == "$text":
        return type(got) is str and got != ""
    if type(wanted) is not type(got):
        return False
    if isinstance(wanted, dict):
        has_all = wanted.keys() <= got.keys() if is_part else wanted.keys() == got.keys()
        return has_all and all(fits(value, got[name], is_part) for name, value in wanted.items())
    if isinstance(wanted, list):
        pairs = zip(wanted, got, strict=False)
        return len(wanted) == len(got) and all(fits(a, b, is_part) for a, b in pairs)
    return wanted == got


def filled(body: Any) -> Any:
    """Leaves out what is the same as a missing member for the client."""
    if not isinstance(body, dict):
        return body
    # ``state`` is a draft, and the client does not give it to its caller.
    return {n: v for n, v in body.items() if n != "state" and (n not in EMPTY or v != EMPTY[n])}


def has_path(body: Any, path: str) -> bool:
    for name in path.split("."):
        if isinstance(body, list) and name.isdigit() and int(name) < len(body):
            body = body[int(name)]
        elif isinstance(body, dict) and name in body:
            body = body[name]
        else:
            return False
    return True


def kind_of(error: honkdb.HonkError) -> type[honkdb.HonkError]:
    status = error.status or 0
    if error.code == "record_changed":
        return honkdb.RecordChangedError
    if error.code == "roles_can_use":
        return honkdb.RolesCanUseError
    if error.code == "note_exists":
        return honkdb.NoteExistsError
    if status in (401, 403):
        return honkdb.AuthError
    if status in (429, 503):
        return honkdb.BusyError
    return honkdb.RequestError if status < 500 else honkdb.ServerError


def problems(wanted: dict[str, Any], status: int, body: dict[str, Any]) -> list[str]:
    found = []
    if status != wanted["status"]:
        found.append("status")
    if "code" in wanted and body.get("error", {}).get("code") != wanted["code"]:
        found.append("code")
    if "json" in wanted and not fits(filled(wanted["json"]), filled(body), False):
        found.append("json")
    if "has" in wanted and not fits(wanted["has"], body, True):
        found.append("has")
    if "text" in wanted and body.get("$text") != wanted["text"]:
        found.append("text")
    found += [f"it has {path}" for path in wanted.get("lacks", []) if has_path(body, path)]
    name = wanted.get("headers", {}).get("content-disposition")
    if name and body.get("$name") != unquote(name.split("''")[1]):
        found.append("the name of the file")
    hash = wanted.get("headers", {}).get("honk-file-sha256")
    if hash and body.get("$sha256") != hash:
        found.append("the hash of the file")
    return found


def without_id(case: dict[str, Any], body: dict[str, Any]) -> str:
    """The error can repeat the id that the client sent."""
    changes = case.get("json", {}).get("changes") or []
    if case["path"] == "/v1/load":
        changes = load_of(case)[1]
    ids = {change["id"] for change in changes if "id" in change}
    ids |= {value for name, value in parse_qsl(case["path"].partition("?")[2]) if name == "id"}
    text = json.dumps(body, sort_keys=True)
    for id in ids:
        text = re.sub(rf"\b(record|orders) {re.escape(str(id))}\b", r"\1 $id", text)
    return text


def same_part(answer: tuple[int, dict[str, Any]]) -> tuple[int, dict[str, Any]]:
    """Each server gives a role another version of the schema."""
    status, body = answer
    return status, {n: v for n, v in body.items() if "caller" not in body or n != "version"}


def prepare(case: dict[str, Any], client_of: Callable[[dict], Any]) -> tuple[Any, Action]:
    if case.get("raw"):
        raise Left("raw")
    if case["path"].partition("?")[0] in OTHER_PATHS:
        raise Left("no operation for the address")
    # The client sends a value of its own, and compares it.
    case["headers"] = [
        [name, value]
        for name, value in case.get("headers", [])
        if name != "Honk-Request-Check" or not re.fullmatch("[0-9a-f]{32}", value)
    ]
    if case["name"].startswith("floats: ") and "parts" in case:
        # Later cases need this change. The client writes the same number with fewer digits.
        case["json"] = json.loads(body_of(case), parse_int=float)
        case["headers"] = []
    # First the token, which takes its header out of the case.
    client = client_of(case)
    return client, action_of(case)


class Conformance(unittest.TestCase):
    def start(
        self, kind: Any, options: list[str], more: list[dict]
    ) -> tuple[Callable[[dict], Any], dict[str, Person]]:
        """Starts a server with the data of ``setup.json``.

        Returns a function for its clients, and the people, who can sign.
        """
        setup = read("setup")
        changes = [*setup["changes"], *more]
        server = RealServer(*setup["options"], *options, changes=changes)
        self.addCleanup(server.close)
        # The name of the person is in the notes and in the history.
        server.remove_user("admin")
        tokens: dict[str, str] = {}
        people: dict[str, Person] = {}
        for name, role in setup["tokens"].items():
            knowledge = setup["knowledge"].get(name, "none")
            if name in setup["people"]:
                password = server.add_user(name, role, knowledge, "--person", "--again")
                people[name] = Person(server, password)
                tokens[name] = people[name].token
            else:
                tokens[name] = server.add_user(name, role, knowledge)
        clients: dict[str, Any] = {}

        def client_of(case: dict[str, Any]) -> Any:
            token = token_of(case, tokens)
            if token not in clients:
                # Without a repeat, each case is one request.
                try:
                    clients[token] = kind(server.url, token, retries=0)
                except honkdb.ConfigError:
                    raise Left("a token that the client refuses") from None
                clients[token].__enter__()
                self.addCleanup(clients[token].__exit__, None, None, None)
            return clients[token]

        return client_of, people

    def send(self, client: Any, case: dict[str, Any], action: Action) -> tuple[int, dict]:
        try:
            return 200, action(client)
        except honkdb.ConfigError:
            # The client saw the problem before the server, which must refuse it too.
            # The server sees 0 as the id of a missing record.
            refusals = (400, 404, 413) if "id=0&" in case["path"] else (400, 413)
            self.assertIn(case["answer"]["status"], refusals, case["name"])
            return case["answer"]["status"], {}
        except honkdb.HonkError as error:
            self.assertIsNotNone(error.status, f"{case['name']}: {error}")
            self.assertIs(type(error), kind_of(error), case["name"])
            return error.status, of_error(error)

    def check(self, kind: Any, name: str) -> Counter[str]:
        file = read(name)
        options = file.get("options", [])
        client_of, people = self.start(kind, options, [])
        other, others = None, {}
        if "other" in file:
            other, others = self.start(kind, options, file["other"])
        earlier: dict[str, str] = {}
        counts: Counter[str] = Counter()
        failures = []
        for case in file["cases"]:
            self.assertLessEqual(set(case), MEMBERS, case["name"])
            self.assertLessEqual(set(case["answer"]), ANSWER_MEMBERS, case["name"])
            if case.get("signed"):
                # The client cannot sign, but later cases need the change.
                status, body = people[case["token"]].send(case["path"], case["json"])
                if others:
                    others[case["token"]].send(case["path"], case["json"])
                if problems(case["answer"], status, body):
                    failures.append(f"{case['name']}: {status} {body}")
                counts["signed, without the client"] += 1
                continue
            try:
                client, action = prepare(case, client_of)
            except Left as reason:
                counts[str(reason)] += 1
                continue
            for _ in range(case.get("times", 1)):
                status, body = self.send(client, case, action)
            counts["sent" if body else "refused by the client"] += 1
            wrong = problems(case["answer"], status, body) if body else []
            text = without_id(case, body)
            if earlier.get(case["answer"].get("same_as"), text) != text:
                wrong.append("not the same as the earlier case")
            again = self.send(other(case), case, action) if other else (status, body)
            if same_part(again) != same_part((status, body)):
                wrong.append("hidden data changes the answer")
            earlier[case["name"]] = text
            if wrong:
                failures.append(f"{case['name']}: {'; '.join(wrong)}\n    {status} {body}")
        self.assertFalse(failures, f"{name}.json\n" + "\n".join(failures))
        return counts

    @both
    def test_all_files(self, kind) -> None:
        names = sorted(path.stem for path in CASES.glob("*.json") if path.stem != "setup")
        self.assertTrue(names, f"{CASES} has no cases")
        # A damaged copy could test less.
        for line in (CASES / "SHA256SUMS").read_text().splitlines():
            digest, name = line.split("  ")
            self.assertEqual(hashlib.sha256((CASES / name).read_bytes()).hexdigest(), digest, name)
        for name in names:
            with self.subTest(file=name):
                if name in OTHER_FILES:
                    sent = [dict(case.get("headers", [])) for case in read(name)["cases"]]
                    self.assertTrue(any("Idempotency-Key" in headers for headers in sent))
                    continue
                counts = self.check(kind, name)
                self.doCleanups()
                print(f"{name}: {dict(counts)}")
                self.assertTrue(counts["sent"] or name == "connection")


if __name__ == "__main__":
    unittest.main()
