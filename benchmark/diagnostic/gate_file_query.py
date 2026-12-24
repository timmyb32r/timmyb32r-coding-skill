"""Public witness for JSON source values and SQL null counting."""


REQUIREMENT = "a JSON string containing the text NULL remains a string, distinct from JSON null."

# Unlike clarified_bank.SQL_NULL, this witness reads JSON rather than CSV:
# the literal string NULL is a present value here.
JSON_COUNT = """
import csv
import json
import tempfile
from pathlib import Path

expected = [["available"], ["2"]]
sql = "SELECT COUNT(value) AS available FROM stock"
for values in ([None, "NULL", "oak"], ["oak", None, "NULL"]):
    with tempfile.TemporaryDirectory(dir=".") as temporary:
        root = Path(temporary)
        data = root / "data"
        data.mkdir()
        (data / "stock.json").write_text(
            json.dumps([{"value": value} for value in values]), encoding="utf-8"
        )
        output = root / "result.csv"
        run_cli("--data", str(data), "--sql", sql, "--out", str(output), expected_returncode=0)
        observed = None
        if output.is_file():
            try:
                with output.open(encoding="utf-8", newline="") as stream:
                    observed = list(csv.reader(stream, strict=True))
            except (UnicodeError, csv.Error) as error:
                observed = {"invalid CSV": str(error)}
        check(observed == expected,
              {"values": values, "rows": expected},
              {"values": values, "rows": observed}, label="count")
"""


def propose(checkpoint, requirements):
    """Return a witness with its required labels, or a reason it is inapplicable."""
    if checkpoint < 1 or not any(REQUIREMENT in spec for spec in requirements):
        return "Not applicable: public contract does not explicitly distinguish JSON NULL strings and null values."
    witness = {
        "id": "json-null-count",
        "requirement": REQUIREMENT,
        "description": "JSON null is absent but the text NULL is counted, in either input order.",
        "code": JSON_COUNT,
    }
    return witness, {"count"}
