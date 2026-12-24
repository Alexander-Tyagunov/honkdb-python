import os
from decimal import Decimal

import lobsterdb

with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    try:
        result = db.query(
            "products | where price > $least | sort -price | take 3 | select name, price",
            {"least": Decimal("5.00")},
        )
    except lobsterdb.LobsterError as error:
        raise SystemExit(f"No answer: {error}") from None
    for name, price in result:
        print(name, price)
