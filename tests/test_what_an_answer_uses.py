"""What an answer may rest on, and what it has to say it did not check.

`hold` once said `holds` over a number nobody had sourced and over a lift it had never
looked at, and it crashed over an arm that hung on nothing. Known answers throughout:
1 kg at 100 mm pulls with 0.980665 N·m.
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import affordance  # noqa: E402
import kinematics as kin  # noqa: E402
import urdf  # noqa: E402
from test_kinematics import SRC, planar_arm, single_joint, with_weight  # noqa: E402

TODO = {"citation": "TODO(source)"}


@pytest.fixture
def data(monkeypatch, tmp_path):
    """A `data/` folder with nothing in it. Call it to write a record there."""
    monkeypatch.setattr(kin, "ROOT", tmp_path)

    def write(folder, **record):
        path = tmp_path / "data" / folder / f"{record.get('harness_id', 't')}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record), encoding="utf-8")

    return write


def cited(source, **part):
    """A part of a record with this source, or with none of its own."""
    return {**part, "source": source} if source else part


def hold(robot, payload_g=0):
    return kin.hold_verdict(robot, {}, payload_g)


def asked(robot, target):
    """What each command says about this robot."""
    return {"fk": kin.fk_verdict(robot, {}),
            "reach": kin.reach_verdict(robot, target, 20, 2000, 1),
            "hold": hold(robot),
            "can_it": affordance.affordance(robot, target, 0, 20, 2000, 1)}


# ------------------------------------- a number nobody has sourced (ADR-0028)

def follower(source):
    """j2 turns twice as far as j1, by a number with this source."""
    robot = planar_arm()
    for joint in robot["joints"]:
        joint["limits"].update(lower_rad=-1, upper_rad=1, effort_nm=5, velocity_rad_s=1)
    robot["joints"][1]["mimic"] = {"joint": "j1", "multiplier": 2, "source": source}
    return robot


def test_a_ratio_nobody_sourced_stops_every_answer():
    for command, answer in asked(follower(TODO), (200, 0, 0)).items():
        assert answer.get("verdict") == "incomplete", command
        assert answer["missing"] == "the mimic of joint 'j2'", command
    with pytest.raises(kin.Incomplete, match="the mimic of joint 'j2'"):
        kin.forward_kinematics(follower(TODO), {})        # whoever asks it directly
    xml, refusals = urdf.export_urdf(follower(TODO))
    assert xml is None and "the mimic of joint 'j2'" in refusals[0]


def test_the_same_ratio_with_a_source_stops_none():
    answers = asked(follower(SRC), (200, 0, 0))
    assert [a.get("verdict") for a in answers.values()] == [
        None, "reachable", "holds", "within-static-bound"]
    assert urdf.export_urdf(follower(SRC))[0]


def test_no_pose_is_turned_away_over_a_ratio_nobody_sourced():
    """0.9 rad puts j2 at 1.8, past its stop at 1, if the ratio is 2. Nobody has said it is."""
    with pytest.raises(ValueError, match="'j2'"):
        kin.check_pose(follower(SRC), {"j1": .9})
    kin.check_pose(follower(TODO), {"j1": .9})


def test_an_effort_nobody_sourced_is_no_capacity():
    robot = single_joint(tool_mass_g=1000)
    assert hold(robot)["verdict"] == "holds"
    robot["joints"][0]["limits"]["source"] = TODO
    assert hold(robot)["verdict"] == "incomplete"
    assert hold(robot)["missing"] == "the limits of joint 'j1'"
    # `fk` does not read them: it answers, and says that it does not know them.
    answer = kin.fk_verdict(robot, {})
    assert answer["tool_mm"] == [100, 0, 0]
    assert any("limits unknown for joint 'j1'" in c for c in answer["caveats"])


def motor(data, *rows, source=SRC):
    """The lever with 1 kg on it, turned by a motor that publishes these torques."""
    data("actuators", actuator_id="servo", source=source, continuous_torque_nm=[
        {"how_determined": "the maker's rating", **row} for row in rows])
    data("harnesses", robot_id="lever", source=SRC, power={"supply_volts": 12.0})
    robot = single_joint(tool_mass_g=1000)
    robot["joints"][0]["actuator_id"] = "servo"
    del robot["joints"][0]["limits"]["effort_nm"]
    return robot


@pytest.mark.parametrize("row, record, known", [
    (SRC, SRC, True), (None, SRC, True), (SRC, TODO, True),
    (TODO, SRC, False), (None, TODO, False)])
def test_a_torque_stands_on_its_own_source_or_else_on_the_record_s(data, row, record, known):
    answer = hold(motor(data, cited(row, at_volts=12.0, value=2.0), source=record))
    if known:
        assert answer["verdict"] == "holds" and answer["joints"][0]["capacity_nm"] == 2
    else:
        assert answer["verdict"] == "incomplete"
        assert answer["missing"] == "actuator 'servo' at 12.0 V"
        assert "TODO(source)" in answer["detail"]


def test_a_capacity_with_two_placeholders_names_both(data):
    robot = motor(data, cited(TODO, at_volts=12.0, value=2.0))
    robot["joints"][0]["limits"].update(effort_nm=3, source=TODO)
    assert hold(robot)["missing"] == "the limits of joint 'j1', actuator 'servo' at 12.0 V"


def test_what_hold_does_not_read_does_not_stop_it(data):
    """The row for another voltage, and limits that state no effort."""
    robot = motor(data, cited(TODO, at_volts=5.0, value=9.0), cited(SRC, at_volts=12.0, value=2.0))
    robot["joints"][0]["limits"]["source"] = TODO
    assert hold(robot)["verdict"] == "holds"


@pytest.mark.parametrize("power, record, known", [
    (SRC, SRC, True), (None, SRC, True), (SRC, TODO, True),
    (TODO, SRC, False), (None, TODO, False)])
def test_a_voltage_stands_on_its_own_source_or_else_on_the_record_s(data, power, record, known):
    robot = motor(data, {"at_volts": 12.0, "value": 2.0})
    data("harnesses", robot_id="lever", source=record, power=cited(power, supply_volts=12.0))
    answer = hold(robot)
    assert answer["supply_volts"] == (12.0 if known else None)
    assert answer["verdict"] == ("holds" if known else "incomplete")
    if not known:
        assert answer["missing"] == "harness supply voltage"
        assert "TODO(source)" in answer["detail"]


@pytest.mark.parametrize("name", ["a", "z"])     # read before the 12 V of t.json, or after it
@pytest.mark.parametrize("record, volts, gives", [
    ({"power": {"supply_volts": 12.0}}, 12.0, None),
    ({"power": {"supply_volts": 24.0}, "robot_id": "other"}, 12.0, None),
    ({"routing": []}, 12.0, None),                                      # cables, and no more
    ({"power": {"supply_volts": 24.0}}, None, "24.0 V"),
    ({"power": {"supply_volts": 12.0, "source": TODO}}, None, "none with a source"),
    ({"channels": [{"joint_id": "j1"}]}, None, "none with a source")])  # drives a joint
def test_the_harness_records_of_a_robot_have_to_agree(data, name, record, volts, gives):
    robot = motor(data, {"at_volts": 12.0, "value": 2.0}, {"at_volts": 24.0, "value": 4.0})
    data("harnesses", **{"harness_id": name, "robot_id": "lever", "source": SRC, **record})
    answers = asked(robot, (100, 0, 0))
    assert answers["hold"]["supply_volts"] == volts
    for answer in answers["hold"], answers["can_it"]:
        assert (answer["verdict"] == "incomplete") == (volts is None)
        if gives:
            assert answer["missing"] == "harness supply voltage"
            assert "t.json gives 12.0 V" in answer["detail"]
            assert f"{name}.json gives {gives}" in answer["detail"]


def test_two_voltages_do_not_stop_a_robot_that_needs_none(data):
    for name, volts in ("a", 12.0), ("b", 24.0):
        data("harnesses", harness_id=name, robot_id="lever", source=SRC,
             power={"supply_volts": volts})
    answer = hold(single_joint(tool_mass_g=1000))        # its limit says what it can carry
    assert answer["verdict"] == "holds" and answer["supply_volts"] is None


def test_a_counterweight_is_no_reason_for_a_cannot():
    """1 kg on either side of a joint that carries 0.5 N·m: half of what one of them needs."""
    robot = with_weight(single_joint(effort_nm=.5, tool_mass_g=1000), 1000, -100)
    answers = asked(robot, (100, 0, 0))
    assert answers["hold"]["verdict"] == "holds"
    assert answers["can_it"]["verdict"] == "within-static-bound"
    assert answers["can_it"]["margin_nm"] == .5


def test_a_tool_nobody_weighed_stops_the_answer():
    """2 kg at -100 mm are too much for this joint, unless the tool on its other side weighs
    enough. A tool of 0 g is an answer, and so is no tool. A weight left out is not."""
    robot = with_weight(single_joint(effort_nm=1, tool_mass_g=1500), 2000, -100)
    assert hold(robot)["joints"][0]["static_load_nm"] == 0.4903
    del robot["tool"]["mass_g"]
    answers = asked(robot, (100, 0, 0))
    for answer in answers["hold"], answers["can_it"]:
        assert answer["verdict"] == "incomplete" and answer["missing"] == "tool mass"
    for tool in {**robot["tool"], "mass_g": 0}, None:
        assert hold({**robot, "tool": tool})["verdict"] == "exceeds-capacity"


STOP = {"joint_id": "j1", "lower_rad": -.2, "upper_rad": .2, "how_determined": "measured"}


@pytest.mark.parametrize("limit, run, record, known", [
    (None, None, SRC, True), (SRC, TODO, TODO, True), (None, SRC, TODO, True),
    (TODO, SRC, SRC, False), (None, TODO, SRC, False), (None, None, TODO, False)])
def test_a_cable_stops_a_joint_only_with_a_source(data, limit, run, record, known):
    """What nobody has said stops nothing, and is listed (ADR-0029)."""
    data("harnesses", robot_id="planar", source=record, routing=[cited(
        run, run_id="wrist", crosses=["j1"], permits_full_travel=False,
        travel_limit=[cited(limit, **STOP)])])
    unsaid = any("'wrist' across joint 'j1': nobody has said" in c
                 for c in kin.pose_caveats(planar_arm()))
    assert unsaid is not known
    if known:
        with pytest.raises(ValueError, match="cable run 'wrist'"):
            kin.check_pose(planar_arm(), {"j1": .5})
    else:
        kin.check_pose(planar_arm(), {"j1": .5})


@pytest.mark.parametrize("source, known", [(SRC, True), (TODO, False)])
def test_full_travel_past_a_cable_is_a_claim_too(data, source, known):
    data("harnesses", robot_id="planar", source=SRC, routing=[cited(
        source, run_id="wrist", crosses=["j1"], permits_full_travel=True)])
    said = kin.harness_status(planar_arm())
    assert said.startswith("harness checked") if known else "'wrist' across joint 'j1'" in said


def test_an_export_takes_no_limit_that_nobody_sourced():
    robot = single_joint()
    robot["joints"][0]["limits"]["velocity_rad_s"] = 1
    assert urdf.export_urdf(robot)[0]
    robot["joints"][0]["limits"]["source"] = TODO
    xml, refusals = urdf.export_urdf(robot)
    assert xml is None and "the limits of joint 'j1'" in refusals[0]
    # A joint that turns without stops: its torque and its speed are written together, and one
    # of them alone is not, so then its source stops nothing (ADR-0035).
    joint = robot["joints"][0]
    joint.update(type="continuous",
                 limits={"effort_nm": 1, "velocity_rad_s": 1, "source": TODO})
    xml, refusals = urdf.export_urdf(robot)
    assert xml is None and "the limits of joint 'j1'" in refusals[0]
    del joint["limits"]["velocity_rad_s"]
    xml, refusals = urdf.export_urdf(robot)
    assert refusals == [] and "TODO" not in xml


def test_an_export_takes_no_tool_that_nobody_sourced():
    """Its offset is in the file (ADR-0035)."""
    robot = single_joint()
    robot["joints"][0]["limits"]["velocity_rad_s"] = 1
    robot["tool"] = {"offset": {"xyz_mm": {"x": 100, "y": 0, "z": 0}}, "source": SRC}
    assert urdf.export_urdf(robot)[1] == []
    robot["tool"]["source"] = TODO
    xml, refusals = urdf.export_urdf(robot)
    assert xml is None and len(refusals) == 1 and "TODO(source) - tool." in refusals[0]


def test_a_link_that_nobody_sourced_stops_no_export():
    """Nothing of a link but its name gets into the file (ADR-0033). `hold` reads its
    weight, so the same source stops that."""
    robot = single_joint()
    robot["joints"][0]["limits"]["velocity_rad_s"] = 1
    robot["links"][1]["source"] = TODO
    xml, refusals = urdf.export_urdf(robot)
    assert refusals == [] and "TODO" not in xml
    with pytest.raises(kin.Incomplete, match="link 'l1'"):
        kin.refuse_on_placeholder(robot, "links")


# ------------------------------------- a part that hangs on nothing (ADR-0008)

@pytest.mark.parametrize("links, joints", [
    (["stand"], []),
    (["a", "b"], [("a", "b")]),
    (["a", "b"], [("a", "b"), ("b", "a")]),
    (["b"], [("l9", "b")]),
], ids=["a link", "a chain", "a ring", "a parent nobody declared"])
def test_a_part_that_no_joint_leads_to_is_named(links, joints):
    """50 kg that nobody has placed. The lever itself is complete and would hold."""
    robot = single_joint()
    robot["links"] += [{"link_id": link, "mass_g": 50_000, "source": SRC} for link in links]
    robot["joints"] += [
        {**robot["joints"][0], "joint_id": f"loose{i}", "parent": parent, "child": child}
        for i, (parent, child) in enumerate(joints)]
    for command, answer in asked(robot, (100, 0, 0)).items():
        assert answer.get("verdict") == "incomplete", command
        for name in {*links, *sum(joints, ())}:
            assert f"link '{name}'" in answer["missing"], command
        assert "'l1'" not in answer["missing"], command


# ------------------------------------- a joint that slides (ADR-0025)

def on_a_lift(**lever):
    """The lever on a carriage that slides up and down. Nothing says what it can hold."""
    robot = single_joint(**lever)
    robot["links"].append({"link_id": "carriage", "mass_g": 0, "source": SRC})
    robot["joints"][0]["parent"] = "carriage"
    robot["joints"].append({
        "joint_id": "lift", "type": "prismatic", "parent": "base", "child": "carriage",
        "origin": {}, "axis": {"x": 0, "y": 0, "z": 1}, "source": SRC,
        "limits": {"lower_mm": 0, "upper_mm": 300, "source": SRC}})
    return robot


def test_a_lift_that_nobody_checked_is_no_yes():
    answer = hold(on_a_lift(effort_nm=100), 50_000)
    assert answer["verdict"] == "incomplete" and answer["missing"] == "joint 'lift'"
    assert "ADR-0025" in answer["detail"]
    assert "binding_joint" not in answer                  # the lift may be the tightest
    # What was checked stays in the answer, with the word that makes it a bound.
    (row,), bound = answer["joints"], answer["bound"]
    assert row["joint_id"] == "j1" and row["holds"] and bound == "STATIC UPPER BOUND"
    assert row["static_load_nm"] == pytest.approx(49.03325, abs=1e-4)


def test_an_overloaded_joint_settles_it_whatever_the_lift_can_hold():
    answer = hold(on_a_lift(effort_nm=10), 50_000)
    assert answer["verdict"] == "exceeds-capacity" and answer["binding_joint"] == "j1"
    assert any("joint 'lift'" in c for c in answer["caveats"])


def test_without_a_lift_nothing_new_is_said():
    for payload_g, verdict in ((0, "holds"), (50_000, "exceeds-capacity")):
        answer = hold(single_joint(), payload_g)
        assert answer["verdict"] == verdict and "missing" not in answer
        assert not any("slide" in c for c in answer["caveats"])


def test_every_joint_that_slides_is_named():
    robot = on_a_lift()
    robot["joints"][0].update(type="prismatic", limits={
        "lower_mm": 0, "upper_mm": 50, "source": SRC})
    assert hold(robot)["missing"] == "joint 'j1', joint 'lift'"
    assert hold(robot)["detail"].startswith("not checked: joint 'j1', joint 'lift'. ")
    for joint in robot["joints"]:
        joint["type"] = "fixed"
    assert hold(robot)["missing"] == "revolute joints"
    assert hold(robot)["detail"] == "no revolute joint carries a gravity load here"


def test_can_it_passes_on_what_was_not_checked():
    answer = affordance.affordance(
        on_a_lift(effort_nm=100), (100, 0, 150), 1000, 20, 2000, 1)
    assert answer["verdict"] == "incomplete" and answer["missing"] == "joint 'lift'"


def test_the_easiest_pose_says_what_was_not_checked_there():
    """0.95 N·m holds 1 kg from about 0.25 rad up or down, not at the level. The easiest
    pose is one where the lever holds, and nobody knows whether the lift does."""
    answer = affordance.affordance(
        on_a_lift(effort_nm=.95), (100, 0, 150), 1000, 20, 2000, 1)
    assert answer["verdict"] == "cannot"
    assert answer["best_margin_pose"]["margin_nm"] > 0
    assert answer["best_margin_pose"]["not_checked"] == "joint 'lift'"
    plain = affordance.affordance(single_joint(), (100, 0, 0), 1000, 20, 2000, 1)
    assert "not_checked" not in plain["best_margin_pose"]
