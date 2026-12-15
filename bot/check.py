"""python3 -m bot check: what the bot can reach, seen from the bot's side.

It logs in as the App and confirms the setup a person did by hand:
the App's permissions, the one repository it is installed on, the rules
on main. Then it revokes its token and shows that the token stopped
working. It reads only; it changes nothing in the repository.
"""

from bot.github import (
    _OPENER,
    ALLOWED,
    OWNER,
    REPO,
    GitHubError,
    Urlopen,
    call,
    installation_token,
    make_jwt,
    revoke,
)

# The rulesets the user made by hand (notes/security.md, step 5):
# name -> (target, include, exclude, rules). "update" is Restrict updates,
# "non_fast_forward" is Block force pushes.
KEEP_OUT = {"creation", "update", "deletion", "non_fast_forward"}
RULESETS = {
    "main-admin-only": (
        "branch",
        ["~DEFAULT_BRANCH"],
        [],
        {"update", "deletion", "non_fast_forward"},
    ),
    "bot-only-oncall-branches": (
        "branch",
        ["~ALL"],
        ["refs/heads/oncall/**"],
        KEEP_OUT,
    ),
    "no-bot-tags": ("tag", ["~ALL"], [], KEEP_OUT),
}
# Branch names asked about (they need not exist): what GitHub would enforce.
PROBES = {
    "main": {"update", "deletion", "non_fast_forward"},
    "not-oncall": KEEP_OUT,
    "oncall": KEEP_OUT,  # the folder name alone is not the bot's
    "oncall/probe": set(),  # the bot's own space: no rule
}


def _fmt(permissions: dict) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(permissions.items()))


def check(app_id: int, pem: bytes, urlopen: Urlopen = _OPENER.open) -> list:
    results: list[tuple[bool, str]] = []

    def note(ok: bool, text: str) -> None:
        results.append((ok, text))

    login = make_jwt(app_id, pem)
    app = call("GET", "/app", login, urlopen=urlopen)
    note(
        app["id"] == app_id,
        f"logged in as the App {app['slug']} (id {app['id']}), "
        f"owner {app['owner']['login']}",
    )
    note(app["permissions"] == ALLOWED, f"App permissions: {_fmt(app['permissions'])}")
    note(not app.get("events"), f"webhook events: {app.get('events') or 'none'}")

    installed = call(
        "GET", f"/repos/{OWNER}/{REPO}/installation", login, urlopen=urlopen
    )
    note(
        installed["repository_selection"] == "selected",
        f"installed on: {installed['repository_selection']} repositories",
    )

    token = installation_token(app_id, pem, urlopen=urlopen)
    try:
        note(True, f"token: {_fmt(token.permissions)}; expires {token.expires_at}")
        reached = call(
            "GET", "/installation/repositories", token.value, urlopen=urlopen
        )
        names = [r["full_name"] for r in reached["repositories"]]
        note(names == [f"{OWNER}/{REPO}"], f"repositories it reaches: {names}")
        _rulesets(token.value, note, urlopen)
        _probes(token.value, note, urlopen)
    finally:
        revoke(token, urlopen=urlopen)

    try:
        call("GET", "/installation/repositories", token.value, urlopen=urlopen)
        note(False, "after revoking, the token still works")
    except GitHubError as e:
        note("HTTP 401" in str(e), f"after revoking, the token is refused: {e}")
    return results


def _rulesets(token: str, note, urlopen: Urlopen) -> None:
    base = f"/repos/{OWNER}/{REPO}/rulesets"
    found = {}
    for listed in call("GET", base, token, urlopen=urlopen):
        found[listed["name"]] = call(
            "GET", f"{base}/{int(listed['id'])}", token, urlopen=urlopen
        )
    for name, (target, include, exclude, rules) in RULESETS.items():
        got = found.get(name)
        if got is None:
            note(False, f"ruleset {name}: missing")
            continue
        names = got.get("conditions", {}).get("ref_name", {})
        types = {rule["type"] for rule in got.get("rules", [])}
        problems = [
            f"{field} is {have!r}"
            for field, have, want in [
                ("enforcement", got["enforcement"], "active"),
                ("target", got["target"], target),
                ("include", names.get("include"), include),
                ("exclude", names.get("exclude"), exclude),
                # GitHub's own answer about the bot: is it on a bypass list?
                ("bypass", got.get("current_user_can_bypass"), "never"),
            ]
            if have != want
        ]
        if not rules <= types:
            problems.append(f"missing rules {sorted(rules - types)}")
        note(not problems, f"ruleset {name}: " + ("; ".join(problems) or "as set up"))
    for name in sorted(set(found) - set(RULESETS)):
        # An extra ruleset only adds limits; shown so a person can look.
        note(True, f"ruleset {name}: not expected, listed for a look")


def _probes(token: str, note, urlopen: Urlopen) -> None:
    for branch, want in PROBES.items():
        rules = call(
            "GET", f"/repos/{OWNER}/{REPO}/rules/branches/{branch}", token,
            urlopen=urlopen,
        )  # fmt: skip
        types = {rule["type"] for rule in rules}
        ok = want <= types if want else not types
        shown = ", ".join(sorted(types)) or "none"
        note(ok, f"GitHub would enforce on branch {branch!r}: {shown}")
