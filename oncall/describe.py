"""Turn API objects into short text: what a person would look at, nothing more.

A pod's full JSON is about 8 KB; its summary here is a few lines. Every field
is text from the cluster, so it is treated as data, never as instructions.
Environment variables show plain values (POSTGRES_HOST=db is evidence) but,
for Secrets, only which Secret and key they come from: the reader cannot
open Secrets, and the summary never pretends to know their values.
"""

from collections.abc import Iterable


def _short(text, limit: int = 200) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def selector(s: dict | None) -> str:
    s = s or {}
    parts = [f"{k}={v}" for k, v in sorted((s.get("matchLabels") or {}).items())]
    for e in s.get("matchExpressions") or []:
        parts.append(f"{e.get('key')} {e.get('operator')} {e.get('values', [])}")
    return "{" + ", ".join(parts) + "}" if parts else "all"


def labels(d: dict, skip: Iterable[str] = ()) -> str:
    return (
        "{" + ", ".join(f"{k}={v}" for k, v in sorted(d.items()) if k not in skip) + "}"
    )


def _probe(p: dict) -> str:
    if "httpGet" in p:
        h = p["httpGet"]
        how = f"GET {h.get('path', '/')} port {h.get('port')}"
    elif "tcpSocket" in p:
        how = f"TCP port {p['tcpSocket'].get('port')}"
    elif "exec" in p:
        how = "runs " + _short(" ".join(p["exec"].get("command", [])), 80)
    else:
        how = "?"
    timing = [
        f"{k}={p[k]}"
        for k in (
            "initialDelaySeconds",
            "periodSeconds",
            "timeoutSeconds",
            "failureThreshold",
        )
        if k in p
    ]
    return how + (f" ({' '.join(timing)})" if timing else "")


def _env(c: dict) -> list[str]:
    out = []
    for e in (c.get("env") or [])[:20]:
        ref = (e.get("valueFrom") or {}).get("secretKeyRef")
        if ref:
            out.append(
                f"{e['name']} from Secret {ref.get('name')} key {ref.get('key')}"
            )
        elif "value" in e:
            out.append(f"{e['name']}={_short(e['value'], 100)}")
        else:
            out.append(f"{e['name']} from {', '.join(e.get('valueFrom', {})) or '?'}")
    return out


def _container(c: dict, st: dict, init: bool) -> list[str]:
    state = st.get("state") or {}
    if init and (state.get("terminated") or {}).get("exitCode") == 0:
        return [f"  init container {c['name']}: finished (exit code 0)"]
    head = f"  {'init ' if init else ''}container {c['name']}: image {c.get('image')}"
    lines = [head]
    if "waiting" in state:
        w = state["waiting"]
        lines.append(
            f"    waiting: {w.get('reason')} {_short(w.get('message'))}".rstrip()
        )
    if "terminated" in state:
        t = state["terminated"]
        lines.append(
            f"    terminated: {t.get('reason')} (exit code {t.get('exitCode')})"
        )
    last = (st.get("lastState") or {}).get("terminated")
    if last:
        lines.append(
            f"    last exit: {last.get('reason')} (exit code {last.get('exitCode')}) "
            f"at {last.get('finishedAt')}"
        )
    if st and not init:
        lines.append(
            f"    ready {st.get('ready')}, restarts {st.get('restartCount', 0)}"
        )
    command = (c.get("command") or []) + (c.get("args") or [])
    if command:
        lines.append(f"    command: {_short(' '.join(command), 160)}")
    res = c.get("resources") or {}
    for kind in ("requests", "limits"):
        if res.get(kind):
            pairs = " ".join(f"{k}={v}" for k, v in sorted(res[kind].items()))
            lines.append(f"    {kind}: {pairs}")
    for kind in ("livenessProbe", "readinessProbe", "startupProbe"):
        if c.get(kind):
            lines.append(f"    {kind.removesuffix('Probe')} probe: {_probe(c[kind])}")
    env = _env(c)
    if env:
        lines.append("    env: " + "; ".join(env))
    return lines


def _pod_state(pod: dict) -> tuple[str, list[str]]:
    """ "ready N/M" and notes, as the API knows them now. On a node that
    stopped reporting, the containers' own "ready" can no longer change, so
    the pod's Ready condition and its deletion are what is true (S15, live:
    db-0 said ready 1/1 while its node was down and it was being evicted)."""
    meta, spec, status = pod["metadata"], pod.get("spec", {}), pod.get("status", {})
    current = status.get("containerStatuses") or []
    total = len(spec.get("containers", []))
    ready = sum(1 for c in current if c.get("ready"))
    conditions = {c.get("type"): c for c in status.get("conditions") or []}
    notes = []
    pod_ready = conditions.get("Ready") or {}
    if pod_ready.get("status") == "False" and total and ready == total:
        ready = 0
        notes.append(
            f"pod Ready=False since {pod_ready.get('lastTransitionTime', '?')}, "
            "though its containers last reported ready"
        )
    if meta.get("deletionTimestamp"):
        target = conditions.get("DisruptionTarget") or {}
        why = (
            f" ({target['reason']})"
            if target.get("status") == "True" and target.get("reason")
            else ""
        )
        notes.append(f"being deleted since {meta['deletionTimestamp']}{why}")
    return f"ready {ready}/{total}", notes


def _in_trouble(pod: dict) -> bool:
    """Not Running, terminating, not Ready, a container not ready, or one waiting."""
    status = pod.get("status", {})
    if status.get("phase") not in ("Running", "Succeeded"):
        return True
    if pod["metadata"].get("deletionTimestamp"):
        return True
    if any(
        c.get("type") == "Ready" and c.get("status") == "False"
        for c in status.get("conditions") or []
    ):
        return True
    every = (status.get("initContainerStatuses") or []) + (
        status.get("containerStatuses") or []
    )
    current = status.get("containerStatuses") or []
    return any("waiting" in (c.get("state") or {}) for c in every) or not all(
        c.get("ready") for c in current
    )


def _troubled_first(items: list[dict]) -> tuple[list[dict], int]:
    """Pods in trouble first, so a size cut drops healthy ones, not these."""
    ordered = sorted(items, key=lambda p: (not _in_trouble(p), p["metadata"]["name"]))
    return ordered, sum(1 for p in items if _in_trouble(p))


def pods(items: list[dict]) -> str:
    ordered, trouble = _troubled_first(items)
    out = [f"{len(items)} pods, {trouble} not ready or waiting (listed first):"]
    for pod in ordered:
        meta, spec, status = pod["metadata"], pod.get("spec", {}), pod.get("status", {})
        current = status.get("containerStatuses") or []
        ready, notes = _pod_state(pod)
        out.append(
            f"{meta['name']}: {status.get('phase', '?')}, {ready}, "
            f"node {spec.get('nodeName', '-')}, started {status.get('startTime', '-')}"
        )
        out += [f"  {note}" for note in notes]
        for cond in status.get("conditions") or []:
            if cond.get("status") != "True" and cond.get("reason"):
                out.append(
                    f"  {cond['type']}=False: {cond['reason']} "
                    f"{_short(cond.get('message'))}".rstrip()
                )
        by_name = {c["name"]: c for c in (status.get("initContainerStatuses") or [])}
        for c in spec.get("initContainers") or []:
            out += _container(c, by_name.get(c["name"], {}), init=True)
        by_name = {c["name"]: c for c in current}
        for c in spec.get("containers") or []:
            out += _container(c, by_name.get(c["name"], {}), init=False)
    return "\n".join(out) if items else "no pods"


def _when(e: dict) -> str:
    return (
        e.get("lastTimestamp")
        or e.get("eventTime")
        or e.get("metadata", {}).get("creationTimestamp")
        or ""
    )


def events(
    items: list[dict], newest: int = 30, since: str = "", budget: int = 0
) -> str:
    """Warnings first (up to 20), the newest others after; oldest first.
    Events older than `since` (an ISO time) are counted but not shown: a
    stopped cluster keeps old warnings that would look like today's. With a
    byte budget, the oldest shown events go first (S16, live: a cut from the
    end dropped the newest event, the one that explained the incident)."""
    recent = [e for e in items if _when(e) >= since]
    old = len(items) - len(recent)
    ordered = sorted(recent, key=_when)
    warnings = [e for e in ordered if e.get("type") == "Warning"][-20:]
    others = [e for e in ordered if e.get("type") != "Warning"]
    others = others[-(newest - len(warnings)) :] if newest > len(warnings) else []
    shown = sorted(warnings + others, key=_when)
    out = [
        f"{len(recent)} recent events ({len(warnings)} warnings shown, "
        f"{len(others)} newest others), oldest first:"
    ]
    if old:
        out.insert(0, f"({old} events older than {since} not shown)")
    lines = []
    for e in shown:
        obj = e.get("involvedObject") or {}
        count = e.get("count") or 1
        times = f" (x{count})" if count > 1 else ""
        lines.append(
            f"{_when(e)} {e.get('type')} {e.get('reason')} "
            f"{obj.get('kind')}/{obj.get('name')}{times}: "
            f"{_short(e.get('message'), 300)}"
        )
    dropped = 0
    while budget and lines and len("\n".join(out + lines).encode()) > budget - 60:
        lines.pop(0)  # the oldest shown event
        dropped += 1
    if dropped:
        out.append(f"({dropped} oldest dropped to fit)")
    out += lines
    return "\n".join(out) if recent else "\n".join(out[:1]) if old else "no events"


def _ports(ports) -> str:
    if not ports:
        return "all ports"
    return ", ".join(
        f"{p.get('port', 'all')}/{p.get('protocol', 'TCP')}" for p in ports
    )


def _peers(peers) -> str:
    if not peers:
        return "anywhere"
    out = []
    for p in peers:
        parts = []
        if "namespaceSelector" in p:
            parts.append(f"namespaces {selector(p['namespaceSelector'])}")
        if "podSelector" in p:
            parts.append(f"pods {selector(p['podSelector'])}")
        if "ipBlock" in p:
            parts.append(f"ip {p['ipBlock'].get('cidr')}")
        out.append(" and ".join(parts) or "?")
    return " or ".join(out)


def network_policies(items: list[dict]) -> str:
    out = []
    for p in sorted(items, key=lambda p: p["metadata"]["name"]):
        spec = p.get("spec", {})
        types = spec.get("policyTypes") or ["Ingress"]
        out.append(
            f"{p['metadata']['name']}: "
            f"applies to pods {selector(spec.get('podSelector'))}"
        )
        for direction, key, word in (
            ("Ingress", "ingress", "from"),
            ("Egress", "egress", "to"),
        ):
            if direction not in types:
                continue
            rules = spec.get(key) or []
            if not rules:
                out.append(f"  {key}: nothing allowed")
            for r in rules:
                peers = r.get("from" if word == "from" else "to")
                out.append(
                    f"  {key} {word} {_peers(peers)} on {_ports(r.get('ports'))}"
                )
    return "\n".join(out) or "no network policies"


def services(items: list[dict]) -> str:
    out = []
    for s in sorted(items, key=lambda s: s["metadata"]["name"]):
        spec = s.get("spec", {})
        ports = ", ".join(
            f"{p.get('port')}->{p.get('targetPort')}/{p.get('protocol', 'TCP')}"
            for p in spec.get("ports") or []
        )
        out.append(
            f"{s['metadata']['name']}: {spec.get('type')}, selects pods "
            f"{labels(spec.get('selector') or {})}, ports {ports}"
        )
    return "\n".join(out) or "no services"


def endpoint_slices(items: list[dict]) -> str:
    out = []
    for s in sorted(items, key=lambda s: s["metadata"]["name"]):
        service = s["metadata"].get("labels", {}).get("kubernetes.io/service-name", "?")
        eps = s.get("endpoints") or []
        ready = sum(1 for e in eps if (e.get("conditions") or {}).get("ready"))
        ports = ", ".join(str(p.get("port")) for p in s.get("ports") or [])
        out.append(
            f"service {service}: {ready} ready, {len(eps) - ready} not ready, "
            f"ports {ports or '-'}"
        )
    return "\n".join(out) or "no endpoint slices"


def ingresses(items: list[dict]) -> str:
    out = []
    for i in items:
        spec = i.get("spec", {})
        out.append(
            f"{i['metadata']['name']}: class {spec.get('ingressClassName', '-')}"
        )
        for rule in spec.get("rules") or []:
            for path in (rule.get("http") or {}).get("paths") or []:
                svc = (path.get("backend") or {}).get("service") or {}
                port = svc.get("port") or {}
                out.append(
                    f"  {rule.get('host', '*')}{path.get('path', '/')} -> "
                    f"{svc.get('name')}:{port.get('number', port.get('name'))}"
                )
    return "\n".join(out) or "no ingresses"


def workloads(items: list[dict]) -> str:
    out = []
    for w in sorted(items, key=lambda w: (w.get("kind", ""), w["metadata"]["name"])):
        spec, status = w.get("spec", {}), w.get("status", {})
        images = ", ".join(
            c.get("image", "?") for c in spec["template"]["spec"]["containers"]
        )
        out.append(
            f"{w.get('kind', '?')} {w['metadata']['name']}: "
            f"wants {spec.get('replicas', 1)}, "
            f"ready {status.get('readyReplicas', 0)}, "
            f"updated {status.get('updatedReplicas', 0)}, "
            f"available {status.get('availableReplicas', 0)}; images {images}"
        )
        for cond in status.get("conditions") or []:
            if cond.get("status") != "True":
                out.append(
                    f"  {cond['type']}={cond.get('status')}: {cond.get('reason')} "
                    f"{_short(cond.get('message'))}".rstrip()
                )
    return "\n".join(out) or "none"


def nodes(items: list[dict]) -> str:
    out = []
    for n in sorted(items, key=lambda n: n["metadata"]["name"]):
        conds = {c["type"]: c for c in n.get("status", {}).get("conditions") or []}
        ready = conds.get("Ready", {})
        out.append(
            f"{n['metadata']['name']}: Ready={ready.get('status', '?')} "
            f"({ready.get('reason')}: {_short(ready.get('message'), 120)}) "
            f"since {ready.get('lastTransitionTime')}, last heartbeat "
            f"{ready.get('lastHeartbeatTime')}"
        )
        for kind, c in sorted(conds.items()):
            if kind != "Ready" and c.get("status") == "True":
                out.append(f"  {kind}=True: {c.get('reason')}")
        for t in n.get("spec", {}).get("taints") or []:
            out.append(f"  taint {t.get('key')}:{t.get('effect')}")
    return "\n".join(out) or "no nodes"


def applications(items: list[dict]) -> str:
    out = []
    for a in sorted(items, key=lambda a: a["metadata"]["name"]):
        st = a.get("status", {})
        sync, health = st.get("sync") or {}, st.get("health") or {}
        op = st.get("operationState") or {}
        out.append(
            f"{a['metadata']['name']}: {sync.get('status')} at revision "
            f"{str(sync.get('revision', '?'))[:12]}, health {health.get('status')}; "
            f"last sync {op.get('phase', '-')} at {op.get('finishedAt', '-')}"
        )
        if op.get("message") and op.get("phase") != "Succeeded":
            out.append(f"  sync message: {_short(op['message'], 300)}")
        for c in st.get("conditions") or []:
            out.append(f"  condition {c.get('type')}: {_short(c.get('message'), 200)}")
        for r in st.get("resources") or []:
            h = (r.get("health") or {}).get("status")
            if r.get("status") != "Synced" or h not in (None, "Healthy"):
                out.append(
                    f"  {r.get('kind')}/{r.get('name')}: {r.get('status')}, health {h} "
                    f"{_short((r.get('health') or {}).get('message'), 150)}".rstrip()
                )
    return "\n".join(out) or "no applications"


def synced_revision(items: list[dict], app: str) -> str | None:
    for a in items:
        if a["metadata"]["name"] == app:
            return ((a.get("status") or {}).get("sync") or {}).get("revision")
    return None


def pods_brief(items: list[dict]) -> str:
    """One line per pod, like `kubectl get pods -o wide`, troubled first."""
    out = []
    for pod in _troubled_first(items)[0]:
        spec, status = pod.get("spec", {}), pod.get("status", {})
        current = status.get("containerStatuses") or []
        waiting = [
            (c.get("state") or {}).get("waiting", {}).get("reason")
            for c in current
            if "waiting" in (c.get("state") or {})
        ]
        ready, notes = _pod_state(pod)
        out.append(
            f"{pod['metadata']['name']}: {status.get('phase', '?')}, {ready}, "
            f"restarts {sum(c.get('restartCount', 0) for c in current)}, "
            f"node {spec.get('nodeName', '-')}"
            + (f", waiting: {', '.join(map(str, waiting))}" if waiting else "")
            + "".join(f"; {note}" for note in notes)
        )
    return "\n".join(out) or "no pods"
