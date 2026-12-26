import csv
import os
import sys
from pathlib import Path

import lobsterdb

new, done = Path("orders.csv.new"), Path("orders.csv")
with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    try:
        with (
            db.export("orders | sort id | select id, status, total") as orders,
            new.open("w", newline="", encoding="utf-8") as file,
        ):
            table = csv.writer(file)
            table.writerow(orders.columns)
            count = 0
            for row in orders:
                table.writerow(row)
                count += 1
    except lobsterdb.LobsterError as error:
        new.unlink(missing_ok=True)
        sys.exit(f"Not complete: {error}")
# Only a complete file gets its name.
new.replace(done)
print("rows were saved" if count else "there are no orders")
