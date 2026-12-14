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
