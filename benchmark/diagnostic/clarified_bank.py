"""Prepare shared SCB v3/v4 public-contract banks.

By default only deterministic explicit/model witnesses are built, with no paid
calls. --prior-bank can point to an approved prior run with bank/, retained/,
supplement/, and methods/ stage records. --generate --max-calls N optionally
creates fresh public witnesses via the quota-guarded shared bank generator.
The output contains banks/<task>/<checkpoint>/result.json and can be reused by
all experimental profiles. Keep it outside the repository.
"""

from concurrent.futures import ThreadPoolExecutor
import argparse
import os
import re
from pathlib import Path

import diagnostic as d
import public_witness_bank as wb
import public_witness
import slop
import model_based
import oracle_evidence
import witness_methods_bank as methods
import witness_methods_execution

TASKS = {
    "scb-file-query-tool",
    "scb-dynamic-buffer",
    "scb-mvvault",
    "scb-execution-server",
}
SEED = 82431


def previous_witnesses(prior, task, checkpoint):
    if prior is None:
        return
    seen = set()
    for kind in ("bank", "retained", "supplement"):
        record = d.read(prior / kind / task["id"] / str(checkpoint) / "result.json")
        for witness in record["witnesses"]:
            code = witness["code"]
            if code not in seen:
                seen.add(code)
                yield dict(witness, id=f"old-{kind[:3]}-{witness['id'][:52]}")


def compatible(witness, requirements, task, checkpoint):
    try:
        wb.validate_witness(witness, requirements)
    except ValueError:
        return False
    text = " ".join(witness[k] for k in ("requirement", "description", "code")).lower()
    if task["id"] == "scb-dynamic-buffer":
        # The previous named thresholds were explicitly withdrawn.
        if ("age" in text or "score" in text) and ("20" in text or "80" in text):
            return False
        if checkpoint >= 3 and "toggle" in text:
            return False
    return True


def screen(task, checkpoint, requirements, witnesses):
    accepted, rejected = wb.check_reference(task, checkpoint, requirements, witnesses)
    accepted, second = wb.check_reference(task, checkpoint, requirements, accepted)
    return accepted, rejected + second


SERVER = """
import http.client,json,socket,subprocess,sys,time,shlex
with socket.socket() as sock:
    sock.bind(("localhost",0))
    port=sock.getsockname()[1]
server=subprocess.Popen([sys.executable,"main.py","--address","localhost","--port",str(port)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
def execute(body):
    client=http.client.HTTPConnection("localhost",port,timeout=5)
    try:
        client.request("POST","/v1/execute",json.dumps(body),{"Content-Type":"application/json"})
        response=client.getresponse()
        result=json.loads(response.read())
        check(response.status==201 and result.get("exit_code")==0,"successful execute",(response.status,result))
        return result["stdout"]
    finally:
        client.close()
try:
    deadline=time.monotonic()+5
    while True:
        try:
            with socket.create_connection(("localhost",port),timeout=.1):
                break
        except OSError:
            if time.monotonic()>=deadline or server.poll() is not None:
                raise AssertionError("server not ready")
    BODY
finally:
    server.terminate()
    try: server.wait(timeout=2)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait(timeout=2)
"""
STDIN = """
    command=shlex.quote(sys.executable)+" -c "+shlex.quote("import sys,json;print(json.dumps(sys.stdin.read()))")
    for value,expected in [([],''),(['honey','  oat'],'honey\\n  oat\\n'),('grain  ','grain  '),(['a\\n','b'],'a\\n\\nb\\n')]:
        observed=json.loads(execute({"command":command,"stdin":value}))
        check(observed==expected,expected,observed)
"""
RAW = """
    script="import json,gzip;from pathlib import Path;print(json.dumps([Path('note.json').read_text(),gzip.decompress(Path('note.yml.gz').read_bytes()).decode(),json.loads(Path('record.json').read_text())]))"
    command=shlex.quote(sys.executable)+" -c "+shlex.quote(script)
    expected=["spruce  ","grove\\n",{"state":"ripe"}]
    observed=json.loads(execute({"command":command,"files":{"note.json":"spruce  ","note.yml.gz":"grove\\n","record.json":{"state":"ripe"}}}))
    check(observed==expected,expected,observed)
"""
SQL_NULL = """
import csv,sqlite3
from pathlib import Path
from contextlib import closing
data=Path("data")
data.mkdir()
(data/"stock.csv").write_text("item,amount\\n11,7\\n13,NULL\\n17,null\\n19,\\n23,9\\n")
sql="SELECT COUNT(amount) AS available, SUM(amount) AS total FROM stock"
with closing(sqlite3.connect(":memory:")) as connection:
    connection.execute("CREATE TABLE stock(item INTEGER,amount INTEGER)")
    connection.executemany("INSERT INTO stock VALUES(?,?)",[(11,7),(13,None),(17,None),(19,None),(23,9)])
    expected=[["available","total"],*[[str(value) for value in row] for row in connection.execute(sql)]]
run_cli("--data",str(data),"--sql",sql,"--out","result.csv",expected_returncode=0)
with Path("result.csv").open(newline="") as stream:
    observed=list(csv.reader(stream))
check(observed==expected,expected,observed)
"""

SQL_RECURSIVE = """
import csv,sqlite3
from pathlib import Path
from contextlib import closing
data=Path("data")
data.mkdir()
(data/"folders.csv").write_text("folder,parent,enabled\\n11,NULL,1\\n13,11,0\\n17,13,1\\n19,11,1\\n23,NULL,0\\n")
sql=("WITH RECURSIVE branch(folder,depth) AS (SELECT folder,0 FROM folders WHERE parent IS NULL "
     "UNION ALL SELECT f.folder,b.depth+1 FROM folders f JOIN branch b ON f.parent=b.folder) "
     "SELECT b.folder,b.depth FROM branch b WHERE EXISTS "
     "(SELECT 1 FROM folders f WHERE f.folder=b.folder AND f.enabled=1) ORDER BY b.folder")
with closing(sqlite3.connect(":memory:")) as connection:
    connection.execute("CREATE TABLE folders(folder INTEGER,parent INTEGER,enabled INTEGER)")
    connection.executemany("INSERT INTO folders VALUES(?,?,?)",
                            [(11,None,1),(13,11,0),(17,13,1),(19,11,1),(23,None,0)])
    expected=[["folder","depth"],*[[str(value) for value in row] for row in connection.execute(sql)]]
run_cli("--data",str(data),"--sql",sql,"--out","result.csv",expected_returncode=0)
with Path("result.csv").open(newline="") as stream:
    observed=list(csv.reader(stream))
check(observed==expected,expected,observed)
"""


def server_code(body, checkpoint):
    template = SERVER
    if checkpoint >= 6:
        template = template.replace(
            "def execute(body):",
            'def execute(body):\n    body={**body,"environment":"v3-public-env"}',
        )
        setup = """
    client=http.client.HTTPConnection("localhost",port,timeout=5)
    try:
        client.request("POST","/v1/environment",json.dumps({"name":"v3-public-env","concurrency_mode":"fork"}),{"Content-Type":"application/json"})
        response=client.getresponse()
        payload=response.read()
        check(response.status==201,"environment created",(response.status,payload))
    finally:
        client.close()
"""
        body = setup + body
    return template.replace("    BODY", body.rstrip())


def explicit_witnesses(task, checkpoint):
    if task["id"] == "scb-execution-server":
        yield {
            "id": "v3-stdin-lines",
            "requirement": "A string STDIN is transmitted unchanged.",
            "description": "Raw string and array STDIN, whitespace and final newline.",
            "code": server_code(STDIN, checkpoint),
        }
        if checkpoint >= 3:
            yield {
                "id": "v3-raw-file-text",
                "requirement": "A string supplied as a file value represents raw text",
                "description": "Raw string file values and structured objects preserve their distinct contracts.",
                "code": server_code(RAW, checkpoint),
            }
    elif task["id"] == "scb-file-query-tool":
        yield {
            "id": "v3-delimited-null",
            "requirement": "For CSV/TSV source fields, treat an empty field and the literal marker NULL as absent values before inferring column types.",
            "description": "NULL variants normalized before typing; compared with independent SQLite oracle.",
            "code": SQL_NULL,
        }
        if checkpoint >= 5:
            yield {
                "id": "v3-recursive-null-oracle",
                "requirement": "Recursive CTEs",
                "description": "Recursion, nullable roots, and correlated EXISTS checked against SQLite.",
                "code": SQL_RECURSIVE,
            }


def screen_independent(task, checkpoint, requirements, witnesses, *, verified, source):
    if not witnesses:
        return [], []
    files = wb.reference_files(task, checkpoint)
    context = wb.reference_context(task, checkpoint, requirements)
    observations = [
        public_witness.evaluate(files, context, witnesses) for _ in range(2)
    ]
    accepted = []
    decisions = []
    for witness, first, second in zip(witnesses, *observations, strict=True):
        if first["id"] != witness["id"] or second["id"] != witness["id"]:
            raise ValueError("Reference result identity mismatch")
        # A known oracle can justify a concrete observed disagreement. An
        # inconclusive harness run is never treated as proof of a defect.
        trusted = verified and all(
            row["status"] in ("ok", "caught") for row in (first, second)
        )
        evidence = oracle_evidence.IndependentEvidence(
            source,
            witness["requirement"],
            {"status": "ok"},
            contract_verified=trusted,
            identifiable=verified,
        )
        decision = oracle_evidence.adjudicate([first, second], evidence)
        decisions.append({"id": witness["id"], **decision})
        if decision["status"] == "accepted":
            accepted.append(witness)
    return accepted, decisions


def selected_model_witnesses(checkpoint, requirements, mode):
    # Cover every active domain at least once. Rotate language targets so
    # native compilation doesn't dominate the entire benchmark budget.
    languages = (
        ("python", "javascript")
        if checkpoint < 3
        else ("python", "javascript", "cpp", "rust")
    )

    def by_domain(seed):
        all_witnesses = model_based.dynamic_witnesses(
            checkpoint, requirements, seed=seed, languages=languages, mode=mode
        )
        result = {}
        for witness in all_witnesses:
            domain = witness["id"].removeprefix("model-" + mode + "-").rsplit("-", 1)[0]
            result.setdefault(domain, []).append(witness)
        return result

    groups = by_domain(SEED)
    witnesses = [
        options[index % len(options)] for index, options in enumerate(groups.values())
    ]
    if mode == "contract":
        # A second predeclared fresh seed covers newly introduced operation
        # families, and at native-target expansion exercises every family.
        second_seed = 184731
        secondary = by_domain(second_seed)
        introduced = {
            domain.name
            for domain in model_based.domains()
            if domain.checkpoint == checkpoint or checkpoint == 3
        }
        for index, (domain, options) in enumerate(secondary.items()):
            if domain in introduced:
                chosen = options[(index + 1) % len(options)]
                witnesses.append({**chosen, "id": chosen["id"] + "-s2"})
    return witnesses


def prepare(output, task, checkpoint, *, prior=None, generated=None):
    requirements = [
        slop.stage(task, i)["requirement"] for i in range(1, checkpoint + 1)
    ]
    folder = output / "banks" / task["id"] / str(checkpoint)
    path = folder / "result.json"
    if path.exists():
        saved = d.read(path)
        if saved["public_sha256"] != methods.digest(requirements):
            raise ValueError("Public contract changed")
        return saved
    old = [
        w
        for w in previous_witnesses(prior, task, checkpoint)
        if compatible(w, requirements, task, checkpoint)
    ]
    if generated is not None:
        old.extend(generated["witnesses"])
    # Same deterministic order and double-screen every retained witness.
    accepted, rejected = screen(task, checkpoint, requirements, old)
    explicit = list(explicit_witnesses(task, checkpoint))
    for w in explicit:
        wb.validate_witness(w, requirements)
    # Explicit byte-level contracts with independent deterministic calculations.
    # Upstream reference disagreements are recorded, not silently discarded.
    explicit_accepted, explicit_observations = screen_independent(
        task,
        checkpoint,
        requirements,
        explicit,
        verified=True,
        source="literal v3 contract and independent byte/SQLite oracle",
    )
    result = {
        "public_sha256": methods.digest(requirements),
        "witnesses": accepted + explicit_accepted,
        "rejected": rejected,
        "explicit_reference": explicit_observations,
    }
    # Recheck previously selected method portfolio, same public requirement.
    old_methods = (
        []
        if prior is None
        else d.read(prior / "methods" / task["id"] / str(checkpoint) / "result.json")[
            "method_witnesses"
        ]
    )
    method_witnesses = []
    for old_witness in old_methods:
        if not compatible(
            {k: old_witness[k] for k in ("id", "requirement", "description", "code")},
            requirements,
            task,
            checkpoint,
        ):
            continue
        witness = {k: v for k, v in old_witness.items() if k != "reference_checks"}
        try:
            methods.validate_frozen(
                witness, requirements, list(range(1, checkpoint + 1))
            )
            entry = {
                "method": witness["id"],
                "status": "ready",
                "witness": witness,
                "prompt_sha256": methods.digest(
                    {"witness": witness, "public": result["public_sha256"]}
                ),
            }
            screened = witness_methods_execution.screen_reference(
                folder / witness["id"],
                entry,
                wb.reference_files(task, checkpoint),
                wb.reference_context(task, checkpoint, requirements),
            )
            if screened["status"] == "ready":
                methods.validate_frozen(
                    screened["witness"],
                    requirements,
                    list(range(1, checkpoint + 1)),
                    screened=True,
                )
                method_witnesses.append(screened["witness"])
        except (ValueError, KeyError):
            continue
    result["method_witnesses"] = method_witnesses
    model = []
    hypotheses = []
    disagreements = []
    if task["id"] == "scb-dynamic-buffer":
        contract = selected_model_witnesses(checkpoint, requirements, "contract")
        conjectures = selected_model_witnesses(checkpoint, requirements, "hypothesis")
        for witness in contract + conjectures:
            wb.validate_witness(witness, requirements)
        model, contract_decisions = screen_independent(
            task,
            checkpoint,
            requirements,
            contract,
            verified=True,
            source="known program training replay and buffer/resume invariance",
        )
        hypotheses, hypothesis_decisions = screen_independent(
            task,
            checkpoint,
            requirements,
            conjectures,
            verified=False,
            source="finite grammar hypothesis; alternative programs outside grammar remain possible",
        )
        disagreements = contract_decisions + hypothesis_decisions
    result["model_witnesses"] = model + hypotheses
    result["model_reference_disagreement"] = disagreements
    result["model_contract_count"] = len(model)
    result["model_hypothesis_count"] = len(hypotheses)
    d.record(path, result)
    print(
        task["id"],
        checkpoint,
        "common",
        len(result["witnesses"]),
        "methods",
        len(method_witnesses),
        "model",
        len(result["model_witnesses"]),
        "disagreements",
        len(disagreements),
        flush=True,
    )
    return result



BANK_FIELDS = ("witnesses", "method_witnesses", "model_witnesses")


def executable_identity(field, witness):
    code = witness["code"]
    if field != "model_witnesses":
        return code
    # Generated model scripts use the checkpoint only to enable Python resume
    # from stage 2 onward. Retain the original script and ID if it is equivalent.
    if code.count("checkpoint") == 1:
        return re.sub(r"(?m)^checkpoint=[1-4]$", "checkpoint=1", code)
    if code.count("checkpoint") == 2 and "if checkpoint >= 2 and len(whole) > 1:" in code:
        return re.sub(r"(?m)^checkpoint=[2-4]$", "checkpoint=2", code)
    return code


def carry_witnesses(previous, introduced, requirements, checkpoint):
    """Keep the exact prior executable witness, except explicit supersession."""
    result = {field: [] for field in BANK_FIELDS}
    dropped = []
    for field in BANK_FIELDS:
        identities = {}
        codes = set()
        for original in (*previous.get(field, []), *introduced.get(field, [])):
            witness = dict(original)
            text = (witness["requirement"] + " " + witness["description"]).lower()
            if checkpoint >= 3 and "toggle" in text and any(marker in text for marker in ("rising-edge", "rising edge", "false-to-true")):
                dropped.append({"id": witness["id"], "reason": "checkpoint 3 explicitly supersedes rising-edge toggle"})
                continue
            identity = executable_identity(field, witness)
            if identity in codes:
                continue
            if witness["id"] in identities:
                if field == "method_witnesses":
                    raise ValueError("Different method checks cannot share a method identifier")
                suffix = f"-cp{checkpoint}"
                witness["id"] = witness["id"][:64-len(suffix)] + suffix
                if witness["id"] in identities:
                    raise ValueError("Duplicate cumulative witness identifier")
            if field == "method_witnesses":
                methods.validate_frozen(witness, requirements, list(range(1, checkpoint + 1)), screened=True)
            else:
                wb.validate_witness(witness, requirements)
            identities[witness["id"]] = witness
            codes.add(identity)
            result[field].append(witness)
    return result, dropped


def build_dynamic_v5(output, prior):
    """Build a frozen, cumulative bank from an earlier independently approved bank."""
    if prior is None:
        raise ValueError("V5 requires the previously frozen V4 bank")
    output = d.private_output(output)
    slop.verify_source()
    images = slop.pin_images(True, families={"dynamic_buffer"})
    task, = [t for t in slop.load_tasks() if t["id"] == "scb-dynamic-buffer"]
    if task["stages"] != 4:
        raise ValueError("Unexpected Dynamic Buffer task stage count")
    prior_manifest = d.read(prior / "manifest.json")
    records = {}
    requirements = []
    for checkpoint in range(1, 5):
        key = f"{task['id']}/{checkpoint}"
        record = d.read(prior / "banks" / key / "result.json")
        if methods.digest(record) != prior_manifest["bank_sha256"][key]:
            raise ValueError(f"Prior bank changed: {key}")
        records[checkpoint] = record
        requirements.append(slop.stage(task, checkpoint)["requirement"])
    with d.acquire_output_lock(output):
        d.record(output / "registration.json", {
            "source_revision": slop.REVISION, "images": images,
            "prior": {str(cp): methods.digest(record) for cp, record in records.items()},
            "public": methods.digest(requirements), "seed": SEED,
            "builder_sha256": methods.digest(Path(__file__).read_text()),
            "model_sha256": methods.digest(Path(model_based.__file__).read_text()),
        })
        prior_cumulative = {}
        results = []
        for checkpoint in range(1, 5):
            path = output / "banks" / task["id"] / str(checkpoint) / "result.json"
            if path.exists():
                result = d.read(path)
            else:
                current = records[checkpoint]
                decisions = []
                if checkpoint == 1:
                    # New row-local domains are independent of every archived candidate.
                    extra_names = {domain.name for domain in model_based.domains(extended=True)} - {domain.name for domain in model_based.domains()}
                    extra = []
                    for mode in ("contract", "hypothesis"):
                        witnesses = [w for w in model_based.dynamic_witnesses(1, requirements[:1], seed=SEED,
                            languages=("python", "javascript"), mode=mode, extended=True)
                            if any(w["id"].startswith(f"model-{mode}-{name}-") for name in extra_names)]
                        selected = []
                        for index, name in enumerate(sorted(extra_names)):
                            language = ("python", "javascript")[(index + (mode == "hypothesis")) % 2]
                            selected.extend(w for w in witnesses if w["id"] == f"model-{mode}-{name}-{language}")
                        accepted, observations = screen_independent(task, checkpoint, requirements[:checkpoint],
                            selected, verified=mode == "contract", source="independent row-local operation oracle")
                        extra.extend(accepted)
                        decisions.extend(observations)
                    current = {**current, "model_witnesses": [*current["model_witnesses"], *extra]}
                bank, dropped = carry_witnesses(prior_cumulative, current, requirements[:checkpoint], checkpoint)
                result = {**bank, "public_sha256": methods.digest(requirements[:checkpoint]),
                          "rejected": dropped, "explicit_reference": [],
                          "model_reference_disagreement": decisions,
                          "model_contract_count": sum(w["id"].startswith("model-contract-") for w in bank["model_witnesses"]),
                          "model_hypothesis_count": sum(w["id"].startswith("model-hypothesis-") for w in bank["model_witnesses"])}
                d.record(path, result)
            prior_cumulative = result
            results.append(result)
            print("CUMULATIVE BANK", checkpoint, {field: len(result[field]) for field in BANK_FIELDS}, flush=True)
        return results

def build(output, *, prior=None, jobs=4, generate=False, max_calls=0):
    if os.environ.get("TIMMY_SCB_CLARIFICATIONS") == "v5":
        if generate:
            raise ValueError("V5 uses the frozen prior bank and deterministic additions")
        return build_dynamic_v5(output, prior)
    output = d.private_output(output)
    if os.environ.get("TIMMY_SCB_CLARIFICATIONS") not in ("v3", "v4"):
        raise ValueError(
            "Select TIMMY_SCB_CLARIFICATIONS=v3 or v4 before building the shared bank"
        )
    slop.verify_source()
    images = slop.pin_images(True, families={"default", "dynamic_buffer"})
    tasks = [t for t in slop.load_tasks() if t["id"] in TASKS]
    work = [
        (t, n, [slop.stage(t, i)["requirement"] for i in range(1, n + 1)])
        for n in range(1, 7)
        for t in tasks
        if n <= t["stages"]
    ]
    if len(work) != 21:
        raise ValueError("Expected exactly 21 public checkpoints")
    # Deliberately freeze the actual input material, not its absolute location.
    prior_hashes = {}
    if prior is not None:
        for task, number, _ in work:
            for kind in ("bank", "retained", "supplement", "methods"):
                path = Path(kind) / task["id"] / str(number) / "result.json"
                prior_hashes[str(path)] = methods.digest(d.read(prior / path))
    registration = {
        "source_revision": slop.REVISION,
        "images": images,
        "seed": SEED,
        "source_sha256": {
            source.__name__: methods.digest(Path(source.__file__).read_text())
            for source in (
                model_based,
                oracle_evidence,
                wb,
                slop,
                public_witness,
                methods,
                witness_methods_execution,
            )
        },
        "builder_sha256": methods.digest(Path(__file__).read_text()),
        "prior_inputs": prior_hashes,
        "generate": generate,
        "generation_model": (
            {
                "provider": wb.model.client_identity(),
                "model": wb.model.MODEL,
                "effort": wb.model.EFFORT,
            }
            if generate
            else None
        ),
        "public": {
            f"{task['id']}/{number}": methods.digest(requirements)
            for task, number, requirements in work
        },
    }
    with d.acquire_output_lock(output):
        d.record(output / "registration.json", registration)
        generated = {}
        if generate:
            wb.check_budget(output / "generated", work, [], max_calls)

            def generate_one(stage, before_sample):
                task, number, requirements = stage
                result = wb.generate_stage(
                    output / "generated", task, number, requirements, before_sample
                )
                return (task["id"], number), result

            generated = dict(wb.generate_in_parallel(work, jobs, generate_one))

        def prepare_one(stage):
            task, number, _ = stage
            return prepare(
                output,
                task,
                number,
                prior=prior,
                generated=generated.get((task["id"], number)),
            )

        with ThreadPoolExecutor(max_workers=jobs) as pool:
            return list(pool.map(prepare_one, work))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prior-bank", type=Path)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument(
        "--generate",
        action="store_true",
        help="Generate a fresh base bank; incurs model calls",
    )
    parser.add_argument(
        "--max-calls",
        type=int,
        help="Maximum uncached calls (required with --generate)",
    )
    args = parser.parse_args()
    if args.jobs < 1 or (args.max_calls is not None and args.max_calls < 0):
        parser.error("jobs must be positive and max-calls nonnegative")
    if args.generate != (args.max_calls is not None):
        parser.error("--generate requires --max-calls, and vice versa")
    if args.generate and wb.model.CLIENT != "codex":
        parser.error("Public witness generation is fixed to Codex")
    results = build(
        args.output,
        prior=args.prior_bank,
        jobs=args.jobs,
        generate=args.generate,
        max_calls=args.max_calls or 0,
    )
    print("BANK DONE", len(results), flush=True)


if __name__ == "__main__":
    main()
