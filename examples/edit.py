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
