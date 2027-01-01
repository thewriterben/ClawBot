#!/usr/bin/env python3
"""The seam test: does ClawBot's output actually satisfy OpenBuildCore's schema?

ADR-0006 says the peers meet at data rather than at an API, and `manifest.py`
claims its output "drops into `data/projects/` without translating anything".
That is a claim about another repo's schema, and the only honest way to hold it
is to fetch that schema and check against it — which is what this does.

If OpenBuildCore is not checked out beside this repo, or `jsonschema` is not
installed, the cross-repo tests skip rather than pass. A skipped test is an
honest "not checked"; a passing one that never ran is the failure mode this
whole platform is built to refuse.

    python tests/test_manifest.py
"""
from __future__ import annotations

import json
import math
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import manifest  # noqa: E402

OBC_SCHEMA = (Path(__file__).resolve().parents[2] / "OpenBuildCore"
              / "schema" / "project.schema.json")
SRC = {"citation": "test fixture"}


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


def fixture_robot() -> dict:
    """A robot exercising all three link kinds at once."""
    return {
        "schema_version": 0,
        "robot_id": "seam-fixture",
        "make": "Fixture",
        "model": "Mk I",
        "kind": "arm",
        "base_link": "base", "tool": None,
        "links": [
            {"link_id": "base", "make": {"size_mm": {"x": 80, "y": 80, "z": 20},
                                         "material": "petg"}, "source": SRC},
            {"link_id": "upper-arm", "part_id": "mechanical/alu-extrusion-2020",
             "source": SRC},
            {"link_id": "fore-arm", "part_id": "mechanical/alu-extrusion-2020",
             "source": SRC},
            {"link_id": "wrist", "provenance_ref": {
                "artifact_sha256": "e8401edf6cd1" + "0" * 52,
                "schema": "odc/provenance/0.2"}, "source": SRC},
        ],
        "joints": [
            {"joint_id": "shoulder", "type": "revolute", "parent": "base",
             "child": "upper-arm", "origin": {}, "axis": {"x": 0, "y": 0, "z": 1},
             "limits": {"lower_rad": -1.5, "upper_rad": 1.5, "source": SRC},
             "actuator_id": "not-in-data", "source": SRC},
            {"joint_id": "elbow", "type": "revolute", "parent": "upper-arm",
             "child": "fore-arm", "origin": {}, "axis": {"x": 0, "y": 1, "z": 0},
             "limits": None, "source": SRC},
            {"joint_id": "wrist-pitch", "type": "revolute", "parent": "fore-arm",
             "child": "wrist", "origin": {}, "axis": {"x": 0, "y": 1, "z": 0},
             "limits": {"lower_rad": -1.0, "upper_rad": 1.0, "source": SRC},
             "source": SRC},
        ],
        "source": SRC,
    }


def fixture_assembly() -> dict:
    return {"schema_version": 0, "assembly_id": "a", "robot_id": "seam-fixture",
            "source": SRC,
            "steps": [{"step_id": "mount", "action": "Bolt the base down",
                       "fasteners": [
                           {"part_id": "mechanical/m3x8-shcs", "qty": 4},
                           {"spec": "M3 heat-set insert OD 4.6", "qty": 4}]}]}


def built() -> dict:
    return manifest.build_manifest(fixture_robot(), fixture_assembly(), None)


# ------------------------------------------------------------------ the mapping

def test_identical_part_ids_aggregate():
    """Two links, one part id, quantity two. OBC allocates exclusively, so this
    is the difference between a buildable arm and one short an extrusion."""
    buy = {r["part_id"]: r["qty"] for r in built()["buy"]}
    assert buy["mechanical/alu-extrusion-2020"] == 2


def test_fastener_quantities_come_from_the_assembly():
    buy = {r["part_id"]: r["qty"] for r in built()["buy"]}
    assert buy["mechanical/m3x8-shcs"] == 4


def test_make_links_carry_obc_fields_verbatim():
    make = built()["make"][0]
    assert make["size_mm"] == {"x": 80, "y": 80, "z": 20}
    assert make["material"] == "petg"


def test_provenance_links_are_not_invented_into_make_requirements():
    """The refusal that matters. ClawBot holds a hash and no bounding box, so
    emitting a size_mm here would be a fabricated number in a valid document."""
    m = built()
    assert len(m["designed"]) == 1
    assert m["designed"][0]["link_id"] == "wrist"
    assert all(r["make"] != "wrist" for r in m["make"])
    project = manifest.as_project(fixture_robot(), m)
    assert all(r.get("make") != "wrist" for r in project["requires"])


def test_uncatalogued_parts_are_reported_not_dropped():
    """A part with no registry id cannot be matched — saying so beats silence."""
    what = {r["what"]: r["qty"] for r in built()["uncatalogued"]}
    assert what["M3 heat-set insert OD 4.6"] == 4
    assert what["not-in-data"] == 1


def test_unlimited_joints_are_surfaced_in_the_rendering():
    text = manifest.render(built(), fixture_robot())
    assert "elbow" in text and "incomplete" in text


# --------------------------------------------------------------- the cross-repo

def load_obc_schema():
    if not OBC_SCHEMA.exists():
        _skip(f"OpenBuildCore not found at {OBC_SCHEMA}")
    try:
        import jsonschema  # noqa: F401
    except ImportError:
        _skip("jsonschema not installed")
    return json.loads(OBC_SCHEMA.read_text(encoding="utf-8"))


def test_emitted_project_validates_against_openbuildcores_own_schema():
    import jsonschema
    schema = load_obc_schema()
    project = manifest.as_project(fixture_robot(), built())
    jsonschema.validate(project, schema)


def test_a_fabricated_size_would_have_been_caught_here():
    """Proof the check above is load-bearing: OBC's schema rejects a make
    requirement with no size_mm, so if manifest.py ever emitted a provenance
    link as a make without inventing dimensions, this test would fail — and if
    it invented them, only the refusal test above would catch it."""
    import jsonschema
    schema = load_obc_schema()
    project = manifest.as_project(fixture_robot(), built())
    project["requires"].append({"make": "wrist", "material": "petg", "qty": 1})
    try:
        jsonschema.validate(project, schema)
    except jsonschema.ValidationError:
        return
    raise AssertionError("OBC's schema accepted a make requirement with no size_mm")


# --------------------------------------------------------- ADR-0019: the PD-5 gate

def declared(*categories, version="REFUSAL-CATEGORIES v0.1 (draft), read 2026-08-22"):
    robot = fixture_robot()
    robot["policy"] = {"categories": list(categories), "taxonomy_version": version,
                       "declared_by": "test"}
    return robot


def test_an_undeclared_record_will_not_emit_a_project():
    """Emitting it would make the `none` declaration on the author's behalf."""
    try:
        manifest.check_policy(fixture_robot())
    except manifest.PolicyRefusal as exc:
        assert "on your behalf" in str(exc)
        assert "policy.taxonomy_version" in str(exc)
        return
    raise AssertionError("undeclared records must not emit a fabrication-bound document")


def test_the_plain_bill_of_parts_is_ungated():
    """A shopping list for a person is not a document bound for a network."""
    built = manifest.build_manifest(fixture_robot(), None, None)
    assert built["buy"], "the ungated path still works without a declaration"


def test_declaring_none_emits_normally():
    assert manifest.check_policy(declared("none")) == []


def test_a_network_wide_refused_category_will_not_emit():
    for category in ("weapons.firearms", "weapons.other", "covert.surveillance",
                     "ip.counterfeit"):
        try:
            manifest.check_policy(declared(category))
        except manifest.PolicyRefusal as exc:
            assert "no valid destination" in str(exc)
            assert "BINGO is authoritative" in str(exc)
            continue
        raise AssertionError(f"{category} must not emit")


def test_a_prosthetic_emits_and_carries_its_category():
    """regulated.medical is node-opt-in, not refused. The design is wrong if it
    treats every category as a prohibition."""
    notes = manifest.check_policy(declared("regulated.medical"))
    assert notes, "an opt-in category should be surfaced, not silently passed"
    assert "regulated.medical" in notes[0]
    assert "opted in" in notes[0]


def test_a_stale_taxonomy_version_is_flagged_not_refused():
    notes = manifest.check_policy(declared("regulated.rf", version="v0.9 (2030)"))
    assert any("what counts" in n for n in notes)


def test_clawbot_never_infers_a_category():
    """The declaration is the author's and only the author's. Nothing in the
    emitter reads geometry to guess one."""
    source = (Path(__file__).resolve().parent.parent / "scripts" / "manifest.py").read_text(
        encoding="utf-8")
    gate = source.split("def check_policy")[1].split("def as_project")[0]
    for inferring in ("size_mm", "bbox", "link", "geometry", "length"):
        assert inferring not in gate, f"the policy gate reads {inferring}"


def test_the_declaration_travels_as_data():
    """Was the opposite assertion until 2026-08-23. OpenBuildCore's project schema
    is additionalProperties:false and had no field for a policy declaration, so it
    could only go as prose in `description` — reported as OpenBuildCore#9 and fixed
    by its ADR-0007. This test is kept rather than deleted because the failure it
    used to guard is the interesting one: a declaration that does not travel as
    data reads, downstream, as no declaration at all."""
    robot = declared("regulated.medical")
    project = manifest.as_project(robot, manifest.build_manifest(robot, None, None))
    assert project["policy_categories"] == ["regulated.medical"]
    assert "regulated.medical" not in project["description"],         "no longer smuggled through prose"
    import jsonschema
    jsonschema.validate(project, load_obc_schema())


def test_the_taxonomy_version_deliberately_does_not_travel():
    """BINGO pins an id's meaning by freezing the list hash into the JOB at order
    time, not at the asset. Inventing an asset-level version field would fork a
    mechanism that is already solved, so it stays in the ClawBot record."""
    robot = declared("regulated.rf")
    project = manifest.as_project(robot, manifest.build_manifest(robot, None, None))
    assert "taxonomy_version" not in project
    assert robot["policy"]["taxonomy_version"], "but it is kept where it was declared"


def test_an_undeclared_record_emits_no_policy_field_at_all():
    """Belt and braces on the refusal: check_policy stops an undeclared record
    before it reaches here, and if that ever regressed, emitting an ABSENT field
    is still safer than emitting an empty one — BINGO reads absent as `none`
    declared and an empty list as neither."""
    robot = fixture_robot()
    project = manifest.as_project(robot, manifest.build_manifest(robot, None, None))
    assert "policy_categories" not in project
    import jsonschema
    jsonschema.validate(project, load_obc_schema())


# ------------------------------------------------------------ ADR-0028: the size gate

def test_a_project_has_to_pass_both_gates():
    """`check_project` is the one question the command line and the MCP server ask. The
    server once asked only for the declaration, and sent placeholder sizes out. A record
    hears of every gate it fails at once, and of no other."""
    undeclared, unmeasured = "on your behalf", "link 'base'"
    placeheld = declared("none")
    placeheld["links"][0]["source"] = {"citation": "TODO(source): measure it"}
    neither = {key: value for key, value in placeheld.items() if key != "policy"}
    for robot, reasons in ((fixture_robot(), [undeclared]), (placeheld, [unmeasured]),
                           (neither, [undeclared, unmeasured])):
        try:
            manifest.check_project(robot)
        except manifest.ProjectRefusal as exc:
            assert [r for r in (undeclared, unmeasured) if r in str(exc)] == reasons
            continue
        raise AssertionError(f"emitted, although it should say {reasons}")
    assert manifest.check_project(declared("none")) == []
    assert "regulated.medical" in manifest.check_project(declared("regulated.medical"))[0]


def refusal(robot, assembly=None, harness=None) -> list[str]:
    """Why no list was made."""
    try:
        listed = manifest.build_manifest(robot, assembly, harness)
    except manifest.FaultyRecord as exc:
        return exc.faults
    raise AssertionError(f"a list was made: {listed}")


def test_no_list_is_made_from_a_record_with_a_fault():
    """ADR-0036. A part was left out, counted twice, or listed with a size that nobody can make,
    and the list looked like any other."""
    def size(**sides):
        return lambda robot, steps: robot["links"][0]["make"]["size_mm"].update(sides)

    for change, words in (
            (lambda robot, steps: robot["links"][0].pop("source"),
             "robot record: link 'base' make.size_mm: no source; a physical claim needs"),
            (size(x=-1), "robot record: link 'base': make.size_mm.x is -1; it has to be more than"),
            (size(y=math.nan), "robot record: link 'base': make.size_mm.y is NaN"),
            (lambda robot, steps: robot["links"][0]["make"].pop("size_mm"),
             "robot record: link 'base': missing required field 'make.size_mm'"),
            (lambda robot, steps: robot["links"][0].update(colour="red"),
             "robot record: link 'base': unknown field 'colour'"),
            (lambda robot, steps: robot["links"][1].pop("part_id"),
             "robot record: link 'upper-arm' declares 0 of part_id/make/provenance_ref"),
            (lambda robot, steps: robot["links"][1].update(make=robot["links"][0]["make"]),
             "robot record: link 'upper-arm' declares 2 of part_id/make/provenance_ref"),
            (lambda robot, steps: robot["links"].append(robot["links"][0]),
             "robot record: duplicate link_id 'base'"),
            (lambda robot, steps: steps.pop("source"),
             "assembly record: missing required field 'source'"),
            (lambda robot, steps: steps["steps"].append(steps["steps"][0]),
             "assembly record: step_id 'mount' is the name of more than one step"),
            (lambda robot, steps: steps["steps"][0]["fasteners"][0].pop("part_id"),
             "assembly record: step 'mount': fastener needs exactly one of part_id or spec"),
            (lambda robot, steps: steps["steps"][0]["fasteners"][0].update(spec="M3"),
             "assembly record: step 'mount': fastener needs exactly one of part_id or spec")):
        robot, steps = fixture_robot(), fixture_assembly()
        change(robot, steps)
        [fault] = refusal(robot, steps)
        assert fault.startswith(words), fault
    loom = {"harness_id": "h", "robot_id": "seam-fixture", "controller": 5, "source": SRC}
    [fault] = refusal(fixture_robot(), None, loom)
    assert fault.startswith("harness record: controller is 5"), fault
    # Every one is named, not only the first.
    robot, steps = fixture_robot(), fixture_assembly()
    robot["links"][0]["make"]["size_mm"]["x"] = -1
    robot["links"][0].pop("source")
    steps["steps"][0]["fasteners"][0].update(spec="M3")
    assert len(refusal(robot, steps)) == 3, refusal(robot, steps)


def test_a_fault_that_no_list_reads_stops_none():
    loom = {"harness_id": "h", "robot_id": "seam-fixture", "routing": 5, "source": SRC}
    silent = fixture_robot()
    del silent["tool"]
    for robot in {**fixture_robot(), "tool": "gripper"}, silent:
        assert manifest.build_manifest(robot, fixture_assembly(), loom) == built()


def test_each_part_that_a_list_reads_is_checked():
    """One value that cannot stand there, in one part after the other. The parts are written out
    here, because a part that the script forgets would be forgotten in its own list as well."""
    servo = {"actuator_id": "servo", "type": "hobby-servo", "part_id": "m/servo", "source": SRC}
    loom = {"harness_id": "h", "robot_id": "seam-fixture", "controller": None, "source": SRC}
    for kind, fields in (
            ("robot", ("robot_id", "kind", "make", "model", "base_link", "links", "joints",
                       "policy", "source")),
            ("assembly", ("robot_id", "steps", "source")),
            ("harness", ("robot_id", "controller", "source")),
            ("actuator", ("part_id", "source"))):
        for field in fields:
            records = {"robot": fixture_robot(), "assembly": fixture_assembly(),
                       "harness": dict(loom), "actuator": dict(servo)}
            records["robot"]["joints"][0]["actuator_id"] = "servo"
            records[kind][field] = 5
            with mock.patch.object(manifest, "load", return_value=records["actuator"]):
                said = refusal(records["robot"], records["assembly"], records["harness"])
            assert any(f"{field} is 5" in fault for fault in said), (kind, field, said)


def test_the_record_of_a_motor_is_asked_as_well():
    """Its part_id goes into the list, so it has to be one, from one record."""
    servo = {"actuator_id": "servo", "type": "hobby-servo", "part_id": "m/servo", "source": SRC}
    robot = fixture_robot()
    robot["joints"][0]["actuator_id"] = "servo"
    with tempfile.TemporaryDirectory() as folder, mock.patch.object(manifest, "ROOT", Path(folder)):
        motors = Path(folder) / "data" / "actuators"
        motors.mkdir(parents=True)

        def put(name, record):
            (motors / name).write_text(json.dumps(record), encoding="utf-8")

        put("b.json", servo)
        put("c.json", [])
        assert {"part_id": "m/servo", "qty": 1} in manifest.build_manifest(robot, None, None)["buy"]
        put("b.json", {**servo, "part_id": 5})
        [fault] = refusal(robot)
        assert fault.startswith("actuator record 'servo': part_id is 5"), fault
        put("b.json", servo)
        put("c.json", servo)
        [fault] = refusal(robot)
        assert fault.startswith("actuator record b.json and c.json: each is the record of"), fault
        (motors / "b.json").unlink()
        put("c.json", [])
        [fault] = refusal(robot)
        assert fault.startswith("actuator record c.json: ") and "actuator 'servo'" in fault, fault


def test_the_plain_list_says_which_size_is_still_a_placeholder():
    """Neither gate holds this list back, and it gave a size nobody has measured like any
    other. The size stays in it, because that is the state of the record."""
    placeholder = {"citation": "TODO(source): measure it"}
    for links, joint, marks, named in (
            ([SRC], SRC, [None], None),
            ([placeholder], SRC, [True], "link 'base'"),
            ([SRC], placeholder, [None], "joint 'shoulder'"),
            # Two parts of one size: the source of the one does not pass for the other's.
            ([SRC, placeholder], SRC, [None, True], "link 'base-2'")):
        robot = fixture_robot()
        names = ["base", "base-2"][:len(links)]
        robot["links"][:1] = [{**robot["links"][0], "link_id": name, "source": source}
                              for name, source in zip(names, links)]
        robot["joints"] += [{"joint_id": "plate", "type": "fixed", "parent": "base",
                             "child": name, "origin": {}, "source": SRC} for name in names[1:]]
        robot["joints"][0]["source"] = joint
        listed = manifest.build_manifest(robot, None, None)
        assert [made.get("size_is_placeholder") for made in listed["make"]] == marks
        assert all(made["size_mm"] == {"x": 80, "y": 80, "z": 20} for made in listed["make"])
        if named is None:
            assert "warnings" not in listed
        else:
            [warning] = listed["warnings"]
            assert named in warning and "not printable" in warning


def test_the_list_says_that_a_joint_stands_past_its_stop():
    """The parts are right all the same, so there is a list, and no question about where this
    robot stands has an answer. An OpenBuildCore project has no place for it (ADR-0040)."""
    robot = declared("none")
    before = manifest.build_manifest(robot, None, None)
    robot["joints"][2]["mimic"] = {"joint": "shoulder", "multiplier": 0, "offset": 2}
    words = "joint 'wrist-pitch' follows joint 'shoulder' and never moves: it stands at 2 rad"
    listed = manifest.build_manifest(robot, None, None)
    assert f"Note: {words}" in " ".join(manifest.render(listed, robot).split())
    assert manifest.as_project(robot, listed) == manifest.as_project(robot, before)
    [warning] = listed.pop("warnings")
    assert listed == before and words in warning and "the parts are right all the same" in warning
    # Beside the other warning, and not in its place.
    robot["links"][0]["source"] = {"citation": "TODO(source): measure it"}
    placeholder, warning = manifest.build_manifest(robot, None, None)["warnings"]
    assert "link 'base'" in placeholder and words in warning


# --------------------------------------------------- whose assembly and whose harness

def test_a_record_of_another_robot_is_refused_and_both_robots_are_named():
    """Its fasteners and its controller were added to the list, where nothing tells them
    from this robot's own parts."""
    ours = fixture_assembly()
    theirs = {**ours, "robot_id": "other"}
    harness = {"harness_id": "h", "robot_id": "other"}
    for assembly, wiring, foreign in (
            (theirs, None, "assembly 'a' is for robot 'other'"),
            (ours, harness, "harness 'h' is for robot 'other'"),
            (theirs, harness, "assembly 'a' is for robot 'other' and harness 'h' is for "
                              "robot 'other'"),
            ({"assembly_id": "a"}, None, "assembly 'a' is for robot None")):
        try:
            manifest.check_same_robot(fixture_robot(), assembly, wiring)
        except ValueError as exc:
            assert str(exc) == f"{foreign}, not for 'seam-fixture'"
            continue
        raise AssertionError(f"accepted, although {foreign}")
    manifest.check_same_robot(fixture_robot(), ours, {**harness, "robot_id": "seam-fixture"})
    manifest.check_same_robot(fixture_robot(), None, None)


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
