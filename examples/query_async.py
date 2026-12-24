import asyncio
import os

import lobsterdb


async def main() -> None:
    async with lobsterdb.AsyncClient("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
        try:
            products, orders = await asyncio.gather(
                db.query("products | agg count()"),
                db.query("orders | where status = $status | agg count()", {"status": "paid"}),
            )
        except lobsterdb.LobsterError as error:
            raise SystemExit(f"No answer: {error}") from None
        print(products.rows[0][0], "products")
        print(orders.rows[0][0], "paid orders")


asyncio.run(main())
