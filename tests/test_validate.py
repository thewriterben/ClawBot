#!/usr/bin/env python3
"""Negative tests: proof that the validator refuses.

A validator nobody has watched reject something is a validator that might be
returning zero because it never looks. Every rule with teeth in DECISIONS.md gets
a test here that makes it bite, and the two that are deliberately *warnings*
rather than failures get a test proving they do not block — because "unknown"
being allowed through is the whole point of ADR-0003.

Runs under pytest, or standalone:

    python tests/test_validate.py
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import math
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import validate  # noqa: E402
from test_command_line import given_twice  # noqa: E402
from test_malformed_records import whole_record  # noqa: E402

SRC = {"citation": "test fixture"}


def robot(**overrides) -> dict:
    """A minimal valid two-link robot. Tests corrupt one thing at a time."""
    base = {
        "schema_version": 0,
        "robot_id": "fixture",
        "kind": "arm",
        "base_link": "base", "tool": None,
        "links": [
            {"link_id": "base", "make": {"size_mm": {"x": 1, "y": 1, "z": 1},
                                         "material": "petg"}, "source": SRC},
            {"link_id": "arm", "part_id": "mechanical/fixture", "source": SRC},
        ],
        "joints": [
            {"joint_id": "j1", "type": "revolute", "parent": "base", "child": "arm",
             "origin": {}, "axis": {"x": 0, "y": 0, "z": 1},
             "limits": {"lower_rad": -1.5, "upper_rad": 1.5, "source": SRC},
             "source": SRC},
        ],
        "source": SRC,
    }
    base.update(overrides)
    return base


def assembly(*steps: dict, **fields) -> dict:
    """The least that an assembly has to have."""
    return {"schema_version": 0, "assembly_id": "a", "robot_id": "fixture", "source": SRC,
            "steps": [{"step_id": "one", "action": "x", **step} for step in steps or ({},)],
            **fields}


def harness(**fields) -> dict:
    return {"schema_version": 0, "harness_id": "h", "robot_id": "fixture", "source": SRC, **fields}


def run(kind: str, doc: dict, robots: dict | None = None):
    """Check one document, returning the report."""
    report = validate.Report()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "records" / "fixture.json"
        path.parent.mkdir()
        path.write_text(json.dumps(doc), encoding="utf-8")
        if kind == "robot":
            validate.check_robot(path, report)
        elif kind == "actuator":
            validate.check_actuator(path, report)
        elif kind == "assembly":
            validate.check_assembly(path, report, robots or {})
        else:
            validate.check_harness(path, report, robots or {})
    return report


def refuses(report, needle: str) -> bool:
    return any(needle in f for f in report.failures)


def warns(report, needle: str) -> bool:
    return any(needle in w for w in report.warnings)


# ------------------------------------------------------------------ the positive

def test_minimal_robot_is_valid():
    assert run("robot", robot()).failures == []


# ------------------------------------------------- ADR-0005: radians in the file

def test_degrees_in_a_rad_field_are_refused():
    """The main defence ADR-0005 leaves standing."""
    doc = robot()
    doc["joints"][0]["limits"] = {"lower_rad": -90, "upper_rad": 90, "source": SRC}
    report = run("robot", doc)
    assert refuses(report, "limits.upper_rad is 90; it has to be 12.57 or less")
    assert refuses(report, "If this is degrees")


def test_inverted_limits_are_refused():
    doc = robot()
    doc["joints"][0]["limits"] = {"lower_rad": 1.5, "upper_rad": -1.5, "source": SRC}
    assert refuses(run("robot", doc), "exceeds upper_rad")


def test_bare_integer_radians_warn_but_pass():
    """open-questions #4: a `3` is plausibly 3 rad and plausibly 30 degrees.
    In range either way, so it cannot be refused — but it can be surfaced."""
    doc = robot()
    doc["joints"][0]["limits"] = {"lower_rad": -3, "upper_rad": 3, "source": SRC}
    report = run("robot", doc)
    assert report.failures == []
    assert warns(report, "bare integer in radians")


def test_an_angle_past_its_range_is_refused_and_gets_no_hint():
    """The hint at degrees is for a number that passes. This one does not, and its line says so."""
    doc = robot()
    for roll, passes in ((3, True), (7, False)):
        doc["joints"][0]["origin"] = {"rpy_rad": {"r": roll, "p": 0, "y": 0}}
        report = run("robot", doc)
        assert warns(report, "bare integer in radians") is passes
        assert refuses(report, "origin.rpy_rad.r is 7") is not passes


# --------------------------------------------------------- ADR-0008: it's a tree

def test_two_parents_for_one_link_is_refused():
    """A loop, not a tree."""
    doc = robot()
    doc["links"].append({"link_id": "extra", "part_id": "mechanical/x", "source": SRC})
    doc["joints"].append(
        {"joint_id": "j2", "type": "revolute", "parent": "extra", "child": "arm",
         "origin": {}, "axis": {"x": 1, "y": 0, "z": 0},
         "limits": {"lower_rad": -1, "upper_rad": 1, "source": SRC}, "source": SRC})
    assert refuses(run("robot", doc), "two parents is a loop")


def test_a_base_with_a_joint_above_it_is_refused():
    """No link has two parents here and every link can be reached, so the checks before and
    after this one see nothing. A base_link that names the wrong link looks the same."""
    doc = robot()
    doc["joints"].append(dict(doc["joints"][0], joint_id="j2", parent="arm", child="base"))
    report = run("robot", doc)
    assert refuses(report, "base_link 'base' is the child of joint 'j2'")
    assert len(report.failures) == 1
    assert refuses(run("robot", robot(base_link="arm")),
                   "base_link 'arm' is the child of joint 'j1'")


def test_unreachable_link_is_refused():
    doc = robot()
    doc["links"].append({"link_id": "floating", "part_id": "mechanical/x", "source": SRC})
    assert refuses(run("robot", doc), "not reachable from base_link")


def test_a_tool_has_to_sit_on_a_declared_link():
    """Without that link there is no tool position, so no reach and no capacity either.
    Left out is not wrong: the schema says what it means, the leaf link."""
    tool = {"tool_id": "probe", "offset": {}, "source": SRC}
    report = run("robot", robot(tool=dict(tool, attached_to="gone")))
    assert refuses(report, "tool.attached_to 'gone' is not a declared link")
    for present in (dict(tool, attached_to="arm"), tool):
        assert run("robot", robot(tool=present)).failures == []


def test_a_center_of_mass_has_all_three_coordinates():
    """A coordinate nobody gave is unknown. Read as zero, it would put the weight somewhere
    else (ADR-0031). With no point at all the record is fine: only `hold` needs one."""
    whole = {"x": 10, "y": 0, "z": -5}
    for at in ({}, {"x": 10, "z": -5}, dict(whole, y=None), dict(whole, y="0"),
               dict(whole, y=math.nan), dict(whole, y=math.inf), None):
        doc = robot(tool={"offset": {}, "mass_g": 40, "center_of_mass_mm": at, "source": SRC})
        doc["links"][1].update(mass_g=250, center_of_mass_mm=at)
        said = run("robot", doc).failures
        for where, field in (("records/fixture.json link 'arm': ", "center_of_mass_mm"),
                             ("records/fixture.json: ", "tool.center_of_mass_mm")):
            assert any(line.startswith(where) and field in line for line in said), (at, said)
    doc = robot(tool={"offset": {}, "mass_g": 40, "center_of_mass_mm": whole, "source": SRC})
    doc["links"][1].update(mass_g=250, center_of_mass_mm=whole)
    assert run("robot", doc).failures == []
    doc = robot(tool={"offset": {}, "mass_g": 40, "source": SRC})
    doc["links"][1].update(mass_g=250)
    assert run("robot", doc).failures == []


def test_branching_tree_is_allowed():
    """The contradiction ADR-0008 resolved: a tree branches, a serial chain does not."""
    doc = robot()
    doc["links"].append({"link_id": "head", "part_id": "mechanical/x", "source": SRC})
    doc["joints"].append(
        {"joint_id": "j2", "type": "revolute", "parent": "base", "child": "head",
         "origin": {}, "axis": {"x": 0, "y": 1, "z": 0},
         "limits": {"lower_rad": -1, "upper_rad": 1, "source": SRC}, "source": SRC})
    assert run("robot", doc).failures == []


# ---------------------------------------------------------- ADR-0008: mimic rules

def test_mimic_cycle_is_refused():
    doc = robot()
    doc["links"].append({"link_id": "jaw", "part_id": "mechanical/x", "source": SRC})
    doc["joints"].append(
        {"joint_id": "j2", "type": "revolute", "parent": "arm", "child": "jaw",
         "origin": {}, "axis": {"x": 0, "y": 0, "z": 1},
         "limits": {"lower_rad": -1, "upper_rad": 1, "source": SRC},
         "mimic": {"joint": "j1"}, "source": SRC})
    doc["joints"][0]["mimic"] = {"joint": "j2"}
    assert refuses(run("robot", doc), "mimic cycle")


def test_mimic_naming_a_missing_joint_is_refused():
    doc = robot()
    doc["joints"][0]["mimic"] = {"joint": "nonexistent"}
    assert refuses(run("robot", doc), "does not exist")


def test_coupled_gripper_is_valid():
    """The mechanism ADR-0008 made expressible: one actuator, two jaws, no loop."""
    doc = robot()
    for jaw in ("left", "right"):
        doc["links"].append({"link_id": jaw, "part_id": "mechanical/jaw", "source": SRC})
    doc["joints"].append(
        {"joint_id": "left-jaw", "type": "prismatic", "parent": "arm", "child": "left",
         "origin": {}, "axis": {"x": 1, "y": 0, "z": 0},
         "limits": {"lower_mm": 0, "upper_mm": 20, "source": SRC}, "source": SRC})
    doc["joints"].append(
        {"joint_id": "right-jaw", "type": "prismatic", "parent": "arm", "child": "right",
         "origin": {}, "axis": {"x": 1, "y": 0, "z": 0},
         "limits": {"lower_mm": 0, "upper_mm": 20, "source": SRC},
         "mimic": {"joint": "left-jaw", "multiplier": -1}, "source": SRC})
    assert run("robot", doc).failures == []


def test_a_follower_that_never_moves_is_a_finding():
    """The schema allows a multiplier of 0, and the joint then stays at its offset. That
    is a fixed joint in other words, which blocks nothing but should be looked at."""
    def follower(**ratio):
        doc = robot()
        doc["links"].append({"link_id": "jaw", "part_id": "mechanical/jaw", "source": SRC})
        doc["joints"].append({**doc["joints"][0], "joint_id": "j2",
                              "parent": "arm", "child": "jaw",
                              "mimic": {"joint": "j1", **ratio}})
        return run("robot", doc)

    still = follower(multiplier=0)
    assert still.failures == []
    assert warns(still, "joint 'j2': mimic has multiplier 0, so this joint never moves")
    for ratio in ({}, {"multiplier": 1}, {"multiplier": -0.5}, {"offset": 0}):
        assert not warns(follower(**ratio), "never moves"), ratio


def test_a_fixed_joint_neither_leads_nor_follows():
    """It has no value: none to pass on, and none to take over."""
    for which, words in ((0, "mimic names fixed joint 'j1', which never moves"),
                         (1, "a fixed joint cannot mimic; it has no value to follow")):
        doc = robot()
        doc["links"].append({"link_id": "jaw", "part_id": "mechanical/jaw", "source": SRC})
        doc["joints"].append({**doc["joints"][0], "joint_id": "j2", "parent": "arm",
                              "child": "jaw", "mimic": {"joint": "j1"}})
        assert run("robot", doc).failures == []
        doc["joints"][which].update(type="fixed", limits=None)
        assert refuses(run("robot", doc), words)


# ------------------------------------------------------- ADR-0006: link is one kind

def test_link_with_two_kinds_is_refused():
    doc = robot()
    doc["links"][1]["make"] = {"size_mm": {"x": 1, "y": 1, "z": 1}, "material": "petg"}
    assert refuses(run("robot", doc), "declares 2 of part_id/make/provenance_ref")


def test_link_with_no_kind_is_refused():
    doc = robot()
    del doc["links"][1]["part_id"]
    assert refuses(run("robot", doc), "declares 0 of part_id/make/provenance_ref")


# --------------------------------------------------------------- the citation gate

def test_uncited_joint_is_refused():
    doc = robot()
    del doc["joints"][0]["source"]
    assert run("robot", doc).failures == [
        "records/fixture.json joint 'j1': missing required field 'source'; a physical claim "
        "needs a citation"]


def test_todo_source_passes_but_is_counted():
    """A placeholder must block downstream, not here. It is what it is for."""
    doc = robot()
    doc["joints"][0]["source"] = {"citation": "TODO(source)"}
    report = run("robot", doc)
    assert report.failures == []
    assert report.todo_sources == 1


def source_places(kind: str) -> list:
    """Every place where a schema lets a record cite a source, as the path to it."""
    schema = json.loads((ROOT / "schema" / f"{kind}.schema.json").read_text(encoding="utf-8"))

    def walk(node, path):
        if "$ref" in node:
            node = schema["$defs"][node["$ref"].split("/")[-1]]
        for name, child in node.get("properties", {}).items():
            if name == "source":
                yield path
            else:
                yield from walk(child, [*path, name])
        if "items" in node:
            yield from walk(node["items"], [*path, 0])

    return list(walk(schema, []))


def planted(kind: str, path: list, source) -> dict:
    """A record with every field that its schema has, and with `source` at `path`."""
    record = node = whole_record(kind)
    for step in path:
        node = node[step]
    node["source"] = source
    return record


def test_a_placeholder_is_counted_wherever_a_schema_allows_a_source():
    """The check asked at seven places, and the schemas have more: a link's placeholder and
    the tool's were not counted. The places come from the schemas, so that the next one
    does not wait for somebody to think of it."""
    for kind in ("robot", "actuator", "assembly", "harness"):
        assert run(kind, whole_record(kind)).todo_sources == 0
        places = source_places(kind)
        assert [] in places and len(places) > 1, f"no places found in the {kind} schema"
        for path in places:
            report = run(kind, planted(kind, path, {"citation": "TODO(source): x"}))
            assert report.todo_sources == 1, (kind, path)


def test_the_count_for_data_is_the_number_of_placeholders_in_its_files():
    """For the pan-tilt it was 3, and the file had 6."""
    written = sum(path.read_text(encoding="utf-8").count('"citation": "TODO(source)')
                  for path in (ROOT / "data").rglob("*.json"))
    report = validate.Report()
    validate.check_data(ROOT / "data", report)
    assert report.todo_sources == written


def test_a_weight_or_a_tool_offset_that_nobody_vouches_for_is_refused():
    """They are read off the hardware like a joint limit, and were taken from nobody: `hold`
    and `reach` computed with them. A zero is a claim too, and `hold` believes it."""
    middle = {"x": 1, "y": 0, "z": 0}
    for claim in ({"mass_g": 5}, {"mass_g": 0}, {"center_of_mass_mm": middle}):
        doc = robot(tool={"offset": {}, **claim})
        doc["links"][1] = {"link_id": "arm", "part_id": "x", **claim}
        assert run("robot", doc).failures == [
            f"records/fixture.json: {what} has no source; a physical claim needs a citation"
            for what in ("link 'arm'", "the tool")], claim
        doc["links"][1]["source"] = doc["tool"]["source"] = SRC
        assert run("robot", doc).failures == [], claim

    reaching = {"offset": {"xyz_mm": {"x": 30, "y": 0, "z": 0}}}
    assert refuses(run("robot", robot(tool=reaching)), "the tool has no source")
    assert run("robot", robot(tool={**reaching, "source": SRC})).failures == []
    assert run("robot", robot(tool={"offset": {}})).failures == []


def test_a_source_without_a_usable_citation_is_refused_by_name():
    """Wherever it is, and in every kind of record: a source of the wrong type ended the
    check of anything but a robot in a traceback. One line each, with the place in it."""
    needed = "; a physical claim needs a citation"
    for kind, path, entry, field, name in (
            ("robot", ["links", 0], " link 'x'", "source", "link 'x'"),
            ("robot", ["joints", 0, "limits"], " joint 'x'", "limits.source", "joint 'x' limits"),
            ("robot", ["tool"], "", "tool.source", "tool"),
            ("actuator", [], "", "source", "actuator"),
            ("actuator", ["gearbox", "torque_limit"], "", "gearbox.torque_limit.source",
             "gearbox.torque_limit"),
            ("harness", ["channels", 0], " channel for 'x'", "source", "channel for 'x'"),
            ("harness", ["routing", 0, "travel_limit", 0], " run 'x'", "travel_limit[0].source",
             "run 'x' travel_limit[0]")):
        known = run(kind, whole_record(kind)).failures
        place = f"records/fixture.json{entry}: "
        for source, words in (
                ({"url": "x"}, f"{place}missing required field '{field}.citation'{needed}"),
                ({"citation": ""}, f'{place}{field}.citation is ""; it has to be a string of '
                                   f"length 1 or more{needed}"),
                ({"citation": " \t\n"},
                 f"records/fixture.json: {name} has a source with no citation"),
                ({"citation": 7}, f"{place}{field}.citation is 7; it has to be a string"),
                ("a data sheet", f'{place}{field} is "a data sheet"; it has to be an object')):
            said = run(kind, planted(kind, path, source)).failures
            assert [line for line in said if line not in known] == [words]


def test_a_measured_payload_has_a_pose_in_radians_and_a_method():
    measured = {"mass_g": 500, "pose_rad": {"j1": 0.5}, "how_measured": "hung from the tool"}
    assert run("robot", robot(measured_payload=[measured])).failures == []
    for wrong, words in (({"pose_rad": {"j1": 90}}, "outside +/-4*pi"),
                         ({"pose_rad": {"j1": "0.5"}}, 'pose_rad.j1 is "0.5"'),
                         ({"how_measured": "  "}, "measured payload has no how_measured")):
        assert refuses(run("robot", robot(measured_payload=[{**measured, **wrong}])), words), wrong


def test_a_policy_version_of_spaces_says_nothing():
    for version, passes in (("v0.1", True), ("  ", False)):
        report = run("robot", robot(policy={"categories": ["none"], "taxonomy_version": version}))
        assert refuses(report, "policy.taxonomy_version says nothing") is not passes


# --------------------------------------------------------- ADR-0003: unknown limits

def test_missing_limits_warn_but_do_not_block():
    """The honest state the whole repo is built around. Refusing it would be wrong."""
    doc = robot()
    doc["joints"][0]["limits"] = None
    report = run("robot", doc)
    assert report.failures == []
    assert warns(report, "UNKNOWN, never unlimited")


def test_a_continuous_joint_with_stops_is_refused():
    """The type says it turns for ever and the stops say it does not. One of the two is
    wrong, and which one is the author's to say. A torque or a speed limit is no stop."""
    def continuous(limits):
        doc = robot()
        doc["joints"][0].update(type="continuous", limits=limits)
        return run("robot", doc)

    for stops in ({"lower_rad": -1.5, "upper_rad": 1.5}, {"upper_rad": 0},
                  {"lower_mm": 0, "upper_mm": 20}):
        report = continuous({**stops, "source": SRC})
        assert refuses(report, f"joint 'j1': type 'continuous' carries {', '.join(stops)};")
        assert len(report.failures) == 1
    for limits in (None, {"effort_nm": 1.2, "velocity_rad_s": 6.0, "source": SRC}):
        report = continuous(limits)
        assert report.failures == []
        assert not warns(report, "limits")


def test_a_fixed_joint_with_limits_is_refused():
    """It never moves, so there is nothing to limit. `null` says just that."""
    doc = robot()
    doc["joints"][0].update(type="fixed", limits={"lower_rad": -1.5, "source": SRC})
    assert run("robot", doc).failures == [
        "records/fixture.json joint 'j1': type 'fixed' carries limits; it never moves, so there is "
        "nothing to limit"]
    doc["joints"][0]["limits"] = None
    assert run("robot", doc).failures == []


def test_one_stop_without_the_other_is_named():
    """A joint with half a range passed without a word, and `reach` then had no answer."""
    for jtype, given, unsaid in (("revolute", {"lower_rad": -1.5}, "upper_rad"),
                                 ("prismatic", {"upper_mm": 20}, "lower_mm"),
                                 ("revolute", {"effort_nm": 2}, "lower_rad and no upper_rad")):
        doc = robot()
        doc["joints"][0].update(type=jtype, limits={**given, "source": SRC})
        report = run("robot", doc)
        assert report.failures == []
        assert warns(report, f"joint 'j1': type '{jtype}' has no {unsaid}: UNKNOWN, never")


def test_two_stops_at_one_place_are_no_contradiction():
    """A joint that cannot move. A URDF file says 0 and 0 where nobody gave stops."""
    for place in (0, 0.5):
        doc = robot()
        doc["joints"][0]["limits"] = {"lower_rad": place, "upper_rad": place, "source": SRC}
        assert run("robot", doc).failures == []


def test_a_stop_in_the_wrong_unit_is_said_once():
    """It is no angle, so it is none that may be in degrees. And somebody gave it."""
    doc = robot()
    doc["joints"][0].update(type="prismatic",
                            limits={"lower_rad": 3, "upper_mm": 20, "source": SRC})
    report = run("robot", doc)
    assert len(report.failures) == 1 and refuses(report, "use lower_mm (ADR-0032)")
    assert not warns(report, "bare integer") and not warns(report, "UNKNOWN, never")


def test_zero_axis_is_refused():
    doc = robot()
    doc["joints"][0]["axis"] = {"x": 0, "y": 0, "z": 0}
    assert refuses(run("robot", doc), "axis is the zero vector")


# ------------------------------------------------- ADR-0009: floating and planar

def test_floating_joint_is_a_valid_type():
    doc = robot()
    doc["joints"][0] = {"joint_id": "j1", "type": "floating", "parent": "base",
                        "child": "arm", "origin": {}, "source": SRC}
    assert run("robot", doc).failures == []


def test_floating_joint_with_limits_is_refused():
    doc = robot()
    doc["joints"][0] = {"joint_id": "j1", "type": "floating", "parent": "base",
                        "child": "arm", "origin": {},
                        "limits": {"lower_rad": -1, "upper_rad": 1, "source": SRC},
                        "source": SRC}
    assert refuses(run("robot", doc), "bounded by an")


# ------------------------------------------------------------- ADR-0004: actuators

def test_rule_of_thumb_continuous_torque_is_refused():
    """The exact failure ADR-0004 exists to prevent."""
    doc = {"schema_version": 0, "actuator_id": "a", "type": "hobby-servo", "source": SRC,
           "stall_torque_nm": [{"value": 2.0, "at_volts": 6.0, "source": SRC}],
           "continuous_torque_nm": [{"value": 0.6, "at_volts": 6.0,
                                     "how_determined": "30% of stall torque, typical",
                                     "source": SRC}]}
    assert refuses(run("actuator", doc), "reads like a rule of thumb")


def test_continuous_above_stall_is_refused():
    doc = {"schema_version": 0, "actuator_id": "a", "type": "hobby-servo", "source": SRC,
           "stall_torque_nm": [{"value": 2.0, "at_volts": 6.0, "source": SRC}],
           "continuous_torque_nm": [{"value": 3.0, "at_volts": 6.0,
                                     "how_determined": "measured, held 10 min to steady",
                                     "source": SRC}]}
    assert refuses(run("actuator", doc), "not less than stall")


def test_torque_without_voltage_is_refused():
    doc = {"schema_version": 0, "actuator_id": "a", "type": "hobby-servo", "source": SRC,
           "stall_torque_nm": [{"value": 2.0, "source": SRC}]}
    assert refuses(run("actuator", doc), "without its supply voltage")


def test_scalar_torque_is_refused():
    """ADR-0014: one point on a curve is not the figure."""
    doc = {"schema_version": 0, "actuator_id": "a", "type": "hobby-servo", "source": SRC,
           "stall_torque_nm": {"value": 2.0, "at_volts": 6.0, "source": SRC}}
    report = run("actuator", doc)
    assert refuses(report, "it has to be an array") and refuses(report, "ADR-0014")


def test_two_rows_at_the_same_voltage_are_refused():
    """The voltage is the index a derivation looks the row up by."""
    doc = {"schema_version": 0, "actuator_id": "a", "type": "hobby-servo", "source": SRC,
           "stall_torque_nm": [{"value": 2.0, "at_volts": 6.0, "source": SRC},
                               {"value": 2.4, "at_volts": 6.0, "source": SRC}]}
    assert refuses(run("actuator", doc), "two rows at 6.0 V")


def test_stall_only_actuator_is_valid_and_warns():
    """The XM430 case: a good datasheet, three voltages, and capacity still
    underivable because not one of the three rows is a continuous rating."""
    doc = {"schema_version": 0, "actuator_id": "a", "type": "smart-servo", "source": SRC,
           "stall_torque_nm": [{"value": 3.8, "at_volts": 11.1, "source": SRC},
                               {"value": 4.1, "at_volts": 12.0, "source": SRC},
                               {"value": 4.8, "at_volts": 14.8, "source": SRC}],
           "continuous_torque_nm": None}
    report = run("actuator", doc)
    assert report.failures == []
    assert warns(report, "capacity is underivable")



# ------------------------------------------------------- ADR-0023: current-indexed torque

def test_holding_torque_without_current_is_refused():
    """The stepper mirror of test_torque_without_voltage_is_refused. Current is
    the index for a current-controlled actuator, so a row without one cannot be
    looked up."""
    doc = {"schema_version": 0, "actuator_id": "a", "type": "stepper", "source": SRC,
           "holding_torque_nm": [{"value": 0.59, "source": SRC}]}
    assert refuses(run("actuator", doc), "without its current")


def test_two_holding_rows_at_one_current_are_refused():
    doc = {"schema_version": 0, "actuator_id": "a", "type": "stepper", "source": SRC,
           "holding_torque_nm": [{"value": 0.59, "at_amps": 2.0, "source": SRC},
                                 {"value": 0.61, "at_amps": 2.0, "source": SRC}]}
    assert refuses(run("actuator", doc), "two rows at 2.0 A")


def test_a_holding_row_may_not_carry_a_voltage():
    """ADR-0023's whole point. A stepper datasheet's 'rated voltage' is rated
    current times phase resistance, so admitting at_volts here would let one
    field name mean two different quantities across two actuator types."""
    doc = {"schema_version": 0, "actuator_id": "a", "type": "stepper", "source": SRC,
           "holding_torque_nm": [{"value": 0.59, "at_amps": 2.0, "at_volts": 2.8,
                                  "source": SRC}]}
    assert refuses(run("actuator", doc), "at_volts")


def test_a_stepper_using_the_servo_field_is_reported():
    doc = {"schema_version": 0, "actuator_id": "a", "type": "stepper", "source": SRC,
           "stall_torque_nm": [{"value": 0.59, "at_volts": 2.8, "source": SRC}]}
    report = run("actuator", doc)
    assert report.failures == []          # a legal shape, just the wrong one
    assert warns(report, "publishes HOLDING torque against current")


def test_a_servo_using_the_stepper_field_is_reported():
    doc = {"schema_version": 0, "actuator_id": "a", "type": "hobby-servo", "source": SRC,
           "holding_torque_nm": [{"value": 0.18, "at_amps": 0.7, "source": SRC}]}
    report = run("actuator", doc)
    assert report.failures == []
    assert warns(report, "publishes stall torque against voltage")


def test_holding_torque_alone_leaves_capacity_underivable():
    """The 17HS19-2004S1 case, and the same answer ADR-0004 gives for stall.
    Whether a holding torque is sustainable is not something the datasheet says,
    so it may not stand in for a continuous rating."""
    doc = {"schema_version": 0, "actuator_id": "a", "type": "stepper", "source": SRC,
           "holding_torque_nm": [{"value": 0.59, "at_amps": 2.0, "source": SRC}],
           "continuous_torque_nm": None}
    report = run("actuator", doc)
    assert report.failures == []
    assert warns(report, "capacity is underivable")


# ------------------------------------------------- ADR-0024: a part with no datasheet

def test_an_actuator_with_no_torque_at_all_is_valid_and_says_so():
    """The unbranded-clone case. Legal, because a part no datasheet describes is a
    real thing to own; reported on every run, because silence would let it pass as
    an ordinary record."""
    doc = {"schema_version": 0, "actuator_id": "a", "type": "hobby-servo", "source": SRC,
           "stall_torque_nm": None, "continuous_torque_nm": None}
    report = run("actuator", doc)
    assert report.failures == []
    assert warns(report, "no torque or force figure of any kind")


def test_having_any_torque_figure_silences_that_warning():
    """Guards the condition itself: the warning must key on all three fields being
    absent, not on continuous alone, or every stall-only record would trip it."""
    doc = {"schema_version": 0, "actuator_id": "a", "type": "hobby-servo", "source": SRC,
           "stall_torque_nm": [{"value": 2.0, "at_volts": 6.0, "source": SRC}]}
    report = run("actuator", doc)
    assert not warns(report, "no torque or force figure of any kind")
    assert warns(report, "capacity is underivable")


# ------------------------------------------- ADR-0025: force is not torque

def test_a_linear_actuator_carrying_a_torque_is_refused():
    """A unit error, not a convention difference. Newtons are not newton-metres,
    and this platform is strictest about units."""
    doc = {"schema_version": 0, "actuator_id": "a", "type": "linear-actuator",
           "source": SRC,
           "stall_torque_nm": [{"value": 2.0, "at_volts": 12.0, "source": SRC}]}
    assert refuses(run("actuator", doc), "output is a FORCE in newtons")


def test_a_rotary_actuator_carrying_a_force_is_refused():
    """The same rule in the other direction, so neither family can borrow the
    other's fields."""
    doc = {"schema_version": 0, "actuator_id": "a", "type": "hobby-servo", "source": SRC,
           "stall_force_n": [{"value": 80.0, "at_volts": 12.0, "source": SRC}]}
    assert refuses(run("actuator", doc), "Only a linear-actuator produces a force")


def test_force_without_voltage_is_refused():
    doc = {"schema_version": 0, "actuator_id": "a", "type": "linear-actuator",
           "source": SRC,
           "stall_force_n": [{"value": 80.0, "source": SRC}]}
    assert refuses(run("actuator", doc), "without its supply voltage")


def test_continuous_force_above_stall_force_is_refused():
    doc = {"schema_version": 0, "actuator_id": "a", "type": "linear-actuator",
           "source": SRC,
           "stall_force_n": [{"value": 80.0, "at_volts": 12.0, "source": SRC}],
           "continuous_force_n": [{"value": 90.0, "at_volts": 12.0,
                                   "how_determined": "measured, held 30 min",
                                   "source": SRC}]}
    assert refuses(run("actuator", doc), "not less than")


def test_continuous_force_from_a_rule_of_thumb_is_refused():
    """The 30-50%-of-stall guess ADR-0004 refuses for torque, refused for force."""
    doc = {"schema_version": 0, "actuator_id": "a", "type": "linear-actuator",
           "source": SRC,
           "continuous_force_n": [{"value": 30.0, "at_volts": 12.0,
                                   "how_determined": "rule of thumb, 40% of stall",
                                   "source": SRC}]}
    assert refuses(run("actuator", doc), "guess wearing a citation")


def test_a_force_figure_silences_the_nothing_at_all_warning():
    """Guards the widened condition: an L12 has no torque and should not be
    reported as having no figure at all."""
    doc = {"schema_version": 0, "actuator_id": "a", "type": "linear-actuator",
           "source": SRC,
           "stall_force_n": [{"value": 80.0, "at_volts": 12.0, "source": SRC}]}
    report = run("actuator", doc)
    assert report.failures == []
    assert not warns(report, "no torque or force figure of any kind")
    assert warns(report, "capacity is underivable")


# --------------------------------------- ADR-0026: a how_determined that says nothing

def _with_range(how):
    return {"schema_version": 0, "actuator_id": "a", "type": "smart-servo", "source": SRC,
            "gearbox": {"ratio": 100,
                        "starting_torque_nm": {"min": 0.03, "max": 0.5,
                                               "how_determined": how, "source": SRC},
                        "source": SRC}}


def test_a_how_determined_that_states_nothing_is_refused():
    """The tempting way to launder an unexplained range: a required field can
    always be satisfied with a word, and the record then LOOKS explained."""
    for empty in ("unknown", "not stated", "N/A", "none", "TBD", "?",
                  "vendor does not say"):
        report = run("actuator", _with_range(empty))
        assert refuses(report, "states nothing"), f"{empty!r} was accepted"


def test_a_real_method_containing_the_word_unknown_is_accepted():
    """The pattern anchors to the whole string. A method is a method even when it
    admits uncertainty, and refusing that would push authors toward vaguer prose."""
    report = run("actuator", _with_range(
        "unknown provenance, but measured on a bench rig at 20 C"))
    assert not refuses(report, "states nothing")


def test_a_range_still_needs_some_how_determined():
    """ADR-0021's original rule, unchanged by ADR-0026."""
    doc = _with_range("x")
    del doc["gearbox"]["starting_torque_nm"]["how_determined"]
    assert refuses(run("actuator", doc),
                   "missing required field 'gearbox.starting_torque_nm.how_determined'")


# ------------------------------------- ADR-0027: a ceiling refuses, it never sizes

def _with_limit(**over):
    limit = {"continuous_nm": 0.392266, "intermittent_nm": 0.784532,
             "how_determined": "vendor family page, kg-cm converted", "source": SRC}
    limit.update(over)
    return {"schema_version": 0, "actuator_id": "a", "type": "dc-gearmotor",
            "source": SRC,
            "gearbox": {"ratio": 34, "torque_limit": limit, "source": SRC}}


def test_a_ceiling_alone_leaves_capacity_underivable():
    """The Pololu case. Knowing what NOT to exceed is not knowing what is
    deliverable, so the ceiling buys a refusal and never a capacity."""
    report = run("actuator", _with_limit())
    assert report.failures == []
    assert warns(report, "sound refusal")


def test_a_continuous_torque_above_the_ceiling_is_refused():
    """The cross-check that makes the field earn its place today."""
    doc = _with_limit()
    doc["continuous_torque_nm"] = [{"value": 0.5, "at_volts": 12.0,
                                    "how_determined": "measured, held 30 min",
                                    "source": SRC}]
    assert refuses(run("actuator", doc), "above the gearbox's continuous ceiling")


def test_a_continuous_torque_below_the_ceiling_is_accepted():
    doc = _with_limit()
    doc["continuous_torque_nm"] = [{"value": 0.3, "at_volts": 12.0,
                                    "how_determined": "measured, held 30 min",
                                    "source": SRC}]
    assert not refuses(run("actuator", doc), "continuous ceiling")


def test_an_intermittent_limit_below_the_continuous_one_is_refused():
    assert refuses(run("actuator", _with_limit(intermittent_nm=0.2)),
                   "is not an intermittent limit")


def test_a_ceiling_needs_a_how_determined_that_says_something():
    """ADR-0026 applied to the new field, so the same fig leaf cannot be used."""
    assert refuses(run("actuator", _with_limit(how_determined="not stated")),
                   "states nothing")


def test_a_how_determined_of_spaces_is_none():
    row = {"value": 2.0, "at_volts": 12.0, "how_determined": " \t"}
    for doc in (actuator(type="linear-actuator", continuous_force_n=[row]),
                actuator(continuous_torque_nm=[row]), _with_limit(how_determined=" \t")):
        assert refuses(run("actuator", doc), "no how_determined"), doc


def test_a_travel_with_its_ends_the_wrong_way_round_is_refused():
    travel = {"lower_mm": 5, "upper_mm": 1}
    assert refuses(run("actuator", actuator(type="linear-actuator", travel=travel)),
                   "travel.lower_mm (5) exceeds upper_mm (1)")


# ------------------------------------------------------------ ADR-0011: assemblies

def test_assembly_dependency_cycle_is_refused():
    doc = {"schema_version": 0, "assembly_id": "a", "robot_id": "fixture", "source": SRC,
           "steps": [{"step_id": "one", "action": "x", "depends_on": ["two"]},
                     {"step_id": "two", "action": "y", "depends_on": ["one"]}]}
    assert refuses(run("assembly", doc), "dependency cycle")


def test_assembly_step_joining_a_missing_link_is_refused():
    model = {"robot": robot(), "links": {"base": {}, "arm": {}}, "joints": {"j1": {}}}
    doc = {"schema_version": 0, "assembly_id": "a", "robot_id": "fixture", "source": SRC,
           "steps": [{"step_id": "one", "action": "x", "joins": ["nonexistent"]}]}
    assert refuses(run("assembly", doc, {"fixture": model}), "not in the robot record")


def test_measured_build_time_without_method_is_refused():
    doc = {"schema_version": 0, "assembly_id": "a", "robot_id": "fixture", "source": SRC,
           "steps": [{"step_id": "one", "action": "x"}],
           "measured_build_time": {"minutes": 90, "how_measured": "  "}}
    assert refuses(run("assembly", doc), "no how_measured")


def test_a_step_that_cannot_be_undone_wants_its_torque():
    for torque, unsaid in (({"torque_nm": {"value": 0.5, "source": SRC}}, False), ({}, True)):
        report = run("assembly", assembly({"irreversible": True, "fasteners": [
            {"part_id": "fasteners/m3", "qty": 1, **torque}]}))
        assert report.failures == []
        assert warns(report, "irreversible step with an untorqued fastener") is unsaid


# -------------------------------------------------------------- ADR-0012: harness

def test_two_channels_driving_one_joint_is_refused():
    doc = {"schema_version": 0, "harness_id": "h", "robot_id": "fixture", "source": SRC,
           "channels": [{"joint_id": "j1", "channel": 0, "inverted": False},
                        {"joint_id": "j1", "channel": 1, "inverted": False}]}
    assert refuses(run("harness", doc), "driven by two channels")


def test_duplicate_bus_address_is_refused():
    doc = {"schema_version": 0, "harness_id": "h", "robot_id": "fixture", "source": SRC,
           "channels": [
               {"joint_id": "j1", "bus": "i2c", "bus_address": 64, "inverted": False},
               {"joint_id": "j2", "bus": "i2c", "bus_address": 64, "inverted": False}]}
    assert refuses(run("harness", doc), "is already used by joint")


def test_harness_travel_limit_without_method_is_refused():
    doc = {"schema_version": 0, "harness_id": "h", "robot_id": "fixture", "source": SRC,
           "routing": [{"run_id": "r1", "crosses": ["j1"],
                        "travel_limit": [{"joint_id": "j1", "lower_rad": -1,
                                          "upper_rad": 1, "how_determined": "  "}]}]}
    assert refuses(run("harness", doc), "no how_determined")
    limit, = doc["routing"][0]["travel_limit"]
    limit["how_determined"] = ""
    assert refuses(run("harness", doc), 'travel_limit[0].how_determined is ""')
    del limit["how_determined"]
    assert refuses(run("harness", doc), "missing required field 'travel_limit[0].how_determined'")


def test_unchecked_cable_run_warns_loudly():
    """ADR-0012's whole point: null means nobody checked, never true."""
    doc = {"schema_version": 0, "harness_id": "h", "robot_id": "fixture", "source": SRC,
           "routing": [{"run_id": "r1", "crosses": ["j1"], "permits_full_travel": None}]}
    report = run("harness", doc)
    assert report.failures == []
    assert warns(report, "NOBODY CHECKED")


def cable_on(joint: dict, *limits: dict, **run_fields):
    """What is said about a cable run across a robot's one joint."""
    model = robot()
    model["joints"][0].update(joint)
    return check_folder(robots={"r": model}, harnesses={"h": harness(routing=[
        {"run_id": "wrist", "crosses": ["j1"], "travel_limit": [
            {"joint_id": "j1", "how_determined": "measured", **limit} for limit in limits],
         **run_fields}])})


def test_a_cable_limit_for_a_joint_that_nobody_declared_is_refused():
    """It limits nothing, so the joint that was meant is taken to be free."""
    report = cable_on({}, {"joint_id": "j9", "lower_rad": -0.2, "upper_rad": 0.2})
    assert report.failures == ["harnesses/h.json run 'wrist': travel_limit of joint 'j9', not in "
                               "the robot record"]


def test_a_cable_limit_with_its_ends_the_wrong_way_round_is_refused():
    """Between 0.2 and -0.2 lies nothing: no pose is possible there."""
    for jtype, limit, words in (
            ("revolute", {"lower_rad": 0.2, "upper_rad": -0.2}, "lower_rad (0.2) exceeds "
                                                                "upper_rad (-0.2)"),
            ("prismatic", {"lower_mm": 20, "upper_mm": 5}, "lower_mm (20) exceeds upper_mm (5)")):
        report = cable_on({"type": jtype, "limits": None}, limit)
        assert report.failures == [
            f"harnesses/h.json run 'wrist': travel_limit of joint 'j1': {words}"]


def test_a_cable_limit_with_one_end_is_named():
    report = cable_on({}, {"lower_rad": -0.2})
    assert report.failures == []
    assert warns(report, "travel_limit of joint 'j1' has no upper_rad: nobody has said how far")
    assert not warns(cable_on({}, {"lower_rad": -0.2, "upper_rad": 0.2}), "nobody has said")


def test_a_cable_over_a_joint_that_stands_still_has_nothing_to_check():
    """Nobody checked how far the cable lets the joint go, and it goes nowhere."""
    follows = {"mimic": {"joint": "lead", "multiplier": 0}}
    lead = {"joint_id": "lead", "type": "revolute", "parent": "arm", "child": "tip",
            "origin": {}, "axis": {"x": 0, "y": 0, "z": 1}, "limits": None, "source": SRC}
    for joint, still in (({}, False), ({"type": "fixed", "limits": None}, True), (follows, True)):
        model = robot()
        model["joints"][0].update(joint)
        model["joints"].append(lead)
        model["links"].append({"link_id": "tip", "part_id": "mechanical/tip"})
        report = check_folder(robots={"r": model}, harnesses={"h": harness(routing=[
            {"run_id": "wrist", "crosses": ["j1"], "permits_full_travel": None},
            {"run_id": "elbow", "crosses": ["j1"], "travel_limit": [
                {"joint_id": "j1", "lower_rad": -0.2, "how_determined": "measured"}]}])})
        assert report.failures == []
        for words in "NOBODY CHECKED", "nobody has said how far":
            assert warns(report, words) is not still, (joint, words)


def test_a_cable_run_is_unchecked_joint_by_joint():
    """A limit for one of its joints says nothing about the others, and `false` is no limit. The
    answers named such joints all along, and this report did not (ADR-0040)."""
    two = robot()
    two["links"].append({"link_id": "tip", "part_id": "mechanical/tip"})
    two["joints"].append({"joint_id": "j2", "type": "revolute", "parent": "arm", "child": "tip",
                          "origin": {}, "axis": {"x": 0, "y": 0, "z": 1}, "limits": None,
                          "source": SRC})
    limits = [{"joint_id": joint, "lower_rad": -0.2, "upper_rad": 0.2, "how_determined": "measured"}
              for joint in ("j1", "j2")]
    todo = {"citation": "TODO(source): measure it"}
    nobody, unsaid = "NOBODY CHECKED.", "it stops somewhere, and nobody has said where."
    for cable, said in (
            ({}, ("'j1', 'j2'", "null", nobody)),
            ({"travel_limit": limits[:1]}, ("'j2'", "null", nobody)),
            ({"permits_full_travel": False}, ("'j1', 'j2'", "false", unsaid)),
            ({"permits_full_travel": False, "travel_limit": limits[1:]}, ("'j1'", "false", unsaid)),
            ({"permits_full_travel": True, "source": todo},
             ("'j1', 'j2'", "true on a placeholder", nobody)),
            ({"permits_full_travel": True}, None),
            ({"permits_full_travel": False, "travel_limit": limits}, None)):
        report = check_folder(robots={"fixture": two}, harnesses={"h": harness(routing=[
            {"run_id": "wrist", "crosses": ["j1", "j2"], **cable}])})
        told = [line for line in report.warnings if "over-claims" in line]
        assert report.failures == [] and len(told) == (said is not None), (cable, report.warnings)
        for line in told:
            joints, full, words = said
            assert (f"crosses joint {joints} with permits_full_travel {full} and no travel_limit "
                    f"there: {words}") in line, line
    # A run that names no source has that of its harness.
    report = check_folder(robots={"fixture": two}, harnesses={"h": harness(source=todo, routing=[
        {"run_id": "wrist", "crosses": ["j1", "j2"], "permits_full_travel": True}])})
    assert any("'j1', 'j2' with permits_full_travel true on a placeholder" in line
               for line in report.warnings)


def test_a_joint_that_follows_one_at_rest_is_at_rest_too():
    """Whichever of them comes first in the record. Where it stands comes down the chain: 0.5,
    then 0.5 + 0.25, then -2 times that."""
    def joint(name, **mimic):
        return {"joint_id": name, "type": "revolute", "mimic": mimic or None}
    chain = [joint("last", joint="next", multiplier=-2),
             joint("next", joint="first", offset=0.25),
             joint("first", joint="lead", multiplier=0, offset=0.5), joint("lead")]
    for joints in chain, chain[::-1]:
        assert validate.still(joints) == {"first": 0.5, "next": 0.75, "last": -1.5}


def standing(rule: dict, **joint) -> list[str]:
    """What the check says of a robot whose joint j2 follows j1 by this rule."""
    doc = robot()
    doc["links"].append({"link_id": "jaw", "part_id": "mechanical/jaw", "source": SRC})
    doc["joints"].append({**doc["joints"][0], "joint_id": "j2", "parent": "arm", "child": "jaw",
                          "limits": {"lower_rad": -1, "upper_rad": 1.5, "source": SRC},
                          "mimic": {"joint": "j1", "multiplier": 0, **rule}, **joint})
    return run("robot", doc).failures


def past(at, stop, unit="rad") -> list[str]:
    return [f"records/fixture.json joint 'j2': follows joint 'j1' and never moves: it stands at "
            f"{at} {unit} whatever is set, and its own limit stops it at {stop} {unit} (ADR-0039)"]


def test_a_joint_that_never_moves_stands_within_its_own_stops():
    """No pose is to blame where it does not, so the record is. Nothing said so (ADR-0039)."""
    assert standing({"offset": 2}) == past(2, 1.5)
    assert standing({"offset": -1.25}) == past(-1.25, -1)
    assert standing({"offset": 1.500002}) == past(1.500002, 1.5)
    for offset in (1.5, 1.5 + 5e-7, -1, -1 - 5e-7, 0):      # at a stop is not past it
        assert standing({"offset": offset}) == [], offset
    slides = {"type": "prismatic", "limits": {"lower_mm": 0, "upper_mm": 10, "source": SRC}}
    assert standing({"offset": 12}, **slides) == past(12, 10, "mm")
    assert standing({"offset": 10}, **slides) == []
    # A fixed joint has no value to follow with. That is said, and not where it would stand.
    fixed = standing({"offset": 2}, type="fixed",
                     limits={"lower_rad": 0.5, "upper_rad": 1, "source": SRC})
    assert any("a fixed joint cannot mimic" in words for words in fixed)
    assert not any("stands" in words for words in fixed)


def test_a_stop_or_a_rule_that_nobody_has_sourced_is_none_to_stand_past():
    todo, ends = {"citation": "TODO(source): measure it"}, {"lower_rad": -1, "upper_rad": 1.5}
    assert standing({"offset": 2}, limits=None) == []
    assert standing({"offset": 2}, limits={**ends, "source": todo}) == []
    assert standing({"offset": 2, "source": todo}) == []
    # A rule that names no source has that of its joint.
    assert standing({"offset": 2}, source=todo) == []
    assert standing({"offset": 2, "source": SRC}, source=todo) == past(2, 1.5)
    # One stop is enough to stand past, and a joint that moves is for the pose to answer for.
    assert standing({"offset": 2}, limits={"upper_rad": 1.5, "source": SRC}) == past(2, 1.5)
    assert standing({"offset": 2}, limits={"lower_rad": -1, "source": SRC}) == []
    assert standing({"offset": 2, "multiplier": 1}) == []


def test_a_cable_too_stops_a_joint_that_never_moves():
    """It is pulled for as long as the robot stands, whatever is set (ADR-0039)."""
    todo = {"citation": "TODO(source): measure it"}

    def said(at, limit={}, run={}, top={}) -> list[str]:
        model = robot()
        model["links"].append({"link_id": "tip", "part_id": "mechanical/tip", "source": SRC})
        model["joints"].append({**model["joints"][0], "joint_id": "lead", "parent": "arm",
                                "child": "tip", "limits": None})
        model["joints"][0]["mimic"] = {"joint": "lead", "multiplier": 0, "offset": at}
        return check_folder(robots={"r": model}, harnesses={"h": harness(routing=[
            {"run_id": "elbow", "crosses": ["j1"], **run, "travel_limit": [
                {"joint_id": "j1", "lower_rad": -0.2, "upper_rad": 0.2,
                 "how_determined": "measured", **limit}]}], **top)}).failures

    pulled = ["harnesses/h.json run 'elbow': joint 'j1' follows joint 'lead' and never moves: it "
              "stands at 0.3 rad whatever is set, and cable run 'elbow' stops it at 0.2 rad "
              "(ADR-0039)"]
    assert said(0.3) == pulled
    assert said(0.2) == said(-0.2) == said(0) == []
    for part in ("limit", "run", "top"):
        assert said(0.3, **{part: {"source": todo}}) == [], part
    assert said(0.3, limit={"source": SRC}, run={"source": todo}) == pulled


def test_the_report_names_the_folder_of_each_record():
    """A robot and a motor in files of one name looked alike in it (ADR-0039)."""
    report = check_folder(robots={"t": robot(source=None)}, actuators={"t": actuator(source=None)})
    assert sorted(report.failures) == [
        "actuators/t.json: source is null; it has to be an object",
        "robots/t.json: source is null; it has to be an object"]


def test_a_cable_limit_in_the_wrong_unit_is_said_once():
    """Not as an angle too large, nor as one in degrees, nor as an end that nobody gave."""
    for lower in (-90, 3):
        report = cable_on({"type": "prismatic", "limits": None},
                          {"lower_rad": lower, "upper_mm": 5})
        assert len(report.failures) == 1 and refuses(report, "use lower_mm (ADR-0032)")
        assert not warns(report, "bare integer") and not warns(report, "nobody has said how far")


# ------------------------------------------------- ADR-0018: efficiency and basis

def actuator(**over):
    doc = {"schema_version": 0, "actuator_id": "a", "type": "hobby-servo", "source": SRC}
    doc.update(over)
    return doc


def test_scalar_gearbox_efficiency_is_refused():
    """The third instance of the same defect: a quantity varying over an operating
    envelope, stored as one number."""
    doc = actuator(gearbox={"ratio": 100, "efficiency": 0.85})
    assert refuses(run("actuator", doc), "scalar and was removed")


def test_measured_efficiency_without_a_method_is_refused():
    doc = actuator(gearbox={"ratio": 100, "measured_efficiency": [
        {"value": 0.58, "input_speed_rad_s": 104.7, "output_torque_nm": 294,
         "how_determined": "  "}]})
    assert refuses(run("actuator", doc), "no how_determined")


def test_efficiency_at_zero_input_speed_warns_that_it_is_the_wrong_quantity():
    """A held pose has zero input speed, and there is no efficiency curve there."""
    doc = actuator(gearbox={"ratio": 100, "measured_efficiency": [
        {"value": 0.58, "input_speed_rad_s": 0, "output_torque_nm": 294,
         "how_determined": "chart 3, FR gearing engineering data"}]})
    report = run("actuator", doc)
    assert report.failures == []
    assert warns(report, "gearbox that is TURNING")


def test_model_typical_without_a_spread_warns_the_width_is_unknown():
    doc = actuator(gearbox={"ratio": 100, "basis": "model-typical"})
    assert warns(run("actuator", doc), "population of unknown width")


def test_a_spread_without_a_basis_warns():
    doc = actuator(gearbox={"ratio": 100, "spread_pct": 30})
    assert warns(run("actuator", doc), "no basis")


# ------------------------------ ADR-0021: ranges, and ends that answer opposites

def gearbox_range(field, **over):
    row = {"min": 0.03, "max": 0.5, "how_determined": "vendor table, converted from N.cm"}
    row.update(over)
    return actuator(gearbox={"ratio": 100, field: row})


def test_a_torque_range_is_accepted():
    assert run("actuator", gearbox_range("starting_torque_nm")).failures == []
    assert run("actuator", gearbox_range("backdriving_torque_nm")).failures == []


def test_an_inverted_range_is_refused():
    doc = gearbox_range("backdriving_torque_nm", min=190.0, max=7.0)
    assert refuses(run("actuator", doc), "above max")


def test_a_range_with_no_method_is_refused():
    doc = gearbox_range("starting_torque_nm", how_determined="   ")
    assert refuses(run("actuator", doc), "no how_determined")


def test_a_collapsed_range_warns_that_it_is_a_value_wearing_a_range():
    """min == max validates, and it is worth surfacing: the field is a range
    because the variation is unit-to-unit, so a single figure usually means
    somebody collapsed one rather than that the vendor published one."""
    doc = gearbox_range("backdriving_torque_nm", min=50.0, max=50.0)
    report = run("actuator", doc)
    assert report.failures == []
    assert warns(report, "value wearing a range")


def test_there_is_no_typical_field_to_collapse_a_range_into():
    """ADR-0021's refusal: a typical would be read as the answer and the range
    would become decoration."""
    import json as _json
    schema = _json.loads((Path(__file__).resolve().parents[1]
                          / "schema" / "actuator.schema.json").read_text(encoding="utf-8"))
    props = schema["$defs"]["torqueRange"]["properties"]
    assert "typical" not in props
    assert schema["$defs"]["torqueRange"]["additionalProperties"] is False


# ------------------------------------------------- references from one file to another

def test_a_joint_whose_actuator_has_no_record_is_refused():
    """No single file shows this, so the test runs the program on a whole `data/`."""
    def check(**records) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as data:
            for directory, doc in records.items():
                (Path(data) / directory).mkdir()
                (Path(data) / directory / "fixture.json").write_text(
                    json.dumps(doc), encoding="utf-8")
            with (mock.patch.object(sys, "argv", ["validate.py", "--data", data]),
                  contextlib.redirect_stdout(io.StringIO()) as said):
                return validate.main(), said.getvalue()

    doc = robot()
    doc["joints"][0]["actuator_id"] = "a"
    code, said = check(robots=doc)
    assert code == 1
    assert "FAIL robots/fixture.json joint 'j1': actuator_id 'a' is not in data/actuators/" in said
    code, said = check(robots=doc, actuators=actuator())
    assert code == 0 and "all valid" in said


def check_folder(**directories):
    """Check a whole `data/`, given as directory -> file name -> record."""
    report = validate.Report()
    with tempfile.TemporaryDirectory() as data:
        for directory, docs in directories.items():
            (Path(data) / directory).mkdir()
            for name, doc in docs.items():
                (Path(data) / directory / f"{name}.json").write_text(
                    doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
        validate.check_data(Path(data), report)
    return report


def test_a_fastener_is_one_part_or_one_description():
    robots = {"fixture": {"links": {"base": {}}, "joints": {}}}
    part, words = {"part_id": "hw/m3x8"}, {"spec": "M3x8 screw"}
    for named, wrong in ((part, False), (words, False), ({}, True), ({**part, **words}, True)):
        step = {"fasteners": [{**named, "qty": 4}]}
        said = refuses(run("assembly", assembly(step), robots), "exactly one of part_id or spec")
        assert said == wrong, named


def test_a_name_that_two_steps_or_two_cable_runs_have_is_reported():
    """A depends_on or a message does not say which one it means, and of two such steps only the
    last was looked at."""
    robots = {"fixture": {"links": {"base": {}}, "joints": {}}}
    both = run("assembly", assembly({"joins": ["gone"]}, {}), robots)
    assert refuses(both, "step_id 'one' is the name of more than one step")
    assert refuses(both, "'gone'")
    assert not refuses(run("assembly", assembly({}, {"step_id": "two"}), robots), "more than one")
    # What either of the two waits for counts.
    loop = assembly({"depends_on": ["two"]}, {}, {"step_id": "two", "depends_on": ["one"]})
    assert refuses(run("assembly", loop, robots), "dependency cycle")
    runs = [{"run_id": "r", "crosses": ["j1"], "permits_full_travel": True}] * 2
    assert refuses(run("harness", harness(routing=runs)),
                   "run_id 'r' is the name of more than one cable run")
    assert not refuses(run("harness", harness(routing=runs[:1])), "more than one")


def angle_places(node, path=()):
    """The way to every number of a record that stands under a name in `_rad`."""
    for key, value in (node.items() if isinstance(node, dict)
                       else enumerate(node) if isinstance(node, list) else ()):
        if str(key).endswith("_rad"):
            yield from ([(*path, key, part) for part in value] if isinstance(value, dict)
                        else [(*path, key)])
        else:
            yield from angle_places(value, (*path, key))


def angle_fields(node):
    """The names in `_rad` that a schema has, however deep."""
    if isinstance(node, dict):
        yield from (name for name in node.get("properties", {}) if name.endswith("_rad"))
        for value in node.values():
            yield from angle_fields(value)
    elif isinstance(node, list):
        for value in node:
            yield from angle_fields(value)


def test_a_whole_number_in_any_angle_is_warned_about():
    """3 may be three radians, and it may be a slip for 30 degrees. The angles of a tool and the
    play of a gearbox had no such warning, so this asks about every angle of every schema."""
    for kind in ("robot", "actuator", "assembly", "harness"):
        whole = whole_record(kind)
        if kind == "robot":
            whole["measured_payload"][0]["pose_rad"] = {"x": 1}  # By joint, so no schema names it.
        places = list(angle_places(whole))
        assert ({key for place in places for key in place if str(key).endswith("_rad")}
                == set(angle_fields(validate.schema_of(kind)))), kind
        for place in places:
            record = copy.deepcopy(whole)
            node = record
            for key in place[:-1]:
                node = node[key]
            node[place[-1]] = 3
            name = ".".join(place[-2:]) if str(place[-2]).endswith("_rad") else place[-1]
            assert warns(run(kind, record), f"{name} = 3 is a bare integer in radians"), (
                kind, place)
    # Nothing bounds the play of a gearbox, so a slip can be as large as a turn.
    geared = whole_record("actuator")
    geared["gearbox"]["backlash_rad"] = 360
    assert warns(run("actuator", geared), "backlash_rad = 360 is a bare integer in radians")


def test_two_files_that_hold_one_name_are_reported():
    """Every command took the first of them (ADR-0036)."""
    for kind, directory, record in (
            ("robot", "robots", robot(robot_id="n")),
            ("actuator", "actuators", {**whole_record("actuator"), "actuator_id": "n"}),
            ("assembly", "assemblies", assembly(assembly_id="n")),
            ("harness", "harnesses", harness(harness_id="n"))):
        files = {"robots": {"f": robot()}}
        files[directory] = {**files.get(directory, {}), "a": record, "b": record}
        words = (f"{directory}/a.json and {directory}/b.json: each is the record of {kind} "
                 f"'n'")
        assert refuses(check_folder(**files), words), kind
        del files[directory]["b"]
        assert not refuses(check_folder(**files), "each is the record of"), kind


def test_a_field_that_a_file_gives_twice_is_reported():
    """The last value was checked, and nothing said that there was another (ADR-0038)."""
    for directory, record in (("robots", robot(robot_id="n")),
                              ("actuators", whole_record("actuator")),
                              ("assemblies", assembly()), ("harnesses", harness())):
        files = {"robots": {"f": robot()}}
        files[directory] = {**files.get(directory, {}), "n": record}
        before = check_folder(**files).failures
        files[directory]["n"] = given_twice(record, "schema_version", 7)
        [fault] = set(check_folder(**files).failures) - set(before)
        assert fault.startswith(f"{directory}/n.json: schema_version is given more than once, "
                                f"first as 7 and last as 0; it has to be given once"), fault
    # What the last value does to the rest of the record is not said: it may not be the one meant.
    turned = robot()
    turned["joints"][0]["limits"]["upper_rad"] = -9
    assert check_folder(robots={"n": turned}).failures
    [fault] = check_folder(robots={"n": given_twice(turned, "upper_rad", 1.5)}).failures
    assert fault.startswith("robots/n.json joint 'j1': limits.upper_rad is given more than once, "
                            "first as 1.5 and last as -9"), fault


def test_a_size_to_make_a_part_from_needs_a_source():
    """Only a TODO(source) was asked about, so a size without any source went into a project."""
    made, bought = robot(), robot()
    del made["links"][0]["source"], bought["links"][1]["source"]
    assert refuses(run("robot", made), "link 'base' make.size_mm has no source")
    assert not refuses(run("robot", bought), "has no source")
    # A position or a load does not depend on it, so no other answer asks.
    assert validate.first_fault(made, "robot", ("links",)) is None


def test_a_faulty_robot_hides_nothing_about_the_ones_after_it():
    """The check of a robot stopped at any failure in the report, and the report also holds
    those of the robots before it. So a robot after a faulty one was not checked beyond
    its required fields, and its assembly was told that the robot is not there."""
    robots = {rid: robot(robot_id=rid) for rid in ("a", "b", "z")}
    for faulty in robots.values():
        faulty["joints"][0]["axis"]["z"] = 0
    del robots["b"]["schema_version"], robots["b"]["kind"]
    robots["z"]["joints"][0]["actuator_id"] = "gone"
    assemblies = {f"assembly-{rid}": assembly({"step_id": "s", "joins": ["gone"]},
                                              assembly_id=rid, robot_id=rid)
                  for rid in ("b", "z")}
    harnesses = {f"harness-{rid}": harness(harness_id=rid, robot_id=rid, channels=[
        {"joint_id": "gone", "inverted": False}]) for rid in ("b", "z")}

    report = check_folder(robots=robots, assemblies=assemblies, harnesses=harnesses)
    assert report.failures == [
        "robots/a.json joint 'j1': axis is the zero vector, or not finite",
        "robots/b.json: missing required field 'schema_version'",
        "robots/b.json: missing required field 'kind'",
        "robots/z.json joint 'j1': axis is the zero vector, or not finite",
        "robots/z.json joint 'j1': actuator_id 'gone' is not in data/actuators/",
        "assemblies/assembly-z.json step 's': joins link 'gone', not in the robot record",
        "harnesses/harness-z.json channel for 'gone': joint 'gone' is not in the robot record"]
    # The file of `b` is there, so these two must not say that it is missing.
    assert [warning for warning in report.warnings if "robot_id" in warning] == [
        f"{name}-b.json: robot_id 'b' has no complete record in data/robots/, so this file "
        f"was not checked against it" for name in ("assemblies/assembly", "harnesses/harness")]


def test_a_value_of_the_wrong_type_ends_the_check_of_its_own_robot_only():
    """It could end the whole check in a traceback, which names no file."""
    for field, value, words in (
            ("source", "a data sheet", 'source is "a data sheet"; it has to be an object'),
            ("joints", 7, "joints is 7; it has to be an array"),
            ("robot_id", ["m"], 'robot_id is ["m"]; it has to be a string')):
        report = check_folder(robots={"a": robot(robot_id="a", source=None),
                                      "m": robot(**{field: value}),
                                      "z": robot(robot_id="z", source=None)})
        assert report.failures == [
            "robots/a.json: source is null; it has to be an object", f"robots/m.json: {words}",
            "robots/z.json: source is null; it has to be an object"]

    odd = robot()
    odd["joints"][0]["actuator_id"] = ["servo"]
    assert check_folder(robots={"odd": odd}).failures == [
        "robots/odd.json joint 'j1': actuator_id is [\"servo\"]; it has to be a string"]


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"pass  {name}")
        except AssertionError:
            failed += 1
            print(f"FAIL  {name}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
