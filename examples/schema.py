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
