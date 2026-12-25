import os

import lobsterdb

with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    old = db.download_file("documents", 1, "scan")
    if old.content is None or old.sha256 is None:
        raise SystemExit("This server does not tell the hash of a file")
    content = old.content + b"paid\n"
    try:
        db.upload_file(
            "documents", 1, "scan", name=old.name, content=content, expected=old.sha256
        )
    except lobsterdb.RecordChangedError:
        raise SystemExit("Another program changed the file: read it again") from None
    print("the file has", len(content), "bytes now")
