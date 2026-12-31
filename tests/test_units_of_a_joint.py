"""A joint that turns is measured in radians and newton-metres, one that slides in millimetres
and newtons (ADR-0032). Before, 90 mm on a hinge were taken as 90 rad, and the 40 N of a slide
came out of a URDF file as 40 N·m. Known answers throughout."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import emit_rust  # noqa: E402
import kinematics as kin  # noqa: E402
import test_validate as checks  # noqa: E402
import urdf  # noqa: E402
import validate  # noqa: E402
from test_kinematics import SRC, close, planar_arm, single_joint, tool_at  # noqa: E402
from test_pose_rule import arm, cable, linked, refusal, unknown  # noqa: E402, F401
from test_urdf import exportable_robot, imported  # noqa: E402

TURNS = {"lower_rad": -1.5, "upper_rad": 1.5, "effort_nm": 2.0, "velocity_rad_s": 3.0}
SLIDES = {"lower_mm": -10, "upper_mm": 20, "effort_n": 40.0, "velocity_mm_s": 500.0}
EACH = pytest.mark.parametrize("jtype, own, other", [("revolute", TURNS, SLIDES),
                                                     ("prismatic", SLIDES, TURNS)])


def one_joint(jtype, **limits):
    """A base and an arm, with one joint between them."""
    robot = checks.robot()
    robot["joints"][0].update(type=jtype, limits={**limits, "source": SRC})
    return robot


def faults(jtype, **limits):
    return checks.run("robot", one_joint(jtype, **limits)).failures


def stops(limits):
    return {field: value for field, value in limits.items() if field[:5] in ("lower", "upper")}


# ------------------------------------------------------------- the check of a record

def test_the_schema_has_these_numbers_and_no_others():
    """A field that one side knows and the other does not is read by nobody."""
    schema = json.loads((ROOT / "schema" / "robot.schema.json").read_text(encoding="utf-8"))
    limits = schema["$defs"]["joint"]["properties"]["limits"]["properties"]
    assert {*limits} - {"source"} == {*validate.TURNS.values(), *validate.SLIDES.values()}
    assert {*validate.TURNS.values()} == {*TURNS} and {*validate.SLIDES.values()} == {*SLIDES}


@EACH
def test_its_own_units_pass(jtype, own, other):
    assert faults(jtype, **own) == []


@EACH
def test_each_number_in_the_other_unit_is_refused(jtype, own, other):
    for (field, value), instead in zip(other.items(), own):
        fault, = faults(jtype, **own, **{field: value})
        assert f": {field} is for a joint that" in fault and f"use {instead} (ADR-0032)" in fault


@EACH
def test_all_of_them_on_one_joint_are_one_fault(jtype, own, other):
    fault, = faults(jtype, **other)
    assert ", ".join(other) in fault and ", ".join(own) in fault


def test_only_the_number_in_the_wrong_unit_is_named():
    fault, = faults("revolute", lower_rad=-1, upper_mm=90)
    assert "upper_mm" in fault and "lower_" not in fault


def test_an_angle_that_is_no_angle_is_not_measured_as_one():
    """90 on a slide is not 90 degrees by mistake, and one fault says all there is to say."""
    fault, = faults("prismatic", lower_rad=0, upper_rad=90)
    assert "use lower_mm, upper_mm" in fault


def test_a_joint_without_stops_is_told_so_once():
    fault, = faults("continuous", lower_mm=-5, upper_mm=5)
    assert "it turns without stops" in fault
    fault, = faults("continuous", effort_n=40)
    assert ": effort_n is for a joint that slides" in fault


@EACH
def test_a_cable_stops_a_joint_in_the_unit_of_that_joint(jtype, own, other, tmp_path):
    def said(limits):
        run = {"run_id": "wrist", "crosses": ["j1"], "permits_full_travel": False, "travel_limit": [
            {"joint_id": "j1", **stops(limits), "how_determined": "measured"}]}
        for kind, record in (("robots", one_joint(jtype, **own)), ("harnesses", {
                "schema_version": 0, "harness_id": "h", "robot_id": "fixture", "source": SRC,
                "routing": [run]})):
            (tmp_path / kind).mkdir(exist_ok=True)
            (tmp_path / kind / "x.json").write_text(json.dumps(record), encoding="utf-8")
        report = validate.Report()
        validate.check_data(tmp_path, report)
        return report.failures

    assert said(own) == []
    fault, = said(other)
    assert "travel_limit of joint 'j1'" in fault and "ADR-0032" in fault


# --------------------------------------------------------------- the calculations

def with_limits(robot, which, **limits):
    robot["joints"][which]["limits"] = {**limits, "source": SRC}
    return robot


def test_reach_samples_no_joint_between_stops_in_the_wrong_unit():
    robot = with_limits(planar_arm(), 0, lower_mm=-1, upper_mm=1)
    answer = kin.reach_verdict(robot, (200, 0, 0), 20, 2000, 1)
    assert (answer["verdict"], answer["missing"]) == ("incomplete", "joint 'j1'")
    assert "lower_mm, upper_mm are for a joint that slides" in answer["detail"]


def test_a_stop_in_the_wrong_unit_is_not_called_too_large():
    """In radians, 90 is more than any joint turns. On a slide it is no angle at all."""
    robot = with_limits(planar_arm(), 0, lower_rad=-90, upper_rad=90)
    robot["joints"][0]["type"] = "prismatic"
    answer = kin.reach_verdict(robot, (200, 0, 0), 20, 2000, 1)
    assert (answer["verdict"], answer["missing"]) == ("incomplete", "joint 'j1'")
    assert "lower_rad, upper_rad are for a joint that turns" in answer["detail"]


def test_half_a_range_in_each_unit_is_no_range():
    robot = with_limits(planar_arm(), 0, lower_rad=-1, upper_mm=90)
    assert kin.reach_verdict(robot, (200, 0, 0), 20, 2000, 1)["verdict"] == "incomplete"


def test_a_stop_in_the_wrong_unit_turns_no_pose_away():
    """1 mm says nothing about 2 rad. How far the joint goes is unknown, and the answer says so."""
    robot = with_limits(planar_arm(), 0, lower_mm=-1, upper_mm=1)
    answer = kin.fk_verdict(robot, {"j1": 2.0, "j2": 0.0})
    assert unknown(answer) == ["limits unknown for joint 'j1'"]


def test_a_slide_is_held_to_its_millimetres():
    robot = with_limits(planar_arm(), 1, lower_rad=-9, upper_rad=9, lower_mm=0, upper_mm=50)
    robot["joints"][1]["type"] = "prismatic"
    close(tool_at(robot, {"j1": 0, "j2": 25}), (200, 0, 25))
    assert "'j2' at 60 mm" in refusal(robot, {"j1": 0, "j2": 60})


def test_a_slide_with_its_own_stops_is_not_called_unknown():
    robot = with_limits(planar_arm(), 1, lower_mm=0, upper_mm=50)
    robot["joints"][1]["type"] = "prismatic"
    assert unknown(kin.fk_verdict(robot, {"j1": 0, "j2": 25})) == []


def test_a_cable_stops_a_slide_in_millimetres(cable):  # noqa: F811
    cable(crosses=["j2"], travel_limit=[{"joint_id": "j2", "lower_mm": 0, "upper_mm": 20,
                                         "how_determined": "measured"}])
    robot = with_limits(arm(), 1, lower_mm=0, upper_mm=50)
    robot["joints"][1]["type"] = "prismatic"
    kin.check_pose(robot, {"j1": 0, "j2": 15})
    assert "'j2' at 30 mm" in refusal(robot, {"j1": 0, "j2": 30})
    assert "over-claims" not in kin.harness_status(robot)


def test_a_cable_stop_in_the_wrong_unit_is_one_nobody_gave(cable):  # noqa: F811
    cable(travel_limit=[{"joint_id": "j1", "lower_mm": -.2, "upper_mm": .2,
                         "how_determined": "measured"}])
    kin.check_pose(arm(), {"j1": .3})
    assert "over-claims" in kin.harness_status(arm())


@pytest.mark.parametrize("jtype", ["revolute", "continuous"])
@pytest.mark.parametrize("robot, name", [
    (single_joint(effort_nm=10, tool_mass_g=1000), "j1"),
    (with_limits(linked(effort_nm=1), 0, lower_rad=-1, upper_rad=1, effort_nm=1), "j2")])
def test_a_joint_that_turns_is_not_judged_past_a_force(robot, name, jtype):
    """The force is a limit somebody gave. No torque follows from it, so `hold` can neither use
    it nor leave it out (ADR-0025). The second robot has it on a joint that follows another."""
    robot = json.loads(json.dumps(robot))
    robot["joints"][-1]["type"] = jtype
    pose = {"j1": 0} if name == "j1" else {"j1": 0, "j2": 0}
    assert kin.hold_verdict(robot, pose, 0)["verdict"] == "holds"
    robot["joints"][-1]["limits"]["effort_n"] = 1.0
    answer = kin.hold_verdict(robot, pose, 0)
    assert (answer["verdict"], answer["missing"]) == ("incomplete", f"joint '{name}'")
    assert "effort_n is for a joint that slides" in answer["detail"]


# ------------------------------------------------------------------ URDF and Rust

LIMIT = '<limit lower="-0.01" upper="0.02" effort="40" velocity="0.5"/>'


def with_limit(jtype, limit=LIMIT):
    return imported(f"""
      <robot name="r"><link name="base"/><link name="arm"/>
        <joint name="j1" type="{jtype}"><parent link="base"/><child link="arm"/>
          <axis xyz="0 0 1"/>{limit}</joint></robot>""")


def test_a_slide_is_imported_in_millimetres_and_newtons():
    robot, notes = with_limit("prismatic")
    limits = robot["joints"][0]["limits"]
    assert limits.pop("source") and limits == SLIDES
    assert not any("limit" in note for note in notes)


def test_a_slide_is_exported_in_metres_and_newtons():
    xml, refusals = urdf.export_urdf(one_joint("prismatic", **SLIDES))
    assert refusals == [] and LIMIT in xml


@EACH
def test_export_refuses_a_number_in_the_other_unit(jtype, own, other):
    for field, value in other.items():
        xml, refusals = urdf.export_urdf(one_joint(jtype, **own, **{field: value}))
        assert xml is None and len(refusals) == 1
        assert f"joint 'j1': limits: {field} is for" in refusals[0]


def test_export_refuses_a_stop_that_is_null():
    """And one that is not there, which is how a record says that nobody knows it."""
    robot = exportable_robot()
    limits = robot["joints"][0]["limits"]
    limits["lower_rad"] = None
    xml, refusals = urdf.export_urdf(robot)
    assert xml is None
    assert refusals == ["joint 'j1': limits.lower_rad is null; it has to be a finite number"]
    del limits["lower_rad"]
    xml, refusals = urdf.export_urdf(robot)
    assert xml is None and "no travel bounds" in refusals[0]


@pytest.mark.parametrize("jtype", ["fixed", "floating", "planar"])
def test_a_limit_with_no_unit_is_not_imported(jtype):
    """URDF gives the four numbers a unit for a joint that turns or slides, and for no other."""
    robot, notes = with_limit(jtype)
    assert not robot["joints"][0].get("limits")
    assert len([note for note in notes if "<limit>" in note and "'j1'" in note]) == 1


def test_the_rust_binding_carries_a_slide_in_its_own_units():
    text = emit_rust.render_limits({**SLIDES, "source": SRC})
    assert "effort_n: Some(40.0_f64)" in text and "velocity_mm_s: Some(500.0_f64)" in text
    assert "effort_nm: None" in text and "velocity_rad_s: None" in text


def test_the_rust_binding_carries_a_cable_stop_of_a_slide():
    text = emit_rust.render_run({"run_id": "w", "crosses": ["j1"], "travel_limit": [
        {"joint_id": "j1", "lower_mm": 0, "upper_mm": 20, "how_determined": "measured"}]})
    assert "lower_mm: Some(Millimetres(0.0_f64)), upper_mm: Some(Millimetres(20.0_f64))" in text
    assert "lower: None, upper: None" in text
