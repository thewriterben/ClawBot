"""A malformed record ends its own check and nobody else's.

`validate.py` looks for wrong numbers, not for wrong types: those are the schema's subject, and
stdlib Python has no schema validator. So a value of the wrong type can stop a check anywhere. For
a robot record that was reported. An actuator, an assembly or a harness ended the whole run in a
traceback, which names no file and says nothing about the records after it.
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
    others = [said for said in report.failures if not said.startswith(f"{len(files):05}.json: ")]
    assert len(others) < len(report.failures), f"the last {kind} was not checked"
    return others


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
    from the schemas, so a new field is in here without anybody thinking of it."""
    for kind in DIRECTORY:
        record = whole_record(kind)
        files = [changed for odd in ODD for changed in replaced(record, odd)]
        assert len(files) > 100, kind
        stopped = [said for said in failures(kind, files) if "of this record stopped" in said]
        assert stopped, f"no value of a {kind} stopped its check, so this shows nothing"
        assert all(f"schema/{kind}.schema.json has the types" in said for said in stopped)


def test_the_failure_names_the_file_and_the_schema():
    for kind, content in (("actuator", []), ("assembly", []), ("harness", []),
                          ("assembly", {"steps": 5}), ("harness", {"routing": 5})):
        said = [line for line in failures(kind, [content]) if "stopped" in line]
        assert len(said) == 1 and said[0].startswith("00000.json: the check of this record stopped")
        assert f"schema/{kind}.schema.json" in said[0]


def test_a_file_that_is_no_text_or_no_json_is_reported_too():
    for kind in DIRECTORY:
        assert failures(kind, [b'{"source": "\xff"}'])[0].startswith("00000.json: not UTF-8 text")
        assert failures(kind, [b"{"])[0].startswith("00000.json: invalid JSON")
        assert "stopped" in failures(kind, [b"[" * 200_000])[0]
