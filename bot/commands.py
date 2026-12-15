"""Which suggested commands a person may be shown.

The assistant's next_check is free text, often a command with a sentence
around it. In the evaluation, 5 of 60 suggested printing a Secret
(`kubectl get secret statusbr-db -o yaml`). The advisor's identity cannot
read Secrets, but the person on call may hold an admin kubeconfig, and the
value would land in their terminal. So a next check is shown only if every
command in it only reads; otherwise it is replaced by a note saying why.

The rules:
- kubectl and git only with reading verbs, and kubectl never on a Secret;
- kubectl never with --server, --token, --as, --kubeconfig or --raw:
  --server would send the person's cluster login to another machine, --as
  and --token change who is asking, --raw reaches any API path;
- pipes only into text filters (grep, jq, head, ...);
- no chaining, substitution or redirection (; & $ < > or a line break),
  so one command cannot smuggle in another;
- none of a list of programs that change things, run code or send data
  out (curl, docker, sh, base64, ...).

A limit to state plainly: the list of banned programs is a deny-list, so a
program it does not name passes as an ordinary word. Chaining is banned,
so such a word cannot be combined with anything.
"""

import re
import shlex

KUBECTL_READ = {
    "get", "describe", "logs", "top", "explain", "events",
    "api-resources", "api-versions", "version", "cluster-info",
}  # fmt: skip
ROLLOUT_READ = {"status", "history"}
GIT_READ = {"log", "show", "diff", "status", "blame", "rev-parse", "ls-files"}
FILTERS = {"grep", "egrep", "fgrep", "jq", "head", "tail", "wc", "sort", "uniq",
           "cut"}  # fmt: skip
BANNED = {
    "curl", "wget", "docker", "k3d", "helm", "psql", "sh", "bash", "zsh", "fish",
    "python", "python3", "perl", "ruby", "node", "rm", "mv", "cp", "dd", "chmod",
    "chown", "sudo", "su", "ssh", "scp", "sftp", "rsync", "nc", "ncat", "netcat",
    "telnet", "xargs", "eval", "exec", "openssl", "base64", "awk", "gawk", "sed",
    "tee", "pkill", "killall", "launchctl", "brew", "pip", "pip3", "npm", "npx",
    "crictl", "ctr", "nerdctl", "systemctl", "security", "osascript", "crontab",
    "truncate", "shred", "iptables", "sqlite3", "argocd",
}  # fmt: skip
# kubectl flags that change who asks, or where: never shown.
BANNED_FLAGS = ("--server", "--token", "--as", "--as-group", "--as-uid",
                "--kubeconfig", "--raw", "--user", "--username", "--password",
                "--client-key", "--client-certificate", "--certificate-authority",
                "--insecure-skip-tls-verify", "--tls-server-name")  # fmt: skip
# kubectl flags that take the next word as their value.
VALUE_FLAGS = {"-n", "--namespace", "-l", "--selector", "-c", "--container",
               "-o", "--output", "--context", "--cluster", "-f", "--filename",
               "--field-selector", "--tail", "--since", "--sort-by"}  # fmt: skip
CHAINING = re.compile(r"[;&$<>\n\r]|\|\|")
SECRET = re.compile(r"^secrets?(\b|/|\.|$)", re.IGNORECASE)
WORD = re.compile(r"^[\"'(\[]*(.*?)[\"')\],.:]*$")


def _segments(text: str) -> list[str]:
    """Split on pipes outside quotes: `grep -E 'a|b'` is one command.

    An apostrophe between letters ("pod's") is not a quote. If a quote is
    left open, every | counts: the stricter reading, so a sloppy quote
    cannot hide a `| sh`.
    """
    parts, current, quote = [], [], ""
    for i, ch in enumerate(text):
        if quote:
            current.append(ch)
            quote = "" if ch == quote else quote
            continue
        before = text[i - 1] if i else " "
        after = text[i + 1] if i + 1 < len(text) else " "
        if ch == '"' or (ch == "'" and not (before.isalnum() and after.isalnum())):
            quote = ch
        if ch == "|":
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    if quote:
        return text.split("|")
    return parts + ["".join(current)]


def _words(text: str) -> list[str]:
    try:
        words = shlex.split(text, posix=True)
    except ValueError:  # an unbalanced quote in a sentence
        words = text.split()
    return [WORD.match(w).group(1) for w in words]


def read_only(text: str) -> tuple[bool, str]:
    """(shown, why not). Text without any command is shown as it is."""
    if CHAINING.search(text):
        return False, "it chains, substitutes or redirects commands (; & $ < > ||)"
    # Backticks only mark code in the assistant's prose; a command inside
    # them is checked like any other.
    for n, segment in enumerate(_segments(text.replace("`", " "))):
        words = _words(segment)
        if n and (not words or words[0].lower() not in FILTERS):
            # After a pipe, only a text filter: `| sh` or `| shutdown` would
            # run the output, or anything at all.
            first = words[0] if words else "nothing"
            return False, f"it pipes into {first}, not a text filter"
        for i, word in enumerate(words):
            name = word.lower()
            if name in BANNED:
                return False, f"it runs {name}, which is not on the read-only list"
            if name == "kubectl":
                ok, why = _kubectl(words[i + 1 :])
                if not ok:
                    return False, why
            if name == "git":
                verb = next((w for w in words[i + 1 :] if not w.startswith("-")), "")
                if verb not in GIT_READ:
                    return False, f"git {verb or '(nothing)'} is not a reading command"
    return True, ""


def _kubectl(rest: list[str]) -> tuple[bool, str]:
    args: list[str] = []
    for word in rest:
        if word.lower() in (BANNED - {"exec"}) | {"kubectl", "git"}:
            break  # the next command starts: it is checked on its own
        args.append(word)
    if not args:
        return True, ""  # "via kubectl:" in a sentence; a command follows
    for arg in args:
        flag = arg.split("=", 1)[0]
        if flag in BANNED_FLAGS or flag == "-s":
            return False, f"kubectl {flag} changes who is asking or where"
    verb, skip, after = "", False, []
    for arg in args:
        if skip:
            skip = False
            continue
        if arg.startswith("-"):
            skip = arg in VALUE_FLAGS  # "-n statusbr": skip the value too
            continue
        if not verb:
            verb = arg
        else:
            after.append(arg)
    if verb == "rollout":
        sub = after[0] if after else ""
        if sub not in ROLLOUT_READ:
            return False, f"kubectl rollout {sub or '(nothing)'} changes the cluster"
    elif verb not in KUBECTL_READ:
        return False, f"kubectl {verb or '(nothing)'} is not a reading command"
    # "pods,secrets" asks for both: every name in a list is checked.
    if any(SECRET.match(name) for a in after for name in a.split(",")):
        return False, "it reads a Secret"
    return True, ""


def for_person(text: str) -> tuple[bool, str]:
    """A command_for_human fix: it changes things by design, so only the
    worst is refused: Secrets, chaining, exec and the like, other servers.
    It is never put in a pull request and never run by the bot."""
    if CHAINING.search(text):
        return False, "it chains, substitutes or redirects commands (; & $ < > ||)"
    words = [w.lower() for w in _words(text.replace("`", " ").replace("|", " "))]
    for i, word in enumerate(words):
        if word in BANNED - {"docker"}:
            return False, f"it runs {word}"
        if word == "docker" and words[i + 1 : i + 2] != ["start"]:
            return False, "only `docker start` is offered (a stopped node)"
        if word == "kubectl":
            rest = words[i + 1 :]
            if any(a.split("=", 1)[0] in BANNED_FLAGS or a == "-s" for a in rest):
                return False, "it changes who is asking or where"
            if any(SECRET.match(n) for a in rest for n in a.split(",")):
                return False, "it touches a Secret"
            bad = {"exec", "delete", "port-forward", "proxy", "cp", "attach",
                   "debug", "edit", "replace", "apply", "patch"}  # fmt: skip
            if bad & set(rest):
                return False, f"kubectl {sorted(bad & set(rest))[0]} is not offered"
    return True, ""
