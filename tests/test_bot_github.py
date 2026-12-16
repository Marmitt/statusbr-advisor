"""The bot's GitHub client, offline: a stand-in GitHub and a throwaway key.

The real GitHub is tried by `python3 -m bot check` and by the step 5 proofs.
"""

import base64
import http.server
import io
import json
import ssl
import stat
import subprocess
import threading
import urllib.error
import urllib.request

import pytest

from bot import check, github
from tests.test_bot_key import genrsa

APP_ID = 1234567
TOKEN = "ghs_" + "T" * 36  # the shape of an installation token, not a real one
INSTALLATION = f"/repos/{github.OWNER}/{github.REPO}/installation"
BASE = f"/repos/{github.OWNER}/{github.REPO}"


def ruleset(id_, name, target, include, exclude, rules, bypass="never"):
    return {
        "id": id_, "name": name, "target": target, "enforcement": "active",
        "conditions": {"ref_name": {"include": include, "exclude": exclude}},
        "rules": [{"type": rule} for rule in rules],
        "current_user_can_bypass": bypass,
    }  # fmt: skip


KEEP_OUT = ["creation", "update", "deletion", "non_fast_forward"]
RULESETS = [
    ruleset(1, "main-admin-only", "branch", ["~DEFAULT_BRANCH"], [],
            ["update", "deletion", "non_fast_forward"]),
    ruleset(2, "bot-only-oncall-branches", "branch", ["~ALL"],
            ["refs/heads/oncall/**"], KEEP_OUT),
    ruleset(3, "no-bot-tags", "tag", ["~ALL"], [], KEEP_OUT),
]  # fmt: skip


def rulesets(changed=None, drop=None):
    """The rulesets' answers, one of them changed or dropped."""
    sets = [r for r in RULESETS if r["name"] != drop]
    sets = [{**r, **(changed or {}).get(r["name"], {})} for r in sets]
    answers = {
        ("GET", f"{BASE}/rulesets"): [{"id": r["id"], "name": r["name"]} for r in sets]
    }
    answers.update({("GET", f"{BASE}/rulesets/{r['id']}"): r for r in sets})
    return answers  # fmt: skip


@pytest.fixture(scope="module")
def pem():
    return genrsa()


class Refused(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message


class FakeGitHub:
    """Answers like api.github.com from a table; records every request."""

    def __init__(self, changes=None):
        self.revoked = set()
        self.requests = []
        repo = {"name": github.REPO, "full_name": f"{github.OWNER}/{github.REPO}"}
        self.answers = {
            ("GET", "/app"): {
                "id": APP_ID,
                "slug": "statusbr-advisor-bot",
                "owner": {"login": github.OWNER},
                "permissions": dict(github.ALLOWED),
                "events": [],
            },
            ("GET", INSTALLATION): {
                "id": 99,
                "repository_selection": "selected",
                "permissions": dict(github.ALLOWED),
            },
            ("POST", "/app/installations/99/access_tokens"): {
                "token": TOKEN,
                "expires_at": "2026-12-15T18:00:00Z",
                "permissions": dict(github.ALLOWED),
                "repository_selection": "selected",
                "repositories": [repo],
            },
            ("GET", "/installation/repositories"): {"repositories": [repo]},
            **rulesets(),
            **{
                ("GET", f"{BASE}/rules/branches/{branch}"): [
                    {"type": rule} for rule in KEEP_OUT
                ]
                for branch in ["main", "not-oncall", "oncall"]
            },
            ("GET", f"{BASE}/rules/branches/oncall/probe"): [],
            ("DELETE", "/installation/token"): None,
        }
        self.answers.update(changes or {})

    def __call__(self, request, timeout=None):
        method = request.get_method()
        path = request.full_url.removeprefix(github.API)
        bearer = request.get_header("Authorization").removeprefix("Bearer ")
        body = json.loads(request.data) if request.data else None
        self.requests.append((method, path, bearer, body))
        answer = self.answers[(method, path)]
        if callable(answer):  # an answer that depends on the request's body
            answer = answer(body)
        if bearer in self.revoked and not self.answers.get("keep_working"):
            answer = Refused(401, "Bad credentials")
        if (method, path) == ("DELETE", "/installation/token"):
            self.revoked.add(bearer)
        if isinstance(answer, Refused):
            body = json.dumps({"message": answer.message}).encode()
            raise urllib.error.HTTPError(
                request.full_url, answer.code, "error", {}, io.BytesIO(body)
            )
        return io.BytesIO(b"" if answer is None else json.dumps(answer).encode())


def b64url_decode(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# --- the signed login ------------------------------------------------------


def test_the_login_is_a_valid_rs256_jwt_that_github_accepts_in_time(tmp_path, pem):
    jwt = github.make_jwt(APP_ID, pem, now=1_000_000)
    head, body, signature = jwt.split(".")

    assert json.loads(b64url_decode(head)) == {"alg": "RS256", "typ": "JWT"}
    claims = json.loads(b64url_decode(body))
    assert claims == {"iat": 1_000_000 - 60, "exp": 1_000_000 + 540, "iss": "1234567"}
    assert claims["exp"] - 1_000_000 <= 600  # GitHub refuses over 10 minutes

    public = subprocess.run(  # noqa: S603
        [github.OPENSSL, "rsa", "-pubout"], input=pem, capture_output=True, check=True
    ).stdout
    (tmp_path / "pub.pem").write_bytes(public)
    (tmp_path / "sig").write_bytes(b64url_decode(signature))
    (tmp_path / "data").write_bytes(f"{head}.{body}".encode())
    verify = [github.OPENSSL, "dgst", "-sha256", "-verify", str(tmp_path / "pub.pem")]
    verify += ["-signature", str(tmp_path / "sig"), str(tmp_path / "data")]
    done = subprocess.run(verify, capture_output=True, text=True)  # noqa: S603
    assert done.stdout.strip() == "Verified OK"


def test_signing_never_puts_the_key_on_a_command_line_or_stdin(monkeypatch, pem):
    seen = []
    real = subprocess.run

    def spy(argv, **kwargs):
        seen.append((argv, kwargs.get("input")))
        return real(argv, **kwargs)  # noqa: S603

    monkeypatch.setattr(github.subprocess, "run", spy)
    github.make_jwt(APP_ID, pem)

    ((argv, stdin),) = seen
    key_line = pem.decode().splitlines()[1]
    assert not [word for word in argv if key_line in word or "PRIVATE" in word]
    assert argv[-1].startswith("/dev/fd/")  # the key's own pipe
    assert b"PRIVATE" not in stdin and key_line.encode() not in stdin


# --- requests --------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["//evil.example/x", "/repos/../app", "app", "/a?b=c", "/a b", "/a@b"]
)
def test_only_plain_api_paths_are_requested(path):
    fake = FakeGitHub()
    with pytest.raises(github.GitHubError, match="not a plain API path"):
        github.call("GET", path, TOKEN, urlopen=fake)
    assert fake.requests == []


def test_an_error_names_the_status_and_githubs_message_never_the_token():
    fake = FakeGitHub({("GET", "/app"): Refused(401, "Bad credentials")})
    with pytest.raises(github.GitHubError) as caught:
        github.call("GET", "/app", TOKEN, urlopen=fake)
    assert "HTTP 401: Bad credentials" in str(caught.value)
    assert TOKEN not in str(caught.value) and TOKEN[4:20] not in str(caught.value)


class _Redirecting(http.server.BaseHTTPRequestHandler):
    landed = []

    def do_GET(self):
        if self.path == "/start":
            self.send_response(302)
            self.send_header("Location", "/landing")
            self.end_headers()
        else:
            _Redirecting.landed.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


@pytest.fixture
def redirecting_server():
    server = http.server.HTTPServer(("127.0.0.1", 0), _Redirecting)  # localhost only
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _Redirecting.landed.clear()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_a_redirect_is_refused_so_the_token_never_follows_it(redirecting_server):
    def ask(opener):
        request = urllib.request.Request(  # noqa: S310  (a local test server)
            redirecting_server + "/start", headers={"Authorization": "Bearer x"}
        )
        with opener.open(request, timeout=5) as response:
            return response.read()

    # Control: Python's usual opener follows and carries the header along.
    ask(urllib.request.build_opener())
    assert _Redirecting.landed == ["Bearer x"]

    _Redirecting.landed.clear()
    with pytest.raises(urllib.error.HTTPError) as caught:
        ask(github._OPENER)
    assert caught.value.code == 302
    assert _Redirecting.landed == []


def test_githubs_certificate_and_name_are_always_checked():
    context = github._CONTEXT
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    assert context.cert_store_stats()["x509_ca"] > 100  # macOS's list was loaded
    handlers = [h for h in github._OPENER.handlers if hasattr(h, "_context")]
    assert [h._context for h in handlers] == [context]


# --- tokens ----------------------------------------------------------------


def test_a_token_is_asked_for_one_repository_and_two_permissions(pem):
    fake = FakeGitHub()
    token = github.installation_token(APP_ID, pem, urlopen=fake)

    method, path, bearer, body = fake.requests[1]
    assert (method, path) == ("POST", "/app/installations/99/access_tokens")
    assert body == {
        "repositories": [github.REPO],
        "permissions": {"contents": "write", "pull_requests": "write"},
    }
    assert bearer.count(".") == 2  # asked with the signed login, not a token
    assert token.value == TOKEN
    assert TOKEN not in repr(token)


@pytest.mark.parametrize(
    "change",
    [
        {"permissions": {**github.ALLOWED, "administration": "write"}},
        {"permissions": {**github.ALLOWED, "workflows": "write"}},
        {"repositories": [{"name": github.REPO}, {"name": "statusbr-advisor"}]},
        {"repository_selection": "all"},
    ],
    ids=["administration", "workflows", "two repositories", "all repositories"],
)
def test_a_token_broader_than_asked_is_refused_and_revoked(pem, change):
    fake = FakeGitHub()
    fake.answers[("POST", "/app/installations/99/access_tokens")].update(change)

    with pytest.raises(github.GitHubError, match="broader than asked"):
        github.installation_token(APP_ID, pem, urlopen=fake)

    assert ("DELETE", "/installation/token", TOKEN, None) in fake.requests


# --- settings ---------------------------------------------------------------


def test_the_app_id_is_a_number_saved_privately(tmp_path):
    path = tmp_path / "config" / "bot.json"
    for bad in ["", "abc", "12 3", "0", "-5", "1e9", "123\n456"]:
        with pytest.raises(github.GitHubError):
            github.save_app_id(bad, path)
    with pytest.raises(github.GitHubError, match="no App ID yet"):
        github.load_app_id(path)

    github.save_app_id("7654321", path)
    assert github.load_app_id(path) == 7654321
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


# --- the check ---------------------------------------------------------------


def test_check_passes_when_everything_is_as_set_up(pem):
    fake = FakeGitHub()
    results = check.check(APP_ID, pem, urlopen=fake)
    assert all(ok for ok, _ in results), results
    assert ("DELETE", "/installation/token", TOKEN, None) in fake.requests
    assert not [text for _, text in results if TOKEN in text]


@pytest.mark.parametrize(
    "answers, problem",
    [
        (rulesets({"main-admin-only": {"rules": [{"type": "deletion"}]}}),
         "main-admin-only: missing rules ['non_fast_forward', 'update']"),
        (rulesets(drop="no-bot-tags"), "no-bot-tags: missing"),
        (rulesets({"no-bot-tags": {"current_user_can_bypass": "always"}}),
         "no-bot-tags: bypass is 'always'"),
        (rulesets({"bot-only-oncall-branches": {"enforcement": "evaluate"}}),
         "enforcement is 'evaluate'"),
        (rulesets({"bot-only-oncall-branches": {"conditions": {"ref_name": {
            "include": ["~ALL"], "exclude": ["refs/heads/oncall/*"]}}}}),
         "exclude is ['refs/heads/oncall/*']"),
        ({("GET", f"{BASE}/rules/branches/oncall/probe"): [{"type": "creation"}]},
         "'oncall/probe': creation"),
        ({("GET", f"{BASE}/rules/branches/not-oncall"): [{"type": "update"}]},
         "'not-oncall': update"),
        ({("GET", "/app"): {
            "id": APP_ID, "slug": "s", "owner": {"login": github.OWNER},
            "permissions": {**github.ALLOWED, "issues": "write"}, "events": []}},
         "App permissions"),
        ({("GET", "/app"): {
            "id": APP_ID, "slug": "s", "owner": {"login": github.OWNER},
            "permissions": dict(github.ALLOWED), "events": ["push"]}},
         "webhook events"),
        ({"keep_working": True}, "still works"),
    ],
    ids=["main loses rules", "tag rules gone", "bot can bypass", "only evaluated",
         "exclude too narrow", "bot's space blocked", "other branch open",
         "extra permission", "webhook on", "not revoked"],
)  # fmt: skip
def test_check_reports_each_problem(pem, answers, problem):
    fake = FakeGitHub(answers)
    results = check.check(APP_ID, pem, urlopen=fake)
    problems = [text for ok, text in results if not ok]
    assert len(problems) == 1 and problem in problems[0], results


def test_an_extra_ruleset_is_listed_not_failed(pem):
    extra = ruleset(4, "something-new", "branch", ["~ALL"], [], ["creation"])
    fake = FakeGitHub(rulesets())
    fake.answers[("GET", f"{BASE}/rulesets")].append({"id": 4, "name": extra["name"]})
    fake.answers[("GET", f"{BASE}/rulesets/4")] = extra
    results = check.check(APP_ID, pem, urlopen=fake)
    assert all(ok for ok, _ in results)
    assert "ruleset something-new: not expected, listed for a look" in [
        text for _, text in results
    ]
