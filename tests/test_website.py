"""The content of a website, with false servers and with a real one."""

from __future__ import annotations

import json
import unittest
from decimal import Decimal
from typing import Any

import honkdb
from support import MARKER, Attack, RealServer, answer, both, silence

SAVED = {"committed": True, "inserted_ids": [], "change": 5}
TRIED = {"committed": False, "dry_run": True, "records": [], "more": 0}
LONG = 9007199254740993
PUBLISH = {"op": "publish", "documents": [1], "expected": None}
# The hash of a type or of shared settings is not a comparison with a record.
SHARED: list[Any] = [
    {"op": "set_settings", "name": "spacing", "settings": [], "expected": None},
    {"op": "delete_settings", "name": "spacing", "expected": "a hash"},
    {"op": "delete_type", "name": "hero", "expected": "a hash"},
]
TYPES: list[dict[str, Any]] = [
    {
        "op": "set_type",
        "name": "page",
        "definition": {
            "document": True,
            "slots": [{"name": "main"}],
            "settings": [{"name": "title", "type": "text"}],
            "head": {"title": "title", "lang": "en"},
            "template": [{"slot": "main"}],
        },
    },
    {
        "op": "set_type",
        "name": "text",
        "definition": {
            "settings": [{"name": "text", "type": "text"}, {"name": "size", "type": "number"}],
            "template": [{"tag": "p", "children": [{"value": "text"}]}],
        },
    },
]


def page_of(path: str, text: str) -> dict[str, Any]:
    inner = {"type": "text", "as": path, "settings": {"text": text, "size": 0.1}}
    block = {"type": "page", "settings": {"title": path}, "slots": {"main": [inner]}}
    return {"op": "add_document", "path": path, "block": block}


def body_of(request: bytes) -> Any:
    return json.loads(request.partition(b"\r\n\r\n")[2])


class Website(Attack):
    @both
    def test_the_requests(self, kind) -> None:
        server = self.false(answer({"pages": []}))
        with kind(server.url, MARKER) as client:
            client.content("pages")
            client.content("pages", {"path": "index", "version": LONG})
            client.content("types", {"names": ("page",), "schema": False}, timeout=5)
            client.content("a_later_question", {"of": 1})
        self.assertEqual(
            [body_of(request) for request in server.requests],
            [
                {"ask": "pages"},
                {"ask": "pages", "path": "index", "version": LONG},
                {"ask": "types", "names": ["page"], "schema": False},
                {"ask": "a_later_question", "of": 1},
            ],
        )
        self.assertTrue(all(one.startswith(b"POST /v1/content ") for one in server.requests))

    @both
    def test_a_lost_member_is_not_sent(self, kind) -> None:
        server = self.false(silence)
        with kind(server.url, MARKER) as client:
            for value in (None, "", " ", "\u0085", [], ()):
                error = self.fails(
                    honkdb.ConfigError, lambda x=value: client.content("pages", {"path": x})
                )
                self.assertIn("leave it out", str(error))
            wrong: list[Any] = ["index", ["index"], 1, {1: "a"}, {"ask": "drafts"}]
            wrong += [{"path": MARKER.encode}]
            for members in wrong:
                self.fails(honkdb.ConfigError, lambda x=members: client.content("pages", x))
            for ask in (None, "", " ", 1, {"ask": "pages"}):
                self.fails(honkdb.ConfigError, lambda x=ask: client.content(x))
        self.assertEqual(server.requests, [])

    @both
    def test_the_numbers_keep_their_digits(self, kind) -> None:
        numbers = [LONG, -LONG, 1, 0.1, 1.5e300, 12345678901234567890]
        body = {"blocks": [{"id": LONG, "settings": {"n": numbers}}], "next": {"before": LONG}}
        server = self.false(answer(body))
        with kind(server.url, MARKER) as client:
            found = client.content("draft", {"document": 1})
            self.assertEqual(found.answer, body)
            got = found.answer["blocks"][0]["settings"]["n"]
            self.assertEqual([type(one) for one in got], [type(one) for one in numbers])
            # The place goes back to the server without a change.
            client.content("versions", found.next)
        self.assertEqual(body_of(server.requests[1]), {"ask": "versions", "before": LONG})
        content = [{"document": LONG, "size": 0.5}]
        with kind(self.false(answer(SAVED | {"content": content})).url, MARKER) as client:
            saved = client.write([{"op": "delete_document", "document": LONG, "seen": 1}])
        self.assertEqual(saved.content, content)
        self.assertNotIsInstance(saved.content[0]["size"], Decimal)

    @both
    def test_a_wrong_answer(self, kind) -> None:
        # With a wrong place, a loop would read the first part again and again.
        bodies: list[Any] = [[], 1, None]
        bodies += [{"next": one} for one in (1, "x", [], {}, {"after": None}, False)]
        for body in bodies:
            server = self.false(answer(body))
            with self.subTest(body), kind(server.url, MARKER) as client:
                self.fails(honkdb.ProtocolError, lambda c=client: c.content("pages"))
        with kind(self.false(answer({"next": None})).url, MARKER) as client:
            self.assertIsNone(client.content("pages").next)
        start = json.dumps(SAVED).encode()[:-1]
        for number in (b"1e999", b"-1e999"):
            server = self.false(answer(b'{"pages":[{"size":%b}]}' % number))
            with self.subTest(number), kind(server.url, MARKER) as client:
                error = self.fails(honkdb.ProtocolError, lambda c=client: c.content("pages"))
                self.assertIn("too large", str(error))
            server = self.false(answer(start + b',"content":[{"size":%b}]}' % number))
            with self.subTest(number), kind(server.url, MARKER) as client:
                self.fails(honkdb.UnknownOutcomeError, lambda c=client: c.write([PUBLISH]))

    @both
    def test_no_part_is_in_a_log(self, kind) -> None:
        body = {"pages": [{"html": MARKER}], "next": {"after": MARKER}}
        with kind(self.false(answer(body)).url, MARKER) as client:
            found = client.content("pages")
        self.assertEqual(found.answer["pages"][0]["html"], MARKER)
        self.assertNotIn(MARKER, repr(found))
        with kind(self.false(answer(SAVED | {"content": [{"a": MARKER}]})).url, MARKER) as client:
            done = client.write([PUBLISH])
        self.assertEqual(done.content, [{"a": MARKER}])
        self.assertNotIn(MARKER, repr(done))

    @both
    def test_the_results_of_the_changes(self, kind) -> None:
        other = {"op": "delete", "collection": "a", "id": 1}
        one, two = {"version": 1}, {"version": 2}
        for body, call in ((SAVED, "write"), (TRIED, "dry_run")):
            error = honkdb.UnknownOutcomeError if call == "write" else honkdb.ProtocolError
            cases: list[tuple[list[Any], dict[str, Any], Any]] = [
                ([PUBLISH, other], {"content": [one]}, [one]),
                ([PUBLISH, PUBLISH], {"content": [one, two]}, [one, two]),
                ([other], {}, []),
                ([{"op": "create_content"}], {}, []),
                # The write can be saved, so a missing member is not an error.
                ([PUBLISH], {}, None),
                (SHARED, {"content": [one, two, one]}, [one, two, one]),
                (SHARED, {"content": [one]}, error),
                ([PUBLISH, PUBLISH], {"content": [one]}, error),
                ([PUBLISH], {"content": [one, two]}, error),
                ([PUBLISH], {"content": [1]}, error),
                ([PUBLISH], {"content": None}, error),
                # An operation that is newer than this client.
                ([{"op": "later"}, PUBLISH], {"content": [one, two]}, [one, two]),
            ]
            for changes, members, wanted in cases:
                server = self.false(answer(body | members))
                with self.subTest(call, members=members), kind(server.url, MARKER) as client:
                    if wanted is error:
                        self.fails(error, lambda c=client, x=changes: getattr(c, call)(x))
                    else:
                        self.assertEqual(getattr(client, call)(changes).content, wanted)


class Real(unittest.TestCase):
    @both
    def test_a_page_from_its_first_draft_to_its_visitors(self, kind) -> None:
        server = RealServer()
        self.addCleanup(server.close)
        tokens = {role: server.add_token(role, role) for role in ("read", "write")}
        with (
            kind(server.url, server.token) as admin,
            kind(server.url, tokens["write"]) as writer,
            kind(server.url, tokens["read"]) as reader,
        ):
            with self.assertRaises(honkdb.RequestError):
                admin.content("documents")
            admin.write([{"op": "create_content"}])
            made = admin.write([*TYPES, page_of("index", "Hello"), page_of("about", "Us")])
            assert made.content
            index, about = made.content[2:]
            block = index["names"]["index"]
            outline = writer.content("outline", {"path": "index"}).answer
            self.assertIn('main: text "Hello"', outline["outline"])
            change = {"op": "set_block", "block": block, "seen": outline["revision"]}
            saved = writer.write([change | {"settings": {"text": "Hi & bye"}}])
            assert saved.content
            self.assertIs(saved.content[0]["changed"], True)
            with self.assertRaises(honkdb.RecordChangedError):
                writer.write([change | {"settings": {"text": "Lost"}}])
            found = reader.content("block", {"block": block}).answer
            self.assertEqual(found["settings"], {"text": "Hi & bye", "size": 0.1})

            with self.assertRaises(honkdb.RequestError) as caught:
                reader.content("pages")
            self.assertEqual(caught.exception.code, "record_not_found")
            publish = PUBLISH | {"documents": [index["document"], about["document"]]}
            tried = writer.dry_run([publish])
            assert tried.content
            publish["sha256"] = tried.content[0]["sha256"]
            with self.assertRaises(honkdb.AuthError):
                writer.write([publish])
            done = admin.write([publish])
            assert done.content
            pages = reader.content("pages")
            self.assertIsNone(pages.next)
            self.assertEqual(pages.answer["version"], done.content[0]["version"])
            self.assertEqual([one["path"] for one in pages.answer["pages"]], ["about", "index"])
            self.assertIn("<p>Hi &amp; bye</p>", pages.answer["pages"][1]["html"])
            for ask, members in (("nothing", {}), ("pages", {"paht": "index"})):
                with self.assertRaises(honkdb.RequestError):
                    reader.content(ask, members)

    @both
    def test_a_list_with_several_parts(self, kind) -> None:
        server = RealServer()
        self.addCleanup(server.close)
        with kind(server.url, server.token) as admin:
            admin.write([{"op": "create_content"}, *TYPES])
            # The server gives at most 20 blocks that have the words.
            admin.write([page_of(f"page{at}", "same words") for at in range(45)])
            sizes, seen = [], set()
            place: dict[str, Any] | None = {}
            while place is not None:
                part = admin.content("find", {"words": "same words", **place})
                sizes.append(len(part.answer["blocks"]))
                seen |= {one["block"] for one in part.answer["blocks"]}
                place = part.next
        self.assertEqual((sizes, len(seen)), ([20, 20, 5], 45))


if __name__ == "__main__":
    unittest.main()
