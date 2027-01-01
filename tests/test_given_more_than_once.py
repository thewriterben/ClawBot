"""A field that a file gives more than once (ADR-0038).

A JSON reader has room for one value of such a field. Python's keeps the last one and says nothing
of the others, so a record with two upper limits had one, and every answer used it.
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import validate  # noqa: E402
from test_command_line import ASKED, arm, given_twice, started  # noqa: E402

# A text, the entry and the field in it that are named, and the two values.
PLACES = {
    "at the top": ('{"a": 1, "a": 2}', "", "a", "1", "2"),
    "three times": ('{"a": 1, "a": 2, "a": 3}', "", "a", "1", "3"),
    "the same value": ('{"a": 1, "a": 1}', "", "a", "1", "1"),
    "in an object": ('{"a": {"b": {"c": 1, "c": "x"}}}', "", "a.b.c", "1", '"x"'),
    "in a list": ('{"a": [{"b": 0}, {"b": 1, "b": null}]}', "", "a[1].b", "1", "null"),
    "in a joint": (
        '{"joints": [{"joint_id": "j", "limits": {"upper_rad": 1, "upper_rad": 2}}]}',
        "joint 'j'", "limits.upper_rad", "1", "2"),
    "in a joint without a name": (
        '{"joints": [{}, {"type": "fixed", "type": "revolute"}]}',
        "", "joints[1].type", '"fixed"', '"revolute"'),
    "the name of a joint": (
        '{"joints": [{"joint_id": "i", "joint_id": "j"}]}', "joint 'j'", "joint_id", '"i"', '"j"'),
    "in a value that does not count": (
        '{"a": {"b": 1, "b": 2}, "a": {"b": 3}}', "", "a", '{"b": 2}', '{"b": 3}'),
}


@pytest.mark.parametrize("text, entry, at, first, last", PLACES.values(), ids=PLACES)
def test_the_place_and_both_values_are_named(text, entry, at, first, last):
    value, [found] = validate.parsed(text)
    assert value == json.loads(text)
    assert (found.entry, found.path) == (entry, at)
    assert found.words == (
        f"{at} is given more than once, first as {first} and last as {last}; it has to be given "
        f"once, because only the last one would count (ADR-0038)")


def test_each_of_them_is_named_and_nothing_else():
    text = ('{"a": 1, "b": [{"a": 1}, {"a": 1}], "c": {"a": 1, "b": 2, "b": 3}, "d": 1, "d": 2, '
            '"e": 1, "e": 2}')
    assert [one.path for one in validate.parsed(text)[1]] == ["d", "e", "c.b"]
    for text in "5", "[]", "{}", '{"a": {"a": [{"a": 1}, {"a": 1}]}}':
        assert validate.parsed(text) == (json.loads(text), [])


def test_no_command_answers_over_a_robot_with_two_upper_limits():
    """0.5 rad comes first, and every command went on with 1.57."""
    text = given_twice(arm(), "upper_rad", .5)
    words = ("t.json: joint 'j1': limits.upper_rad is given more than once, first as 0.5 and last "
             "as 1.5707963267948966; it has to be given once")
    for script, *args in (*ASKED, ("manifest.py", "t"), ("manifest.py", "t", "--as-project"),
                          ("urdf.py", "export", "t"), ("emit_rust.py",)):
        answer = started({"robots/t.json": text}, script, *args)
        assert (answer.returncode, answer.stdout) == (1, ""), (script, args, answer)
        assert words in answer.stderr and "Traceback" not in answer.stderr, (script, args, answer)


def test_our_own_files_give_every_field_once():
    """The schemas too: a rule in one that is given twice would be a rule that is not checked."""
    files = [path for folder in ("schema", "data", "example", "tests")
             for path in (ROOT / folder).rglob("*.json")]
    assert {"robot.schema.json", "mg90s-clone-unbranded.json", "robot.template.json"} <= {
        path.name for path in files}
    for path in files:
        assert validate.parsed(path.read_text(encoding="utf-8"))[1] == [], path
