import importlib.util
import json
import re
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1]
ROOT = TOOLS.parent
_spec = importlib.util.spec_from_file_location("drill", TOOLS / "drill.py")
drill = importlib.util.module_from_spec(_spec)
sys.modules["drill"] = drill  # dataclasses look the module up while it loads
_spec.loader.exec_module(drill)

T0 = datetime(2026, 12, 17, 9, 0, 0, tzinfo=UTC)
ACCOUNT = "1234" + "5678" + "9012"


def ts(sec: float) -> str:
    return drill.iso(T0 + timedelta(seconds=sec))


def line(event: str, at: float, **kv) -> str:
    return json.dumps({"ts": ts(at), "event": event, **{k: str(v) for k, v in kv.items()}})


def section(name: str, at: float, rows: list[dict]) -> str:
    return line("section", at, name=name, rc=0, text="\n".join(json.dumps(r) for r in rows))


def alerts_out(at: float, active: list[dict], history: list[dict] | None = None) -> str:
    out = [line("start", at, profile="alerts", pod="none"), section("active", at, active)]
    if history is not None:
        out.append(section("history", at, history))
    return "\n".join(out + [line("end", at, profile="alerts")]) + "\n"


WATCHDOG = {"alert": "Watchdog", "state": "firing", "since": ts(-3600), "on": ""}
A = "DrillFilesystemAlmostFull"


def pending(at):
    return {"alert": A, "state": "pending", "since": ts(at), "on": "mountpoint=/var/lib/rl-drill"}


def firing(at):
    return {"alert": A, "state": "firing", "since": ts(at), "on": "mountpoint=/var/lib/rl-drill"}


class FakeAws(drill.Aws):
    """Scripted SSM answers for one disk-full run: pending at +20 s, firing from +80 s."""

    def __init__(self, alerts_seq=None, inject_code=0):
        super().__init__(runner=self._no_cli, sleep=lambda _: None)
        self.calls = []
        self.inject_code = inject_code
        self.alerts_seq = list(alerts_seq or [
            alerts_out(-10, [WATCHDOG]),                      # before
            alerts_out(30, [WATCHDOG, pending(20)]),          # poll-firing 1
            alerts_out(90, [WATCHDOG, firing(20)]),           # poll-firing 2
            alerts_out(160, [WATCHDOG, firing(20)]),          # poll-resolved 1
            alerts_out(175, [WATCHDOG]),                      # poll-resolved 2
            alerts_out(180, [WATCHDOG], [                     # after, with history
                {"alert": A, "state": "pending", "intervals": [[ts(20), ts(70)]]},
                {"alert": A, "state": "firing", "intervals": [[ts(80), ts(170)]]},
                {"alert": "Watchdog", "state": "firing", "intervals": [[ts(-1800), ts(180)]]},
            ]),
        ])

    @staticmethod
    def _no_cli(cmd):
        raise AssertionError(f"unexpected CLI call {cmd}")

    def instance(self):
        return "i-0123456789abcdef0"

    def drill(self, instance, name, step):
        self.calls.append(("drill", name, step))
        if step == "inject":
            out = [line("start", 0, drill=name, step=step),
                   line("inject_start", 0, drill=name),
                   line("injected", 5, drill=name, avail_pct=3)]
            if self.inject_code:
                out = [line("error", 1, reason="less than 3 GiB free on /")]
            return drill.Invocation("Success" if not self.inject_code else "Failed", self.inject_code,
                                    "\n".join(out) + "\n")
        if step == "cleanup":
            return drill.Invocation("Success", 0, "\n".join([
                line("mitigated", 150, drill=name, avail_pct=98),
                line("cleaned", 151, drill=name)]) + "\n")
        return drill.Invocation("Success", 0, "\n".join([
            line("state", 152, drill=name, injected="false"),
            line("health", 153, ok="true", leftovers="none")]) + "\n")

    def evidence(self, instance, profile, pod="none"):
        self.calls.append(("evidence", profile))
        if profile == "alerts":
            return drill.Invocation("Success", 0, self.alerts_seq.pop(0))
        # An account ID in the raw output: it must not reach the evidence or the result.
        return drill.Invocation("Success", 0, line("section", 0, name="nodes", rc=0,
                                                   text=f"node Ready account {ACCOUNT}") + "\n")


def copy_expected(root: Path, name: str = "disk-full") -> None:
    d = root / "drills" / name
    d.mkdir(parents=True)
    d.joinpath("expected.json").write_text(
        (ROOT / "drills" / name / "expected.json").read_text(encoding="utf-8"), encoding="utf-8")


def test_run_records_alert_times_from_prometheus(tmp_path):
    copy_expected(tmp_path)
    aws = FakeAws()
    result = drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert result["run"] == "2026-12-17-disk-full-1"
    a = result["alerts"][A]
    assert a["pending"] == ts(20)
    assert a["firing"] == ts(80)          # activeAt + for 1m
    assert a["resolved"] == ts(170)       # end of the firing interval
    assert a["seconds"] == {"inject_to_firing": 75.0, "firing_to_mitigated": 70.0,
                            "mitigated_to_resolved": 20.0}
    assert result["within_max"] == {"detection": True, "resolve": True}
    assert result["health_after_cleanup"] is True
    assert result["detected"] and result["resolved_in_time"]
    steps = [c[2] for c in aws.calls if c[0] == "drill"]
    assert steps == ["inject", "cleanup", "verify"]

    written = json.loads((tmp_path / "results" / "2026-12-17-disk-full-1.json").read_text())
    assert written["alerts"] == result["alerts"]


def test_evidence_is_redacted_and_raw_stays_apart(tmp_path):
    copy_expected(tmp_path)
    drill.run_drill(FakeAws(), "disk-full", root=tmp_path, now=lambda: T0)
    run = "2026-12-17-disk-full-1"
    raw = "".join(f.read_text() for f in (tmp_path / "results" / "raw" / run).iterdir())
    assert ACCOUNT in raw
    evidence = tmp_path / "results" / "evidence" / run
    names = sorted(f.name for f in evidence.iterdir())
    assert "03-inject.jsonl" in names and "poll-firing.jsonl" in names
    text = "".join(f.read_text() for f in evidence.iterdir())
    assert ACCOUNT not in text and "<account-id>" in text
    assert ACCOUNT not in (tmp_path / "results" / f"{run}.json").read_text()


def test_run_stops_when_an_expected_alert_is_already_active(tmp_path):
    copy_expected(tmp_path)
    aws = FakeAws(alerts_seq=[alerts_out(-10, [WATCHDOG, firing(-200)])])
    with pytest.raises(drill.DrillError, match="already active: DrillFilesystemAlmostFull"):
        drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert not [c for c in aws.calls if c[0] == "drill"]


def test_run_waits_for_monitoring_to_come_up(tmp_path):
    # A fresh node: Prometheus is not evaluating yet (no Watchdog), then it is.
    copy_expected(tmp_path)
    rest = FakeAws().alerts_seq
    aws = FakeAws(alerts_seq=[alerts_out(-10, []), alerts_out(-9, [])] + rest)
    result = drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert result["detected"]
    assert [c for c in aws.calls if c == ("evidence", "alerts")]
    # the evidence file of "before" is the one that was clean
    before = (tmp_path / "results" / "raw" / result["run"] / "02-before-alerts.jsonl").read_text()
    assert "Watchdog" in before


def test_run_waits_until_the_alert_history_is_quiet(tmp_path):
    copy_expected(tmp_path)
    earlier = [{"alert": "AppHighErrorRate", "state": "firing", "intervals": [[ts(-800), ts(-700)]]}]
    rest = FakeAws().alerts_seq
    aws = FakeAws(alerts_seq=[alerts_out(-10, [WATCHDOG], earlier)] + rest)
    result = drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert result["detected"]
    # the first poll showed history; the evidence kept as "before" is the clean second one
    before = (tmp_path / "results" / "raw" / result["run"] / "02-before-alerts.jsonl").read_text()
    assert "AppHighErrorRate" not in before


PODS = ("app               app-55d66d5657-9xk2p      Running     false  4\n"
        "app               app-55d66d5657-2dgn6      Running     true   0\n"
        "app               loadgen-7f79b997d4-x768w  Running     true   0\n"
        "flux-system       helm-controller-f99686b7c-dstbd  Running  true  0")


class PodsAws(FakeAws):
    """The same script on a cluster whose pods section names two app pods."""

    def evidence(self, instance, profile, pod="none"):
        if profile == "cluster":
            self.calls.append(("evidence", "cluster"))
            return drill.Invocation("Success", 0, line("section", 0, name="pods", rc=0, text=PODS) + "\n")
        if profile == "pod":
            self.calls.append(("evidence", "pod", pod))
            return drill.Invocation("Success", 0, line("section", 0, name="status", rc=0,
                                                       text=f"phase=Running account {ACCOUNT}") + "\n")
        return super().evidence(instance, profile, pod)


def test_run_collects_a_whole_triage_round_while_the_fault_is_in_place(tmp_path):
    copy_expected(tmp_path)
    aws = PodsAws()
    result = drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    steps = [c[2] if c[0] == "drill" else " ".join(c[1:]) for c in aws.calls if c != ("evidence", "alerts")]
    assert steps == ["cluster", "inject",
                     "cluster", "changes", "node", "pod app-55d66d5657-2dgn6", "pod app-55d66d5657-9xk2p",
                     "cleanup", "verify", "cluster"]
    names = sorted(f.name for f in (tmp_path / "results" / "evidence" / result["run"]).iterdir())
    assert names == ["01-before-cluster.jsonl", "02-before-alerts.jsonl", "03-inject.jsonl",
                     "04-during-cluster.jsonl", "05-during-changes.jsonl", "06-during-node.jsonl",
                     "07-during-pod-1.jsonl", "08-during-pod-2.jsonl", "09-cleanup.jsonl", "10-verify.jsonl",
                     "11-after-alerts.jsonl", "12-after-cluster.jsonl", "poll-firing.jsonl", "poll-resolved.jsonl"]


def test_a_failed_profile_is_logged_and_the_run_goes_on(tmp_path, capsys):
    class ChangesFail(PodsAws):
        def evidence(self, instance, profile, pod="none"):
            if profile == "changes":
                self.calls.append(("evidence", "changes"))
                return drill.Invocation("Failed", 1, "")
            return super().evidence(instance, profile, pod)

    copy_expected(tmp_path)
    aws = ChangesFail()
    result = drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert "during-changes evidence failed (Failed, exit 1)" in capsys.readouterr().out
    assert result["within_max"] == {"detection": True, "resolve": True}
    assert [c[2] for c in aws.calls if c[0] == "drill"] == ["inject", "cleanup", "verify"]


@pytest.mark.parametrize("error", [drill.DrillError("aws ssm failed: connection reset"), KeyboardInterrupt()])
@pytest.mark.parametrize("where", ["inject", "changes"])
@pytest.mark.parametrize(("cleanup", "message"), [
    (0, "cleanup ran"),
    (1, "cleanup failed (exit 1): the fault may still be in place"),
    (drill.DrillError("aws ssm failed: no route"), "no route): the fault may still be in place"),
    (KeyboardInterrupt(), "cleanup failed (KeyboardInterrupt): the fault may still be in place"),
])
def test_an_error_from_the_inject_on_runs_the_cleanup(tmp_path, capsys, error, where, cleanup, message):
    class Breaks(PodsAws):
        def evidence(self, instance, profile, pod="none"):
            if profile == where:
                raise error
            return super().evidence(instance, profile, pod)

        def drill(self, instance, name, step):
            inv = super().drill(instance, name, step)
            if step == where:
                raise error
            if step == "cleanup" and cleanup != 0:
                if isinstance(cleanup, BaseException):
                    raise cleanup
                return drill.Invocation("Failed", cleanup, inv.stdout)
            return inv

    copy_expected(tmp_path)
    aws = Breaks()
    with pytest.raises(type(error)) as caught:
        drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert caught.value is error                                             # the first error, not the cleanup's
    assert [c[2] for c in aws.calls if c[0] == "drill"] == ["inject", "cleanup"]
    assert message in capsys.readouterr().out
    assert not (tmp_path / "results" / "evidence").exists()                  # nothing published


@pytest.mark.parametrize(("busy", "calls", "message"), [
    (2, 3, "cleanup ran"),                                                   # the inject ended meanwhile
    (99, drill.BUSY_TRIES, "cleanup failed (exit 4): the fault may still be in place"),
])
def test_the_cleanup_waits_for_an_inject_that_still_runs_on_the_node(tmp_path, capsys, busy, calls, message):
    class StillInjecting(FakeAws):
        left = busy

        def drill(self, instance, name, step):
            inv = super().drill(instance, name, step)
            if step == "inject":
                raise KeyboardInterrupt
            self.left -= 1
            return inv if self.left < 0 else drill.Invocation("Failed", 4, "")

    copy_expected(tmp_path)
    aws = StillInjecting()
    with pytest.raises(KeyboardInterrupt):
        drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert [c[2] for c in aws.calls if c[0] == "drill"] == ["inject"] + ["cleanup"] * calls
    assert message in capsys.readouterr().out
    assert "exit 4" in (ROOT / "node" / "drill.sh").read_text(encoding="utf-8")


QUIET = [WATCHDOG], []


def test_app_pods_are_the_pods_of_the_app_deployment_in_name_order():
    assert drill.app_pods(drill.parse_events(line("section", 0, name="pods", rc=0, text=PODS))) == \
        ["app-55d66d5657-2dgn6", "app-55d66d5657-9xk2p"]                     # not loadgen, whatever the state
    assert drill.app_pods(drill.parse_events(line("section", 0, name="nodes", rc=0, text=PODS))) == []


def test_snapshot_records_quiet_evidence_and_injects_nothing(tmp_path):
    aws = PodsAws(alerts_seq=[alerts_out(0, *QUIET), alerts_out(60, *QUIET)])
    run = drill.take_snapshot(aws, root=tmp_path, note="idle, right after boot", now=lambda: T0)
    assert run == "2026-12-17-healthy-1"
    assert not any(c[0] == "drill" for c in aws.calls)                     # nothing injected
    assert [c[2] for c in aws.calls if c[1] == "pod"] == ["app-55d66d5657-2dgn6", "app-55d66d5657-9xk2p"]
    out = tmp_path / "results" / "evidence" / run
    names = sorted(f.name for f in out.iterdir())
    assert names == ["01-before-alerts.jsonl", "02-cluster.jsonl", "03-changes.jsonl", "04-node.jsonl",
                     "05-pod-1.jsonl", "06-pod-2.jsonl", "07-after-alerts.jsonl", "snapshot.jsonl"]
    assert ACCOUNT not in "".join(f.read_text() for f in out.iterdir())    # redacted
    assert json.loads((out / "snapshot.jsonl").read_text())["note"] == "idle, right after boot"
    assert (tmp_path / "results" / "raw" / run).is_dir()
    assert not list((tmp_path / "results").glob("*.json"))                 # no results/<run>.json
    again = drill.take_snapshot(PodsAws(alerts_seq=[alerts_out(0, *QUIET), alerts_out(60, *QUIET)]),
                                root=tmp_path, now=lambda: T0)
    assert again == "2026-12-17-healthy-2"


def test_snapshot_waits_for_a_quiet_start(tmp_path):
    recent = [{"alert": A, "state": "firing", "intervals": [[ts(-60), ts(-10)]]}]
    aws = PodsAws(alerts_seq=[alerts_out(0, [WATCHDOG], recent), alerts_out(30, *QUIET),
                              alerts_out(60, *QUIET)])
    run = drill.take_snapshot(aws, root=tmp_path, now=lambda: T0)
    assert [c for c in aws.calls if c == ("evidence", "alerts")] == [("evidence", "alerts")] * 3
    before = (tmp_path / "results" / "evidence" / run / "01-before-alerts.jsonl").read_text()
    assert A not in before                                                   # the quiet one is kept


def test_snapshot_is_refused_when_an_alert_fires_meanwhile(tmp_path):
    aws = PodsAws(alerts_seq=[alerts_out(0, *QUIET), alerts_out(60, [WATCHDOG, pending(50)], [])])
    with pytest.raises(drill.DrillError, match="not a healthy snapshot"):
        drill.take_snapshot(aws, root=tmp_path, now=lambda: T0)
    assert not (tmp_path / "results" / "evidence").exists()                  # nothing published
    assert (tmp_path / "results" / "raw" / "2026-12-17-healthy-1").is_dir()  # kept for inspection


def test_snapshot_note_is_redacted_like_the_rest(tmp_path):
    aws = PodsAws(alerts_seq=[alerts_out(0, *QUIET), alerts_out(60, *QUIET)])
    run = drill.take_snapshot(aws, root=tmp_path, now=lambda: T0,
                              note=f"idle, mail someone@example.com, account {ACCOUNT}")
    published = (tmp_path / "results" / "evidence" / run / "snapshot.jsonl").read_text()
    assert "someone@example.com" not in published and ACCOUNT not in published
    assert "idle" in published


def test_snapshot_is_refused_when_an_evidence_call_fails(tmp_path):
    class NodeFails(PodsAws):
        def evidence(self, instance, profile, pod="none"):
            if profile == "node":
                self.calls.append(("evidence", "node"))
                return drill.Invocation("Failed", 1, line("error", 0, reason="boom") + "\n")
            return super().evidence(instance, profile, pod)

    aws = NodeFails(alerts_seq=[alerts_out(0, *QUIET), alerts_out(60, *QUIET)])
    with pytest.raises(drill.DrillError, match="node evidence failed"):
        drill.take_snapshot(aws, root=tmp_path, now=lambda: T0)
    assert not (tmp_path / "results" / "evidence").exists()
    assert ("evidence", "pod", "app-55d66d5657-2dgn6") not in aws.calls      # stopped at the node


def test_run_stops_when_a_poll_of_the_wait_fails(tmp_path):
    copy_expected(tmp_path)
    aws = FakeAws(alerts_seq=[alerts_out(-10, [])])
    aws.evidence = lambda instance, profile, pod="none": (
        drill.Invocation("Success", 0, aws.alerts_seq.pop(0)) if aws.alerts_seq
        else drill.Invocation("Failed", 1, ""))
    with pytest.raises(drill.DrillError, match="alerts evidence failed .Failed."):
        drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert not [c for c in aws.calls if c[0] == "drill"]


def test_run_gives_up_when_the_start_is_never_clean(tmp_path):
    copy_expected(tmp_path)
    earlier = [{"alert": "TargetDown", "state": "firing", "intervals": [[ts(-800), ts(-700)]]}]
    aws = FakeAws(alerts_seq=[alerts_out(-10, [WATCHDOG], earlier)] * 5)
    ticks = iter(range(0, 10_000, 600))
    with pytest.raises(drill.DrillError, match="not ready after .*TargetDown"):
        drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0, clock=lambda: next(ticks))
    assert not [c for c in aws.calls if c[0] == "drill"]


def test_failed_inject_runs_cleanup(tmp_path):
    copy_expected(tmp_path)
    aws = FakeAws(inject_code=1)
    with pytest.raises(drill.DrillError, match="inject failed"):
        drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert [c[2] for c in aws.calls if c[0] == "drill"] == ["inject", "cleanup"]


def test_detection_over_the_maximum_is_reported(tmp_path):
    copy_expected(tmp_path)
    late = 200  # pending at +200 s: firing at +260 s, max is 180 s after inject
    aws = FakeAws(alerts_seq=[
        alerts_out(-10, [WATCHDOG]),
        alerts_out(270, [WATCHDOG, firing(late)]),
        alerts_out(300, [WATCHDOG]),
        alerts_out(310, [WATCHDOG], [{"alert": A, "state": "firing", "intervals": [[ts(260), ts(170 + 140)]]}]),
    ])
    result = drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    assert result["alerts"][A]["seconds"]["inject_to_firing"] == 255.0
    assert result["within_max"]["detection"] is False


def test_next_run_id_counts_per_drill(tmp_path):
    (tmp_path / "2026-12-16-disk-full-1.json").write_text("{}")
    (tmp_path / "2026-12-17-disk-full-2.json").write_text("{}")
    (tmp_path / "2026-12-17-oom-kill-1.json").write_text("{}")
    assert drill.next_run_id(tmp_path, "disk-full", "2026-12-18", None) == "2026-12-18-disk-full-3"
    assert drill.next_run_id(tmp_path, "oom-kill", "2026-12-18", None) == "2026-12-18-oom-kill-2"
    assert drill.next_run_id(tmp_path, "bad-release", "2026-12-18", 5) == "2026-12-18-bad-release-5"
    (tmp_path / "2026-12-17-disk-full-visible-7.json").write_text("{}")
    assert drill.next_run_id(tmp_path, "disk-full", "2026-12-18", None) == "2026-12-18-disk-full-3"
    assert drill.next_run_id(tmp_path, "disk-full-visible", "2026-12-18", None) == "2026-12-18-disk-full-visible-8"


def test_the_number_of_a_stopped_run_is_not_used_again(tmp_path):
    """Its raw folder is still there, and polls are appended: a run of the same name would mix with it."""
    copy_expected(tmp_path)
    stopped = tmp_path / "results" / "raw" / "2026-12-17-disk-full-1" / "poll-firing.jsonl"
    stopped.parent.mkdir(parents=True)
    stopped.write_text("left over\n", encoding="utf-8")
    result = drill.run_drill(FakeAws(), "disk-full", root=tmp_path, now=lambda: T0)
    assert result["run"] == "2026-12-17-disk-full-2"
    aws = FakeAws()
    with pytest.raises(drill.DrillError, match="a run stopped there"):
        drill.run_drill(aws, "disk-full", root=tmp_path, run=1, now=lambda: T0)
    assert aws.calls == [] and stopped.read_text(encoding="utf-8") == "left over\n"


def test_every_rule_waits_for_one_minute():
    rules = (ROOT / "deploy" / "alerts" / "rules.yaml").read_text(encoding="utf-8")
    names = re.findall(r"- alert: (\w+)", rules)
    waits = re.findall(r"^\s+for: (\S+)$", rules, flags=re.M)
    assert names and waits == ["1m"] * len(names) and drill.FOR_SECONDS == 60
    for d in drill.DRILLS:
        expected = json.loads((ROOT / "drills" / d / "expected.json").read_text(encoding="utf-8"))
        assert set(expected["alerts"]) <= set(names)


def test_ssm_waits_for_the_invocation(monkeypatch):
    calls = []
    answers = iter([
        json.dumps({"Command": {"CommandId": "c-1"}}),
        drill.DrillError("aws ssm failed: InvocationDoesNotExist"),
        json.dumps({"Status": "InProgress"}),
        json.dumps({"Status": "Success", "ResponseCode": 0, "StandardOutputContent": line("end", 1) + "\n"}),
    ])

    def runner(cmd):
        calls.append(cmd)
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a

    aws = drill.Aws(profile="p", region="r", runner=runner, sleep=lambda _: None)
    inv = aws.drill("i-1", "oom-kill", "verify")
    assert inv.code == 0 and inv.events[0]["event"] == "end"
    send = calls[0]
    assert send[:3] == ["aws", "ssm", "send-command"]
    assert json.loads(send[send.index("--parameters") + 1]) == {"Drill": ["oom-kill"], "Step": ["verify"]}
    assert send[send.index("--document-name") + 1] == "project43-rl-drill"
    assert all(c[c.index("--profile") + 1] == "p" for c in calls)


def test_cli_errors_are_redacted():
    with pytest.raises(drill.DrillError) as err:
        drill.run([sys.executable, "-c",
                   f"import sys; sys.stderr.write('AccessDenied arn:aws:iam::{ACCOUNT}:user/x'); sys.exit(254)"])
    assert ACCOUNT not in str(err.value) and "<arn>" in str(err.value)


def test_check_denied(capsys):
    class Denied(FakeAws):
        def ssm(self, instance, document, params, timeout=660):
            assert document == "AWS-RunShellScript"
            raise drill.DrillError("aws ssm failed: An error occurred (AccessDeniedException)")

    assert drill.main(["check-denied"], aws=Denied()) == 0
    assert "denied, as it must be" in capsys.readouterr().out


def test_evidence_command_prints_redacted(capsys):
    assert drill.main(["evidence", "cluster"], aws=FakeAws()) == 0
    out = capsys.readouterr().out
    assert ACCOUNT not in out and "<account-id>" in out


@pytest.mark.parametrize("argv", [
    ["evidence", "cluster"],
    ["evidence", "pod", "--pod", "app-1"],
    ["--profile", "mine", "evidence", "alerts"],
    ["check-denied"],
])
def test_aws_profile_is_never_taken_from_the_subcommand(monkeypatch, argv):
    """The AWS CLI profile comes from --profile only, not from the evidence profile."""
    seen = []

    class Recording(FakeAws):
        def __init__(self, profile, region):
            super().__init__()
            seen.append(profile)

        def ssm(self, instance, document, params, timeout=660):
            raise drill.DrillError("AccessDeniedException")

    monkeypatch.setattr(drill, "Aws", Recording)
    drill.main(argv)
    assert seen == ["mine" if "mine" in argv else drill.PROFILE]


def test_missing_cli_is_a_clear_error():
    with pytest.raises(drill.DrillError, match="not found on PATH"):
        drill.run(["no-such-cli-rl-test", "x"])


def test_resolve_can_count_from_the_inject(tmp_path):
    """oom-kill: cleanup cannot speed recovery up, so its maximum counts from the inject."""
    copy_expected(tmp_path)
    f = tmp_path / "drills" / "disk-full" / "expected.json"
    e = json.loads(f.read_text(encoding="utf-8"))
    f.write_text(json.dumps(e | {"resolve_from": "injected"}), encoding="utf-8")
    result = drill.run_drill(FakeAws(), "disk-full", root=tmp_path, now=lambda: T0)
    # injected at +5 s, resolved at +170 s: 165 s from the inject is over the 90 s maximum,
    # although mitigated (+150 s) to resolved is only 20 s.
    assert result["alerts"][A]["seconds"]["mitigated_to_resolved"] == 20.0
    assert result["within_max"]["resolve"] is False
    assert result["expected"]["resolve_from"] == "injected"


def test_resolved_time_falls_back_to_the_polls(tmp_path):
    """The history section is cut to a byte budget; a missing interval comes from the polls."""
    copy_expected(tmp_path)
    seq = FakeAws().alerts_seq
    seq[-1] = alerts_out(180, [WATCHDOG], [])  # history without the drill's alert
    result = drill.run_drill(FakeAws(alerts_seq=seq), "disk-full", root=tmp_path, now=lambda: T0)
    a = result["alerts"][A]
    assert a["resolved"] == ts(175) and a["resolved_from"] == "polls"
    assert a["seconds"]["mitigated_to_resolved"] == 25.0
    assert result["within_max"]["resolve"] is True


def test_rebuild_redacts_again_and_recomputes(tmp_path, monkeypatch):
    copy_expected(tmp_path)
    drill.run_drill(FakeAws(), "disk-full", root=tmp_path, now=lambda: T0)
    run = "2026-12-17-disk-full-1"
    res = tmp_path / "results" / f"{run}.json"
    before = json.loads(res.read_text())
    res.write_text("{}")
    monkeypatch.setenv("RL_REDACT_LITERALS", "node Ready")
    [again] = drill.rebuild(root=tmp_path)
    assert again["alerts"] == before["alerts"] and json.loads(res.read_text())["run"] == run
    text = "".join(f.read_text() for f in (tmp_path / "results" / "evidence" / run).iterdir())
    assert "<redacted-literal>" in text and "node Ready" not in text
    with pytest.raises(drill.DrillError, match="not a run name"):
        drill.rebuild(root=tmp_path, runs=["nonsense"])


class KilledAws(FakeAws):
    """oom-kill style: the container died 40 s before the inject's `injected` event."""

    def drill(self, instance, name, step):
        inv = super().drill(instance, name, step)
        if step == "inject":
            inv = drill.Invocation(inv.status, inv.code, inv.stdout.replace(
                '"avail_pct": "3"', f'"avail_pct": "3", "killed_at": "{ts(-35)}"'))
        return inv


def edit_expected(root: Path, **kv) -> None:
    f = root / "drills" / "disk-full" / "expected.json"
    f.write_text(json.dumps(json.loads(f.read_text(encoding="utf-8")) | kv), encoding="utf-8")


def test_detection_can_count_from_the_kill(tmp_path):
    copy_expected(tmp_path)
    edit_expected(tmp_path, detect_from="killed", detection_seconds={"expected": 60, "max": 100})
    result = drill.run_drill(KilledAws(), "disk-full", root=tmp_path, now=lambda: T0)
    a = result["alerts"][A]
    # firing at +80 s: 75 s after `injected` (+5 s), but 115 s after the kill (-35 s).
    assert a["seconds"]["inject_to_firing"] == 75.0
    assert a["checked"]["to_firing"] == 115.0
    assert result["within_max"]["detection"] is False
    assert result["expected"]["detect_from"] == "killed"


def test_killed_falls_back_to_injected_without_a_kill_time(tmp_path):
    copy_expected(tmp_path)
    edit_expected(tmp_path, detect_from="killed", resolve_from="killed")
    a = drill.run_drill(FakeAws(), "disk-full", root=tmp_path, now=lambda: T0)["alerts"][A]
    assert a["checked"] == {"to_firing": 75.0, "to_resolved": 165.0}


def test_unknown_start_is_an_error(tmp_path):
    copy_expected(tmp_path)
    edit_expected(tmp_path, resolve_from="fixed")
    with pytest.raises(drill.DrillError, match="unknown start 'fixed'"):
        drill.run_drill(FakeAws(), "disk-full", root=tmp_path, now=lambda: T0)


def test_every_poll_records_how_long_it_took(tmp_path):
    copy_expected(tmp_path)
    ticks = iter(range(0, 10_000, 7))
    aws = FakeAws()
    drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0)
    raw = tmp_path / "results" / "raw" / "2026-12-17-disk-full-1"
    markers = [json.loads(x) for f in ("poll-firing.jsonl", "poll-resolved.jsonl")
               for x in (raw / f).read_text(encoding="utf-8").splitlines() if '"poll"' in x]
    assert [m["n"] for m in markers] == [1, 2, 1, 2]
    assert all(isinstance(m["seconds"], float) and m["seconds"] >= 0 for m in markers)
    # A slow poll is logged.
    rec = drill.Recorder(tmp_path / "r")
    seq = [alerts_out(30, [WATCHDOG, firing(20)])]
    drill.wait_alerts(FakeAws(alerts_seq=seq), "i", rec, "p", [A], True, 100, clock=lambda: next(ticks) * 10)
    m = json.loads((tmp_path / "r" / "p.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert m["seconds"] == 70.0


def test_hold_waits_after_the_alerts_fire_and_is_recorded(tmp_path):
    copy_expected(tmp_path)
    aws = FakeAws()
    calls = []

    def hold(max_seconds):
        # Cleanup has not run yet, and the alerts have fired.
        calls.append((max_seconds, [c for c in aws.calls if c[:1] == ("drill",)]))
        return 95.04

    result = drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0, hold=hold)
    assert calls == [(drill.HOLD_MAX_SECONDS, [("drill", "disk-full", "inject")])]
    assert result["held_seconds"] == 95.0
    # The hold is part of firing -> mitigated: that interval is now a person's response time.
    assert result["within_max"] == {"detection": True, "resolve": True}


def test_no_hold_means_no_held_seconds(tmp_path):
    copy_expected(tmp_path)
    assert drill.run_drill(FakeAws(), "disk-full", root=tmp_path, now=lambda: T0)["held_seconds"] is None


def test_hold_is_skipped_when_the_alerts_never_fired(tmp_path):
    copy_expected(tmp_path)
    seq = [alerts_out(-10, [WATCHDOG])] + [alerts_out(30 + i, [WATCHDOG]) for i in range(60)]
    seq += [alerts_out(900, [WATCHDOG], [])] * 3
    called = []
    aws = FakeAws(alerts_seq=seq)
    clock = iter(range(0, 100_000, 100))
    orig = drill.wait_alerts
    drill.wait_alerts = lambda *a, **k: orig(*a, **{**k, "clock": lambda: next(clock)})
    try:
        drill.run_drill(aws, "disk-full", root=tmp_path, now=lambda: T0, hold=lambda m: called.append(m) or 1.0)
    finally:
        drill.wait_alerts = orig
    assert called == []


def test_owner_hold_does_not_hold_on_a_stream_it_cannot_select():
    import io
    assert drill.owner_hold(5, stdin=io.StringIO("\n")) == 0.0


@pytest.mark.skipif(sys.platform == "win32", reason="select works on pipes only on POSIX")
def test_owner_hold_continues_on_enter_and_on_the_maximum():
    import os
    r, w = os.pipe()
    with os.fdopen(r) as rf:
        os.write(w, b"\n")
        assert drill.owner_hold(5, stdin=rf) < 1
        assert drill.owner_hold(0.2, stdin=rf) >= 0.2
    os.close(w)


def test_ctrl_c_during_the_hold_means_clean_up(monkeypatch=None):
    """The fault must not stay in place because the owner pressed Ctrl-C."""
    import select

    real = select.select

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    select.select = interrupted
    try:
        assert drill.owner_hold(5, stdin=object()) >= 0
    finally:
        select.select = real


@pytest.mark.skipif(sys.platform == "win32", reason="needs a pseudo-terminal")
def test_owner_hold_ignores_enter_typed_before_it_started():
    """An Enter pressed while the drill waited for the alerts (oom-kill-4 held 0 s) is dropped."""
    import os
    import pty

    master, slave = pty.openpty()
    try:
        with os.fdopen(slave, "r", closefd=False) as tty:
            os.write(master, b"\n")  # typed ahead
            time.sleep(0.1)
            assert drill.owner_hold(0.3, stdin=tty) >= 0.3
            import threading

            threading.Timer(0.3, os.write, (master, b"\n")).start()  # typed during the hold
            assert drill.owner_hold(5, stdin=tty) < 2
    finally:
        os.close(master)
        os.close(slave)
