import os

import lobsterdb

change = {
    "op": "add_fields",
    "collection": "customers",
    "fields": [{"name": "language", "type": "string"}],
    "fill": {"language": "en"},
}
with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    try:
        tried = db.dry_run([change])
        if tried.added_fields is None:
            raise SystemExit("The server does not tell the new fields")
        for added in tried.added_fields:
            print(added.field, "gets a value in", added.filled, "records")
            if added.visible_to_roles or added.writable_by_roles:
                raise SystemExit("Roles of the database could use the field: ask a person")
        db.write([change], reason="the language of a customer")
    except lobsterdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: look before you send it again") from None
    except lobsterdb.LobsterError as error:
        raise SystemExit(f"Not saved: {error}") from None
    print("saved")
