"""Keep independent model sessions busy under a shared quota guard."""

import secrets
import subprocess
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import experiment
import quota


def guarded(items, worker, jobs):
    """Callers validate the ceiling with experiment.quota_ceiling before dispatch."""
    pending = [(item, 0) for item in items]
    secrets.SystemRandom().shuffle(pending)
    ceiling, error = experiment.quota_ceiling()
    if error:
        raise RuntimeError(error)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        running = {}
        attempts = 0
        while pending or running:
            while pending and len(running) < jobs:
                if attempts % jobs == 0 and ceiling is not None:
                    used = quota.weekly_usage()
                    print("Weekly used", used, flush=True)
                    if used >= ceiling:
                        raise RuntimeError("Quota guard reached")
                item, retry = pending.pop()
                running[pool.submit(worker, *item)] = item, retry
                attempts += 1
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                item, retry = running.pop(future)
                try:
                    future.result()
                    print(item[0].name, item[-1], "complete", flush=True)
                except (subprocess.TimeoutExpired, RuntimeError) as error:
                    if (
                        isinstance(error, RuntimeError)
                        and str(error) != "Unexpected tool use, discard sample"
                    ):
                        raise
                    if retry >= 2:
                        raise
                    print(
                        item[0].name,
                        item[-1],
                        "retry",
                        type(error).__name__,
                        flush=True,
                    )
                    pending.insert(0, (item, retry + 1))
