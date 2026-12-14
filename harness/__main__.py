"""python -m harness list | check | break SNN [--live] | restore [--live]
| collect ALERT
"""

import argparse
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from harness import collect, live, offline, quiet, scenario, watch

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = ROOT / "scenarios"
ALERTS = "apps/monitoring/files/alerts.yml"


def statusbr_k8s() -> Path:
    return Path(os.environ.get("STATUSBR_K8S_DIR", ROOT.parent / "statusbr-k8s"))


def library() -> tuple[list[dict], list[str]]:
    alerts = scenario.alert_names(offline.head_file(statusbr_k8s(), ALERTS))
    return scenario.load_all(SCENARIOS, alerts)


def keep_awake(popen=subprocess.Popen, pid=None) -> None:
    """Hold off idle sleep until this process ends (macOS `caffeinate`).
    A sleeping Mac freezes the cluster: alert timings and evidence would be
    wrong (found live: a collection slept 3 min 37 s)."""
    if not shutil.which("caffeinate"):
        print("warning: no caffeinate here; the Mac may sleep mid-run", file=sys.stderr)
        return
    popen(["caffeinate", "-i", "-w", str(pid or os.getpid())])


def cmd_list(_args) -> int:
    scenarios, _ = library()
    for s in scenarios:
        print(f"{s['id']}  {s['alert']:<19} {s['answer']['fix_kind']:<18} {s['title']}")
    return 0


def cmd_check(_args) -> int:
    scenarios, found = library()
    repo = statusbr_k8s()
    for s in scenarios:
        found += [f"{s['id']}: {p}" for p in offline.check(s, repo)]
    commits = sum(1 for s in scenarios for st in s["steps"] if st["action"] == "commit")
    print(f"{len(scenarios)} scenarios, {commits} commits, checked against {repo} HEAD")
    for p in found:
        print("PROBLEM", p)
    print("OK" if not found else f"{len(found)} problem(s)")
    return 1 if found else 0


def find(scenarios: list[dict], sid: str) -> dict:
    for s in scenarios:
        if s["id"] == sid.upper():
            return s
    raise live.Refused(f"no scenario {sid}")


def cmd_break(args) -> int:
    scenarios, found = library()
    scn = find(scenarios, args.id)
    problems = [p for p in found if p.startswith(scn["id"])]
    problems += offline.check(scn, statusbr_k8s())
    if problems:
        raise live.Refused(
            "the scenario does not pass the check: " + "; ".join(problems)
        )
    print(f"{scn['id']}: {scn['title']}")
    for step in scn["steps"]:
        print("-", live.describe(step))
    if not args.live:
        print("Plan only. Add --live to do it.")
        return 0
    if not args.allow_overlap:
        quiet.check_break(ROOT, live.Shell())
    live.Harness(ROOT).break_scenario(scn)
    print(
        f"Done. Expect {', '.join(scn['expected_alerts'])} in about "
        f"{scn['wait_minutes']} min. Then: python -m harness restore --live"
    )
    return 0


def cmd_restore(args) -> int:
    harness = live.Harness(ROOT)
    state = harness.active()
    if not state:
        print("No active scenario.")
        return 0
    print(f"Active: {state['id']} since {state['started_at']} UTC. Undo, newest first:")
    for undo in reversed(state["undo"]):
        print("-", undo)
    if not args.live:
        print("Plan only. Add --live to do it.")
        return 0
    print(f"Restored {harness.restore()}.")
    return 0


def cmd_collect(args) -> int:
    started = time.time()
    code = collect.collect(args.alert, ROOT)
    made = [p.parent for p in (ROOT / "runs").glob("2*/bundle.json")
            if p.stat().st_mtime >= started]  # fmt: skip
    for bundle_dir in made:
        active = live.Harness(ROOT).active() or {}
        report = quiet.window_report(ROOT, bundle_dir, live.Shell(), active.get("id"))
        verdict = "clean" if report["window_clean"] else "OVERLAPS an earlier incident"
        print(f"  window: {verdict} (evidence since {report['evidence_since']}, "
              f"quiet since {report['quiet_since']})")  # fmt: skip
    return code


def cmd_wait(args) -> int:
    found = watch.wait(args.alerts, args.minutes)
    return 0 if set(args.alerts) <= set(found) else 1


def cmd_healthy(args) -> int:
    harness = live.Harness(ROOT)
    harness._prepare_clone()  # main as GitHub has it: what Argo CD must run
    want = harness.shell.run(harness._git("rev-parse", "HEAD")).strip()
    times = watch.healthy(want, args.minutes)
    if not all(times.values()):
        return 1
    quiet.record_healthy(ROOT, datetime.now(UTC))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m harness", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="the scenarios").set_defaults(run=cmd_list)
    sub.add_parser(
        "check", help="offline: validate and build every scenario"
    ).set_defaults(run=cmd_check)
    brk = sub.add_parser("break", help="break the playground (plan unless --live)")
    brk.add_argument("id")
    brk.add_argument("--live", action="store_true")
    brk.add_argument(
        "--allow-overlap",
        action="store_true",
        help="break before the quiet gap is over (pilot work only)",
    )
    brk.set_defaults(run=cmd_break)
    res = sub.add_parser(
        "restore", help="undo the active scenario (plan unless --live)"
    )
    res.add_argument("--live", action="store_true")
    res.set_defaults(run=cmd_restore)
    col = sub.add_parser(
        "collect", help="save an evidence bundle, as the read-only identity"
    )
    col.add_argument("alert")
    col.set_defaults(run=cmd_collect)
    wt = sub.add_parser("wait", help="wait until alerts fire; print when (UTC)")
    wt.add_argument("alerts", nargs="+")
    wt.add_argument("--minutes", type=float, default=10)
    wt.set_defaults(run=cmd_wait)
    hl = sub.add_parser(
        "healthy", help="wait until the service is back, then until alerts clear"
    )
    hl.add_argument("--minutes", type=float, default=15)
    hl.set_defaults(run=cmd_healthy)
    args = parser.parse_args(argv)
    if args.command in ("collect", "wait", "healthy") or getattr(args, "live", False):
        keep_awake()
    try:
        return args.run(args)
    except (live.Refused, offline.CheckError, scenario.LibraryError) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
