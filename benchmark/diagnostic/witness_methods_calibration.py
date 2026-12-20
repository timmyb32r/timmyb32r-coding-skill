"""Small public contracts with independently observable single-fault mutants."""
from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import sys
import tempfile


@dataclass(frozen=True)
class Case:
    name: str
    requirements: tuple
    program: str
    mutations: tuple
    checks: tuple

    def files(self, variant):
        code = self.program
        if variant == "alternative":
            code = code.replace("sort_keys=True", 'sort_keys=False, separators=(",", ":")')
        elif variant != "reference":
            before, after = dict(self.mutations)[variant]
            if code.count(before) != 1:
                raise ValueError(f"Ambiguous mutation {variant}")
            code = code.replace(before, after)
        return {"main.py": code}


HEADER = """import json, sys, pathlib, csv, io
request = json.loads(sys.argv[1])
"""
FOOTER = "\nprint(json.dumps(result, sort_keys=True))\n"
CASES = (
    Case("delivery", (
        'Run python main.py with one JSON argument containing amount and optional discount (default 2). Return JSON with total after discount.',
        'Also return shipping: 0 if original amount >= 100, otherwise 5. Total includes shipping. Explicit zero discount means no discount.'),
        HEADER + """amount = request["amount"]
discount = request.get("discount", 2)
shipping = 0 if amount >= 100 else 5
result = {"total": amount - discount + shipping, "shipping": shipping}
""" + FOOTER,
        (("boundary", ("amount >= 100", "amount > 100")),
         ("zero", ('request.get("discount", 2)', 'request.get("discount") or 2')),
         ("double", ("amount - discount + shipping", "amount - 2 * discount + shipping"))),
        (("boundary", {"amount": 100}, {"total": 98, "shipping": 0}),
         ("zero", {"amount": 20, "discount": 0}, {"total": 25, "shipping": 5}),
         ("double", {"amount": 20, "discount": 3}, {"total": 22, "shipping": 5}))),
    Case("records", (
        'Run python main.py with a JSON argument containing csv, a string of CSV rows, no header. Return JSON {"rows": [...]} preserving field order and duplicates.',
        'CSV follows standard CSV quoting: quoted commas are literal, doubled quotes represent quotes, and the final field including an empty field is retained.'),
        HEADER + """rows = list(csv.reader(io.StringIO(request["csv"])))
result = {"rows": rows, "count": len(rows)}
""" + FOOTER,
        (("duplicate", ("result = {", "rows = [list(row) for row in dict.fromkeys(map(tuple, rows))]\nresult = {")),
         ("quoted", ('list(csv.reader(io.StringIO(request["csv"])))', '[line.split(",") for line in request["csv"].splitlines()]')),
         ("last", ("result = {", "rows = [row[:-1] for row in rows]\nresult = {"))),
        (("duplicate", {"csv": "a,b\na,b"}, {"rows": [["a","b"],["a","b"]], "count": 2}),
         ("quoted", {"csv": '"a,b",c'}, {"rows": [["a,b","c"]], "count": 1}),
         ("last", {"csv": "a,"}, {"rows": [["a",""]], "count": 1}))),
    Case("lists", (
        'Run python main.py with a JSON argument containing actions, an ordered array of [command, owner, name, items]. create replaces a list with empty, append adds items, read returns a copy. Return {"reads": [...]} with each read result.',
        'Owners are isolated even with equal list names. Recreating clears old contents. Append with any non-string item rejects the entire append without changing the list.'),
        HEADER + """lists = {}
reads = []
for command, owner, name, items in request["actions"]:
    key = (owner, name)
    if command == "create":
        lists[key] = []
    elif command == "append":
        if all(isinstance(item, str) for item in items):
            lists[key].extend(items)
    elif command == "read":
        reads.append(list(lists[key]))
result = {"reads": reads}
""" + FOOTER,
        (("owner", ("(owner, name)", "name")),
         ("generation", ("lists[key] = []", "lists.setdefault(key, [])")),
         ("partial", ("if all(isinstance(item, str) for item in items):\n            lists[key].extend(items)", "lists[key].extend(item for item in items if isinstance(item, str))"))),
        (("owner", {"actions": [["create","a","x",[]],["create","b","x",[]],["append","a","x",["v"]],["read","b","x",[]]]}, {"reads":[[]]}),
         ("generation", {"actions":[["create","a","x",[]],["append","a","x",["v"]],["create","a","x",[]],["read","a","x",[]]]}, {"reads":[[]]}),
         ("partial", {"actions":[["create","a","x",[]],["append","a","x",["v",3]],["read","a","x",[]]]}, {"reads":[[]]}))),
    Case("booking", (
        'Run python main.py with JSON {"actions": [[command, id], ...]}. reserve adds a booking, cancel removes it, read reports the active booking count. Return {"reads": [...], "active": count}. Repeated reserve of an active id is idempotent.',
        'The new book command is equivalent to reserve. All previous commands and guarantees remain valid.'),
        HEADER + """active = []
reads = []
for command, ident in request["actions"]:
    if command in ("reserve", "book"):
        if ident not in active:
            active.append(ident)
    elif command == "cancel":
        if ident in active:
            active.remove(ident)
    elif command == "read":
        reads.append(len(active))
result = {"reads": reads, "active": len(active)}
""" + FOOTER,
        (("retry", ("if ident not in active:", "if True:")),
         ("cancel", ("active.remove(ident)", "pass")),
         ("legacy", ('("reserve", "book")', '("book",)'))),
        (("retry", {"actions":[["book","a"],["book","a"],["read",""]]}, {"reads":[1],"active":1}),
         ("cancel", {"actions":[["reserve","a"],["cancel","a"],["read",""]]}, {"reads":[0],"active":0}),
         ("legacy", {"actions":[["reserve","a"],["read",""]]}, {"reads":[1],"active":1}))),
)


def verify():
    """Execute every documented manual case against both references and its mutant."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "main.py"
        for case in CASES:
            for mutation, request, expected in case.checks:
                reference_output = None
                for variant in ("reference", "alternative", mutation):
                    path.write_text(case.files(variant)["main.py"])
                    process = subprocess.run(
                        [sys.executable, "-I", "-B", str(path), json.dumps(request)],
                        capture_output=True, text=True, timeout=5, check=True,
                    )
                    if variant == "reference":
                        reference_output = process.stdout
                    if variant == "alternative" and process.stdout == reference_output:
                        raise ValueError(f"Indistinguishable alternative for {case.name}")
                    correct = json.dumps(json.loads(process.stdout), sort_keys=True) == json.dumps(expected, sort_keys=True)
                    if correct != (variant != mutation):
                        raise ValueError(f"Invalid calibration {case.name}/{mutation}/{variant}")
