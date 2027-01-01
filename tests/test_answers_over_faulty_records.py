"""No answer over a record that is not what its schema says, or over a file that cannot be read
(ADR-0034).

`validate` names such a record, and `fk`, `reach` and `hold` are asked without it as well. They used
to go on: a joint that leads to a link nobody declared still had a place, a weight under another
name weighed nothing, and a harness file that held a list ended all three in a traceback.
"""
import json
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import kinematics as kin  # noqa: E402
from test_command_line import ASKED, arm, ask, given_twice, past_its_stop  # noqa: E402
from test_kinematics import SRC, close, planar_arm, single_joint  # noqa: E402
from test_what_an_answer_uses import asked, hold  # noqa: E402

# What the four questions say about the arm as it should be: fk, reach, hold and can_it.
ANSWERED = [None, "reachable", "holds", "within-static-bound"]


@pytest.fixture
def put(monkeypatch, tmp_path):
    """A `data/` folder with nothing in it. Call it to put a file there, from a record or as it
    is."""
    monkeypatch.setattr(kin, "ROOT", tmp_path)

    def write(name, content):
        path = tmp_path / "data" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content),
                        encoding="utf-8")

    return write


def whole() -> dict:
    """Two links of 100 mm, straight along x: an arm that every question has an answer for."""
    robot = planar_arm()
    for joint in robot["joints"]:
        joint["limits"]["effort_nm"] = 5
    return robot


def verdicts(robot) -> list:
    return [answer.get("verdict") for answer in asked(robot, (200, 0, 0)).values()]


def no_answer(robot, missing, *words):
    """Every question says that this is missing, and nothing that reads as an answer. The pose is
    not at fault, so nobody is told that it is."""
    for question, answer in asked(robot, (200, 0, 0)).items():
        assert (answer.get("verdict"), answer["missing"]) == ("incomplete", missing), question
        assert all(word in answer["detail"] for word in words), (question, answer["detail"])
        assert not {"tool_mm", "nearest_sample_mm", "joints"} & set(answer), question
    kin.check_pose(robot, {"j1": .5})


# --------------------------------------------------------------- the robot's own record

FAULTS = {
    "a joint leads to a link nobody declared": (
        lambda robot: robot["links"].pop(), "link 'l2'", "joint 'j2' leads to it"),
    "the base is a link nobody declared": (
        lambda robot: robot["links"].pop(0), "link 'base'", "base_link names it"),
    "two links have one name": (
        lambda robot: robot["links"].append({**robot["links"][1], "mass_g": 900}),
        "which link 'l1' is meant", "more than one link has this name"),
    "two joints have one name": (
        lambda robot: robot["joints"][1].update(joint_id="j1"),
        "which joint 'j1' is meant", "more than one joint has this name"),
    "a place is not a number": (
        lambda robot: robot["joints"][1]["origin"]["xyz_mm"].update(x=math.nan),
        "joint 'j2'", "origin.xyz_mm.x is NaN"),
    "nobody said where a joint sits": (
        lambda robot: robot["joints"][1].pop("origin"),
        "joint 'j2'", "missing required field 'origin'"),
    "nobody said where the tool ends": (
        lambda robot: robot["tool"].pop("offset"),
        "tool.offset", "Where a tool ends is unknown until somebody says it"),
    "the offset stands beside its field": (
        lambda robot: robot["tool"].update(offset={}, xyz_mm=robot["tool"]["offset"]["xyz_mm"]),
        "tool.xyz_mm", "unknown field 'tool.xyz_mm'"),
    "a weight has another name": (
        lambda robot: robot["tool"].update(weight_g=500),
        "tool.weight_g", "unknown field 'tool.weight_g'"),
    "nobody sourced a joint": (
        lambda robot: robot["joints"][1].pop("source"),
        "joint 'j2'", "a physical claim needs a citation"),
    "nobody sourced the stops of a joint": (
        lambda robot: robot["joints"][0]["limits"].pop("source"),
        "joint 'j1' limits", "a physical claim needs a citation"),
    "nobody sourced a weight": (
        lambda robot: robot["links"][1].pop("source"),
        "link 'l1'", "a physical claim needs a citation"),
    "nobody sourced the tool": (
        lambda robot: robot["tool"].pop("source"),
        "the tool", "a physical claim needs a citation"),
    "a source names nothing": (
        lambda robot: robot["joints"][1].update(source={"citation": "  "}),
        "joint 'j2'", "its source has no citation"),
    "nobody said which link is the base": (
        lambda robot: robot.pop("base_link"), "base_link", "missing required field 'base_link'"),
    "nobody sourced the robot": (
        lambda robot: robot.pop("source"), "source", "a physical claim needs a citation"),
}


@pytest.mark.parametrize("change, missing, words", FAULTS.values(), ids=FAULTS)
def test_a_faulty_robot_record_gets_no_answer(put, change, missing, words):
    """And a list that asks what `reach` lacks over it is told the same (ADR-0038)."""
    robot = whole()
    assert verdicts(robot) == ANSWERED and kin.lacking_for_reach(robot) is None
    change(robot)
    no_answer(robot, missing, words)
    lacking = kin.lacking_for_reach(robot)
    assert lacking.missing == missing and words in lacking.detail, lacking


def test_a_part_that_no_answer_reads_stops_none(put):
    """A policy that names no category is a fault as well, and no question here is about it."""
    robot = whole()
    robot["policy"] = {"categories": []}
    del robot["schema_version"], robot["kind"]
    assert verdicts(robot) == ANSWERED


def test_a_tool_that_ends_at_its_link_says_so(put):
    """An empty offset is a claim and no gap: the tool ends where the second link begins."""
    robot = whole()
    robot["tool"]["offset"] = {}
    close(kin.fk_verdict(robot, {})["tool_mm"], (100, 0, 0))


def test_a_pose_is_not_judged_by_a_faulty_record(put):
    """Whoever asks is told what is wrong with the record, and not that the pose is wrong."""
    degrees, nameless = whole(), whole()
    degrees["joints"][0]["limits"].update(lower_rad=-90, upper_rad=90)
    del nameless["joints"][1]["joint_id"]
    for robot, pose in (degrees, {"j1": 100}), (nameless, {"j2": 0.5}):
        kin.check_pose(robot, pose)
        assert kin.fk_verdict(robot, pose)["verdict"] == "incomplete"


# ----------------------------------------------------- files that are read in passing

@pytest.mark.parametrize("content", [
    "", '{"robot_id": "planar"', "[]", '[{"robot_id": "planar"}]', "null", "5", "{}",
    '{"robot_id": 7}', '{"robot_id": "planar", "robot_id": "another"}'])
def test_a_harness_file_that_does_not_say_whose_it_is(put, content):
    """A robot may have several. So this can be one more, with a cable that stops a joint."""
    put("harnesses/loom.json", content)
    no_answer(whole(), "harness record loom.json", "may be this robot's")


@pytest.mark.parametrize("field, value, words", [
    ("routing", 5, "routing is 5"),
    ("routing", [5], "routing[0] is 5"),
    ("routing", [{"run_id": "wrist"}], "run 'wrist': missing required field 'crosses'"),
    ("routing", [{"run_id": "wrist", "crosses": ["j1"], "travel": 5}], "unknown field 'travel'"),
    ("channels", 5, "channels is 5"),
    ("power", {"supply_volts": "12"}, 'power.supply_volts is "12"'),
    ("cables", [], "unknown field 'cables'"),
    ("source", {"citation": "  "}, "its source has no citation"),
])
def test_a_harness_record_that_is_not_what_its_schema_says(put, field, value, words):
    """It stops the answers about its own robot, and those about no other."""
    record = {"robot_id": "planar", "source": SRC, field: value}
    put("harnesses/loom.json", record)
    no_answer(whole(), "harness record loom.json", words)
    put("harnesses/loom.json", {**record, "robot_id": "another"})
    assert verdicts(whole()) == ANSWERED


def test_a_motor_that_a_readable_file_describes_is_found(put):
    """1 kg at 100 mm pulls with 0.98 N·m, and the motor sustains 2. A file that nobody can read
    is in the way only where no other one describes the motor."""
    robot = single_joint(tool_mass_g=1000)
    robot["joints"][0]["actuator_id"] = "servo"
    del robot["joints"][0]["limits"]["effort_nm"]
    row = {"value": 2, "at_volts": 12.0, "how_determined": "measured"}
    servo = {"actuator_id": "servo", "source": SRC, "continuous_torque_nm": [row]}
    put("harnesses/loom.json", {"robot_id": "lever", "source": SRC,
                                "power": {"supply_volts": 12.0}})

    def says(*words):
        answer = hold(robot)
        assert answer["verdict"] == "incomplete"
        assert all(word in f"{answer['missing']}: {answer['detail']}" for word in words), answer

    says("actuator 'servo' is not in data/actuators/")
    for content in ("[]", "{", '{"actuator_id": 7}',
                    '{"actuator_id": "servo", "actuator_id": "motor"}'):
        put("actuators/a.json", content)
        says("actuator record a.json: ", "may be the one of actuator 'servo'")
    put("actuators/b.json", servo)
    assert hold(robot)["verdict"] == "holds"
    put("actuators/b.json", {**servo, "continuous_torque_nm": 5})
    says("actuator record b.json: continuous_torque_nm is 5")
    put("actuators/b.json", {**servo, "continuous_torque_nm": [{**row, "value": math.nan}]})
    says("actuator record b.json: continuous_torque_nm[0].value is NaN")
    put("actuators/b.json", {**servo, "source": {"citation": "  "}})
    says("actuator record b.json: ", "its source has no citation")
    put("actuators/b.json", {**servo, "gearbox": 5})
    says("actuator record b.json: gearbox is 5")
    put("actuators/b.json", given_twice(servo, "value", .5))
    says("actuator record b.json: continuous_torque_nm[0].value is given more than once, first as "
         "0.5 and last as 2")


def test_a_cable_run_in_a_list_that_is_given_twice(put):
    """The second list is empty, so the cable that stops the joint was nowhere to be seen."""
    stops = [{"run_id": "wrist", "crosses": ["j1"], "permits_full_travel": False, "source": SRC}]
    record = {"robot_id": "planar", "source": SRC, "routing": []}
    put("harnesses/loom.json", given_twice(record, "routing", stops))
    no_answer(whole(), "harness record loom.json", "routing is given more than once, first as [{")
    put("harnesses/loom.json", given_twice({**record, "robot_id": "another"}, "routing", stops))
    assert verdicts(whole()) == ANSWERED


def test_a_robot_record_that_gives_a_field_twice_has_no_answer(put):
    """Also where the answer does not read that field: which value is meant is not for the one who
    asks to know, and nothing in the answer would say that there were two. Another robot's
    record is not affected."""
    put("robots/a.json", whole())
    for field, first in ("note", "old"), ("upper_rad", 9), ("link_id", "rod"):
        other = {"note": "new", **whole(), "robot_id": "other"}
        put("robots/b.json", given_twice(other, field, first))
        with pytest.raises(SystemExit) as refusal:
            kin.load_robot("other")
        assert str(refusal.value).startswith("b.json: "), refusal.value
        assert f"{field} is given more than once, first as {json.dumps(first)} and last as " in str(
            refusal.value)
        assert verdicts(kin.load_robot("planar")) == ANSWERED


def test_a_file_with_two_names_is_the_record_of_neither(put):
    """Only the second was ever seen, and the first may be the one that is meant."""
    put("robots/a.json", given_twice(whole(), "robot_id", "old"))
    for name in "old", "planar":
        with pytest.raises(SystemExit) as refusal:
            kin.load_robot(name)
        assert str(refusal.value).startswith(
            'a.json: robot_id is given more than once, first as "old" and last as "planar"')
        assert f"It may be the one of robot '{name}'" in str(refusal.value)
    put("robots/b.json", whole())
    assert verdicts(kin.load_robot("planar")) == ANSWERED
    # A link with such a field in it takes nothing from the name of the file.
    robot = whole()
    robot["links"][0]["robot_id"] = "b"
    put("robots/b.json", json.dumps(robot).replace('"robot_id": "b"',
                                                   '"robot_id": "a", "robot_id": "b"'))
    with pytest.raises(SystemExit) as refusal:
        kin.load_robot("planar")
    assert str(refusal.value).startswith("b.json: link 'base': robot_id is given more than once")


@pytest.mark.parametrize("harness", [[], {"robot_id": "t", "source": SRC, "routing": 5}])
def test_no_command_ends_in_a_traceback_over_such_a_file(harness):
    for command in ASKED:
        answer = ask(arm(), *command, harnesses=harness)
        assert (answer.returncode, answer.stderr) == (1, ""), (command, answer)
        said = json.loads(answer.stdout)
        assert (said["verdict"], said["missing"]) == ("incomplete", "harness record t.json")


# --------------------------------------------- a cable across a joint that stands still

def crossed_by_a_cable(put, joint, **run):
    """The arm with a third joint, and what its harness says about a cable across one of them."""
    robot = whole()
    robot["links"].append({**robot["links"][2], "link_id": "l3"})
    robot["joints"].append({**robot["joints"][1], "joint_id": "j3", "parent": "l2", "child": "l3",
                            **joint})
    robot["tool"]["attached_to"] = "l3"
    put("harnesses/loom.json", {"robot_id": "planar", "source": SRC, "routing": [
        {"run_id": "wrist", "crosses": ["j3"], "permits_full_travel": None, **run}]})
    return kin.fk_verdict(robot, {})["caveats"][-1]


def test_a_cable_across_a_joint_that_never_moves_takes_nothing_away(put):
    """Nobody said whether this cable lets the joint go all the way, and there is no way to go."""
    unsaid = "'wrist' across joint 'j3': nobody has said"
    assert unsaid in crossed_by_a_cable(put, {})
    for still in ({"type": "fixed"}, {"mimic": {"joint": "j1", "multiplier": 0}}):
        assert crossed_by_a_cable(put, still) == (
            "harness checked: every run crossing a joint that moves declares its travel")
    assert unsaid in crossed_by_a_cable(put, {"mimic": {"joint": "j1", "multiplier": -1}})


# --------------------------------------------- a joint that never moves, past a stop

def at_rest(at, multiplier=0) -> dict:
    """The arm whose second joint follows the first, and with 0 stands at `at` whatever is set."""
    robot = whole()
    robot["joints"][1]["limits"].update(lower_rad=-0.5, upper_rad=0.5)
    robot["joints"][1]["mimic"] = {"joint": "j1", "multiplier": multiplier, "offset": at}
    return robot


def named(robot, joint, leader, at, stop=0.5, what="its own limit") -> bool:
    """Every question about this robot is left open, for this joint and this reason."""
    words = (f"follows joint '{leader}' and never moves: it stands at {at} rad whatever is set, "
             f"and {what} stops it at {stop} rad (ADR-0039)")
    return all(f"joint '{joint}'" in said and words in said and '"incomplete"' in said
               for said in map(json.dumps, asked(robot, (200, 0, 0)).values()))


def test_no_question_is_answered_where_a_joint_that_never_moves_stands_past_a_stop(put):
    """Each answer put the arm where that joint cannot stand, and blamed no pose (ADR-0039)."""
    assert verdicts(at_rest(0.5)) == ANSWERED     # at its stop is where it may stand
    assert named(at_rest(0.75), "j2", "j1", 0.75)
    assert named(at_rest(-2), "j2", "j1", -2, stop=-0.5)
    # One that follows a fixed joint never moves either, by whatever factor.
    robot = at_rest(0.75, multiplier=3)
    for field in ("limits", "axis", "actuator_id"):
        robot["joints"][0].pop(field, None)
    robot["joints"][0]["type"] = "fixed"
    assert named(robot, "j2", "j1", 0.75)
    # Nor does one that follows a joint at rest: 2 times 0.4.
    robot = at_rest(0.4)
    robot["links"].append({**robot["links"][2], "link_id": "l3"})
    robot["joints"].append({**robot["joints"][1], "joint_id": "j3", "parent": "l2", "child": "l3",
                            "mimic": {"joint": "j2", "multiplier": 2}})
    robot["tool"]["attached_to"] = "l3"
    assert named(robot, "j3", "j2", 0.8)


def test_nor_where_a_cable_stops_such_a_joint(put):
    def loom(**run):
        put("harnesses/loom.json", {"robot_id": "planar", "source": SRC, "routing": [
            {"run_id": "wrist", "crosses": ["j2"], "travel_limit": [
                {"joint_id": "j2", "lower_rad": -0.25, "upper_rad": 0.25,
                 "how_determined": "measured"}], **run}]})
    loom()
    assert verdicts(at_rest(0.25)) == ANSWERED
    assert named(at_rest(0.4), "j2", "j1", 0.4, 0.25, "cable run 'wrist'")
    loom(source={"citation": "TODO(source): measure it"})      # a stop that nobody gave
    assert verdicts(at_rest(0.4)) == ANSWERED


def test_every_command_names_such_a_joint():
    for command in ASKED:
        answer = ask(past_its_stop(), *command)
        assert (answer.returncode, answer.stderr) == (1, ""), (command, answer)
        assert "'j2'" in answer.stdout and "stands at 2 rad whatever is set" in answer.stdout


def test_such_a_joint_is_named_where_no_question_is_asked(put):
    """The record itself and the list of its parts come with this, and are right all the same. What
    is wrong with the joints themselves is for the check to say (ADR-0040)."""
    words = ("joint 'j2' follows joint 'j1' and never moves: it stands at {} rad whatever is set, "
             "and {} stops it at {} rad (ADR-0039)")
    assert kin.contradictions(whole()) == kin.contradictions(at_rest(0.5)) == []
    robot = at_rest(0.75)
    assert kin.contradictions(robot) == [words.format(0.75, "its own limit", 0.5)]
    del robot["tool"]       # says nothing about the joints
    assert kin.contradictions(robot) == [words.format(0.75, "its own limit", 0.5)]
    del robot["joints"][0]["origin"]
    assert kin.contradictions(robot) == []
    twice = at_rest(0.75)
    twice["joints"].append(twice["joints"][1])
    assert kin.contradictions(twice) == []
    put("harnesses/loom.json", {"robot_id": "planar", "source": SRC, "routing": [
        {"run_id": "wrist", "crosses": ["j2"], "travel_limit": [
            {"joint_id": "j2", "lower_rad": -0.25, "upper_rad": 0.25,
             "how_determined": "measured"}]}]})
    assert kin.contradictions(at_rest(0.4)) == [words.format(0.4, "cable run 'wrist'", 0.25)]
    put("harnesses/loom.json", "{ not json")
    [said] = kin.contradictions(at_rest(0.4))
    assert said.startswith("whether a cable leaves every joint its place is unknown: ")
    assert "loom.json" in said


# ------------------------------------------------------- followers of followers

def in_a_row(first, second) -> dict:
    """The arm with a third joint, which follows the second as that one follows the first."""
    robot = whole()
    links, joints = robot["links"], robot["joints"]
    links.append({**links[2], "link_id": "l3"})
    joints.append({**joints[1], "joint_id": "j3", "parent": "l2", "child": "l3",
                   "mimic": {"joint": "j2", **second}})
    joints[1]["mimic"] = {"joint": "j1", **first}
    robot["tool"]["attached_to"] = "l3"
    return robot


def test_a_row_of_followers_is_held_to_what_can_be_worked_out(put):
    """Each of these numbers can stand alone. Together they came to one that no float holds, and
    every question ended in an error of the program (ADR-0040)."""
    for first, second, factor, offset in (
            ({"multiplier": 1e50}, {"multiplier": -1e50}, "-1e+100", "0"),
            ({"multiplier": 1e-50}, {"multiplier": 1e-50}, "1e-100", "0"),
            ({"multiplier": 10}, {"multiplier": 1e75}, "1e+76", "0"),
            ({"multiplier": 0.1}, {"multiplier": 1e-75}, "1e-76", "0"),
            ({"offset": 1e50}, {"multiplier": 1e50}, "1e+50", "1e+100"),
            ({"offset": -1e50}, {"multiplier": 1e50}, "1e+50", "-1e+100"),
            # Both of these stand still, past their own stops. Only what comes first is said.
            ({"multiplier": 0, "offset": 1e50}, {"multiplier": 1e50}, "0", "1e+100")):
        robot = in_a_row(first, second)
        words = (f"follows joint 'j1' with the factor {factor} and the offset {offset}, every "
                 "joint between them counted")
        no_answer(robot, "joint 'j3'", words)
        [said] = kin.contradictions(robot)
        assert said.startswith(f"joint 'j3' {words}")
        assert kin.validate.mimic_faults(robot) == [("j3", said.removeprefix("joint 'j3' "))]
    for first, second in ((1, 1e75), (-1, 1e75), (1, 1e-75), (1e50, 0), (0, 1e-50)):
        robot = in_a_row({"multiplier": first}, {"multiplier": second})
        assert kin.contradictions(robot) == [], (first, second)
        kin.refuse_faulty_record(robot)
