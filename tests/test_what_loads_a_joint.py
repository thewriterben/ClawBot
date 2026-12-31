"""Where a weight counts, and which motor carries it (ADR-0031).

`hold` once put a link's weight at the link's own joint, where it loads that joint with
nothing, and judged two joints that one motor moves as if each had a motor. Known answers
throughout, worked out by hand: 1 kg at 100 mm pulls with 0.980665 N·m.
"""
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import affordance  # noqa: E402
import kinematics as kin  # noqa: E402
from test_kinematics import SRC, elbow_arm, lifted, loads, single_joint  # noqa: E402

A_QUARTER = {"j1": math.pi / 2}


def at(x=0, y=0, z=0) -> dict:
    return {"x": x, "y": y, "z": z}


def link(link_id, mass_g=0, **more) -> dict:
    return {"link_id": link_id, "part_id": "mechanical/x", "mass_g": mass_g, "source": SRC, **more}


def hold(robot, pose=None, payload_g=0):
    return kin.hold_verdict(robot, pose or {}, payload_g)


def heavy_lever(mass_g=1000, **lever) -> dict:
    """The lever, with a weight of its own 100 mm from its joint."""
    robot = single_joint(link_mass_g=mass_g, **lever)
    robot["links"][1]["center_of_mass_mm"] = at(100)
    return robot


# ------------------------------------------------------- a weight counts where it sits

def test_a_link_loads_the_joint_that_moves_it():
    """Level, 1 kg pulls from 100 mm away. Hanging straight down, it pulls with nothing."""
    answer = hold(heavy_lever(effort_nm=.5))
    assert answer["verdict"] == "exceeds-capacity" and answer["binding_joint"] == "j1"
    assert loads(heavy_lever(), {}) == {"j1": 0.9807}
    assert loads(heavy_lever(), A_QUARTER) == {"j1": 0}


def test_the_point_turns_with_its_link():
    """Right above the joint a weight pulls with nothing. A quarter turn puts it beside it."""
    robot = heavy_lever()
    robot["links"][1]["center_of_mass_mm"] = at(z=100)
    assert loads(robot, {}) == {"j1": 0}
    assert loads(robot, A_QUARTER) == {"j1": 0.9807}


def test_a_tool_weighs_where_it_is_and_not_at_its_tip():
    """A gripper of 0.5 kg that reaches 150 mm, with its weight at 60: 0.5 * 9.80665 * 0.06.
    The point is given in the link that carries the tool, so a tilted tip does not move it."""
    robot = single_joint(tool_mass_g=500, arm_mm=150)
    robot["tool"]["center_of_mass_mm"] = at(60)
    assert loads(robot, {}) == {"j1": 0.2942}
    robot["tool"]["offset"]["rpy_rad"] = {"r": 0, "p": 1.2, "y": 0.4}
    assert loads(robot, {}) == {"j1": 0.2942}


@pytest.mark.parametrize("centre", [None, {}, {"x": 100, "z": 0}, at(100, 0, math.nan)],
                         ids=["absent", "empty", "without y", "not finite"])
@pytest.mark.parametrize("part", ["link", "tool"])
def test_a_weight_that_nobody_placed_is_no_answer(part, centre):
    """Where it sits decides what it does, so a place that is missing is never the joint. Half
    of a place is a fault of the record, and the answer names the half (ADR-0034)."""
    robot = heavy_lever(tool_mass_g=500)
    weight = robot["tool"] if part == "tool" else robot["links"][1]
    del weight["center_of_mass_mm"]
    if centre is not None:
        weight["center_of_mass_mm"] = centre
    for answer in hold(robot), affordance.affordance(robot, (100, 0, 0), 0, 20, 2000, 1):
        assert answer["verdict"] == "incomplete"
        assert "center_of_mass_mm" in answer["detail"]
        assert ("tool" if part == "tool" else "'l1'") in answer["missing"] + answer["detail"]
        assert (answer["missing"] == f"{part} centre of mass") == (centre is None)


def test_every_link_without_a_place_is_named():
    robot = elbow_arm()
    robot["links"][1]["mass_g"] = 300
    del robot["links"][2]["center_of_mass_mm"]
    assert "'l1', 'l2'" in hold(robot)["detail"]


def test_only_a_weight_that_pulls_on_a_joint_needs_a_place():
    """A part of 0 g pulls on nothing, and what the base weighs hangs below no joint."""
    robot = single_joint()
    robot["links"][0]["mass_g"] = 5000
    del robot["tool"]["center_of_mass_mm"]
    assert hold(robot)["verdict"] == "holds"
    assert loads(robot, {}) == {"j1": 0}


def test_the_answer_says_where_it_put_the_payload():
    """Nobody says where the thing in the gripper has its weight. 1 kg at 150 mm: 1.471."""
    robot = single_joint(arm_mm=150)
    robot["tool"]["center_of_mass_mm"] = at(60)
    answer = hold(robot, payload_g=1000)
    assert answer["joints"][0]["static_load_nm"] == 1.471
    assert sum("payload" in c and "tool point" in c for c in answer["caveats"]) == 1
    assert not any("payload" in c for c in hold(robot)["caveats"])


# -------------------------------------------- a motor carries every joint that it moves

def follows(robot, jid, lead, times=None) -> dict:
    """The robot with this joint coupled to another one. It has no motor of its own, and
    nothing says what it can carry. Without `times` the record gives no multiplier."""
    joint = kin.joint_index(robot)[jid]
    joint["mimic"] = {"joint": lead} if times is None else {"joint": lead, "multiplier": times}
    joint.get("limits", {}).pop("effort_nm", None)
    return robot


@pytest.mark.parametrize("times, load_nm", [(1, 5.884), (None, 5.884), (.5, 4.9033),
                                            (-1, 1.9613), (-2, 0)])
def test_one_motor_carries_both_joints_it_moves(times, load_nm):
    """The shoulder's own load is 0.4 kg·m and the elbow's 0.2. An elbow that turns back while
    the shoulder turns lifts what the shoulder lowers, so its share comes off. A multiplier
    that is left out is 1 (ADR-0008)."""
    answer = hold(follows(elbow_arm(), "j2", "j1", times))
    (row,) = answer["joints"]
    assert answer["verdict"] == "holds"
    assert (row["joint_id"], row["static_load_nm"]) == ("j1", load_nm)
    assert row["carries"] == ["j2"]


def test_a_motor_that_is_strong_enough_is_not_called_too_weak():
    """It may use 2.5 N·m and needs 1.9613. The shoulder's own load alone would be 3.9227."""
    robot = follows(elbow_arm(), "j2", "j1", -1)
    robot["joints"][0]["limits"]["effort_nm"] = 2.5
    assert hold(robot)["verdict"] == "holds"
    robot["joints"][1]["mimic"]["multiplier"] = 1
    assert hold(robot)["verdict"] == "exceeds-capacity"


def test_a_follower_needs_no_motor_and_a_leader_does():
    robot = follows(elbow_arm(), "j2", "j1", -1)
    del robot["joints"][0]["limits"]["effort_nm"]
    assert hold(robot)["verdict"] == "incomplete"
    assert hold(robot)["missing"] == "joint 'j1'"


def test_joints_that_nothing_couples_carry_nothing_for_each_other():
    answer = hold(elbow_arm())
    assert loads(elbow_arm(), {}) == {"j1": 3.9227, "j2": 1.9613}
    assert not any("carries" in row for row in answer["joints"])
    assert not any("linkage" in c for c in answer["caveats"])


def test_two_joints_with_one_name_get_no_answer():
    """Looked up by name, the second joint would stand in for the first, and nobody would hear
    that the first is overloaded. A pose knows a joint by its name only as well, so the record
    has to say first which one is meant (ADR-0034)."""
    robot = single_joint(effort_nm=.5, tool_mass_g=1000)
    robot["links"].append(link("l2"))
    robot["joints"].append({**robot["joints"][0], "child": "l2",
                            "limits": {**robot["joints"][0]["limits"], "effort_nm": 10}})
    answer = hold(robot)
    assert (answer["verdict"], answer["missing"]) == ("incomplete", "which joint 'j1' is meant")
    assert "joints" not in answer


@pytest.mark.parametrize("names, follower, lead", [
    (["j1", "j2", "j2"], 1, "j1"),      # does the other j2 follow too?
    (["j1", "j2", "j2"], 0, "j2"),      # which of the two leads?
    (["j1", "j1", "j2"], 0, "j1"),      # the other j1, or itself?
])
def test_a_name_that_two_joints_share_does_not_say_who_follows_whom(names, follower, lead):
    """A mimic knows its joint by name only. `validate.py` refuses such a record, and `hold`
    must not guess at it, count a load twice, or go round in circles."""
    robot = elbow_arm()
    robot["links"].append(link("l3", 1000, center_of_mass_mm=at(50)))
    robot["joints"].append({**robot["joints"][1], "child": "l3"})
    for joint, name in zip(robot["joints"], names):
        joint["joint_id"] = name
    robot["joints"][follower]["mimic"] = {"joint": lead, "multiplier": 1}
    answer = hold(robot)
    assert answer["verdict"] == "incomplete"
    assert answer["missing"] == f"which joint '{names[1]}' is meant"
    assert "name" in answer["detail"]


def test_the_load_at_the_motor_is_the_work_of_turning_it_a_little():
    """The same load by another road: turn the motor, let the others follow, and see how
    much higher the weights are. There is no lever arm in it and no multiplier."""
    robot = follows(elbow_arm(), "j2", "j1", -1.7)
    robot["joints"][1]["mimic"]["offset"] = .3
    robot["joints"][1]["axis"] = at(1, 2, 0)
    robot["links"][1].update(mass_g=800, center_of_mass_mm=at(40, 25, -10))
    robot["links"][2]["center_of_mass_mm"] = at(70, -30, 20)
    for turned in 0, .4, -1.1:
        up, down = (lifted(robot, {"j1": turned + by}) for by in (1e-4, -1e-4))
        load_nm = loads(robot, {"j1": turned})["j1"]
        assert abs(load_nm - abs(up - down) / 2e-4) < 1e-4, turned
        assert load_nm > .1, "a load of nothing would prove little"


def test_a_chain_of_followers_comes_back_to_the_one_motor():
    """1 kg at the end of three levers of 100 mm: 0.3, 0.2 and 0.1 kg·m. The second turns
    back as far as the first turns, and the third twice as far as the second. That makes
    0.3 - (0.2 + 2 * 0.1) = -0.1."""
    robot = elbow_arm()
    robot["links"][2]["mass_g"] = 0
    robot["links"].append(link("l3"))
    robot["joints"].append({**robot["joints"][1], "joint_id": "j3", "parent": "l2",
                            "child": "l3", "limits": dict(robot["joints"][1]["limits"])})
    robot["tool"].update(attached_to="l3", offset={"xyz_mm": at(100)},
                         center_of_mass_mm=at(100))
    assert loads(robot, {}) == {"j1": 2.942, "j2": 1.9613, "j3": 0.9807}
    (row,) = hold(follows(follows(robot, "j2", "j1", -1), "j3", "j2", 2))["joints"]
    assert row["static_load_nm"] == 0.9807 and row["carries"] == ["j2", "j3"]


def test_what_a_follower_can_carry_itself_still_counts():
    """The motor has 10 N·m. The joint it drives sees 1.9613 of its own, and may see 1."""
    robot = follows(elbow_arm(), "j2", "j1", -1)
    robot["joints"][1]["limits"]["effort_nm"] = 1
    answer = hold(robot)
    assert answer["verdict"] == "exceeds-capacity" and answer["binding_joint"] == "j2"
    assert loads(robot, {}) == {"j1": 1.9613, "j2": 1.9613}
    robot["joints"][1]["limits"]["effort_nm"] = 2
    assert hold(robot)["verdict"] == "holds"


def test_a_follower_that_names_a_motor_is_not_guessed_at():
    """One motor for both, named twice, or two motors that share the load? The record says
    which kind of motor it is, not which one."""
    robot = follows(elbow_arm(), "j2", "j1", -1)
    robot["joints"][1]["actuator_id"] = "servo"
    answer = hold(robot)
    assert answer["verdict"] == "incomplete"
    assert answer["missing"] == "which motor moves joint 'j2'"
    assert "actuator_id" in answer["detail"] and "mimic" in answer["detail"]


@pytest.mark.parametrize("jid, lead", [("j2", "bolt"), ("bolt", "j1")])
def test_a_fixed_joint_neither_leads_nor_follows(jid, lead):
    """`validate.py` refuses such a record. Passed over here, the load on a joint that follows
    a fixed one would be nobody's."""
    robot = elbow_arm()
    robot["links"].append(link("plate"))
    robot["joints"].append({"joint_id": "bolt", "type": "fixed", "parent": "base",
                            "child": "plate", "origin": {}, "source": SRC})
    answer = hold(follows(robot, jid, lead, 1))
    assert answer["verdict"] == "incomplete" and answer["missing"] == "joint 'bolt'"
    assert f"joint '{jid}' follows joint '{lead}'" in answer["detail"]


def test_the_answer_says_what_it_takes_for_granted_about_the_linkage():
    caveats = hold(follows(elbow_arm(), "j2", "j1", -1))["caveats"]
    (said,) = [c for c in caveats if "linkage" in c]
    assert "joint 'j2'" in said and "not checked" in said


# ---------------------------------------- a joint that slides, coupled to one that turns

def beside_a_rack() -> dict:
    """The lever with 1 kg on it, and next to it 1 kg that slides straight up."""
    robot = single_joint(tool_mass_g=1000)
    robot["links"].append(link("rack", 1000, center_of_mass_mm=at(20, 30, 40)))
    robot["joints"].append({
        "joint_id": "slide", "type": "prismatic", "parent": "base", "child": "rack",
        "origin": {}, "axis": at(z=1), "source": SRC,
        "limits": {"lower_mm": -50, "upper_mm": 50, "source": SRC}})
    return robot


@pytest.mark.parametrize("mm_per_rad, load_nm", [(10, 0.8826), (-10, 1.0787)])
def test_a_rack_is_carried_by_the_motor_that_turns_its_pinion(mm_per_rad, load_nm):
    """1 kg up by 10 mm per radian takes 0.0981 N·m. The lever goes down meanwhile, so that
    comes off its 0.9807. The other way round it is added."""
    robot = follows(beside_a_rack(), "slide", "j1", mm_per_rad)
    answer = hold(robot)
    (row,) = answer["joints"]
    assert answer["verdict"] == "holds"                   # the rack is not left unchecked
    assert row["static_load_nm"] == load_nm and row["carries"] == ["slide"]


def test_a_joint_that_a_slide_drives_is_not_judged_either():
    """The slide's motor holds both, and a slide is not judged (ADR-0025). What the lever
    itself can carry is still held against its load."""
    robot = follows(beside_a_rack(), "j1", "slide", .01)
    answer = hold(robot)
    assert answer["verdict"] == "incomplete"
    assert answer["missing"] == "joint 'j1', joint 'slide'"
    assert "follows it" in answer["detail"]
    for effort_nm, verdict, missing in ((1, "incomplete", "joint 'slide'"),
                                        (.5, "exceeds-capacity", None)):
        robot["joints"][0]["limits"]["effort_nm"] = effort_nm
        assert hold(robot)["verdict"] == verdict
        assert hold(robot).get("missing") == missing
