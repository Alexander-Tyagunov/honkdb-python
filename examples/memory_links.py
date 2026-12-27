import os

import honkdb


def meaning(text: str) -> honkdb.Vector:
    """Ask your model for the numbers here. These only count two words."""
    words = text.lower().split()
    values = [words.count("bread") + 0.1, words.count("invoice") + 0.1]
    return honkdb.Vector("two-words", values)


with honkdb.Client("http://127.0.0.1:7600", os.environ["HONK_TOKEN"]) as db:
    try:
        rule = "The invoice comes by mail."
        first = db.remember("payment", rule, vector=meaning(rule))
        assert first.id is not None
        rule = "Order bread before noon."
        db.remember("order", rule, vector=meaning(rule), links=[first.id])
        question = "Until when can I get bread?"
        found = db.recall(question, vector=meaning(question))
    except honkdb.HonkError as error:
        raise SystemExit(f"No answer: {error}") from None
for note in found.notes:
    print(note.topic, note.links == [first.id])
