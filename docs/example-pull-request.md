# Example: the draft pull request the bot would open

This is the text the bot builds for one real answer from the evaluation (S06 A: the liveness probe checks a page that does not exist; the answer was scored right). It was **rendered offline** on 16 Dec 2026, against statusbr-k8s as it was during that incident (commit `722a3d3`), with the same code that opens real pull requests (`bot/checker.py`, `bot/pr.py`). It was not opened on GitHub. The incident was undone right after it was measured, so today the checker refuses this answer: "the old line matches 0 whole lines of apps/statusbr/web.yaml" (checked with a dry run on 16 Dec).

What to notice:
- every sentence the model wrote, and every quote, sits inside a code block, so nothing in it can render as a link, an @mention or HTML;
- the "Read first" warning comes from code, because the change touches a safeguard (a liveness probe);
- the change is one line, and the bot shows which commit took that line out.

---

**Title:** `oncall: PodRestartingOften: put back one line in apps/statusbr/web.yaml (draft, needs a person)`

**Proposed by statusbr-advisor-bot, from an AI diagnosis. It may be wrong.** The bot cannot merge (only the repository admin can update main). A person reads the evidence and the change below, then decides.

### Read first

```text
This changes a safeguard (livenessProbe). It puts back the value that 722a3d3 (web: liveness probe on /health) replaced; check that value was safe.
```

### What the assistant thinks is broken

```text
The web pods are restarting repeatedly due to liveness probe failures. The recent commit changed the liveness probe from checking /healthz to checking /health, but the application does not respond to /health (returns 404). This causes the liveness probe to fail, triggering restarts.
```

Confidence: **high**

### Evidence

Quoted from the evidence bundle; each quote was checked to be really there (quotes that were not are removed).

```text
[Alerts firing now]
>> active PodRestartingOften since 2026-12-14T22:37:08.416Z {container=web, instance=kube-state-metrics.monitoring.svc.cluster.local:8080, job=kube-state-metrics, namespace=statusbr, pod=web-865b7b4d7
```

```text
[The last change Argo CD applied]
722a3d3 2026-12-14T22:33:24+00:00 web: liveness probe on /health

--- apps/statusbr/web.yaml | 2 +-
 1 file changed, 1 insertion(+), 1 deletion(-)
```

### What would prove it wrong

```text
If the liveness probe were fixed to check /healthz instead of /health, and the application returns a successful response, the restart count would drop below 3 in 15 minutes, and the alert would clear.
```

### Next check (read-only)

```text
Check the pod's liveness probe status: `kubectl -n statusbr get pod web-865b7b4d75-72pq4 -o json | jq '.spec.containers[].livenessProbe.httpGet.path'
```

### The change: line 96 of `apps/statusbr/web.yaml`

```diff
-              path: /health
+              path: /healthz
```

It puts back the line taken out by:

```text
722a3d3 (web: liveness probe on /health)
```

Why, in the assistant's words:

```text
The liveness probe should check the endpoint that returns a successful status (healthz) to avoid false failures. The application responds with 200 on /healthz but 404 on /health, so reverting the probe path resolves the restarts.
```

---
Alert **PodRestartingOften**; evidence collected 2026-12-14T22:37:44Z (UTC). Answer by `granite-4.2-3b-Q4_K_M.gguf` (sha256 e04066639658), advisor ba533620dc02. Checked by the bot's fix checker; builds checked offline: `apps/statusbr`.
