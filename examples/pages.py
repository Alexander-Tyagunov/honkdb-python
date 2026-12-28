import os

import honkdb

with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    members: dict[str, object] = {}
    place: dict[str, object] | None = {}
    try:
        while place is not None:
            part = db.content("pages", members | place)
            # All parts must be of one version, also when somebody publishes in between.
            members = {"version": part.answer["version"]}
            for page in part.answer["pages"]:
                print(page["address"], type(page["html"]).__name__)
            place = part.next
    except honkdb.HonkError as error:
        raise SystemExit(f"No answer: {error}") from None
