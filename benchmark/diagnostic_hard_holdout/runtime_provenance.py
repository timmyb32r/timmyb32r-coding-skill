"""Shared registration for the lightweight model and native pilot runners."""
import json
from pathlib import Path


def source_hashes(base, holdout, fixtures, *additional):
    modules = (fixtures, base, base.run, base.d, base.d.model, holdout,
               holdout.integrity, *additional)
    paths = {Path(module.__file__).resolve() for module in modules}
    paths.add(Path(__file__).resolve())
    return {path.name: base.run.digest(path.read_text()) for path in sorted(paths)}


def register(diagnostic, output, manifest):
    # The receipt reader uses JSON lists, even for nested tuple input.
    return diagnostic.record(output/'manifest.json', json.loads(json.dumps(manifest)))
