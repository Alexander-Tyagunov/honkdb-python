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
