"""Waiting for alerts: what counts as firing, and the port-forward is closed."""

from harness import watch


def alert(name, state="active", start="2026-12-14T13:00:00Z"):
    return {
        "labels": {"alertname": name},
        "status": {"state": state},
        "startsAt": start,
    }


def test_active_and_suppressed_count_as_firing_with_the_earliest_start():
    alerts = [
        alert("PodCannotStart", start="2026-12-14T13:05:00Z"),
        alert("PodCannotStart", start="2026-12-14T13:03:00Z"),
        alert("TargetDown", state="suppressed"),
        alert("ResultsStale", state="unprocessed"),
        alert("Other"),
    ]
    found = watch.firing(alerts, {"PodCannotStart", "TargetDown", "ResultsStale"})
    assert found == {"PodCannotStart": "2026-12-14T13:03:00Z",
                     "TargetDown": "2026-12-14T13:00:00Z"}  # fmt: skip


class Forward:
    stopped = False

    def poll(self):
        return None

    def terminate(self):
        self.stopped = True

    def wait(self, timeout=None):
        return 0


def test_it_stops_when_everything_fired_and_closes_the_forward():
    forward = Forward()
    answers = iter([[], [alert("A")], [alert("A"), alert("B")]])
    found = watch.wait(["A", "B"], 5, popen=lambda *a, **k: forward,
                       fetch=lambda: next(answers), sleep=lambda s: None)  # fmt: skip
    assert set(found) == {"A", "B"}
    assert forward.stopped


def test_it_gives_up_at_the_deadline_and_says_what_did_not_fire(capsys):
    forward = Forward()
    ticks = iter(range(0, 10_000, 100))
    found = watch.wait(["A"], 1, popen=lambda *a, **k: forward, fetch=lambda: [],
                       clock=lambda: next(ticks), sleep=lambda s: None)  # fmt: skip
    assert found == {}
    assert forward.stopped
    assert "not firing after 1 min: A" in capsys.readouterr().out


def test_the_side_port_never_clashes_with_the_collector():
    from harness import collect

    assert watch.SIDE_PORT not in collect.PORTS
    assert "--address" in watch.FORWARD and "127.0.0.1" in watch.FORWARD


def app(revision="abc", sync="Synced", health="Healthy"):
    return {"status": {"sync": {"revision": revision, "status": sync},
                       "health": {"status": health}}}  # fmt: skip


def pods(*states):
    return {"items": [
        {"metadata": {"name": f"p{i}"},
         "status": {"phase": phase, "containerStatuses": [{"ready": ready}]}}
        for i, (phase, ready) in enumerate(states)
    ]}  # fmt: skip


def test_the_service_is_back_only_when_everything_is():
    good = pods(("Running", True), ("Running", True))
    assert watch.service_ok(app(), "abc", good, 200)
    assert not watch.service_ok(app(revision="old"), "abc", good, 200)
    assert not watch.service_ok(app(sync="OutOfSync"), "abc", good, 200)
    assert not watch.service_ok(app(health="Progressing"), "abc", good, 200)
    assert not watch.service_ok(app(), "abc", pods(("Running", False)), 200)
    assert not watch.service_ok(app(), "abc", pods(("Pending", True)), 200)
    assert not watch.service_ok(app(), "abc", good, 500)


def test_healthy_reports_service_then_alerts_and_closes_the_forward():
    forward = Forward()
    alerts = iter([[alert("A")], OSError("blip"), []])

    def fetch():
        value = next(alerts)
        if isinstance(value, Exception):
            raise value
        return value

    times = watch.healthy(
        "abc", 5, popen=lambda *a, **k: forward,
        kube_json=lambda *a: app() if "application" in a else pods(("Running", True)),
        page_status=lambda: 200, fetch=fetch, sleep=lambda s: None,
    )  # fmt: skip
    assert times["service"] and times["alerts_clear"]
    assert forward.stopped


def test_an_unreachable_alertmanager_is_not_clear():
    forward = Forward()
    ticks = iter(range(0, 10_000, 10))  # several polls before the 60 s deadline

    def down():
        raise OSError("refused")

    times = watch.healthy(
        "abc", 1, popen=lambda *a, **k: forward,
        kube_json=lambda *a: app() if "application" in a else pods(("Running", True)),
        page_status=lambda: 200, fetch=down, clock=lambda: next(ticks),
        sleep=lambda s: None,
    )  # fmt: skip
    assert times["service"] and times["alerts_clear"] is None
