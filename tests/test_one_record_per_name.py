"""One record for each name (ADR-0036).

Where two files in a folder of `data/` held one name, every command took the first of them and did
not say so. And a file that held a list, or no JSON at all, ended `manifest.py`, `urdf.py` and
`emit_rust.py` in a traceback, whatever the question was about.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import validate  # noqa: E402
from test_command_line import ASKED, SRC, arm, refused, started  # noqa: E402

# Every command that looks for one robot by its name.
COMMANDS = (*ASKED, ("manifest.py", "t"), ("urdf.py", "export", "t"))


@pytest.mark.parametrize("command", COMMANDS, ids=" ".join)
def test_two_files_with_one_name_get_no_answer(command):
    answer = started({"robots/a.json": arm(), "robots/b.json": arm()}, *command)
    assert refused(answer, "a.json and b.json: each is the record of robot 't'"), answer


@pytest.mark.parametrize("command", COMMANDS, ids=" ".join)
def test_a_broken_file_stops_only_what_it_may_be_about(command):
    """Where another file is the robot's record, the broken one is not what was asked about."""
    alone = started({"robots/t.json": arm()}, *command)
    beside = started({"robots/t.json": arm(), "robots/a.json": "[]"}, *command)
    assert ((beside.returncode, beside.stdout, beside.stderr)
            == (alone.returncode, alone.stdout, alone.stderr))
    answer = started({"robots/a.json": "[]"}, *command)
    assert refused(answer, "It may be the one of robot 't'"), answer


def test_what_is_no_record_is_told_from_one_with_another_name(tmp_path):
    for content in ("[]", "{", "", '{"robot_id": 5}', "{}"):
        (tmp_path / "a.json").write_text(content, encoding="utf-8")
        with pytest.raises(validate.Unclear, match="a.json"):
            validate.the_one(tmp_path, "robot_id", "t")
    (tmp_path / "a.json").write_text('{"robot_id": "u"}', encoding="utf-8")
    assert validate.the_one(tmp_path, "robot_id", "t") is None
    (tmp_path / "b.json").mkdir()
    with pytest.raises(validate.Unclear, match="b.json"):
        validate.the_one(tmp_path, "robot_id", "t")


def test_a_motor_that_two_files_describe_is_missing():
    robot = arm()
    robot["joints"][0]["actuator_id"] = "m"
    motor = {"schema_version": 0, "actuator_id": "m", "type": "hobby-servo", "source": SRC}
    answer = started({"robots/t.json": robot, "actuators/a.json": motor,
                      "actuators/b.json": motor}, "kinematics.py", "hold", "t")
    said = json.loads(answer.stdout)
    assert (said["verdict"], said["missing"]) == (
        "incomplete", "actuator record a.json and b.json"), answer


def test_a_binding_is_made_from_every_record_or_not_at_all():
    light, silent = arm(), arm()
    light["links"][1]["mass_g"] = -1
    del silent["tool"]
    for files, words in (
            ({"robots/a.json": {**arm(), "joints": 5}}, "  a.json: joints is 5"),
            ({"robots/a.json": light}, "  a.json: link 'l1': mass_g is -1"),
            ({"robots/a.json": silent}, "  a.json: missing required field 'tool'"),
            ({"robots/a.json": arm(), "robots/b.json": arm()},
             "a.json and b.json: each is the record of robot 't'"),
            ({"robots/t.json": arm(), "robots/a.json": "[]"}, "a.json: ")):
        answer = started(files, "emit_rust.py", "--check")
        assert (answer.returncode, answer.stdout) == (1, ""), answer
        assert answer.stderr.startswith("no binding can be made from data/robots/:\n"), answer
        assert words in answer.stderr and "Traceback" not in answer.stderr, answer
