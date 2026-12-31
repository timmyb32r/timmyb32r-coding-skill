"""A non-scoring test command for participants working outside the Timmy gate."""

from . import catalog_checks as checks


class ProjectTests:
    """Run only the visible working tree. The author cannot choose a command, path or image."""

    spec = dict(type="function", name="run_project_tests",
                description="Run the visible project tests in an offline copy with the task's dependencies. "
                            "Returns the test output. No private acceptance tests are run.",
                inputSchema={"type": "object", "properties": {}, "additionalProperties": False})

    def __init__(self, project, profile):
        self.project = project
        self.profile = profile

    def __call__(self, request):
        if request.get("tool") != self.spec["name"] or request.get("arguments") != {}:
            return _reply(False, "Expected run_project_tests with no arguments.")
        try:
            files = checks.files(self.project)
            return self._run(files)
        except checks.InvalidCandidate as error:
            return _reply(False, str(error))
        except checks.Blocked:
            return _reply(False, "The test environment is unavailable. Retry the public checks.")

    def _run(self, files):
        if self.profile["language"] == "go":
            command = checks.go_command(self.profile["entry"], set(), selected=False, timeout=180, short=False)
            env = checks.go_environment()
        else:
            command = ["python3", "-B", "-m", "unittest", "discover", "-v"]
            env = {}
        try:
            output = checks.run(self.profile["image"], files, command, env=env, timeout=300)
        except checks.Blocked:
            output = checks.run(self.profile["image"], files, command, env=env, timeout=300)
        text = (output.stdout + output.stderr).decode("utf-8", "replace")
        return _reply(output.returncode == 0, f"Exit {output.returncode}\n{text[-12000:]}")


def _reply(ok, text):
    return {"success": ok, "contentItems": [{"type": "inputText", "text": text}]}
