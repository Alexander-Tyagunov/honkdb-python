import os

import lobsterdb

with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    record = {"title": "Bill of March"}
    saved = db.write([{"op": "insert", "collection": "documents", "record": record}])
    id = saved.inserted_ids[0]
    if id is None:
        raise SystemExit("It is saved, but the server gives no id")
    db.upload_file("documents", id, "scan", name="march.txt", content=b"24.50 EUR\n")
    try:
        file = db.download_file("documents", id, "scan", to="bill.txt")
    except lobsterdb.ConfigError as error:
        raise SystemExit(f"Nothing was written: {error}") from None
    print(file.size, "bytes are in bill.txt")
