#!/usr/bin/env python3
"""Guards on the MCP surface, which is where the caveats are most likely to be lost.

Two invariants from ADR-0016 are easy to break by accident and hard to notice:

* **no tool may take a filesystem path** — `import_urdf` over MCP is an arbitrary
  file read wearing a domain-specific name;
* **every tool returns its whole verdict** — a bare boolean or a bare distance
  strips the assumptions ADR-0003/0004/0013/0015 require to travel inside the
  value, and a tool result gets summarised by a model before a human sees it.

A third depends on the SDK as much as on this repo:

* **a refusal reaches the caller with its reason** — from SDK 2.1 on, an ordinary
  exception counts as a crash and its text stays on the server. So the refusals
  below are read where the caller reads them, at the far end of a real call.

Skips rather than passes when the MCP SDK is absent.

    python tests/test_mcp.py
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import math
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))


class Skip(Exception):
    pass


def _skip(reason: str):
    """Skip in a way BOTH runners understand.

    `raise Skip(...)` is caught by the __main__ runner below and reads as a
    FAILURE under pytest, which turns "this peer is not checked out" into a red
    build. pytest's own skip raises a BaseException subclass, so the runner
    below has to catch it by name rather than by type.
    """
    import sys
    if "pytest" in sys.modules:
        import pytest
        pytest.skip(reason)
    raise Skip(reason)


def load():
    try:
        from clawbot_mcp import server
    except SystemExit as exc:                       # the SDK's absence message
        _skip(str(exc))
    except ImportError as exc:
        _skip(f"MCP SDK not importable: {exc}")
    return server


TOOLS = ["list_robots", "list_actuators", "describe_robot", "forward_kinematics",
         "reach", "hold", "can_it", "bill_of_parts", "export_urdf", "validate"]

PATHLIKE = ("path", "file", "filename", "dir", "directory", "url", "src")


def test_every_advertised_tool_exists():
    server = load()
    missing = [t for t in TOOLS if not hasattr(server, t)]
    assert not missing, f"missing tools: {missing}"


def test_no_tool_accepts_a_filesystem_path():
    """ADR-0016's security guard. A path parameter here is a file-read gadget."""
    server = load()
    offenders = []
    for name in TOOLS:
        for param in inspect.signature(getattr(server, name)).parameters:
            if any(token in param.lower() for token in PATHLIKE):
                offenders.append(f"{name}({param})")
    assert not offenders, f"path-like parameters on the MCP surface: {offenders}"


def test_there_is_no_urdf_import_tool():
    server = load()
    assert not hasattr(server, "import_urdf")
    assert not hasattr(server, "urdf_import")


def test_there_is_no_repair_or_write_tool():
    """The propose side is empty and must stay empty (ADR-0016)."""
    server = load()
    for forbidden in ("repair", "fix", "write_robot", "add_robot", "set_limit",
                      "approve", "propose", "actuate", "move", "command"):
        assert not hasattr(server, forbidden), f"{forbidden} must not exist"


def test_sample_counts_are_clamped_and_the_clamp_is_reported():
    server = load()
    unchanged, note = server._clamp_samples(100)
    assert unchanged == 100 and note is None
    clamped, note = server._clamp_samples(10_000_000)
    assert clamped == server.MAX_SAMPLES
    assert "clamped" in note and "10000000" in note


def test_list_actuators_surfaces_whether_capacity_is_derivable_at_all():
    """The single most consequential fact about an actuator record, and the one a
    summariser would drop first."""
    server = load()
    for row in server.list_actuators():
        assert "capacity_derivable" in row
        assert row["capacity_derivable"] == bool(row["continuous_torque_volts"])


def test_list_robots_surfaces_joints_that_block_every_derivation():
    server = load()
    for row in server.list_robots():
        assert "joints_without_limits" in row
        assert row["derivable"] == (not row["joints_without_limits"])


def test_reach_passes_the_caveats_through_untouched():
    server = load()
    import kinematics as kin
    robot = {
        "schema_version": 0, "robot_id": "t", "kind": "arm", "base_link": "base", "tool": None,
        "links": [{"link_id": "base", "part_id": "m/x", "source": {"citation": "t"}},
                  {"link_id": "l", "part_id": "m/x", "source": {"citation": "t"}}],
        "joints": [{"joint_id": "j", "type": "revolute", "parent": "base", "child": "l",
                    "origin": {}, "axis": {"x": 0, "y": 0, "z": 1},
                    "limits": {"lower_rad": -1, "upper_rad": 1,
                               "source": {"citation": "t"}},
                    "source": {"citation": "t"}}],
        "source": {"citation": "t"},
    }
    original = server._robot
    server._robot = lambda rid: robot
    try:
        verdict = server.reach("t", "0,0,0", 5.0, 100, 0)
    finally:
        server._robot = original
    assert "caveats" in verdict
    assert any("NOT a collision result" in c for c in verdict["caveats"])
    assert verdict["seed"] == 0
    assert verdict["relative_to"] == "base"


def test_validate_reports_but_does_not_repair():
    server = load()
    result = server.validate()
    for key in ("valid", "failures", "warnings", "todo_source_placeholders"):
        assert key in result
    assert "do not block" in result["note"]


def test_every_tool_has_a_docstring_that_states_its_refusal():
    """The docstring IS the contract for an MCP client. A tool whose docstring
    does not say what it will not claim invites a caller to over-read it."""
    server = load()
    for name in ("reach", "hold", "can_it", "export_urdf", "validate"):
        doc = inspect.getdoc(getattr(server, name)) or ""
        assert "ADR-" in doc, f"{name} docstring cites no decision"
        assert len(doc) > 200, f"{name} docstring is too thin to carry its caveats"


# What each tool refuses, and the words its caller has to be able to read.
BAD_POSES = (
    ("not json", "pose_json cannot be read as JSON"),
    ("9" * 5000, "pose_json cannot be read as JSON"),    # more digits than Python reads
    ("[1, 2]", "got [1, 2]"),
    ('{"j": "left"}', "got \"left\" for 'j'"),
    ('{"j": null}', "got null for 'j'"),
    ('{"j": NaN}', "got NaN for 'j'"),
    ('{"j": 1e999}', "got Infinity for 'j'"),
    ('{"j": 1' + "0" * 400 + "}", "to a finite number"),       # too large for a float
    ('{"j9": 1.0}', "names joint 'j9', which robot 't' does not have"),
    ('{"j": 3}', "puts joint 'j' at 3 rad, and the limit of joint 'j' stops it at 1 rad"),
)
BAD_TARGETS = ("left", "100,left,0", "100", "100,100", "100,100,0,999", "inf,0,0", "0,0,nan")
# Every amount a tool can be asked for, with what else that tool has to be given.
AMOUNTS = (
    ("reach", {}, "tolerance_mm"), ("reach", {}, "samples"), ("hold", {}, "payload_g"),
    *(("can_it", {"target_mm": "0,0,0"}, name)
      for name in ("payload_g", "tolerance_mm", "samples")),
)
REFUSED = (
    [(tool, {"robot_id": "nope"}, "no robot 'nope'")
     for tool in ("describe_robot", "forward_kinematics", "reach", "hold",
                  "bill_of_parts", "export_urdf")]
    + [("can_it", {"robot_id": "nope", "target_mm": "0,0,0"}, "no robot 'nope'")]
    + [(tool, {"robot_id": "t", "pose_json": pose}, reason)
       for tool in ("forward_kinematics", "hold") for pose, reason in BAD_POSES]
    + [(tool, {"robot_id": "t", "target_mm": target}, "target_mm is not three finite numbers")
       for tool, targets in (("reach", BAD_TARGETS), ("can_it", BAD_TARGETS + ("",)))
       for target in targets]
    + [("bill_of_parts", {"robot_id": "t", "assembly_id": "nope"}, "no assembly 'nope'"),
       ("bill_of_parts", {"robot_id": "t", "harness_id": "nope"}, "no harness 'nope'")]
    + [("bill_of_parts", {"robot_id": "t", f"{kind}_id": "theirs"},
        f"{kind} 'theirs' is for robot 'u', not for 't'") for kind in ("assembly", "harness")]
    + [(tool, {"robot_id": "t", **more, name: -5},
        f"{name} must be a finite number, zero or more, got -5") for tool, more, name in AMOUNTS]
)


def _one_joint(lower: float) -> str:
    """Enough of a record for these: a pose or a target is refused before anything is
    computed. What an answer reads has to be whole all the same (ADR-0034)."""
    cited = {"source": {"citation": "test fixture"}}
    return json.dumps({"robot_id": "t", "base_link": "base", "tool": None, **cited,
                       "links": [{"link_id": "base"}, {"link_id": "l"}], "joints": [
        {"joint_id": "j", "type": "revolute", "parent": "base", "child": "l", "origin": {},
         "axis": {"x": 0, "y": 0, "z": 1}, **cited,
         "limits": {"lower_rad": lower, "upper_rad": 1, **cited}}]})


BARE = _one_joint(-1)
THEIRS = {"assemblies": '{"assembly_id": "theirs", "robot_id": "u"}',
          "harnesses": '{"harness_id": "theirs", "robot_id": "u"}'}


@contextlib.contextmanager
def _only_robot(server, record: str, **others: str):
    """`server` with this text as its one robot record. `others` are the records it
    finds besides, one for each folder of `data/` that is named."""
    with tempfile.TemporaryDirectory() as folder:
        for directory, text in {"robots": record, **others}.items():
            path = Path(folder) / "data" / directory / "t.json"
            path.parent.mkdir(parents=True)
            path.write_text(text, encoding="utf-8")
        # The server reads robots itself and leaves assemblies and harnesses to `manifest`.
        original = server.ROOT, server.manifest_lib.ROOT
        server.ROOT = server.manifest_lib.ROOT = Path(folder)
        try:
            yield
        finally:
            server.ROOT, server.manifest_lib.ROOT = original


def _ask(server, method: str, *args):
    """What a client gets through the real SDK, both ends in this process."""
    from mcp import Client

    async def ask():
        async with Client(server.server) as client:
            return await getattr(client, method)(*args)
    return asyncio.run(ask())


def test_every_refusal_is_raised_as_a_tool_error():
    """The next test cannot tell on SDK 2.0, which passes on any exception's text."""
    server = load()
    with _only_robot(server, BARE, **THEIRS):
        for tool, arguments, _ in REFUSED:
            try:
                getattr(server, tool)(**arguments)
            except server.ToolError:
                continue
            raise AssertionError(f"{tool}({str(arguments)[:60]}) was not refused")


def test_every_refusal_reaches_the_caller_with_its_reason():
    server = load()
    unread = []
    with _only_robot(server, BARE, **THEIRS):
        for tool, arguments, reason in REFUSED:
            answer = _ask(server, "call_tool", tool, arguments)
            text = answer.content[0].text
            if not answer.is_error or reason not in text:
                unread.append(f"{tool}({str(arguments)[:60]}): {text[:90]}")
    assert not unread, f"the caller cannot read why: {unread}"


def test_every_tool_that_takes_an_input_is_made_to_refuse():
    server = load()
    takes_input = {tool.name for tool in _ask(server, "list_tools").tools
                   if inspect.signature(getattr(server, tool.name)).parameters}
    assert {tool for tool, _, _ in REFUSED} == takes_input


def test_an_export_names_each_part_whose_weight_it_leaves_out():
    """An assistant that passes the file on can say what is missing in it (ADR-0033)."""
    server = load()
    robot = json.loads(BARE)
    robot["joints"][0]["limits"].update(effort_nm=1, velocity_rad_s=1)
    cited = {"source": robot["source"]}
    robot["links"] = [{"link_id": "base"}, {"link_id": "l", "mass_g": 250, **cited}]
    for tool, named in ((None, ["link 'l'"]),
                        ({"offset": {}, "mass_g": 0, **cited}, ["link 'l'", "the tool"])):
        with _only_robot(server, json.dumps({**robot, "tool": tool})):
            answer = server.export_urdf("t")
        assert answer["verdict"] == "exported" and answer["weights_left_out"] == named
        assert answer["limits_left_out"] == []


def test_an_export_has_the_tool_as_a_link_of_its_own():
    """Whoever gets the file sees where the tool ends, not only where the arm does (ADR-0035)."""
    server = load()
    robot = json.loads(BARE)
    robot["joints"][0]["limits"].update(effort_nm=1, velocity_rad_s=1)
    robot["tool"] = {"tool_id": "probe", "offset": {"xyz_mm": {"x": 100, "y": 0, "z": 0}},
                     "source": robot["source"]}
    with _only_robot(server, json.dumps(robot)):
        answer = server.export_urdf("t")
    assert answer["verdict"] == "exported" and '<child link="probe"/>' in answer["urdf"]
    assert '<origin xyz="0.1 0 0" rpy="0 0 0"/>' in answer["urdf"]


def test_an_export_names_the_torque_or_the_speed_that_it_leaves_out():
    """A joint that turns without stops, and the record has only one of the two (ADR-0035)."""
    server = load()
    robot = json.loads(BARE)
    robot["joints"][0].update(type="continuous",
                              limits={"effort_nm": 1, "source": robot["source"]})
    with _only_robot(server, json.dumps(robot)):
        answer = server.export_urdf("t")
    assert answer["verdict"] == "exported" and "<limit" not in answer["urdf"]
    assert answer["limits_left_out"] == ["effort_nm of joint 'j'"]


def test_an_export_refuses_a_record_that_is_not_what_its_schema_says():
    """That is an answer, not an error: it says which field (ADR-0034)."""
    server = load()
    with _only_robot(server, json.dumps({**json.loads(BARE), "payload_kg": 5})):
        answer = server.export_urdf("t")
    assert answer["verdict"] == "refused" and "ADR-0007" in answer["detail"]
    assert any("unknown field 'payload_kg'" in said for said in answer["refusals"])


def test_an_amount_that_is_not_finite_is_refused():
    """JSON has no such number, so none can stand in the list above. But the SDK reads the
    word "inf" as one, and an infinite tolerance made every point `reachable`."""
    server = load()
    with _only_robot(server, BARE):
        for tool, more, name in AMOUNTS:
            if name == "samples":       # a whole number, which is always finite
                continue
            for amount in (math.inf, -math.inf, math.nan):
                try:
                    getattr(server, tool)("t", **more, **{name: amount})
                except server.ToolError as exc:
                    assert f"{name} must be a finite number" in str(exc)
                    continue
                raise AssertionError(f"{tool} answered with {name} = {amount}")


# Every tool that reads a file, asked while the one in the folder named last is broken.
WITHOUT_ITS_FILE = (
    *((tool, {"robot_id": "t"}, "robots")
      for tool in ("describe_robot", "forward_kinematics", "reach", "hold", "bill_of_parts",
                   "export_urdf")),
    ("can_it", {"robot_id": "t", "target_mm": "0,0,0"}, "robots"),
    ("bill_of_parts", {"robot_id": "t", "assembly_id": "theirs"}, "assemblies"),
    ("bill_of_parts", {"robot_id": "t", "harness_id": "theirs"}, "harnesses"),
    ("list_robots", {}, "robots"),
    ("list_actuators", {}, "actuators"),
)


def test_a_broken_file_reaches_the_caller_with_its_fault():
    """An error reads like a mistake of the caller, and here they made none. So the text says
    which file it is, what is wrong with it and where that is corrected (ADR-0037)."""
    server = load()
    for tool, arguments, directory in WITHOUT_ITS_FILE:
        files = {"robots": BARE, **THEIRS, directory: "{ not json"}
        with _only_robot(server, files.pop("robots"), **files):
            folder = str(server.ROOT)
            try:
                answer = getattr(server, tool)(**arguments)
            except server.ToolError as exc:
                text = str(exc)
            else:
                raise AssertionError(f"{tool} answered {answer}")
            sent = _ask(server, "call_tool", tool, arguments)
        assert text.startswith("t.json: invalid JSON: "), text
        assert text.endswith(f". That is a fault in data/{directory}/, and this has no answer "
                             f"until it is corrected there"), text
        assert folder not in text, text
        assert sent.is_error and text in sent.content[0].text, sent


def test_every_tool_that_reads_a_file_is_asked_without_it():
    """A tool that comes later needs its line in the table. `validate` needs none: it answers
    with the list of what is wrong, and such a file is in it."""
    asked = {tool for tool, _, _ in WITHOUT_ITS_FILE}
    assert {tool.name for tool in _ask(load(), "list_tools").tools} == asked | {"validate"}


def test_a_tool_on_a_missing_link_is_an_answer_not_an_error():
    """`incomplete` names the missing input here as it does everywhere else."""
    server = load()
    cited = {"source": {"citation": "test fixture"}}
    record = {"robot_id": "t", "base_link": "base", "links": [{"link_id": "base"}],
              "joints": [], "tool": {"offset": {}, "attached_to": "gone", **cited}, **cited}
    with _only_robot(server, json.dumps(record)):
        for tool in (server.forward_kinematics, server.hold):
            verdict = tool("t")
            assert (verdict["verdict"], verdict["missing"]) == ("incomplete", "tool")
            assert "'gone'" in verdict["detail"]


def test_no_pose_is_a_pose_and_is_checked_like_one():
    """It is every joint at zero, and this one stops at 0.5 rad (ADR-0029)."""
    server = load()
    with _only_robot(server, _one_joint(0.5)):
        for tool in (server.forward_kinematics, server.hold):
            for pose in ({}, {"pose_json": ""}, {"pose_json": "{}"}):
                try:
                    tool("t", **pose)
                except server.ToolError as exc:
                    assert "leaves out joint 'j', which then stands at 0 rad" in str(exc)
                    assert "stops it at 0.5 rad" in str(exc)
                    continue
                raise AssertionError(f"{tool.__name__} answered for {pose}")


def test_several_ends_and_none_named_is_an_answer_not_an_error():
    """The caller asked well and the record is short of one field, so the answer names it."""
    server = load()
    cited = {"source": {"citation": "test fixture"}}
    record = {"robot_id": "t", "base_link": "base", "tool": None, **cited,
              "links": [{"link_id": link} for link in ("base", "left", "right")], "joints": [
        {"joint_id": f"j-{side}", "type": "fixed", "parent": "base", "child": side,
         "origin": {}, **cited} for side in ("left", "right")]}
    with _only_robot(server, json.dumps(record)):
        for tool, more in ((server.forward_kinematics, {}), (server.reach, {}),
                           (server.hold, {}), (server.can_it, {"target_mm": "0,0,0"})):
            verdict = tool("t", **more)
            assert (verdict["verdict"], verdict["missing"]) == ("incomplete", "tool.attached_to")
            assert "2 ends (left, right)" in verdict["detail"]


def test_fk_answers_only_from_numbers_with_a_source():
    """ADR-0028. The command line held to it, and this server added an unsourced tool
    offset anyway. Everything that lacks a source is named in the one answer."""
    server = load()

    def ask(joint, tool):
        record = {"robot_id": "t", "base_link": "base", "tool": None,
                  "source": {"citation": "test fixture"},
                  "links": [{"link_id": "base"}, {"link_id": "l1"}],
                  "joints": [{"joint_id": "j1", "type": "fixed", "parent": "base",
                              "child": "l1", "origin": {}, "source": {"citation": joint}}],
                  "tool": {"offset": {"xyz_mm": {"x": 100, "y": 0, "z": 0}},
                           "source": {"citation": tool}}}
        with _only_robot(server, json.dumps(record)):
            return server.forward_kinematics("t")

    assert ask("test fixture", "test fixture")["tool_mm"] == [100, 0, 0]
    for joint, missing in (("test fixture", "tool"), ("TODO(source)", "joint 'j1', tool")):
        verdict = ask(joint, "TODO(source)")
        assert (verdict["verdict"], verdict["missing"]) == ("incomplete", missing)
        assert "tool_mm" not in verdict


def test_a_project_is_emitted_only_from_sizes_with_a_source():
    """ADR-0028. The command line held to it, and this server emitted the placeholder as
    a part to make: a size nobody has measured, on its way to a machine."""
    server = load()

    def ask(citation, as_project=True):
        record = {"robot_id": "t", "kind": "arm", "base_link": "base", "tool": None, "joints": [],
                  "source": {"citation": "test fixture"},
                  "links": [{"link_id": "base", "source": {"citation": citation},
                             "make": {"size_mm": {"x": 1, "y": 2, "z": 3},
                                      "material": "petg"}}],
                  "policy": {"categories": ["none"], "taxonomy_version": "v0.1"}}
        with _only_robot(server, json.dumps(record)):
            return server.bill_of_parts("t", as_project=as_project)

    assert ask("test fixture")["verdict"] == "emitted"
    answer = ask("TODO(source)")
    assert answer["verdict"] == "refused" and "link 'base'" in answer["detail"]
    assert "openbuildcore_project" not in answer
    # The plain bill of parts is not held back for it: there the size says what it is.
    plain = ask("TODO(source)", as_project=False)
    assert plain == answer["manifest"]
    assert plain["make"][0]["size_is_placeholder"] and "link 'base'" in plain["warnings"][0]


def test_a_record_with_a_fault_gives_no_bill_of_parts():
    """ADR-0036. An assistant got a list without the part at fault, and no word about it."""
    server = load()
    record = {"robot_id": "t", "kind": "arm", "base_link": "base", "tool": None, "joints": [],
              "links": [{"link_id": "base"}], "source": {"citation": "test fixture"},
              "policy": {"categories": ["none"], "taxonomy_version": "v0.1"}}
    for as_project in (False, True):
        with _only_robot(server, json.dumps(record)):
            answer = server.bill_of_parts("t", as_project=as_project)
        [fault] = answer.pop("refusals")
        assert fault.startswith("robot record: link 'base' declares 0 of"), fault
        assert answer == {"verdict": "refused", "detail": server.manifest_lib.NO_LIST}


def test_a_robot_that_two_files_describe_gets_no_answer():
    """The first of the two was taken, without a word. Both are named, and the fault is in
    them and not in what was asked."""
    server = load()
    with _only_robot(server, json.dumps({"robot_id": "t"})):
        robots = server.ROOT / "data" / "robots"
        (robots / "u.json").write_text((robots / "t.json").read_text(encoding="utf-8"),
                                       encoding="utf-8")
        for tool in server.describe_robot, server.bill_of_parts:
            try:
                tool("t")
            except server.ToolError as exc:
                assert "t.json and u.json: each is the record of robot 't'" in str(exc)
                assert "That is a fault in data/robots/" in str(exc)
            else:
                raise AssertionError(f"{tool.__name__} answered")


def test_a_list_does_not_leave_out_a_file_that_it_cannot_read():
    """It would look complete."""
    server = load()
    with _only_robot(server, "[]", actuators="[]"):
        for listed, directory in ((server.list_robots, "robots"),
                                  (server.list_actuators, "actuators")):
            try:
                answer = listed()
            except server.ToolError as exc:
                assert str(exc).startswith("t.json: "), exc
                assert f"That is a fault in data/{directory}/" in str(exc), exc
            else:
                raise AssertionError(f"{listed.__name__} answered {answer}")


def test_a_list_names_the_fault_of_a_record_and_shows_the_others():
    """`links: 5` ended the whole list in a crash, and `links: "x"` counted as one link."""
    server = load()
    actuator = {"actuator_id": "t", "source": {"citation": "test fixture"}}
    for listed, directory, record, fields, values in (
            (server.list_robots, "robots", json.loads(BARE),
             ("base_link", "links", "joints", "tool", "source"), (5, [5], {"x": 5})),
            (server.list_robots, "robots", json.loads(BARE),
             ("links", "joints", "source"), (None, "x")),
            (server.list_actuators, "actuators", actuator,
             ("stall_torque_nm", "continuous_torque_nm", "gearbox", "source"),
             (5, "x", [5], {"x": 5}))):
        key = directory.removesuffix("s") + "_id"
        for field in fields:
            for value in values:
                files = {"robots": BARE, directory: json.dumps({**record, field: value})}
                with _only_robot(server, files.pop("robots"), **files):
                    (server.ROOT / "data" / directory / "u.json").write_text(
                        json.dumps({**record, key: "u"}), encoding="utf-8")
                    faulty, sound = listed()
                fault = faulty.pop("fault")
                assert faulty == {key: "t"}, faulty
                assert fault.startswith("t.json: ") and field in fault, fault
                assert sound[key] == "u" and "fault" not in sound, sound


def test_a_list_asks_of_a_record_what_the_answers_ask():
    """`derivable` was true of a robot that says nothing about a tool, and of one with a joint
    without a source. Every derivation over them is incomplete."""
    server = load()
    unsourced = json.loads(BARE)
    del unsourced["joints"][0]["source"]
    records = [unsourced]
    for field in "base_link", "links", "joints", "tool", "source":
        records.append(json.loads(BARE))
        del records[-1][field]
    for record in records:
        with _only_robot(server, json.dumps(record)):
            [entry] = server.list_robots()
            answer = server.forward_kinematics("t")
        assert answer["verdict"] == "incomplete" and set(entry) == {"robot_id", "fault"}, entry
        assert answer["missing"] in entry["fault"] and answer["detail"] in entry["fault"], entry


def test_validate_reports_a_joint_whose_actuator_has_no_record():
    """Its description promises the references between files, and only the command line
    followed this one."""
    server = load()
    cited = {"source": {"citation": "test fixture"}}
    robot = {"schema_version": 0, "robot_id": "t", "kind": "arm", "base_link": "base", **cited,
             "tool": None,
             "links": [{"link_id": "base", "part_id": "m/x", **cited},
                       {"link_id": "l1", "part_id": "m/x", **cited}],
             "joints": [{"joint_id": "j1", "type": "revolute", "parent": "base", "child": "l1",
                         "origin": {}, "axis": {"x": 0, "y": 0, "z": 1}, "limits": None,
                         "actuator_id": "a", **cited}]}
    actuator = {"schema_version": 0, "actuator_id": "a", "type": "hobby-servo", **cited}
    with _only_robot(server, json.dumps(robot)):
        assert server.validate()["failures"] == [
            "t joint 'j1': actuator_id 'a' is not in data/actuators/"]
    with _only_robot(server, json.dumps(robot), actuators=json.dumps(actuator)):
        assert server.validate()["valid"]


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = skipped = 0
    for name, fn in tests:
        try:
            fn()
            print(f"pass  {name}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL  {name} — {exc}")
        except BaseException as exc:              # noqa: BLE001 - see _skip
            # AFTER AssertionError, which is itself a BaseException: the other
            # order swallows the failure branch entirely and re-raises real
            # failures instead of counting them.
            if type(exc).__name__ not in ("Skip", "Skipped"):
                raise
            skipped += 1
            print(f"SKIP  {name} — {exc}")
    print(f"\n{len(tests) - failed - skipped}/{len(tests)} passed"
          + (f", {skipped} skipped" if skipped else ""))
    sys.exit(1 if failed else 0)
