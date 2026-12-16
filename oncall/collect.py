"""Build the evidence bundle for one alert, following its runbook entry.

Order is priority: the alert, its runbook, what changed, then what the
runbook says to look at for this alert. Each section has its own size cap,
so one noisy log cannot push out the rest, and the whole bundle stays under
TOTAL bytes. Whatever could not be collected is listed under "missing":
"unknown" is not "fine".
"""

import json
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from common.clean import visible
from oncall import describe
from oncall.gitread import REVISION, Git
from oncall.kube import LOG_BYTES, NAME, NAMESPACES, Kube, Refused, Unavailable
from oncall.redact import redact
from oncall.web import ALERTMANAGER, PAGE, PROMETHEUS, REGISTRY, Web, base

ALERTS = (
    "StatusPageDown",
    "ResultsStale",
    "ClusterDNSDown",
    "NodeNotReady",
    "ContainerOOMKilled",
    "PodCannotStart",
    "PodRestartingOften",
    "TargetDown",
)
POD_ALERTS = ("ContainerOOMKilled", "PodCannotStart", "PodRestartingOften")
FORMAT = 1
TOTAL = 32_000  # bytes of section text, about 8,000 tokens
LINE = 1_000  # longer lines are shortened
# Lines read from the window before condensing and folding: a safety net, the
# time window should decide. A traceback flood wrote ~118 lines a minute (S19,
# live): 100 lines were under a minute, 1,000 about 8.5. Fold first, then cut.
LOG_TAIL = 5000
FALLBACK_TAIL = 100  # when the window passes the byte limit
TRACE_FRAMES = 3  # frames kept at the end of a Python traceback
MIDWAY = "[a traceback that began before the window]"
# The kubelet's answer when a restarted container's old logs are gone.
LOGS_GONE = re.compile(
    r"(?:\d\d:\d\d:\d\dZ )?unable to retrieve container logs for \S+\s*"
)
# kubectl --timestamps: RFC 3339 time, a space, then the line as written.
STAMP = re.compile(r"\d{4}-\d\d-\d\dT(\d\d:\d\d:\d\d)(?:\.\d+)?Z (.*)")
TRACE_HEADER = re.compile(r"(?:\d\d:\d\d:\d\dZ )?Traceback \(most recent call last\):")
EVENT_WINDOW = timedelta(hours=2)  # when the alert's start is unknown
BEFORE_ALERT = timedelta(minutes=30)  # events shown from this long before it


GAP_SECONDS = 90  # rules are checked every 30 s: 3 missed checks end a firing


def episodes(times: list[float]) -> list[tuple[float, float]]:
    """Split one alert's firing samples into separate firings (S15, live:
    two outages 13 minutes apart read as one long one)."""
    spells: list[tuple[float, float]] = []
    for t in sorted(times):
        if spells and t - spells[-1][1] <= GAP_SECONDS:
            spells[-1] = (spells[-1][0], t)
        else:
            spells.append((t, t))
    return spells


def size(text: str) -> int:
    return len(text.encode("utf-8"))


def cut(text: str, limit: int, keep: str = "head") -> tuple[str, bool]:
    """Fit text into limit bytes, keeping whole lines; mark what was cut."""
    lines = text.splitlines()
    short = [x if len(x) <= LINE else x[:LINE] + " [... line cut ...]" for x in lines]
    whole = "\n".join(short)
    if size(whole) <= limit:
        return whole, short != lines
    budget = limit - 40  # room for the marker
    order = short if keep == "head" else list(reversed(short))
    kept, used = [], 0
    for line in order:
        if used + size(line) + 1 > budget:
            break
        kept.append(line)
        used += size(line) + 1
    if not kept:  # one line longer than the whole budget
        kept = [order[0][: max(budget, 0) // 4]]
    marker = f"[... {len(short) - len(kept)} lines cut ...]"
    if keep == "head":
        return "\n".join([*kept, marker]), True
    return "\n".join([marker, *reversed(kept)]), True


def squeeze(text: str, keep_over: int = 3) -> str:
    """Fold a line seen more than keep_over times (numbers aside) into its
    last copy, with a count. Health checks every few seconds would otherwise
    fill the whole log section; a repeated error survives, with how often."""
    lines = text.splitlines()
    shape = [re.sub(r"\d+", "#", line) for line in lines]
    total, seen, out = Counter(shape), Counter(), []
    for line, form in zip(lines, shape, strict=True):
        seen[form] += 1
        if total[form] <= keep_over:
            out.append(line)
        elif seen[form] == total[form]:
            out.append(
                f"{line}   [seen {total[form]} times, numbers aside; last shown]"
            )
    return "\n".join(out)


def short_times(text: str) -> str:
    """The runtime's time as HH:MM:SSZ (UTC; the bundle holds the date) on
    lines that start a record, none on indented ones, so a traceback still
    reads as one. Without it the model saw an earlier incident's errors next
    to this one's and could tell only their order, not their age (S19)."""
    out = []
    for line in text.splitlines():
        m = STAMP.fullmatch(line)
        if not m:
            out.append(line)
        elif not m[2] or m[2][0] in " \t":
            out.append(m[2])
        else:
            out.append(f"{m[1]}Z {m[2]}")
    return "\n".join(out)


def condense_tracebacks(text: str, keep: int = TRACE_FRAMES) -> str:
    """Python tracebacks cut to their last frames and their error; identical
    ones (numbers aside) shown once, at their last place, with a count. The
    web's FastAPI traceback is about 70 lines of framework frames (S19)."""
    lines = text.splitlines()
    if lines and lines[0].startswith(" "):
        # A tail read usually starts inside a traceback during a flood (S19,
        # live): its header fell before the window, its frames did not.
        lines.insert(0, MIDWAY)
    parts: list[tuple[str, list[str]]] = []  # ("", [line]) or (shape, block)
    i = 0
    while i < len(lines):
        if not (TRACE_HEADER.match(lines[i]) or lines[i] == MIDWAY):
            parts.append(("", [lines[i]]))
            i += 1
            continue
        j, frames = i + 1, []
        while j < len(lines) and lines[j].startswith(" "):
            if lines[j].startswith("  File "):
                frames.append([lines[j]])
            elif frames and lines[j].strip().strip("^~"):  # not a caret line
                frames[-1].append(lines[j])
            j += 1
        error = []
        if j < len(lines):
            error.append(lines[j])
            j += 1
            while j < len(lines) and lines[j].startswith("\t"):
                error.append(lines[j])
                j += 1
        block = [lines[i]]
        if len(frames) > keep:
            block.append(f"  [... {len(frames) - keep} earlier frames ...]")
        block += [x for frame in frames[-keep:] for x in frame] + error
        parts.append((re.sub(r"\d+", "#", "\n".join(block)), block))
        i = j
    total = Counter(shape for shape, _ in parts if shape)
    seen: Counter = Counter()
    out: list[str] = []
    for shape, block in parts:
        if not shape:
            out += block
            continue
        seen[shape] += 1
        if seen[shape] < total[shape]:
            out.append("[same traceback as below]")
            continue
        if total[shape] > 1:
            count = f"   [seen {total[shape]} times, numbers aside; last shown]"
            block = [block[0] + count, *block[1:]]
        out += block
    return "\n".join(out)


def runbook_section(markdown: str, heading: str) -> str:
    lines = markdown.splitlines()
    try:
        start = lines.index(f"## {heading}")
    except ValueError as e:
        raise Unavailable(f"the runbooks have no section '{heading}'") from e
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")),
        len(lines),
    )
    return "\n".join(lines[start:end]).strip()


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _time(seconds) -> str:
    return _iso(datetime.fromtimestamp(float(seconds), UTC))


@dataclass
class Section:
    title: str
    source: str  # how a person would get the same thing
    text: str
    cap: int
    keep: str = "head"
    cut: bool = False


class Collector:
    def __init__(self, kube: Kube, web: Web, git: Git):
        self.kube, self.web, self.git = kube, web, git
        self.sections: list[Section] = []
        self.missing: list[dict] = []
        self.targets: list[dict] = []  # labels of the alert being collected
        self.revision: str | None = None
        self.alert_started: datetime | None = None

    # -- bookkeeping -------------------------------------------------------

    def add(self, title, source, cap, fn: Callable[[], str], keep="head") -> None:
        try:
            text = fn()
        except (Unavailable, Refused) as e:
            self.lack(title, f"{type(e).__name__.lower()}: {e}")
            return
        self.sections.append(
            Section(title, source, text.strip() or "(empty)", cap, keep)
        )

    def lack(self, what: str, why: str) -> None:
        self.missing.append({"what": what, "why": why})

    def items(self, kind, namespace=None, **kw) -> list[dict]:
        return self.kube.get(kind, namespace, **kw)["items"]

    def _json(self, origin, path: str):
        status, body = self.web.get(base(origin) + path)
        if status != 200:
            raise Unavailable(f"{path.split('?')[0]} answered HTTP {status}")
        try:
            return json.loads(body)
        except ValueError as e:
            raise Unavailable(f"{path.split('?')[0]} did not return whole JSON") from e

    def query(self, promql: str) -> list[dict]:
        data = self._json(PROMETHEUS, "/api/v1/query?query=" + quote(promql, safe=""))
        return data["data"]["result"]

    # -- what every alert gets ---------------------------------------------

    def _started(self, when: str | None) -> None:
        try:
            moment = datetime.fromisoformat(str(when).replace("Z", "+00:00"))
        except ValueError:
            return
        if self.alert_started is None or moment < self.alert_started:
            self.alert_started = moment

    @property
    def since_time(self) -> datetime:
        """Events and logs from 30 minutes before the alert started: what
        led up to it. Older ones (an earlier incident, a cluster stopped for
        days) are left out. Without a known start: the last 2 hours."""
        if self.alert_started:
            return self.alert_started - BEFORE_ALERT
        return datetime.now(UTC) - EVENT_WINDOW

    @property
    def since(self) -> str:
        return _iso(self.since_time)

    def alerts_now(self, name: str) -> str:
        lines = []
        for a in sorted(
            self._json(ALERTMANAGER, "/api/v2/alerts"),
            key=lambda a: a.get("startsAt", ""),
        ):
            lbl = a.get("labels") or {}
            this = lbl.get("alertname") == name
            if this:
                self.targets.append(lbl)
                self._started(a.get("startsAt"))
            lines.append(
                f"{'>>' if this else '  '} {(a.get('status') or {}).get('state', '?')} "
                f"{lbl.get('alertname')} since {a.get('startsAt')} "
                f"{describe.labels(lbl, skip=('alertname',))}: "
                f"{(a.get('annotations') or {}).get('summary', '')}"
            )
        return "\n".join(lines) or "Alertmanager has no alerts."

    def alerts_history(self, name: str) -> str:
        lines = []
        for s in self.query('ALERTS{alertstate="firing"}[30m]'):
            m = s["metric"]
            spells = episodes([float(v[0]) for v in s.get("values") or []])
            if not spells:
                continue
            rest = {k: v for k, v in m.items() if k not in ("__name__", "alertstate")}
            if m.get("alertname") == name and not self.targets:
                self.targets.append(rest)  # it fired, but is no longer active
                self._started(_time(spells[-1][0]))  # its latest firing
            when = ", again ".join(f"from {_time(a)} to {_time(b)}" for a, b in spells)
            lines.append(
                f"{m.get('alertname')} {describe.labels(rest, skip=('alertname',))} "
                f"firing {when}"
            )
        return "\n".join(lines) or "No alert fired in the last 30 minutes."

    def runbook(self, name: str) -> str:
        md = self.git.file_at_head("docs/runbooks.md")
        return "\n\n".join(
            runbook_section(md, h) for h in ("Every time, in this order", name)
        )

    def argocd(self) -> str:
        items = self.items("applications.argoproj.io", "argocd")
        self.revision = describe.synced_revision(items, "statusbr")
        return describe.applications(items)

    def changes(self) -> str:
        head, note = self.git.head(), ""
        if self.revision and self.revision != head:
            note = (
                f"Note: Argo CD's synced revision {self.revision[:7]} is not the "
                f"newest commit on main ({head[:7]}).\n"
            )
        return note + self.git.recent(5)

    def synced_commit(self) -> str:
        """The newest commit, up to the synced one, that changed apps/: the
        only folder Argo CD applies. A README commit cannot break a pod."""
        revision, note = self.revision, ""
        if revision and not REVISION.match(revision):
            # Argo CD names a branch when it cannot compare (S18, live: DNS
            # was down). Untrusted text: shown quoted, never given to git.
            note = (
                f"Argo CD reports revision {revision[:40]!r}, not a commit: it "
                "could not compare (see its condition). The newest change under "
                "apps/ on main:\n"
            )
            revision = self.git.head()
        if not revision:
            raise Unavailable("Argo CD reported no synced revision")
        last = self.git.last_change(revision, "apps")
        if not last:
            raise Unavailable("no commit up to the synced one changed apps/")
        if last != revision and not note:
            note = (
                f"The synced commit {revision[:7]} changed nothing under apps/; "
                f"the newest commit that did is {last[:7]}:\n"
            )
        return note + self.git.show(last, path="apps")

    def coredns(self) -> str:
        found = [
            {"kind": "Deployment", **d}
            for d in self.items("deployments", "kube-system")
            if d["metadata"]["name"] == "coredns"
        ]
        return describe.workloads(found) if found else "no coredns Deployment found"

    def page(self) -> str:
        out = []
        for path in ("/", "/healthz"):
            try:
                status, body = self.web.get(base(PAGE) + path, max_bytes=20_000)
            except Unavailable as e:
                out.append(f"GET {path}: no answer ({e})")
                continue
            line = f"GET {path}: HTTP {status}"
            if path == "/":
                title = "present" if "<title>StatusBR" in body else "missing"
                line += f", StatusBR title {title}"
            if status != 200:
                line += f", body starts: {describe._short(body, 200)}"
            out.append(line)
        return "\n".join(out)

    def vectors(self, queries: list[str]) -> str:
        out = []
        for q in queries:
            try:
                result = self.query(q)
            except Unavailable as e:
                out.append(f"{q}: no answer ({e})")
                continue
            if not result:
                out.append(f"{q}: no data")
            for r in result[:15]:
                out.append(
                    f"{q} {describe.labels(r['metric'], skip=('__name__',))} "
                    f"= {r['value'][1]}"
                )
        return "\n".join(out)

    def probe_history(self, job: str, window: str = "15m") -> str:
        """How the probe did over the window, in words. A snapshot alone
        can catch a flapping outage in an up moment (S06, live)."""
        selector = f'probe_success{{job="{job}"}}'
        try:
            share = self.query(f"avg_over_time({selector}[{window}])")
            flips = self.query(f"changes({selector}[{window}])")
        except Unavailable as e:
            return f"{job} probe, last {window}: no answer ({e})"
        if not share:
            return f"{job} probe, last {window}: no data"
        flips_by = {describe.labels(r["metric"]): r["value"][1] for r in flips}
        out = []
        for r in share[:5]:
            where = describe.labels(r["metric"])
            try:
                percent = f"{round(float(r['value'][1]) * 100)}%"
            except (TypeError, ValueError):
                percent = "?"
            out.append(
                f"{job} probe {where}, last {window}: succeeded {percent} of the "
                f"time, state changes: {flips_by.get(where, '?')}"
            )
        return "\n".join(out)

    def targets_text(self) -> str:
        data = self._json(PROMETHEUS, "/api/v1/targets?state=active")["data"]
        out = []
        for t in data.get("activeTargets", []):
            line = f"{t['labels'].get('job')} {t.get('scrapeUrl')}: {t.get('health')}"
            if t.get("lastError"):
                line += f", last error: {describe._short(t['lastError'], 200)}"
            out.append(line)
        return "\n".join(out) or "no targets"

    # -- building blocks for the per-alert plans ---------------------------

    def pods_section(
        self, namespace: str, selector: str | None = None, cap=5000
    ) -> None:
        where = f" -l {selector}" if selector else ""
        self.add(
            f"Pods in {namespace}" + (f" ({selector})" if selector else ""),
            f"kubectl -n {namespace} get pods{where} -o json (summarised)",
            cap,
            lambda: describe.pods(self.items("pods", namespace, selector=selector)),
        )

    def events_section(self, namespace: str, cap=3500) -> None:
        self.add(
            f"Events in {namespace}",
            f"kubectl -n {namespace} get events (newest 30)",
            cap,
            lambda: describe.events(
                self.items("events", namespace), since=self.since, budget=cap
            ),
        )

    def workloads_section(self, namespace: str, cap=1500) -> None:
        def text():
            items = self.items("deployments", namespace)
            for s in self.items("statefulsets", namespace):
                items.append({**s, "kind": "StatefulSet"})
            return describe.workloads([{"kind": "Deployment", **i} for i in items])

        self.add(
            f"Deployments and StatefulSets in {namespace}",
            f"kubectl -n {namespace} get deploy,sts",
            cap,
            text,
        )

    def network_section(self, namespace: str, cap=3000) -> None:
        self.add(
            f"Network policies in {namespace}",
            f"kubectl -n {namespace} get networkpolicies -o yaml (summarised)",
            cap,
            lambda: describe.network_policies(self.items("networkpolicies", namespace)),
        )

    def pod_logs(self, namespace: str, pod: dict, cap: int, only: str | None = None):
        name = pod["metadata"]["name"]
        status = pod.get("status", {})
        statuses = {
            s["name"]: s
            for s in (status.get("initContainerStatuses") or [])
            + (status.get("containerStatuses") or [])
        }
        spec = pod.get("spec", {})
        for c in (spec.get("initContainers") or []) + (spec.get("containers") or []):
            cname = c["name"]
            if only and cname != only:
                continue
            st = statuses.get(cname, {})
            state = st.get("state") or {}
            done = (state.get("terminated") or {}).get("exitCode") == 0
            if done and c in (spec.get("initContainers") or []):
                continue  # an init container that finished cleanly
            last = (st.get("lastState") or {}).get("terminated")
            if "waiting" in state and not last:
                self.lack(f"logs of {name}/{cname}", "the container has never run")
                continue
            if "waiting" not in state:
                self.add(
                    f"Logs: {namespace}/{name} ({cname})",
                    f"kubectl -n {namespace} logs {name} -c {cname} "
                    f"--since-time={self.since} --tail={LOG_TAIL} --timestamps",
                    cap,
                    lambda n=name, cn=cname: self._logs(
                        namespace, n, cn, tail=LOG_TAIL
                    ),
                    keep="tail",
                )
            if last:
                self.add(
                    f"Logs before the last restart: {namespace}/{name} ({cname})",
                    f"kubectl -n {namespace} logs {name} -c {cname} --previous "
                    f"--since-time={self.since} --tail={LOG_TAIL} --timestamps",
                    cap,
                    lambda n=name, cn=cname: self._logs(
                        namespace, n, cn, previous=True, tail=LOG_TAIL
                    ),
                    keep="tail",
                )

    def _logs(self, namespace, pod, container, **kw) -> str:
        # Same window as events: an earlier incident's errors, still in the
        # log of a pod that never restarted, are left out (S12).
        def read(**more):
            return self.kube.logs(
                namespace, pod, container, since=self.since_time, **{**kw, **more}
            )

        text, note = read(), ""
        if len(text.encode()) >= LOG_BYTES - 8:
            # kubectl --limit-bytes keeps the OLDEST part of the window
            # (checked live), so the newest lines may be missing: read again.
            text = read(tail=FALLBACK_TAIL)
            note = (
                f"\n(the window was over {LOG_BYTES / 1e6:g} MB: only the newest "
                f"{FALLBACK_TAIL} lines were read)"
            )
        text = short_times(text)
        if LOGS_GONE.fullmatch(text):
            # The kubelet's own sentence in place of the logs (S10, live):
            # not the program's words, so it must not read as them.
            raise Unavailable("the container runtime no longer has these logs")
        if not text.strip():
            return f"(no log lines since {self.since})"
        return squeeze(condense_tracebacks(text)) + note

    def logs_for(self, namespace: str, selector: str, cap: int, max_pods=2) -> None:
        try:
            pods = self.items("pods", namespace, selector=selector)
        except (Unavailable, Refused) as e:
            self.lack(f"logs of {selector}", str(e))
            return
        if not pods:
            self.lack(f"logs of {selector} in {namespace}", "no such pods")
        for pod in sorted(pods, key=lambda p: p["metadata"]["name"])[:max_pods]:
            self.pod_logs(namespace, pod, cap)

    def registry(self) -> str:
        tags = self._json(REGISTRY, "/v2/statusbr-app/tags/list").get("tags") or []
        return "statusbr-app tags in the local registry: " + ", ".join(sorted(tags))

    def kustomize_images(self) -> str:
        text = self.git.file_at_head("apps/statusbr/kustomization.yaml")
        lines = text.splitlines()
        start = next((i for i, x in enumerate(lines) if x.startswith("images:")), None)
        if start is None:
            raise Unavailable("no images: block in apps/statusbr/kustomization.yaml")
        block = [lines[start]]
        for line in lines[start + 1 :]:
            if line and not line.startswith((" ", "-")):
                break
            block.append(line)
        return "\n".join(block)

    # -- the result ----------------------------------------------------------

    def bundle(self, alert: str, took: float) -> dict:
        found: Counter = Counter()
        for s in self.sections:  # redact whole texts before any cut
            s.text, n = redact(visible(s.text))
            found += n
        remaining, kept = TOTAL, []
        for s in self.sections:
            limit = min(s.cap, remaining)
            if limit < 200:
                # Dropped whole, not replaced by a marker: markers would add
                # bytes past the limit. The missing list says what went.
                self.lack(s.title, "cut: the bundle reached its size limit")
                continue
            s.text, s.cut = cut(s.text, limit, s.keep)
            remaining -= size(s.text)
            kept.append(s)
        self.sections = kept
        result = {
            "format": FORMAT,
            "alert": alert,
            "collected_at": _iso(datetime.now(UTC)),
            "evidence_since": self.since,
            "took_seconds": round(took, 1),
            "alert_labels": self.targets[:3],
            "sections": [
                {"title": s.title, "source": s.source, "text": s.text, "cut": s.cut}
                for s in self.sections
            ],
            "missing": self.missing,
        }
        # A second pass over every string (titles, labels, error messages):
        # it should find nothing; if it does, that is redacted and counted too.
        result, again = _redact_all(result)
        found += again
        result["redactions"] = dict(sorted(found.items()))
        result["section_bytes"] = sum(size(s["text"]) for s in result["sections"])
        return result


def _redact_all(value):
    found: Counter = Counter()
    if isinstance(value, str):
        text, n = redact(visible(value))
        return text, n
    if isinstance(value, list):
        out = []
        for v in value:
            v, n = _redact_all(v)
            out.append(v)
            found += n
        return out, found
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            v, n = _redact_all(v)
            out[k] = v
            found += n
        return out, found
    return value, found


# -- the plans: what each runbook entry says to look at ----------------------


def _status_page_down(c: Collector) -> None:
    c.pods_section("statusbr")
    c.events_section("statusbr")
    c.add(
        "Services in statusbr",
        "kubectl -n statusbr get services",
        1000,
        lambda: describe.services(c.items("services", "statusbr")),
    )
    c.add(
        "Ready endpoints behind each service",
        "kubectl -n statusbr get endpointslices",
        800,
        lambda: describe.endpoint_slices(c.items("endpointslices", "statusbr")),
    )
    c.add(
        "Ingress",
        "kubectl -n statusbr get ingress",
        600,
        lambda: describe.ingresses(c.items("ingresses", "statusbr")),
    )
    c.network_section("statusbr")
    c.add(
        "Probes",
        "Prometheus queries",
        800,
        lambda: (
            c.vectors(
                [
                    'probe_success{job="page"}',
                    'probe_http_status_code{job="page"}',
                    'probe_success{job="dns"}',
                ]
            )
            + "\n"
            + c.probe_history("page")
        ),
    )
    # The runbook lists the DNS postmortem under this alert (S18, live: the
    # page failed because CoreDNS was at 0, and this plan never looked).
    c.add(
        "Cluster DNS (CoreDNS)",
        "kubectl -n kube-system get deployment coredns",
        400,
        c.coredns,
    )
    c.logs_for("statusbr", "app.kubernetes.io/name=web", 3000)


def _results_stale(c: Collector) -> None:
    c.pods_section("statusbr")
    c.workloads_section("statusbr")
    c.events_section("statusbr")
    c.add(
        "Results and the exporter",
        "Prometheus queries",
        800,
        lambda: c.vectors(
            [
                'increase(pg_stat_user_tables_n_tup_ins{relname="checks"}[15m])',
                'up{job="postgres"}',
                "pg_up",
            ]
        ),
    )
    c.network_section("statusbr")
    c.logs_for("statusbr", "app.kubernetes.io/name=checker", 3000)
    c.logs_for("statusbr", "app.kubernetes.io/name=postgres-exporter", 2000, max_pods=1)


def _cluster_dns_down(c: Collector) -> None:
    c.workloads_section("kube-system")
    c.pods_section("kube-system", "k8s-app=kube-dns", cap=1500)
    c.events_section("kube-system")
    c.add(
        "DNS",
        "Prometheus queries",
        800,
        lambda: (
            c.vectors(
                [
                    'probe_success{job="dns"}',
                    'kube_deployment_spec_replicas{deployment="coredns"}',
                    'kube_deployment_status_replicas_available{deployment="coredns"}',
                ]
            )
            + "\n"
            + c.probe_history("dns")
        ),
    )
    c.logs_for("kube-system", "k8s-app=kube-dns", 2000, max_pods=1)
    c.events_section("statusbr", cap=2000)


def _node_not_ready(c: Collector) -> None:
    c.add(
        "Nodes",
        "kubectl get nodes (summarised)",
        1500,
        lambda: describe.nodes(c.items("nodes")),
    )
    c.add(
        "Node readiness",
        "Prometheus query",
        600,
        lambda: c.vectors(
            [
                'kube_node_status_condition{condition="Ready",status="true"}',
            ]
        ),
    )
    for namespace in NAMESPACES:
        c.add(
            f"Pods in {namespace} and their nodes",
            f"kubectl -n {namespace} get pods -o wide",
            1200,
            lambda ns=namespace: describe.pods_brief(c.items("pods", ns)),
        )
    c.events_section("kube-system")
    c.lack(
        "docker ps (is the node's container running?)",
        "not collected: Docker access is admin access on this Mac; a person checks it",
    )
    c.lack(
        "node events", "not collected: they live in the default namespace, not granted"
    )


def _pod_alert(c: Collector, alert: str) -> None:
    targets = []
    for t in c.targets:
        ns, pod = t.get("namespace"), t.get("pod")
        if ns and pod and (ns, pod, t.get("container")) not in targets:
            targets.append((ns, pod, t.get("container")))
    if not targets:
        c.lack("the alerted pod", "the alert carries no pod label (not firing?)")
    for ns in dict.fromkeys([t[0] for t in targets] or ["statusbr"]):
        if ns not in NAMESPACES:
            c.lack(f"pods in {ns}", "refused: the reader cannot read that namespace")
            continue
        c.pods_section(ns)
        c.events_section(ns)
        c.workloads_section(ns)
    if alert == "PodCannotStart":
        c.add(
            "Image tags in the local registry",
            "curl http://localhost:5001/v2/statusbr-app/tags/list",
            600,
            c.registry,
        )
        c.add(
            "Images the manifests ask for",
            "git show HEAD:apps/statusbr/kustomization.yaml",
            600,
            c.kustomize_images,
        )
    for ns, pod, container in targets[:2]:
        if ns not in NAMESPACES or not NAME.match(pod):
            continue
        try:
            obj = c.kube.get("pods", ns, name=pod)
        except (Unavailable, Refused) as e:
            c.lack(f"pod {ns}/{pod}", str(e))
            continue
        if (obj.get("metadata") or {}).get("name") != pod:
            c.lack(f"pod {ns}/{pod}", "the API did not return that pod")
            continue
        c.pod_logs(ns, obj, 3000, only=container)


def _target_down(c: Collector) -> None:
    c.add("Scrape targets", "http://localhost:9090/targets", 2000, c.targets_text)
    for namespace in ("monitoring", "statusbr"):
        c.add(
            f"Pods in {namespace}",
            f"kubectl -n {namespace} get pods",
            1200,
            lambda ns=namespace: describe.pods_brief(c.items("pods", ns)),
        )
    c.events_section("monitoring", cap=2000)
    c.network_section("monitoring", cap=2000)


PLANS: dict[str, Callable[[Collector], None]] = {
    "StatusPageDown": _status_page_down,
    "ResultsStale": _results_stale,
    "ClusterDNSDown": _cluster_dns_down,
    "NodeNotReady": _node_not_ready,
    "TargetDown": _target_down,
    **{a: (lambda c, a=a: _pod_alert(c, a)) for a in POD_ALERTS},
}


SLEPT_SECONDS = 5  # wall time beyond awake time that means the Mac slept


def collect(
    alert: str,
    kube: Kube,
    web: Web,
    git: Git,
    clock=time.monotonic,
    wall=time.time,
) -> dict:
    if alert not in PLANS:
        raise Refused(f"no plan for alert {alert!r}; known: {', '.join(ALERTS)}")
    # On macOS the monotonic clock stops while the Mac sleeps; the wall clock
    # does not. If they disagree, the cluster froze mid-collection (seen live,
    # S02): Prometheus and Alertmanager then answer with stale state.
    start, start_wall = clock(), wall()
    c = Collector(kube, web, git)
    c.add(
        "Alerts firing now",
        "Alertmanager: GET /api/v2/alerts",
        2500,
        lambda: c.alerts_now(alert),
    )
    c.add(
        "Alerts in the last 30 minutes",
        'Prometheus: ALERTS{alertstate="firing"}[30m]',
        1500,
        lambda: c.alerts_history(alert),
    )
    c.add(
        f"Runbook: {alert}",
        "git show HEAD:docs/runbooks.md",
        3000,
        lambda: c.runbook(alert),
    )
    c.add("Argo CD", "kubectl -n argocd get applications", 1500, c.argocd)
    c.add("Recent commits on main", "git log -5 --stat", 2000, c.changes)
    c.add(
        "The last change Argo CD applied",
        "git show <newest commit under apps/, up to the synced revision>",
        4000,
        c.synced_commit,
    )
    c.add("The page", "curl http://localhost:8080/ and /healthz", 600, c.page)
    PLANS[alert](c)
    c.add("Scrape targets up", "Prometheus query: up", 800, lambda: c.vectors(["up"]))
    awake, elapsed = clock() - start, wall() - start_wall
    result = c.bundle(alert, awake)
    result["valid"] = elapsed - awake <= SLEPT_SECONDS
    if not result["valid"]:
        result["invalid_because"] = (
            f"the Mac slept for about {elapsed - awake:.0f} s during the collection; "
            "the cluster froze with it, so this evidence may be stale"
        )
    return result
