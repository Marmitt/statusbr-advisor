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

# Restrict updates, Restrict deletions, Block force pushes.
MAIN_RULES = {"update", "deletion", "non_fast_forward"}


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
        rules = call(
            "GET", f"/repos/{OWNER}/{REPO}/rules/branches/main", token.value,
            urlopen=urlopen,
        )  # fmt: skip
        types = sorted({rule["type"] for rule in rules})
        note(MAIN_RULES <= set(types), f"rules on main: {', '.join(types) or 'none'}")
    finally:
        revoke(token, urlopen=urlopen)

    try:
        call("GET", "/installation/repositories", token.value, urlopen=urlopen)
        note(False, "after revoking, the token still works")
    except GitHubError as e:
        note("HTTP 401" in str(e), f"after revoking, the token is refused: {e}")
    return results
