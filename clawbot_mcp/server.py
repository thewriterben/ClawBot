"""ClawBot stdio MCP server.

Exposes the mechanism model to any MCP client, so an agent can ask what a robot
can reach and what it can hold there without shelling out to the CLI.

Every tool here **reads or derives**. ClawBot has no side effects at all — by
construction, not by accident: ADR-0010 put every actuating loop behind
Oh-Ben-Claw's Track 0, ADR-0006 keeps this repo from importing a peer, and
`data/` is edited by people. So OpenDesignCore ADR-0009's propose side comes out
**empty** here, and nothing can be added to it without first reversing an ADR
(ADR-0016).

**No tool takes a filesystem path.** `urdf.py import` reads a file you name, and
exposed over MCP that is an arbitrary file read wearing a domain-specific name.
It stays on the CLI, where the person running it chose the file.

**Every tool returns the whole verdict, caveats included.** A tool returning a
bare boolean would strip the assumptions ADR-0003, ADR-0004, ADR-0013 and
ADR-0015 each require to travel inside the value — and tool results get
summarised by a model before a human sees them, which is exactly where a
stripped caveat disappears.

The package is named `clawbot_mcp`, not `mcp`, because the latter shadows the SDK.

Run:
    python -m clawbot_mcp.server

Requires:  pip install -r clawbot_mcp/requirements.txt
"""
from __future__ import annotations

import contextlib
import sys
from pathlib import Path
from typing import Annotated

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import affordance as aff_lib  # noqa: E402
import kinematics as kin  # noqa: E402
import manifest as manifest_lib  # noqa: E402
import urdf as urdf_lib  # noqa: E402
import validate as validate_lib  # noqa: E402

try:
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from pydantic import BeforeValidator
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        "Missing or too-old dependency. Run: pip install -r clawbot_mcp/requirements.txt"
    ) from exc

server = MCPServer("clawbot")


def _no_flag(value):
    """pydantic reads `true` as 1, so a payload of `true` would weigh 1 g (ADR-0040). It has to be
    a ValueError: of the errors raised in here, only that one reaches the caller with its text."""
    if isinstance(value, bool):
        raise ValueError(f"must be a number, got {validate_lib.shown(value)}")
    return value


# An amount that a caller gives. In a tool's schema it stays a plain number.
Number = Annotated[float, BeforeValidator(_no_flag)]
Whole = Annotated[int, BeforeValidator(_no_flag)]

# A sampled reach with a large enough N is a denial of service against this
# process. Clamp, and REPORT the clamp — silently honouring it and silently
# refusing it are equally dishonest (ADR-0016).
MAX_SAMPLES = 200_000


def _clamp_samples(samples: int) -> tuple[int, str | None]:
    if samples <= MAX_SAMPLES:
        return samples, None
    return MAX_SAMPLES, (f"requested {samples} samples, clamped to {MAX_SAMPLES}. "
                         f"The verdict below was computed at the clamped count.")


# An input that cannot be used is refused with a ToolError that names it, and so is a file
# in data/ that leaves nothing to answer from (ADR-0037). From SDK 2.1 on, an ordinary
# exception counts as a crash: the caller reads only which tool failed, and the reason stays
# in this server's log. An error reads like a mistake of the caller, so the one about a file
# says where the fault is. A verdict of "incomplete" or "refused" is an answer, returned like
# any other.


@contextlib.contextmanager
def _faults_told(directory: str):
    """What is wrong with a file of this folder, as an error that reaches the caller."""
    try:
        yield
    except validate_lib.Unclear as exc:
        raise ToolError(f"{exc}. That is a fault in data/{directory}/, and this has no answer "
                        f"until it is corrected there") from exc


def _read(directory: str, key: str, parts: tuple) -> list:
    """Every record of a kind, each with the first fault in these parts of it, or None.
    A list without the file that cannot be read would look complete, so then there is none."""
    found, nameless = validate_lib.named(ROOT / "data" / directory, key)
    with _faults_told(directory):
        if nameless:
            raise validate_lib.Unclear(*nameless[0])
    out = []
    for file, record in found:
        fault = validate_lib.first_fault(record, key.removesuffix("_id"), parts)
        out.append((record, fault and f"{file}: {fault}"))
    return out


def _robot(robot_id: str) -> dict:
    with _faults_told("robots"):
        found = validate_lib.the_one(ROOT / "data" / "robots", "robot_id", robot_id)
    if found is None:
        raise ToolError(f"no robot '{robot_id}' in data/robots/")
    return found[1]


def _pose(robot: dict, pose_json: str) -> dict:
    try:
        # An empty pose is a pose: all joints at zero.
        pose, twice = validate_lib.parsed(pose_json or "{}")
    except (ValueError, RecursionError) as exc:     # also an integer longer than Python reads
        raise ToolError(f"pose_json cannot be read as JSON: {exc}") from exc
    if not isinstance(pose, dict):
        raise ToolError(f"pose_json must map joint_id to a number, got {validate_lib.shown(pose)}")
    if twice:
        raise ToolError(f"pose_json: {twice[0]}")
    try:
        kin.check_pose(robot, pose)
    except ValueError as exc:
        raise ToolError(f"pose_json {exc}") from exc
    return pose


def _target(target_mm: str) -> tuple:
    try:
        return kin.parse_target(target_mm)
    except ValueError as exc:
        raise ToolError(f"target_mm {exc}") from exc


def _check_amounts(**amounts: float) -> None:
    for name, value in amounts.items():
        try:
            kin.check_amount(value)
        except ValueError as exc:
            raise ToolError(f"{name} {exc}") from exc


def _named(directory: str, entry_id: str, key: str) -> dict | None:
    """The record that was named, or None when none was."""
    if not entry_id:
        return None
    with _faults_told(directory):
        record = manifest_lib.load(directory, entry_id, key)
    if record is None:
        raise ToolError(f"no {key.removesuffix('_id')} '{entry_id}' in data/{directory}/")
    return record


@server.tool()
def list_robots() -> list:
    """Every robot record, summarised: id, kind, link and joint counts, which joints
    have no limits, and — importantly — whether `reach` can answer over it. Where
    `derivable` is false, `missing` and `detail` are what `reach` answers (ADR-0038);
    `hold` needs masses, torques and a supply voltage besides. A record that is not
    what its schema says has only its id and its `fault` here (ADR-0037)."""
    out = []
    for robot, fault in _read("robots", "robot_id", kin.READS["robot"]):
        if fault:
            out.append({"robot_id": robot["robot_id"], "fault": fault})
            continue
        unlimited = [j["joint_id"] for j in robot.get("joints", [])
                     if j.get("type") in ("revolute", "prismatic") and not j.get("limits")]
        lacking = kin.lacking_for_reach(robot)
        out.append({
            "robot_id": robot.get("robot_id"),
            "kind": robot.get("kind"),
            "make": robot.get("make"),
            "model": robot.get("model"),
            "base_link": robot.get("base_link"),
            "links": len(robot.get("links", [])),
            "joints": len(robot.get("joints", [])),
            "joints_without_limits": unlimited,
            "derivable": lacking is None,
            **({"missing": lacking.missing, "detail": lacking.detail} if lacking else {}),
        })
    return out


@server.tool()
def list_actuators() -> list:
    """Every actuator record. `capacity_derivable` is the field that matters:
    most datasheets publish stall torque and no continuous rating, and only the
    continuous figure may feed a capacity derivation (ADR-0004), once it has a source:
    a rating that cites `TODO(source)` is listed by its voltage and is none (ADR-0028).
    A record that is not what its schema says has only its id and its `fault` here
    (ADR-0037)."""
    out = []
    for act, fault in _read("actuators", "actuator_id",
                            ("stall_torque_nm", *kin.READS["actuator"])):
        if fault:
            out.append({"actuator_id": act["actuator_id"], "fault": fault})
            continue
        cont = act.get("continuous_torque_nm") or []
        stall = act.get("stall_torque_nm") or []
        out.append({
            "actuator_id": act.get("actuator_id"),
            "make": act.get("make"),
            "model": act.get("model"),
            "type": act.get("type"),
            "stall_torque_volts": [r.get("at_volts") for r in stall],
            "continuous_torque_volts": [r.get("at_volts") for r in cont],
            "capacity_derivable": any(
                not validate_lib.cites_placeholder(validate_lib.sourced(r, act)["source"])
                for r in cont),
            "note": act.get("note"),
        })
    return out


@server.tool()
def describe_robot(robot_id: str) -> dict:
    """The full robot record, verbatim. Nothing is resolved: a `part_id` and a
    `provenance_ref` are stored, not looked up (ADR-0006).

    `warnings` is no field of the record. It is there only when no pose can answer a
    question about this robot, and says why: a joint stands past a stop whatever is set, for
    example (ADR-0040)."""
    robot = _robot(robot_id)
    warnings = kin.contradictions(robot)
    return {**robot, "warnings": warnings} if warnings else robot


@server.tool()
def forward_kinematics(robot_id: str, pose_json: str = "") -> dict:
    """Where every link and the tool sit at a given pose.

    `pose_json` maps joint_id to a value — radians for revolute joints,
    millimetres for prismatic. A joint that is left out stands at zero, and a
    mimic joint where the joint it follows puts it. A pose the robot cannot take
    is refused, with the joint and what stops it (ADR-0029). All positions are
    relative to `base_link` and are never a world claim (ADR-0009)."""
    robot = _robot(robot_id)
    return kin.fk_verdict(robot, _pose(robot, pose_json))


@server.tool()
def reach(robot_id: str, target_mm: str = "", tolerance_mm: Number = 5.0,
          samples: Whole = 20000, seed: Whole = 0) -> dict:
    """Sampled reachability. `target_mm` is "X,Y,Z" relative to base_link;
    omit it for the sampled extent of the whole workspace.

    Only poses the robot can take are tried, and `caveats` names each joint for which
    a cable, or a joint following it, ended the search before its own limits did
    (ADR-0029).

    Read the verdict, not just its name. **"Reachable" is a claim and its
    negative is not** — a sampled workspace only ever proves the positive, so an
    unreached target returns `no-sample-reached-it` with the sample count, never
    "unreachable" (ADR-0013)."""
    samples, clamped = _clamp_samples(samples)
    target = _target(target_mm) if target_mm else None
    _check_amounts(tolerance_mm=tolerance_mm, samples=samples)
    verdict = kin.reach_verdict(_robot(robot_id), target, tolerance_mm, samples, seed)
    return dict(verdict, clamped=clamped) if clamped else verdict


@server.tool()
def hold(robot_id: str, pose_json: str = "", payload_g: Number = 0.0) -> dict:
    """Static gravity load per joint at a held pose, against continuous actuator
    torque. `pose_json` is read as in `forward_kinematics`, and a pose the robot
    cannot take is refused in the same way (ADR-0029).

    A joint that slides is not judged: a force holds it, and this works out torques
    only. The answer names it, and is `incomplete` unless a joint that turns is already
    overloaded (ADR-0025).

    The weight of a link or of the tool counts where its `center_of_mass_mm` puts it, and
    the payload at the tool point. A weight that nobody placed makes the answer
    `incomplete`. A motor also carries the joints that follow its own (`mimic`), and its
    row names them under `carries` (ADR-0031).

    The result is a **static upper bound**: efficiency, friction, backlash and
    acceleration are not modelled, so real capacity is lower (ADR-0004). The
    `bound` field says so and must not be dropped when summarising."""
    robot = _robot(robot_id)
    _check_amounts(payload_g=payload_g)
    return kin.hold_verdict(robot, _pose(robot, pose_json), payload_g)


@server.tool()
def can_it(robot_id: str, target_mm: str, payload_g: Number = 0.0,
           tolerance_mm: Number = 5.0, samples: Whole = 20000, seed: Whole = 0) -> dict:
    """Can this body put its tool there and hold that load?

    Four verdicts, and **none of them is an unqualified yes** (ADR-0015):
    `cannot` (a real claim — a static upper bound was exceeded, and real capacity
    is lower still), `within-static-bound` (the closest thing to yes, and not a
    guarantee), `unproven` (no sample reached it — not a negative), and
    `incomplete` (a named missing input).

    There is deliberately **no score**. An affordance float is a frequency
    estimate and no trials were run; rank on `margin_nm`, which has units."""
    samples, clamped = _clamp_samples(samples)
    target = _target(target_mm)
    _check_amounts(payload_g=payload_g, tolerance_mm=tolerance_mm, samples=samples)
    verdict = aff_lib.affordance(_robot(robot_id), target, payload_g,
                                 tolerance_mm, samples, seed)
    return dict(verdict, clamped=clamped) if clamped else verdict


@server.tool()
def bill_of_parts(robot_id: str, assembly_id: str = "", harness_id: str = "",
                  as_project: bool = False) -> dict:
    """What the robot is made of, in OpenBuildCore's own vocabulary, so
    `what-can-i-build` answers about it without translation (ADR-0006).

    Note `designed`: links that are OpenDesignCore artifact hashes are reported
    separately and NOT as `make` requirements, because ClawBot holds the hash and
    not the bounding box. Judge those with OBC's `can-print --from-sidecar`.

    `as_project=True` is the fabrication-bound path and is **gated on a PD-5 policy
    declaration** (ADR-0019). An undeclared record refuses, because emitting it
    would make the `none` declaration on the author's behalf at the far end. A link
    or a joint that cites `TODO(source)` refuses as well, because somebody would
    print the placeholder (ADR-0028).

    The plain bill of parts needs no declaration. There a size that is still a
    placeholder is marked `size_is_placeholder`, and `warnings` gives the reason not
    to print from the list. It also names a joint that stands past a stop whatever is
    set: the parts are right, and no question about where this robot stands has an
    answer (ADR-0040).

    A record with a fault gets no list in either form: `verdict` is then `refused`, and
    `refusals` names every fault (ADR-0036).

    An assembly or a harness has to be recorded for this robot."""
    robot = _robot(robot_id)
    assembly = _named("assemblies", assembly_id, "assembly_id")
    harness = _named("harnesses", harness_id, "harness_id")
    try:
        manifest_lib.check_same_robot(robot, assembly, harness)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    try:
        built = manifest_lib.build_manifest(robot, assembly, harness)
    except manifest_lib.FaultyRecord as exc:
        return {"verdict": "refused", "refusals": exc.faults, "detail": manifest_lib.NO_LIST}
    if not as_project:
        return built
    try:
        notes = manifest_lib.check_project(robot)
    except manifest_lib.ProjectRefusal as exc:
        return {"verdict": "refused", "manifest": built, "detail": str(exc),
                "note": ("the plain bill of parts is in `manifest` and is ungated; "
                         "what is refused is the fabrication-bound document")}
    return {
        "verdict": "emitted",
        "manifest": built,
        "openbuildcore_project": manifest_lib.as_project(robot, built),
        "policy_notes": notes,
        "declaration_travels_as": (
            "`policy_categories`, machine-readable, as of 2026-08-23. Its "
            "taxonomy_version does not travel: BINGO pins an id's meaning by freezing "
            "the category list hash into the job at order time, so there is no "
            "asset-level field for it (ADR-0022)"),
    }


@server.tool()
def export_urdf(robot_id: str) -> dict:
    """URDF for a robot, or the reasons it cannot be expressed as one.

    Export is **partial by construction**: URDF has no way to say "unknown" for a
    limit, and `urdfdom` refuses a revolute joint without one. So a record honest
    about what nobody sourced has no valid URDF, and this returns the offending
    joints rather than emitting a zero (ADR-0007). Links and joints that are no
    tree are refused too (ADR-0008), and so is a record that is not what its schema
    says (ADR-0034). Provenance never survives the
    conversion — the format has nowhere to record where a limit came from.

    A weight is left out, because URDF wants an inertia beside it and a record has
    none. `weights_left_out` names the parts concerned. A simulator may put in numbers
    of its own for them, or leave out the link, so weight and inertia have to be added
    before a simulation (ADR-0033).

    The tool becomes a link of its own, because URDF has no word for one: its name is
    the `tool_id`, or `tool`, and it is fixed at the tool's offset to the link that
    carries it. Refused where a link has that name already, or where the robot has
    several ends and its record does not say which one carries the tool (ADR-0035).

    A joint that turns without stops needs no `<limit>` and gets one where the record has
    both its torque and its speed. One of the two alone the format does not take:
    `limits_left_out` names it (ADR-0035)."""
    robot = _robot(robot_id)
    xml, refusals = urdf_lib.export_urdf(robot)
    if refusals:
        return {"verdict": "refused", "refusals": refusals, "detail": urdf_lib.REFUSED}
    return {"verdict": "exported", "urdf": xml,
            "weights_left_out": urdf_lib.weights_left_out(robot),
            "limits_left_out": urdf_lib.limits_left_out(robot),
            "lost": "provenance: URDF cannot record where a joint limit came from"}


@server.tool()
def validate() -> dict:
    """Check every record: citations, radian ranges, tree structure, mimic
    cycles, voltage indexing, and cross-file references.

    **Reads only.** There is no tool that repairs what this finds: a write to
    `data/` is a person's judgement about physical hardware, and an agent quietly
    filling in a joint limit is the precise failure this repo exists to prevent
    (ADR-0016)."""
    report = validate_lib.Report()
    validate_lib.check_data(ROOT / "data", report)
    return {
        "valid": not report.failures,
        "failures": report.failures,
        "warnings": report.warnings,
        "todo_source_placeholders": report.todo_sources,
        "note": ("warnings do not block. An unknown joint limit is the honest state "
                 "this repo is built around, not an error (ADR-0003)."),
    }


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
