import os

import lobsterdb

with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    try:
        tried = db.try_pattern(
            "[A-Z]{2}", ["DE", "De", "D"], collection="customers", field="country"
        )
    except lobsterdb.LobsterError as error:
        raise SystemExit(f"No answer: {error}") from None
for part in tried.parts:
    print("  " * part.level + part.text)
for value in tried.values:
    print(value.fits, value.stops_at)
assert tried.column
print(tried.column.fits, "fit,", tried.column.breaks, "do not")
