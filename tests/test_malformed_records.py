"""A malformed record ends its own check and nobody else's.

A value of the wrong type once ended the whole run in a traceback, which names no file and says
nothing about the records after it. Each record is now held against its schema first (ADR-0034),
and one that does not have the shape of its kind is looked at no further.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import validate  # noqa: E402

DIRECTORY = {"robot": "robots", "actuator": "actuators", "assembly": "assemblies",
             "harness": "harnesses"}
ODD = (None, 5, "x", [5], 10**400)


def failures(kind: str, files: list) -> list[str]:
    """What the check of a `data/` with these files says. One more file comes after them, with an
    empty record: a failure of its own shows that the check got that far."""
    report = validate.Report()
    with tempfile.TemporaryDirectory() as data:
        folder = Path(data) / DIRECTORY[kind]
        folder.mkdir()
        for i, content in enumerate([*files, {}]):
            text = content if isinstance(content, bytes) else json.dumps(content).encode()
            (folder / f"{i:05}.json").write_bytes(text)
        counts = validate.check_data(Path(data), report)
    assert counts[kind] == len(files) + 1
    last = f"{DIRECTORY[kind]}/{len(files):05}.json: "
    others = [said for said in report.failures if not said.startswith(last)]
    assert len(others) < len(report.failures), f"the last {kind} was not checked"
    return others


def beyond(kind: str, record: dict, files: list) -> list[set[str]]:
    """For each file, what the check says of it and does not say of `record`."""
    said = [set() for _ in (record, *files)]
    for line in failures(kind, [record, *files]):
        name, dot_json, words = line.partition(".json")
        if dot_json:
            said[int(name.rpartition("/")[2])].add(words)
    return [lines - said[0] for lines in said[1:]]


def whole_record(kind: str) -> dict:
    """A record with every field that the schema of its kind has."""
    schema = json.loads((ROOT / "schema" / f"{kind}.schema.json").read_text(encoding="utf-8"))
    simple = {"string": "x", "number": 1, "integer": 1, "boolean": True, "object": {}, "array": []}

    def value(node: dict):
        if "$ref" in node:
            node = schema["$defs"][node["$ref"].split("/")[-1]]
        if "const" in node or "enum" in node:
            return node["const"] if "const" in node else node["enum"][0]
        if "properties" in node:
            return {name: value(child) for name, child in node["properties"].items()}
        if "items" in node:
            return [value(node["items"])]
        kinds = node.get("type", "string")
        return simple[kinds if isinstance(kinds, str) else kinds[0]]

    return value(schema)


def replaced(node, odd):
    """Copies of a record, each with one value in it replaced by `odd`; first the whole record."""
    yield odd
    steps = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(
        node, list) else ()
    for step, child in steps:
        for changed in replaced(child, odd):
            copy = node.copy()
            copy[step] = changed
            yield copy


def test_no_value_anywhere_ends_the_whole_check():
    """Every value of a record of every kind, replaced by one of another type. The places come
    from the schemas, so a new field is in here without anybody thinking of it. No field takes
    more than two of these values, and every other one has to be said of the file it is in."""
    for kind in DIRECTORY:
        record = whole_record(kind)
        said = [beyond(kind, record, list(replaced(record, odd))) for odd in ODD]
        assert len(said[0]) > 20, kind
        for place, lines in enumerate(zip(*said, strict=True)):
            assert sum(map(bool, lines)) >= len(ODD) - 2, (kind, place, lines)


def test_the_failure_names_the_file_and_what_is_wrong_there():
    for kind, folder in DIRECTORY.items():
        assert failures(kind, [[]]) == [
            f"{folder}/00000.json: the record is []; it has to be an object"]
    for kind, field in (("robot", "joints"), ("assembly", "steps"), ("harness", "routing")):
        assert f"{DIRECTORY[kind]}/00000.json: {field} is 5; it has to be an array" in failures(
            kind, [{**whole_record(kind), field: 5}])


def test_a_file_that_is_no_text_or_no_json_is_reported_too():
    for kind, folder in DIRECTORY.items():
        first = f"{folder}/00000.json: "
        assert failures(kind, [b'{"source": "\xff"}'])[0].startswith(f"{first}not UTF-8 text")
        assert failures(kind, [b"{"])[0].startswith(f"{first}invalid JSON")
        assert "nested too deeply to be read" in failures(kind, [b"[" * 200_000])[0]
