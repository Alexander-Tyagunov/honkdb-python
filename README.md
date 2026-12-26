# LobsterDB client for Python

The client talks to `lobster serve`. It has a normal and an async interface, and types for a type checker. It needs
Python 3.11 or later and no other package.

**There is no release yet.** The package is not published, and the names can change until then. The server needs version
1 of the [HTTP API](https://github.com/Alexander-Tyagunov/LobsterDB/blob/main/docs/api/README.md) and must support its
header `Lobster-Request-Check`. The client refuses the answers of other servers.

## Query

Make a token with the role `read`, see
[Tokens](https://github.com/Alexander-Tyagunov/LobsterDB/blob/main/docs/server.md#tokens). The program gets it from your
store for secrets, here in the variable `LOBSTER_TOKEN`.

```python
import os
from decimal import Decimal

import lobsterdb

with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    try:
        result = db.query(
            "products | where price > $least | sort -price | take 3 | select name, price",
            {"least": Decimal("5.00")},
        )
    except lobsterdb.LobsterError as error:
        raise SystemExit(f"No answer: {error}") from None
    for name, price in result:
        print(name, price)
```

```text
White Mug 139.49
Blue Pot 137.99
White Desk 136.99
```

**An error tool that records local variables can see the data that your program gives to the client.** It does not find
the token in the variables of the client, but it can find it in your own ones.

## Change a record

`edit` reads the fields that you name, gives them to your function and saves what it returns. When another program
changed one of these fields in the meantime, the client reads them again and runs the function again, so no change gets
lost. This needs a token with the role `write`. **This example changes item 2.** Try it with the demo shop.

```python
import os

import lobsterdb

with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    try:
        db.edit("items", 2, ["quantity"], lambda item: {"quantity": item["quantity"] + 1})
    except lobsterdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: look before you do it again") from None
    except lobsterdb.LobsterError as error:
        raise SystemExit(f"Not saved: {error}") from None
    print("item 2 has one more")
```

```text
item 2 has one more
```

**The function can run up to 5 times.** So it must not send a mail, charge money or do anything else outside the
database. The [guide](docs/guide.md#change-a-record) has the rules.

## Write

All changes of one call are saved, or none. This needs a token with the role `write`. **This example changes product 1
and deletes item 1.** Try it with the demo shop.

```python
import os
from decimal import Decimal
from typing import Any

import lobsterdb

price = Decimal("24.50")
changes: list[dict[str, Any]] = [
    {"op": "insert", "collection": "products", "record": {"name": "Lamp", "price": price}},
    {"op": "update", "collection": "products", "id": 1, "record": {"price": price}},
    {"op": "delete", "collection": "items", "id": 1},
]
with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    try:
        preview = db.dry_run(changes)
        for record in preview.records:
            print(record["id"], record["before"], "->", record["after"])
        saved = db.write(changes, reason="new prices")
    except lobsterdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: look before you send it again") from None
    except lobsterdb.LobsterError as error:
        raise SystemExit(f"Not saved: {error}") from None
    print("the new product has the id", saved.inserted_ids[0])
```

```text
501 None -> {'name': 'Lamp', 'category': None, 'price': Decimal('24.5')}
1 {'price': Decimal('61.49')} -> {'price': Decimal('24.5')}
1 {'order': 1, 'product': 22, 'quantity': 2, 'price': Decimal('22.49')} -> None
the new product has the id 501
```

The client sends each write one time. After an `UnknownOutcomeError`, the changes can be saved or not. The
[guide](docs/guide.md#when-the-answer-is-lost) shows how to find out, and how the client can [send a write again with a
key](docs/guide.md#send-a-write-again-with-a-key).

## Security

- Put each value into the second argument of `query`, and never into the text of the query.
- For another computer, the address needs `https`. The client connects to `localhost` as 127.0.0.1, never ::1.
- Use plain http only on the same computer, and start the server before the client. On a computer that other people use,
  don't leave a client running while the server is stopped.
- Give the client a token with the smallest role that is sufficient.

[SECURITY.md](SECURITY.md) says how to report a problem, and what the client does not protect.

## Documents

- [Guide](docs/guide.md): values, exports, writes, loads, new fields and names, the schema, files, errors, connections
  and limits
- [Compatibility](COMPATIBILITY.md): which versions the tests ran with, and what is not tested
- [Changes](CHANGELOG.md)
- [HTTP API](https://github.com/Alexander-Tyagunov/LobsterDB/blob/main/docs/api/README.md) and [query
  language](https://github.com/Alexander-Tyagunov/LobsterDB/blob/main/docs/lobsterquery.md) of LobsterDB

## Check a change

This needs `openssl`, the tools of [requirements-build.txt](requirements-build.txt) and
[requirements-dev.txt](requirements-dev.txt) and the program `lobster`, which `cargo build --release -p lobster-cli`
makes in the repository of LobsterDB. The script installs nothing and downloads nothing.

```bash
sh scripts/check.sh ../LobsterDB/target/release/lobster
```
