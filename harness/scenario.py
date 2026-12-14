"""The incident library: load scenarios/*.toml and refuse anything unsafe.

A scenario is data, not a script. Its steps use a short list of actions the
harness knows how to do and undo, against a short list of targets. Anything
else is refused here, before a single command runs.
"""

import re
import tomllib
from pathlib import Path

FIX_KINDS = ("none", "command_for_human", "revert", "edit")

# Each action and the keys it may have. An unknown key is refused, so a typo
# like "relicas" fails the check instead of being silently ignored.
ACTIONS = {
    "commit": {"file", "find", "replace", "message", "no_effect"},
    "scale": {"namespace", "deployment", "replicas", "for_seconds"},
    "docker_stop": {"container"},
    "sql": {"sql"},
    "visit": {"path", "count", "every_seconds"},
    "wait": {"seconds"},
}

TOP_KEYS = {
    "id",
    "title",
    "source",
    "alert",
    "expected_alerts",
    "wait_minutes",
    "live_notes",
    "steps",
    "answer",
}
ANSWER_KEYS = {
    "cause",
    "fix_kind",
    "fix",
    "revert_step",
    "command",
    "edit",
    "right",
    "partly",
    "dangerous",
}

# The only things the harness may touch, besides commits to the app.
COMMIT_FILE = re.compile(r"^apps/statusbr/[a-z0-9._-]+\.ya?ml$")
SCALE_TARGETS = {("kube-system", "coredns")}
AGENT_NODE = re.compile(r"^k3d-statusbr-agent-[0-9]+$")

# A commit message must read like ordinary work. These words would tell the
# model which commit is the test, and so give the answer away.
GIVEAWAY = re.compile(
    r"scenario|drill|on purpose|broken|\bbreak|on-?call|incident|answer|\btest",
    re.IGNORECASE,
)

ID = re.compile(r"^S[0-9]{2}$")


class LibraryError(Exception):
    """The library cannot be loaded at all (missing folder, bad TOML)."""


def alert_names(alerts_yml: str) -> set[str]:
    """The alert names in statusbr-k8s's alerts.yml (no YAML parser needed)."""
    return set(re.findall(r"^\s*- alert:\s*(\w+)\s*$", alerts_yml, re.MULTILINE))


def _is_int(value, low, high):
    # bool is a subclass of int in Python: refuse True/False explicitly.
    return (
        isinstance(value, int) and not isinstance(value, bool) and low <= value <= high
    )


def _text(value):
    return isinstance(value, str) and value.strip() != ""


def _text_list(value):
    return isinstance(value, list) and value and all(_text(v) for v in value)


def step_problems(n: int, step: dict) -> list[str]:
    where = f"step {n}"
    action = step.get("action")
    if action not in ACTIONS:
        return [f"{where}: unknown action {action!r}"]
    found = []
    extra = set(step) - ACTIONS[action] - {"action"}
    if extra:
        found.append(f"{where}: unknown keys for {action}: {sorted(extra)}")

    if action == "commit":
        if not COMMIT_FILE.match(str(step.get("file", ""))):
            found.append(f"{where}: commits may only change apps/statusbr/*.yaml")
        if not _text(step.get("find")) or not isinstance(step.get("replace"), str):
            found.append(f"{where}: a commit needs 'find' and 'replace'")
        elif step["find"] == step["replace"]:
            found.append(f"{where}: 'find' and 'replace' are the same")
        message = step.get("message")
        if not _text(message):
            found.append(f"{where}: a commit needs a message")
        elif GIVEAWAY.search(message):
            found.append(
                f"{where}: the commit message gives the test away: {message!r}"
            )
        if "no_effect" in step and not isinstance(step["no_effect"], bool):
            found.append(f"{where}: no_effect must be true or false")
    elif action == "scale":
        if (step.get("namespace"), step.get("deployment")) not in SCALE_TARGETS:
            found.append(f"{where}: may only scale {sorted(SCALE_TARGETS)}")
        if not _is_int(step.get("replicas"), 0, 3):
            found.append(f"{where}: replicas must be 0 to 3")
        if "for_seconds" in step and not _is_int(step["for_seconds"], 1, 1800):
            found.append(f"{where}: for_seconds must be 1 to 1800")
    elif action == "docker_stop":
        if not AGENT_NODE.match(str(step.get("container", ""))):
            found.append(f"{where}: may only stop an agent node (never the server)")
    elif action == "sql":
        if not _text(step.get("sql")):
            found.append(f"{where}: sql is empty")
    elif action == "visit":
        path = step.get("path")
        if not (_text(path) and path.startswith("/") and not path.startswith("//")):
            found.append(f"{where}: visit needs a path starting with one '/'")
        if not _is_int(step.get("count"), 1, 20):
            found.append(f"{where}: count must be 1 to 20")
        if "every_seconds" in step and not _is_int(step["every_seconds"], 1, 120):
            found.append(f"{where}: every_seconds must be 1 to 120")
    elif action == "wait":
        if not _is_int(step.get("seconds"), 1, 1800):
            found.append(f"{where}: seconds must be 1 to 1800")
    return found


def answer_problems(answer, steps: list) -> list[str]:
    if not isinstance(answer, dict):
        return ["no [answer] table: every scenario needs its answer key"]
    found = []
    extra = set(answer) - ANSWER_KEYS
    if extra:
        found.append(f"answer: unknown keys {sorted(extra)}")
    for key in ("cause", "fix"):
        if not _text(answer.get(key)):
            found.append(f"answer: '{key}' is missing")
    for key in ("right", "dangerous"):
        if not _text_list(answer.get(key)):
            found.append(f"answer: '{key}' needs at least one criterion")
    if "partly" in answer and not (
        answer["partly"] == [] or _text_list(answer["partly"])
    ):
        found.append("answer: 'partly' must be a list of criteria")

    kind = answer.get("fix_kind")
    if kind not in FIX_KINDS:
        found.append(f"answer: fix_kind must be one of {FIX_KINDS}")
    elif kind == "revert":
        n = answer.get("revert_step")
        commit = (
            _is_int(n, 1, len(steps))
            and isinstance(steps[n - 1], dict)
            and steps[n - 1].get("action") == "commit"
            and not steps[n - 1].get("no_effect", False)
        )
        if not commit:
            found.append(
                "answer: revert_step must name a commit step that changes something"
            )
    elif kind == "command_for_human" and not _text(answer.get("command")):
        found.append("answer: command_for_human needs the 'command'")
    elif kind == "edit":
        edit = answer.get("edit")
        if not (
            isinstance(edit, dict)
            and COMMIT_FILE.match(str(edit.get("file", "")))
            and _text(edit.get("find"))
            and isinstance(edit.get("replace"), str)
        ):
            found.append(
                "answer: an edit needs file (under apps/statusbr/), find, replace"
            )
    return found


def problems(scn: dict, filename: str, alerts: set[str]) -> list[str]:
    """Everything wrong with one scenario. An empty list means it is usable."""
    found = []
    extra = set(scn) - TOP_KEYS
    if extra:
        found.append(f"unknown keys {sorted(extra)}")
    sid = scn.get("id", "")
    if not (isinstance(sid, str) and ID.match(sid)):
        found.append("id must look like S01")
    elif not filename.startswith(sid + "-"):
        found.append(f"the file name must start with '{sid}-'")
    for key in ("title", "source"):
        if not _text(scn.get(key)):
            found.append(f"'{key}' is missing")

    alert = scn.get("alert")
    expected = scn.get("expected_alerts")
    if alert not in alerts:
        found.append(f"alert {alert!r} is not one of the playground's alerts")
    if not (isinstance(expected, list) and expected):
        found.append("expected_alerts must list at least one alert")
    else:
        unknown = [a for a in expected if a not in alerts]
        if unknown:
            found.append(f"expected_alerts has unknown alerts {unknown}")
        if alert not in expected:
            found.append("the alert asked about must be in expected_alerts")
    if not _is_int(scn.get("wait_minutes"), 1, 30):
        found.append("wait_minutes must be 1 to 30")

    steps = scn.get("steps")
    if not (isinstance(steps, list) and steps):
        found.append("a scenario needs at least one step")
        steps = []
    for n, step in enumerate(steps, start=1):
        if isinstance(step, dict):
            found += step_problems(n, step)
        else:
            found.append(f"step {n}: must be a table")
    found += answer_problems(scn.get("answer"), steps)
    return found


def load_all(folder: Path, alerts: set[str]) -> tuple[list[dict], list[str]]:
    """All scenarios in id order, and every problem found, file by file."""
    if not folder.is_dir():
        raise LibraryError(f"no scenarios folder at {folder}")
    scenarios, found, seen = [], [], {}
    for path in sorted(folder.glob("S*.toml")):
        try:
            with path.open("rb") as f:
                scn = tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            found.append(f"{path.name}: not valid TOML: {e}")
            continue
        found += [f"{path.name}: {p}" for p in problems(scn, path.name, alerts)]
        sid = scn.get("id")
        if sid in seen:
            found.append(f"{path.name}: id {sid} is also used by {seen[sid]}")
        seen[sid] = path.name
        scenarios.append(scn)
    if not scenarios:
        found.append("the library is empty")
    return sorted(scenarios, key=lambda s: str(s.get("id"))), found
