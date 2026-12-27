import asyncio
import os

import honkdb


async def main() -> None:
    async with honkdb.AsyncClient("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
        try:
            products, customers = await asyncio.gather(
                db.query("products | agg count()"),
                db.query("customers | where country = $country | agg count()", {"country": "DE"}),
            )
        except honkdb.HonkError as error:
            raise SystemExit(f"No answer: {error}") from None
        print(products.rows[0][0], "products")
        print(customers.rows[0][0], "customers in Germany")


asyncio.run(main())
