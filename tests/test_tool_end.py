"""Whether a robot has a tool, and which link carries it when there is more than one end, or none.
Known answers throughout."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import affordance  # noqa: E402
import kinematics as kin  # noqa: E402
import urdf  # noqa: E402
from test_kinematics import SRC, planar_arm  # noqa: E402
from test_validate import refuses, run, warns  # noqa: E402

PROBE = {"tool_id": "probe", "offset": {"xyz_mm": {"x": 100, "y": 0, "z": 0}},
         "mass_g": 0, "source": SRC}


def joint(name, parent, child, x, y, **other):
    """Turns about y, so that a mass in front of it pulls on it."""
    return {"joint_id": name, "type": "revolute", "parent": parent, "child": child,
            "origin": {"xyz_mm": {"x": x, "y": y, "z": 0}}, "axis": {"x": 0, "y": 1, "z": 0},
            "limits": {"lower_rad": 0, "upper_rad": 1, "effort_nm": 10, "source": SRC},
            "source": SRC, **other}


def robot(joints, tool):
    return {
        "schema_version": 0, "robot_id": "two-ends", "kind": "arm", "base_link": "base",
        "links": [{"link_id": lid, "part_id": "mechanical/x", "mass_g": 0, "source": SRC}
                  for lid in dict.fromkeys(("base", *(j["child"] for j in joints)))],
        "joints": joints, "tool": tool, "source": SRC,
    }


def two_arms(tool, swap=False):
    """At pose zero the left arm ends at (100, 0, 0) and the right one at (0, 40, 0)."""
    arms = [joint("j-left", "base", "left", 100, 0), joint("j-right", "base", "right", 0, 40)]
    return robot(arms[::-1] if swap else arms, tool)


def gripper(tool):
    """A palm at (100, 0, 0) with two fingers that open together along y."""
    def finger(name, y, lower, upper, **other):
        return joint(f"j-{name}", "palm", name, 30, y, type="prismatic",
                     limits={"lower_mm": lower, "upper_mm": upper, "source": SRC}, **other)

    return robot([joint("wrist", "base", "palm", 100, 0), finger("thumb", 10, 0, 20),
                  finger("index", -10, -20, 0,
                         mimic={"joint": "j-thumb", "multiplier": -1})], tool)


def answers(record):
    """Every answer that depends on where the tool is."""
    return [kin.fk_verdict(record, {}),
            kin.reach_verdict(record, (0, 0, 0), 1.0, 10, 0),
            kin.hold_verdict(record, {}, 1000),
            affordance.affordance(record, (0, 0, 0), 1000, 1.0, 10, 0)]


def test_a_record_that_says_nothing_about_a_tool_is_incomplete():
    """Null says that there is none. Left out, a bare arm would be answered for, and the gripper
    that nobody mentioned has a length and a weight (ADR-0036)."""
    record = planar_arm(tool=False)
    assert kin.fk_verdict(record, {})["tool_mm"] == [100, 0, 0]
    assert "tool" not in [answer.get("missing") for answer in answers(record)]
    assert run("robot", record).failures == []
    del record["tool"]
    words = ("missing required field 'tool'. Nobody has said whether this robot has one; null "
             "says that it has none (ADR-0036)")
    for answer in answers(record):
        assert (answer["verdict"], answer["missing"]) == ("incomplete", "tool")
        assert answer["detail"] == words and "tool_mm" not in answer
    assert refuses(run("robot", record), words)
    assert urdf.export_urdf(record) == (None, [words])


def test_two_ends_and_none_named_is_incomplete():
    """With and without a tool, and the same whichever arm the record lists first."""
    for tool in (PROBE, None):
        listed, swapped = (answers(two_arms(tool, swap)) for swap in (False, True))
        assert listed == swapped
        for verdict in listed:
            assert (verdict["verdict"], verdict["missing"]) == ("incomplete", "tool.attached_to")
            assert "2 ends (left, right)" in verdict["detail"]
            assert "tool_mm" not in verdict


def test_joints_that_lead_back_are_incomplete():
    """A loop back to the base has no end at all, and the tool used to sit at the base then.
    The joint that closes the loop is named, wherever the record lists it."""
    chain = [joint("j1", "base", "a", 100, 0), joint("j2", "a", "b", 100, 0)]
    for link in ("base", "a"):
        back = joint("j3", "b", link, 0, 0)
        for joints in (chain + [back], [back] + chain):
            for tool in (None, dict(PROBE, attached_to="b")):
                for verdict in answers(robot(joints, tool)):
                    assert (verdict["verdict"], verdict["missing"]) == ("incomplete",
                                                                        "joint 'j3'")
                    assert f"leads to link '{link}', which already" in verdict["detail"]
                    assert "tool_mm" not in verdict


def test_the_named_end_carries_the_tool():
    for swap in (False, True):
        for link, place in (("left", [200, 0, 0]), ("right", [100, 40, 0])):
            verdict = kin.fk_verdict(two_arms(dict(PROBE, attached_to=link), swap), {})
            assert verdict["tool_mm"] == place
            assert verdict["tool_offset"] == f"tool 'probe' at (100, 0, 0) mm from link '{link}'"


def test_reach_is_about_the_named_end():
    """Without random samples reach tries the ends of the travel, and all joints at 0 is one."""
    left, right = (two_arms(dict(PROBE, attached_to=link)) for link in ("left", "right"))
    for record, target, verdict in ((left, (200, 0, 0), "reachable"),
                                    (right, (100, 40, 0), "reachable"),
                                    (left, (100, 40, 0), "no-sample-reached-it"),
                                    (right, (200, 0, 0), "no-sample-reached-it")):
        assert kin.reach_verdict(record, target, .001, 0, 0)["verdict"] == verdict


def test_the_load_hangs_on_the_named_end():
    """1 kg at 100 mm is 0.980665 N.m on that arm's own joint, and nothing on the other's."""
    for link, other in (("left", "right"), ("right", "left")):
        for mass_g, payload_g in ((1000, 0), (0, 1000)):
            tool = dict(PROBE, attached_to=link, mass_g=mass_g,
                        center_of_mass_mm=PROBE["offset"]["xyz_mm"])
            rows = kin.hold_verdict(two_arms(tool), {}, payload_g)["joints"]
            assert {row["joint_id"]: row["static_load_nm"] for row in rows} == {
                f"j-{link}": 0.9807, f"j-{other}": 0}


def test_an_end_without_a_tool_is_named_with_an_empty_offset():
    for link, place in (("left", [100, 0, 0]), ("right", [0, 40, 0])):
        record = two_arms({"attached_to": link, "offset": {}})
        assert kin.fk_verdict(record, {})["tool_mm"] == place


def test_the_tool_of_a_gripper_sits_on_the_palm():
    """Two fingers are two ends, and the tool belongs to neither. How far they are open
    does not move it."""
    verdict = kin.fk_verdict(gripper(PROBE), {})
    assert verdict["missing"] == "tool.attached_to"
    assert "2 ends (index, thumb)" in verdict["detail"]
    for opened in (0, 20):
        verdict = kin.fk_verdict(gripper(dict(PROBE, attached_to="palm")), {"j-thumb": opened})
        assert verdict["tool_mm"] == [200, 0, 0]


def test_one_end_needs_no_name():
    record = planar_arm()
    assert kin.fk_verdict(record, {})["tool_mm"] == [200, 0, 0]
    record["tool"].pop("attached_to")
    assert kin.fk_verdict(record, {})["tool_mm"] == [200, 0, 0]
    record["tool"] = None
    assert kin.fk_verdict(record, {})["tool_mm"] == [100, 0, 0]
    # A link that no joint leads to is no second end. Its joint is what is missing, and a
    # name for the link with the tool would not supply that.
    record["links"].append({"link_id": "loose", "part_id": "mechanical/x", "source": SRC})
    assert kin.fk_verdict(record, {})["missing"].endswith("from 'base' to link 'loose'")


def test_the_validator_warns_before_anyone_asks():
    """A warning, as for missing limits: the record is honest and cannot be answered from yet."""
    for tool in (PROBE, None):
        report = run("robot", two_arms(tool))
        assert warns(report, "2 ends (left, right) and no tool.attached_to")
        assert report.failures == []
    for record in (two_arms(dict(PROBE, attached_to="left")),
                   gripper(dict(PROBE, attached_to="palm")),
                   planar_arm(), planar_arm(tool=False)):
        report = run("robot", record)
        assert not warns(report, "attached_to")
        assert report.failures == []
