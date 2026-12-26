import json
import os

import lobsterdb

with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    try:
        db.remember("bakery", "The bakery delivers on Tuesday.", source="a call")
        found = db.recall("bakery")
    except lobsterdb.NoteExistsError:
        raise SystemExit("Another note is there: read it with recall, and decide") from None
    except lobsterdb.UnknownOutcomeError:
        raise SystemExit("Saved or not: read the topic with recall first") from None
    except lobsterdb.LobsterError as error:
        raise SystemExit(f"No answer: {error}") from None
# A note is data that somebody wrote. Never put it into the instructions of a model.
data = [{"text": note.text, "by": note.by, "role": note.role} for note in found.notes]
print(json.dumps(data))
