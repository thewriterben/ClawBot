#!/usr/bin/env python3
"""The round trip ADR-0007 made claims about, actually run.

ADR-0005 was written on a claim about a converter nobody had written, and that
cost the repo its highest-priority open question. These tests are the standing
guard against the same thing happening to ADR-0007: every assertion it makes
about what URDF can and cannot express is exercised here against a real document.

    python tests/test_urdf.py
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import kinematics  # noqa: E402
import urdf  # noqa: E402

SRC = {"citation": "test fixture"}


def write(xml: str) -> Path:
    handle = tempfile.NamedTemporaryFile("w", suffix=".urdf", delete=False,
                                         encoding="utf-8")
    handle.write(xml)
    handle.close()
    return Path(handle.name)


def imported(xml: str):
    return urdf.import_urdf(write(xml), None)


# Every number that the import reads, each with a value of its own in this file.
READ = """<robot name="r"><link name="base"/><link name="hand"/>
  <link name="arm"><inertial><origin xyz="1 2 3"/><mass value="4"/></inertial></link>
  <joint name="j" type="revolute"><parent link="base"/><child link="arm"/>
    <origin xyz="5 6 7" rpy="0.1 0.2 0.3"/><axis xyz="0 0 1"/>
    <limit lower="-1" upper="1.5" effort="8" velocity="9"/></joint>
  <joint name="k" type="revolute"><parent link="arm"/><child link="hand"/><axis xyz="0 1 0"/>
    <limit lower="-2" upper="2.5" effort="18" velocity="19"/>
    <mimic joint="j" multiplier="2" offset="0.5"/></joint></robot>"""
PLACES = (("link 'arm'", "origin", "xyz", "1 2 3"), ("link 'arm'", "mass", "value", "4"),
          ("joint 'j'", "origin", "xyz", "5 6 7"), ("joint 'j'", "origin", "rpy", "0.1 0.2 0.3"),
          ("joint 'j'", "axis", "xyz", "0 0 1"), ("joint 'j'", "limit", "lower", "-1"),
          ("joint 'j'", "limit", "upper", "1.5"), ("joint 'j'", "limit", "effort", "8"),
          ("joint 'j'", "limit", "velocity", "9"), ("joint 'k'", "mimic", "multiplier", "2"),
          ("joint 'k'", "mimic", "offset", "0.5"))


def unreadable(xml: str) -> list[str]:
    """What the import stopped at."""
    try:
        robot, _ = imported(xml)
    except urdf.Unreadable as exc:
        return exc.places
    raise AssertionError(f"imported: {robot}")


def test_a_number_that_the_import_reads_is_one_or_stops_it():
    """ADR-0036. `effort="abc"` ended it in a traceback, and an `xyz` with two numbers was dropped:
    the joint then sat where its parent is."""
    imported(READ)
    everywhere, expected = READ, []
    for part, tag, field, value in PLACES:
        given, three = f'{field}="{value}"', len(value.split()) == 3
        assert READ.count(given) == 1, given
        texts = ["abc", "", "1 2", "1 2 3 4", "4m"]
        if tag != "limit":
            texts += ["nan 0 0" if three else "nan", "0 inf 0" if three else "-inf"]
        for text in texts:
            [said] = unreadable(READ.replace(given, f'{field}="{text}"'))
            assert said == (f'{part}: <{tag} {field}="{text}"> has to be '
                            f'{"three finite numbers" if three else "a finite number"}'), said
        everywhere = everywhere.replace(given, f'{field}="x"')
        expected.append(f'{part}: <{tag} {field}="x">')
    assert (sorted(said.split(" has to be")[0] for said in unreadable(everywhere))
            == sorted(expected))


# What may be there once: its part, its tag, how READ gives it, and what holds it.
GIVEN_ONCE = (
    ("link 'arm'", "inertial", READ[READ.index("<inertial>"):READ.index("</inertial>") + 11], ""),
    ("link 'arm'", "mass", '<mass value="4"/>', " in <inertial>"),
    ("link 'arm'", "origin", '<origin xyz="1 2 3"/>', " in <inertial>"),
    ("joint 'j'", "parent", '<parent link="base"/>', ""),
    ("joint 'j'", "child", '<child link="arm"/>', ""),
    ("joint 'j'", "origin", '<origin xyz="5 6 7" rpy="0.1 0.2 0.3"/>', ""),
    ("joint 'j'", "axis", '<axis xyz="0 0 1"/>', ""),
    ("joint 'j'", "limit", '<limit lower="-1" upper="1.5" effort="8" velocity="9"/>', ""),
    ("joint 'k'", "mimic", '<mimic joint="j" multiplier="2" offset="0.5"/>', ""),
)


def test_an_element_that_is_given_twice_stops_the_import():
    """The first one counted, and nothing said that there was another (ADR-0039)."""
    for part, tag, given, inside in GIVEN_ONCE:
        assert READ.count(given) == 1, given
        for times in (2, 3):
            assert unreadable(READ.replace(given, given * times)) == [
                f"{part}: <{tag}>{inside} is given {times} times; it has to be given once, "
                "because nothing says which one counts (ADR-0039)"]


def test_what_may_be_there_twice_and_what_nothing_reads_stop_no_import():
    """A link may have several pictures and shapes. The import keeps nothing of an <inertia> or a
    <safety_controller>, so nothing depends on which of two counts."""
    xml = READ.replace("</inertial>", '<inertia ixx="1"/>' * 2 + "</inertial>"
                       + "<visual/>" * 2 + "<collision/>" * 2)
    robot, _ = imported(xml.replace('<axis xyz="0 0 1"/>',
                                    '<axis xyz="0 0 1"/>' + "<safety_controller/>" * 2))
    plain, _ = imported(READ)
    for named, part in (("link_id", "links"), ("joint_id", "joints"), ("axis", "joints")):
        assert ([one.get(named) for one in robot[part]] == [one.get(named) for one in plain[part]])


def test_a_joint_that_never_moves_past_its_stop_is_named_both_ways():
    """The import keeps what the file says and names it. No file is written from it (ADR-0039)."""
    def still_at(offset):
        return imported(READ.replace('multiplier="2" offset="0.5"',
                                     f'multiplier="0" offset="{offset}"'))
    said = ("joint 'k': follows joint 'j' and never moves: it stands at 3 rad whatever is set, and "
            "its own limit stops it at 2.5 rad (ADR-0039)")
    robot, notes = still_at(3)
    assert said in notes
    xml, refusals = urdf.export_urdf({**robot, "tool": None})
    assert xml is None and said in refusals
    robot, notes = still_at(2.5)
    refusals = urdf.export_urdf({**robot, "tool": None})[1]
    assert not [words for words in notes + refusals if "ADR-0039" in words]


def test_a_file_that_is_no_robot_description_stops_the_import():
    no_xml = "it cannot be read as XML: "
    for text, words in (("", no_xml), ("no XML", no_xml), ("<robot>", no_xml),
                        ('<?xml version="1.0" encoding="none-such"?><robot/>', no_xml),
                        ('<?xml version="1.0" encoding="utf-32"?><robot/>', no_xml),
                        ("<html/>", "its outermost element is <html>, not <robot>")):
        [said] = unreadable(text)
        assert said.startswith(words), said
    try:
        urdf.import_urdf(Path(urdf.__file__).parent, None)
    except urdf.Unreadable as exc:
        assert exc.places[0].startswith("it cannot be opened: "), exc.places
    else:
        raise AssertionError("a folder was imported")


def test_the_command_line_names_what_it_cannot_import():
    path = write(READ.replace('effort="8"', 'effort="abc"'))
    answer = subprocess.run([sys.executable, urdf.__file__, "import", str(path)],
                            capture_output=True, text=True)
    assert (answer.returncode, answer.stdout) == (1, ""), answer
    assert answer.stderr.startswith("REFUSED: cannot import "), answer
    assert """joint 'j': <limit effort="abc"> has to be a finite number""" in answer.stderr, answer
    assert "Traceback" not in answer.stderr, answer


def exportable_robot() -> dict:
    """Fully sourced: bounds, effort and velocity all present. This one exports."""
    return {
        "schema_version": 0, "robot_id": "exportable", "kind": "arm",
        "base_link": "base", "tool": None,
        "links": [{"link_id": "base", "part_id": "mechanical/x", "source": SRC},
                  {"link_id": "arm", "part_id": "mechanical/x", "mass_g": 250,
                   "center_of_mass_mm": {"x": 50, "y": 0, "z": 10}, "source": SRC}],
        "joints": [{"joint_id": "j1", "type": "revolute", "parent": "base",
                    "child": "arm",
                    "origin": {"xyz_mm": {"x": 100, "y": 0, "z": 50}},
                    "axis": {"x": 0, "y": 0, "z": 1},
                    "limits": {"lower_rad": -1.5, "upper_rad": 1.5, "effort_nm": 2.0,
                               "velocity_rad_s": 3.0, "source": SRC},
                    "source": SRC}],
        "source": SRC,
    }


# --------------------------------------------------- import: do not believe defaults

def test_limit_without_bounds_imports_as_unknown_not_zero():
    """The finding at the centre of ADR-0007. urdfdom reads this as locked at zero."""
    robot, notes = imported("""
      <robot name="r">
        <link name="base"/><link name="arm"/>
        <joint name="j1" type="revolute">
          <parent link="base"/><child link="arm"/>
          <axis xyz="0 0 1"/>
          <limit effort="10" velocity="1"/>
        </joint>
      </robot>""")
    limits = robot["joints"][0]["limits"]
    assert "lower_rad" not in limits and "upper_rad" not in limits
    assert limits["effort_nm"] == 10.0 and limits["velocity_rad_s"] == 1.0
    assert any("LOCKED AT ZERO" in n for n in notes)


def test_missing_axis_is_recorded_as_a_format_default():
    robot, notes = imported("""
      <robot name="r">
        <link name="base"/><link name="arm"/>
        <joint name="j1" type="revolute">
          <parent link="base"/><child link="arm"/>
          <limit lower="-1" upper="1" effort="10" velocity="1"/>
        </joint>
      </robot>""")
    joint = robot["joints"][0]
    assert joint["axis"] == {"x": 1.0, "y": 0.0, "z": 0.0}
    assert "DEFAULTED by the format" in joint["source"]["citation"]
    assert any("silently use (1,0,0)" in n for n in notes)


def test_parent_and_child_are_actually_read():
    """An ElementTree element with no children is falsy; `find(...) or fallback`
    would silently blank every parent link. Guarding the fix."""
    robot, _ = imported("""
      <robot name="r">
        <link name="base"/><link name="arm"/>
        <joint name="j1" type="fixed">
          <parent link="base"/><child link="arm"/>
        </joint>
      </robot>""")
    assert robot["joints"][0]["parent"] == "base"
    assert robot["joints"][0]["child"] == "arm"


def test_metres_become_millimetres():
    robot, _ = imported("""
      <robot name="r">
        <link name="base"/><link name="arm"><inertial><mass value="0.25"/></inertial></link>
        <joint name="j1" type="fixed">
          <parent link="base"/><child link="arm"/>
          <origin xyz="0.1 0 0.05" rpy="0 1.5708 0"/>
        </joint>
      </robot>""")
    assert robot["joints"][0]["origin"]["xyz_mm"] == {"x": 100.0, "y": 0.0, "z": 50.0}
    assert abs(robot["joints"][0]["origin"]["rpy_rad"]["p"] - 1.5708) < 1e-9
    assert robot["links"][1]["mass_g"] == 250.0        # kg -> g


def test_underscored_names_are_renamed_and_the_rename_is_reported():
    robot, notes = imported("""
      <robot name="r">
        <link name="base_link"/><link name="upper_arm"/>
        <joint name="shoulder_pan" type="fixed">
          <parent link="base_link"/><child link="upper_arm"/>
        </joint>
      </robot>""")
    assert robot["base_link"] == "base-link"
    assert robot["joints"][0]["joint_id"] == "shoulder-pan"
    assert any("renamed 'base_link' -> 'base-link'" in n for n in notes)


def test_geometry_and_inertia_are_not_imported_but_are_flagged():
    robot, _ = imported("""
      <robot name="r">
        <link name="base">
          <visual><geometry><box size="0.1 0.1 0.1"/></geometry></visual>
          <inertial><mass value="1"/>
            <inertia ixx="1" ixy="0" ixz="0" iyy="1" iyz="0" izz="1"/></inertial>
        </link>
      </robot>""")
    note = robot["links"][0]["note"]
    assert "not imported" in note and "OpenDesignCore" in note
    assert "inertia tensor" in note
    assert "make" not in robot["links"][0]        # no fabricated size_mm


def test_a_weight_is_imported_with_its_place():
    """The `origin` of an `inertial` is where the weight sits, in metres (ADR-0031)."""
    robot, notes = imported("""
      <robot name="r">
        <link name="base">
          <inertial><origin xyz="0.1 0 -0.02"/><mass value="0.25"/></inertial>
        </link>
      </robot>""")
    assert robot["links"][0]["mass_g"] == 250
    assert robot["links"][0]["center_of_mass_mm"] == {"x": 100, "y": 0, "z": -20}
    assert notes == []


def test_a_weight_with_no_place_imports_as_unknown_not_as_the_joint():
    """urdfdom puts it at the link's own origin and logs nothing. There it would not load
    the joint that moves the link, so `hold` could say `holds` for a joint that does not."""
    for origin in ("", '<origin rpy="0 0 0"/>'):
        robot, notes = imported(f"""
          <robot name="r">
            <link name="base"/>
            <link name="arm"><inertial>{origin}<mass value="0.25"/></inertial></link>
            <joint name="j1" type="fixed">
              <parent link="base"/><child link="arm"/>
            </joint>
          </robot>""")
        arm = robot["links"][1]
        assert arm["mass_g"] == 250 and "center_of_mass_mm" not in arm, origin
        assert [n for n in notes if "link 'arm'" in n and "unknown" in n], origin


def test_mimic_survives_import():
    robot, _ = imported("""
      <robot name="r">
        <link name="base"/><link name="l"/><link name="r2"/>
        <joint name="left" type="prismatic">
          <parent link="base"/><child link="l"/><axis xyz="1 0 0"/>
          <limit lower="0" upper="0.02" effort="5" velocity="0.1"/>
        </joint>
        <joint name="right" type="prismatic">
          <parent link="base"/><child link="r2"/><axis xyz="1 0 0"/>
          <limit lower="0" upper="0.02" effort="5" velocity="0.1"/>
          <mimic joint="left" multiplier="-1"/>
        </joint>
      </robot>""")
    mimic = robot["joints"][1]["mimic"]
    assert mimic["joint"] == "left" and mimic["multiplier"] == -1.0


def coupled(leads: str, follows: str, mimic: dict) -> str:
    """Two joints on one base. The one that follows comes first in the file, which URDF allows."""
    def joint(name, kind, axis, inside=""):
        return (f'<joint name="{name}" type="{kind}"><parent link="base"/>'
                f'<child link="{name}-part"/><axis xyz="{axis}"/>'
                f'<limit lower="-1" upper="1" effort="1" velocity="1"/>{inside}</joint>')
    numbers = " ".join(f'{key}="{value}"' for key, value in mimic.items())
    return ('<robot name="r"><link name="base"/><link name="pinion-part"/><link name="rack-part"/>'
            + joint("rack", follows, "0 0 1", f'<mimic joint="pinion" {numbers}/>')
            + joint("pinion", leads, "0 1 0") + "</robot>")


COUPLINGS = [
    # the joint that leads, the one that follows, in the file (m, rad), in the record (mm, rad)
    ("revolute", "prismatic", {"multiplier": .01, "offset": .002}, {"multiplier": 10, "offset": 2}),
    ("prismatic", "revolute", {"multiplier": 100, "offset": .5}, {"multiplier": .1, "offset": .5}),
    ("prismatic", "prismatic", {"multiplier": -1.7, "offset": .002}, {"multiplier": -1.7, "offset": 2}),
    ("continuous", "revolute", {"multiplier": -2, "offset": .5}, {"multiplier": -2, "offset": .5}),
    ("prismatic", "prismatic", {}, {}),
]


def same_numbers(mimic: dict, wanted: dict) -> bool:
    numbers = {key: float(value) for key, value in mimic.items() if key != "joint"}
    return (mimic["joint"] == "pinion" and numbers.keys() == wanted.keys()
            and all(abs(numbers[key] - wanted[key]) < 1e-9 for key in wanted))


def test_a_mimic_is_imported_in_millimetres_where_a_joint_slides():
    """Absent, a multiplier means 1 in both. Between a joint that turns and one that slides
    that is 1 m per radian in the file, so the record has to say 1000."""
    absent = ("revolute", "prismatic", {}, {"multiplier": 1000})
    for leads, follows, in_file, in_record in [*COUPLINGS, absent]:
        robot, _ = imported(coupled(leads, follows, in_file))
        mimic = robot["joints"][0]["mimic"]
        assert same_numbers(mimic, in_record), (leads, follows, mimic)


def test_a_rack_read_from_a_file_loads_its_pinion():
    """1 kg goes up 10 mm per radian, so the pinion holds 9.80665 N on 0.01 m. In metres the
    pinion would seem to carry a thousandth of it, and `hold` would say `holds` (ADR-0031)."""
    robot, _ = imported(coupled("revolute", "prismatic", {"multiplier": .01}))
    for link in robot["links"]:
        link.update(mass_g=0)
    nowhere = {"x": 0, "y": 0, "z": 0}
    robot["links"][2].update(mass_g=1000, center_of_mass_mm=nowhere)
    robot["tool"] = {"offset": {"xyz_mm": nowhere}, "attached_to": "rack-part", "mass_g": 0,
                     "source": SRC}
    assert kinematics.fk_verdict(robot, {"pinion": 1})["tool_mm"] == [0, 0, 10]
    (row,) = kinematics.hold_verdict(robot, {}, 0)["joints"]
    assert row["static_load_nm"] == .0981 and row["carries"] == ["rack"]


def test_safety_controller_is_flagged_as_a_second_limit_set():
    _, notes = imported("""
      <robot name="r">
        <link name="base"/><link name="arm"/>
        <joint name="j1" type="revolute">
          <parent link="base"/><child link="arm"/><axis xyz="0 0 1"/>
          <limit lower="-1" upper="1" effort="10" velocity="1"/>
          <safety_controller k_velocity="10" soft_lower_limit="-0.9"/>
        </joint>
      </robot>""")
    assert any("second limit set" in n for n in notes)


def test_an_import_does_not_say_whether_there_is_a_tool():
    """The format has no word for one, and null would say that there is none (ADR-0036)."""
    robot, _ = imported('<robot name="r"><link name="base"/></robot>')
    assert "tool" not in robot and "`tool` is left out" in robot["note"]
    answer = kinematics.fk_verdict(robot, {})
    assert (answer["verdict"], answer["missing"]) == ("incomplete", "tool")
    assert kinematics.fk_verdict(robot | {"tool": None}, {})["tool_mm"] == [0, 0, 0]
    # A file that ClawBot wrote has the tool as a link, so its offset is in the record already.
    assert "a second one would count it twice" in robot["note"]


# ----------------------------------------------------- export: refuse, do not default

def test_export_refuses_a_joint_with_unknown_limits_and_names_it():
    robot = exportable_robot()
    robot["joints"][0]["limits"] = None
    xml, refusals = urdf.export_urdf(robot)
    assert xml is None
    assert any("j1" in r and "cannot say 'unknown'" in r for r in refusals)


def test_export_refuses_missing_effort_and_velocity_separately():
    """urdfdom treats both as fatal, so both are refusals, not one."""
    robot = exportable_robot()
    del robot["joints"][0]["limits"]["effort_nm"]
    del robot["joints"][0]["limits"]["velocity_rad_s"]
    xml, refusals = urdf.export_urdf(robot)
    assert xml is None
    assert any("effort_nm" in r for r in refusals)
    assert any("velocity_rad_s" in r for r in refusals)


def test_export_reports_every_offending_joint_not_just_the_first():
    robot = exportable_robot()
    robot["links"].append({"link_id": "hand", "part_id": "mechanical/x", "source": SRC})
    robot["joints"].append({"joint_id": "j2", "type": "revolute", "parent": "arm",
                            "child": "hand", "origin": {},
                            "axis": {"x": 0, "y": 1, "z": 0}, "limits": None,
                            "source": SRC})
    robot["joints"][0]["limits"] = None
    _, refusals = urdf.export_urdf(robot)
    assert any("j1" in r for r in refusals) and any("j2" in r for r in refusals)


def test_a_fully_sourced_robot_does_export():
    xml, refusals = urdf.export_urdf(exportable_robot())
    assert refusals == []
    assert '<robot name="exportable">' in xml
    assert 'lower="-1.5"' in xml and 'effort="2"' in xml


def test_export_writes_metres():
    xml, _ = urdf.export_urdf(exportable_robot())
    assert 'xyz="0.1 0 0.05"' in xml       # 100 mm, 50 mm -> metres


def test_a_mimic_is_exported_in_metres_where_a_joint_slides():
    """Absent, it is 1 mm per radian in the record, and the file has to say 0.001."""
    absent = ("revolute", "prismatic", {"multiplier": .001}, {})
    for leads, follows, in_file, in_record in [*COUPLINGS, absent]:
        robot, _ = imported(coupled(leads, follows, {}))
        robot["joints"][0]["mimic"] = {"joint": "pinion", **in_record}
        xml, refusals = urdf.export_urdf(robot | {"tool": None})
        assert refusals == []
        mimic = ET.fromstring(xml).find(".//mimic").attrib
        assert same_numbers(mimic, in_file), (leads, follows, mimic)


def links_that_say_so(xml: str) -> list:
    """The links of a file with a note in them that the record gives a weight."""
    reader = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    return [link.get("name") for link in ET.fromstring(xml, reader).iter("link")
            if any(part.tag is ET.Comment and "weight" in part.text for part in link)]


def top_of(xml: str) -> str:
    """What the file says before its robot begins, on one line."""
    return " ".join(xml[:xml.index("<robot")].split())


def test_export_leaves_a_weight_out_and_the_link_says_so():
    """Beside a weight the format wants an inertia, and a record has none (ADR-0033). A
    weight that nobody gave a place is left out like any other, and so is one of 0: a
    reader may count a link without a weight as 1 kg."""
    for weight in ({"mass_g": 250, "center_of_mass_mm": {"x": 50, "y": 0, "z": 10}},
                   {"mass_g": 250}, {"mass_g": 0}):
        robot = exportable_robot()
        robot["links"][1] = {"link_id": "arm", "source": SRC, **weight}
        xml, refusals = urdf.export_urdf(robot)
        assert refusals == [], weight
        assert "<inertial" not in xml and "<mass" not in xml, weight
        assert links_that_say_so(xml) == ["arm"], weight
        assert "ADR-0033" in top_of(xml) and "the tool" not in top_of(xml), weight
        assert urdf.weights_left_out(robot) == ["link 'arm'"], weight


def endless_robot(**numbers) -> dict:
    """`exportable_robot` with a joint that turns without stops, and these numbers for it."""
    robot = exportable_robot()
    robot["joints"][0].update(type="continuous", limits={**numbers, "source": SRC})
    return robot


def test_a_joint_without_stops_keeps_its_torque_and_speed():
    """Both were left out, and nothing said so (ADR-0035)."""
    xml, refusals = urdf.export_urdf(endless_robot(effort_nm=2.0, velocity_rad_s=3.0))
    assert refusals == [] and '<limit effort="2" velocity="3"/>' in xml
    robot, notes = imported(xml)
    back = dict(robot["joints"][0]["limits"])
    assert back.pop("source") and back == {"effort_nm": 2.0, "velocity_rad_s": 3.0}
    assert not any("<limit>" in note for note in notes)


def test_one_of_the_two_alone_is_left_out_and_the_file_says_so():
    """urdfdom takes a <limit> with both or none at all."""
    for field, other in (("effort_nm", "velocity_rad_s"), ("velocity_rad_s", "effort_nm")):
        robot = endless_robot(**{field: 2.0})
        xml, refusals = urdf.export_urdf(robot)
        assert refusals == [] and "<limit" not in xml
        assert f"The record gives {field} for this joint and no {other}." in xml
        assert urdf.limits_left_out(robot) == [f"{field} of joint 'j1'"]


def test_nothing_is_said_of_a_joint_without_stops_and_without_numbers():
    robot = exportable_robot()
    robot["joints"][0].update(type="continuous", limits=None)
    xml, refusals = urdf.export_urdf(robot)
    assert refusals == [] and "<limit" not in xml and "for this joint" not in xml
    assert urdf.limits_left_out(robot) == []


def with_a_limit(jtype: str, limit: str) -> str:
    """A file with one joint, and this text for what is in its <limit>."""
    return ('<robot name="r"><link name="base"/><link name="arm"/>'
            f'<joint name="j1" type="{jtype}"><parent link="base"/><child link="arm"/>'
            f'<axis xyz="0 0 1"/><limit {limit}/></joint></robot>')


def test_a_number_too_large_to_work_with_stops_the_import():
    """A metre becomes 1000 mm, so the largest here is a thousandth of the largest in a record. In
    a <limit> it stops nothing and comes in as UNKNOWN, as one that is not finite (ADR-0040)."""
    for part, tag, field, value in PLACES:
        if tag == "limit":
            continue
        given, three = f'{field}="{value}"', len(value.split()) == 3
        for text, taken in (("1e73", False), ("-1e73", False), ("1e72", True), ("-1e72", True)):
            text += " 0 0" * three
            xml = READ.replace(given, f'{field}="{text}"')
            if taken:
                imported(xml)
                continue
            [said] = unreadable(xml)
            assert said == (f'{part}: <{tag} {field}="{text}"> has to be '
                            f'{"three numbers, each" if three else "a number"} between -1e+72 and '
                            "1e+72 (ADR-0040)"), said
    robot, _ = imported(READ.replace('xyz="1 2 3"', 'xyz="1e72 -1e72 0"'))
    robot["tool"] = None        # the one field that no file says anything about
    assert urdf.validate.first_fault(robot, "robot", tuple(robot)) is None
    for said, limits in (("1e73", None), ("1e72", 1e72)):
        stops = f'lower="-{said}" upper="{said}" effort="{said}" velocity="{said}"'
        robot, notes = imported(with_a_limit("revolute", stops))
        told = [note for note in notes if "imported as UNKNOWN" in note and stops in note]
        got = robot["joints"][0].get("limits")
        assert (got and got["upper_rad"], len(told)) == (limits, limits is None), (said, notes)


def test_an_effort_or_a_velocity_of_zero_comes_in_as_unknown():
    """The format's own schema puts a 0 where nobody gave one, so a 0 says nothing. Neither does
    a number below 0, or one that is not finite (ADR-0035)."""
    for said in ("0", "0.0", "-1", "nan", "inf"):
        both = f'effort="{said}" velocity="{said}"'
        robot, notes = imported(with_a_limit("revolute", f'lower="-1" upper="1" {both}'))
        limits = dict(robot["joints"][0]["limits"])
        assert limits.pop("source") and limits == {"lower_rad": -1, "upper_rad": 1}, said
        told = [note for note in notes if "imported as UNKNOWN" in note]
        assert len(told) == 1 and both in told[0], said


def test_a_joint_without_stops_gets_none_from_a_file():
    """urdfdom's own export writes lower and upper into every <limit> (ADR-0035)."""
    for stops in ('lower="0" upper="0"', 'lower="-1" upper="1"', 'upper="1"'):
        robot, notes = imported(with_a_limit("continuous", f'{stops} effort="2" velocity="3"'))
        limits = dict(robot["joints"][0]["limits"])
        assert limits.pop("source") and limits == {"effort_nm": 2, "velocity_rad_s": 3}, stops
        assert len([note for note in notes if "the stops of joint 'j1'" in note]) == 1, stops


def test_one_stop_alone_is_kept_and_the_other_is_unknown():
    """Both were dropped, the one that the file gives as well."""
    for given, gone in (("lower", "upper"), ("upper", "lower")):
        robot, notes = imported(with_a_limit("revolute", f'{given}="0.5" effort="2" velocity="3"'))
        limits = robot["joints"][0]["limits"]
        assert limits[f"{given}_rad"] == 0.5 and f"{gone}_rad" not in limits
        assert any(f"present with no {gone}. urdfdom reads that as 0" in note for note in notes)


def test_two_stops_of_zero_are_kept_with_a_word_about_them():
    """The file may mean it, and nothing in it tells."""
    robot, notes = imported(with_a_limit("revolute", 'lower="0" upper="0" effort="2" velocity="3"'))
    limits = robot["joints"][0]["limits"]
    assert limits["lower_rad"] == limits["upper_rad"] == 0
    assert len([note for note in notes if "lower and upper 0" in note]) == 1


def test_two_names_that_become_one_are_said_and_never_written():
    """`arm_1` and `arm-1` are two links in a file and one id here."""
    robot, notes = imported(
        '<robot name="r"><link name="base"/><link name="arm_1"/><link name="arm-1"/>'
        '<joint name="j1" type="fixed"><parent link="base"/><child link="arm_1"/></joint>'
        '<joint name="j2" type="fixed"><parent link="base"/><child link="arm-1"/></joint></robot>')
    assert any("duplicate link_id 'arm-1'" in note for note in notes)
    xml, refusals = urdf.export_urdf(robot | {"tool": None})
    assert xml is None and any("duplicate link_id 'arm-1'" in said for said in refusals)


GONE = object()
FAULTY = [
    (("joints", 0, "origin", "xyz_mm", "x"), float("nan"), "origin.xyz_mm.x is NaN"),
    (("joints", 0, "origin", "xyz_mm"), {"x": 100}, "missing required field 'origin.xyz_mm.y'"),
    (("joints", 0, "limits", "effort_nm"), float("nan"), "limits.effort_nm is NaN"),
    (("joints", 0, "limits", "effort_nm"), 0, "limits.effort_nm is 0"),
    (("joints", 0, "limits", "velocity_rad_s"), -1, "limits.velocity_rad_s is -1"),
    (("joints", 0, "limits", "lower_rad"), 2, "limits.lower_rad (2) exceeds upper_rad (1.5)"),
    (("joints", 0, "limits", "lower_rad"), -90, "If this is degrees, it is -1.5708 rad"),
    (("joints", 0, "limits", "lower_deg"), -90, "unknown field 'limits.lower_deg'"),
    (("joints", 0, "limits", "source"), GONE, "joint 'j1' limits: no source"),
    (("joints", 0, "source"), GONE, "joint 'j1': missing required field 'source'"),
    (("joints", 0, "source", "citation"), " ", "its source has no citation"),
    (("joints", 0, "type"), "hinge", 'type is "hinge"'),
    (("joints", 0, "type"), "fixed", "type 'fixed' carries limits"),
    (("joints", 0, "type"), "continuous", "carries lower_rad, upper_rad"),
    (("joints", 0, "mimic"), {"joint": "nobody"}, "mimic names joint 'nobody'"),
    (("joints", 0, "mimic"), {"joint": "j1"}, "mimic names itself"),
    (("links", 0, "link_id"), "arm", "duplicate link_id 'arm'"),
    (("links", 1, "source"), GONE, "link 'arm': no source"),
    (("links", 1, "center_of_mass_mm"), {"x": 50, "z": 10}, "'center_of_mass_mm.y'"),
    (("links",), GONE, "missing required field 'links'"),
    (("joints",), 5, "joints is 5; it has to be an array"),
    (("robot_id",), GONE, "missing required field 'robot_id'"),
    (("base_link",), GONE, "missing required field 'base_link'"),
    (("source",), GONE, "missing required field 'source'"),
    (("tool",), {"mass_g": 40, "source": SRC}, "missing required field 'tool.offset'"),
    (("payload_kg",), 5, "unknown field 'payload_kg'"),
]


def test_nothing_is_written_from_a_record_that_is_not_what_its_schema_says():
    """Most of these were written as if they were, and some ended in a traceback (ADR-0034)."""
    for path, value, words in FAULTY:
        robot = json.loads(json.dumps(exportable_robot()))
        *way, last = path
        part = robot
        for step in way:
            part = part[step]
        if value is GONE:
            del part[last]
        else:
            part[last] = value
        xml, refusals = urdf.export_urdf(robot)
        assert xml is None and any(words in said for said in refusals), (path, value, refusals)


def test_every_part_with_a_weight_is_named():
    """The tool as well, whose link says so like any other."""
    robot = exportable_robot()
    robot["links"][0]["mass_g"] = 900
    for weight in (40, 0):
        robot["tool"] = {"offset": {}, "mass_g": weight, "source": SRC}
        xml, _ = urdf.export_urdf(robot)
        assert urdf.weights_left_out(robot) == ["link 'base'", "link 'arm'", "the tool"]
        assert links_that_say_so(xml) == ["base", "arm", "tool"]


def test_a_file_that_lacks_no_weight_says_nothing_about_weights():
    robot = exportable_robot()
    robot["links"][1] = {"link_id": "arm", "source": SRC}
    robot["tool"] = {"offset": {}}
    xml, _ = urdf.export_urdf(robot)
    assert "weight" not in xml.lower() and urdf.weights_left_out(robot) == []


def test_a_name_with_two_hyphens_does_not_break_the_file():
    """`arm--2` is a valid id, and XML allows no `--` inside a comment."""
    robot = exportable_robot()
    robot["links"][1]["link_id"] = robot["joints"][0]["child"] = "arm--2"
    robot["tool"] = {"tool_id": "tool--2", "offset": {}, "mass_g": 40, "source": SRC}
    xml, _ = urdf.export_urdf(robot)
    assert links_that_say_so(xml) == ["arm--2", "tool--2"]


def test_export_carries_a_header_saying_provenance_is_lost():
    xml, _ = urdf.export_urdf(exportable_robot())
    assert "Provenance does not survive" in xml


# -------------------------------------------------- export: the tool is a link of its own

def with_a_tool(**more) -> dict:
    """On the arm, 10 mm further along x, 20 back along y, 30 up, and turned."""
    return exportable_robot() | {"tool": {
        "offset": {"xyz_mm": {"x": 10, "y": -20, "z": 30},
                   "rpy_rad": {"r": 0.1, "p": 0.2, "y": 0.3}}, "source": SRC, **more}}


def links_of(xml: str) -> list:
    return [link.get("name") for link in ET.fromstring(xml).iter("link")]


def mount(xml: str) -> dict:
    """What a file says about the joint that holds the tool."""
    joint = ET.fromstring(xml).find("joint[@name='tool_mount']")
    return {"type": joint.get("type")} | {part.tag: part.attrib for part in joint}


def test_the_tool_is_a_link_of_its_own_at_its_offset():
    """The format has no word for a tool. Without this link, a reader takes the end of the arm
    for the end of the tool, and nothing tells it otherwise (ADR-0035)."""
    xml, refusals = urdf.export_urdf(with_a_tool(tool_id="probe"))
    assert refusals == [] and links_of(xml) == ["base", "arm", "probe"]
    assert mount(xml) == {"type": "fixed", "parent": {"link": "arm"}, "child": {"link": "probe"},
                          "origin": {"xyz": "0.01 -0.02 0.03", "rpy": "0.1 0.2 0.3"}}


def test_a_tool_without_a_name_is_called_tool():
    """And one without an offset gets no `<origin>`."""
    robot = exportable_robot() | {"tool": {"offset": {}}}
    xml, refusals = urdf.export_urdf(robot)
    assert refusals == [] and links_of(xml) == ["base", "arm", "tool"]
    assert mount(xml) == {"type": "fixed", "parent": {"link": "arm"}, "child": {"link": "tool"}}


def test_a_robot_without_a_tool_gets_no_part_for_one():
    xml, refusals = urdf.export_urdf(exportable_robot())
    assert refusals == [] and links_of(xml) == ["base", "arm"] and "tool" not in xml


def test_a_tool_with_the_name_of_a_link_is_refused():
    """A file with two links of one name does not say which one a joint means."""
    named = with_a_tool(tool_id="arm")
    unnamed = with_a_tool()
    unnamed["links"][1]["link_id"] = unnamed["joints"][0]["child"] = "tool"
    for robot, name in ((named, "arm"), (unnamed, "tool")):
        xml, refusals = urdf.export_urdf(robot)
        assert xml is None and len(refusals) == 1
        assert f"with the name '{name}'" in refusals[0] and "tool_id" in refusals[0]
        robot["tool"]["tool_id"] = "probe"
        assert links_of(urdf.export_urdf(robot)[0]) == ["base", name, "probe"]


def test_no_joint_of_a_record_is_called_like_the_one_that_holds_the_tool():
    """An id has no `_`, so the two never meet in a file."""
    robot = with_a_tool()
    robot["joints"][0]["joint_id"] = urdf.TOOL_JOINT
    xml, refusals = urdf.export_urdf(robot)
    assert xml is None and "joint_id" in refusals[0]


def test_the_tool_hangs_on_the_link_that_the_record_names():
    """Two fingers are two ends. Which one has the tool, or whether the palm has it, only the
    record can say (ADR-0029)."""
    robot = with_a_tool()
    for name in ("finger", "thumb"):
        robot["links"].append({"link_id": name, "source": SRC})
        robot["joints"].append({"joint_id": f"to-{name}", "type": "fixed", "parent": "arm",
                                "child": name, "origin": {}, "source": SRC})
    xml, refusals = urdf.export_urdf(robot)
    assert xml is None and len(refusals) == 1 and "2 ends (finger, thumb)" in refusals[0]
    for name in ("thumb", "arm"):
        robot["tool"]["attached_to"] = name
        xml, refusals = urdf.export_urdf(robot)
        assert refusals == [] and mount(xml)["parent"] == {"link": name}
    robot["tool"]["attached_to"] = "gone"
    assert urdf.export_urdf(robot) == (None, ["tool.attached_to 'gone' is not a declared link"])
    # Without a tool there is nothing to ask.
    robot["tool"] = None
    assert urdf.export_urdf(robot)[1] == []


def test_a_broken_tree_is_the_only_fault():
    """Where the arm ends cannot be asked then, so nothing is said of the tool."""
    for robot in with_a_tool(), with_a_tool(attached_to="loose"):
        robot["links"].append({"link_id": "loose", "source": SRC})
        xml, refusals = urdf.export_urdf(robot)
        assert xml is None and len(refusals) == 1 and "loose" in refusals[0], refusals


# ------------------------------------------------------------------- the round trip

def test_structure_survives_the_round_trip():
    """ADR-0007's surviving half: structure maps both ways."""
    original = exportable_robot()
    xml, refusals = urdf.export_urdf(original)
    assert refusals == []
    back, _ = urdf.import_urdf(write(xml), "exportable")

    assert back["base_link"] == original["base_link"]
    assert [l["link_id"] for l in back["links"]] == \
           [l["link_id"] for l in original["links"]]
    joint_out, joint_in = original["joints"][0], back["joints"][0]
    for field in ("joint_id", "type", "parent", "child"):
        assert joint_in[field] == joint_out[field]
    assert joint_in["axis"] == joint_out["axis"]
    for field in ("lower_rad", "upper_rad", "effort_nm", "velocity_rad_s"):
        assert abs(joint_in["limits"][field] - joint_out["limits"][field]) < 1e-9
    for k in "xyz":
        assert abs(joint_in["origin"]["xyz_mm"][k]
                   - joint_out["origin"]["xyz_mm"][k]) < 1e-6
    # The weight does not survive. Absent is right here, and a 0 would be a claim.
    assert original["links"][1]["mass_g"] == 250
    assert not {"mass_g", "center_of_mass_mm"} & set(back["links"][1])


def test_the_end_of_the_tool_is_the_same_point_after_the_round_trip():
    """The arm stands on (100, 0, 50). After a quarter turn, 10 along x is 10 along y, and 20
    back along y is 20 along x. The tool comes back as a link, which is then the end."""
    original = with_a_tool(tool_id="probe")
    original["joints"][0]["limits"]["upper_rad"] = 2
    xml, _ = urdf.export_urdf(original)
    back, _ = urdf.import_urdf(write(xml), "exportable")
    assert "tool" not in back and back["links"][-1]["link_id"] == "probe"
    for robot in (original, back | {"tool": None}):
        answer = kinematics.fk_verdict(robot, {"j1": math.pi / 2})
        assert [round(c, 3) for c in answer["tool_mm"]] == [120, 10, 80], answer


def test_provenance_does_not_survive_the_round_trip():
    """ADR-0007's other half, and the reason URDF is not the storage format:
    the citation that made a joint limit admissible has nowhere to live."""
    original = exportable_robot()
    original["joints"][0]["limits"]["source"] = {"citation": "vendor datasheet p.4"}
    xml, _ = urdf.export_urdf(original)
    assert "vendor datasheet" not in xml
    back, _ = urdf.import_urdf(write(xml), "exportable")
    assert "vendor datasheet" not in back["joints"][0]["limits"]["source"]["citation"]
    assert "URDF import" in back["joints"][0]["limits"]["source"]["citation"]


def test_an_honest_incomplete_robot_cannot_round_trip_at_all():
    """The asymmetry ADR-0007 accepted: the records this repo exists to hold are
    exactly the ones URDF cannot represent."""
    robot = exportable_robot()
    robot["joints"][0]["limits"] = None
    xml, refusals = urdf.export_urdf(robot)
    assert xml is None and refusals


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
