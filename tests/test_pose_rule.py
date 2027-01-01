"""Which poses the rule turns away, and which it must leave alone. Known answers throughout."""
import copy
import json
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import kinematics as kin  # noqa: E402
from test_kinematics import SRC, close, planar_arm, single_joint, tool_at  # noqa: E402


def arm(lower=-1.0, upper=1.0):
    robot = planar_arm()
    for joint in robot["joints"]:
        joint["limits"] = {"lower_rad": lower, "upper_rad": upper, "source": SRC}
    return robot


def linked(times=1, plus=0, **limits):
    """j2 follows j1."""
    robot = arm()
    robot["joints"][1]["mimic"] = {"joint": "j1", "multiplier": times, "offset": plus}
    robot["joints"][1]["limits"].update(limits)
    return robot


def refusal(robot, pose):
    with pytest.raises(ValueError) as caught:
        kin.check_pose(robot, pose)
    return str(caught.value)


def unknown(verdict):
    """The caveat that names the joints whose limits nobody has said."""
    return [c.split(":")[0] for c in verdict["caveats"] if c.startswith("limits unknown")]


STOP = {"joint_id": "j1", "lower_rad": -.2, "upper_rad": .2, "how_determined": "measured"}


@pytest.fixture
def cable(monkeypatch, tmp_path):
    """A harness record for the arm: a cable that stops j1 at 0.2 rad either way.
    Call it to write another run in its place."""
    folder = tmp_path / "data" / "harnesses"
    folder.mkdir(parents=True)
    monkeypatch.setattr(kin, "ROOT", tmp_path)

    def write(**run):
        run = {"run_id": "wrist", "crosses": ["j1"], "permits_full_travel": False, **run}
        (folder / "h.json").write_text(
            json.dumps({"robot_id": "planar", "source": SRC, "routing": [run]}),
            encoding="utf-8")

    write(travel_limit=[STOP])
    return write


# ------------------------------------------------------------- turned away

def test_past_a_limit():
    assert "'j1' at 3 rad" in refusal(arm(), {"j1": 3.0}) and "1 rad" in refusal(arm(), {"j1": 3.0})
    assert "'j2'" in refusal(arm(), {"j2": -1.001})


def test_every_joint_that_is_wrong_is_named():
    text = refusal(arm(), {"j1": 3.0, "j2": -3.0})
    assert "'j1'" in text and "'j2'" in text


def test_left_out_where_zero_is_not_allowed():
    text = refusal(arm(.5, 1.0), {"j1": .7})
    assert "leaves out joint 'j2'" in text and "0.5" in text and "'j1'" not in text


def test_true_and_false_are_no_angles():
    """Python counts them as 1 and 0, and so did a pose (ADR-0039)."""
    for value, said in ((True, "true"), (False, "false")):
        assert refusal(arm(), {"j1": value}) == (
            f"must map joint_id to a finite number, got {said} for 'j1'")


def test_a_fixed_joint_that_is_moved():
    robot = arm()
    robot["joints"][1].update(type="fixed", limits=None)
    assert "fixed" in refusal(robot, {"j2": .7})


def test_a_follower_put_somewhere_else():
    assert "follows joint 'j1'" in refusal(linked(-1), {"j1": .5, "j2": .5})
    text = refusal(linked(-1), {"j2": .5})
    assert "follows joint 'j1'" in text and "at 0 rad (set 'j1' instead)" in text


def test_a_follower_taken_past_its_own_limit():
    text = refusal(linked(3), {"j1": .9})
    assert "'j1' at 0.9" in text and "limit of joint 'j2'" in text and "0.3333333" in text


def test_a_negative_multiplier_swaps_the_ends():
    robot = linked(-2, lower_rad=-.5, upper_rad=1.0)
    kin.check_pose(robot, {"j1": -.5})
    kin.check_pose(robot, {"j1": .25})
    assert "limit of joint 'j2'" in refusal(robot, {"j1": .26})
    assert "limit of joint 'j2'" in refusal(robot, {"j1": -.51})


def test_the_offset_of_a_follower_moves_where_its_leader_stops():
    robot = linked(2, .4)                       # j2 = 2 * j1 + .4 stays within -1 and 1
    kin.check_pose(robot, {"j1": .3})
    kin.check_pose(robot, {"j1": -.7})
    assert "stops it at 0.3 rad" in refusal(robot, {"j1": .31})
    assert "stops it at -0.7 rad" in refusal(robot, {"j1": -.71})


@pytest.mark.parametrize("times, own, followers", [
    (-1, (0, .5), (-.5, 0)),            # two fingers that mirror each other
    (.2, (-1.1, 1.1), (-.22, .22)),     # .22 / .2 comes out a hair below 1.1
])
def test_a_follower_with_the_same_stop_is_not_what_stops_its_leader(times, own, followers):
    robot = linked(times, lower_rad=followers[0], upper_rad=followers[1])
    robot["joints"][0]["limits"].update(lower_rad=own[0], upper_rad=own[1])
    for _ in range(2):
        robot["joints"].reverse()       # whichever of the two the record lists first
        for value in (-2.0, 2.0):
            assert "the limit of joint 'j1' stops it" in refusal(robot, {"j1": value})
        assert kin.narrowed(robot) == []


def test_a_mirrored_zero_is_zero():
    robot = linked(-1, lower_rad=-.5, upper_rad=0)      # stops j1 at 0 and at 0.5
    assert refusal(robot, {"j1": -.3}).endswith("the limit of joint 'j2' stops it at 0 rad")
    assert any(" only from 0: " in c for c in kin.narrowed(robot))


def test_a_sliding_joint_is_told_in_millimetres():
    robot = arm()
    robot["joints"][1].update(type="prismatic",
                              limits={"lower_mm": 0, "upper_mm": 50, "source": SRC})
    kin.check_pose(robot, {"j2": 50.0})
    text = refusal(robot, {"j2": 60.0})
    assert "'j2' at 60 mm" in text and "at 50 mm" in text


def test_past_what_a_cable_allows(cable):
    kin.check_pose(arm(), {"j1": .2})
    assert "cable run 'wrist'" in refusal(arm(), {"j1": .5})
    kin.check_pose(arm(), {"j2": .5})


def test_every_harness_record_of_the_robot_counts(cable):
    """It may have several, and the one with the cable need not be the first or the last."""
    for name in ("a.json", "z.json"):
        (kin.ROOT / "data" / "harnesses" / name).write_text(
            json.dumps({"robot_id": "planar", "source": SRC, "routing": []}), encoding="utf-8")
    assert "cable run 'wrist'" in refusal(arm(), {"j1": .5})
    cable(permits_full_travel=None)
    assert "'wrist' across joint 'j1': nobody has said" in kin.harness_status(arm())


def test_a_measured_stop_counts_where_the_crossing_was_not_written_down(cable):
    cable(crosses=[], travel_limit=[STOP])
    assert "cable run 'wrist'" in refusal(arm(), {"j1": .5})
    assert "harness checked" in kin.harness_status(arm())


def test_a_cable_stops_a_joint_that_turns_without_limits(cable):
    robot = arm()
    robot["joints"][0].update(type="continuous", limits=None)
    assert "cable run 'wrist'" in refusal(robot, {"j1": .5})
    assert [(lo, hi) for joint, lo, hi in kin.sample_ranges(robot)] == [(-.2, .2), (-1.0, 1.0)]


def test_one_known_end_is_checked():
    robot = arm()
    del robot["joints"][0]["limits"]["lower_rad"]
    kin.check_pose(robot, {"j1": -50.0})
    assert "'j1'" in refusal(robot, {"j1": 1.5})


# ------------------------------------------------------------- left alone

def test_what_the_robot_can_take_is_accepted():
    kin.check_pose(arm(), {})
    kin.check_pose(arm(), {"j1": 1.0, "j2": -1.0})
    kin.check_pose(linked(-1), {"j1": .5, "j2": -.5})
    kin.check_pose(linked(30), {"j1": .033333, "j2": 1.0})      # j1 is 1/30, to six decimals
    robot = arm()
    robot["joints"][1].update(type="fixed", limits=None)
    kin.check_pose(robot, {"j2": 0})


def test_unknown_limits_refuse_nothing_and_are_named():
    robot = arm()
    robot["joints"][0]["limits"] = None
    kin.check_pose(robot, {"j1": 3.0})
    assert unknown(kin.fk_verdict(robot, {"j1": 3.0})) == ["limits unknown for joint 'j1'"]
    assert unknown(kin.fk_verdict(arm(), {})) == []


def test_hold_says_what_it_could_not_check():
    robot = single_joint(tool_mass_g=100)
    assert unknown(kin.hold_verdict(robot, {"j1": 0}, 0)) == []
    for end in ("lower_rad", "upper_rad"):
        del robot["joints"][0]["limits"][end]
    held = kin.hold_verdict(robot, {"j1": 0}, 0)
    assert held["verdict"] == "holds"
    assert unknown(held) == ["limits unknown for joint 'j1'"]
    assert any("no harness record" in c for c in held["caveats"])


def test_the_cable_line_claims_no_more_than_the_record(cable):
    assert "harness checked" in kin.harness_status(arm())
    cable(permits_full_travel=True)
    assert "harness checked" in kin.harness_status(arm())
    for run, open_joint in (
            ({"permits_full_travel": None}, "j1"),
            ({"permits_full_travel": False}, "j1"),
            ({"crosses": ["j1", "j2"], "travel_limit": [STOP]}, "j2"),
            ({"travel_limit": [{k: v for k, v in STOP.items() if k != "upper_rad"}]}, "j1")):
        cable(**run)
        line = kin.harness_status(arm())
        assert "nobody has said" in line and f"'wrist' across joint '{open_joint}'" in line
        assert line.count("across joint") == 1
        assert any(line == c for c in kin.fk_verdict(arm(), {})["caveats"])


def test_a_record_with_no_cable_across_a_joint_is_not_a_missing_record(cable):
    cable(crosses=[])
    assert kin.harness_status(arm()) == "harness declares no runs crossing joints"
    record = kin.ROOT / "data" / "harnesses" / "h.json"
    record.write_text(json.dumps({"robot_id": "planar", "source": SRC}), encoding="utf-8")
    assert kin.harness_status(arm()) == "harness declares no runs crossing joints"
    assert "no harness record" in kin.harness_status({**arm(), "robot_id": "another"})


def test_a_limit_nobody_sourced_refuses_no_pose_and_carries_no_reach():
    robot = arm()
    robot["joints"][0]["limits"]["source"] = {"citation": "TODO(source)"}
    kin.check_pose(robot, {"j1": 3.0})
    assert unknown(kin.fk_verdict(robot, {"j1": 3.0})) == ["limits unknown for joint 'j1'"]
    verdict = kin.reach_verdict(robot, (200.0, 0.0, 0.0), 5.0, 50, 0)
    assert verdict["verdict"] == "incomplete" and "TODO(source)" in verdict["detail"]
    assert verdict["missing"] == "the limits of joint 'j1'"


def test_a_continuous_joint_turns_as_far_as_it_likes():
    robot = arm()
    robot["joints"][0].update(type="continuous", limits={"effort_nm": 2, "source": SRC})
    kin.check_pose(robot, {"j1": 40.0})
    assert unknown(kin.fk_verdict(robot, {})) == []


def test_every_pose_from_reach_is_accepted():
    third = math.pi / 3
    for robot in (arm(-third, third), linked(3), linked(-7, .1), linked(300)):
        top = {"j1": kin.travel(robot)["j1"][1][0]}
        if "mimic" not in robot["joints"][1]:
            top["j2"] = third
        verdict = kin.reach_verdict(robot, tool_at(robot, top), 1.0, 20, 0)
        assert verdict["verdict"] == "reachable"
        kin.check_pose(robot, verdict["pose"])


# ------------------------------------------------------------- where the joints stand

def test_leaving_the_leader_out_is_the_same_as_setting_it_to_zero():
    robot = linked(1, .4)
    assert tool_at(robot, {}) == tool_at(robot, {"j1": 0.0})
    close(tool_at(robot, {}), (100 + 100 * math.cos(.4), 100 * math.sin(.4), 0))


def test_a_chain_of_followers():
    robot = linked(2, .1)
    robot["links"].append(dict(robot["links"][2], link_id="l3"))
    robot["joints"].append(dict(copy.deepcopy(robot["joints"][1]), joint_id="j3", parent="l2",
                                child="l3", mimic={"joint": "j2", "multiplier": -3, "offset": .5}))
    assert kin.resolve_pose(robot, {"j1": .1})["j3"] == pytest.approx(-3 * (2 * .1 + .1) + .5)


@pytest.mark.parametrize("leaders, missing", [
    (("j2", "j1"), "joint 'j1'"),      # a loop: each follows the other
    ((None, "ghost"), "joint 'ghost'"),  # it follows a joint the record does not have
])
def test_a_follower_that_nothing_places_is_incomplete(leaders, missing):
    robot = arm()
    for joint, leader in zip(robot["joints"], leaders):
        joint["mimic"] = {"joint": leader} if leader else None
    kin.check_pose(robot, {"j1": .5})
    for verdict in (kin.fk_verdict(robot, {"j1": .5}), kin.hold_verdict(robot, {"j1": .5}, 0),
                    kin.reach_verdict(robot, (200.0, 0.0, 0.0), 5.0, 50, 0)):
        assert verdict["verdict"] == "incomplete" and verdict["missing"] == missing


# ------------------------------------------------------------- reach

def test_reach_does_not_take_a_follower_past_its_limit():
    robot = linked(1, lower_rad=-.5, upper_rad=.5)
    robot["joints"][0]["limits"].update(lower_rad=-3.0, upper_rad=3.0)
    verdict = kin.reach_verdict(robot, tool_at(robot, {"j1": 2.0}), 2.0, 2000, 0)
    assert verdict["verdict"] == "no-sample-reached-it"
    assert any("limit of joint 'j2'" in c for c in verdict["caveats"])


def test_reach_stops_where_the_cable_stops(cable):
    robot = arm()
    verdict = kin.reach_verdict(robot, tool_at(robot, {"j1": .9}), 2.0, 2000, 0)
    assert verdict["verdict"] == "no-sample-reached-it"
    assert any("cable run 'wrist'" in c for c in verdict["caveats"])


@pytest.mark.parametrize("stops, tried", [
    ((-9.0, 9.0), (-math.pi, math.pi)),
    ((-9.0, 1.0), (1 - 2 * math.pi, 1.0)),      # to point at 2 rad it turns back, to 2 - 2 pi
    ((4.0, 12.0), (4.0, 4 + 2 * math.pi)),
    ((0.0, 6.0), (0.0, 6.0)),
    ((-9.0, -4.0), (-9.0, -4.0)),
])
def test_reach_tries_every_way_a_cable_lets_a_free_joint_point(cable, stops, tried):
    cable(travel_limit=[dict(STOP, lower_rad=stops[0], upper_rad=stops[1])])
    robot = arm()
    robot["joints"][0].update(type="continuous", limits=None)
    (_, lower, upper), _ = kin.sample_ranges(robot)
    assert (lower, upper) == tried
    # The cable is named where it ended the search, and only there.
    assert len(kin.narrowed(robot)) == len({lower, upper} & set(stops))
    for _, pose in kin.sample_workspace(robot, 5, 0):
        kin.check_pose(robot, pose)


def test_reach_turns_a_joint_as_often_as_the_one_that_follows_it_allows():
    robot = linked(.1)      # like a screw and its nut: ten radians of j1 are one of j2
    robot["joints"][0].update(type="continuous", limits=None)
    assert [(lo, hi) for _, lo, hi in kin.sample_ranges(robot)] == [(-10.0, 10.0)]
    assert [c.split(": ")[1] for c in kin.narrowed(robot)] == [
        "the limit of joint 'j2' stops it there"] * 2
    robot["joints"][1].update(type="continuous", limits=None)
    assert [(lo, hi) for _, lo, hi in kin.sample_ranges(robot)] == [(-math.pi, math.pi)]
    assert kin.narrowed(robot) == []


def test_reach_needs_the_limits_of_a_follower_too():
    robot = linked(1)
    robot["joints"][1]["limits"] = None
    verdict = kin.reach_verdict(robot, (200.0, 0.0, 0.0), 5.0, 50, 0)
    assert verdict["verdict"] == "incomplete" and "'j2'" in verdict["missing"]


def test_reach_names_the_joint_that_nothing_bounds():
    one_sided, floating = arm(), arm()
    del one_sided["joints"][0]["limits"]["lower_rad"]
    floating["joints"][0].update(type="floating", limits=None)
    for robot, why in ((one_sided, "present but incomplete"), (floating, "not bounded")):
        verdict = kin.reach_verdict(robot, (200.0, 0.0, 0.0), 5.0, 50, 0)
        assert verdict["verdict"] == "incomplete" and verdict["missing"] == "joint 'j1'"
        assert why in verdict["detail"]


def test_reach_says_so_when_no_pose_is_left():
    robot = linked(1, lower_rad=2.0, upper_rad=3.0)
    verdict = kin.reach_verdict(robot, (200.0, 0.0, 0.0), 5.0, 50, 0)
    assert verdict["verdict"] == "incomplete" and "'j1'" in verdict["missing"]


def test_every_pose_that_reach_tries_is_one_the_robot_can_take():
    robot = arm(.5, 1.0)
    robot.pop("tool")
    first = robot["joints"][0]
    robot["links"], robot["joints"] = robot["links"][:1], []
    for i in range(14):
        robot["links"].append({"link_id": f"l{i}", "part_id": "mechanical/x", "source": SRC})
        robot["joints"].append(dict(copy.deepcopy(first), joint_id=f"j{i:02d}", child=f"l{i}",
                                    parent="base" if i == 0 else f"l{i - 1}"))
    poses = [pose for _, pose in kin.sample_workspace(robot, 5, 0)]
    assert len(poses) == 4101 and all(len(pose) == 14 for pose in poses)
    for pose in poses[::500] + poses[-5:]:
        kin.check_pose(robot, pose)
