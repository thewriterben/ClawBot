#!/usr/bin/env python3
"""What the programs a person asks say to a question they cannot use.

A target with two numbers, a pose for a joint that is not there, or the assembly of
another robot was once answered as if nothing were wrong, and nobody could see that
from the answer. So these tests start the real programs and read what a person would:
the exit code, the answer, and the reason when there is no answer.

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
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = {"citation": "test fixture"}
# Every question that needs to know where the parts of the robot are.
ASKED = (("kinematics.py", "fk", "t"), ("kinematics.py", "reach", "t"),
         ("kinematics.py", "hold", "t"), ("affordance.py", "t", "--target=100,0,0"))


def arm(attached_to="l1") -> dict:
    made = {"make": {"size_mm": {"x": 10, "y": 20, "z": 30}, "material": "petg"}, "source": SRC}
    return {
        "schema_version": 0, "robot_id": "t", "kind": "arm", "base_link": "base",
        "source": SRC,
        "links": [{"link_id": "base", **made}, {"link_id": "l1", "mass_g": 0, **made}],
        "joints": [{"joint_id": "j1", "type": "revolute", "parent": "base", "child": "l1",
                    "origin": {}, "axis": {"x": 0, "y": 0, "z": 1}, "source": SRC,
                    "limits": {"lower_rad": 0, "upper_rad": math.pi / 2, "effort_nm": 10,
                               "source": SRC}}],
        "tool": {"offset": {"xyz_mm": {"x": 100, "y": 0, "z": 0}}, "attached_to": attached_to,
                 "mass_g": 0, "source": SRC},
    }


def past_its_stop() -> dict:
    """An arm whose second joint never moves, and stands at 2 rad: further than its limit."""
    robot = arm("l2")
    robot["links"].append({**robot["links"][1], "link_id": "l2"})
    robot["joints"].append({**robot["joints"][0], "joint_id": "j2", "parent": "l1", "child": "l2",
                            "mimic": {"joint": "j1", "multiplier": 0, "offset": 2}})
    return robot


def started(files: dict, script: str, *args: str) -> subprocess.CompletedProcess:
    """Start a copy of the script that finds these files and no others in its `data/`: under each
    path there a record, or the text of a file that is none."""
    with tempfile.TemporaryDirectory() as folder:
        for part in "scripts", "schema":
            shutil.copytree(ROOT / part, Path(folder) / part,
                            ignore=shutil.ignore_patterns("__pycache__"))
        for name, content in files.items():
            path = Path(folder) / "data" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content if isinstance(content, str) else json.dumps(content),
                            encoding="utf-8")
        return subprocess.run([sys.executable, str(Path(folder) / "scripts" / script), *args],
                              capture_output=True, text=True)


def ask(robot: dict, script: str, *args: str, **others: dict) -> subprocess.CompletedProcess:
    """`started` with this robot and no other. `others` are the records it finds besides, one for
    each folder that is named."""
    return started({f"{directory}/t.json": record
                    for directory, record in {"robots": robot, **others}.items()}, script, *args)


def given_twice(record: dict, field: str, first) -> str:
    """The text of this record, with this value of `field` in front of the first one it has."""
    text = json.dumps(record)
    assert f'"{field}": ' in text, field
    return text.replace(f'"{field}": ', f'"{field}": {json.dumps(first)}, "{field}": ', 1)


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
                ("j1", "--pose is not numbers in the form j1=0.5,j2=-0.2: 'j1'"),
                ("j1=0.5, j1=0.7", "--pose: j1 is given more than once, first as 0.5 and last "
                                   "as 0.7"),
                ("j1=2", "--pose puts joint 'j1' at 2 rad, and the limit of joint 'j1' "
                         "stops it at 1.570796 rad")):
            answer = ask(arm(), "kinematics.py", command, "t", f"--pose={pose}")
            assert refused(answer, reason), (command, answer)


def test_an_amount_that_is_not_finite_or_is_below_zero_is_refused():
    """An infinite tolerance made a point 5 m away `reachable`, and a load of -5 g was
    held."""
    for command, flags in (
            (("kinematics.py", "reach", "t"), ("--tolerance", "--samples")),
            (("kinematics.py", "hold", "t"), ("--payload-g",)),
            (("affordance.py", "t", "--target=0,100,0"),
             ("--payload-g", "--tolerance", "--samples"))):
        for flag in flags:
            # --samples is a whole number, so argparse has already stopped the other two.
            for amount in ("-5",) if flag == "--samples" else ("-5", "inf", "nan"):
                answer = ask(arm(), *command, f"{flag}={amount}")
                assert refused(answer, f"{flag} must be a finite number, zero or more, "
                                       f"got {amount}"), (command, flag, answer)


def test_a_number_too_large_to_work_with_is_refused():
    """The answer was an error of the program (ADR-0040)."""
    large = "--target has a number that is too large to work with"
    pose = "--pose must map joint_id to a number between -1e+75 and 1e+75, got -1e+76 for 'j1'"
    for command, reasons in (
            (("kinematics.py", "fk", "t"), {"--pose=j1=-1e76": pose}),
            (("kinematics.py", "hold", "t"), {"--pose=j1=-1e76": pose, "--payload-g=1e76": None}),
            (("kinematics.py", "reach", "t"),
             {"--target=0,1e76,0": large, "--target=0,-1e76,0": large, "--tolerance=1e76": None}),
            (("affordance.py", "t"), {"--target=0,1e76,0": large}),
            (("affordance.py", "t", "--target=0,100,0"),
             {"--payload-g=1e76": None, "--tolerance=1e76": None})):
        for flag, reason in reasons.items():
            answer = ask(arm(), *command, flag)
            reason = reason or f"{flag.partition('=')[0]} must be at most 1e+75, got 1e+76"
            assert refused(answer, reason), (command, flag, answer)


def test_a_parts_list_says_that_a_joint_stands_past_its_stop():
    """The list is made, because the parts are right all the same (ADR-0040)."""
    robot = past_its_stop()
    robot["policy"] = {"categories": ["none"], "taxonomy_version": "v0.1", "declared_by": "test"}
    words = "joint 'j2' follows joint 'j1' and never moves: it stands at 2 rad whatever is set"
    answer = ask(robot, "manifest.py", "t")
    assert (answer.returncode, answer.stderr) == (0, ""), answer
    assert f"Note: {words}" in " ".join(answer.stdout.split())
    answer = ask(robot, "manifest.py", "t", "--as-project")
    assert answer.returncode == 0 and f"note: {words}" in answer.stderr, answer
    assert "never moves" not in answer.stdout and json.loads(answer.stdout)["requires"]


def test_a_parts_list_takes_no_parts_from_another_robot():
    def records(robot_id: str) -> dict:
        return {"assemblies": {"assembly_id": "a", "robot_id": robot_id, "source": SRC, "steps": [
                    {"step_id": "s1", "action": "Screw it on",
                     "fasteners": [{"part_id": "m/screw", "qty": 2}]}]},
                "harnesses": {"harness_id": "h", "robot_id": robot_id, "source": SRC}}

    for flag, reason in (("--assembly=a", "assembly 'a' is for robot 'u', not for 't'"),
                         ("--harness=h", "harness 'h' is for robot 'u', not for 't'")):
        answer = ask(arm(), "manifest.py", "t", flag, **records("u"))
        assert refused(answer, reason), answer
    answer = ask(arm(), "manifest.py", "t", "--assembly=a", "--harness=h", "--json",
                 **records("t"))
    assert (answer.returncode, answer.stderr) == (0, ""), answer
    assert json.loads(answer.stdout)["buy"] == [{"part_id": "m/screw", "qty": 2}]


def test_a_project_is_not_written_from_a_size_without_a_source():
    """ADR-0028. The reason names every such size, so it takes more than one line."""
    robot = {**arm(), "policy": {"categories": ["none"], "taxonomy_version": "v0.1"}}
    answer = ask(robot, "manifest.py", "t", "--as-project")
    assert answer.returncode == 0 and json.loads(answer.stdout), answer
    robot["links"][0]["source"] = {"citation": "TODO(source)"}
    answer = ask(robot, "manifest.py", "t", "--as-project")
    assert (answer.returncode, answer.stdout) == (1, ""), answer
    assert "link 'base'" in answer.stderr
    # The list itself is not refused. It has to carry the reason along.
    answer = ask(robot, "manifest.py", "t", "--json")
    assert answer.returncode == 0, answer
    assert "link 'base'" in json.loads(answer.stdout)["warnings"][0], answer


def test_a_record_with_a_fault_gets_no_parts_list():
    """It went out like any other, with a size that nobody can make (ADR-0036)."""
    robot = {**arm(), "policy": {"categories": ["none"], "taxonomy_version": "v0.1"}}
    robot["links"][0]["make"] = {"size_mm": {"x": -1, "y": 20, "z": 30}, "material": "petg"}
    for flags in ((), ("--json",), ("--as-project",)):
        answer = ask(robot, "manifest.py", "t", *flags)
        assert (answer.returncode, answer.stdout) == (1, ""), (flags, answer)
        first, _, fault, *_ = answer.stderr.splitlines()
        assert first == "REFUSED: cannot list the parts of 't'.", answer
        assert fault == ("  robot record: link 'base': make.size_mm.x is -1; it has to be more "
                         "than 0"), answer


def test_a_tool_on_a_missing_link_is_incomplete_and_not_a_crash():
    """The question is fine and the record is not, so this is an answer: it names the tool."""
    for command in ("fk", "reach", "hold"):
        answer = ask(arm(attached_to="gone"), "kinematics.py", command, "t")
        assert (answer.returncode, answer.stderr) == (1, ""), (command, answer)
        verdict = json.loads(answer.stdout)
        assert (verdict["verdict"], verdict["missing"]) == ("incomplete", "tool")
        assert "'gone'" in verdict["detail"]


def test_a_robot_with_two_ends_is_incomplete_until_one_is_named():
    """Here too the record is short of something, and the answer lists what to choose from."""
    robot = arm()
    robot["links"].append({**robot["links"][1], "link_id": "l2"})
    robot["joints"].append({**robot["joints"][0], "joint_id": "j2", "child": "l2"})
    for command in ASKED:
        assert ask(robot, *command).returncode == 0, command
    del robot["tool"]["attached_to"]
    for command in ASKED:
        answer = ask(robot, *command)
        assert (answer.returncode, answer.stderr) == (1, ""), (command, answer)
        verdict = json.loads(answer.stdout)
        assert (verdict["verdict"], verdict["missing"]) == ("incomplete", "tool.attached_to")
        assert "2 ends (l1, l2)" in verdict["detail"]


def test_a_part_that_no_joint_leads_to_is_incomplete_and_not_a_crash():
    """`j3` joins two links to each other, and nothing joins either of them to the rest."""
    robot = arm()
    robot["links"] += [{**robot["links"][1], "link_id": link} for link in ("l2", "l3")]
    robot["joints"].append({**robot["joints"][0], "joint_id": "j3",
                            "parent": "l2", "child": "l3"})
    for command in ASKED:
        answer = ask(robot, *command)
        assert (answer.returncode, answer.stderr) == (1, ""), (command, answer)
        verdict = json.loads(answer.stdout)
        assert verdict["verdict"] == "incomplete", command
        assert verdict["missing"].endswith("from 'base' to link 'l2', link 'l3'"), verdict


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


def test_an_export_names_each_part_whose_weight_it_leaves_out():
    """On the error stream, so that what a person saves from the answer is a URDF file."""
    robot = arm()
    robot["joints"][0]["limits"]["velocity_rad_s"] = 1
    for weights, named in (({}, ["link 'l1'", "the tool"]),
                           ({"link": None}, ["the tool"]), ({"tool": None}, ["link 'l1'"]),
                           ({"link": None, "tool": None}, [])):
        asked = json.loads(json.dumps(robot))
        if "link" in weights:
            del asked["links"][1]["mass_g"]
        if "tool" in weights:
            del asked["tool"]["mass_g"]
        said = ask(asked, "urdf.py", "export", "t")
        assert said.returncode == 0 and ET.fromstring(said.stdout).tag == "robot", said
        notes = [line for line in said.stderr.splitlines() if line.startswith("note: ")]
        assert notes == [f"note: the weight of {part} is not in this file" for part in named]
        assert ("ADR-0033" in said.stderr) == bool(named)


def test_an_export_names_the_torque_that_it_leaves_out():
    """URDF takes the torque and the speed of a joint together, and this record has only one."""
    robot = arm()
    robot["joints"][0].update(type="continuous", limits={"effort_nm": 5, "source": SRC})
    del robot["links"][1]["mass_g"], robot["tool"]["mass_g"]
    said = ask(robot, "urdf.py", "export", "t")
    assert said.returncode == 0 and ET.fromstring(said.stdout).find(".//limit") is None, said
    assert " ".join(said.stderr.split()) == (
        "note: effort_nm of joint 'j1' is not in this file 1 note(s) above. "
        "URDF takes the torque and the speed of a joint together, or neither (ADR-0035).")


def test_a_refused_export_says_what_is_wrong_and_writes_nothing():
    """What a person saves from the answer would be a URDF file, so there is none (ADR-0034)."""
    said = ask({**arm(), "payload_kg": 5}, "urdf.py", "export", "t")
    assert (said.returncode, said.stdout) == (1, "")
    assert "unknown field 'payload_kg'" in said.stderr
    assert "what the record lacks, or what is wrong in it" in said.stderr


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
