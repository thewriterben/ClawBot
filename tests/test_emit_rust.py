#!/usr/bin/env python3
"""The staleness gate, and the emitter's own output shape.

OpenPartsCore ADR-0003's discipline, adopted here: the generated binding is
**committed**, and `--check` regenerates it and diffs. A data change without a
regenerated binding fails rather than drifting — which is the whole reason the
platform has generated bindings at all, since three hand-maintained copies of
Oh-Ben-Claw's registry drifting apart is the documented failure OpenPartsCore
was created to end.

Cargo is not required to run these; they check the emitter, not the crate. The
Rust crate's own tests live in `bindings/rust/tests/binding.rs` and include three
`compile_fail` doctests that prove the type-level refusals.

    python tests/test_emit_rust.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import emit_rust  # noqa: E402


def test_the_committed_binding_is_not_stale():
    """The gate. If this fails, run `python scripts/emit_rust.py` and commit."""
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "emit_rust.py"), "--check"],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr or result.stdout


def test_rendering_is_deterministic():
    assert emit_rust.render() == emit_rust.render()


def test_records_are_sorted_by_id_so_a_reorder_is_not_a_diff():
    text = emit_rust.render()
    ids = [a["actuator_id"] for a in emit_rust.load("actuators", "actuator_id")]
    assert ids == sorted(ids)
    # Search inside the ACTUATORS array only. A robot's joint carries an
    # `actuator_id`, and ROBOTS is emitted first, so the first occurrence of an
    # actuator id in the whole file is a CROSS-REFERENCE rather than the
    # definition -- and the test would be measuring the order of the references.
    # That went unnoticed while `data/` held no robot, and broke on the day the
    # first one landed. The definitions were sorted correctly throughout.
    start = text.index("pub const ACTUATORS:")
    positions = [text.index(json.dumps(i), start) for i in ids]
    assert positions == sorted(positions)


def test_the_order_is_the_one_of_the_names_and_not_of_the_files():
    """Each file in `data/` is named for its record, so the test above cannot tell them apart."""
    with tempfile.TemporaryDirectory() as folder:
        motors = Path(folder) / "data" / "actuators"
        motors.mkdir(parents=True)
        for file, name in ("1.json", "zeta"), ("2.json", "alpha"):
            (motors / file).write_text(json.dumps({
                "schema_version": 0, "actuator_id": name, "type": "hobby-servo",
                "source": {"citation": "test fixture"}}), encoding="utf-8")
        with mock.patch.object(emit_rust, "ROOT", Path(folder)):
            found = emit_rust.load("actuators", "actuator_id")
    assert [motor["actuator_id"] for motor in found] == ["alpha", "zeta"]


def test_the_header_carries_the_types_not_the_output_file():
    """ADR-0017: types live in the emitter. Editing lib.rs works until the next
    regeneration silently reverts it, so the header is where they must be."""
    assert "pub struct Radians" in emit_rust.HEADER
    assert "pub struct StallTorque" in emit_rust.HEADER
    assert "pub struct ContinuousTorque" in emit_rust.HEADER


def test_there_is_no_conversion_from_stall_to_continuous():
    """The refusal ADR-0004 exists for, checked at the source level so it cannot
    be reintroduced by an emitter edit that the Rust doctests would catch only
    after someone runs cargo."""
    header = emit_rust.HEADER
    assert "impl From<StallTorque> for ContinuousTorque" not in header
    assert "fn to_continuous" not in header
    assert "impl From<ContinuousTorque> for StallTorque" not in header


def test_radians_and_degrees_are_separate_types_with_explicit_conversion():
    header = emit_rust.HEADER
    assert "pub struct Radians(pub f64)" in header
    assert "pub struct Degrees(pub f64)" in header
    assert "impl From<Degrees> for Radians" in header
    assert "impl From<Radians> for Degrees" in header


def test_the_compile_fail_guarantees_are_actually_asserted():
    """Three of ADR-0017's promises are compile-time. Doctests make them run."""
    header = emit_rust.HEADER
    assert header.count("```compile_fail") >= 3


def test_no_default_impl_and_no_unwrapping_accessor():
    """A limits_or_default() would undo invariant #3 in one function."""
    header = emit_rust.HEADER
    assert "impl Default" not in header
    assert "_or_default" not in header
    assert "unwrap_or" not in header


def test_nothing_in_the_crate_looks_like_a_safety_authority():
    """ADR-0017's last refusal. Track 0 is the safety authority; this is a data
    model, and a function named like a permission is how those get confused."""
    header = emit_rust.HEADER
    for forbidden in ("fn is_safe", "fn permit", "fn allow", "fn authorize", "fn approve"):
        assert forbidden not in header


def test_absent_values_emit_none_never_a_sentinel():
    joint = {"joint_id": "j", "type": "revolute", "parent": "a", "child": "b",
             "origin": {}, "limits": None}
    rendered = emit_rust.render_joint(joint)
    assert "limits: None" in rendered
    assert "axis: None" in rendered
    assert "gear_ratio: None" in rendered
    assert "0.0" not in rendered.split("limits:")[1].split(",")[0]


def test_a_weight_with_no_place_emits_none():
    """ADR-0031. A caller that read zeros here would put the weight at the link's own joint,
    where it pulls on nothing. A coordinate that is missing makes the point missing."""
    link = {"link_id": "l", "part_id": "mechanical/x", "mass_g": 250}
    for at in (None, {}, {"x": 100, "z": -20}):
        rendered = emit_rust.render_link(dict(link, center_of_mass_mm=at))
        assert "center_of_mass_mm: None," in rendered, at
    rendered = emit_rust.render_link(dict(link, center_of_mass_mm={"x": 100, "y": 0, "z": -20}))
    assert ("center_of_mass_mm: Some(Vec3 { x: 100.0_f64, y: 0.0_f64, z: -20.0_f64 }),"
            in rendered)


def test_a_data_change_makes_the_check_fail():
    """Proof the gate is load-bearing rather than always green."""
    original = emit_rust.load
    emit_rust.load = lambda d, k: ([{
        "actuator_id": "phantom", "type": "hobby-servo",
        "stall_torque_nm": [{"value": 1.0, "at_volts": 6.0}],
    }] if d == "actuators" else original(d, k))
    try:
        drifted = emit_rust.render()
    finally:
        emit_rust.load = original
    committed = (ROOT / "bindings" / "rust" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert drifted != committed, "the check would not notice a data change"
    assert "phantom" in drifted


def test_the_crate_manifest_takes_no_dependencies():
    cargo = (ROOT / "bindings" / "rust" / "Cargo.toml").read_text(encoding="utf-8")
    body = cargo.split("[dependencies]")[1]
    assert not [line for line in body.splitlines()
                if line.strip() and not line.strip().startswith("#")], \
        "zero dependencies is the point (OpenPartsCore ADR-0003)"


# --------------------------------------------- ADR-0020: the control contract

def test_the_binding_carries_the_field_its_own_argument_rests_on():
    """ADR-0017 justified the crate on the Radians/Degrees seam and then shipped
    without harness.channels.zero_offset_rad, the one angular value a runtime
    reads on its way to a servo. This fails if that regresses."""
    header = emit_rust.HEADER
    assert "pub struct Channel" in header
    assert "zero_offset" in header
    assert "pub struct Harness" in header
    assert "HARNESSES" in emit_rust.render()


def test_actuator_angle_returns_radians_not_degrees():
    """Returning Degrees would move the boundary inside the crate and the
    consumer would stop seeing it (ADR-0020)."""
    header = emit_rust.HEADER
    assert "pub fn actuator_angle(&self, joint: Radians) -> Radians" in header
    assert "-> Degrees" not in header.split("fn actuator_angle")[1][:200]


def test_nothing_is_named_like_an_instruction():
    """ADR-0020 rejects a Channel::command(...) for the same reason ADR-0017
    rejects a fn is_safe(...): a name that reads as an action invites a caller to
    treat a data model as an authority."""
    header = emit_rust.HEADER
    # Match a definition, not a prefix: the Radians doctest legitimately defines
    # `fn commands_a_joint`, and a bare "fn command" substring flags it.
    for forbidden in ("fn command(", "fn actuate(", "fn drive(", "fn move_to(",
                      "fn send(", "fn execute("):
        assert forbidden not in header, f"{forbidden} reads as an instruction"


def test_unchecked_travel_is_an_option_bool_not_a_bool():
    """ADR-0012's tri-state. A plain bool would collapse 'nobody checked' into
    'does not permit' at the type level."""
    header = emit_rust.HEADER
    assert "pub permits_full_travel: Option<bool>" in header


def test_assemblies_are_deliberately_absent_and_say_so():
    header = emit_rust.HEADER
    assert "pub struct Assembly" not in header
    assert "assemblies are not emitted" in header


def test_a_harness_renders_its_channels_and_runs():
    harness = {
        "harness_id": "h1", "robot_id": "r1",
        "controller": {"part_id": "boards/esp32-s3"},
        "channels": [{"joint_id": "elbow", "channel": 3, "bus": "pwm",
                      "inverted": True, "zero_offset_rad": 0.1}],
        "routing": [{"run_id": "loom", "crosses": ["elbow"],
                     "permits_full_travel": None}],
        "power": {"supply_volts": 12.0, "shared_with_logic": False},
    }
    rendered = emit_rust.render_harness(harness)
    assert 'joint_id: "elbow"' in rendered
    assert "channel: Some(ChannelId::Number(3))" in rendered
    assert "bus: Some(Bus::Pwm)" in rendered
    assert "inverted: true" in rendered
    assert "zero_offset: Some(Radians(0.1_f64))" in rendered
    assert "permits_full_travel: None" in rendered
    assert "supply_volts: Some(12.0_f64)" in rendered


def test_a_string_channel_id_survives_as_a_name():
    """A CAN node id or a bus name is not an integer, and coercing it would lose
    what the controller actually calls the output."""
    harness = {"harness_id": "h", "robot_id": "r",
               "channels": [{"joint_id": "j", "channel": "AX-12/ID3",
                             "inverted": False}]}
    rendered = emit_rust.render_harness(harness)
    assert 'ChannelId::Name("AX-12/ID3")' in rendered


# ------------------------- a value on a placeholder is one that nobody gave (ADR-0039)

SRC = {"citation": "a ruler"}
TODO = {"citation": "TODO(source): measure it"}


def fields(rendered: str) -> dict:
    """field -> value, for each line of a rendered part that gives one."""
    return dict(line.strip().rstrip(",").split(": ", 1)
                for line in rendered.splitlines() if ": " in line)


def test_a_joint_leaves_out_what_rests_on_a_placeholder():
    """It stood there as if somebody had measured it. Each part goes by its own source."""
    def joint(source=SRC, limits=SRC, mimic=SRC) -> dict:
        return fields(emit_rust.render_joint({
            "joint_id": "j2", "type": "revolute", "parent": "a", "child": "b", "source": source,
            "origin": {"xyz_mm": {"x": 1, "y": 2, "z": 3}}, "axis": {"x": 0, "y": 0, "z": 1},
            "gear_ratio": 4, "limits": {"lower_rad": -1, "upper_rad": 1.5, "source": limits},
            "mimic": {"joint": "j1", "multiplier": 2, "offset": 0.5,
                      **({"source": mimic} if mimic else {})}}))
    known = joint()
    assert known["origin"].startswith(
        "Some(Transform { xyz_mm: Vec3 { x: 1.0_f64, y: 2.0_f64, z: 3.0_f64 }, ")
    assert known["axis"] == "Some(Vec3 { x: 0.0_f64, y: 0.0_f64, z: 1.0_f64 })"
    assert known["gear_ratio"] == "Some(4.0_f64)"
    assert known["limits"].startswith(
        "Some(JointLimits { lower: Some(Radians(-1.0_f64)), upper: Some(Radians(1.5_f64)), ")
    assert known["mimic"] == (
        'Some(Mimic { joint: "j1", multiplier: Some(2.0_f64), offset: Some(0.5_f64) })')
    gone = {"origin": "None", "axis": "None", "gear_ratio": "None"}
    assert joint(source=TODO) == {**known, **gone}
    assert joint(limits=TODO) == {**known, "limits": "None"}
    # That it follows j1 stays said. Only by how much is unknown.
    follows = {"mimic": 'Some(Mimic { joint: "j1", multiplier: None, offset: None })'}
    assert joint(mimic=TODO) == {**known, **follows}
    assert joint(source=TODO, mimic=None) == {**known, **gone, **follows}
    # What a rule leaves out is no unknown: the multiplier is 1 then, and the offset 0.
    plain = emit_rust.render_joint({"joint_id": "j2", "type": "revolute", "parent": "a",
                                    "child": "b", "source": SRC, "mimic": {"joint": "j1"}})
    assert fields(plain)["mimic"] == (
        'Some(Mimic { joint: "j1", multiplier: Some(1.0_f64), offset: Some(0.0_f64) })')


def test_a_link_leaves_out_its_sizes_on_a_placeholder_and_keeps_what_it_is_made_of():
    def link(source) -> dict:
        return fields(emit_rust.render_link({
            "link_id": "l", "mass_g": 7, "center_of_mass_mm": {"x": 4, "y": 5, "z": 6},
            "make": {"size_mm": {"x": 1, "y": 2, "z": 3}, "material": "petg"}, "source": source}))
    known = link(SRC)
    assert known["make_size_mm"] == "Some(Vec3 { x: 1.0_f64, y: 2.0_f64, z: 3.0_f64 })"
    assert known["center_of_mass_mm"] == "Some(Vec3 { x: 4.0_f64, y: 5.0_f64, z: 6.0_f64 })"
    assert (known["mass_g"], known["make_material"]) == ("Some(7.0_f64)", 'Some("petg")')
    assert link(TODO) == {**known, "make_size_mm": "None", "mass_g": "None",
                          "center_of_mass_mm": "None"}


def test_a_made_part_without_a_source_has_no_size():
    """The check refuses such a record, and its size was in the binding all the same. What the
    part is made of is a name, and that stays (ADR-0040)."""
    made = {"link_id": "l", "make": {"size_mm": {"x": 1, "y": 2, "z": 3}, "material": "petg"}}
    for source, size in ((None, "None"), (TODO, "None"),
                         (SRC, "Some(Vec3 { x: 1.0_f64, y: 2.0_f64, z: 3.0_f64 })")):
        link = fields(emit_rust.render_link({**made, **({"source": source} if source else {})}))
        assert (link["make_size_mm"], link["make_material"]) == (size, 'Some("petg")'), source


def test_an_actuator_leaves_out_what_rests_on_a_placeholder():
    def actuator(source=SRC, row=SRC, gearbox=SRC, spread=SRC) -> str:
        def by(one, **part) -> dict:
            return {**part, **({"source": one} if one else {})}
        return emit_rust.render_actuator(by(
            source, actuator_id="m", type="dc-gearmotor", mass_g=13, duty_cycle_pct=30,
            stall_torque_nm=[by(row, value=1.5, at_volts=6), by(SRC, value=2.5, at_volts=12)],
            gearbox=by(gearbox, ratio=50, backlash_rad=0.01, basis="this-unit", spread_pct=5,
                       starting_torque_nm=by(spread, min=0.1, max=0.2, how_determined="measured"))))
    text, known = actuator(), fields(actuator())
    assert "newton_metres: 1.5_f64" in text and "newton_metres: 2.5_f64" in text
    assert (known["mass_g"], known["duty_cycle_pct"]) == ("Some(13.0_f64)", "Some(30.0_f64)")
    assert (known["gear_ratio"], known["backlash_rad"], known["basis"], known["spread_pct"]) == (
        "Some(50.0_f64)", "Some(Radians(0.01_f64))", "Some(Basis::ThisUnit)", "Some(5.0_f64)")
    assert known["starting_torque_nm"].startswith("Some(TorqueRange { min: 0.1_f64, max: 0.2_f64, ")
    # One row, and only that row.
    assert actuator(row=TODO) == "".join(line for line in text.splitlines(True)
                                         if "newton_metres: 1.5_f64" not in line)
    box = {"gear_ratio": "None", "backlash_rad": "None", "basis": "None", "spread_pct": "None"}
    top = {"mass_g": "None", "duty_cycle_pct": "None"}
    spread = {"starting_torque_nm": "None"}
    assert fields(actuator(gearbox=TODO)) == {**known, **box}   # its range has a source of its own
    assert fields(actuator(spread=TODO)) == {**known, **spread}
    assert fields(actuator(gearbox=TODO, spread=None)) == {**known, **box, **spread}
    assert fields(actuator(source=TODO)) == {**known, **top}
    bare = actuator(source=TODO, row=None, gearbox=None, spread=None)
    assert fields(bare) == {**known, **top, **box, **spread}
    assert "newton_metres: 1.5_f64" not in bare and "newton_metres: 2.5_f64" in bare
    # The same in each table, and for what the record says about all its numbers.
    volts, amps, how = {"at_volts": 6}, {"at_amps": 2}, {"how_determined": "measured"}
    for name, at in (("stall_torque_nm", volts), ("continuous_torque_nm", {**volts, **how}),
                     ("holding_torque_nm", amps), ("stall_force_n", volts),
                     ("continuous_force_n", {**volts, **how})):
        table = emit_rust.render_actuator({
            "actuator_id": "m", "type": "servo", "source": SRC,
            name: [{"value": 1.5, **at, "source": TODO}, {"value": 2.5, **at, "source": SRC}]})
        assert "1.5_f64" not in table and "2.5_f64" in table, name
    for source, said in ((SRC, ("Some(Basis::ModelTypical)", "Some(30.0_f64)")),
                         (TODO, ("None", "None"))):
        whole = fields(emit_rust.render_actuator({
            "actuator_id": "m", "type": "servo", "source": source, "basis": "model-typical",
            "spread_pct": 30}))
        assert (whole["basis"], whole["spread_pct"]) == said


def test_a_harness_leaves_out_what_rests_on_a_placeholder_and_never_a_name():
    """A cable crosses its joints whether or not somebody has looked how far it lets them go. The
    joint that it may stop is named too, with no number beside it (ADR-0040)."""
    def harness(source=SRC, channel=SRC, run=SRC, limit=SRC, power=SRC) -> str:
        def by(one, **part) -> dict:
            return {**part, **({"source": one} if one else {})}
        return emit_rust.render_harness(by(
            source, harness_id="h", robot_id="r", power=by(power, supply_volts=12,
                                                           shared_with_logic=False),
            channels=[by(channel, joint_id="j1", channel=3, zero_offset_rad=0.1)],
            routing=[by(run, run_id="loom", crosses=["j1"], permits_full_travel=True,
                        travel_limit=[by(limit, joint_id="j1", lower_rad=-0.2, upper_rad=0.2,
                                         how_determined="measured")])]))
    parts = {"channel": ("zero_offset: Some(Radians(0.1_f64))", "Channel {"),
             "run": ("permits_full_travel: Some(true)",),
             "limit": ("lower: Some(Radians(-0.2_f64))", "upper: Some(Radians(0.2_f64))"),
             "power": ("supply_volts: Some(12.0_f64)", "shared_with_logic: Some(false)")}
    def there(text) -> set:
        """Which of these parts the text holds, each of them whole or not at all."""
        held = {part: {words in text for words in said} for part, said in parts.items()}
        assert all(len(found) == 1 for found in held.values()), held
        for name in 'id: "loom"', 'crosses: &["j1"]', 'HarnessTravelLimit { joint_id: "j1", ':
            assert name in text
        return {part for part, found in held.items() if found == {True}}
    assert there(harness()) == there(harness(source=TODO)) == set(parts)
    for part in parts:
        assert there(harness(**{part: TODO})) == set(parts) - {part}, part
    assert there(harness(run=TODO, limit=None)) == {"channel", "power"}
    assert there(harness(source=TODO, channel=None, run=None, limit=None, power=None)) == set()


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
