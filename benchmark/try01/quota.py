"""Read the weekly allowance without starting a model turn."""

import json
import subprocess


def weekly_usage():
    with subprocess.Popen(
        ["codex", "app-server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ) as server:
        try:
            for request_id, method, params in [
                (
                    1,
                    "initialize",
                    {"clientInfo": {"name": "quota_check", "version": "1"}},
                ),
                (None, "initialized", {}),
                (2, "account/rateLimits/read", {}),
            ]:
                message = {"method": method, "params": params}
                if request_id:
                    message["id"] = request_id
                print(json.dumps(message), file=server.stdin, flush=True)
                if request_id:
                    for line in server.stdout:
                        response = json.loads(line)
                        if response.get("id") != request_id:
                            continue
                        if request_id == 2:
                            limits = response["result"]["rateLimits"]
                            for key in ("primary", "secondary"):
                                window = limits.get(key)
                                if window and window["windowDurationMins"] == 10080:
                                    return window["usedPercent"]
                        break
        finally:
            server.terminate()
    raise RuntimeError("Weekly usage unavailable; check your plan manually")


if __name__ == "__main__":
    print(f"Weekly used: {weekly_usage()}%")
