# StatusBR Advisor

An AI assistant for the person on call. When an alert fires on [StatusBR on Kubernetes](https://github.com/Marmitt/statusbr-k8s), it gathers the evidence with read-only access, writes a diagnosis, and proposes a fix as a draft pull request that a person reviews and merges. Then it is measured on 20 replayed failures, and every result is published: how often it was right, wrong or dangerous, and what stopped the dangerous answers from doing harm.

**Status: work in progress, step 3 of 7.** The collector works; the model, the pull requests and the measurements are not built yet. This page will carry the results table once they exist.

## The idea in one paragraph

On-call AI demos usually show the times it was right. This project measures the times it is wrong, and is built so that a wrong or manipulated answer stays harmless. The assistant can only read, never act: it has no tools, its cluster identity cannot read Secrets or change anything, and its fixes are typed proposals that code checks and a person approves. Logs, alerts and commit messages are treated as untrusted input, because anyone can write text into a log. The whole thing costs $0: the cluster and the model both run on a laptop.

## What exists now

| Step | What | Status |
|---|---|---|
| 1 | [Design decisions and threat model](docs/decisions.md), written before any code | done |
| 2 | [Incident library](scenarios/README.md): 20 failures from real drills and postmortems, with the answer written down before any model sees them, including traps (two problems at once, a red herring, prompt injection in a log line and in a commit) | done |
| 3 | Evidence collector (`oncall/`) and its [read-only identity](deploy/rbac.yaml) | collector done; live scenario runs next |
| 4 | A small open model running locally, no tools, fixed JSON answer | planned |
| 5 | Draft pull requests from a GitHub App that cannot merge or push to main | planned |
| 6 | Evaluation: 20 scenarios, 3 runs each, against a rules-only baseline | planned |
| 7 | Results, limits, and a postmortem of its worst answer | planned |

## How the collector stays read-only

- **Its own Kubernetes identity:** `get` and `list` on a short list of kinds, plus pod logs. Never Secrets, exec, port-forward, proxy, tokens or any write. Proven with `kubectl auth can-i` and real attempts that must be refused ([tests/test_rbac_live.py](tests/test_rbac_live.py)).
- **A 10-minute token**, the shortest Kubernetes allows, in a private temporary file that is deleted after each run, never on a command line.
- **In code, a second time:** only `kubectl get` and `kubectl logs`; HTTP GET only, to four addresses on the laptop, with no redirects; `git log` and `git show` with no external programs. Values from the cluster (a pod name, a revision) are checked before they reach a command, so they cannot be read as options.
- **Redaction** of anything that looks like a secret, before anything is saved, with tests that plant fake secrets. It is the second line of defence; the first is that the identity cannot read Secrets at all.
- **A size cap** of 32,000 bytes of evidence per alert, with every cut marked, and a list of what could not be collected ("unknown" is not "fine").

## Run it

Needs Python 3.12, and the [statusbr-k8s](https://github.com/Marmitt/statusbr-k8s) playground (k3d) for anything live.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest                          # offline tests
.venv/bin/ruff check .

python3 -m harness list                   # the 20 scenarios
python3 -m harness check                  # offline: every scenario applies and builds
python3 -m harness collect StatusPageDown # live: save an evidence bundle in runs/
ONCALL_LIVE=1 .venv/bin/pytest            # live tests against the playground
```

`python3 -m harness break S01` prints what a scenario would do; nothing changes without `--live`.

## Related

- [StatusBR](https://github.com/Marmitt/StatusBR): the app, a status page for Brazilian government sites, live on AWS.
- [statusbr-k8s](https://github.com/Marmitt/statusbr-k8s): the same app on Kubernetes with Argo CD, Prometheus alerts, runbooks and postmortems. It is this project's playground and the source of its test cases.
