import os

import lobsterdb
from lobsterdb import Ref

create = {
    "collection": "staff",
    "fields": [{"name": "name", "type": "string"}, {"name": "boss", "type": "link staff"}],
}
changes = [
    {"op": "insert", "collection": "staff", "ref": "ada", "record": {"name": "Ada"}},
    {"op": "insert", "collection": "staff", "record": {"name": "Bo", "boss": Ref("ada")}},
]
with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    try:
        db.dry_run_load(changes, create=create)
        saved = db.load(changes, create=create, reason="the staff list")
    except lobsterdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: look before you send it again") from None
    except lobsterdb.LobsterError as error:
        raise SystemExit(f"Nothing was saved: {error}") from None
    print(saved.inserted, "records")
    for row in db.query("staff | sort id | select name, boss.name"):
        print(row)
