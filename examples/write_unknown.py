import itertools
import os
import uuid

import lobsterdb

changes = [{"op": "insert", "collection": "products", "record": {"name": "Lamp"}}]
reason = f"a new lamp, {uuid.uuid4()}"
with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    try:
        db.write(changes, reason=reason)
        print("saved")
    except lobsterdb.UnknownOutcomeError as error:
        print("no clear answer:", error.reason)
        newest = itertools.islice(db.iter_history(), 1000)
        is_saved = any(entry.get("reason") == reason for entry in newest)
        print("it is saved" if is_saved else "it is not in the history")
