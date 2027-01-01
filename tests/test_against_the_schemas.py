"""validate.py holds every record against its schema, with an evaluator of its own (ADR-0034).

`scripts/` has the standard library only, and that has no schema validator. So a field name that no
schema knows, a field that was not there and a NaN all passed. The tests here ask whether the
evaluator says what the schemas say. `jsonschema` is the second opinion, where it is installed.
"""

from __future__ import annotations

import collections
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import validate  # noqa: E402
from test_malformed_records import DIRECTORY, beyond, replaced, whole_record  # noqa: E402
from test_validate import SRC, refuses, robot, run, warns  # noqa: E402

ENDS_HERE = "the check of this record ends here, at its shape"


def rules(rule: dict):
    """A rule of a schema and every rule inside it."""
    yield rule
    inside = [*rule.get("properties", {}).values(), *rule.get("$defs", {}).values()]
    inside += [rule[name] for name in ("items", "additionalProperties")
               if isinstance(rule.get(name), dict)]
    for one in inside:
        yield from rules(one)


def objects(node, within=lambda changed: changed):
    """Every object in a record, each with a function that gives the record with another one in
    its place."""
    if isinstance(node, dict):
        yield node, within
    steps = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(
        node, list) else ()
    for step, child in steps:
        def put(changed, node=node, step=step, within=within):
            copy = node.copy()
            copy[step] = changed
            return within(copy)
        yield from objects(child, put)


def altered(record: dict):
    """Copies of a record that differ in one place: another value, a field left out, a field too
    many."""
    for odd in (None, 5, -1, 0, 1.5, 1e9, True, False, "", "x", "X Y", [], ["x"], {}, {"x": 1},
                {"x": "1"}):
        yield from replaced(record, odd)
    for node, within in objects(record):
        yield within({**node, "zzz": 1})
        for name in node:
            yield within({key: value for key, value in node.items() if key != name})


def test_every_keyword_in_the_schemas_is_evaluated():
    """Passed over, a keyword would let through what the schema refuses. So the first schema that
    uses another one turns this red, and a check that meets one ends in an error."""
    for kind in DIRECTORY:
        used = {keyword for rule in rules(validate.schema_of(kind)) for keyword in rule}
        assert "additionalProperties" in used
        assert used <= validate.JUDGED.keys() | validate.STRUCTURE, kind
    with pytest.raises(NotImplementedError, match="multipleOf"):
        list(validate.departures(4, {"multipleOf": 3}, {}))


def test_it_finds_what_jsonschema_finds():
    """The same keywords broken, and each as often, in every record that differs in one place from
    one that has every field."""
    jsonschema = pytest.importorskip("jsonschema")
    for kind in DIRECTORY:
        schema = validate.schema_of(kind)
        judge = jsonschema.Draft202012Validator(schema)
        records = list(altered(whole_record(kind)))
        assert len(records) > 500, kind
        for record in records:
            ours = collections.Counter(
                one.keyword for one in validate.departures(record, schema, schema))
            theirs = collections.Counter(one.validator for one in judge.iter_errors(record))
            assert ours == theirs, (kind, record)


def test_a_field_that_no_schema_knows_is_named_wherever_it_stands():
    """No script reads it, so what it says is lost. `pose_rad` is the one object that takes any
    name: the names in it are those of the robot's joints."""
    for kind in DIRECTORY:
        record = whole_record(kind)
        said = beyond(kind, record, [within({**node, "zzz": 1})
                                     for node, within in objects(record)])
        named = [sum("unknown field" in line and "zzz" in line for line in lines)
                 for lines in said]
        assert named.count(1) == len(named) - (kind == "robot"), (kind, said)


def test_a_tool_offset_that_is_not_in_offset_is_no_offset():
    """The numbers stood beside `offset`, the check passed, and `fk` put the end of the tool at
    the link's own frame."""
    tool = {"tool_id": "probe", "xyz_mm": {"x": 120, "y": 0, "z": 0}, "source": SRC}
    assert run("robot", robot(tool=tool)).failures == [
        "records/fixture.json: missing required field 'tool.offset'. Where a tool ends is unknown "
        "until somebody says it; {} says that it ends at the link's own frame (ADR-0003)",
        "records/fixture.json: unknown field 'tool.xyz_mm'; the schema has tool_id, attached_to, "
        "offset, mass_g, center_of_mass_mm, source there"]


def test_a_number_that_json_does_not_have_is_refused_wherever_it_stands():
    """Python reads NaN, Infinity and a whole number of any length from a file. NaN in an origin
    passed, and `fk` then answered with NaN."""
    for kind in DIRECTORY:
        record = whole_record(kind)
        for odd in (math.nan, math.inf, 10**400):
            assert all(beyond(kind, record, list(replaced(record, odd)))), (kind, odd)
    doc = robot()
    doc["joints"][0]["origin"] = {"xyz_mm": {"x": math.nan, "y": 0, "z": 0}}
    assert run("robot", doc).failures == [
        "records/fixture.json joint 'j1': origin.xyz_mm.x is NaN; it has to be a finite number"]


def test_a_number_too_large_to_work_with_is_refused_wherever_one_can_stand():
    """An answer multiplies up to four of them, and no float holds the product of four that are
    larger. Every question then ended in an error of the program (ADR-0040)."""
    for kind in DIRECTORY:
        record = whole_record(kind)
        for odd in (10**300, 1e76, -1e76):
            assert all(beyond(kind, record, list(replaced(record, odd)))), (kind, odd)
        for most in (1e75, -1e75):
            said = set().union(*beyond(kind, record, list(replaced(record, most))))
            assert said and not [line for line in said if "ADR-0040" in line], (kind, most)
    doc = robot()
    doc["joints"][0]["origin"] = {"xyz_mm": {"x": 1e76, "y": 0, "z": 0}}
    assert run("robot", doc).failures == [
        "records/fixture.json joint 'j1': origin.xyz_mm.x is 1e+76; it has to be a number between "
        "-1e+75 and 1e+75: nothing can be worked out with a larger one (ADR-0040)"]
    # Said once, also where the schema gives the type of the number by a reference.
    motor = whole_record("actuator")
    motor["gearbox"]["spread_pct"] = 1e76
    assert sum("gearbox.spread_pct is" in line for line in run("actuator", motor).failures) == 1


def test_false_is_no_zero():
    """For Python the two are equal."""
    assert refuses(run("robot", robot(schema_version=False)),
                   "schema_version is false; it has to be 0")


def test_a_value_is_shown_whatever_its_size():
    """A long one is cut. One that is nested too deeply for Python to write it out is said to be
    just that."""
    assert validate.shown("x" * 100) == '"' + "x" * 56 + "..."
    deep = []
    for _ in range(100_000):
        deep = [deep]
    assert validate.shown(deep) == "nested too deeply to be shown"


def test_a_name_ends_where_its_form_says_that_it_ends():
    """Python's `$` also stands before a last line break, so "fixture\\n" had the form of a slug.
    `jsonschema` uses the same `$` and says nothing here."""
    assert run("robot", robot(robot_id="fixture\n")).failures == [
        'records/fixture.json: robot_id is "fixture\\n"; it has to be of the form '
        '^[a-z0-9][a-z0-9-]*$, a lowercase slug']


def test_a_record_without_the_shape_is_looked_at_no_further_and_says_so():
    """What its values mean cannot be asked then. Unsaid, it would look like nothing else is
    wrong. A value of the right type that is out of its range ends nothing."""
    shapeless = run("robot", robot(joints={}, base_link="gone"))
    assert shapeless.failures == ["records/fixture.json: joints is {}; it has to be an array"]
    assert warns(shapeless, ENDS_HERE)
    out_of_range = run("robot", robot(robot_id="Not A Slug", base_link="gone"))
    assert refuses(out_of_range, 'robot_id is "Not A Slug"')
    assert refuses(out_of_range, "base_link 'gone' is not a declared link")
    assert not warns(out_of_range, ENDS_HERE)
