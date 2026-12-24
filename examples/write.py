import os
from decimal import Decimal
from typing import Any

import lobsterdb

price = Decimal("24.50")
changes: list[dict[str, Any]] = [
    {"op": "insert", "collection": "products", "record": {"name": "Lamp", "price": price}},
    {"op": "update", "collection": "products", "id": 1, "record": {"price": price}},
    {"op": "delete", "collection": "items", "id": 1},
]
with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    try:
        preview = db.dry_run(changes)
        for record in preview.records:
            print(record["id"], record["before"], "->", record["after"])
        saved = db.write(changes, reason="new prices")
    except lobsterdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: look before you send it again") from None
    except lobsterdb.LobsterError as error:
        raise SystemExit(f"Not saved: {error}") from None
    print("the new product has the id", saved.inserted_ids[0])
