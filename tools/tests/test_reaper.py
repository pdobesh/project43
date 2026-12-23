"""The nightly shutdown leaves a node alone that has just been started, and only such a node.

GitHub starts scheduled runs hours late. On 2026-12-23 the 02:00 run came at 07:57 UTC and stopped a
node that was 14 minutes old, in the middle of a drill. The step is run here with a stand-in for aws.
"""

import os
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

WORKFLOW = (Path(__file__).resolve().parents[2] / ".github" / "workflows" / "reaper.yml").read_text(encoding="utf-8")
STEPS = re.split(r"^      - ", WORKFLOW.split("    steps:\n", 1)[1], flags=re.M)[1:]
AGE = next(s for s in STEPS if s.startswith("name: leave a young node alone\n"))


def ago(**kv) -> str:
    return (datetime.now(UTC) - timedelta(**kv)).strftime("%Y-%m-%dT%H:%M:%S+00:00")


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="needs bash and GNU date")
@pytest.mark.parametrize(
    ("answer", "code", "left_alone"),
    [
        (ago(minutes=14), 0, True),
        (ago(hours=2, minutes=55), 0, True),
        (ago(hours=3, minutes=5), 0, False),
        (ago(days=1), 0, False),
        ("None", 0, False),            # no node
        ("", 0, False),
        ("not a time", 0, False),
        ("", 254, False),              # the AWS call failed: stop the node all the same
        (ago(minutes=14), 254, False),
    ],
)
def test_only_a_young_node_is_left_alone(tmp_path, answer, code, left_alone):
    script = re.sub(r"^          ", "", AGE.split("        run: |\n", 1)[1], flags=re.M)
    fake = tmp_path / "bin" / "aws"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\necho '{answer}'\nexit {code}\n", encoding="utf-8", newline="\n")
    fake.chmod(0o755)
    out, summary = tmp_path / "out", tmp_path / "summary"
    out.touch()
    summary.touch()
    env = {**os.environ, "PATH": f"{fake.parent}{os.pathsep}{os.environ['PATH']}",
           "GITHUB_OUTPUT": str(out), "GITHUB_STEP_SUMMARY": str(summary)}
    # The flags of "shell: bash" on GitHub.
    done = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], env=env, check=True,
                          capture_output=True, text=True)
    assert ("::warning::" in done.stdout) is (code != 0)  # without it a lost read right would go unnoticed
    assert (out.read_text() == "young=true\n") is left_alone
    assert ("left alone" in summary.read_text()) is left_alone


def test_the_check_is_for_scheduled_runs_and_every_later_step_obeys_it():
    assert "        if: github.event_name == 'schedule'\n" in AGE  # a manual run always stops the node
    later = STEPS[STEPS.index(AGE) + 1:]
    assert [s.split("\n", 1)[0] for s in later] == ["name: init", "name: apply node_enabled=false"]
    assert all("        if: steps.age.outputs.young != 'true'\n" in s for s in later)
