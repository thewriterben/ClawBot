#!/usr/bin/env python3
"""What `kinematics.py` and `affordance.py` say to a question they cannot use.

A target with two numbers, or a pose for a joint that is not there, was once answered
as if nothing were wrong, and nobody could see that from the answer. So these tests
start the real programs and read what a person would: the exit code, the answer, and
the reason when there is no answer.

The robot is one 100 mm arm that turns about z, from x round to y. Its tool never
leaves z = 0, and every answer below can be worked out by hand.

    python tests/test_command_line.py
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = {"citation": "test fixture"}


def arm(attached_to="l1") -> dict:
    return {
        "robot_id": "t", "base_link": "base",
        "links": [{"link_id": "base", "source": SRC},
                  {"link_id": "l1", "mass_g": 0, "source": SRC}],
        "joints": [{"joint_id": "j1", "type": "revolute", "parent": "base", "child": "l1",
                    "axis": {"x": 0, "y": 0, "z": 1}, "source": SRC,
                    "limits": {"lower_rad": 0, "upper_rad": math.pi / 2, "effort_nm": 10,
                               "source": SRC}}],
        "tool": {"offset": {"xyz_mm": {"x": 100}}, "attached_to": attached_to,
                 "mass_g": 0, "source": SRC},
    }


def ask(robot: dict, script: str, *args: str) -> subprocess.CompletedProcess:
    """Start a copy of the script that finds this robot and no other in its `data/`."""
    with tempfile.TemporaryDirectory() as folder:
        shutil.copytree(ROOT / "scripts", Path(folder) / "scripts",
                        ignore=shutil.ignore_patterns("__pycache__"))
        robots = Path(folder) / "data" / "robots"
        robots.mkdir(parents=True)
        (robots / "t.json").write_text(json.dumps(robot), encoding="utf-8")
        return subprocess.run([sys.executable, str(Path(folder) / "scripts" / script), *args],
                              capture_output=True, text=True)


def refused(answer: subprocess.CompletedProcess, reason: str) -> bool:
    """The reason in one line, a failing exit code, and nothing that reads as an answer."""
    return (answer.returncode == 1 and not answer.stdout
            and reason in answer.stderr and len(answer.stderr.splitlines()) == 1)


def test_a_target_that_is_not_three_finite_numbers_is_refused():
    """`100,0` is not the point 100,0,0: whoever left out z never asked about z = 0."""
    for script, *command in (("kinematics.py", "reach", "t"), ("affordance.py", "t")):
        for target in ("100,0", "100", "100,0,0,999", "inf,0,0", "100,0,nan", "left", ""):
            answer = ask(arm(), script, *command, f"--target={target}")
            assert refused(answer, "--target is not three finite numbers"), (target, answer)


def test_a_pose_this_robot_cannot_be_put_in_is_refused():
    for command in ("fk", "hold"):
        for pose, reason in (
                ("j1=0.5,j9=1", "--pose names joint 'j9', which robot 't' does not have"),
                ("j1=nan", "--pose must map joint_id to a finite number, got NaN for 'j1'"),
                ("j1", "--pose is not numbers in the form j1=0.5,j2=-0.2: 'j1'")):
            answer = ask(arm(), "kinematics.py", command, "t", f"--pose={pose}")
            assert refused(answer, reason), (command, answer)


def test_a_tool_on_a_missing_link_is_incomplete_and_not_a_crash():
    """The question is fine and the record is not, so this is an answer: it names the tool."""
    for command in ("fk", "reach", "hold"):
        answer = ask(arm(attached_to="gone"), "kinematics.py", command, "t")
        assert (answer.returncode, answer.stderr) == (1, ""), (command, answer)
        verdict = json.loads(answer.stdout)
        assert (verdict["verdict"], verdict["missing"]) == ("incomplete", "tool")
        assert "'gone'" in verdict["detail"]


def test_a_question_that_can_be_used_is_answered():
    """The refusals above must cost nothing here. With no random samples, `reach` tries
    the two ends of the joint's travel, and those are the points 100,0,0 and 0,100,0."""
    def answered(code: int, script: str, *args: str) -> dict:
        answer = ask(arm(), script, *args)
        assert (answer.returncode, answer.stderr) == (code, ""), answer
        return json.loads(answer.stdout)

    assert answered(0, "kinematics.py", "fk", "t")["tool_mm"] == [100, 0, 0]
    turned = answered(0, "kinematics.py", "fk", "t", f"--pose=j1={math.pi / 2}")
    assert turned["tool_mm"] == [0, 100, 0]

    reach = ("kinematics.py", "reach", "t", "--samples=0")
    assert answered(0, *reach)["verdict"] == "sampled"
    assert answered(0, *reach, "--target=0,100,0")["verdict"] == "reachable"
    above = answered(1, *reach, "--target=0,100,50")
    assert (above["verdict"], above["nearest_sample_mm"]) == ("no-sample-reached-it", 50)

    can = answered(0, "affordance.py", "t", "--target=0,100,0", "--samples=0")
    assert can["verdict"] == "within-static-bound"


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"pass  {name}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL  {name} — {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
