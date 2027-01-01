#!/usr/bin/env python3
"""Forward kinematics, sampled reachability, and static capacity.

    python scripts/kinematics.py fk    <robot_id> [--pose j1=0.5,j2=-0.2]
    python scripts/kinematics.py reach <robot_id> [--target X,Y,Z] [--samples N] [--seed S]
    python scripts/kinematics.py hold  <robot_id> --pose j1=0.5 [--payload-g N]

Three answers, and the same discipline behind all of them: **the assumptions that
make an answer true travel inside the answer**, never in documentation
(inherited invariant #4).

* **fk** composes each joint's transform down the tree. Lynch and Park teach this
  via the product of exponentials; for a branching tree, composing homogeneous
  transforms is the same result regrouped, and it is what URDF's own semantics
  define. See `Knowledge/sources/forward-kinematics.md`.
* **reach** samples the joint space (ADR-0013). "Reachable" is a claim — a sample
  got there. **"Not reachable" is not a claim** — it means no sample landed
  within tolerance in N draws, and N travels in the verdict.
* **hold** derives static gravity load per joint from `continuous_torque_nm`, and
  is an upper bound because efficiency, friction and acceleration are not
  modelled (ADR-0004). The word "upper bound" travels with the number. A joint that
  slides is named and not judged: a force holds it, and this works out torques.

Any missing input makes the answer `incomplete` and **names what is missing** —
never a default that lets the computation proceed. So does a record that is not what
its schema says, or that cannot be read (ADR-0034). A question that cannot be used
as asked, such as a target with two numbers, or a pose that names a joint this
robot does not have or puts one past where it stops (ADR-0029), is refused with the
reason before anything is computed. Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path

import validate   # the citation gate lives there; ADR-0028 reuses it

ROOT = Path(__file__).resolve().parent.parent
G = 9.80665                     # m/s^2, standard gravity
MM_PER_M = 1000.0
UNDETERMINED = {"floating", "planar"}

# What an answer reads of each kind of record. A fault elsewhere, such as a note that is a
# number, changes no answer, and `validate.py` names it.
READS = {"robot": ("base_link", "links", "joints", "tool", "source"),
         "harness": ("routing", "channels", "power", "source"),
         "actuator": ("continuous_torque_nm", "gearbox", "source")}


# ------------------------------------------------------------------ 4x4 transforms

IDENTITY = ((1.0, 0, 0, 0), (0, 1.0, 0, 0), (0, 0, 1.0, 0), (0, 0, 0, 1.0))


def mul(a, b):
    return tuple(
        tuple(sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4))
        for i in range(4)
    )


def translation(x, y, z):
    return ((1.0, 0, 0, x), (0, 1.0, 0, y), (0, 0, 1.0, z), (0, 0, 0, 1.0))


def rpy_matrix(r, p, y):
    """Fixed-axis roll-pitch-yaw applied in X, Y, Z order — REP-103 and URDF."""
    cr, sr, cp, sp, cy, sy = (math.cos(r), math.sin(r), math.cos(p),
                              math.sin(p), math.cos(y), math.sin(y))
    return (
        (cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr, 0.0),
        (sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr, 0.0),
        (-sp,     cp * sr,                cp * cr,                0.0),
        (0.0, 0.0, 0.0, 1.0),
    )


def axis_rotation(axis, angle):
    """Rodrigues. The axis is normalised here; one of length zero stops in `joint_transform`."""
    x, y, z = axis
    n = math.sqrt(x * x + y * y + z * z)
    x, y, z = x / n, y / n, z / n
    c, s, t = math.cos(angle), math.sin(angle), 1 - math.cos(angle)
    return (
        (t * x * x + c,     t * x * y - s * z, t * x * z + s * y, 0.0),
        (t * x * y + s * z, t * y * y + c,     t * y * z - s * x, 0.0),
        (t * x * z - s * y, t * y * z + s * x, t * z * z + c,     0.0),
        (0.0, 0.0, 0.0, 1.0),
    )


def origin_matrix(origin: dict):
    origin = origin or {}
    xyz = origin.get("xyz_mm") or {}
    rpy = origin.get("rpy_rad") or {}
    return mul(
        translation(xyz.get("x", 0.0), xyz.get("y", 0.0), xyz.get("z", 0.0)),
        rpy_matrix(rpy.get("r", 0.0), rpy.get("p", 0.0), rpy.get("y", 0.0)),
    )


def position(matrix):
    return (matrix[0][3], matrix[1][3], matrix[2][3])


def distance(a, b):
    # strict: a point that is short of an axis is an error, not a nearer point
    return math.sqrt(sum((p - q) ** 2 for p, q in zip(a, b, strict=True)))


# ------------------------------------------------------------------------- model

class Incomplete(Exception):
    """The one honest failure. Carries what is missing, never a default."""

    def __init__(self, missing: str, detail: str):
        super().__init__(f"{missing}: {detail}")
        self.missing = missing
        self.detail = detail


def load_robot(robot_id: str) -> dict:
    try:
        found = validate.the_one(ROOT / "data" / "robots", "robot_id", robot_id)
    except validate.Unclear as exc:
        raise SystemExit(str(exc)) from None
    if found is None:
        raise SystemExit(f"no robot '{robot_id}' in data/robots/")
    return found[1]


def checked(kind: str, file: str, record: dict) -> dict:
    """The record, once it is what its schema says (ADR-0034)."""
    fault = validate.first_fault(record, kind, READS[kind])
    if fault:
        raise Incomplete(f"{kind} record {file}", str(fault))
    return record


def load_actuator(actuator_id: str) -> dict | None:
    try:
        found = validate.the_one(ROOT / "data" / "actuators", "actuator_id", actuator_id)
    except validate.Unclear as exc:
        raise Incomplete(f"actuator record {exc.file}", exc.why) from None
    return checked("actuator", *found) if found else None


def harnesses(robot_id: str) -> list[tuple]:
    """(file, record) for every harness record of this robot. It can have several, so a file
    that does not say whose it is may be one more."""
    found, nameless = validate.named(ROOT / "data" / "harnesses", "robot_id")
    found = [(file, checked("harness", file, record)) for file, record in found
             if record["robot_id"] == robot_id]
    if nameless:
        name, why = nameless[0]
        raise Incomplete(f"harness record {name}",
                         f"{why}. Whose cables it describes is unknown, and they may be this "
                         f"robot's (ADR-0034)")
    return found


def joint_index(robot: dict) -> dict:
    return {j["joint_id"]: j for j in robot.get("joints", [])}


def free_joints(robot: dict) -> list[dict]:
    """Joints a caller may set. A mimic follows another and is not free (ADR-0008)."""
    return [j for j in robot.get("joints", [])
            if j.get("type") not in ("fixed",) and not j.get("mimic")]


def followers(robot: dict) -> dict:
    """mimic joint_id -> (joint_id it follows, times, plus), through any chain (ADR-0008)."""
    joints, found = joint_index(robot), {}
    for jid in joints:
        lead, times, plus = jid, 1, 0
        for _ in joints:
            mimic = joints[lead].get("mimic")
            if not mimic:
                break
            plus += times * mimic.get("offset", 0)
            times *= mimic.get("multiplier", 1)
            lead = mimic.get("joint")
            if lead not in joints:
                raise Incomplete(f"joint '{lead}'", f"joint '{jid}' follows it, and the "
                                 f"record has no joint of that name (ADR-0008)")
        else:
            raise Incomplete(f"joint '{jid}'", "is set by a loop of joints that follow "
                             "each other, so no value places it (ADR-0008)")
        if lead != jid:
            found[jid] = (lead, times, plus)
    return found


def resolve_pose(robot: dict, pose: dict) -> dict:
    """Where every joint stands. One that is left out stands at 0, and a mimic joint
    where the joint it follows puts it, also when that one was left out."""
    follows = followers(robot)
    stands = {jid: pose.get(jid, 0.0) for jid in joint_index(robot) if jid not in follows}
    for jid, (lead, times, plus) in follows.items():
        stands[jid] = stands.get(lead, 0.0) * times + plus
    return stands


def routing(robot_id: str) -> list[dict] | None:
    """The cable runs in every harness record of this robot, each with the source that
    answers for it. None: it has no record."""
    found = harnesses(robot_id)
    return [validate.sourced(run, record) for _, record in found
            for run in record.get("routing") or []] if found else None


def cables(robot_id: str) -> list[tuple]:
    """(run_id, joint_id, travel_limit) for each joint a cable may stop (ADR-0012).

    The limit is None where a cable crosses a joint and nobody has said how far it
    lets that joint go. "All the way" on a placeholder has not said it (ADR-0028)."""
    found = []
    for run in routing(robot_id) or []:
        limits = [validate.sourced(limit, run) for limit in run.get("travel_limit") or []]
        found += [(run["run_id"], limit["joint_id"], limit) for limit in limits]
        found += [(run["run_id"], jid, None) for jid in validate.unsaid_joints(run)]
    return found


def travel(robot: dict) -> dict:
    """joint_id -> [(lower, what stops it), (upper, what stops it)] for each free joint.

    The tightest of three claims: the joint's own limits, a cable across it, and both of
    these for every joint that follows it, seen from the joint that is set. The travel of
    the actuator, which ADR-0012 counts too, is not among them yet (ADR-0029)."""
    joints, follows = joint_index(robot), followers(robot)
    runs = cables(robot.get("robot_id"))
    span = {j["joint_id"]: [(-math.inf, ""), (math.inf, "")] for j in free_joints(robot)}
    # A joint's own stops count first, wherever the record lists it. A follower with the
    # same ones, like the second finger of a gripper, is then not what stopped it.
    for jid in [*span, *follows]:
        lead, times, plus = follows.get(jid, (jid, 1, 0))
        if lead not in span or not times:
            continue
        jtype = joints[jid].get("type")
        claims = [(validate.bounds(joints[jid].get("limits"), jtype),
                   f"the limit of joint '{jid}'")]
        claims += [(validate.bounds(limit, jtype), f"cable run '{run}' across joint '{jid}'")
                   for run, crossed, limit in runs if crossed == jid]
        for ends, what in claims:
            for side, end in enumerate(ends if times > 0 else ends[::-1]):
                if end is None:
                    continue
                here = (end - plus) / times or 0.0      # a mirrored 0 is not -0
                tighter = here - span[lead][0][0] if side == 0 else span[lead][1][0] - here
                if tighter > 1e-9:                      # by more than the rounding
                    span[lead][side] = (here, what)
    return span


def pose_caveats(robot: dict) -> list[str]:
    """What a pose was not checked against, because nobody has said it."""
    unknown = [f"'{j['joint_id']}'" for j in robot.get("joints", [])
               if j.get("type") in ("revolute", "prismatic")
               and None in validate.bounds(j.get("limits"), j["type"])]
    said = [f"limits unknown for joint {', '.join(unknown)}: an answer here does not say "
            f"that the robot can take this pose (ADR-0003)"] if unknown else []
    return said + [harness_status(robot)]


def joint_transform(joint: dict, value: float):
    jtype = joint.get("type")
    origin = origin_matrix(joint.get("origin"))
    if jtype == "fixed":
        return origin
    if jtype in UNDETERMINED:
        raise Incomplete(
            f"joint '{joint['joint_id']}'",
            f"type '{jtype}' has no value determined by the mechanism — its pose "
            f"comes from a localization stack, which this repo does not model (ADR-0009)",
        )
    if jtype not in validate.NEEDS_AXIS:
        raise Incomplete(f"joint '{joint['joint_id']}'", f"unknown type '{jtype}'")
    vec = validate.axis_of(joint)
    if vec is None:
        raise Incomplete(
            f"joint '{joint['joint_id']}'",
            f"type '{jtype}' and no axis, or one of length zero: nobody has said which way it "
            f"moves (ADR-0007)",
        )
    if jtype == "prismatic":
        n = math.sqrt(sum(c * c for c in vec))
        return mul(origin, translation(*(c / n * value for c in vec)))
    return mul(origin, axis_rotation(vec, value))


def refuse_faulty_record(robot: dict) -> None:
    """ADR-0034. No answer over a record that is not what its schema says, over a number that has
    no source, or over a name that two parts share. A joint without an origin would sit at 0, an
    offset under another name would count as none, and of two links with one name only one would
    weigh anything.

    A cable can stop any joint, so the harness records have to be readable too. And a joint that
    never moves and stands past a stop contradicts its own record in every pose (ADR-0039), and
    where one stands that follows others by a factor too large or too small cannot be worked out
    (ADR-0040)."""
    fault = validate.first_fault(robot, "robot", READS["robot"])
    if fault:
        raise Incomplete(fault.entry or fault.path, fault.words)
    shared = validate.doubles(robot)
    if shared:
        word, name = shared[0]
        raise Incomplete(f"which {word} '{name}' is meant",
                         f"more than one {word} has this name, and nothing but its name says "
                         f"which {word} is meant (ADR-0008)")
    harnesses(robot.get("robot_id"))
    for jid, words in [*validate.unworkable(robot), *validate.past_a_stop(robot),
                       *past_a_cable(robot)]:
        raise Incomplete(f"joint '{jid}'", words)


def past_a_cable(robot: dict) -> list[tuple[str, str]]:
    """The joints that never move and stand past what a cable leaves them (ADR-0039)."""
    return validate.past_a_stop(robot, [(jid, limit, f"cable run '{run}'")
                                        for run, jid, limit in cables(robot.get("robot_id"))])


def contradictions(robot: dict) -> list[str]:
    """What no pose mends in a robot whose joints can be read, each in words: a joint that stands
    past a stop whatever is set, or one that follows others by a factor that nothing can be worked
    out with. For the description of a robot and the list of its parts, which are right all the
    same (ADR-0040). What keeps the joints from being read comes first, and the check names it."""
    if validate.first_fault(robot, "robot", ("joints",)) or validate.doubles(robot):
        return []
    found = [f"joint '{jid}' {words}"
             for jid, words in [*validate.unworkable(robot), *validate.past_a_stop(robot)]]
    try:
        found += [f"joint '{jid}' {words}" for jid, words in past_a_cable(robot)]
    except Incomplete as exc:
        found.append(f"whether a cable leaves every joint its place is unknown: {exc}")
    return found


def refuse_on_placeholder(robot: dict, *scopes: str) -> None:
    """ADR-0028. The template promised this and nothing delivered it.

    Until `data/` held a robot, no derivation had ever run over a record with
    placeholders in it - so `fk` returning a tool position of 2.0 mm, the sum
    of two `z: 1` stand-ins formatted exactly like a fact, went unnoticed.
    """
    found = validate.consumed_placeholders(robot, scopes)
    if found:
        raise Incomplete(", ".join(found), validate.placeholder_detail(found))


def forward_kinematics(robot: dict, pose: dict) -> dict:
    """link_id -> 4x4 pose in the base frame. Every frame here is base-relative.

    Each joint places one link. One that leads to a link with a place already closes a
    loop, and leaving that joint out would answer for a robot nobody described. So would
    leaving out a link that no joint leads to, or placing one that the record does not have."""
    refuse_on_placeholder(robot, "joints", "mimic")
    pose = resolve_pose(robot, pose)
    links = {link["link_id"] for link in robot.get("links", [])}
    if robot["base_link"] not in links:
        raise Incomplete(f"link '{robot['base_link']}'", "base_link names it, and the record "
                         "has no link of that name (ADR-0008)")
    frames, waiting = {robot["base_link"]: IDENTITY}, robot.get("joints", [])
    while ready := [j for j in waiting if j.get("parent") in frames]:
        waiting = [j for j in waiting if j.get("parent") not in frames]
        for joint in ready:
            jid, child = joint["joint_id"], joint.get("child")
            if child in frames:
                raise Incomplete(f"joint '{jid}'", f"leads to link '{child}', which already "
                                 f"has its place, so the joints form a loop, not a tree "
                                 f"(ADR-0008)")
            if child not in links:
                raise Incomplete(f"link '{child}'", f"joint '{jid}' leads to it, and the "
                                 f"record has no link of that name (ADR-0008)")
            frames[child] = mul(frames[joint["parent"]],
                                joint_transform(joint, pose.get(jid, 0.0)))
    named = [link["link_id"] for link in robot.get("links", [])]
    named += [link for joint in waiting for link in (joint.get("parent"), joint.get("child"))]
    loose = [f"link '{link}'" for link in dict.fromkeys(named) if link not in frames]
    if loose:
        raise Incomplete(
            f"a chain of joints from '{robot['base_link']}' to {', '.join(loose)}",
            "nothing says where this stands, or what belongs in between. Every link "
            "hangs on base_link, directly or through others (ADR-0008)")
    return frames


def tool_matrix(robot: dict, frames: dict):
    """The flange pose with the tool offset applied — the frame ADR-0003 insists on —
    and the link that carries it (`validate.tool_carrier`)."""
    carrier, lacking = validate.tool_carrier(robot, frames)
    if lacking:
        raise Incomplete(*lacking)
    return mul(frames[carrier], origin_matrix((robot.get("tool") or {}).get("offset"))), carrier


def tool_offset_description(robot: dict) -> str:
    tool = robot.get("tool")
    if tool is None:
        return "none declared (null is a declaration, not an omission)"
    xyz = (tool.get("offset") or {}).get("xyz_mm") or {}
    link = tool.get("attached_to")
    return (f"tool '{tool.get('tool_id', 'unnamed')}' at "
            f"({xyz.get('x', 0)}, {xyz.get('y', 0)}, {xyz.get('z', 0)}) mm"
            + (f" from link '{link}'" if link else ""))


def fk_verdict(robot: dict, pose: dict) -> dict:
    """Where every link and the tool sit, or what is missing to say so."""
    try:
        refuse_faulty_record(robot)
        refuse_on_placeholder(robot, "joints", "mimic", "tool")
        frames = forward_kinematics(robot, pose)
        tool_mat, _ = tool_matrix(robot, frames)
    except Incomplete as exc:
        return {"verdict": "incomplete", "missing": exc.missing, "detail": exc.detail}
    return {
        "relative_to": robot["base_link"],
        "tool_offset": tool_offset_description(robot),
        "links_mm": {lid: [round(c, 4) for c in position(m)]
                     for lid, m in sorted(frames.items())},
        "tool_mm": [round(c, 4) for c in position(tool_mat)],
        "caveats": pose_caveats(robot),
    }


# -------------------------------------------------------------------- reachability

def one_turn(lo: float, hi: float) -> tuple:
    """What lies between two stops, but at most one whole turn: the one around 0, or the
    nearest to it that they allow."""
    if hi - lo <= 2 * math.pi:
        return lo, hi
    lo = max(lo, -math.pi)
    return (lo, lo + 2 * math.pi) if lo + 2 * math.pi < hi else (hi - 2 * math.pi, hi)


def sample_ranges(robot: dict) -> list[tuple]:
    """(joint, lower, upper) for every free joint. Unknown limits stop the computation."""
    for joint in robot.get("joints", []):
        jtype, jid = joint.get("type"), joint["joint_id"]
        if jtype in UNDETERMINED:
            raise Incomplete(
                f"joint '{jid}'",
                f"type '{jtype}' is not bounded by the mechanism (ADR-0009)")
        if jtype in ("fixed", "continuous"):
            continue
        limits = joint.get("limits")
        if not limits:
            raise Incomplete(
                f"joint '{jid}'",
                "no limits. UNKNOWN is never unlimited — assuming full travel would "
                "claim points the mechanism cannot reach (ADR-0003)")
        if validate.cites_placeholder(limits.get("source")):
            name = f"the limits of joint '{jid}'"
            raise Incomplete(name, validate.placeholder_detail([name]))
        if None in validate.bounds(limits, jtype):
            wrong = validate.misplaced(limits, jtype)
            raise Incomplete(f"joint '{jid}'", "limits are present but incomplete" + (
                f": {validate.misplaced_detail(wrong, jtype)}" if wrong else ""))

    ranges, span = [], travel(robot)
    leaders = {lead for lead, _, _ in followers(robot).values()}
    for joint in free_joints(robot):
        jid = joint["joint_id"]
        (lo, low_by), (hi, high_by) = span[jid]
        if lo > hi:
            raise Incomplete(f"joint '{jid}'",
                             f"{low_by} and {high_by} leave it no place to stand")
        # One turn is every way a joint can point. A second one puts the joints that
        # follow it somewhere else, so a joint with followers is tried from stop to stop.
        if joint.get("type") == "continuous" and (jid not in leaders or hi - lo == math.inf):
            lo, hi = one_turn(lo, hi)
        ranges.append((joint, lo, hi))
    return ranges


def ranges_to_try(robot: dict) -> list[tuple]:
    """`sample_ranges`, once nothing else is lacking that an answer about reach needs: a source
    for each part it reads, and a place for every link and for the tool. None of that depends on
    the pose, so one pose shows it."""
    refuse_on_placeholder(robot, "joints", "mimic", "tool")
    ranges = sample_ranges(robot)
    tool_matrix(robot, forward_kinematics(robot, {}))
    return ranges


def sample_workspace(robot: dict, samples: int, seed: int) -> list[tuple]:
    """Deterministic given (robot, samples, seed) — ADR-0013."""
    ranges = ranges_to_try(robot)
    rng = random.Random(seed)
    points = []

    # Limit extremes first: a uniform draw reaches a corner of an n-joint space
    # with probability approaching zero, and the interesting reach is at the limits.
    # A joint past the last corner stands as near to 0 as it can.
    corners = [{j["joint_id"]: min(max(0.0, lo), hi) for j, lo, hi in ranges}]
    for joint, lo, hi in ranges:
        corners = [dict(c, **{joint["joint_id"]: v}) for c in corners for v in (lo, hi)]
        if len(corners) > 4096:               # 12 joints of corners is already plenty
            corners = corners[:4096]
            break

    for pose in corners:
        frames = forward_kinematics(robot, pose)
        points.append((position(tool_matrix(robot, frames)[0]), pose))

    for _ in range(samples):
        pose = {j["joint_id"]: rng.uniform(lo, hi) for j, lo, hi in ranges}
        frames = forward_kinematics(robot, pose)
        points.append((position(tool_matrix(robot, frames)[0]), pose))

    return points


def harness_status(robot: dict) -> str:
    """ADR-0012: an unchecked cable run makes reach over-claim, and must say so."""
    robot_id, joints = robot.get("robot_id"), joint_index(robot)
    never = validate.still(robot.get("joints", []))         # a cable stops nothing there
    runs = routing(robot_id)
    if runs is None:
        return "no harness record: cable routing unknown, so travel may be narrower"
    if not any(run.get("crosses") or run.get("travel_limit") for run in runs):
        return "harness declares no runs crossing joints"
    unsaid = [f"'{run}' across joint '{jid}'" for run, jid, limit in cables(robot_id)
              if jid not in never
              and None in validate.bounds(limit, joints.get(jid, {}).get("type"))]
    if unsaid:
        return (f"cable run {', '.join(unsaid)}: nobody has said how far the cable lets "
                f"the joint go, so this over-claims")
    return "harness checked: every run crossing a joint that moves declares its travel"


def narrowed(robot: dict) -> list[str]:
    """Where `reach` stopped at something other than a joint's own limit (ADR-0012)."""
    span, said = travel(robot), []
    for joint, *tried in sample_ranges(robot):
        jid = joint["joint_id"]
        for side, end, (stop, what) in zip(("from", "up to"), tried, span[jid]):
            if end == stop and what != f"the limit of joint '{jid}'":
                said.append(f"joint '{jid}' was tried only {side} {end:.6g}: {what} "
                            f"stops it there")
    return said


def lacking_for_reach(robot: dict) -> Incomplete | None:
    """What keeps `reach_verdict` from an answer over this record, or None where nothing does. It
    runs the same checks and tries no pose, so a list can afford it (ADR-0038)."""
    try:
        refuse_faulty_record(robot)
        ranges_to_try(robot)
    except Incomplete as exc:
        return exc
    return None


def reach_verdict(robot: dict, target, tolerance_mm: float,
                  samples: int, seed: int) -> dict:
    """Every assumption that makes this true is in the returned value."""
    base = {"robot_id": robot.get("robot_id")}
    try:
        refuse_faulty_record(robot)
        base.update({
            "relative_to": robot["base_link"],
            "frame_note": ("all coordinates are relative to base_link; this is never a "
                           "world claim, because this repo has no source for where the "
                           "base is (ADR-0009)"),
            "tool_offset": tool_offset_description(robot),
        })
        points = sample_workspace(robot, samples, seed)
    except Incomplete as exc:
        return dict(base, verdict="incomplete", missing=exc.missing, detail=exc.detail)

    base.update({
        "samples": len(points),
        "random_samples": samples,
        "seed": seed,
        "caveats": [
            "joint-limit result, NOT a collision result: self-collision is not "
            "modelled, so this over-claims (ADR-0003)",
            harness_status(robot),
            *narrowed(robot),
        ],
    })

    if target is None:
        xs = [p[0][0] for p in points]
        ys = [p[0][1] for p in points]
        zs = [p[0][2] for p in points]
        return dict(base, verdict="sampled", sampled_extent_mm={
            "x": [min(xs), max(xs)], "y": [min(ys), max(ys)], "z": [min(zs), max(zs)]},
            extent_note=("the extent of points SAMPLED, not the boundary of the "
                         "workspace. A sampled set is inner-bounded: it under-claims "
                         "by an unknown amount and is not a reach figure (ADR-0013)"))

    best, best_pose = min(((distance(p, target), pose) for p, pose in points),
                          key=lambda t: t[0])
    if best <= tolerance_mm:
        return dict(base, verdict="reachable", target_mm=list(target),
                    tolerance_mm=tolerance_mm, nearest_sample_mm=round(best, 4),
                    pose={k: round(v, 6) for k, v in sorted(best_pose.items())})
    return dict(
        base, verdict="no-sample-reached-it", target_mm=list(target),
        tolerance_mm=tolerance_mm, nearest_sample_mm=round(best, 4),
        detail=(f"no sample came within {tolerance_mm} mm in {len(points)} samples. "
                f"This is NOT a claim that the point is unreachable — a sampled "
                f"workspace only ever proves the positive (ADR-0013). Raise --samples "
                f"or --tolerance to test harder."))


# ---------------------------------------------------------------- static capacity

def supply_volts(robot_id: str) -> float | None:
    """From the harness, because the supply voltage is a fact about the built machine
    and the actuator's datasheet cannot know it (ADR-0014). A placeholder is none.

    Every harness record of the robot that gives a voltage or drives a joint counts, and
    `Incomplete` is raised when they do not agree: taking the first of them is the invisible
    choice ADR-0014 removes. One voltage has to serve every joint. Which record drives
    which joint is not looked at."""
    said = {}
    for name, record in harnesses(robot_id):
        power = validate.sourced(record.get("power") or {}, record)
        volts = power.get("supply_volts")
        if volts is not None or record.get("channels"):
            said[name] = None if validate.cites_placeholder(power["source"]) else volts
    given = list(said.values())
    if any(volts != given[0] for volts in given):
        each = ", ".join(f"{name} gives {'none with a source' if volts is None else f'{volts} V'}"
                         for name, volts in said.items())
        raise Incomplete(
            "harness supply voltage",
            f"the harness records of this robot do not agree on one supply voltage for all "
            f"its joints: {each}. Taking one of them would be an invisible choice, and a "
            f"torque figure is true only at its own voltage (ADR-0014).")
    return given[0] if given else None


def joint_capacity_nm(joint: dict, volts: float | None,
                      conflict: Incomplete | None = None) -> float:
    """The lesser of what the motor sustains and what the joint is allowed to produce."""
    jid = joint["joint_id"]
    available, unsourced = [], []

    limits = joint.get("limits") or {}
    if limits.get("effort_nm"):
        available.append(limits["effort_nm"])
        if validate.cites_placeholder(limits.get("source")):
            unsourced.append(f"the limits of joint '{jid}'")

    aid = joint.get("actuator_id")
    if aid:
        actuator = load_actuator(aid)
        if actuator is None:
            raise Incomplete(f"joint '{jid}'",
                             f"actuator '{aid}' is not in data/actuators/")
        rows = actuator.get("continuous_torque_nm")
        if not rows:
            raise Incomplete(
                f"actuator '{aid}'",
                "no continuous_torque_nm. Most datasheets publish stall torque and "
                "nothing else — including good ones. Stall may not feed a capacity "
                "derivation (ADR-0004), and a fraction of it is a guess.")
        if volts is None:
            raise conflict or Incomplete(
                "harness supply voltage",
                f"actuator '{aid}' publishes continuous torque at "
                f"{', '.join(str(r['at_volts']) for r in rows)} V and no harness "
                f"declares power.supply_volts for this robot with a source behind it: "
                f"{validate.PLACEHOLDER} is none (ADR-0028). Picking a row would be "
                f"an invisible choice, and picking the lowest 'to be safe' "
                f"under-reports capacity (ADR-0014).")
        match = [r for r in rows if abs(r["at_volts"] - volts) < 1e-9]
        if not match:
            raise Incomplete(
                f"actuator '{aid}' at {volts} V",
                f"published rows are at {', '.join(str(r['at_volts']) for r in rows)} V. "
                f"Interpolation is refused: torque against voltage is approximately "
                f"linear and 'approximately' is an unsourced model whose output would "
                f"be indistinguishable from a datasheet value (ADR-0014).")
        row = validate.sourced(match[0], actuator)
        available.append(row["value"] * (joint.get("gear_ratio") or 1))
        if validate.cites_placeholder(row["source"]):
            unsourced.append(f"actuator '{aid}' at {volts} V")

    if unsourced:
        raise Incomplete(", ".join(unsourced), validate.placeholder_detail(unsourced))
    if not available:
        raise Incomplete(f"joint '{jid}'",
                         "no actuator_id and no limits.effort_nm — nothing to derive from")
    return min(available)


def descendants(robot: dict, link_id: str) -> set:
    out, frontier = set(), [link_id]
    children = {}
    for j in robot.get("joints", []):
        children.setdefault(j["parent"], []).append(j["child"])
    while frontier:
        node = frontier.pop()
        for child in children.get(node, []):
            if child not in out:
                out.add(child)
                frontier.append(child)
    return out


def weight_at(part: dict, frame):
    """Where a part's weight sits, seen from the base. None when nobody said (ADR-0031)."""
    at = validate.center_of_mass(part)
    return None if at is None else position(mul(frame, translation(*(at[k] for k in "xyz"))))


def gravity_work(robot: dict, frames: dict, joint: dict, masses: list, gravity) -> float:
    """What gravity does while a joint moves a little: per radian in N.m, which is the
    torque, and per millimetre for a joint that slides. So the multiplier between two coupled
    joints turns the one into the other. Weights on the two sides of a joint pull against
    each other, so the sign stays until all are added."""
    child_frame = frames[joint["child"]]
    pivot = position(child_frame)
    below = descendants(robot, joint["child"]) | {joint["child"]}

    # The joint axis is declared in the CHILD frame; rotate it into the base
    # frame, where gravity is expressed.
    local = joint.get("axis") or {}
    axis = tuple(sum(child_frame[i][k] * local.get("xyz"[k], 0.0) for k in range(3))
                 for i in range(3))
    norm = math.sqrt(sum(c * c for c in axis)) or 1.0
    axis = tuple(c / norm for c in axis)

    # Anything NOT below this joint is carried by the structure above it and does not load it.
    work = 0.0
    for lid, point, mass_g in masses:
        if lid not in below:
            continue
        force = tuple(c * (mass_g / 1000.0) * G for c in gravity)           # newtons
        if joint["type"] == "prismatic":
            work += sum(axis[i] * force[i] for i in range(3)) / MM_PER_M
            continue
        r = tuple((point[i] - pivot[i]) / MM_PER_M for i in range(3))       # metres
        cross = (r[1] * force[2] - r[2] * force[1],
                 r[2] * force[0] - r[0] * force[2],
                 r[0] * force[1] - r[1] * force[0])
        work += sum(axis[i] * cross[i] for i in range(3))                   # n . (r x F)
    return work


def hold_verdict(robot: dict, pose: dict, payload_g: float) -> dict:
    """Static gravity load per joint. An upper bound, and it says so (ADR-0004)."""
    try:
        refuse_faulty_record(robot)
    except Incomplete as exc:
        return {"robot_id": robot.get("robot_id"), "verdict": "incomplete",
                "missing": exc.missing, "detail": exc.detail}
    conflict = None
    try:
        volts = supply_volts(robot.get("robot_id"))
    except Incomplete as exc:
        volts, conflict = None, exc        # said by the first joint that needs a voltage
    base = {
        "robot_id": robot.get("robot_id"),
        "relative_to": robot["base_link"],
        "pose": {k: round(v, 6) for k, v in sorted(pose.items())},
        "payload_g": payload_g,
        "supply_volts": volts,
    }

    if any(j.get("type") in UNDETERMINED for j in robot.get("joints", [])):
        return dict(base, verdict="incomplete", missing="base orientation",
                    detail=("this robot has a floating or planar joint, so gravity "
                            "direction is a function of a base pose with no source "
                            "here. A z-up assumption would be a flat-ground figure "
                            "presented as a general one (ADR-0009)."))

    gravity = (0.0, 0.0, -1.0)                # base frame, z up per REP-103
    try:
        refuse_on_placeholder(robot, "joints", "mimic", "links", "tool")
        frames = forward_kinematics(robot, pose)
        tool_mat, carrier = tool_matrix(robot, frames)
    except Incomplete as exc:
        return dict(base, verdict="incomplete", missing=exc.missing, detail=exc.detail)

    links = {l["link_id"]: l for l in robot.get("links", [])}
    tool = robot.get("tool") or {}

    # (link_id the mass rides on, position_mm, mass_g). The link matters: a mass
    # only loads the joints BELOW which it hangs.
    masses, missing_mass, unplaced = [], [], []
    for lid, link in links.items():
        if lid == robot["base_link"]:
            continue
        mass_g, centre = link.get("mass_g"), weight_at(link, frames[lid])
        if mass_g is None:
            missing_mass.append(lid)
        elif mass_g and centre is None:
            unplaced.append(f"'{lid}'")
        elif mass_g:
            masses.append((lid, centre, mass_g))

    tool_centre = weight_at(tool, frames[carrier])
    if tool.get("mass_g"):
        masses.append((carrier, tool_centre, tool["mass_g"]))
    if payload_g:
        masses.append((carrier, position(tool_mat), payload_g))

    if missing_mass:
        return dict(
            base, verdict="incomplete", missing="link mass",
            detail=(f"link(s) {', '.join(sorted(missing_mass))} have no mass_g and it "
                    f"is not obtainable from a part_id or provenance record without "
                    f"resolving them, which this repo does not do (ADR-0006). "
                    f"Absent means the derivation reports incomplete, never zero."))
    if tool and tool.get("mass_g") is None:
        return dict(
            base, verdict="incomplete", missing="tool mass",
            detail=("the tool has no mass_g. A weight can put load on a joint or take load "
                    "off it, so absent is never zero. A tool that is only a point, with no "
                    "weight of its own, says 0."))

    if unplaced:
        return dict(
            base, verdict="incomplete", missing="link centre of mass",
            detail=(f"link(s) {', '.join(sorted(unplaced))} have a mass_g and no "
                    f"center_of_mass_mm with x, y and z. The same weight pulls harder the "
                    f"further out it sits. Counted at the link's own joint it would not "
                    f"load that joint at all (ADR-0031)."))
    if tool.get("mass_g") and tool_centre is None:
        return dict(
            base, verdict="incomplete", missing="tool centre of mass",
            detail=("the tool has a mass_g and no center_of_mass_mm with x, y and z. Its "
                    "offset is where it works, and its weight sits somewhere else, mostly "
                    "nearer (ADR-0031)."))

    # One motor moves a joint and every joint that follows it, so it carries all of them. A
    # follower's share counts by how far it moves while the motor's own joint moves (ADR-0031).
    joints = joint_index(robot)
    lead_of = {jid: lead for jid, (lead, _, _) in followers(robot).items()}
    for jid, lead in lead_of.items():
        for name in (lead, jid):
            if joints[name].get("type") == "fixed":
                return dict(base, verdict="incomplete", missing=f"joint '{name}'",
                            detail=(f"joint '{jid}' follows joint '{lead}', and a fixed "
                                    f"joint neither leads nor follows. So the record does "
                                    f"not say what carries joint '{jid}' (ADR-0008)."))
        if joints[jid].get("actuator_id"):
            return dict(base, verdict="incomplete", missing=f"which motor moves joint '{jid}'",
                        detail=(f"it follows joint '{lead}' and names an actuator_id of its "
                                f"own. That says which kind of motor and not which one, so it "
                                f"can be the same motor named twice, or a second one. One "
                                f"motor is named once, on the joint that leads. Where each "
                                f"joint has its own and nothing joins them, there is no "
                                f"mimic (ADR-0031)."))

    def carried(joint: dict) -> tuple[float, list]:
        """The load at this joint with all that follow it, and which ones those are."""
        load, others = gravity_work(robot, frames, joint, masses, gravity), []
        for other in robot.get("joints", []):
            mimic = other.get("mimic") or {}
            if mimic.get("joint") == joint["joint_id"]:
                its_load, behind_it = carried(other)
                load += mimic.get("multiplier", 1) * its_load
                others += [other["joint_id"], *behind_it]
        return load, others

    # A force on a joint that turns is a cap that somebody gave. No torque follows from it, so it
    # cannot be used, and leaving it out would pass a load that it may forbid (ADR-0032).
    for joint in robot.get("joints", []):
        jtype = joint.get("type")
        if (jtype in ("revolute", "continuous")
                and (joint.get("limits") or {}).get("effort_n") is not None):
            return dict(base, verdict="incomplete", missing=f"joint '{joint['joint_id']}'",
                        detail=validate.misplaced_detail({"effort_n": "effort_nm"}, jtype))

    results, binding, not_judged = [], None, []
    bases: list = []                           # ADR-0018: report the weakest basis used
    for joint in robot.get("joints", []):
        jid, follows = joint["joint_id"], bool(joint.get("mimic"))
        if (joint.get("type") not in ("revolute", "continuous")
                or follows and (joint.get("limits") or {}).get("effort_nm") is None):
            # No row of its own. Its load is in the row of the joint it follows, if it follows
            # one that turns.
            lead = joints[lead_of.get(jid, jid)] if follows else joint
            if lead.get("type") == "prismatic":
                not_judged.append(joint)
            continue
        try:
            if joint.get("actuator_id"):
                actuator = load_actuator(joint["actuator_id"]) or {}
                bases.append((actuator.get("gearbox") or {}).get("basis"))
            capacity = joint_capacity_nm(joint, volts, conflict)
        except Incomplete as exc:
            return dict(base, verdict="incomplete", missing=exc.missing, detail=exc.detail)

        torque_nm, others = carried(joint)
        load_nm = abs(torque_nm)
        margin = capacity - load_nm
        row = {"joint_id": jid, "capacity_nm": round(capacity, 4),
               "static_load_nm": round(load_nm, 4), "margin_nm": round(margin, 4),
               "holds": margin >= 0}
        if others:
            row["carries"] = others
        results.append(row)
        if binding is None or margin < binding["margin_nm"]:
            binding = row

    # The load on a joint that slides is as real as the load on one that turns, so a joint
    # nobody checked is named. Passed over, it would read as one that holds. So would a joint
    # that a slide moves: its load is at the slide's motor.
    sliding = ", ".join(f"joint '{joint['joint_id']}'" for joint in not_judged)
    unchecked = (f"not checked: {sliding}. A joint that slides is held by a force, and "
                 f"this works out torques only, about the joints that turn (ADR-0025)")
    if any(joint.get("mimic") for joint in not_judged):
        unchecked += ". The same motor carries a joint that follows it (ADR-0031)"

    if not results:
        return dict(base, verdict="incomplete", missing=sliding or "revolute joints",
                    detail=unchecked if sliding else
                    "no revolute joint carries a gravity load here")

    # The weakest basis consumed. Unknown beats model-typical beats this-unit,
    # because the answer is only as specific as its vaguest input (ADR-0018).
    if not bases:
        weakest = "no-actuator-inputs"
    elif any(b is None for b in bases):
        weakest = "unknown"
    elif any(b == "model-typical" for b in bases):
        weakest = "model-typical"
    else:
        weakest = "this-unit"

    basis_note = {
        "unknown": ("at least one actuator does not declare whether its figures describe "
                    "the product line or the unit on your bench. A vendor may publish a "
                    "population average — Harmonic Drive states +/-30% unit-to-unit on "
                    "torsional stiffness — so this margin's width is undeclared (ADR-0018)."),
        "model-typical": ("every figure used describes a PRODUCT LINE, not the hardware "
                          "you have. An individual unit may sit outside it by the declared "
                          "spread, or by an undeclared one (ADR-0018)."),
        "this-unit": "every figure used was measured on the specific hardware.",
        "no-actuator-inputs": ("capacity came from declared joint effort limits rather "
                               "than actuator data, so no actuator basis applies."),
    }[weakest]

    granted = []
    if payload_g:
        granted.append("the payload is counted at the tool point. Nobody has said where its "
                       "own weight sits, and further out it pulls harder (ADR-0031)")
    if lead_of:
        following = ", ".join(f"joint '{jid}'" for jid in lead_of)
        granted.append(f"{following}: moved by another joint's motor, through a linkage that "
                       f"is taken to lose nothing. Whether the linkage bears the load is not "
                       f"checked (ADR-0031)")

    holds = all(r["holds"] for r in results)
    answer = dict(
        base,
        verdict="holds" if holds else "exceeds-capacity",
        bound="STATIC UPPER BOUND",
        bound_note=("gravity load at a held pose. Acceleration, dynamic loading, friction "
                    "and backlash are NOT modelled, so the real capacity is LOWER than "
                    "this (ADR-0004). This figure may never be printed without the word "
                    "that makes it a bound. Gearbox efficiency is not missing here but "
                    "INAPPLICABLE: efficiency curves are indexed by input speed and a "
                    "held pose has none, so what governs a stationary geartrain is "
                    "starting and backdriving torque, which this repo does not carry "
                    "(ADR-0018)."),
        caveats=pose_caveats(robot) + granted,
        basis=weakest,
        basis_note=basis_note,
        gravity_in_base=list(gravity),
        binding_joint=binding["joint_id"],
        joints=results,
    )
    if sliding and holds:
        del answer["binding_joint"]            # it may be the joint nobody checked
        answer.update(verdict="incomplete", missing=sliding, detail=unchecked)
    elif sliding:                              # overloaded, whatever the others can hold
        answer["caveats"].append(unchecked)
    return answer


# -------------------------------------------------------------------- the question
#
# What a caller sends is checked here, once for the two command lines and the MCP
# server. The ValueError says what is wrong, and each of them puts its own name for
# the input in front. It is never a SystemExit: that would end the server.

# The validator holds a joint that never moves against its stops with the same number.
POSE_TOLERANCE = validate.STOP_TOLERANCE


def parse_target(text: str) -> tuple:
    """X,Y,Z in mm. Two numbers are not a point whose z does not matter."""
    try:
        point = tuple(float(c) for c in text.split(","))
    except ValueError:
        point = ()
    if len(point) != 3 or not all(map(math.isfinite, point)):
        raise ValueError(f"is not three finite numbers in the form X,Y,Z: {text!r}")
    if max(map(abs, point)) > validate.LARGEST:
        raise ValueError(f"has a number that is too large to work with: {text!r}. Each has to be "
                         f"{validate.IN_RANGE}")
    return point


def check_pose(robot: dict, pose: dict) -> None:
    """Every value a finite number, every joint one that this robot has, and the whole a
    pose it can take. Every joint that cannot stand where it is put is named (ADR-0029)."""
    for joint_id, value in pose.items():
        # No joint sits at infinity (which is how Python reads 1e999), at NaN, or at an
        # integer too large for a float. And `true` is no number, though Python counts it as 1.
        if not validate.finite(value) or abs(value) > validate.LARGEST:
            wanted = validate.IN_RANGE if validate.finite(value) else "a finite number"
            raise ValueError(f"must map joint_id to {wanted}, "
                             f"got {validate.shown(value)} for '{joint_id}'")
    try:
        refuse_faulty_record(robot)
        known = joint_index(robot)
        unknown = ", ".join(f"joint '{jid}'" for jid in pose if jid not in known)
        if unknown:
            raise ValueError(f"names {unknown}, which robot '{robot.get('robot_id')}' "
                             f"does not have")
        refuse_on_placeholder(robot, "mimic")
        follows, span = followers(robot), travel(robot)
    except Incomplete:
        return  # nobody can say where the joints stand: the answer itself says why
    wrong, stands = [], resolve_pose(robot, pose)
    for jid, joint in known.items():
        unit = "mm" if joint.get("type") == "prismatic" else "rad"
        given, here = pose.get(jid), stands[jid]
        if joint.get("type") == "fixed":
            if given is not None and abs(given) > POSE_TOLERANCE:
                wrong.append(f"moves joint '{jid}' to {given:g}, and that joint is fixed")
        elif jid in follows:
            lead, times, _ = follows[jid]
            if given is not None and abs(given - here) > POSE_TOLERANCE * (1 + abs(times)):
                wrong.append(f"puts joint '{jid}' at {given:g} {unit}, but it follows joint "
                             f"'{lead}', which puts it at {here:g} {unit} (set '{lead}' instead)")
        elif jid in span:
            (low, low_by), (high, high_by) = span[jid]
            if low - POSE_TOLERANCE <= here <= high + POSE_TOLERANCE:
                continue
            end, what = (low, low_by) if here < low else (high, high_by)
            says = (f"leaves out joint '{jid}', which then stands at 0 {unit}"
                    if given is None else f"puts joint '{jid}' at {here:.7g} {unit}")
            wrong.append(f"{says}, and {what} stops it at {end:.7g} {unit}")
    if wrong:
        raise ValueError("; it also ".join(wrong))


def check_amount(value: float) -> None:
    """A tolerance, a payload or a number of samples: finite, zero or more, and not too large to
    work with (ADR-0040)."""
    if not (validate.finite(value) and value >= 0):
        raise ValueError(f"must be a finite number, zero or more, got {value}")
    if value > validate.LARGEST:
        raise ValueError(f"must be at most {validate.LARGEST:g}, got {value:g}")


# ----------------------------------------------------------------------------- cli

def check_flags(amounts: dict) -> None:
    """Each flag's value through check_amount, with the flag's name in the refusal."""
    for flag, value in amounts.items():
        try:
            check_amount(value)
        except ValueError as exc:
            raise SystemExit(f"{flag} {exc}") from exc


def parse_pose(robot: dict, text: str) -> dict:
    pairs = []
    try:
        for pair in text.split(",") if text else []:
            key, _, value = pair.partition("=")
            pairs.append((key.strip(), float(value)))
    except ValueError:
        raise SystemExit(f"--pose is not numbers in the form j1=0.5,j2=-0.2: "
                         f"{text!r}") from None
    for joint_id, values in validate.repeated(pairs).items():
        raise SystemExit(f"--pose: {validate.more_than_once(joint_id, values)}")
    pose = dict(pairs)
    try:
        check_pose(robot, pose)
    except ValueError as exc:
        raise SystemExit(f"--pose {exc}") from exc
    return pose


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_fk = sub.add_parser("fk")
    p_fk.add_argument("robot_id")
    p_fk.add_argument("--pose", default="")

    p_reach = sub.add_parser("reach")
    p_reach.add_argument("robot_id")
    p_reach.add_argument("--target", help="X,Y,Z in mm, relative to base_link")
    p_reach.add_argument("--tolerance", type=float, default=5.0)
    p_reach.add_argument("--samples", type=int, default=20000)
    p_reach.add_argument("--seed", type=int, default=0)

    p_hold = sub.add_parser("hold")
    p_hold.add_argument("robot_id")
    p_hold.add_argument("--pose", default="")
    p_hold.add_argument("--payload-g", type=float, default=0.0)

    args = parser.parse_args()
    robot = load_robot(args.robot_id)

    if args.command == "fk":
        verdict = fk_verdict(robot, parse_pose(robot, args.pose))
        print(json.dumps(verdict, indent=2))
        return 1 if verdict.get("verdict") == "incomplete" else 0

    if args.command == "reach":
        try:
            target = None if args.target is None else parse_target(args.target)
        except ValueError as exc:
            raise SystemExit(f"--target {exc}") from exc
        check_flags({"--tolerance": args.tolerance, "--samples": args.samples})
        verdict = reach_verdict(robot, target, args.tolerance, args.samples, args.seed)
        print(json.dumps(verdict, indent=2))
        return 0 if verdict["verdict"] in ("reachable", "sampled") else 1

    check_flags({"--payload-g": args.payload_g})
    verdict = hold_verdict(robot, parse_pose(robot, args.pose), args.payload_g)
    print(json.dumps(verdict, indent=2))
    return 0 if verdict["verdict"] == "holds" else 1


if __name__ == "__main__":
    sys.exit(main())
