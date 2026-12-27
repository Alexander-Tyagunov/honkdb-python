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
