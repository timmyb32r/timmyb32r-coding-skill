"""Entry point for python3 -IB run.py ... with no user site or cwd imports."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import experiment

    experiment.main()
