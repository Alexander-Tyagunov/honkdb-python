import os

import honkdb

with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        text = "orders | sort id | take 1 | select id, customer"
        [(order, customer)] = db.query(text).rows
        habit = "Pays each invoice after the first reminder."
        cites = [f"orders/{order}"]
        db.remember("habit", habit, about="customers", record=customer, cites=cites)
        # An agent that works on the order finds the note about its customer, without a word of it.
        found = db.recall(about="orders", record=order, limit=1, steps=True)
    except honkdb.HonkError as error:
        raise SystemExit(f"No answer: {error}") from None
for note in found.notes:
    print(note.text, *note.cites)
for step in found.steps:
    print(step.record or "a note", step.by, step.from_step)
