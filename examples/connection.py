import os
from pathlib import Path

import lobsterdb

db = lobsterdb.Client(
    "https://db.example.com:7600",
    Path(os.environ["LOBSTER_TOKEN_FILE"]).read_text().strip(),
    ca="company-ca.pem",
    timeout=10,
    connect_timeout=2,
    max_connections=4,
)
with db:
    try:
        print(db.query("products | agg count()").rows[0][0], "products")
    except lobsterdb.LobsterError as error:
        raise SystemExit(f"No answer: {error}") from None
