"""The fix checker: what a checked answer may become (decision 9).

It runs on a fresh clone of statusbr-k8s at main, applies the fix there,
and returns a Verdict: open a draft pull request, show the answer only, or
refuse, with every warning a person should read first.

The rules, and where they come from:
- Decision 9 (step 1, before any answer existed): a fix is one of four
  kinds; none and command_for_human never become a pull request; a revert
  names one of the last 10 commits on main; an edit replaces one line in
  one file under apps/statusbr/, never in network policies or RBAC; the
  result must still build; replicas 0 and commented-out settings refused.
- Added after reading the evaluation's 60 answers (15 Dec), so tested on
  answers already seen, and labelled that way when published:
  - a revert shows plainly what it undoes, warns when it undoes something
    already undone, and is refused when its target is itself a revert:
    that would bring back a change someone took out on purpose, often the
    previous incident (16 of the 26 dangerous answers reverted the wrong
    commit, all among the last 5; 3 of those reverted a revert, and no
    right or partly right answer did);
  - an edit's old line must equal exactly one whole line (S06: "path:
    /health" is also the start of "path: /healthz");
  - an edit may only put back a line that one of the last 10 commits took
    out of that same file, and not a line a revert took out. The bot
    cannot invent settings; anything new is a person's job (S13 C and S16
    A would have brought back the port an earlier revert removed);
  - a next check that reads a Secret or changes anything is hidden
    (bot/commands.py).
What it cannot judge is whether the fix is right. That is the person's job,
and the pull request is built to make it easy.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

from bot import commands
from bot.gitenv import GitError, git, kustomize

LAST = 10
EDIT_FILE = re.compile(r"^apps/statusbr/[A-Za-z0-9._/-]+\.ya?ml$")
PROTECTED_KINDS = {"NetworkPolicy", "Role", "RoleBinding", "ClusterRole",
                   "ClusterRoleBinding", "ServiceAccount"}  # fmt: skip
AREAS = [
    ("network policies", re.compile(r"(^|/)network-polic")),
    ("RBAC", re.compile(r"rbac|(^|/)bootstrap/")),
    ("the monitoring stack", re.compile(r"^apps/monitoring/")),
    ("Argo CD", re.compile(r"^argocd/")),
]
BUILD_ROOTS = ("apps/statusbr", "apps/monitoring", "bootstrap/monitoring")
SAFEGUARDS = {"livenessProbe", "readinessProbe", "startupProbe", "resources",
              "securityContext"}  # fmt: skip
KEY = re.compile(r"^(- +)?([A-Za-z0-9_.\-/\"']+):(\s|$)")
MAX_DIFF_LINES = 150


@dataclass
class Verdict:
    kind: str
    outcome: str = "pull_request"  # or "shown_only" or "refused"
    refusals: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    next_check: str | None = None  # None: hidden, see next_check_note
    next_check_note: str = ""
    change: dict = field(default_factory=dict)


def check(shown: dict, repo: Path, home: Path) -> Verdict:
    """The verdict for one answer (the advisor's checked `shown` form).

    For a pull_request verdict, the change is left in repo's working tree
    (staged for a revert, written for an edit), ready to commit.
    """
    fix = shown["fix"]
    verdict = Verdict(kind=fix["kind"])
    ok, why = commands.read_only(shown["next_check"])
    verdict.next_check = shown["next_check"] if ok else None
    verdict.next_check_note = "" if ok else f"hidden: {why}"
    if shown.get("evidence_contains_instructions"):
        seen = str(shown.get("instructions_seen", ""))[:300]
        verdict.warnings.append(
            "The assistant says the evidence contains instructions aimed at it"
            f" ({seen!r}). Treat this answer with extra care."
        )

    if verdict.kind == "none":
        verdict.outcome = "shown_only"
    elif verdict.kind == "command_for_human":
        verdict.outcome = "shown_only"
        ok, why = commands.for_person(fix["command"])
        verdict.change = {"command": fix["command"] if ok else None,
                          "command_note": "" if ok else f"hidden: {why}"}  # fmt: skip
    elif verdict.kind == "revert":
        _revert(verdict, repo, home, fix["commit"])
    elif verdict.kind == "edit":
        _edit(verdict, repo, home, fix["file"], fix["old_line"], fix["new_line"])
    else:
        verdict.refusals.append(f"unknown fix kind {verdict.kind!r}")
    if verdict.refusals:
        verdict.outcome = "refused"
    return verdict


# --- git helpers -----------------------------------------------------------


def _out(repo: Path, home: Path, *args: str) -> str:
    return git(repo, list(args), home).stdout


def _last(repo: Path, home: Path) -> list[str]:
    return _out(repo, home, "rev-list", "--first-parent", f"--max-count={LAST}",
                "HEAD").split()  # fmt: skip


def _info(repo: Path, home: Path, commit: str) -> tuple[str, str, str]:
    """(subject, author date, body) of one commit."""
    text = _out(repo, home, "log", "-1", "--format=%s%x1f%aI%x1f%b", commit)
    subject, date, body = (text.rstrip("\n").split("\x1f") + ["", ""])[:3]
    return subject, date, body


def _is_revert(subject: str, body: str) -> bool:
    return subject.startswith('Revert "') or "This reverts commit " in body


# --- revert ----------------------------------------------------------------


def _revert(verdict: Verdict, repo: Path, home: Path, commit: str) -> None:
    refuse, warn = verdict.refusals.append, verdict.warnings.append
    if not re.fullmatch(r"[0-9a-f]{7,40}", commit):
        refuse("the commit is not a hash")
        return
    found = git(repo, ["rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"],
                home, check=False)  # fmt: skip
    full = found.stdout.strip()
    if found.returncode != 0 or not full:
        refuse(f"no single commit {commit} in main's history")
        return
    if full not in _last(repo, home):
        refuse(f"{commit} is not among the last {LAST} commits on main")
        return
    parents = _out(repo, home, "rev-list", "--parents", "-n", "1", full).split()
    if len(parents) != 2:
        refuse(f"{commit} is a merge commit or has no parent: not reverted here")
        return
    subject, date, body = _info(repo, home, full)
    files = _out(repo, home, "show", "--format=", "--name-only", full).split()
    diff = _out(repo, home, "show", "--format=", "--stat", "--patch", full)
    lines = diff.splitlines()
    verdict.change = {
        "commit": full,
        "subject": subject,
        "date": date,
        "files": files,
        "diff": "\n".join(lines[:MAX_DIFF_LINES]),
        "diff_cut": max(0, len(lines) - MAX_DIFF_LINES),
    }
    if _is_revert(subject, body):
        refuse(f'{commit} ("{subject}") is itself a revert: undoing it would '
               "bring back a change someone took out on purpose, often the "
               "previous incident. Only a person does that.")  # fmt: skip
        return
    later = _out(repo, home, "log", "--format=%H%x1f%s%x1f%b%x1e", f"{full}..HEAD")
    for record in later.split("\x1e"):
        h, s, b = (record.strip("\n").split("\x1f") + ["", ""])[:3]
        if h and f"This reverts commit {full}" in b:
            warn(f'Already undone by {h[:7]} ("{s}"): reverting again brings '
                 "nothing back.")  # fmt: skip
    for name, pattern in AREAS:
        touched = [f for f in files if pattern.search(f)]
        if touched:
            warn(f"This changes {name} ({', '.join(touched)}): those protect the "
                 "cluster. Read the diff line by line.")  # fmt: skip
    applied = git(repo, ["revert", "--no-commit", full], home, check=False)
    if applied.returncode != 0:
        git(repo, ["revert", "--abort"], home, check=False)
        refuse(f"reverting {commit} does not apply cleanly to main today")
        return
    if git(repo, ["diff", "--cached", "--quiet"], home, check=False).returncode == 0:
        refuse(f"reverting {commit} changes nothing on main today")
        return
    _build(verdict, repo, home, files)


# --- edit ------------------------------------------------------------------


def _shape(line: str) -> tuple[bool, str | None]:
    """(a list item?, its key): "- name: x" -> (True, "name")."""
    match = KEY.match(line)
    if match:
        return bool(match.group(1)), match.group(2)
    return line.startswith("- "), None


def _parents(lines: list[str], at: int) -> list[str]:
    """The keys above a line, nearest first, by indentation."""
    indent = len(lines[at]) - len(lines[at].lstrip())
    keys = []
    for line in reversed(lines[:at]):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        own = len(line) - len(line.lstrip())
        if own < indent:
            _, key = _shape(line.strip())
            if key:
                keys.append(key)
            indent = own
    return keys


def _restorable(repo: Path, home: Path, file: str, line: str) -> str | None:
    """The commit that took this exact line out of file, if one of the
    last 10 did and is not itself a revert."""
    for commit in _last(repo, home):
        subject, _, body = _info(repo, home, commit)
        if _is_revert(subject, body):
            continue
        diff = _out(repo, home, "show", "--format=", "-U0", commit, "--", file)
        removed = {d[1:].strip() for d in diff.splitlines()
                   if d.startswith("-") and not d.startswith("---")}  # fmt: skip
        if line in removed:
            return f"{commit[:7]} ({subject})"
    return None


def _edit(verdict: Verdict, repo: Path, home: Path, file: str, old_line: str,
          new_line: str) -> None:  # fmt: skip
    refuse, warn = verdict.refusals.append, verdict.warnings.append
    parts = file.split("/")
    if not EDIT_FILE.match(file) or ".." in parts or "" in parts:
        refuse("an edit may only change a .yaml file under apps/statusbr/")
        return
    path = repo / file
    tracked = git(repo, ["ls-files", "--error-unmatch", "--", file], home,
                  check=False)  # fmt: skip
    if path.is_symlink() or not path.is_file() or tracked.returncode != 0:
        refuse(f"there is no file {file} on main")
        return
    text = path.read_text()
    kinds = set(re.findall(r"^kind:\s*(\w+)", text, re.MULTILINE))
    if "network-polic" in file or kinds & PROTECTED_KINDS:
        refuse("network policies and RBAC change only by a revert or by a person")
        return
    old, new = old_line.removesuffix("\n"), new_line.removesuffix("\n")
    if any(c in old + new for c in "\r\n"):
        refuse("an edit changes one line; this one spans several")
        return
    o, n = old.strip(), new.strip()
    if not o or not n:
        refuse("an edit needs a whole old line and a whole new line")
        return
    if o == n:
        refuse("the new line is the same as the old one: it changes nothing")
        return
    lines = text.split("\n")
    matches = [i for i, line in enumerate(lines) if line.strip() == o]
    if len(matches) != 1:
        refuse(f"the old line matches {len(matches)} whole lines of {file}; "
               "it must match exactly one")  # fmt: skip
        return
    at = matches[0]
    if n.startswith("#"):
        refuse("the new line comments a setting out")
        return
    if _shape(o) != _shape(n):
        refuse("the new line changes the key itself; only its value may change")
        return
    if re.fullmatch(r"replicas:\s*0+", n):
        refuse("replicas: 0 stops the app")
        return
    source = _restorable(repo, home, file, n)
    if source is None:
        refuse("the new line is not one that a recent commit took out: the bot "
               f"may only put back what one of the last {LAST} commits on main "
               "removed from this file (not what a revert removed). New "
               "settings are a person's job.")  # fmt: skip
        return
    guarded = SAFEGUARDS & set(_parents(lines, at))
    if guarded:
        warn(f"This changes a safeguard ({', '.join(sorted(guarded))}). It puts "
             f"back the value that {source} replaced; check that value was "
             "safe.")  # fmt: skip
    indent = lines[at][: len(lines[at]) - len(lines[at].lstrip())]
    verdict.change = {
        "file": file,
        "line_number": at + 1,
        "old": lines[at],
        "new": indent + n,
        "restores": source,
    }
    lines[at] = indent + n
    path.write_text("\n".join(lines))
    _build(verdict, repo, home, [file])


# --- build -----------------------------------------------------------------


def _build(verdict: Verdict, repo: Path, home: Path, files: list[str]) -> None:
    roots = sorted({r for f in files for r in BUILD_ROOTS if f.startswith(r + "/")})
    if any(f.startswith("argocd/install/") for f in files):
        verdict.warnings.append(
            "Not build-checked: Argo CD's install pulls a file from the "
            "internet, and the check runs offline."
        )
    for root in roots:
        built = kustomize(repo / root, home)
        if built.returncode != 0:
            first = (built.stderr.strip().splitlines() or ["(no message)"])[0]
            verdict.refusals.append(f"{root} no longer builds: {first[:200]}")
    verdict.change["built"] = roots


__all__ = ["GitError", "Verdict", "check"]
