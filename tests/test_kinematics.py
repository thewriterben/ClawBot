#!/usr/bin/env python3
"""Known-answer tests for FK, reachability and static capacity.

Known answers, not pinned outputs — OpenDesignCore's distinction, and the reason
its `tests/reference/` exists. A pinned output test tells you the code still does
what it did; a known-answer test tells you it does the right thing. A 1 kg mass on
a 100 mm arm loads the joint with 0.980665 N.m because g is 9.80665 m/s^2, and
that is true whether or not this code has ever run.

    python tests/test_kinematics.py
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import kinematics as kin  # noqa: E402

SRC = {"citation": "test fixture"}
TOL = 1e-9


def planar_arm(tool=True) -> dict:
    """Two 100 mm links rotating about z. Every pose below is hand-computable."""
    robot = {
        "schema_version": 0, "robot_id": "planar", "kind": "arm", "base_link": "base", "tool": None,
        "links": [
            {"link_id": "base", "part_id": "mechanical/x", "source": SRC},
            {"link_id": "l1", "part_id": "mechanical/x", "mass_g": 0, "source": SRC},
            {"link_id": "l2", "part_id": "mechanical/x", "mass_g": 0, "source": SRC},
        ],
        "joints": [
            {"joint_id": "j1", "type": "revolute", "parent": "base", "child": "l1",
             "origin": {}, "axis": {"x": 0, "y": 0, "z": 1},
             "limits": {"lower_rad": -math.pi, "upper_rad": math.pi, "source": SRC},
             "source": SRC},
            {"joint_id": "j2", "type": "revolute", "parent": "l1", "child": "l2",
             "origin": {"xyz_mm": {"x": 100, "y": 0, "z": 0}},
             "axis": {"x": 0, "y": 0, "z": 1},
             "limits": {"lower_rad": -math.pi, "upper_rad": math.pi, "source": SRC},
             "source": SRC},
        ],
        "source": SRC,
    }
    if tool:
        robot["tool"] = {"offset": {"xyz_mm": {"x": 100, "y": 0, "z": 0}},
                         "tool_id": "probe", "attached_to": "l2", "mass_g": 0,
                         "source": SRC}
    return robot


def tool_at(robot, pose):
    frames = kin.forward_kinematics(robot, pose)
    return kin.position(kin.tool_matrix(robot, frames)[0])


def close(got, want, tol=1e-6):
    assert all(abs(g - w) < tol for g, w in zip(got, want)), f"{got} != {want}"


# ------------------------------------------------------------------------ the maths

def test_zero_pose_is_fully_extended():
    close(tool_at(planar_arm(), {"j1": 0, "j2": 0}), (200, 0, 0))


def test_base_joint_rotates_the_whole_chain():
    close(tool_at(planar_arm(), {"j1": math.pi / 2, "j2": 0}), (0, 200, 0))


def test_second_joint_rotates_only_what_is_below_it():
    """The elbow bends: the first link stays on x, the second turns onto y."""
    close(tool_at(planar_arm(), {"j1": 0, "j2": math.pi / 2}), (100, 100, 0))


def test_folded_back_returns_to_the_first_joint():
    close(tool_at(planar_arm(), {"j1": 0, "j2": math.pi}), (0, 0, 0))


def test_tool_offset_changes_the_answer():
    """ADR-0003's whole point: a reach answer without its tool offset is meaningless."""
    close(tool_at(planar_arm(tool=False), {"j1": 0, "j2": 0}), (100, 0, 0))
    close(tool_at(planar_arm(tool=True), {"j1": 0, "j2": 0}), (200, 0, 0))


def test_prismatic_joint_translates_along_its_axis():
    robot = planar_arm(tool=False)
    robot["joints"][1] = {"joint_id": "j2", "type": "prismatic", "parent": "l1",
                          "child": "l2", "origin": {"xyz_mm": {"x": 100, "y": 0, "z": 0}},
                          "axis": {"x": 0, "y": 0, "z": 1},
                          "limits": {"lower_mm": 0, "upper_mm": 50, "source": SRC},
                          "source": SRC}
    close(tool_at(robot, {"j1": 0, "j2": 25}), (100, 0, 25))


def test_mimic_joint_follows_and_is_not_free():
    """ADR-0008: a mimicking joint is not independently commandable."""
    robot = planar_arm(tool=False)
    robot["joints"][1]["mimic"] = {"joint": "j1", "multiplier": -1}
    assert [j["joint_id"] for j in kin.free_joints(robot)] == ["j1"]
    # j1 = pi/2 turns the base; j2 = -pi/2 turns the second link back onto x
    close(tool_at(robot, {"j1": math.pi / 2}), (0, 100, 0))


def test_a_point_short_of_an_axis_has_no_distance():
    """It once had one. The axis that was left out was not compared, so a target of two
    numbers counted as reached by every sample above it and below it."""
    assert kin.distance((0, 0, 0), (2, 3, 6)) == 7
    for point in ((2,), (2, 3), (2, 3, 6, 0)):
        try:
            kin.distance((0, 0, 0), point)
        except ValueError:
            continue
        raise AssertionError(f"{point} is not a point in space, and it got a distance")


def test_a_target_is_read_as_millimetres_in_the_order_x_y_z():
    assert kin.parse_target("100, -20.5,3e1") == (100, -20.5, 30)


# ------------------------------------------------------ ADR-0003: incomplete answers

def test_unknown_limits_make_reach_incomplete_and_name_the_joint():
    robot = planar_arm()
    robot["joints"][1]["limits"] = None
    verdict = kin.reach_verdict(robot, (150, 0, 0), 5.0, 100, 0)
    assert verdict["verdict"] == "incomplete"
    assert "j2" in verdict["missing"]
    assert "never unlimited" in verdict["detail"]


def test_floating_joint_makes_fk_incomplete():
    robot = planar_arm()
    robot["joints"][0] = {"joint_id": "j1", "type": "floating", "parent": "base",
                          "child": "l1", "origin": {}, "source": SRC}
    try:
        kin.forward_kinematics(robot, {})
    except kin.Incomplete as exc:
        assert "localization" in exc.detail
        return
    raise AssertionError("a floating joint should not silently evaluate")


# ------------------------------------------------------- ADR-0013: sampled workspace

def test_a_reachable_point_is_a_claim_with_the_pose_that_got_there():
    """Target taken from a real FK evaluation, so it is reachable by construction —
    the test is whether sampling finds it, not whether the point exists."""
    robot = planar_arm()
    target = tool_at(robot, {"j1": 0.4, "j2": 0.7})
    verdict = kin.reach_verdict(robot, target, 5.0, 20000, 0)
    assert verdict["verdict"] == "reachable", verdict
    assert "pose" in verdict
    assert verdict["nearest_sample_mm"] <= 5.0


def test_an_unreached_point_is_not_called_unreachable():
    """The refusal ADR-0013 is built on. A sampled set only proves the positive."""
    verdict = kin.reach_verdict(planar_arm(), (5000, 0, 0), 1.0, 200, 0)
    assert verdict["verdict"] == "no-sample-reached-it"
    assert "NOT a claim" in verdict["detail"]
    assert verdict["samples"] > 0


def test_every_verdict_carries_its_five_assumptions():
    verdict = kin.reach_verdict(planar_arm(), (200, 0, 0), 1.0, 200, 0)
    assert verdict["relative_to"] == "base"
    assert "probe" in verdict["tool_offset"]
    assert verdict["seed"] == 0 and verdict["samples"] > 0
    assert any("NOT a collision result" in c for c in verdict["caveats"])
    assert any("harness" in c or "cable" in c for c in verdict["caveats"])


def test_sampling_is_deterministic_for_a_given_seed():
    a = kin.reach_verdict(planar_arm(), (150, 50, 0), 3.0, 500, 7)
    b = kin.reach_verdict(planar_arm(), (150, 50, 0), 3.0, 500, 7)
    assert a == b
    c = kin.reach_verdict(planar_arm(), (150, 50, 0), 3.0, 500, 8)
    assert c["nearest_sample_mm"] != a["nearest_sample_mm"]


def test_limit_extremes_are_always_sampled():
    """A uniform draw reaches a corner of an n-joint space with probability ~0."""
    points = kin.sample_workspace(planar_arm(), 0, 0)
    assert len(points) == 4                      # 2 joints, 2 limits each
    assert any(abs(p[0] - 0.0) < 1e-6 and abs(p[1]) < 1e-6 for p, _ in points)


# --------------------------------------------------------- ADR-0004: static capacity

def with_actuator(monkey_value, volts=None):
    kin.load_actuator = lambda aid: monkey_value
    kin.supply_volts = lambda robot_id: volts


AT_ITS_JOINT = {"x": 0, "y": 0, "z": 0}


def single_joint(effort_nm=10.0, link_mass_g=0, tool_mass_g=0, arm_mm=100) -> dict:
    """One revolute joint about y at the origin, with the mass `arm_mm` out along x."""
    return {
        "schema_version": 0, "robot_id": "lever", "kind": "arm", "base_link": "base",
        "links": [
            {"link_id": "base", "part_id": "mechanical/x", "source": SRC},
            {"link_id": "l1", "part_id": "mechanical/x", "mass_g": link_mass_g,
             "source": SRC},
        ],
        "joints": [
            {"joint_id": "j1", "type": "revolute", "parent": "base", "child": "l1",
             "origin": {}, "axis": {"x": 0, "y": 1, "z": 0},
             "limits": {"lower_rad": -1.5, "upper_rad": 1.5, "effort_nm": effort_nm,
                        "source": SRC},
             "source": SRC},
        ],
        "tool": {"offset": {"xyz_mm": {"x": arm_mm, "y": 0, "z": 0}},
                 "attached_to": "l1", "mass_g": tool_mass_g,
                 "center_of_mass_mm": {"x": arm_mm, "y": 0, "z": 0}, "source": SRC},
        "source": SRC,
    }


def test_one_kilogram_at_one_hundred_millimetres():
    """1 kg * 9.80665 m/s^2 * 0.1 m = 0.980665 N.m. True before this code existed."""
    verdict = kin.hold_verdict(single_joint(tool_mass_g=1000), {"j1": 0}, 0)
    assert verdict["verdict"] == "holds"
    assert abs(verdict["joints"][0]["static_load_nm"] - 0.980665) < 1e-4


def test_load_falls_to_zero_when_the_arm_hangs_straight_down():
    """The reason ADR-0004 deleted scalar payload_kg: capacity is a function of pose.
    Same mass, same arm, quarter turn — the lever arm goes to zero."""
    robot = single_joint(tool_mass_g=1000)
    extended = kin.hold_verdict(robot, {"j1": 0}, 0)["joints"][0]["static_load_nm"]
    hanging = kin.hold_verdict(robot, {"j1": math.pi / 2}, 0)["joints"][0]["static_load_nm"]
    assert abs(extended - 0.980665) < 1e-4
    assert abs(hanging) < 1e-4


def test_load_scales_linearly_with_the_lever_arm():
    at_100 = kin.hold_verdict(single_joint(tool_mass_g=1000, arm_mm=100),
                              {"j1": 0}, 0)["joints"][0]["static_load_nm"]
    at_200 = kin.hold_verdict(single_joint(tool_mass_g=1000, arm_mm=200),
                              {"j1": 0}, 0)["joints"][0]["static_load_nm"]
    assert abs(at_200 - 2 * at_100) < 1e-4


def with_weight(robot, mass_g, at_mm) -> dict:
    """The robot with one more weight bolted to l1, this far out along x."""
    robot["links"].append({"link_id": "weight", "part_id": "mechanical/x",
                           "mass_g": mass_g, "center_of_mass_mm": AT_ITS_JOINT,
                           "source": SRC})
    robot["joints"].append({"joint_id": "bolt", "type": "fixed", "parent": "l1",
                            "child": "weight", "source": SRC,
                            "origin": {"xyz_mm": {"x": at_mm, "y": 0, "z": 0}}})
    return robot


def elbow_arm() -> dict:
    """A second joint 100 mm out, with 1 kg right there and a tool of 1 kg 200 mm on."""
    robot = single_joint(tool_mass_g=1000, arm_mm=200)
    shoulder = robot["joints"][0]
    robot["links"].append({"link_id": "l2", "part_id": "mechanical/x", "mass_g": 1000,
                           "center_of_mass_mm": AT_ITS_JOINT, "source": SRC})
    robot["joints"].append({**shoulder, "joint_id": "j2", "parent": "l1", "child": "l2",
                            "origin": {"xyz_mm": {"x": 100, "y": 0, "z": 0}},
                            "limits": {**shoulder["limits"],
                                       "lower_rad": -math.pi, "upper_rad": math.pi}})
    robot["tool"]["attached_to"] = "l2"
    return robot


def loads(robot, pose) -> dict:
    return {j["joint_id"]: j["static_load_nm"]
            for j in kin.hold_verdict(robot, pose, 0)["joints"]}


def test_weights_on_the_two_sides_of_a_joint_pull_against_each_other():
    """1 kg at +100 mm turns the joint with 0.980665 N.m, and at -100 mm turns it back."""
    for mass_g, at_mm, load_nm in ((1000, -100, 0), (500, -100, 0.4903),
                                   (2000, -100, 0.9807), (1000, 100, 1.9613)):
        robot = with_weight(single_joint(tool_mass_g=1000), mass_g, at_mm)
        assert loads(robot, {}) == {"j1": load_nm}, (mass_g, at_mm)


def test_a_forearm_folded_back_past_the_shoulder_takes_load_off_it():
    """Straight, the two weights are 100 and 300 mm out from the shoulder: 0.4 kg.m. Folded
    back they are at 100 and -100 mm: nothing. The elbow carries its 0.2 kg.m both times."""
    assert loads(elbow_arm(), {}) == {"j1": 3.9227, "j2": 1.9613}
    assert loads(elbow_arm(), {"j2": math.pi}) == {"j1": 0, "j2": 1.9613}


def lifted(robot, pose) -> float:
    """The work it took to bring the weights to their heights, in N.m: m * g * z, added up."""
    frames = kin.forward_kinematics(robot, pose)
    carrier = kin.tool_matrix(robot, frames)[1]
    work = 0
    for part, link in [(robot["tool"], carrier)] + [(l, l["link_id"]) for l in robot["links"]]:
        if part.get("mass_g"):
            *turn, height_mm = frames[link][2]             # the row that gives z
            height_mm += sum(t * part["center_of_mass_mm"][k] for t, k in zip(turn, "xyz"))
            work += part["mass_g"] / 1000 * 9.80665 * height_mm / 1000
    return work


def test_the_load_is_the_work_of_turning_the_joint_a_little():
    """The same loads by another road, with no lever arm and no axis in it."""
    robot = with_weight(elbow_arm(), 1700, -140)
    robot["joints"][1]["axis"] = {"x": 1, "y": 2, "z": 0}
    robot["links"][2]["center_of_mass_mm"] = {"x": 70, "y": 25, "z": -30}
    robot["tool"]["center_of_mass_mm"] = {"x": 150, "y": -40, "z": 60}
    for pose in {"j1": 0, "j2": 0}, {"j1": .4, "j2": -.9}, {"j1": -1.1, "j2": 2.6}:
        for jid, load_nm in loads(robot, pose).items():
            up, down = (lifted(robot, {**pose, jid: pose[jid] + turn})
                        for turn in (1e-4, -1e-4))
            assert abs(load_nm - abs(up - down) / 2e-4) < 1e-4, (pose, jid)
            assert load_nm > 0.1, "a load of nothing would prove little"


def test_a_payload_beyond_capacity_is_reported_not_rounded_away():
    verdict = kin.hold_verdict(single_joint(effort_nm=0.5), {"j1": 0}, payload_g=1000)
    assert verdict["verdict"] == "exceeds-capacity"
    assert verdict["binding_joint"] == "j1"


def test_the_bound_is_labelled_a_bound():
    """ADR-0004: the figure may never be printed without the word that bounds it."""
    verdict = kin.hold_verdict(single_joint(), {"j1": 0}, 0)
    assert verdict["bound"] == "STATIC UPPER BOUND"
    assert "NOT modelled" in verdict["bound_note"]


def test_missing_link_mass_is_incomplete_never_zero():
    robot = single_joint()
    robot["links"][1].pop("mass_g")
    verdict = kin.hold_verdict(robot, {"j1": 0}, 0)
    assert verdict["verdict"] == "incomplete"
    assert verdict["missing"] == "link mass"
    assert "never zero" in verdict["detail"]


def test_stall_only_actuator_makes_capacity_incomplete():
    """The XM430 case, end to end: a good datasheet and still no capacity answer."""
    robot = single_joint()
    robot["joints"][0].pop("limits")
    robot["joints"][0]["actuator_id"] = "xm430"
    original = kin.load_actuator
    original_volts = kin.supply_volts
    with_actuator({"actuator_id": "xm430",
                   "stall_torque_nm": [{"value": 3.8, "at_volts": 11.1},
                                       {"value": 4.1, "at_volts": 12.0},
                                       {"value": 4.8, "at_volts": 14.8}],
                   "continuous_torque_nm": None}, volts=12.0)
    try:
        verdict = kin.hold_verdict(robot, {"j1": 0}, 0)
    finally:
        kin.load_actuator, kin.supply_volts = original, original_volts
    assert verdict["verdict"] == "incomplete"
    assert "continuous_torque_nm" in verdict["detail"]
    assert "ADR-0004" in verdict["detail"]


def test_a_cited_continuous_torque_does_produce_an_answer():
    """The other half: when the evidence exists, the derivation runs."""
    robot = single_joint(tool_mass_g=500)
    robot["joints"][0].pop("limits")
    robot["joints"][0]["actuator_id"] = "measured"
    robot["joints"][0]["gear_ratio"] = 2
    original, original_volts = kin.load_actuator, kin.supply_volts
    with_actuator({"actuator_id": "measured",
                   "continuous_torque_nm": [{"value": 1.0, "at_volts": 12.0,
                                             "how_determined": "measured, 30 min to "
                                                               "thermal steady state"}]},
                  volts=12.0)
    try:
        verdict = kin.hold_verdict(robot, {"j1": 0}, 0)
    finally:
        kin.load_actuator, kin.supply_volts = original, original_volts
    assert verdict["verdict"] == "holds"
    assert verdict["joints"][0]["capacity_nm"] == 2.0        # 1.0 N.m through 2:1
    assert abs(verdict["joints"][0]["static_load_nm"] - 0.4903) < 1e-3


def test_floating_base_refuses_to_assume_which_way_is_down():
    """ADR-0009's sharp consequence."""
    robot = planar_arm(tool=False)
    robot["joints"][0] = {"joint_id": "j1", "type": "floating", "parent": "base",
                          "child": "l1", "origin": {}, "source": SRC}
    verdict = kin.hold_verdict(robot, {}, 0)
    assert verdict["verdict"] == "incomplete"
    assert verdict["missing"] == "base orientation"
    assert "flat-ground figure" in verdict["detail"]


# --------------------------------------------------- ADR-0014: the voltage is an index

TWO_ROW = {"actuator_id": "two-row", "continuous_torque_nm": [
    {"value": 1.0, "at_volts": 12.0, "how_determined": "datasheet continuous rating"},
    {"value": 1.3, "at_volts": 14.8, "how_determined": "datasheet continuous rating"}]}


def capacity_at(volts):
    robot = single_joint()
    robot["joints"][0].pop("limits")
    robot["joints"][0]["actuator_id"] = "two-row"
    original, original_volts = kin.load_actuator, kin.supply_volts
    with_actuator(TWO_ROW, volts=volts)
    try:
        return kin.hold_verdict(robot, {"j1": 0}, 0)
    finally:
        kin.load_actuator, kin.supply_volts = original, original_volts


def test_capacity_selects_the_row_matching_the_supply():
    """30% apart. Picking the wrong row is wrong by the width of the curve."""
    assert capacity_at(12.0)["joints"][0]["capacity_nm"] == 1.0
    assert capacity_at(14.8)["joints"][0]["capacity_nm"] == 1.3


def test_no_declared_supply_voltage_means_no_capacity_answer():
    """Picking a row on the author's behalf is the invisible choice ADR-0014 removes."""
    verdict = capacity_at(None)
    assert verdict["verdict"] == "incomplete"
    assert verdict["missing"] == "harness supply voltage"
    assert "invisible choice" in verdict["detail"]


def test_interpolation_between_published_rows_is_refused():
    """13 V sits between 12.0 and 14.8. Approximately linear is still a model."""
    verdict = capacity_at(13.0)
    assert verdict["verdict"] == "incomplete"
    assert "Interpolation is refused" in verdict["detail"]
    assert "12.0" in verdict["detail"] and "14.8" in verdict["detail"]


# ----------------------------------------- ADR-0018: the answer names its weakest input

def hold_with(actuator_doc):
    robot = single_joint(tool_mass_g=100)
    robot["joints"][0].pop("limits")
    robot["joints"][0]["actuator_id"] = "a"
    original, original_volts = kin.load_actuator, kin.supply_volts
    with_actuator(actuator_doc, volts=12.0)
    try:
        return kin.hold_verdict(robot, {"j1": 0}, 0)
    finally:
        kin.load_actuator, kin.supply_volts = original, original_volts


CONT = [{"value": 1.0, "at_volts": 12.0, "how_determined": "datasheet continuous rating"}]


def test_an_undeclared_basis_is_reported_as_unknown_not_assumed_exact():
    verdict = hold_with({"actuator_id": "a", "continuous_torque_nm": CONT})
    assert verdict["basis"] == "unknown"
    assert "undeclared" in verdict["basis_note"]


def test_a_model_typical_input_makes_the_whole_answer_model_typical():
    verdict = hold_with({"actuator_id": "a", "continuous_torque_nm": CONT,
                         "gearbox": {"basis": "model-typical", "spread_pct": 30}})
    assert verdict["basis"] == "model-typical"
    assert "PRODUCT LINE" in verdict["basis_note"]


def test_a_measured_input_says_so():
    verdict = hold_with({"actuator_id": "a", "continuous_torque_nm": CONT,
                         "gearbox": {"basis": "this-unit"}})
    assert verdict["basis"] == "this-unit"


def test_capacity_from_a_declared_effort_limit_has_no_actuator_basis():
    verdict = kin.hold_verdict(single_joint(tool_mass_g=100), {"j1": 0}, 0)
    assert verdict["basis"] == "no-actuator-inputs"


def test_efficiency_is_called_inapplicable_rather_than_missing():
    """ADR-0018: a running efficiency is the wrong quantity for a static hold,
    not an unmodelled one. The distinction is the whole finding."""
    verdict = kin.hold_verdict(single_joint(), {"j1": 0}, 0)
    assert "INAPPLICABLE" in verdict["bound_note"]
    assert "input speed" in verdict["bound_note"]
    assert "starting and backdriving torque" in verdict["bound_note"]


# ------------------------------------------ ADR-0028: placeholders do not compute

REAL_SRC = {"citation": "measured, digital caliper 0.01 mm"}
TODO_SRC = {"citation": "TODO(source)"}


def _two_joint_robot(joint_src, link_src=REAL_SRC, tool=None):
    """A minimal tree. Only the citations vary between cases."""
    return {
        "schema_version": 0, "robot_id": "r", "kind": "pan-tilt",
        "base_link": "base", "source": REAL_SRC,
        "links": [{"link_id": lid, "make": {"size_mm": {"x": 10, "y": 10, "z": 10},
                                            "material": "petg"},
                   "source": link_src} for lid in ("base", "arm")],
        "joints": [{"joint_id": "j", "type": "revolute", "parent": "base",
                    "child": "arm",
                    "origin": {"xyz_mm": {"x": 0, "y": 0, "z": 50}},
                    "axis": {"x": 0, "y": 0, "z": 1},
                    "limits": {"lower_rad": -1, "upper_rad": 1, "source": REAL_SRC},
                    "source": joint_src}],
        "tool": tool,
    }


def test_fk_refuses_over_a_placeholder_joint():
    """The defect this ADR exists for. fk used to return the sum of the
    placeholders, formatted exactly like a fact."""
    robot = _two_joint_robot(TODO_SRC)
    try:
        kin.forward_kinematics(robot, {})
    except kin.Incomplete as exc:
        assert "j" in exc.missing
        assert "TODO(source)" in exc.detail
    else:
        raise AssertionError("fk computed a pose from an unsourced origin")


def test_fk_computes_when_every_source_is_real():
    """Guards the gate itself: a refusal that fires on everything is not a gate."""
    frames = kin.forward_kinematics(_two_joint_robot(REAL_SRC), {})
    assert kin.position(frames["arm"])[2] == 50


def test_a_placeholder_on_something_unread_does_not_refuse():
    """Scope matters. fk reads joint origins, not link provenance, so a
    placeholder on a link must not refuse a computation that never touches it."""
    robot = _two_joint_robot(REAL_SRC, link_src=TODO_SRC)
    frames = kin.forward_kinematics(robot, {})
    assert kin.position(frames["arm"])[2] == 50


def test_hold_reads_links_so_a_placeholder_link_does_refuse():
    """The same link, for a derivation that does consume its mass."""
    robot = _two_joint_robot(REAL_SRC, link_src=TODO_SRC)
    verdict = kin.hold_verdict(robot, {}, 0.0)
    assert verdict["verdict"] == "incomplete"
    assert "link" in verdict["missing"]


def test_reach_refuses_over_a_placeholder():
    verdict = kin.reach_verdict(_two_joint_robot(TODO_SRC), None, 5.0, 32, 1)
    assert verdict["verdict"] == "incomplete"
    assert "TODO(source)" in verdict["detail"]


def test_the_refusal_says_why_a_caveat_would_not_do():
    """The wording is load-bearing: ADR-0003 lets assumptions ride inside an
    answer, and this explains why a placeholder is not one of those."""
    verdict = kin.reach_verdict(_two_joint_robot(TODO_SRC), None, 5.0, 32, 1)
    assert "wrong rather than provisional" in verdict["detail"].lower()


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
