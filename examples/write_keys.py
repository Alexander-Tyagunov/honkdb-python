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
