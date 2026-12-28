import os

import honkdb

change = {
    "op": "create_collection",
    "collection": "documents",
    "fields": [{"name": "title", "type": "string"}, {"name": "scan", "type": "file"}],
}
with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    db.write([change], reason="a place for documents")
