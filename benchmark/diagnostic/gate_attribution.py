"""Evaluator-only links from public facts to official first divergences.

The evaluator inspects the operation, precondition and effect in each relevant
failed official check before recording its relation to the public fact. A
shared blind verdict is never evidence of a shared official cause.
"""

RELATIONS = {"matched", "different_cause", "insufficient_data"}


def index_relations(rows, observed_facts, draft_fields):
    """Index independent judgements by (D, evidence id).

    Each input row has the D fields, `id` and `relation`. Extra evaluator
    fields (e.g. references to first divergences) can be retained in the
    assessment file. They must not be sent to a blind reviewer.
    """
    result = {}
    for row in rows:
        draft = tuple(row[field] for field in draft_fields)
        key = (draft, row["id"])
        if key not in observed_facts:
            raise ValueError(f"Attribution outside observed facts: {key}")
        if key in result or row["relation"] not in RELATIONS:
            raise ValueError(f"Duplicate or invalid attribution: {key}")
        result[key] = row["relation"]
    return result
