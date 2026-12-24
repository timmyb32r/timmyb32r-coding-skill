"""Contract-only checks for the Python preprocessor's resume boundaries."""

import random
import re

import model_based
from public_witness_bank import validate_witness


_SEED = 82431
_STOPS = (1, 2, 3)
_SCRIPT = """
import itertools
import sys

run_cli("freshprep", "--sample", str(sample), "--output", "gen", "--python", expected_returncode=0)
sys.path.insert(0, str(Path("gen").resolve()))
from freshprep import DynamicPreprocessor

path = str(sample / "input.jsonl")


def stream(cache=None):
    if cache is None:
        return DynamicPreprocessor(buffer=2)(path)
    return DynamicPreprocessor(buffer=2, cache_dir=cache)(path)


def compare_segments(expected, observed, label):
    for segment in expected:
        wanted = expected[segment]
        actual = observed[segment]
        if equivalent(wanted, actual):
            continue
        index = next((i for i, (left, right) in enumerate(zip(wanted, actual))
                      if not equivalent(left, right)), min(len(wanted), len(actual)))
        check(False,
              {"segment": segment, "length": len(wanted), "index": index,
               "value": wanted[index] if index < len(wanted) else None},
              {"segment": segment, "length": len(actual), "index": index,
               "value": actual[index] if index < len(actual) else None},
              label=label)
    check(True, expected, observed, label=label)


whole = list(stream())
compare_segments({"training": training_expected}, {"training": whole}, "training")
for stop in stops:
    if stop >= len(whole):
        continue
    label = f"resume-{stop}"
    Path(label).mkdir()
    first = iter(stream(label))
    try:
        prefix = list(itertools.islice(first, stop))
    finally:
        if hasattr(first, "close"):
            first.close()
        del first
    continued = list(stream(label))
    compare_segments({"prefix": whole[:stop], "continuation": whole[stop:]},
                     {"prefix": prefix, "continuation": continued}, label)
"""


def _resume_quote(requirements):
    """Find an explicit public promise of cached iterator continuation."""
    if not any(re.search(r"\bpython\b", spec, re.I) for spec in requirements):
        return None
    for spec in requirements:
        for paragraph in re.split(r"\n\s*\n", spec):
            quote = paragraph.strip()
            if len(quote) > 1000:
                continue
            if (re.search(r"\b(?:resum\w*|continu\w*|left off|last yielded)\b", quote, re.I)
                    and re.search(r"\b(?:iterator|generator|iterable|cache_dir)\b", quote, re.I)
                    and re.search(r"\bcach(?:e|ing|ed|es|e_dir)\b", quote, re.I)
                    and not re.search(r"\b(?:no|not|never|cannot)\s+(?:support\w*\s+)?resum\w*\b",
                                      quote, re.I)):
                return quote
    return None


def propose(checkpoint, requirements):
    """Return a single public witness with three required resume labels, or a skip reason."""
    if checkpoint < 2:
        return "Python iterator resume is applicable from checkpoint 2"
    quote = _resume_quote(requirements)
    if quote is None:
        return "No explicit Python iterator resume requirement"

    domain = next(domain for domain in model_based.domains() if domain.name == "affine")
    training = model_based._rows(random.Random(_SEED), 6)
    case = model_based.Case(domain, _SEED, training, [], 0)
    witness = {
        "id": "gate-resume",
        "requirement": quote,
        "description": "Reproduce six training rows, then stop after 1, 2 or 3 rows with buffer 2 "
                       "and resume independently from each cache.",
        "code": (model_based._payload(case, "contract", checkpoint) + model_based._CHECK
                 + f"\nstops = {_STOPS!r}\n" + _SCRIPT),
    }
    validate_witness(witness, requirements)
    return witness, {f"resume-{stop}" for stop in _STOPS}
