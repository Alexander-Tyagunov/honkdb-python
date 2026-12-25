import os
import sys

import lobsterdb

change = {"op": "rename_field", "collection": "customers", "field": "language", "to": "speaks"}
with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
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
    except lobsterdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: look before you send it again") from None
    except lobsterdb.LobsterError as error:
        raise SystemExit(f"Not saved: {error}") from None
