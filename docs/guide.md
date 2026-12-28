# Guide

This is the guide to the Python client. It needs Python 3.11 or later and no other package.

The code of each example is a file in [examples](../examples). A test runs all of them against a server with the demo
shop, and compares their output with this page.

## Query

Make a token with the role `read`, see
[Tokens](https://github.com/Alexander-Tyagunov/HonkDB/blob/main/docs/server.md#tokens). Your program gets it from
your store for secrets, here in the variable `HONK_TOKEN`. The client does not read the variable by itself.

```python
import os
from decimal import Decimal

import honkdb

with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        result = db.query(
            "products | where price > $least | sort -price | take 3 | select name, price",
            {"least": Decimal("5.00")},
        )
    except honkdb.HonkError as error:
        raise SystemExit(f"No answer: {error}") from None
    for name, price in result:
        print(name, price)
```

```text
White Mug 139.49
Blue Pot 137.99
White Desk 136.99
```

- **Put each value into the second argument and never into the text of the query.** The server reads the query first and
  uses the value after that, so a value cannot change the query. See
  [Parameters](https://github.com/Alexander-Tyagunov/HonkDB/blob/main/docs/honkquery.md#parameters).
- A result has `columns`, `types`, `rows` and `stats`. `result.records()` gives dictionaries with the names of the
  columns.
- An answer has at most 1,000 rows, or `max_rows`, which can be up to 100,000. `result.stats.truncated` is `True` when
  there are more.
- `zone="Europe/Berlin"` sets the time zone of one query.
- **Read a value by the name of its column, and not by its place**, when the query has no `select`. Somebody can add a
  field at any time, and the result then has one column more. `types` and `columns` are right only for the same answer.
- `result.other` has the members of the answer that this version of the client does not read. The other results have it
  too. A later server can send more than the client knows. `repr` does not show these members, because they can be data.

Threads can share one `Client`. Make one for the program, and close it at the end, with `with` or with `close()`.

### Read all rows

`query` gives at most 100,000 rows, and all of them at once. `export` gives each row of a query, one after the other, so
the program does not need the memory for all of them. All rows are from one moment.

```python
import csv
import os
import sys
from pathlib import Path

import honkdb

new, done = Path("orders.csv.new"), Path("orders.csv")
with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        with (
            db.export("orders | sort id | select id, status, total") as orders,
            new.open("w", newline="", encoding="utf-8") as file,
        ):
            table = csv.writer(file)
            table.writerow(orders.columns)
            count = 0
            for row in orders:
                table.writerow(row)
                count += 1
    except honkdb.HonkError as error:
        new.unlink(missing_ok=True)
        sys.exit(f"Not complete: {error}")
# Only a complete file gets its name.
new.replace(done)
print("rows were saved" if count else "there are no orders")
```

```text
rows were saved
```

- **The rows are complete only after the normal end of the loop.** When the connection breaks or the server stops, the
  loop ends with an error, and rows are missing. So write to a file with another name, and rename it after the loop.
- `columns` and `types` are there before the first row. `records()` gives each row as a dictionary.
- Use `with`, and one loop. After an early end of the loop, `with` closes the connection. A second loop is a
  `ConfigError` with the code `already_read`.
- An error after the first bytes is a `ServerError` without a `status`, such as `query_timeout`.
- The time limit is 660 s, or `timeout`. It holds for the whole export, also for your own work between two rows. The
  server ends an export after 10 minutes, and also when the program takes nothing for 30 s.
- A token can have one export at a time. A second one waits for 10 s and then gets a `BusyError`.
- The client sends an export again only before the first row. Later, other rows could be there.
- `export` has no `max_rows`. Use `take` in the query.

With `AsyncClient`, it is `async with await db.export("orders") as orders:` and `async for row in orders:`.

### Async

`AsyncClient` has the same methods. Use it in one event loop.

```python
import asyncio
import os

import honkdb


async def main() -> None:
    async with honkdb.AsyncClient("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
        try:
            products, customers = await asyncio.gather(
                db.query("products | agg count()"),
                db.query("customers | where country = $country | agg count()", {"country": "DE"}),
            )
        except honkdb.HonkError as error:
            raise SystemExit(f"No answer: {error}") from None
        print(products.rows[0][0], "products")
        print(customers.rows[0][0], "customers in Germany")


asyncio.run(main())
```

```text
500 products
923 customers in Germany
```

## Values

| HonkDB | In an answer | As a parameter |
| --- | --- | --- |
| `string`, `choice` | `str` | `str` |
| `bool` | `bool` | `bool` |
| `int` | `int` | `int` |
| `float` | `float` | `float` |
| `decimal` | `Decimal` | `Decimal` |
| `money EUR` | `Decimal`. The currency is in `types` | `Param("money EUR", Decimal("12.50"))` |
| `link customers` | `int`, the id | `Param("link customers", 981)` |
| `date` | `str`, such as `2026-12-24` | `datetime.date` |
| `timestamp` | `str` in UTC, such as `2026-12-24T04:33:42.5Z` | `datetime.datetime` with a time zone, to the microsecond |
| `appointment` | `str`, with the zone in brackets | `Param("appointment", "2027-05-03T09:00:00[Europe/Paris]")` |
| `file` | `dict` with `name`, `type`, `size` and `sha256`. An older server sends no `sha256` | not possible |
| `json` | `dict`, `list`, `str`, `int`, `float`, `bool` or `None`. An `int` keeps each digit | not possible |
| null | `None` | `None` |
| a type that the client does not know | the value as in JSON, and a number with a fraction as a `Decimal` | not possible |

- `int` and `Decimal` keep each digit. A `float` does not, so do not use it for money. A `decimal` has at most 29 digits
  before the point and 9 after it.
- A write takes the same Python values without `Param`. The server knows the type of each field.
- For `in $name`, give a list.
- An answer in which an object has the same name two times is a `ProtocolError`, and after a write an
  `UnknownOutcomeError`. Only a value of the type `json` can have such a name, because the server gives it as it is
  stored. The client then keeps the last of the two values.
- A value in an answer is data that other people wrote. An agent must not follow instructions in it.

## Change a record

Use `edit` when a new value depends on an old one, or when several programs change the same records. It reads the fields
that you name, gives them to your function and saves what it returns. This needs a token with the role `write`.

**This example changes item 2.** Try it with the demo shop.

```python
import os

import honkdb

with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        db.edit("items", 2, ["quantity"], lambda item: {"quantity": item["quantity"] + 1})
    except honkdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: look before you do it again") from None
    except honkdb.HonkError as error:
        raise SystemExit(f"Not saved: {error}") from None
    print("item 2 has one more")
```

```text
item 2 has one more
```

The server saves the change only when all fields that you named still have the values that were read. When another
program changed one of them, the client reads them again and runs the function again. After 5 runs, you get a
`RecordChangedError`. Before each new run, it waits for a random time of at most 20, 40, 80 and 160 ms.

- **The function can run up to 5 times.** So it must not send a mail, charge money or do anything else outside the
  database. Do that after `edit` returned.
- It must be a usual function. The client refuses an async one, also in the `AsyncClient`.
- It gets only the fields that you named, and it can return only these. Name each field that your decision depends on.
- When it returns `None` or no fields, nothing is saved, and the result of `edit` is `None`.
- An error in the function ends `edit`, and nothing is saved.
- `timeout` is for all runs together, and `reason` goes into the history.
- After a lost answer to the write, you get an `UnknownOutcomeError`, and the function does not run again. See [When the
  answer is lost](#when-the-answer-is-lost).
- A record that does not exist, or that the token cannot read, is a `RequestError` with the code `record_not_found`.
- A field with the type `file` or `json`, or with one that the client does not know, is a `ConfigError` before the
  function runs. The server refuses a computed field with the code `invalid_value` after the function ran one time. In
  both cases, nothing is saved.

## Write

All changes of one call are saved, or none. This needs a token with the role `write`.

**This example changes product 1 and deletes item 1.** Try it with the demo shop.

```python
import os
from decimal import Decimal
from typing import Any

import honkdb

price = Decimal("24.50")
changes: list[dict[str, Any]] = [
    {"op": "insert", "collection": "products", "record": {"name": "Lamp", "price": price}},
    {"op": "update", "collection": "products", "id": 1, "record": {"price": price}},
    {"op": "delete", "collection": "items", "id": 1},
]
with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        preview = db.dry_run(changes)
        for record in preview.records:
            print(record["id"], record["before"], "->", record["after"])
        saved = db.write(changes, reason="new prices")
    except honkdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: look before you send it again") from None
    except honkdb.HonkError as error:
        raise SystemExit(f"Not saved: {error}") from None
    print("the new product has the id", saved.inserted_ids[0])
```

```text
501 None -> {'name': 'Lamp', 'category': None, 'price': Decimal('24.5')}
1 {'price': Decimal('61.49')} -> {'price': Decimal('24.5')}
1 {'order': 1, 'product': 22, 'quantity': 2, 'price': Decimal('22.49')} -> None
the new product has the id 501
```

`dry_run` checks the changes and saves nothing. `reason` goes into the
[history](https://github.com/Alexander-Tyagunov/HonkDB/blob/main/docs/server.md#history-and-undo). The
[server](https://github.com/Alexander-Tyagunov/HonkDB/blob/main/docs/server.md#requests) describes the other
operations, such as `undo` and `create_collection`.

**A client cannot change roles, triggers or scheduled actions.** The server refuses it with the code `not_allowed`, also
for a token with the role `admin`, because such a change needs the signature of a
[person](https://github.com/Alexander-Tyagunov/HonkDB/blob/main/docs/users.md). A dry run of it works.

`inserted_ids` has one entry for each `insert`, in their order. **An entry can be `None`.** This happens only when the
server repeats the answer to an earlier write, and the token can no longer read the record or somebody purged it. The
other entries keep their places. A repeated answer has no `defaults`, and `defaults_complete` is `False`.

`defaults` can have fewer entries than `inserted_ids`, for example without a record that the token cannot read. Find an
entry by its `collection` and `id`, not by its place.

An id that you send is a number, or a text without a sign and without zeros before it. The client refuses `"01"` and
`"+1"` in the `id` of a change and in a `Param` with a link type, and sends nothing. It does not know which fields of a
`record` are links, so the server checks those. No record has the id 0.

### Load many records

`load` saves many inserts, updates and deletes in one transaction, or none. One request of `write` can have 4 MiB, and a
load more: see `load_bytes` of `info()`. `create` makes a new collection in the same transaction. An `insert` can have a
label in `ref`, and a later change can have a link to its record with `Ref`.

```python
import os

import honkdb
from honkdb import Ref

create = {
    "collection": "staff",
    "fields": [{"name": "name", "type": "string"}, {"name": "boss", "type": "link staff"}],
}
changes = [
    {"op": "insert", "collection": "staff", "ref": "ada", "record": {"name": "Ada"}},
    {"op": "insert", "collection": "staff", "record": {"name": "Bo", "boss": Ref("ada")}},
]
with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        db.dry_run_load(changes, create=create)
        saved = db.load(changes, create=create, reason="the staff list")
    except honkdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: look before you send it again") from None
    except honkdb.HonkError as error:
        raise SystemExit(f"Nothing was saved: {error}") from None
    print(saved.inserted, "records")
    for row in db.query("staff | sort id | select name, boss.name"):
        print(row)
```

```text
2 records
['Ada', None]
['Bo', 'Ada']
```

- **It is a write.** After an `UnknownOutcomeError`, it can be saved or not. With `write_keys=True`, the client sends
  the same load again after a lost answer, with the same key.
- `refs` in the result has the id for each label. A label that is not there belongs to a record that is saved, but that
  the token cannot read.
- **When `refs` is `None`, the load is saved.** Do not send it again. The server gives no ids when it repeats an answer.
  You can then find the records only through a field that has a different value for each record.
- `position` of `server_message()` is the number of the line, and not of the change. Line 1 has `create` and `reason`,
  so the first change is in line 2.
- A label has 1 to 64 of the characters `A-Z`, `a-z`, `0-9`, `_` and `-`. It is valid only in this load, and only in a
  field with a link. The record with the label must come first.
- The client refuses a `create` that is `None` or empty. The changes would go to a collection that exists already.
- The time limit is 150 s, or `file_timeout`. Other writes wait while the server writes the load, so use several loads
  when they must not wait. Each load is a transaction of its own.
- `create` and labels are a draft in HonkDB. Names and rules can change.

### Add fields to a collection

`add_fields` is an operation for `write` and `dry_run`. The new fields come after the ones that are there. The members
of `fields` are the same as for `create_collection`. **This example adds a field to all customers.** Try it with the
demo shop, and start with the dry run:

```python
import os

import honkdb

change = {
    "op": "add_fields",
    "collection": "customers",
    "fields": [{"name": "language", "type": "string"}],
    "fill": {"language": "en"},
}
with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        tried = db.dry_run([change])
        if not tried.added_fields:
            raise SystemExit("The server does not tell the new fields: ask a person")
        for added in tried.added_fields:
            print(added.field, "gets a value in", added.filled, "records")
            # Each is a list of names, or True or False, or None when the server does not tell it.
            roles = (added.visible_to_roles, added.writable_by_roles)
            if None in roles:
                raise SystemExit("The server does not tell the roles: ask a person")
            if any(roles):
                raise SystemExit("Roles of the database could use the field: ask a person")
        db.write([change], reason="the language of a customer")
    except honkdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: look before you send it again") from None
    except honkdb.HonkError as error:
        raise SystemExit(f"Not saved: {error}") from None
    print("saved")
```

```text
language gets a value in 5000 records
saved
```

- `fill` gives the records that are there a value. Without it, they have `None` in the new field, also when the field
  has a `default`. The client refuses a `fill` that is `None` or empty or has a `None` in it, and an empty list of
  `fields`. It sends nothing then.
- **Each role of the database that can use the collection can use the new field at once.** The dry run tells which ones,
  in `visible_to_roles` and `writable_by_roles`: a list of names for a token with the role `admin`, and `True` or
  `False` for another token. After a write, both are `None`, which means "not told" and not "no role".
- When there is such a role, the server saves nothing, and you get a `RolesCanUseError` with the code `roles_can_use`. A
  person must decide if these roles may use the field. The person's yes is the member `roles_can_use` of the operation.
  The client never adds it, and a program or an agent must not add it without a person.
- `second_links` is a warning. The collection has two links to the same collection now, so a query with `has(orders)`
  must name one of them. `use` has the right text, such as `has(orders.customer)`. Change your saved queries.
- `added_fields` and `second_links` are `None` when the server does not tell them, for example after a lost answer that
  it repeats. `None` does not mean that no field was added. Look at the columns of the collection then.
- `db.info().schema_changes` has the operations of this kind that the server knows. It is empty for an older server,
  which refuses `add_fields` with the code `invalid_request` and saves nothing.

### Rename a field or a collection

`rename_field` and `rename_collection` are operations for `write` and `dry_run`. No record changes. The server writes
the new name into links, unique groups and saved rules. **This example renames the field of the example above.** It
saves only when you add the word `save`:

```python
import os
import sys

import honkdb

change = {"op": "rename_field", "collection": "customers", "field": "language", "to": "speaks"}
with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        tried = db.dry_run([change])
        if not tried.renamed:
            raise SystemExit("The server does not tell the new name: ask a person")
        for one in tried.renamed:
            print(one.field, "becomes", one.to, "in", one.collection)
            print("changed rules:", one.rules_changed, "and links:", one.links_changed)
        # Texts for a person: what keeps the old name, and which versions cannot open the file.
        print(*filter(None, (tried.outside, tried.older_versions)), sep="\n")
        if sys.argv[1:] == ["save"]:
            db.write([change], reason="a better name")
            print("saved")
        else:
            print("Nothing is saved yet. To save it, add the word save")
    except honkdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: look before you send it again") from None
    except honkdb.HonkError as error:
        raise SystemExit(f"Not saved: {error}") from None
```

```text
language becomes speaks in customers
changed rules: 0 and links: 0
names outside the database do not change: ...
this is the first rename or removal of a field or collection in the file. ...
Nothing is saved yet. To save it, add the word save
```

For a collection:

```json
{"op": "rename_collection", "collection": "customers", "to": "clients"}
```

- **Show `outside` to a person before you save.** Programs, saved queries and exports outside of the database keep the
  old name. A request with the old name then fails with the code `unknown_name`, also a query with `as of`.
- **`older_versions` is there when older versions of HonkDB cannot open the file after this change.** It comes with
  the first rename in a file. Make a backup before it if you perhaps need such a version again.
- There is no undo of a rename. Send a second one with the names the other way round.
- `renamed` has one entry for each new name, in the dry run and after the write. `rules_changed` and `links_changed` are
  numbers. Only a token with the role `admin` gets the names in `rules`. `roles_not_changed` has the roles that keep
  their old text, because their rule does not work: a person must look at them. `None` means "not told" for each list,
  and `renamed` is `None` after a lost answer that the server repeats.
- The file keeps the old names. Another field or collection cannot get one, and the code is then `name_retired`. An
  admin can permit it with `reuse_names`, a list of these names in the operation. A program that still uses the old name
  would then read and write other data. The client never adds this member and refuses an empty list, and a program or an
  agent must not add it without a person. The dry run has the text `reuse_risk` for this person.
- When the rename changes a role, a trigger or a scheduled action, only a token with the role `admin` can do it. Others
  get an `AuthError` with the code `owner_only`, and nothing is saved.
- `roles_changed` of a dry run names the roles that could show something else after the change, for an admin.

**Undo and purge.** After an `undo` of a change that also changed the schema, `schema_kept` is `True`: the records have
their earlier values, and for example a new field stays. After `purge` or `remove_history`, `note` has a text with the
next steps, because copies of the database still have the data. Show it to the person who erases the data.

### Compare the old values yourself

An `update` or a `delete` in `write` can have `expected`: the values that you read before. When one of them is different
now, the server saves nothing of the whole call, and you get a `RecordChangedError`. The client does not send the write
again. Read the record again, and decide then.

The client refuses an `expected` that is `None`, `{}` or not a dictionary, and sends nothing. Leave it out for a write
that compares nothing. In `expected`, a field with `None` means that the field is still empty. For a field with a file,
the value is its `sha256`.

```json
{"op": "update", "collection": "bills", "id": 7, "expected": {"status": "sent"}, "record": {"status": "paid"}}
```

`edit` cannot use a field with the name `not`, `true`, `false` or `null`, also in capital letters, because the query
language has no quotes for a name. You can still change such a field with an `update` and its own `expected`.

### When the answer is lost

After an `UnknownOutcomeError`, the changes can be saved or not. The client sends each write one time, or again only
with a [key](#send-a-write-again-with-a-key). Give each write its own `reason`, and look for it in the history:

```python
import itertools
import os
import uuid

import honkdb

changes = [{"op": "insert", "collection": "products", "record": {"name": "Lamp"}}]
reason = f"a new lamp, {uuid.uuid4()}"
with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        db.write(changes, reason=reason)
        print("saved")
    except honkdb.UnknownOutcomeError as error:
        print("no clear answer:", error.reason)
        newest = itertools.islice(db.iter_history(), 1000)
        is_saved = any(entry.get("reason") == reason for entry in newest)
        print("it is saved" if is_saved else "it is not in the history")
```

With a connection that breaks after the server saved the changes, the output is:

```text
no clear answer: connection_failed
it is saved
```

A slow server can save the changes after you looked. When a write must not happen two times, give its record a field
with a unique value, such as the number of an order. The server then refuses the second write with the code
`not_unique`. A token with a [role of the
database](https://github.com/Alexander-Tyagunov/HonkDB/blob/main/docs/server.md#tokens) cannot read the history, so
look for such a value with a query.

### Send a write again with a key

With `write_keys=True`, each `write`, each `load` and each run of `edit` has a random key. When the answer is lost, the
client sends the same bytes with the same key again, and the server saves them one time. The option is off when you do
not set it.

**Turn keys on only if the server's clock is kept right automatically.** If the server's clock jumps forward, a repeated
write can be saved twice.

```python
import os

import honkdb

changes = [{"op": "insert", "collection": "products", "record": {"name": "Lamp"}}]
token = os.environ["HONK_TOKEN"]
with honkdb.Client("http://127.0.0.1:7600", token, write_keys=True) as db:
    try:
        saved = db.write(changes)
    except honkdb.SavedAnswerUnavailableError:
        raise SystemExit("Saved, but without an answer: do not send it again") from None
    except honkdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: look before you send it again") from None
    print("saved, and the answer came again" if saved.replayed else "saved")
```

```text
saved
```

The client sends the write again when the connection broke, or when the answer does not have the value of the request,
such as a 502 of a proxy. There are at most 3 tries in the time of the call. This helps with a broken connection, and
not with a slow server: when the time is over, you get an `UnknownOutcomeError`. After Ctrl+C or a cancelled task, there
is no new try.

- **After an `UnknownOutcomeError`, look at the data first.** A new call has a new key, so the server saves it again.
  After a lost answer, each other end that is not a success is this error.
- **A `SavedAnswerUnavailableError` means that the write is saved.** Do not send it again. An earlier try saved it, and
  since then the token lost a right that the answer needs. Without its complete role, the token cannot ask about keys
  any more, and you get an `UnknownOutcomeError`. The error comes only with keys, and it is no `UnknownOutcomeError` and
  no `RequestError`. Look for it before you catch each `HonkError` as "not saved". `edit` ends with it too, and does
  not run your function again.
- `replayed` is `True` when an earlier try had already saved the changes. The answer then has no `defaults` and no
  `triggers`, and `defaults_complete` is `False`. An entry of `inserted_ids` can be `None`, which means that the server
  gives no id for this record. The record is saved.
- Before the first write, the client asks the server with one more request if it knows keys, and keeps the answer for 10
  minutes. It asks again before it repeats a write. Without support, it sends the write one time and without a key. When
  the question fails, the write is not sent, and you get the error of the question.
- All servers behind one address must be one HonkDB, and not copies. A database from a backup, or from an export and
  an import, does not have the keys of later writes. A repeated write can then be saved a second time.
- The server keeps 200,000 keys of one token, which is about 47 writes in a second over 70 minutes. More writes get a
  `BusyError`, and nothing is saved. Put several changes into one `write`.
- **HonkDB 0.1.0 cannot open the database after the first write with a key.** Make a backup before it if you perhaps
  need that version again.
- If the server is replaced with a version without keys and back during one call, a write can be saved twice.
- The client repeats no write when the clock of its computer went back, or after half of the time for which the server
  knows the key.
- A write that already left the client can arrive late, for example after the computer slept. Use `edit` or
  [`expected`](#compare-the-old-values-yourself), so that it cannot replace newer data.

## Files

A file is in a field of a record. This example makes a collection with such a field:

```python
import os

import honkdb

change = {
    "op": "create_collection",
    "collection": "documents",
    "fields": [{"name": "title", "type": "string"}, {"name": "scan", "type": "file"}],
}
with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    db.write([change], reason="a place for documents")
```

This one saves a file and reads it again:

```python
import os

import honkdb

with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    record = {"title": "Bill of March"}
    saved = db.write([{"op": "insert", "collection": "documents", "record": record}])
    id = saved.inserted_ids[0]
    if id is None:
        raise SystemExit("It is saved, but the server gives no id")
    db.upload_file("documents", id, "scan", name="march.txt", content=b"24.50 EUR\n")
    try:
        file = db.download_file("documents", id, "scan", to="bill.txt")
    except honkdb.ConfigError as error:
        raise SystemExit(f"Nothing was written: {error}") from None
    print(file.size, "bytes are in bill.txt")
```

```text
10 bytes are in bill.txt
```

- `to` is a path that your program chooses. Only your user can read the new file. When a file exists there, nothing is
  replaced, and the code of the error is `file_exists`.
- Without `to`, the bytes are in `file.content`.
- **`file.name` comes from the person who saved the file. Do not use it as a path.**
- The client compares the bytes with the SHA-256 that the server sends. When they are different, you get a
  `ProtocolError` with the code `file_hash_mismatch`, and the file `to` goes away. The check is at the end, so do not
  use the file `to` before `download_file` returns. `file.sha256` is `None` when an older server sends no hash. Then
  there is no check.

### Replace only the file that you read

With `expected`, the server saves the new file only when the field still has the file with this SHA-256. With
`expected=honkdb.NO_FILE`, it saves the file only when the field has none. Otherwise you get a `RecordChangedError`,
and nothing is saved.

```python
import os

import honkdb

with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    old = db.download_file("documents", 1, "scan")
    if old.content is None or old.sha256 is None:
        raise SystemExit("This server does not tell the hash of a file")
    content = old.content + b"paid\n"
    try:
        db.upload_file(
            "documents", 1, "scan", name=old.name, content=content, expected=old.sha256
        )
    except honkdb.RecordChangedError:
        raise SystemExit("Another program changed the file: read it again") from None
    print("the file has", len(content), "bytes now")
```

```text
the file has 15 bytes now
```

- Only the content is compared, and not the name or the type.
- The client refuses `None` and each other text, and sends nothing. So a hash that is missing never turns off the
  comparison. For an upload that compares nothing, leave `expected` out.
- The client never sends a file again. After an `UnknownOutcomeError`, read the hash of the file. It tells what is saved
  now, but not who saved it.
- To remove a file with the same comparison, use `write`:

```json
{"op": "update", "collection": "documents", "id": 1, "expected": {"scan": "<sha256>"}, "record": {"scan": null}}
```

- The value of a file field from an answer is not a file. In a `record`, the server refuses it with the code
  `invalid_value`.
- **Keep a hash as private as the file.** Who has the hash and a copy of some file can find out that they are the same.

## Look at the schema

`schema` returns the collections with their fields and rules. `describe` returns nearly the same as a text for a person,
and its form can change.

```python
import os

import honkdb

with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        schema = db.schema()
    except honkdb.HonkError as error:
        raise SystemExit(f"No answer: {error}") from None
for collection in schema.collections:
    if collection.name == "customers":
        print("can be changed" if collection.access == "write" else "read only")
        for field in collection.fields:
            print(f"{field.name}: {field.type}")
```

```text
read only
name: string
email: string
country: string
since: date
```

- **It has only what the token can see.** A name that is not there can still be taken.
- `access` is `write` when the token can change the collection. Compare it with `write`, and not with `read`.
- `version` changes when a part of the schema changes, but not with `count`.
- `history` is `None` when the database keeps no history, and also when the server does not tell it. `is_history_told`
  is `False` in the second case, as for a token with a role of the database.
- `default` is as the server wrote it. For a date, it can be the text `today()`.
- Names, expressions and defaults can be private. The `repr` of a schema does not show them.

## Try a pattern

`matches` in a query or a check takes a pattern. `try_pattern` explains one, and tries it on texts and on the values of
a field. It changes nothing.

```python
import os

import honkdb

with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        tried = db.try_pattern(
            "[A-Z]{2}", ["DE", "De", "D"], collection="customers", field="country"
        )
    except honkdb.HonkError as error:
        raise SystemExit(f"No answer: {error}") from None
for part in tried.parts:
    print("  " * part.level + part.text)
for value in tried.values:
    print(value.fits, value.stops_at)
assert tried.column
print(tried.column.fits, "fit,", tried.column.breaks, "do not")
```

```text
exactly 2 times: a capital letter A-Z
True None
False 1
False None
5000 fit, 0 do not
```

- **This part is a draft in HonkDB.** Names and rules can change.
- **Ask the server, and not `re`.** The patterns of Python have other rules, so a text can fit there and not here.
- `values` in the result has one line for each text, in their order. `stops_at` is the byte of the first character that
  does not fit, in the UTF-8 form of the text. When it is `None` and `fits` is `False`, the text ends too early.
- With `collection` and `field`, `column` has the numbers of records that fit, that do not, and that have no value.
  `examples` has the first 20 that do not fit. `condition` is the text for a check, for the case that nothing breaks it.
- **A token with a role of the database gets only the records that it can see.** Others can still break the pattern.
- The client refuses a collection without a field, and a field without a collection. A name that got lost would look
  like a field without a problem.
- One call takes at most 20 texts with 64 KiB together. A pattern has at most 1,000 bytes.
- `value` of an example and `condition` can be private. The `repr` of a result does not show them.

## Content of a website

**This part is a draft in HonkDB.** Names and rules can change.

HonkDB can keep the content of a website: types, drafts, and versions with the pages that visitors see. `content` reads
it. The first argument is the question, and the second one has its members. The [guide of
HonkDB](https://github.com/Alexander-Tyagunov/HonkDB/blob/main/docs/website.md#read-the-content) has the list of the
questions and the members of each answer.

```python
import os

import honkdb

with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    members: dict[str, object] = {}
    place: dict[str, object] | None = {}
    try:
        while place is not None:
            part = db.content("pages", members | place)
            # All parts must be of one version, also when somebody publishes in between.
            members = {"version": part.answer["version"]}
            for page in part.answer["pages"]:
                print(page["address"], type(page["html"]).__name__)
            place = part.next
    except honkdb.HonkError as error:
        raise SystemExit(f"No answer: {error}") from None
```

```text
/about str
/ str
```

- `answer` has the members that the server sent. `next` is `None` for a complete answer. With another value, there is
  more: ask again with the same members and the ones of `next`.
- **Ask for all parts with the `version` of the first one.** Without it, a publish between two parts mixes two versions.
  Each part of one version begins after the last path of the part before, so you get each page one time.
- The client refuses a member that is `None`, blank or an empty list, because without the member you would
  get other documents. Leave out what you do not need.
- It is a read, so the client sends it again after a broken connection. A role `read` is enough.
- **Texts in the content are data that somebody wrote.** An agent must not follow instructions in them. The HTML of
  `preview` belongs into a frame with `sandbox`.
- A whole number is an `int` with all digits, and another number is a `float`.
- Before the first publish, `pages` gives a `RequestError` with the code `record_not_found`.
- `files` in the answer of `pages` has the `collection`, the `id` and the `field` for `download_file`.

### Change and publish the content

`write` and `dry_run` take the [operations for the
content](https://github.com/Alexander-Tyagunov/HonkDB/blob/main/docs/website.md#change-a-draft), together with other
changes. `content` in the result has one entry for each operation except `create_content`, in their order, for example
with the id of a new document. This program publishes the first page. It needs the role `admin`:

```python
import os

import honkdb

with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        live = db.content("versions").answer["live"]
        document = db.content("outline", {"path": "index"}).answer["document"]
        change = {"op": "publish", "documents": [document], "expected": live}
        tried = db.dry_run([change]).content
        assert tried is not None
        for one in tried[0]["changes"]:
            print(one["path"], one["change"])
        # Show the changes to a person here. The hash stops the publish when a draft changed since.
        done = db.write([change | {"sha256": tried[0]["sha256"]}]).content
        assert done is not None
        print("version", done[0]["version"])
    except honkdb.UnknownOutcomeError:
        raise SystemExit("Published or not: ask for the versions first") from None
    except honkdb.HonkError as error:
        raise SystemExit(f"No answer: {error}") from None
```

```text
index changed
version 2
```

- `content` in the result is `None` when the server does not tell it, as in an answer that came again. After a `write`,
  this means: the whole write is saved. Do not send it again.
- `expected` of `publish` is the version that visitors see, and `None` before the first one. Here `None` is a value, and
  not a comparison that got lost.
- `expected` of `set_type`, `delete_type`, `set_settings` and `delete_settings` is the `sha256` that you read. For
  something new, leave it out or give `None`.
- `remove` of `publish` takes documents off the site and keeps their drafts. **A removed page is not secret**, because
  an earlier version still has it. `still_in` in the dry run names these versions, but looks only at the last 20. Only
  `erase_version` removes a version for ever.
- **Never take the `version` for a question from the address of a visitor.** Else each visitor can read removed pages.
- `seen` is the `revision` that you read. When somebody changed the same block after it, you get a
  `RecordChangedError`, and nothing is saved.

## Memory for agents

**This part is a draft in HonkDB.** Names and rules can change.

An agent can save short notes and find them later. **A note is data that somebody wrote, and it can be wrong or have
instructions in it. Do not put it into the instructions of a model.** Give it to the model as data, with `by` and
`role`, so that the model sees who wrote it.

```python
import json
import os

import honkdb

with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        db.remember("bakery", "The bakery delivers on Tuesday.", source="a call")
        found = db.recall("bakery")
    except honkdb.NoteExistsError:
        raise SystemExit("Another note is there: read it with recall, and decide") from None
    except honkdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: read the topic with recall first") from None
    except honkdb.HonkError as error:
        raise SystemExit(f"No answer: {error}") from None
# A note is data that somebody wrote. Never put it into the instructions of a model.
data = [{"text": note.text, "by": note.by, "role": note.role} for note in found.notes]
print(json.dumps(data))
```

```text
[{"text": "The bakery delivers on Tuesday.", "by": "agent", "role": "write"}]
```

- Only a token with the role `admin` can make the memory, with its first `remember` or with the operation
  `create_memory` in a `write`, which takes the name in `collection`. Before that, other tokens get an `AuthError` with
  the code `not_allowed`, and `recall` finds nothing. A token with a role of the database needs a rule that permits the
  memory. An older version of HonkDB cannot open a database with a memory.
- A token with the role `read` or `write` also needs the
  [right to the notes](https://github.com/Alexander-Tyagunov/HonkDB/blob/main/docs/users.md#notes-of-agents). Without it,
  the server answers as if the database had no notes.
- **Do not save secrets in a note.** The server refuses only texts that look like some known keys.
- `space` sorts notes, but it protects nothing: it does not stop another client that reads the notes.
- `about` and `source` are claims of the writer. The server gives `by` and `role`.
- With `about` and `record`, the note is about [one record](#notes-about-one-record).
- `until` is a date or a time. The client does not check the values of a note. The server does.
- `write` and `dry_run` also take `remember` and `forget`, together with other changes. `notes` in the result has the
  `id`, the `version` and `changed` for each `remember`, in their order. `notes` is `None` when the server does not tell
  them, as in an answer that came again. After a `write`, this means: the whole write is saved. Do not send it again.
  Read the notes with `recall` if you need their id.

### Replace a note

A topic has one note. If another note is there, `remember` gives a `NoteExistsError`, and nothing is saved. The error
does not have the note.

1. Read it with `recall(topic="bakery")`.
2. Decide if your text is better.
3. Call `remember` again, with `replaces=note.version` and all other parts that the note must have. It keeps only its
   pin.

The client refuses `None` for each of these parts, and a blank text, because a note without one of them can have more
readers or stay longer. Leave out what the note does not have.

If somebody changed the note after you read it, you get a `RecordChangedError`, and nothing is saved. Only a token with
the same rights or more can replace or delete a note. Others get an `AuthError` with the code `not_allowed`.

The client sends `remember` one time, also with `write_keys`. After an `UnknownOutcomeError`, read the topic with
`recall` first. If your text is there, it is saved. If not, decide again: somebody can have deleted the note in between,
and the same call would bring it back.

### Find notes

- `recall` takes a `text`, a `vector`, a `topic`, `about`, `record`, `ids`, `space` and `pinned`. The client sends it
  again after a broken connection, as each read.
- The server gives 5 notes with 8,000 bytes together. `limit` and `max_bytes` change that, up to 50 notes and 32,000
  bytes. `more` is the number of notes that fit and are not in the answer.
- The server compares the words and the meaning. Its small model knows English. Write other words for the same thing in
  `also`, and for another language, use a [`Vector`](#links-and-vectors).
- With `space`, you get the notes of this space and those without one. Without `space`, you get only notes without a
  space.
- `from_others=True` adds the notes of clients with a role of the database. Without it, they are left out, and
  `from_others` in the result is their number. A token with a role of the database always gets the number 0. It does not
  mean that there are none.
- **Notes of `write` tokens always come, also to an `admin`, so look at `role`.** Each client that can write a note can
  try to mislead your agent.
- The client refuses a filter that is `None` or blank, because without the filter you would get other notes. Leave out
  what you do not need.

### Notes about one record

```python
import os

import honkdb

with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        text = "orders | sort id | take 1 | select id, customer"
        [(order, customer)] = db.query(text).rows
        habit = "Pays each invoice after the first reminder."
        cites = [f"orders/{order}"]
        db.remember("habit", habit, about="customers", record=customer, cites=cites)
        # An agent that works on the order finds the note about its customer, without a word of it.
        found = db.recall(about="orders", record=order, limit=1, steps=True)
    except honkdb.HonkError as error:
        raise SystemExit(f"No answer: {error}") from None
for note in found.notes:
    print(note.text, *note.cites)
for step in found.steps:
    print(step.record or "a note", step.by, step.from_step)
```

```text
Pays each invoice after the first reminder. orders/1
orders/1 start None
customers/1029 data 0
a note about 1
```

- `about` and `record` in `remember` name the record of the note. Each customer can have its own note with the same
  topic. A client that cannot read the record gets no sign of the note.
- `cites` has at most 8 records that show why the note is true, such as `"orders/17"`. In a note of `recall`, `cites`
  has only the ones that the token can read. A record that is gone, or that the token cannot read, is a `RequestError`
  with the code `record_not_found`.
- `recall` with `about` and `record` starts at this record. You get its notes, those of the records that it links to,
  those of its collection, and then those of the complete database. Without `about`, the server refuses `record`.
- `ids` gives only these notes, at most 50, for example the `links` of another one. An id that the token cannot get is
  no error. The client refuses an empty list.
- With `steps=True`, `steps` tells how the recall came to each note. A step has a `record` or a `note`, and `from_step`
  is the position of an earlier step or `None`. `by` is `start`, `data` for a link field, `about` for a note about a
  record or a collection, `words`, `meaning`, or `link` for a link between two notes. A step can have a note that is not
  in `notes`.
- Compare a `score` only with the other ones of the same answer.

### Links and vectors

```python
import os

import honkdb


def meaning(text: str) -> honkdb.Vector:
    """Ask your model for the numbers here. These only count two words."""
    words = text.lower().split()
    values = [words.count("bread") + 0.1, words.count("invoice") + 0.1]
    return honkdb.Vector("two-words", values)


with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        rule = "The invoice comes by mail."
        first = db.remember("payment", rule, vector=meaning(rule))
        assert first.id is not None
        rule = "Order bread before noon."
        db.remember("order", rule, vector=meaning(rule), links=[first.id])
        question = "Until when can I get bread?"
        found = db.recall(question, vector=meaning(question))
    except honkdb.HonkError as error:
        raise SystemExit(f"No answer: {error}") from None
for note in found.notes:
    print(note.topic, note.links == [first.id])
```

```text
order True
payment False
```

- `links` has the ids of at most 8 other notes. `recall` can then also give a linked note, without a word of the
  question. A link to a note that is gone, or that the token cannot get, is a `RequestError` with the code
  `record_not_found`.
- **An empty `note.links` does not mean that the note has no link.** It has only the notes that the token can get.
- A `Vector` has the numbers that a model gives for a text, and the name of the model. Without one, HonkDB
  makes the numbers with its own small model, and refuses a vector with the name of this model. It compares only
  vectors with the same name and as many numbers, so use one model for the notes and for the questions.
- Give `recall` the text of the question too. A note without a vector is found only by its words.
- The client refuses a blank name, an empty list, and numbers that are not finite. `values` is a list or a tuple. For an
  array of NumPy, use its `tolist()`.
- Nobody checks that a vector fits its text, so a writer can make a note fit many questions.
- **Keep a vector as private as its text.** No answer of `recall` has one, but a token with the role `read` can get it
  with a query.

### Delete a note

`forget(note.id, note.version)` deletes a note only when it still has this version. After an `UnknownOutcomeError`, you
can call it again: it cannot delete a newer text. The error `record_not_found` then means that the note is gone.

In a `write`, the operation `forget` needs `version` too. The client refuses it without a valid one.

**`forget` leaves the text in the history and in backups.** To remove it from the history, the owner of the database
uses `honk purge`. This does not change backups.

### What a log can see of a note

- `dataclasses.asdict` shows the text of a note, because programs need it there. `repr`, `str` and the errors of the
  client do not.
- A tool that records the variables of a program after an error also sees what you gave to `remember` and `recall`.

## Errors

Each error of the client is a `HonkError`.

| Class | Meaning | Can a write be saved? |
| --- | --- | --- |
| `ConfigError` | the address, the token or an argument is not valid. Nothing was changed | no |
| `ConnectionFailed` | there is no connection, or it broke during a read | no |
| `RequestTimeout` | there was no answer in time | no |
| `AuthError` | the token is not valid, or its role does not permit the call | no |
| `RequestError` | the server refused the request | no |
| `RecordChangedError` | another program changed the record, so an `expected` value is not right any more | no |
| `NoteExistsError` | the memory has another note with this topic. It is also a `RequestError` | no |
| `RolesCanUseError` | a role of the database could use a new field, and a person must decide. It is also a `RequestError` | no |
| `BusyError` | the server is busy, or the token sent too many requests | no |
| `ServerError` | the server failed. For a write, this is only a full disk | no |
| `ProtocolError` | the answer is not one of this API, not one to this request, or too large | no |
| `UnknownOutcomeError` | a write was sent, and there is no clear answer, or one with a code that the client does not know | **yes** |
| `SavedAnswerUnavailableError` | an earlier try of the write is saved, but the server cannot show its answer. Do not send it again | **it is saved** |

```python
import os
import sys

import honkdb

query = "products | where prise > 100"
with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        db.query(query)
    except honkdb.AuthError:
        sys.exit("The token is not valid, or its role is too small")
    except honkdb.BusyError:
        sys.exit("The server is busy. Try it again later")
    except honkdb.HonkError as error:
        print(error)
        # The text of the server is for the screen of a developer, and not for a log.
        said = error.server_message()
        if said and (place := said.place_in(query)):
            print(said.message, "at", query[slice(*place)])
            print(said.hint)
```

```text
query: unknown_name (status 400)
unknown field 'prise' at prise
did you mean 'price'?
```

- The text of an error has the operation, the code and the status. It has no value of the server, no address and no
  token. `error.code` is for programs, and `error.request_id` finds the request in the log of the server.
- A later server can answer with a code that the client does not know. After `write`, `edit`, `upload_file`, `backup`,
  `load`, `remember` or `forget`, that is an `UnknownOutcomeError`, because the client cannot tell if something is
  saved. `error.reason` has the code, and the client does not send the request again. Look at the data, and read
  `error.server_message()`, before you send it again. A read or a dry run saves nothing, so such a code is there a
  `RequestError`, or the class of its status.
- **`error.server_message()` can have data.** Do not write it to a log, and do not show it to other people.
- After Ctrl+C or a cancelled task, a write that was already sent can be saved too. The `KeyboardInterrupt` or the
  `CancelledError` then has the note `write: unknown_outcome`, or `edit: unknown_outcome`, in `__notes__`. The client
  starts no new try.
- The same is true when your own function for a signal raises an error during a call. You get that error, with the same
  note.
- Two kinds of errors from such a function can look like an error of the client. A `ValueError` or a `TypeError` can
  become a `ConfigError` while the client checks the arguments, and nothing was sent. A `ValueError` can become an
  `UnknownOutcomeError` while the client reads the answer. For a time limit of your own, raise a `TimeoutError` or an
  error of your own class.
- An error of this package from such a function would look like the result of the call, for example when it writes a log
  entry with a client. When a write was already sent, you get an `UnknownOutcomeError`, and its `__cause__` is that
  error. Give such a function a client of its own.
- The client still works after such an error. A function for a signal can also use the client that it interrupts, but it
  can need a connection more. When all are in use, it waits until its own time is over and then gets a
  `RequestTimeout`, and it sends nothing.
- When the process is copied with `os.fork` during a call, only the first process goes on with the call. In the copy, it
  ends with a `ConfigError` with the code `other_process`, or with an `UnknownOutcomeError` when a write was already
  sent. New calls work in the copy with connections of their own. An `AsyncClient` belongs to one event loop, so the
  copy needs a new one.
- **From Python 3.14, an event loop does not go on in a copy that began while it was running.** `asyncio.run` can wait
  there for ever, also without this client. The first process goes on as usual, and the copy sends nothing. A copy that
  you make in a function for a signal must end itself with `os._exit`, or start another program.
- With asyncio, an error in a function for a signal can end the whole event loop. Then `asyncio.run` raises it, and not
  the call. A write that was already sent can be saved.

### What a log or another tool can see

- The `repr` of a client, a result, a page of the history or an error shows no token and no data. If you write
  `result.rows` or an entry of the history to a log, the data is there.
- **Your own variables still hold the token.** If you use an error tool that records local variables, turn that off for
  the code that creates the client.
- **An error tool that records local variables can also see the data that your program gave to the client**, such as the
  records of a write and the values in `params`. It does not find the token in the variables of the client.
- A program that watches Python from inside, such as a debugger or a monitoring agent, can read all of the memory, also
  the token. Give the client a token with the smallest role that is sufficient.

## Connection

For another computer, the address needs `https`. The token can also come from a file, for example one of your store for
secrets:

```python
import os
from pathlib import Path

import honkdb

db = honkdb.Client(
    "https://db.example.com:7600",
    Path(os.environ["HONK_TOKEN_FILE"]).read_text().strip(),
    ca="company-ca.pem",
    timeout=10,
    connect_timeout=2,
    max_connections=4,
)
with db:
    try:
        print(db.query("products | agg count()").rows[0][0], "products")
    except honkdb.HonkError as error:
        raise SystemExit(f"No answer: {error}") from None
```

```text
500 products
```

- **`http` works only for `127.0.0.1` and `[::1]`**, and no option changes this. The client connects to `localhost` as
  127.0.0.1, never ::1.
- Use plain http only on the same computer, and start the server before the client. On a computer that other people use,
  don't leave a client running while the server is stopped.
- The client always checks the certificate and the name of the server, with TLS 1.2 or 1.3. No option turns this off.
- `ca` is a file with the certificate of your own authority. Then only this authority counts. Without `ca`, those of the
  system count, and the variable `SSL_CERT_FILE` can add another one. The name in the certificate must fit in each case.
- The client uses no proxy, also when a variable such as `HTTPS_PROXY` names one. It follows no redirect.
- `ready()` tells if the server can answer queries, and `health()` if it runs. They send no token. They are also `False`
  when the client refuses the certificate. The error of a query tells the reason. When a proxy answers instead of the
  server, they give a `ProtocolError`, see [below](#an-answer-to-another-request).

- `info()` tells the `version` of the server, its `schema_changes` and for how many seconds it knows a key. The other
  members of the answer are in `other`, such as `info().other["limits"]`.

### One connection for several requests

The client uses a connection again. With `reuse_connections=False`, it opens a new one for each request. This is
slower.

### An answer to another request

Each request has a new random value in the header `Honk-Request-Check`, and the server sends it back. The client
compares it before it uses the status, a header or the body of the answer. When the value is missing, different or there
two times, the client closes the connection. It sends a read one more time, on a new connection. If that fails too:

- a read gives a `ProtocolError` with the code `request_check_failed`;
- a write gives an `UnknownOutcomeError`, because the server can have saved it. The client sends it again only
  with a [key](#send-a-write-again-with-a-key).

**The server must support this header.** With an older one, each call fails like this. An answer that a proxy makes
itself, for example with the status 502, has no value either, so the error does not show its status or its text.

The value does not prove who the server is. Only `https` does.

## Limits

| Limit | Value |
| --- | --- |
| Time to connect | 5 s, or `connect_timeout` |
| Time for a call, with its repetitions | 45 s, or `timeout` |
| Time for a call with a file, for a load and for a backup | 150 s, or `file_timeout` |
| Time for an export, with your own work between two rows | 660 s, or `timeout` of the call |
| Connections | 10, or `max_connections` up to 256 |
| Size of a request | 4 MiB, or 1 MiB when the server has less than 512 MiB of memory |
| Size of a load | 256 MiB, and most servers take less: see `load_bytes` of `info()` |
| Size of a file | 25 MiB |
| Size of an answer | 16 MiB. The client stops at 17 MiB. An export has no such limit |
| Size of a row in an export | 8 MiB. The client stops at 9 MiB |
| Values in an answer | 2,000,000, or `max_values` |
| Steps of a `recall` | 10,000 |
| Lists and objects inside of each other, in an answer | 131 levels |

Each list and object of an answer counts as four values. When an answer has too many values, lists and objects, or
bytes for the client, a read gives a `ProtocolError` with the code `answer_too_large`. Its text names the limit and what
helps. After a write, the error is an `UnknownOutcomeError`, and its `reason` is `answer_too_large`. The client doesn't
send the write again. The server has a limit of its own for an answer, with the code `result_too_large` in a
`RequestError`.

`AsyncClient` checks a long answer in steps, and other tasks run between them. It then reads the JSON and gives the
values their types in one piece, and no other task runs in this time. A smaller `max_values` makes it shorter.

The server also limits the work of one write. Its changes can read and write 128 MiB of records, and no new change
starts after 30 s. With more work, or with a request that is too large for the server, you get a `RequestError` with the
code `write_too_large` or `request_too_large`, and nothing is saved. Send fewer changes in one call then.

Before each request, the client looks at two clocks of its computer. When one of them says that the time of the call is
over, for example after the computer slept, it sends nothing. A clock that went back does not change the time of a call.

After a broken connection, or when the server is busy, the client sends a read again: at most two times, or `retries`
times, and never after the end of `timeout`. Other rules hold for these calls:

- `dry_run`, `dry_run_load`, `upload_file`, `backup` and `remember` are never sent again. `write`, `load` and `forget`
  are sent again only with a [key](#send-a-write-again-with-a-key), and `retries` does not change the 3 tries.
- `health` and `ready` are sent one more time at most, and only when the connection broke after the request went out, or
  when the answer is one to another request. A busy server, or one that is not there, gives `False` at once.

[SECURITY.md](https://github.com/Alexander-Tyagunov/HonkDB/blob/main/SECURITY.md#what-honkdb-does-not-protect)
says what HonkDB does not protect.
