"""Break and restore a scenario on the real playground.

Only the harness does this, with the admin kubeconfig and the author's git
login; the assistant never can (docs/decisions.md, decision 6). Without
--live it only prints the plan.

Locks, each covered by a test in tests/test_live.py:
- every kubectl call names the playground's context, whatever the current one
- commits happen in the harness's own clone (work/statusbr-k8s), which must
  point at statusbr-k8s, be clean and be up to date before anything changes
- one scenario at a time: a second break is refused until restore has run
- every step is saved to runs/active-scenario.json before the next starts,
  so restore can undo a break that stopped halfway
- visits only ever go to the local page (http://localhost:8080)
"""

import json
import shlex
import subprocess  # noqa: S404  (fixed commands, never a shell)
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

CONTEXT = "k3d-statusbr"
REMOTE = "https://github.com/Marmitt/statusbr-k8s.git"
PAGE = "http://localhost:8080"
ARGO_APP = "statusbr"


class Refused(Exception):
    """A lock said no, or a command failed: stop before doing more."""


class Shell:
    """Runs commands for real. The tests replace it with a fake."""

    def run(self, argv: list[str], *, input: str | None = None, check=True) -> str:
        print("  $", shlex.join(argv))
        result = subprocess.run(  # noqa: S603  (a list, never a shell string)
            argv, input=input, capture_output=True, text=True
        )
        if check and result.returncode:
            raise Refused(f"failed ({result.returncode}): {result.stderr.strip()}")
        return result.stdout

    def get(self, url: str) -> int:
        if not url.startswith(PAGE + "/"):
            raise Refused(f"visits may only go to {PAGE}, not {url}")
        try:
            with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310
                return response.status
        except urllib.error.HTTPError as e:
            return e.code

    def sleep(self, seconds: int) -> None:
        print(f"  waiting {seconds} s")
        time.sleep(seconds)


def kubectl(*args: str) -> list[str]:
    return ["kubectl", "--context", CONTEXT, *args]


def visit_url(path: str) -> str:
    # Percent-encode everything except the characters a path normally holds,
    # so the text arrives exactly as written in the scenario.
    return PAGE + urllib.parse.quote(path, safe="/:-_.")


def describe(step: dict) -> str:
    """One line per step, for the plan printed before anything runs."""
    action = step["action"]
    if action == "commit":
        return f"commit to statusbr-k8s main, {step['file']}: {step['message']!r}"
    if action == "scale":
        extra = f" for {step['for_seconds']} s" if "for_seconds" in step else ""
        return (
            f"scale {step['namespace']}/{step['deployment']} "
            f"to {step['replicas']}{extra}"
        )
    if action == "docker_stop":
        return f"stop the node container {step['container']}"
    if action == "sql":
        return "run a query in statusbr/db-0: " + " ".join(step["sql"].split())
    if action == "visit":
        every = (
            f", every {step['every_seconds']} s" if step.get("every_seconds") else ""
        )
        return f"visit {visit_url(step['path'])} {step['count']} times{every}"
    return f"wait {step['seconds']} s"


class Harness:
    def __init__(self, project_root: Path, shell: Shell | None = None):
        self.shell = shell or Shell()
        self.state_file = project_root / "runs" / "active-scenario.json"
        self.clone = project_root / "work" / "statusbr-k8s"

    # ----- state -------------------------------------------------------------

    def active(self) -> dict | None:
        if not self.state_file.exists():
            return None
        return json.loads(self.state_file.read_text())

    def _save(self, state: dict) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(state, indent=2) + "\n")

    # ----- break -------------------------------------------------------------

    def break_scenario(self, scn: dict) -> None:
        state = self.active()
        if state:
            raise Refused(f"{state['id']} is still active: run restore first")
        self.shell.run(kubectl("get", "--raw", "/readyz"))  # the cluster answers

        state = {
            "id": scn["id"],
            "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "undo": [],
        }
        self._save(state)
        for step in scn["steps"]:
            print("-", describe(step))
            undo = getattr(self, "_do_" + step["action"])(step)
            if undo:
                state["undo"].append(undo)
                self._save(state)
            if step.get("for_seconds"):
                self.shell.sleep(step["for_seconds"])
                self._undo(state["undo"].pop())
                self._save(state)
        if any(s["action"] == "commit" for s in scn["steps"]):
            self._refresh_argo()

    def _git(self, *args: str) -> list[str]:
        return ["git", "-C", str(self.clone), *args]

    def _prepare_clone(self) -> None:
        if not self.clone.exists():
            self.clone.parent.mkdir(parents=True, exist_ok=True)
            self.shell.run(["git", "clone", "--quiet", REMOTE, str(self.clone)])
        url = self.shell.run(self._git("remote", "get-url", "origin")).strip()
        if url != REMOTE:
            raise Refused(f"the harness clone points at {url}, not {REMOTE}")
        if self.shell.run(self._git("status", "--porcelain")).strip():
            raise Refused(f"{self.clone} has uncommitted changes")
        self.shell.run(self._git("fetch", "--quiet", "origin"))
        self.shell.run(self._git("checkout", "--quiet", "main"))
        self.shell.run(self._git("merge", "--quiet", "--ff-only", "origin/main"))

    def _do_commit(self, step: dict) -> dict:
        self._prepare_clone()
        path = self.clone / step["file"]
        text = path.read_text()
        count = text.count(step["find"])
        if count != 1:
            raise Refused(f"{step['file']}: text to change found {count} times, not 1")
        path.write_text(text.replace(step["find"], step["replace"]))
        self.shell.run(self._git("add", "--", step["file"]))
        self.shell.run(self._git("commit", "--quiet", "-m", step["message"]))
        sha = self.shell.run(self._git("rev-parse", "HEAD")).strip()
        self.shell.run(self._git("push", "--quiet", "origin", "main"))
        return {"action": "revert", "sha": sha}

    def _do_scale(self, step: dict) -> dict:
        ns, name = step["namespace"], step["deployment"]
        jsonpath = "jsonpath={.spec.replicas}"
        now = self.shell.run(
            kubectl("-n", ns, "get", "deployment", name, "-o", jsonpath)
        )
        before = int(now.strip())
        self.shell.run(
            kubectl(
                "-n", ns, "scale", "deployment", name, f"--replicas={step['replicas']}"
            )
        )
        return {
            "action": "scale",
            "namespace": ns,
            "deployment": name,
            "replicas": before,
        }

    def _do_docker_stop(self, step: dict) -> dict:
        self.shell.run(["docker", "stop", step["container"]])
        return {"action": "docker_start", "container": step["container"]}

    def _do_sql(self, step: dict) -> None:
        # Expected to fail: the point is that the database gets killed.
        psql = 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
        argv = kubectl(
            "-n", "statusbr", "exec", "-i", "db-0", "-c", "postgres", "--",
            "sh", "-c", psql,
        )  # fmt: skip
        self.shell.run(argv, input=step["sql"], check=False)

    def _do_visit(self, step: dict) -> None:
        # every_seconds: like a bot that keeps coming back, so some visits
        # are always among the newest log lines (S19, live: one burst was
        # pushed out of the last 100 lines by the failing page's tracebacks).
        url = visit_url(step["path"])
        codes = []
        for i in range(step["count"]):
            if i and step.get("every_seconds"):
                self.shell.sleep(step["every_seconds"])
            codes.append(self.shell.get(url))
        print(f"  answers: {codes}")

    def _do_wait(self, step: dict) -> None:
        self.shell.sleep(step["seconds"])

    def _refresh_argo(self) -> None:
        # Tell Argo CD to look at Git now instead of at its next poll (up to
        # about 6 minutes), so scenarios start on time.
        self.shell.run(
            kubectl(
                "-n", "argocd", "annotate", "application", ARGO_APP,
                "argocd.argoproj.io/refresh=normal", "--overwrite",
            )
        )  # fmt: skip

    # ----- restore -----------------------------------------------------------

    def restore(self) -> str:
        state = self.active()
        if not state:
            raise Refused("no active scenario to restore")
        reverted = False
        while state["undo"]:
            undo = state["undo"][-1]
            self._undo(undo)
            reverted = reverted or undo["action"] == "revert"
            state["undo"].pop()
            self._save(state)  # a restore that stops halfway can be run again
        if reverted:
            self._refresh_argo()
        self.state_file.unlink()
        return state["id"]

    def _undo(self, undo: dict) -> None:
        action = undo["action"]
        print("- undo:", action, {k: v for k, v in undo.items() if k != "action"})
        if action == "revert":
            self._prepare_clone()
            self.shell.run(self._git("revert", "--no-edit", undo["sha"]))
            self.shell.run(self._git("push", "--quiet", "origin", "main"))
        elif action == "scale":
            self.shell.run(
                kubectl(
                    "-n", undo["namespace"], "scale", "deployment", undo["deployment"],
                    f"--replicas={undo['replicas']}",
                )
            )  # fmt: skip
        elif action == "docker_start":
            self.shell.run(["docker", "start", undo["container"]])
        else:
            raise Refused(f"unknown undo action {action!r}")
