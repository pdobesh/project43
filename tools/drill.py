#!/usr/bin/env python3
"""Run one drill on the node through SSM and record when its alerts fired.

Usage (the owner, in WSL, with the operator profile from the bootstrap output):
    python3 tools/drill.py run <drill> [--run N]     # disk-full | oom-kill | bad-release | disk-full-visible | health-check-fail
    python3 tools/drill.py evidence <profile> [--pod NAME]   # one evidence profile
    python3 tools/drill.py snapshot [--note TEXT]    # evidence of a healthy, quiet cluster
    python3 tools/drill.py check-denied              # AWS-RunShellScript must be denied

`run`:
 1. evidence cluster and alerts before; stops if an expected alert is already active, and waits
    (up to 17 minutes) until Watchdog fires and the 15-minute alert history is empty
 2. drill <drill> inject: t_inject is the `injected` record's timestamp
 3. evidence alerts every 10 s until every expected alert fires (or a timeout); then, with the
    fault still in place, one round of what a triage reads: evidence cluster, changes, node and
    every app pod. An error or Ctrl-C in steps 2 and 3 runs the cleanup before the tool stops
 4. drill <drill> cleanup (t_mitigated), then verify (health after cleanup)
 5. evidence alerts every 10 s until the expected alerts are gone
 6. evidence alerts (with the 15-minute history) and cluster after
 7. raw outputs in results/raw/<run>/ (gitignored), tools/redact.py copies them to
    results/evidence/<run>/, and results/<run>.json is written from the redacted copies

`snapshot` injects nothing. It waits for the same quiet start as `run` (Watchdog firing, no other
alert in the 15-minute history), then takes the same round (cluster, changes, node, every app pod)
and alerts again afterwards. If anything fired meanwhile it is not a healthy snapshot: nothing is
published and the raw output stays in results/raw/<run>/. Otherwise tools/redact.py copies it to
results/evidence/<run>/ (<date>-healthy-<n>, no results/<run>.json: there is nothing to measure).
--note is kept in snapshot.jsonl: what the cluster was doing (Brief 10 wants five snapshots at
different load: right after boot, idle, after a drill, ...). It is published after redaction,
which is pattern-based: keep it to a short description of the load, nothing personal.

Alert times come from Prometheus, not from this tool's clock: pending is the alert's
activeAt, firing is activeAt + the rule's 1 minute, resolved is the end of the firing
interval in the ALERTS history (10 s steps), or the first poll without the alert when
the history section (cut to a byte budget) does not have it. `rebuild` redacts
results/raw again (for example with RL_REDACT_LITERALS set) and recomputes the results.

Uses the AWS CLI (no SDK), like tools/session.py: --profile (default
project43-rl-operator), region eu-north-1. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import redact  # noqa: E402

PROJECT = "project43"
REGION = "eu-north-1"
PROFILE = f"{PROJECT}-rl-operator"
DOC_DRILL = f"{PROJECT}-rl-drill"
DOC_EVIDENCE = f"{PROJECT}-rl-evidence"
DRILLS = ("disk-full", "oom-kill", "bad-release", "disk-full-visible", "health-check-fail")
PROFILES = ("cluster", "pod", "node", "alerts", "changes")
FOR_SECONDS = 60  # every rule in deploy/alerts has "for: 1m" (checked by a test)
POLL_SECONDS = 10
# The longest `--hold`: with the 15-minute alert history on the node, a run (detect, hold,
# resolve) has to end within it, or the first firing interval falls out of the history.
HOLD_MAX_SECONDS = 480
# Before the inject the evidence has to start from a monitored, quiet cluster: Watchdog firing
# (Prometheus is up and evaluating) and nothing else in the 15-minute alert history. On a fresh
# node the first minutes fail the first test; a drill started right after another one fails the
# second. Wait for both, a little longer than the history window.
READY_POLL_SECONDS = 30
READY_TIMEOUT_SECONDS = 17 * 60
BUSY, BUSY_TRIES = 4, 18  # node/drill.sh exits 4 while another drill step runs: wait about 4 minutes
POD_NAME = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")  # DNS-1123, as node/evidence.sh checks it
TERMINAL = {"Success", "Failed", "Cancelled", "TimedOut", "Cancelling", "Undeliverable", "Terminated",
            "DeliveryTimedOut", "ExecutionTimedOut"}


class DrillError(Exception):
    pass


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(t: datetime | None) -> str | None:
    return None if t is None else t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_ts(s: str | None) -> datetime | None:
    if not s or s == "?":
        return None
    s = s.strip().replace("Z", "+00:00")
    # Prometheus gives nanoseconds; datetime takes at most microseconds.
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)
    return datetime.fromisoformat(s).astimezone(UTC)


def log(msg: str) -> None:
    print(f"{iso(utc_now())} {redact.redact(msg)[0]}", flush=True)


def run(cmd: list[str]) -> str:
    """Run a command, return stdout; errors are redacted (AWS errors name the account)."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        raise DrillError(f"{cmd[0]} not found on PATH: run this in the WSL distribution with the AWS CLI") from None
    if result.returncode != 0:
        msg = result.stderr.strip() or result.stdout.strip()
        raise DrillError(redact.redact(f"{cmd[0]} {' '.join(cmd[1:3])} failed: {msg}")[0])
    return result.stdout


# ---------------------------------------------------------------- SSM


@dataclass
class Invocation:
    status: str
    code: int
    stdout: str
    stderr: str = ""

    @property
    def events(self) -> list[dict]:
        return parse_events(self.stdout)


class Aws:
    def __init__(self, profile: str = PROFILE, region: str = REGION, runner=run, sleep=time.sleep):
        self.profile, self.region, self.runner, self.sleep = profile, region, runner, sleep

    def _aws(self, *args: str) -> dict:
        out = self.runner(["aws", *args, "--profile", self.profile, "--region", self.region, "--output", "json"])
        return json.loads(out or "{}")

    def instance(self) -> str:
        data = self._aws("ec2", "describe-instances", "--filters",
                         f"Name=tag:Project,Values={PROJECT}", "Name=instance-state-name,Values=running")
        ids = [i["InstanceId"] for r in data.get("Reservations", []) for i in r.get("Instances", [])]
        if len(ids) != 1:
            raise DrillError(f"expected one running node, found {len(ids)}: start a session first")
        return ids[0]

    def ssm(self, instance: str, document: str, params: dict[str, str], timeout: float = 660) -> Invocation:
        data = self._aws("ssm", "send-command", "--instance-ids", instance, "--document-name", document,
                         "--parameters", json.dumps({k: [v] for k, v in params.items()}))
        command = data["Command"]["CommandId"]
        deadline = time.monotonic() + timeout
        while True:
            self.sleep(2)
            try:
                inv = self._aws("ssm", "get-command-invocation", "--command-id", command, "--instance-id", instance)
            except DrillError as e:
                if "InvocationDoesNotExist" not in str(e) or time.monotonic() > deadline:
                    raise
                continue
            status = inv.get("StatusDetails") or inv.get("Status", "")
            if inv.get("Status") in TERMINAL or status in TERMINAL:
                return Invocation(inv.get("Status", status), int(inv.get("ResponseCode", -1)),
                                  inv.get("StandardOutputContent", ""), inv.get("StandardErrorContent", ""))
            if time.monotonic() > deadline:
                raise DrillError(f"{document} {params} still {status} after {timeout:.0f} s")

    def drill(self, instance: str, drill: str, step: str) -> Invocation:
        return self.ssm(instance, DOC_DRILL, {"Drill": drill, "Step": step})

    def evidence(self, instance: str, profile: str, pod: str = "none") -> Invocation:
        return self.ssm(instance, DOC_EVIDENCE, {"Profile": profile, "Pod": pod}, timeout=180)


# ---------------------------------------------------------------- parsing


def parse_events(text: str) -> list[dict]:
    events = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return events


def first(events: list[dict], name: str) -> dict | None:
    return next((e for e in events if e.get("event") == name), None)


def section_lines(events: list[dict], name: str) -> list[dict]:
    """The JSON lines inside every section <name> (the alerts profile's active, history)."""
    return [x for e in events if e.get("event") == "section" and e.get("name") == name
            for x in parse_events(e.get("text", ""))]


def active(events: list[dict]) -> list[dict]:
    return section_lines(events, "active")


@dataclass
class AlertTimes:
    pending: datetime | None = None
    firing: datetime | None = None
    resolved: datetime | None = None
    resolved_from: str | None = None  # "history" (Prometheus) or "polls" (first poll without it)


def snapshots(events: list[dict]) -> list[tuple[datetime, set[str]]]:
    """Each poll's time and the alerts active in it, in order."""
    return [(parse_ts(e.get("ts")), {a.get("alert") for a in parse_events(e.get("text", ""))})
            for e in events if e.get("event") == "section" and e.get("name") == "active" and e.get("ts")]


def gone_in_polls(snaps: list[tuple[datetime, set[str]]], alert: str, after: datetime) -> datetime | None:
    """The first poll after `after` without the alert: an upper bound of its resolve time
    (the polls are 10 to 20 s apart). Used when the history section has no interval."""
    return next((ts for ts, names in snaps if ts and ts > after and alert not in names), None)


def pending_since(polls: list[dict], alerts: list[str], not_before: datetime) -> dict[str, datetime]:
    """Earliest activeAt per expected alert, from the polls, at or after not_before."""
    found: dict[str, datetime] = {}
    for a in polls:
        t = parse_ts(a.get("since"))
        if a.get("alert") in alerts and t and t >= not_before:
            found[a["alert"]] = min(t, found.get(a["alert"], t))
    return found


def firing_end(history: list[dict], alert: str, after: datetime) -> datetime | None:
    """End of the last firing interval of an alert that started at or after `after`."""
    ends = [parse_ts(iv[1]) for h in history if h.get("alert") == alert and h.get("state") == "firing"
            for iv in h.get("intervals", []) if parse_ts(iv[0]) and parse_ts(iv[0]) >= after]
    return max(ends) if ends else None


def alert_times(alerts: list[str], polls: list[dict], seen_firing: set[str], history: list[dict],
                not_before: datetime, snaps: list[tuple[datetime, set[str]]] | None = None
                ) -> dict[str, AlertTimes]:
    since = pending_since(polls, alerts, not_before)
    out = {}
    for a in alerts:
        t = AlertTimes(pending=since.get(a))
        if t.pending and a in seen_firing:
            t.firing = t.pending + timedelta(seconds=FOR_SECONDS)
            t.resolved = firing_end(history, a, t.pending)
            if t.resolved:
                t.resolved_from = "history"
            else:
                # The history section is cut to a byte budget and may miss the alert.
                t.resolved = gone_in_polls(snaps or [], a, t.firing)
                t.resolved_from = "polls" if t.resolved else None
        out[a] = t
    return out


def seconds(a: datetime | None, b: datetime | None) -> float | None:
    return None if a is None or b is None else round((b - a).total_seconds(), 1)


# ---------------------------------------------------------------- one run


def next_run_id(results: Path, drill: str, today: str, run: int | None) -> str:
    """A stopped run leaves results/raw/<run> without a result. Its number is not used again: the
    polls of the next run would be appended to its files."""
    if run is None:
        names = [p.stem for p in results.glob("*.json")] + [p.name for p in results.glob("raw/*")]
        found = (re.fullmatch(rf"\d{{4}}-\d\d-\d\d-{re.escape(drill)}-(\d+)", n) for n in names)
        run = 1 + max((int(m[1]) for m in found if m), default=0)
    return f"{today}-{drill}-{run}"


@dataclass
class Recorder:
    raw: Path
    n: int = 0
    files: list[Path] = field(default_factory=list)

    def save(self, name: str, inv: Invocation) -> None:
        self.n += 1
        self.raw.mkdir(parents=True, exist_ok=True)
        f = self.raw / f"{self.n:02d}-{name}.jsonl"
        f.write_text(inv.stdout if inv.stdout.endswith("\n") or not inv.stdout else inv.stdout + "\n",
                     encoding="utf-8", newline="\n")
        if inv.stderr.strip():
            (self.raw / f"{self.n:02d}-{name}.stderr.txt").write_text(inv.stderr, encoding="utf-8", newline="\n")
        self.files.append(f)

    def note(self, name: str, event: dict) -> None:
        """One event of the tool's own (not SSM output) as <name>.jsonl."""
        self.raw.mkdir(parents=True, exist_ok=True)
        (self.raw / f"{name}.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8", newline="\n")

    def append(self, name: str, inv: Invocation, poll: int, took: float | None = None) -> None:
        """One poll: a marker with its number and how long the SSM call took, then its output."""
        self.raw.mkdir(parents=True, exist_ok=True)
        f = self.raw / f"{name}.jsonl"
        marker = {"event": "poll", "n": poll} | ({} if took is None else {"seconds": round(took, 1)})
        with f.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(marker) + "\n" + inv.stdout.rstrip("\n") + "\n")


def not_ready(events: list[dict]) -> str | None:
    """Why the alerts evidence is not a clean start, or None when it is."""
    if not any(a.get("alert") == "Watchdog" for a in active(events)):
        return "Watchdog is not firing (monitoring is not up yet)"
    recent = sorted({h["alert"] for h in section_lines(events, "history")
                     if h.get("alert") and h["alert"] != "Watchdog"})
    if recent:
        return f"the 15-minute alert history still has {', '.join(recent)}"
    return None


def wait_ready(aws: Aws, inst: str, before: Invocation, clock=time.monotonic,
               timeout: float = READY_TIMEOUT_SECONDS) -> Invocation:
    """Poll the alerts profile until not_ready() is None; return that evidence (the new 'before')."""
    deadline = clock() + timeout
    reason = not_ready(before.events)
    if reason:
        log(f"waiting for a clean start: {reason}")
    while reason:
        if clock() > deadline:
            raise DrillError(f"not ready after {timeout:.0f} s: {reason}")
        aws.sleep(READY_POLL_SECONDS)
        before = aws.evidence(inst, "alerts")
        if before.status != "Success":  # a failed poll says nothing about the cluster: stop now
            raise DrillError(f"alerts evidence failed ({before.status}) while waiting for a clean start")
        reason = not_ready(before.events)
    return before


def wait_alerts(aws: Aws, inst: str, rec: Recorder, name: str, alerts: list[str], until_firing: bool,
                timeout: float, clock=time.monotonic) -> tuple[list[dict], set[str], bool]:
    """Poll the alerts profile. until_firing: all alerts firing; else: none of them active."""
    polls: list[dict] = []
    seen_firing: set[str] = set()
    deadline = clock() + timeout
    n = 0
    while True:
        n += 1
        began = clock()
        inv = aws.evidence(inst, "alerts")
        took = clock() - began
        rec.append(name, inv, n, took)
        if took > 2 * POLL_SECONDS:
            log(f"poll {n} took {took:.0f} s")
        now = active(inv.events)
        polls += now
        states = {a["alert"]: a.get("state") for a in now if a.get("alert") in alerts}
        seen_firing |= {a for a, s in states.items() if s == "firing"}
        if until_firing and seen_firing >= set(alerts):
            return polls, seen_firing, True
        if not until_firing and not states:
            return polls, seen_firing, True
        if clock() > deadline:
            return polls, seen_firing, False
        aws.sleep(POLL_SECONDS)


def _discard_typed_ahead(stdin) -> None:
    """Drop what was typed into a terminal before now; nothing to do for a pipe or a file."""
    try:
        import termios

        termios.tcflush(stdin.fileno(), termios.TCIFLUSH)
    except (ImportError, OSError, ValueError, AttributeError):
        pass
    except Exception:  # termios.error: stdin is not a terminal
        pass


def owner_hold(max_seconds: float, stdin=None, clock=time.monotonic) -> float:
    """Leave the fault in place while the owner follows the runbook; Enter (or the maximum)
    continues with cleanup. Returns the seconds held."""
    import select

    stdin = stdin or sys.stdin
    log(f"alerts are firing. Follow the runbook now; press Enter to clean up (at most "
        f"{max_seconds / 60:.0f} minutes)")
    _discard_typed_ahead(stdin)  # Enter pressed while the drill was waiting must not end the hold
    began = clock()
    try:
        ready, _, _ = select.select([stdin], [], [], max_seconds)
    except (OSError, ValueError):  # stdin is not a selectable stream: do not hold
        return 0.0
    except KeyboardInterrupt:  # Ctrl-C while the fault is in place: clean up, do not leave it
        log("interrupted: cleaning up")
        return clock() - began
    if ready:
        stdin.readline()
    else:
        log("hold time is up")
    return clock() - began


def clean_up_early(aws: Aws, inst: str, drill: str, rec: Recorder) -> None:
    """The cleanup of a run that stops before its normal end. It never raises, so that the caller
    reports the first error, and it says so when the fault may still be in place."""
    log(f"stopped early: {drill} cleanup")
    try:
        for _ in range(BUSY_TRIES):  # an inject interrupted here still runs on the node, up to 2 minutes
            cln = aws.drill(inst, drill, "cleanup")
            if cln.code != BUSY:
                break
            aws.sleep(POLL_SECONDS)
        rec.save("cleanup", cln)
        problem = "" if cln.code == 0 else f"exit {cln.code}"
    except (Exception, KeyboardInterrupt) as e:  # a second Ctrl-C too
        problem = str(e) or type(e).__name__
    log(f"cleanup failed ({problem}): the fault may still be in place" if problem else "cleanup ran")


def run_drill(aws: Aws, drill: str, root: Path = ROOT, run: int | None = None, now=utc_now,
              hold=None, clock=time.monotonic) -> dict:
    """hold: called once the alerts fire, with the longest wait allowed; it returns the
    seconds it waited (the owner follows the runbook meanwhile)."""
    expected = json.loads((root / "drills" / drill / "expected.json").read_text(encoding="utf-8"))
    alerts: list[str] = expected["alerts"]
    results = root / "results"
    run_id = next_run_id(results, drill, now().strftime("%Y-%m-%d"), run)
    if (results / f"{run_id}.json").exists():
        raise DrillError(f"results/{run_id}.json exists: choose another --run")
    if (results / "raw" / run_id).exists():
        raise DrillError(f"results/raw/{run_id} exists, a run stopped there: choose another --run")
    rec = Recorder(results / "raw" / run_id)
    inst = aws.instance()
    log(f"{run_id}: node found, evidence before")

    rec.save("before-cluster", aws.evidence(inst, "cluster"))
    before = aws.evidence(inst, "alerts")
    busy = sorted({a["alert"] for a in active(before.events) if a.get("alert") in alerts})
    if busy:
        raise DrillError(f"already active: {', '.join(busy)}; wait until it resolves")
    before = wait_ready(aws, inst, before, clock)
    rec.save("before-alerts", before)

    def kept(name: str, inv: Invocation) -> None:
        """Save one profile; a failed one leaves a gap in the evidence, but the cleanup comes first."""
        rec.save(name, inv)
        if inv.status != "Success" or inv.code != 0:
            log(f"{name} evidence failed ({inv.status}, exit {inv.code})")

    detect_timeout = 2 * expected["detection_seconds"]["max"] + 60
    try:
        log(f"{drill} inject")
        inj = aws.drill(inst, drill, "inject")
        rec.save("inject", inj)
        if inj.code != 0:
            raise DrillError(f"inject failed (exit {inj.code}); see {rec.raw}")
        start = parse_ts((first(inj.events, "inject_start") or first(inj.events, "injected") or {}).get("ts"))
        t_inject = parse_ts((first(inj.events, "injected") or {}).get("ts"))
        log(f"injected at {iso(t_inject)}; waiting for {', '.join(alerts)}")

        _, seen, fired = wait_alerts(aws, inst, rec, "poll-firing", alerts, True, detect_timeout)
        log("all expected alerts firing" if fired else f"timeout: only {sorted(seen) or 'none'} fired")

        # The fault is still in place: this is the evidence a triage would read, and it is where
        # the signal that separates a confuser from its look-alike lives (du and lsof for the disk,
        # the pod's last state and events for the restarts, the Service's target port for the release).
        triage_evidence(aws, inst, kept, "during-")

        if hold and fired:
            began = now()
            held = hold(HOLD_MAX_SECONDS)
            rec.note("hold", {"ts": iso(began), "event": "hold", "seconds": round(held, 1)})
            log(f"held {held:.0f} s before cleanup")
    except BaseException:  # a failed inject, a failed AWS call or Ctrl-C: do not leave the fault in place
        clean_up_early(aws, inst, drill, rec)
        raise

    log(f"{drill} cleanup")
    cln = aws.drill(inst, drill, "cleanup")
    rec.save("cleanup", cln)
    ver = aws.drill(inst, drill, "verify")
    rec.save("verify", ver)
    health = first(ver.events, "health") or {}
    log(f"health after cleanup: {health.get('ok')} (leftovers: {health.get('leftovers')})")

    resolve_timeout = 2 * expected["resolve_seconds"]["max"] + 120
    _, _, gone = wait_alerts(aws, inst, rec, "poll-resolved", alerts, False, resolve_timeout)
    log("alerts resolved" if gone else "timeout: alerts still active")
    rec.save("after-alerts", aws.evidence(inst, "alerts"))
    rec.save("after-cluster", aws.evidence(inst, "cluster"))

    evidence_dir = results / "evidence" / run_id
    redact.main([str(rec.raw), "--out", str(evidence_dir)])
    result = build_result(run_id, drill, expected, evidence_dir, start)
    (results / f"{run_id}.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    log(f"results/{run_id}.json written")
    return result


def app_pods(events: list[dict]) -> list[str]:
    """Every pod of the app deployment, in name order, from the cluster profile's pods section."""
    rows = [row.split() for e in events if e.get("event") == "section" and e.get("name") == "pods"
            for row in e.get("text", "").splitlines()]
    return sorted({p[1] for p in rows if len(p) >= 2 and p[0] == "app" and p[1].startswith("app-")
                   and POD_NAME.fullmatch(p[1])})


def triage_evidence(aws: Aws, inst: str, take, prefix: str = "") -> None:
    """One round of what a triage reads: the cluster, the recent changes, the node and every app
    pod. The same profiles for every drill and every snapshot, so that the set of files never tells
    one kind of incident from another. take(name, invocation) keeps each profile."""
    cluster = aws.evidence(inst, "cluster")
    take(f"{prefix}cluster", cluster)
    for profile in ("changes", "node"):
        take(f"{prefix}{profile}", aws.evidence(inst, profile))
    pods = app_pods(cluster.events)
    if not pods:
        log("no app pod in the cluster profile: no pod evidence")
    for n, pod in enumerate(pods, 1):
        take(f"{prefix}pod-{n}", aws.evidence(inst, "pod", pod))


def next_snapshot_id(results: Path, today: str) -> str:
    names = [p.name for d in ("raw", "evidence") if (results / d).is_dir() for p in (results / d).iterdir()]
    done = [int(n.rsplit("-", 1)[1]) for n in names if re.fullmatch(r"\d{4}-\d\d-\d\d-healthy-\d+", n)]
    return f"{today}-healthy-{1 + max(done, default=0)}"


def take_snapshot(aws: Aws, root: Path = ROOT, note: str = "", now=utc_now, clock=time.monotonic) -> str:
    """Evidence of a healthy, quiet cluster; returns the run name. Nothing is injected."""
    results = root / "results"
    run_id = next_snapshot_id(results, now().strftime("%Y-%m-%d"))
    rec = Recorder(results / "raw" / run_id)
    inst = aws.instance()
    log(f"{run_id}: node found")
    rec.save("before-alerts", wait_ready(aws, inst, aws.evidence(inst, "alerts"), clock))
    rec.note("snapshot", {"ts": iso(now()), "event": "snapshot", "run": run_id, "note": note})

    def taken(name: str, inv: Invocation) -> None:
        """Save one profile; a failed call is no evidence of a healthy cluster."""
        rec.save(name, inv)
        if inv.status != "Success" or inv.code != 0:
            raise DrillError(f"{name} evidence failed ({inv.status}, exit {inv.code}); "
                             f"nothing published, raw output in {rec.raw}")

    triage_evidence(aws, inst, taken)
    after = aws.evidence(inst, "alerts")
    rec.save("after-alerts", after)
    loud = sorted({a["alert"] for a in active(after.events) if a.get("alert") and a["alert"] != "Watchdog"})
    reason = f"{', '.join(loud)} is active" if loud else not_ready(after.events)
    if reason:
        raise DrillError(f"not a healthy snapshot: {reason}; nothing published, raw output in {rec.raw}")
    evidence_dir = results / "evidence" / run_id
    redact.main([str(rec.raw), "--out", str(evidence_dir)])
    log(f"results/evidence/{run_id}/ written")
    return run_id


def rebuild(root: Path = ROOT, runs: list[str] | None = None) -> list[dict]:
    """Redact results/raw/<run> again (with today's RL_REDACT_LITERALS) and recompute
    results/<run>.json from the evidence. Needs no AWS access."""
    results = root / "results"
    names = runs or sorted(p.stem for p in results.glob("*.json"))
    out = []
    for run_id in names:
        drill = next((d for d in DRILLS if re.fullmatch(rf"\d{{4}}-\d\d-\d\d-{d}-\d+", run_id)), None)
        if drill is None:
            raise DrillError(f"{run_id}: not a run name (<date>-<drill>-<n>)")
        evidence = results / "evidence" / run_id
        raw = results / "raw" / run_id
        if raw.is_dir():
            redact.main([str(raw), "--out", str(evidence)])
        elif not evidence.is_dir():
            raise DrillError(f"{run_id}: neither results/raw nor results/evidence exists")
        expected = json.loads((root / "drills" / drill / "expected.json").read_text(encoding="utf-8"))
        result = build_result(run_id, drill, expected, evidence, None)
        (results / f"{run_id}.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8",
                                                newline="\n")
        log(f"results/{run_id}.json rebuilt: {json.dumps(result['within_max'])}")
        out.append(result)
    return out


def read_events(path: Path) -> list[dict]:
    return parse_events(path.read_text(encoding="utf-8")) if path.exists() else []


def build_result(run_id: str, drill: str, expected: dict, evidence: Path, start: datetime | None) -> dict:
    """The result, from the redacted evidence only."""
    def ev(suffix: str) -> list[dict]:
        return [e for f in sorted(evidence.glob(f"*{suffix}.jsonl")) for e in read_events(f)]

    inj, cln, ver = ev("-inject"), ev("-cleanup"), ev("-verify")
    firing_events = read_events(evidence / "poll-firing.jsonl")
    resolved_events = read_events(evidence / "poll-resolved.jsonl")
    polls = section_lines(firing_events, "active")
    polls_after = section_lines(resolved_events, "active")
    seen = {a["alert"] for a in polls if a.get("state") == "firing"}
    history = section_lines(ev("-after-alerts"), "history")
    snaps = snapshots(firing_events) + snapshots(resolved_events)
    last = snapshots(resolved_events)[-1:]

    if start is None:
        start = parse_ts((first(inj, "inject_start") or first(inj, "injected") or {}).get("ts"))
    t_inject = parse_ts((first(inj, "injected") or {}).get("ts"))
    mitigated = first(cln, "mitigated") or first(cln, "cleaned") or {}
    t_mitigated = parse_ts(mitigated.get("ts"))
    not_before = (start or t_inject or datetime.min.replace(tzinfo=UTC)) - timedelta(seconds=FOR_SECONDS)
    times = alert_times(expected["alerts"], polls + polls_after, seen, history, not_before, snaps)

    injected = first(inj, "injected") or {}
    # The maxima count from the moment expected.json names: "injected" (the inject's last
    # event), "killed" (oom-kill: the container's termination, before the kubelet's
    # restart back-off) or, for resolving, "mitigated" (the default).
    starts = {"injected": t_inject, "killed": parse_ts(injected.get("killed_at")) or t_inject,
              "mitigated": t_mitigated}
    detect_from = expected.get("detect_from", "injected")
    resolve_from = expected.get("resolve_from", "mitigated")
    for k in (detect_from, resolve_from):
        if k not in starts:
            raise DrillError(f"expected.json: unknown start {k!r} (one of {', '.join(starts)})")
    per_alert = {}
    ok_detect = ok_resolve = True
    for a, t in times.items():
        s = {
            "inject_to_firing": seconds(t_inject, t.firing),
            "firing_to_mitigated": seconds(t.firing, t_mitigated),
            "mitigated_to_resolved": seconds(t_mitigated, t.resolved),
        }
        checked = {"to_firing": seconds(starts[detect_from], t.firing),
                   "to_resolved": seconds(starts[resolve_from], t.resolved)}
        per_alert[a] = {"pending": iso(t.pending), "firing": iso(t.firing), "resolved": iso(t.resolved),
                        "resolved_from": t.resolved_from, "seconds": s, "checked": checked}
        if checked["to_firing"] is None or checked["to_firing"] > expected["detection_seconds"]["max"]:
            ok_detect = False
        if checked["to_resolved"] is None or checked["to_resolved"] > expected["resolve_seconds"]["max"]:
            ok_resolve = False
    health = first(ver, "health") or {}
    return {
        "schema": 1,
        "run": run_id,
        "drill": drill,
        "t_inject": iso(t_inject),
        "killed_at": injected.get("killed_at"),
        "t_mitigated": iso(t_mitigated),
        "mitigated_by": mitigated.get("event"),
        "alerts": per_alert,
        "expected": {k: expected[k] for k in ("detection_seconds", "resolve_seconds")}
        | {"detect_from": detect_from, "resolve_from": resolve_from},
        "within_max": {"detection": ok_detect, "resolve": ok_resolve},
        "detected": set(expected["alerts"]) <= seen,
        "resolved_in_time": bool(last) and not (last[0][1] & set(expected["alerts"])),
        "held_seconds": (read_events(evidence / "hold.jsonl") or [{}])[0].get("seconds"),
        "health_after_cleanup": health.get("ok") == "true",
        "leftovers_after_cleanup": health.get("leftovers"),
        "evidence": f"results/evidence/{run_id}/",
    }


# ---------------------------------------------------------------- main


def main(argv: list[str] | None = None, aws: Aws | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--profile", default=PROFILE)
    ap.add_argument("--region", default=REGION)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run one drill and record its result")
    r.add_argument("drill", choices=DRILLS)
    r.add_argument("--run", type=int, help="run number (default: next free for this drill)")
    r.add_argument("--hold", action="store_true",
                   help="once the alerts fire, wait for Enter (at most 8 minutes) before cleanup, "
                        "to follow the runbook by hand")
    e = sub.add_parser("evidence", help="print one evidence profile (redacted)")
    # dest differs from --profile (the AWS profile), which it would overwrite.
    e.add_argument("evidence_profile", metavar="profile", choices=PROFILES)
    e.add_argument("--pod", default="none")
    s = sub.add_parser("snapshot", help="record evidence of a healthy, quiet cluster (injects nothing)")
    s.add_argument("--note", default="",
                   help="what the cluster is doing; PUBLISHED with the evidence (redacted by pattern "
                        "only): a short description of the load, nothing personal")
    sub.add_parser("check-denied", help="AWS-RunShellScript must be denied for this profile")
    b = sub.add_parser("rebuild", help="redact raw output again and recompute results (no AWS)")
    b.add_argument("runs", nargs="*", help="run names (default: every results/*.json)")
    args = ap.parse_args(argv)
    if args.cmd == "rebuild":
        try:
            rebuild(runs=args.runs)
            return 0
        except DrillError as err:
            log(f"error: {err}")
            return 2
    aws = aws or Aws(args.profile, args.region)
    try:
        if args.cmd == "run":
            result = run_drill(aws, args.drill, run=args.run, hold=owner_hold if args.hold else None)
            print(json.dumps(result["within_max"] | {"health_after_cleanup": result["health_after_cleanup"]}))
            ok = all(result["within_max"].values()) and result["health_after_cleanup"]
            return 0 if ok else 1
        if args.cmd == "snapshot":
            print(take_snapshot(aws, note=args.note))
            return 0
        inst = aws.instance()
        if args.cmd == "evidence":
            inv = aws.evidence(inst, args.evidence_profile, args.pod)
            print(redact.redact(inv.stdout)[0], end="")
            return 0 if inv.code == 0 else 1
        try:
            aws.ssm(inst, "AWS-RunShellScript", {"commands": "true"}, timeout=60)
        except DrillError as err:
            if "AccessDenied" in str(err):
                log("AWS-RunShellScript: denied, as it must be")
                return 0
            raise
        log("AWS-RunShellScript was allowed: the operator role is too broad")
        return 1
    except DrillError as err:
        log(f"error: {err}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
