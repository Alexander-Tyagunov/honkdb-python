import os

import honkdb

with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        live = db.content("versions").answer["live"]
        document = db.content("outline", {"path": "index"}).answer["document"]
        change = {"op": "publish", "documents": [document], "expected": live}
        tried = db.dry_run([change]).content
        assert tried is not None
        for one in tried[0]["changes"]:
            print(one["path"], one["change"])
        # Show the changes to a person here. The hash stops the publish when a draft changed since.
        done = db.write([change | {"sha256": tried[0]["sha256"]}]).content
        assert done is not None
        print("version", done[0]["version"])
    except honkdb.UnknownOutcomeError:
        raise SystemExit("Published or not: ask for the versions first") from None
    except honkdb.HonkError as error:
        raise SystemExit(f"No answer: {error}") from None
