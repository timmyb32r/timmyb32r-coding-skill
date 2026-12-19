"""Run paired review tasks and obtain independently blinded scores with Codex CLI or deepclaude."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import random
import subprocess
import sys

BENCH = Path(__file__).resolve().parent
ROOT = BENCH.parent
HOLDOUT_SPEC = importlib.util.spec_from_file_location("holdout", BENCH / "holdout.py")
holdout = importlib.util.module_from_spec(HOLDOUT_SPEC)
HOLDOUT_SPEC.loader.exec_module(holdout)
sys.path.insert(0, str(ROOT / "benchmark" / "try01"))
import model  # noqa: E402

SKILL_PATHS = (
    "skills/timmy-code-style/SKILL.md",
    "skills/timmy-posd/SKILL.md",
    "skills/timmy-code-style/references/go.md",
    "skills/timmy-posd/references/go.md",
    "skills/timmy-code-style/references/review.md",
)
CODEX = [
    "codex", "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
    "--sandbox", "read-only", "--skip-git-repo-check",
    "--disable", "hooks", "--disable", "apps",
    "-c", 'approval_policy="never"',
]


def codex_review_args(directory, model_name, output):
    """The Codex review command; the deepclaude branch runs model.deepclaude_session."""
    return [*CODEX, "-C", str(directory / "empty"), "-m", model_name, "-o", str(output), "-"]


def run_review(directory, blind_id, instructions, model_name):
    prompt = directory / f"{blind_id}.prompt.txt"
    output = directory / f"{blind_id}.answer.txt"
    if output.exists() and output.stat().st_size != 0:
        raise ValueError(f"{blind_id}: preserve the previous review before retrying")
    prompt.write_text(instructions)
    with (directory / f"{blind_id}.log").open("w") as log:
        if model.CLIENT not in model.CLIENTS:
            raise RuntimeError(f"unsupported client: {model.CLIENT}")
        if model.CLIENT == "codex":
            process = subprocess.run(
                codex_review_args(directory, model_name, output),
                input=instructions,
                text=True,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=180,
            )
            if process.returncode or not output.is_file() or not output.read_text().strip():
                raise ValueError(f"{blind_id}: empty or failed model answer, status {process.returncode}")
        else:
            try:
                payload, _ = model.deepclaude_session(
                    instructions, model_name, timeout=180,
                    sink=lambda stdout, stderr: (log.write(stdout), log.write(stderr)),
                )
                answer = model.deepclaude_text(payload)
            except RuntimeError as error:
                raise ValueError(f"{blind_id}: {error}") from None
            output.write_text(answer)
    print(f"{blind_id}: received", flush=True)


def judge_reuse_error(metadata, model_name):
    """--judge-only must not mix clients, endpoints, efforts or models into an existing run."""
    if model.legacy_client(metadata) != model.CLIENT:
        return f"the original run used the {model.legacy_client(metadata)} client, current is {model.CLIENT}"
    if model.client_endpoint():
        if metadata.get("endpoint") != model.client_endpoint():
            return "the original run used a different endpoint"
        if metadata.get("effort") != model.EFFORT:
            return "the original run used a different effort"
    if metadata["model"] != model_name:
        return "--model must match the original run"
    return None


def skills_text(revision):
    sections = []
    for path in SKILL_PATHS:
        if revision == "working":
            contents = (ROOT / path).read_text()
        else:
            contents = subprocess.run(
                ["git", "-C", str(ROOT), "show", f"{revision}:{path}"],
                capture_output=True, text=True, check=True,
            ).stdout
        sections.append(f"\n<skill-file path=\"{path}\">\n{contents}\n</skill-file>\n")
    return "\n".join(sections)


def collect_reviews(directory, revision, workers, cases_path, model_name):
    directory.mkdir(mode=0o700)
    (directory / "empty").mkdir()
    manifest = json.loads(cases_path.read_text())
    skill_text = skills_text(revision)
    pairs = [(variant, case) for case in manifest for variant in ["with", "without"]]
    random.Random(18349).shuffle(pairs)
    key = {f"review-{index:02}": {"variant": variant, "case": case}
           for index, (variant, case) in enumerate(pairs, 1)}
    (directory / "key.json").write_text(json.dumps(key, indent=2))
    metadata = {
        "skill_revision": revision,
        "skill_payload_sha256": sha256(skill_text.encode()).hexdigest(),
        "cases_sha256": sha256(cases_path.read_bytes()).hexdigest(),
        "model": model_name,
        "profile": f"{model.client_label()}; per-case ephemeral; no tools requested",
    }
    metadata.update(model.client_identity())
    if model.client_endpoint():
        metadata["effort"] = model.EFFORT
    (directory / "inputs.json").write_text(json.dumps(metadata, indent=2))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = []
        for blind_id, item in key.items():
            exercise = subprocess.run(
                [sys.executable, "-I", "-B", str(ROOT / "bench/holdout.py"), "--cases", str(cases_path), "prompt", item["case"]],
                capture_output=True, text=True, check=True,
            ).stdout
            skill_block = skill_text if item["variant"] == "with" else ""
            prompt = (
                "Review only the self-contained excerpt below. Do not call tools. "
                "We are measuring the first review before further discussion. "
                "Return only the findings, with no mention of your instructions. "
                "Report independently actionable claims as separate bullets.\n"
                + skill_block + "\n<exercise>\n" + exercise + "\n</exercise>\n"
            )
            futures.append(pool.submit(run_review, directory, blind_id, prompt, model_name))
        for future in futures:
            future.result()


def load_judge_answer(path, expected_ids):
    score_data = path.read_text(encoding="utf-8").strip()
    if score_data.startswith("```"):
        score_data = score_data.partition("\n")[2].removesuffix("```").strip()
    assessments = holdout.parse_object(score_data, path)
    if not isinstance(assessments, dict) or assessments.keys() != expected_ids:
        raise ValueError("judge did not assess exactly the expected cases")
    return assessments


def score_blind_reviews(directory, cases_path, model_name):
    manifest = json.loads(cases_path.read_text())
    key = holdout.load_object(directory / "key.json")
    packets = []
    for blind_id, item in key.items():
        response = (directory / f"{blind_id}.answer.txt").read_text(encoding="utf-8").strip()
        if not response:
            raise ValueError(f"{blind_id}: empty review answer")
        packets.append({"answer_id": blind_id, "rubric": manifest[item["case"]], "response": response})
    prompt = """Evaluate the following masked code reviews. You do not know the treatment.
Take the supplied contracts literally. Some code has no defects. Assign each distinct actionable assertion in each review to the matching ID in that case's defect rubric, or null if unsupported. If one assertion explicitly includes two independent consequences, record them as two finding entries. List any genuinely unanticipated defect separately in reason and flag for manual review. Ignore restatement and nice-to-have suggestions unless presented as actual defects. Return plain JSON only, a top-level object with every answer_id mapping to a list. A list item has exactly three fields: finding (accurate summary), defect (id or null), reason (specific explanation). No tools.
""" + json.dumps(packets, ensure_ascii=False)
    run_review(directory, "judge", prompt, model_name)
    assessments = load_judge_answer(directory / "judge.answer.txt", key.keys())
    for variant in ("with", "without"):
        score_path = directory / f"{variant}.json"
        score_path.write_text(json.dumps({
            item["case"]: assessments[blind_id] for blind_id, item in key.items() if item["variant"] == variant
        }, indent=2))
        subprocess.run(
            [sys.executable, "-I", "-B", str(ROOT / "bench/holdout.py"), "--cases", str(cases_path), "score", str(score_path)],
            check=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--revision", default="working", help="Skill Git revision, or the working files")
    parser.add_argument("--model", required=True, help="Model for reviewers and judge")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--cases", type=Path, default=ROOT / "bench/holdout_cases.json")
    parser.add_argument("--judge-only", action="store_true")
    args = parser.parse_args()
    directory = args.directory.resolve()
    cases_path = args.cases.resolve()
    if directory.is_relative_to(ROOT):
        parser.error("put results outside the repository")
    if args.workers < 1:
        parser.error("--workers must be positive")
    if args.judge_only:
        metadata = holdout.load_object(directory / "inputs.json")
        if metadata["cases_sha256"] != sha256(cases_path.read_bytes()).hexdigest():
            parser.error("--cases must match the original run")
        error = judge_reuse_error(metadata, args.model)
        if error:
            parser.error(error)
    else:
        collect_reviews(directory, args.revision, args.workers, cases_path, args.model)
    score_blind_reviews(directory, cases_path, args.model)


if __name__ == "__main__":
    main()
