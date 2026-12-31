"""What is joined to what, and which way a joint moves. Links and joints are one tree from the base
on (ADR-0008): where they are not, `validate` says so, the URDF export writes no file and the URDF
import adds a note. A joint that turns or slides and has no axis gets no answer (ADR-0007); before,
it ended `fk`, `reach` and `hold` with a ZeroDivisionError."""
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import kinematics as kin  # noqa: E402
import test_validate as checks  # noqa: E402
import urdf  # noqa: E402
from test_kinematics import SRC, close, planar_arm, tool_at  # noqa: E402
from test_units_of_a_joint import SLIDES, TURNS, one_joint  # noqa: E402
from test_urdf import imported  # noqa: E402


def joined(*joints, links):
    """A robot from letters: "ab" is a joint from link a to link b, the base is a, and the joints
    are called j1, j2 and so on."""
    robot = one_joint("revolute", **TURNS)
    link, joint = robot["links"][0], robot["joints"][0]
    robot.update(base_link="a", tool=None, links=[{**link, "link_id": name} for name in links],
                 joints=[{**joint, "joint_id": f"j{n}", "parent": parent, "child": child}
                         for n, (parent, child) in enumerate(joints, 1)])
    return robot


def as_urdf(*joints, links):
    """The same as a URDF file, with joints that do not move."""
    return "".join(["<robot name='r'>", *(f"<link name='{name}'/>" for name in links),
                    *(f"<joint name='j{n}' type='fixed'><parent link='{parent}'/>"
                      f"<child link='{child}'/></joint>"
                      for n, (parent, child) in enumerate(joints, 1)), "</robot>"])


@pytest.mark.parametrize("joints, links, fault", [
    (["ab", "ba"], "ab", "base_link 'a' is the child of joint 'j2'"),
    (["ab", "cd", "dc"], "abcd", "links 'c', 'd' are not reachable from base_link 'a'"),
    (["ab"], "abc", "link 'c' is not reachable from base_link 'a'"),
    (["ab", "ac", "bc"], "abc", "joint 'j3': link 'c' is already the child of joint 'j2'"),
    (["ab", "bx"], "ab", "joint 'j2': child 'x' is not a declared link"),
    (["ab", "bb"], "ab", "joint 'j2': parent and child are the same link"),
    (["ab"], "abb", "duplicate link_id 'b'"),
], ids=["ring", "ring beside the base", "loose part", "two parents", "no such link", "itself",
        "two of one name"])
def test_a_robot_that_is_no_tree_is_named_everywhere(joints, links, fault):
    robot = joined(*joints, links=links)
    assert checks.refuses(checks.run("robot", robot), fault)
    xml, refusals = urdf.export_urdf(robot)
    assert xml is None and any(fault in said for said in refusals), refusals
    notes = imported(as_urdf(*joints, links=links))[1]
    assert any(fault in said for said in notes), notes


def test_a_tree_is_named_nowhere():
    joints, links = ["ab", "bc", "ad"], "abcd"
    robot = joined(*joints, links=links)
    assert checks.run("robot", robot).failures == []
    assert urdf.export_urdf(robot)[1] == []
    assert imported(as_urdf(*joints, links=links))[1] == []


@pytest.mark.parametrize("axis", [None, {}, {"x": 0, "y": 0, "z": 0}, {"x": math.nan, "z": 1}],
                         ids=["none", "empty", "length zero", "no number"])
@pytest.mark.parametrize("jtype, limits", [("revolute", TURNS), ("continuous", None),
                                           ("prismatic", SLIDES)])
def test_a_joint_that_moves_nobody_said_which_way_gets_no_answer(jtype, limits, axis):
    robot = planar_arm()
    robot["joints"][1].update(type=jtype, axis=axis, limits=limits and {**limits, "source": SRC})
    pose = {"j1": 0, "j2": 0}
    for verdict in (kin.fk_verdict(robot, pose), kin.hold_verdict(robot, pose, 0),
                    kin.reach_verdict(robot, (150, 0, 0), 20, 100, 1)):
        assert (verdict["verdict"], verdict["missing"]) == ("incomplete", "joint 'j2'")
        assert "axis" in verdict["detail"]
    assert "axis" in "".join(checks.run("robot", robot).failures)
    xml, refusals = urdf.export_urdf(robot)
    assert xml is None and any("joint 'j2'" in said and "axis" in said for said in refusals)


def test_a_type_nobody_knows_is_not_taken_for_a_hinge():
    robot = planar_arm()
    robot["joints"][1]["type"] = "hinge"
    answer = kin.fk_verdict(robot, {"j1": 0, "j2": 0})
    assert (answer["verdict"], answer["missing"]) == ("incomplete", "joint 'j2'")
    assert 'type is "hinge"; it has to be "revolute"' in answer["detail"]
    with pytest.raises(kin.Incomplete, match="unknown type 'hinge'"):
        kin.forward_kinematics(robot, {})                 # whoever asks it directly


def test_a_fixed_joint_needs_no_axis():
    robot = planar_arm()
    robot["joints"][1].update(type="fixed", limits=None)
    del robot["joints"][1]["axis"]
    close(tool_at(robot, {"j1": math.pi / 2}), (0, 200, 0), 1e-9)
    refusals = urdf.export_urdf(robot)[1]
    assert len(refusals) == 2 and all("joint 'j1': no limits." in said for said in refusals)
