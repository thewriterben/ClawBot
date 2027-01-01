#!/usr/bin/env python3
"""Validate robots, actuators, assemblies and harnesses — and the claims they make.

    python scripts/validate.py [--data <dir>]

Structure is the easy half: the JSON Schema files describe it, and a record is held
against its own before anything else is asked (ADR-0034). What a schema cannot
express is the half that matters here:

* **The graph is a tree.** A robot's joints must form a tree rooted at
  `base_link` — every link reachable, no cycles, no second root. JSON Schema
  cannot see across array elements.
* **Radians are hostile to hand-authoring.** `1.5708` is not a number anyone
  recognises as a right angle, and a typed `90` in a `_rad` field is a plausible
  mistake. ADR-0005 accepted that cost and named the range check as "the main
  defence this decision leaves standing". The bounds are in the schemas, and here
  is a *warning* for the middle cases that they cannot catch.
* **A citation gate.** A joint limit is a physical claim about hardware.
  `TODO(source)` is a legal citation and is expected to fail loudly downstream —
  so it is counted and reported, never silently accepted.
* **Absence must stay absence.** A `mimic` that is really a cycle, a harness that
  narrows a joint without saying how it was determined, a continuous torque
  figure derived from a rule of thumb — each is a way for a guess to enter
  wearing the shape of a fact.

Stdlib only, matching OpenPartsCore's and OpenBuildCore's validators. Nothing here
imports a peer repo: a `part_id` and a `provenance_ref` are stored, not resolved
(ADR-0006), so this validator deliberately cannot tell you whether a part exists.
That is OpenBuildCore's question and it needs the drawer, not the schema.
"""
from __future__ import annotations

import argparse
import functools
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent

SLUG = r"^[a-z0-9][a-z0-9-]*$"               # the schemas' pattern for a name
RAD_LIMIT = 4 * math.pi                      # +/- 4*pi, the schemas' bound for an angle
NEEDS_AXIS = {"revolute", "continuous", "prismatic"}
NEEDS_LIMITS_IN_URDF = {"revolute", "prismatic"}
UNBOUNDED_BASE = {"floating", "planar"}      # ADR-0009: no meaningful limits
# What the four numbers of a limit are measured in, by how the joint moves (ADR-0032). The keys
# are URDF's names for them.
TURNS = {"lower": "lower_rad", "upper": "upper_rad",
         "effort": "effort_nm", "velocity": "velocity_rad_s"}
SLIDES = {"lower": "lower_mm", "upper": "upper_mm",
          "effort": "effort_n", "velocity": "velocity_mm_s"}
# A value this close to a limit is at the limit. `reach` prints its poses to six decimals, so a
# joint at its limit comes back up to 5e-7 beyond it.
STOP_TOLERANCE = 1e-6

# The largest number that a record or a question may give, above or below 0. An answer multiplies
# up to four such numbers with each other, as in the square of where a joint stands that follows
# another one, and the largest float is about 1.8e308. It is a limit of the arithmetic and no claim
# about hardware (ADR-0040). Dividing by the factor of a joint that follows another one is the other
# way to a number too large, so that factor has a smallest size too.
LARGEST, SMALLEST = 1e75, 1e-75
IN_RANGE = f"a number between {-LARGEST:g} and {LARGEST:g}"
# An actuator's figures whose rows are looked up by the supply voltage (ADR-0014).
BY_VOLTAGE = ("stall_torque_nm", "continuous_torque_nm", "no_load_speed_rad_s",
              "stall_force_n", "continuous_force_n")

# ADR-0004: "a rule of thumb applied to stall torque is not a determination -
# it is a guess wearing a citation." A validator cannot read intent, but these
# are the words that show up when someone does it anyway.
RULE_OF_THUMB = re.compile(
    r"\b(stall|rule[ -]of[ -]thumb|percent|%|fraction|typical|assum|estimat|approx)",
    re.IGNORECASE,
)

# A how_determined that says nothing (ADR-0026). The field exists to hold the
# vendor's method, and a required field can always be satisfied with a word --
# so "unknown" passes a presence check while carrying exactly the information
# that would have been carried by leaving the whole record out.
#
# The case this was written for: iPower publishes the GM4108H-120T's load torque
# as "1200-1800" g-cm and never says what the two ends mean. Storing that in a
# torqueRange, whose own description asserts unit-to-unit variation, would make
# the schema claim something the source does not -- and "not stated" in
# how_determined would be the fig leaf that let it through.
NON_STATEMENT = re.compile(
    r"^\W*(unknown|unspecified|n/?a|none|not\s+(stated|given|specified|published|"
    r"documented|available)|no\s+method|vendor\s+does\s+not\s+say|tbd|\?+)\W*$",
    re.IGNORECASE,
)


PLACEHOLDER = "TODO(source)"


def cites_placeholder(source) -> bool:
    """True when a source exists but its citation is still the placeholder."""
    return ((source or {}).get("citation") or "").strip().startswith(PLACEHOLDER)


def sourced(part: dict, record: dict) -> dict:
    """`part` with the source that answers for it: its own, or else that of the record
    around it. An actuator and a harness have to cite only once, at the top."""
    return {**part, "source": part.get("source") or record.get("source")}


def consumed_placeholders(robot: dict, scopes) -> list[str]:
    """Which parts of a robot record a derivation reads, that nobody has sourced.

    Lives here because this module owns the citation gate, and a rule copied into
    four scripts drifts in its wording before it drifts in its logic.

    `scopes` names what a given derivation actually consumes, so a placeholder on
    something it never reads does not refuse it.
    """
    found = []
    if "joints" in scopes:
        found += [f"joint '{j.get('joint_id')}'" for j in robot.get("joints") or []
                  if cites_placeholder(j.get("source"))]
    if "mimic" in scopes:
        found += [f"the mimic of joint '{j.get('joint_id')}'"
                  for j in robot.get("joints") or []
                  if cites_placeholder((j.get("mimic") or {}).get("source"))]
    if "limits" in scopes:
        found += [f"the limits of joint '{j.get('joint_id')}'"
                  for j in robot.get("joints") or []
                  if in_urdf(j) and cites_placeholder((j.get("limits") or {}).get("source"))]
    if "links" in scopes:
        found += [f"link '{l.get('link_id')}'" for l in robot.get("links") or []
                  if cites_placeholder(l.get("source"))]
    if "tool" in scopes:
        tool = robot.get("tool")
        if tool and cites_placeholder(tool.get("source")):
            found.append("tool")
    return found


def placeholder_detail(found: list[str]) -> str:
    """The refusal text, which has to say why a caveat would not have done."""
    return (
        f"cites {PLACEHOLDER} - {', '.join(found)}. A placeholder is not an "
        f"assumption an answer can carry inside it. An assumption is true under "
        f"stated conditions; a placeholder is a number nobody sourced, so a "
        f"result computed from one is WRONG rather than provisional, and there "
        f"are no conditions under which it holds. Replace it, or take the "
        f"refusal (ADR-0028)."
    )


def ends(robot: dict, reached) -> list[str]:
    """Of the links in `reached`, those that carry no other. A tree may have several:
    two arms, two fingers (ADR-0008). Kinematics asks here too, so that a warning below
    and an `incomplete` there are about the same robots."""
    parents = {j.get("parent") for j in robot.get("joints", [])}
    return sorted(lid for lid in reached if lid not in parents)


def tool_carrier(robot: dict, reached) -> tuple[str | None, tuple[str, str] | None]:
    """The link that carries the tool: the one the record names, or else its only end. Where
    nobody can say which one that is, None, and what the record lacks with the reason.

    Two arms or two fingers are two ends, and the order in which a record lists its joints does
    not choose between them (ADR-0029). `reached` is every link of the tree. Kinematics and the
    URDF export both ask here."""
    carrier = (robot.get("tool") or {}).get("attached_to")
    if carrier is not None:
        if carrier in reached:
            return carrier, None
        return None, ("tool", f"tool.attached_to '{carrier}' is not a declared link")
    several = ends(robot, reached)
    if len(several) == 1:
        return several[0], None
    return None, (
        "tool.attached_to",
        f"this robot has {len(several)} ends ({', '.join(several)}) and its record does not say "
        f"which one carries the tool. Name that link: one of these, or one further in, such as "
        f"the palm between two fingers. An end without a tool is named the same way, with an "
        f"empty offset (ADR-0029)")


def center_of_mass(part: dict) -> dict | None:
    """Where the weight of a link or a tool sits, in the frame the schema names. None when
    nobody said. With a coordinate missing it is no point: absent is never zero (ADR-0031).
    Nor with one that is NaN or infinite, which Python reads from JSON and no load can be
    worked out from. `hold` and the Rust binding both ask here."""
    at = part.get("center_of_mass_mm") or {}
    return at if all(isinstance(at.get(k), (int, float)) and abs(at[k]) <= sys.float_info.max
                     for k in "xyz") else None


def limit_fields(joint_type: str | None) -> dict[str, str]:
    """What a limit's four numbers are called on a joint of this type."""
    return SLIDES if joint_type == "prismatic" else TURNS


def misplaced(limits: dict | None, joint_type: str | None) -> dict[str, str]:
    """The numbers given in the unit of the other kind of joint, each with the field to use
    instead. Kinematics and the URDF export ask here too: 90 mm on a hinge is not 90 rad, and a
    force is not a torque (ADR-0025, ADR-0032). A joint that neither turns nor slides has no
    unit to get wrong."""
    if joint_type not in NEEDS_AXIS:
        return {}
    own = limit_fields(joint_type)
    other = TURNS if own is SLIDES else SLIDES
    return {other[key]: own[key] for key in own if (limits or {}).get(other[key]) is not None}


def misplaced_detail(wrong: dict[str, str], joint_type: str) -> str:
    does, does_not = ("slides", "turns") if joint_type == "prismatic" else ("turns", "slides")
    return (f"{', '.join(wrong)} {'is' if len(wrong) == 1 else 'are'} for a joint that "
            f"{does_not}, and type '{joint_type}' {does}: use {', '.join(wrong.values())} "
            f"(ADR-0032)")


def reversed_ends(given: dict) -> list[str]:
    """Where a lower end is above the upper one, so that nothing lies between them. Limits, what a
    cable allows and an actuator's travel are all given this way."""
    return [f"{low} ({given[low]}) exceeds {high} ({given[high]})"
            for low, high in ((kind["lower"], kind["upper"]) for kind in (TURNS, SLIDES))
            if given.get(low) is not None and given.get(high) is not None
            and given[low] > given[high]]


def unsaid_joints(run: dict) -> list[str]:
    """The joints that a cable run crosses and may stop without anybody having said where: nobody
    confirmed the full travel, or only on a placeholder (ADR-0028), and there is no limit for the
    joint. A limit for one joint says nothing about the others (ADR-0012, ADR-0040)."""
    if run.get("permits_full_travel") and not cites_placeholder(run.get("source")):
        return []
    said = {limit["joint_id"] for limit in run.get("travel_limit") or []}
    return [jid for jid in run.get("crosses") or [] if jid not in said]


def unsaid_stops(limits: dict | None, joint_type: str | None) -> list[str]:
    """The stops of a joint that nobody has given, by the names they have on this type."""
    own = limit_fields(joint_type)
    return [own[end] for end in ("lower", "upper") if (limits or {}).get(own[end]) is None]


def in_urdf(joint: dict) -> bool:
    """Whether a URDF file gets a <limit> for this joint. One with stops has to have it. A joint
    that turns without stops gets one where the record has both its torque and its speed, because
    the format takes the two together or not at all (ADR-0035)."""
    if joint.get("type") in NEEDS_LIMITS_IN_URDF:
        return True
    limits = joint.get("limits") or {}
    return joint.get("type") == "continuous" and all(
        limits.get(TURNS[name]) is not None for name in ("effort", "velocity"))


def limit_faults(joint: dict) -> list[str]:
    """What is wrong with the limits of a joint and goes by its type, which the schema cannot say:
    whether such a joint has any, and what they are measured in. The export to URDF asks here
    too."""
    limits, jtype = joint.get("limits") or {}, joint.get("type")
    found, stops = [], []
    if limits and jtype in UNBOUNDED_BASE:
        found.append(f"type '{jtype}' carries limits; its travel is bounded by an environment, "
                     f"which this repo does not model (ADR-0009)")
    if limits and jtype == "fixed":
        found.append("type 'fixed' carries limits; it never moves, so there is nothing to limit")
    if jtype == "continuous":
        stops = [f for f in ("lower_rad", "upper_rad", "lower_mm", "upper_mm")
                 if limits.get(f) is not None]
    if stops:
        found.append(f"type 'continuous' carries {', '.join(stops)}; it turns without stops. A "
                     f"joint that turns between stops is 'revolute', and what a cable allows goes "
                     f"in the harness record (ADR-0012)")
    wrong = {f: own for f, own in misplaced(limits, jtype).items() if f not in stops}
    if wrong:
        found.append(f"limits: {misplaced_detail(wrong, jtype)}")
    return found + [f"limits.{words}" for words in reversed_ends(limits)]


def bounds(limits: dict | None, joint_type: str | None) -> tuple:
    """(lower, upper), None where nobody has said. A placeholder has not said (ADR-0028), and
    neither has a number in the unit of the other kind of joint (ADR-0032)."""
    if not limits or cites_placeholder(limits.get("source")):
        return None, None
    own = limit_fields(joint_type)
    return limits.get(own["lower"]), limits.get(own["upper"])


def still(joints: list[dict]) -> dict:
    """joint_id -> where it stands, for each joint that never moves, whatever is set: a fixed one
    at 0, one that follows another with multiplier 0 at its offset, and one that follows such a
    joint where that puts it (ADR-0029). A mimic on a placeholder has not said (ADR-0028)."""
    places = {joint.get("joint_id"): 0.0 for joint in joints if joint.get("type") == "fixed"}
    rules = {joint.get("joint_id"): joint["mimic"] for joint in joints if joint.get("mimic")
             and not cites_placeholder(sourced(joint["mimic"], joint)["source"])}

    def place(rule: dict) -> float:
        times, plus = float(rule.get("multiplier", 1)), float(rule.get("offset", 0))
        return (times * places[rule.get("joint")] if times else 0.0) + plus

    while more := {jid: place(rule) for jid, rule in rules.items() if jid not in places
                   and (rule.get("multiplier") == 0 or rule.get("joint") in places)}:
        places |= more
    return places


def past_a_stop(robot: dict, stops: list[tuple] | None = None) -> list[tuple[str, str]]:
    """The joints that never move and stand past a stop, as (joint_id, words). No pose is to
    blame for that, so the record is (ADR-0039).

    `stops` are (joint_id, limits, what they are), like the travel a cable allows. Without them
    it is the limits of each joint itself."""
    joints = {joint.get("joint_id"): joint for joint in robot.get("joints") or []}
    if unworkable(robot):
        return []       # where those joints stand cannot be worked out, and that is said instead
    if stops is None:
        stops = [(jid, joint.get("limits"), "its own limit") for jid, joint in joints.items()]
    places, found = still(robot.get("joints") or []), []
    for jid, limits, what in stops:
        joint = joints.get(jid) or {}
        jtype, rule = joint.get("type"), joint.get("mimic")
        if jid not in places or not rule or jtype == "fixed":
            continue
        (lower, upper), at = bounds(limits, jtype), places[jid]
        end = (lower if lower is not None and at < lower - STOP_TOLERANCE else
               upper if upper is not None and at > upper + STOP_TOLERANCE else None)
        if end is not None:
            unit = "mm" if jtype == "prismatic" else "rad"
            found.append((jid, f"follows joint '{rule.get('joint')}' and never moves: it stands "
                               f"at {at:.7g} {unit} whatever is set, and {what} stops it at "
                               f"{end:.7g} {unit} (ADR-0039)"))
    return found


def unworkable(robot: dict) -> list[tuple[str, str]]:
    """The joints that follow others by a factor or an offset that nothing can be worked out with,
    every joint between them counted, as (joint_id, words). Each number alone can be one that a
    record may have (ADR-0040)."""
    joints, found = {joint.get("joint_id"): joint for joint in robot.get("joints") or []}, []
    for jid in joints:
        lead, times, plus = jid, 1, 0
        for _ in joints:        # joints that follow each other in a loop end here: another fault
            rule = (joints.get(lead) or {}).get("mimic")
            if not rule or not times:
                break
            lead, step = rule.get("joint"), rule.get("multiplier", 1)
            plus, times = plus + times * rule.get("offset", 0), times * step
            if abs(plus) > LARGEST or step and not SMALLEST <= abs(times) <= LARGEST:
                found.append((jid, f"follows joint '{lead}' with the factor {times:g} and the "
                                   f"offset {plus:g}, every joint between them counted. The factor "
                                   f"has to be 0 or between {SMALLEST:g} and {LARGEST:g} in size, "
                                   f"and the offset at most {LARGEST:g} (ADR-0040)"))
                break
    return found


def axis_of(joint: dict) -> tuple | None:
    """Which way a joint turns or slides, as the record gives it. None where it gives none, or one
    of length zero, which points nowhere (ADR-0007). Kinematics and the URDF export ask here."""
    along = tuple((joint.get("axis") or {}).get(k, 0.0) for k in "xyz")
    return along if 1e-12 <= math.hypot(*along) < math.inf else None


def reached_from(base, joints: list[dict]) -> set:
    """The link `base` and every link that the joints lead to from there."""
    below: dict = {}
    for joint in joints:
        below.setdefault(joint.get("parent"), []).append(joint.get("child"))
    reached, frontier = {base}, [base]
    while frontier:
        for child in below.get(frontier.pop(), []):
            if child and child not in reached:
                reached.add(child)
                frontier.append(child)
    return reached


def used_twice(entries, field: str) -> list[str]:
    """Each name that more than one of these entries has in `field`."""
    times = Counter(entry.get(field) for entry in entries or [])
    return [name for name, n in times.items() if n > 1 and name is not None]


def doubles(robot: dict) -> list[tuple[str, str]]:
    """("link" or "joint", the name) for each name that two links or two joints share."""
    return [(word, name) for word in ("link", "joint")
            for name in used_twice(robot.get(f"{word}s"), f"{word}_id")]


def tree_faults(robot: dict) -> list[tuple[str, str]]:
    """Where links and joints are not one tree from base_link on (ADR-0008), or two of them have one
    name: each time the joint at fault, or "" for the robot as a whole, and what is wrong. The URDF
    import and export ask here."""
    links = {link.get("link_id") for link in robot.get("links", [])} - {None}
    base, above = robot.get("base_link"), {}
    faults = [("", f"duplicate {word}_id '{name}'") for word, name in doubles(robot)]
    if base not in links:
        faults.append(("", f"base_link '{base}' is not a declared link"))
    for joint in robot.get("joints", []):
        jid, child = joint.get("joint_id", "<unnamed>"), joint.get("child")
        for end in ("parent", "child"):
            if joint.get(end) not in links:
                faults.append((jid, f"{end} '{joint.get(end)}' is not a declared link"))
        if joint.get("parent") == child:
            faults.append((jid, "parent and child are the same link"))
        if child in above:
            faults.append((jid, f"link '{child}' is already the child of joint '{above[child]}'; "
                                f"two parents is a loop, not a tree (ADR-0008)"))
        elif child:
            above[child] = jid
    if base in links:
        if base in above:
            faults.append(("", f"base_link '{base}' is the child of joint '{above[base]}': the "
                               f"joints lead back to it, which is a loop, not a tree (ADR-0008), "
                               f"or base_link names the wrong link"))
        loose = sorted(links - reached_from(base, robot.get("joints", [])), key=str)
        if loose:
            faults.append(("", f"{'link' if len(loose) == 1 else 'links'} "
                               f"{', '.join(map(repr, loose))} {'is' if len(loose) == 1 else 'are'} "
                               f"not reachable from base_link '{base}' — the graph must be a tree "
                               f"rooted there"))
    return faults


def mimic_faults(robot: dict) -> list[tuple[str, str]]:
    """Where a joint follows one that it cannot, or by a factor that nothing can be worked out
    with, or stands past its own limit whatever that one does, as (joint_id or "", words): the form
    of `tree_faults` (ADR-0008, ADR-0039, ADR-0040)."""
    joints = {joint.get("joint_id"): joint for joint in robot.get("joints") or []}
    faults = []
    for jid, joint in joints.items():
        if not joint.get("mimic"):
            continue
        target = joint["mimic"].get("joint")
        if target not in joints:
            faults.append((jid, f"mimic names joint '{target}', which does not exist"))
            continue
        if target == jid:
            faults.append((jid, "mimic names itself"))
        if joints[target].get("type") == "fixed":
            faults.append((jid, f"mimic names fixed joint '{target}', which never moves"))
        if joint.get("type") == "fixed":
            faults.append((jid, "a fixed joint cannot mimic; it has no value to follow"))
    faults += unworkable(robot) + past_a_stop(robot)
    for jid in joints:
        seen, cur = set(), jid
        while cur and (m := joints.get(cur, {}).get("mimic")):
            cur = m.get("joint")
            if cur in seen or cur == jid:
                faults.append(("", f"mimic cycle involving joint '{jid}' (ADR-0008)"))
                break
            seen.add(cur)
    return faults


class Report:
    """Failures block; warnings are findings a human should look at."""

    def __init__(self) -> None:
        self.failures: list[str] = []
        self.warnings: list[str] = []
        self.todo_sources = 0

    def fail(self, where: str, message: str) -> None:
        self.failures.append(f"{where}: {message}")

    def warn(self, where: str, message: str) -> None:
        self.warnings.append(f"{where}: {message}")


def unsourced(robot: dict) -> list[str]:
    """What needs a source and has none, where the schema cannot say so because it goes by what
    else is given. A weight, where it sits and where a tool ends are claims about hardware, a
    zero included. A link without a weight and a tool with an empty offset claim nothing.

    What a source says, `check_sources` reads."""
    parts = [(f"link '{link['link_id']}'", link) for link in robot.get("links") or []]
    parts.append(("the tool", robot.get("tool") or {}))
    found = [name for name, part in parts if part.get("source") is None and (
        part.get("offset") or any(part.get(field) is not None
                                  for field in ("mass_g", "center_of_mass_mm")))]
    return found + [f"joint '{joint['joint_id']}' limits" for joint in robot.get("joints") or []
                    if joint.get("limits") and joint["limits"].get("source") is None]


def unsourced_sizes(robot: dict) -> list[str]:
    """The sizes of made parts that have no source. `unsourced` leaves them out, because only a
    list of parts reads a size: no pose, reach or load depends on one (ADR-0028)."""
    return [f"link '{link['link_id']}' make.size_mm" for link in robot.get("links") or []
            if link.get("make") and link.get("source") is None]


def part_faults(robot: dict) -> list[str]:
    """What to say of each link that does not say what it is, or says it twice (ADR-0006)."""
    found = []
    for link in robot.get("links") or []:
        kinds = [kind for kind in ("part_id", "make", "provenance_ref") if link.get(kind)]
        if len(kinds) != 1:
            found.append(f"link '{link['link_id']}' declares {len(kinds)} of "
                         f"part_id/make/provenance_ref; exactly one is required (ADR-0006)")
    return found


def fastener_faults(step: dict) -> list[str]:
    """What to say of each fastener of a step that does not say what it is, or says it twice."""
    return ["fastener needs exactly one of part_id or spec"
            for fastener in step.get("fasteners") or []
            if bool(fastener.get("part_id")) == bool(fastener.get("spec"))]


# The lists whose entries have a name: what a message calls an entry, and where its name is.
NAMED = {"links": ("link", "link_id"), "joints": ("joint", "joint_id"),
         "steps": ("step", "step_id"), "channels": ("channel for", "joint_id"),
         "routing": ("run", "run_id")}


def sources(node: dict, name: str, path: str = ""):
    """Every `source` in a record, however deep, each with a name for what cites it."""
    for key, value in node.items():
        if key == "source":
            if value is not None:
                yield name, value
        elif isinstance(value, dict):
            yield from sources(value, path + key, f"{path}{key}.")
        elif isinstance(value, list):
            word, name_field = NAMED.get(key, (None, None))
            for i, entry in enumerate(value):
                if isinstance(entry, dict):
                    inner = f"{word} '{entry.get(name_field)}'" if word else f"{path}{key}[{i}]"
                    yield from sources(entry, inner, inner + (" " if word else "."))


def blank(text: str | None) -> bool:
    """Whether a text that has to say something is nothing but spaces. The schemas refuse one that
    is empty or missing."""
    return bool(text) and not text.strip()


def check_sources(report: Report, where: str, kind: str, record: dict) -> None:
    """Every source in the record has a citation. TODO(source) counts and is reported.

    This walks the record instead of asking place by place, because a placeholder that
    nobody counts looks like a number that somebody has vouched for.
    """
    for what, source in sources(record, kind):
        if blank(source["citation"]):
            report.fail(where, f"{what} has a source with no citation")
        elif cites_placeholder(source):
            report.todo_sources += 1
            report.warn(where, f"{what} cites TODO(source) — a placeholder, and no answer "
                               f"may use it (ADR-0028)")


def in_degrees(value) -> str:
    return f"If this is degrees, it is {math.radians(value):.4f} rad"


def check_rad(report: Report, where: str, field: str, value, most: float = 12) -> None:
    """The case that ADR-0005's range check cannot catch. The schemas hold the bounds, and `most`
    is the largest whole number that they let through for this field.

    90, 180 and 45 are out of range, so the dangerous survivors are small integers: 3 is plausibly
    3 rad and plausibly a typo for 30 degrees. open-questions.md #4 names this exactly.
    """
    if isinstance(value, int) and 2 <= abs(value) <= most:
        report.warn(
            where,
            f"{field} = {value} is a bare integer in radians ({math.degrees(value):.1f} deg). "
            f"In range, so not refused — but if degrees were meant this is the error "
            f"ADR-0005's range check cannot catch",
        )


def check_rpy(report: Report, where: str, field: str, transform: dict | None) -> None:
    """The three angles of a transform, if it has any."""
    angles = (transform or {}).get("rpy_rad") or {}
    for k in ("r", "p", "y"):
        check_rad(report, where, f"{field}.rpy_rad.{k}", angles.get(k), most=6)


# ------------------------------------------------------------------------- schemas

def finite(value) -> bool:
    """Whether a value is a number to compute with. Python reads more from a file than JSON has:
    NaN, Infinity, and integers past what a float holds."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and abs(value) <= sys.float_info.max)


def matches(text: str, form: str) -> bool:
    """Whether a text has a schema's form. A schema's `$` is the end of the text, and Python's
    also stands before a last newline."""
    return bool(re.search(form.removesuffix("$") + r"\Z" if form.endswith("$") else form, text))


# JSON's types: what a message calls one, and what is one. For Python False is an int and equals
# 0; for JSON it is neither.
TYPES = {"object": ("an object", lambda value: isinstance(value, dict)),
         "array": ("an array", lambda value: isinstance(value, list)),
         "string": ("a string", lambda value: isinstance(value, str)),
         "number": ("a finite number", finite),
         "integer": ("a whole number", lambda value: finite(value) and value == int(value)),
         "boolean": ("true or false", lambda value: isinstance(value, bool)),
         "null": ("null", lambda value: value is None)}

# The keywords that judge a value by itself: the type each one is about, the test, and what a
# value has to be to pass it. `type` speaks about a value of another type.
JUDGED = {"minimum": ("number", lambda value, bound: value >= bound, "{} or more"),
          "maximum": ("number", lambda value, bound: value <= bound, "{} or less"),
          "exclusiveMinimum": ("number", lambda value, bound: value > bound, "more than {}"),
          "pattern": ("string", lambda value, form: matches(value, form), "of the form {}"),
          "minLength": ("string", lambda value, least: len(value) >= least,
                        "a string of length {} or more"),
          "minItems": ("array", lambda value, least: len(value) >= least,
                       "an array of length {} or more")}
STRUCTURE = {"type", "required", "properties", "additionalProperties", "items", "const", "enum",
             "$ref", "$defs", "$schema", "$id", "title", "description"}


# Why the schemas ask for a field or refuse one: what a line about it ends with. The key is the
# keyword and the field, with the field around it where the name alone is not enough.
UNVERSIONED = (". A category id without the version of the list it came from is a string whose "
               "meaning lives somewhere else (ADR-0019)")
WHY = {
    **dict.fromkeys([("required", "source"), ("required", "citation"), ("minLength", "citation")],
                    "; a physical claim needs a citation"),
    **dict.fromkeys([(keyword, field) for keyword in ("required", "minLength")
                     for field in ("how_determined", "how_measured")],
                    "; a figure without its method is a guess wearing a citation (ADR-0004)"),
    **dict.fromkeys([("required", field) for field in "xyzrp"],
                    ". A number that nobody gave is unknown, not zero (ADR-0031)"),
    **dict.fromkeys([("type", field) for field in BY_VOLTAGE],
                    ". Torque against voltage is a curve and one point on it is not the figure "
                    "(ADR-0014)"),
    ("required", "tool"): ". Nobody has said whether this robot has one; null says that it has "
                          "none (ADR-0036)",
    ("required", "tool.offset"): ". Where a tool ends is unknown until somebody says it; {} says "
                                 "that it ends at the link's own frame (ADR-0003)",
    ("required", "at_volts"): "; a torque or speed figure without its supply voltage is not a "
                              "figure (ADR-0014)",
    ("required", "at_amps"): "; a holding torque without its current is not a figure (ADR-0023)",
    ("required", "taxonomy_version"): UNVERSIONED,
    ("minLength", "taxonomy_version"): UNVERSIONED,
    **dict.fromkeys([("required", "categories"), ("minItems", "categories")],
                    "; omit the policy entirely rather than declaring nothing (ADR-0019)"),
    ("additionalProperties", "holding_torque_nm.at_volts"):
        ". A stepper datasheet's 'rated voltage' is rated current times phase resistance - for "
        "the 17HS19-2004S1, 2.0 A x 1.4 ohm = 2.8 V - so it is not the supply the motor runs on, "
        "and admitting it here would let at_volts mean two different quantities in one schema. A "
        "real supply voltage belongs in electrical (ADR-0023)",
    ("additionalProperties", "gearbox.efficiency"):
        ". It is a scalar and was removed (ADR-0018): efficiency varies with input speed, ratio, "
        "load, temperature and lubricant. Use measured_efficiency, which requires the operating "
        "point that makes a figure mean something",
}


def why(keyword: str, path: str, value=None) -> str:
    """The reason behind a line about the field at `path`, or "" where the line says enough."""
    names = re.sub(r"\[\d+\]", "", path).split(".")
    if keyword in ("minimum", "maximum") and any(name.endswith("_rad") for name in names[-2:]) \
            and abs(value) > 2 * math.pi:
        return f". {in_degrees(value)}"
    return WHY.get((keyword, ".".join(names[-2:]))) or WHY.get((keyword, names[-1]), "")


@functools.cache
def schema_of(kind: str) -> dict:
    return json.loads((ROOT / "schema" / f"{kind}.schema.json").read_text(encoding="utf-8"))


def shown(value) -> str:
    """A value in a message, as the file has it and cut where it is long."""
    try:
        text = json.dumps(value, ensure_ascii=False)
    except RecursionError:
        return "nested too deeply to be shown"
    return text if len(text) <= 60 else f"{text[:57]}..."


class Departure(NamedTuple):
    """One place where a value is not what its schema says (ADR-0034)."""
    entry: str          # the entry of a named list that it is in, like "joint 'j1'", or ""
    keyword: str        # the schema's word for what is wrong, or "twice"
    words: str          # and ours
    path: str           # the field, counted from that entry

    def __str__(self) -> str:
        return ": ".join(filter(None, (self.entry, self.words)))


def entries(value: list, entry: str, path: str):
    """Every item of a list with its place, as (item, entry, path). In a list whose entries have
    a name, an item that has one is an entry of its own, and its fields count from there."""
    word, name_field = NAMED.get(path, (None, None))
    for i, item in enumerate(value):
        name = item.get(name_field) if word and isinstance(item, dict) else None
        if isinstance(name, str):
            yield item, f"{word} '{name}'", ""
        else:
            yield item, entry, f"{path}[{i}]"


def departures(value, rule: dict, schema: dict, entry: str = "", path: str = ""):
    """Every place where a value is not what its schema says.

    An evaluator that passes over a keyword calls a record valid that the schema refuses, so one
    that is not known here is an error.
    """
    unknown = rule.keys() - JUDGED.keys() - STRUCTURE
    if unknown:
        raise NotImplementedError(f"validate.py does not evaluate {sorted(unknown)}")
    if "$ref" in rule:
        name = rule["$ref"].removeprefix("#/$defs/")
        yield from departures(value, schema["$defs"][name], schema, entry, path)

    def fault(keyword: str, wanted: str) -> Departure:
        return Departure(entry, keyword, f"{path or 'the record'} is {shown(value)}; it has to be "
                                         f"{wanted}{why(keyword, path, value)}", path)

    types = rule.get("type", [])
    types = [types] if isinstance(types, str) else types
    if types and not any(TYPES[name][1](value) for name in types):
        yield fault("type", " or ".join(TYPES[name][0] for name in types))
        return
    if types and finite(value) and abs(value) > LARGEST:
        yield fault("too large", f"{IN_RANGE}: nothing can be worked out with a larger one "
                                 f"(ADR-0040)")
        return
    for keyword, allowed in (("const", [rule.get("const")]), ("enum", rule.get("enum"))):
        if keyword in rule and not any(value == one and isinstance(value, bool) == isinstance(
                one, bool) for one in allowed):
            yield fault(keyword, " or ".join(map(shown, allowed)))
    for keyword, (name, passes, wanted) in JUDGED.items():
        if keyword in rule and TYPES[name][1](value) and not passes(value, rule[keyword]):
            yield fault(keyword, wanted.format(rule[keyword])
                        + (", a lowercase slug" if rule[keyword] == SLUG else ""))

    if isinstance(value, dict):
        inside = f"{path}." if path else ""
        for field in rule.get("required", []):
            if field not in value:
                at = f"{inside}{field}"
                yield Departure(entry, "required",
                                f"missing required field '{at}'{why('required', at)}", at)
        fields, others = rule.get("properties", {}), rule.get("additionalProperties", True)
        for field, inner in value.items():
            at = f"{inside}{field}"
            if field in fields or isinstance(others, dict):
                yield from departures(inner, fields.get(field, others), schema, entry, at)
            elif not others:
                yield Departure(entry, "additionalProperties",
                                f"unknown field '{at}'; the schema has {', '.join(fields)} there"
                                f"{why('additionalProperties', at)}", at)
    elif isinstance(value, list) and "items" in rule:
        for inner, *place in entries(value, entry, path):
            yield from departures(inner, rule["items"], schema, *place)


class Record(dict):
    """A record as its file has it. Of a field that the file gives more than once the dictionary
    has the last value only, and nothing in it shows that there was another: `twice` does."""

    def __init__(self, fields: dict, twice: list[Departure]):
        super().__init__(fields)
        self.twice = twice


def repeated(pairs) -> dict[str, list]:
    """The fields that these (field, value) pairs give more than once, each with its values."""
    given = {}
    for field, value in pairs:
        given.setdefault(field, []).append(value)
    return {field: values for field, values in given.items() if len(values) > 1}


def more_than_once(at: str, values: list) -> str:
    return (f"{at} is given more than once, first as {shown(values[0])} and last as "
            f"{shown(values[-1])}; it has to be given once, because only the last one would "
            f"count (ADR-0038)")


def objects_in(value, entry: str = "", path: str = ""):
    """Every object in a record with its place, as (object, entry, path)."""
    if isinstance(value, dict):
        yield value, entry, path
        for field, inner in value.items():
            yield from objects_in(inner, entry, f"{path}.{field}" if path else field)
    elif isinstance(value, list):
        for inner, *place in entries(value, entry, path):
            yield from objects_in(inner, *place)


def parsed(text: str) -> tuple:
    """What a JSON text says, and every field that an object in it gives more than once.

    `json.loads` keeps the last value of such a field and drops the others without a word, so
    nobody can see them later. An object that was dropped itself is not in the record: what is
    told is the field that had it."""
    repeats = {}        # by the id of an object: what it repeats, and itself, so the id stays its

    def made(pairs: list) -> dict:
        value = dict(pairs)
        if len(value) < len(pairs):
            repeats[id(value)] = repeated(pairs), value
        return value

    value, twice = json.loads(text, object_pairs_hook=made), []
    for one, entry, path in objects_in(value) if repeats else ():
        for field, values in repeats.get(id(one), ({}, None))[0].items():
            at = f"{path}.{field}" if path else field
            twice.append(Departure(entry, "twice", more_than_once(at, values), at))
    return value, twice


def record_in(path: Path) -> tuple[Record | None, str]:
    """The record in a file, or None and why there is none in it."""
    try:
        record, twice = parsed(path.read_text(encoding="utf-8"))
    except OSError as exc:
        return None, f"it cannot be opened: {exc.strerror}"
    except UnicodeDecodeError as exc:
        return None, f"not UTF-8 text: {exc}"
    except RecursionError:
        return None, "nested too deeply to be read"
    except ValueError as exc:       # an integer with more digits than Python converts is one too
        return None, f"invalid JSON: {exc}"
    if not isinstance(record, dict):
        return None, f"the record is {shown(record)}; it has to be an object"
    return Record(record, twice), ""


class Unclear(Exception):
    """Which file has the record of a name cannot be said, or which of two values that file
    means, and why not (ADR-0036, ADR-0038)."""

    def __init__(self, file: str, why: str):
        super().__init__(f"{file}: {why}")
        self.file = file
        self.why = why


def unnamed(record: Record, field: str) -> str:
    """Why a record does not say which one it is, or nothing where it does."""
    for one in record.twice:
        if (one.entry, one.path) == ("", field):
            return one.words
    return "" if isinstance(record.get(field), str) else f"it has no {field} that is a name"


def named(folder: Path, field: str) -> tuple[list, list]:
    """The records in a folder as (file, record), and the files that do not say which record they
    are, as (file, why). `field` is where this kind of record has its name."""
    found, nameless = [], []
    for path in sorted(folder.glob("*.json")):
        record, why = record_in(path)
        if record is not None:
            why = unnamed(record, field)
        if why:
            nameless.append((path.name, why))
        else:
            found.append((path.name, record))
    return found, nameless


def doubled(found: list, field: str) -> list[Unclear]:
    """What to say of each name that several of these records have, given as (file, record)."""
    kind = field.removesuffix("_id")
    return [Unclear(" and ".join(file for file, record in found if record[field] == name),
                    f"each is the record of {kind} '{name}', and nothing says which one is meant "
                    f"(ADR-0036)")
            for name in used_twice([record for _, record in found], field)]


def the_one(folder: Path, field: str, name: str) -> tuple[str, dict] | None:
    """(file, record) of the record with this name. None where every file has another one.

    Raises `Unclear` where several files have it, where its file gives a field more than once,
    and where none has it and one of them does not say which record it is. A file like that is no
    reason to doubt a record that another file has."""
    found, nameless = named(folder, field)
    found = [(file, record) for file, record in found if record[field] == name]
    for unclear in doubled(found, field):
        raise unclear
    if nameless and not found:
        file, why = nameless[0]
        raise Unclear(file, f"{why}. It may be the one of {field.removesuffix('_id')} '{name}', "
                            f"which no other file describes (ADR-0034)")
    for file, record in found:
        if record.twice:
            raise Unclear(file, str(record.twice[0]))
    return found[0] if found else None


def in_another_unit(robot: dict) -> set:
    """Where a joint's limits have a number in the unit of the other kind of joint, as (entry,
    path)."""
    return {(f"joint '{joint['joint_id']}'", f"limits.{field}")
            for joint in robot.get("joints") or []
            for field in misplaced(joint.get("limits"), joint["type"])}


def told(found, record: dict, wrong_units) -> tuple[list[Departure], bool]:
    """What to say of a record, and whether it has the shape of its schema: no field missing,
    unknown, of the wrong type or given more than once. What the values mean is the next
    question, and it takes a record of that shape. A number out of range, or a name of another
    form, does not end the check. A number too large to work with does (ADR-0040).

    `wrong_units` gives the places, as (entry, path), of the numbers that the caller refuses for
    their unit: for those the range of a unit that they do not have is no second fault."""
    found = list(found)
    shaped = all(one.keyword in JUDGED for one in found)
    elsewhere = wrong_units(record) if shaped else ()
    return [one for one in found if (one.entry, one.path) not in elsewhere], shaped


def filed(path: Path) -> str:
    """A file as the report names it, with the folder it is in: a robot and an actuator can have
    files of one name (ADR-0039)."""
    return f"{path.parent.name}/{path.name}"


def read(path: Path, kind: str, report: Report, wrong_units=lambda record: ()) -> dict | None:
    """The record in a file, held against its schema. None where it has not the schema's shape:
    there the check ends (`told`)."""
    where = filed(path)
    record, fault = record_in(path)
    if record is None:
        report.fail(where, fault)
        return None
    found, shaped = told([*record.twice, *departures(record, schema_of(kind), schema_of(kind))],
                         record, wrong_units)
    for one in found:
        report.fail(f"{where} {one.entry}" if one.entry else where, one.words)
    if not shaped:
        report.warn(where, "the check of this record ends here, at its shape: what its values "
                           "mean has not been looked at")
        return None
    return record


def faults(record: dict, kind: str, parts: tuple) -> tuple[list[Departure], bool]:
    """What is wrong with the parts of a record that somebody is about to read, and with the
    fields that nobody here knows: where it is not what its schema says, and where a number has no
    source, or one that says nothing (ADR-0034). With it, whether those parts have the schema's
    shape.

    A number under another name than the schema's is one that somebody gave and no answer sees.
    So is the first value of a field that the file gives twice, and that counts in every part of
    the record: the answer cannot show it (ADR-0038)."""
    schema = schema_of(kind)
    rule = {**schema, "required": [field for field in schema["required"] if field in parts]}
    given = {field: value for field, value in record.items()
             if field in parts or field not in schema["properties"]}
    found, shaped = told([*getattr(record, "twice", ()), *departures(given, rule, schema)], given,
                         in_another_unit if kind == "robot" else lambda record: ())
    if shaped:
        found += [Departure(what, "source", "no source; a physical claim needs a citation", "")
                  for what in unsourced(given)]
        found += [Departure(what, "source", "its source has no citation", "")
                  for what, source in sources(given, f"the {kind} record")
                  if blank(source["citation"])]
    return found, shaped


def first_fault(record: dict, kind: str, parts: tuple) -> Departure | None:
    """The first of the `faults` of a record. None where there is none."""
    return next(iter(faults(record, kind, parts)[0]), None)


# --------------------------------------------------------------------------- robot

def check_robot(path: Path, report: Report) -> dict | None:
    where = filed(path)
    robot = read(path, "robot", report, in_another_unit)
    if robot is None:
        return None

    check_sources(report, where, "robot", robot)

    # ADR-0019: the author's declaration, never ClawBot's inference.
    policy = robot.get("policy")
    if policy:
        if blank(policy["taxonomy_version"]):
            report.fail(where, f"policy.taxonomy_version says nothing{UNVERSIONED}")
        if not policy.get("declared_by"):
            report.warn(where, "policy has no declared_by — a declaration is a claim a "
                               "person makes, so it has an author rather than a method")
    else:
        report.warn(where, "no policy declaration (PD-5). Every derivation still runs; "
                           "what this blocks is manifest.py --as-project, because "
                           "emitting a fabrication-bound document would make the 'none' "
                           "declaration on your behalf (ADR-0019)")

    # ---- links: exactly one kind (ADR-0006)
    links = {link["link_id"]: link for link in robot["links"]}
    for fault in part_faults(robot):
        report.fail(where, fault)

    base = robot.get("base_link")
    for jid, fault in tree_faults(robot):
        report.fail(f"{where} joint '{jid}'" if jid else where, fault)

    # Named, it has to be there. Left out, it is the only end; a robot with several gets
    # a warning further down, once the tree is known.
    attached = (robot.get("tool") or {}).get("attached_to")
    if attached is not None and attached not in links:
        report.fail(where, f"tool.attached_to '{attached}' is not a declared link")
    check_rpy(report, where, "tool.offset", (robot.get("tool") or {}).get("offset"))

    # A weight left out is no fault here: `hold` says so, when a load is asked for.
    for what in unsourced(robot) + unsourced_sizes(robot):
        report.fail(where, f"{what} has no source; a physical claim needs a citation")

    # ---- joints
    joints: dict[str, dict] = {}
    for joint in robot["joints"]:
        jid, jtype = joint["joint_id"], joint["type"]
        jwhere = f"{where} joint '{jid}'"
        joints[jid] = joint

        # axis: required except fixed, and never the zero vector
        if jtype in NEEDS_AXIS:
            if not joint.get("axis"):
                report.fail(jwhere, f"type '{jtype}' requires an axis")
            elif axis_of(joint) is None:
                report.fail(jwhere, "axis is the zero vector, or not finite")

        # limits
        limits = joint.get("limits")
        for words in limit_faults(joint):
            report.fail(jwhere, words)
        for f in ("lower_rad", "upper_rad"):
            if f not in misplaced(limits, jtype):
                check_rad(report, jwhere, f"limits.{f}", (limits or {}).get(f))

        if jtype in NEEDS_LIMITS_IN_URDF:
            given = misplaced(limits, jtype).values()     # in the wrong unit, which is said above
            unsaid = [f for f in unsaid_stops(limits, jtype) if f not in given]
            if unsaid:
                # Not a failure. This is the honest state ADR-0003 exists to handle.
                report.warn(
                    jwhere,
                    f"type '{jtype}' has no {' and no '.join(unsaid) if limits else 'limits'}: "
                    f"UNKNOWN, never unlimited. Reachability answers 'incomplete' naming this "
                    f"joint, and URDF export refuses (ADR-0003, ADR-0007)",
                )

        check_rpy(report, jwhere, "origin", joint["origin"])

    # ---- mimic (ADR-0008)
    for jid, fault in mimic_faults(robot):
        report.fail(f"{where} joint '{jid}'" if jid else where, fault)
    for jid, joint in joints.items():
        mimic = joint.get("mimic") or {}
        if mimic.get("multiplier") == 0 and mimic.get("joint") in joints:
            report.warn(
                f"{where} joint '{jid}'",
                f"mimic has multiplier 0, so this joint never moves, whatever "
                f"'{mimic['joint']}' does (ADR-0029). A joint that never moves is 'fixed'; a "
                f"multiplier left out is 1",
            )

    # ---- the ends of the tree: one, or the record says which carries the tool
    if base in links:
        several = ends(robot, reached_from(base, robot.get("joints", [])))
        if len(several) > 1 and not attached:
            report.warn(
                where,
                f"{len(several)} ends ({', '.join(several)}) and no tool.attached_to: "
                f"nothing says which link carries the tool, so forward kinematics, reach "
                f"and capacity answer 'incomplete' (ADR-0029)",
            )

    # ---- measured_payload (ADR-0004)
    for i, mp in enumerate(robot.get("measured_payload") or []):
        mwhere = f"{where} measured_payload[{i}]"
        for jid, value in (mp.get("pose_rad") or {}).items():
            if jid not in joints:
                report.fail(mwhere, f"pose names joint '{jid}', which does not exist")
                continue
            if joints[jid].get("type") == "prismatic":
                continue                      # millimetres for a prismatic joint
            if abs(value) > RAD_LIMIT:        # the schema cannot tell which of the two it is
                report.fail(mwhere, f"pose_rad.{jid} = {value} is outside +/-4*pi "
                                    f"({RAD_LIMIT:.3f}). {in_degrees(value)}")
            check_rad(report, mwhere, f"pose_rad.{jid}", value)
        if blank(mp["how_measured"]):
            report.fail(mwhere, "measured payload has no how_measured (ADR-0004)")
        if mp.get("sustained") is None:
            report.warn(mwhere, "sustained not declared — a mass lifted once is not a "
                                "mass the mechanism can hold")

    return {"robot": robot, "links": links, "joints": joints}


# ----------------------------------------------------------------------- actuator

def check_actuator(path: Path, report: Report) -> str | None:
    where = filed(path)
    act = read(path, "actuator", report)
    if act is None:
        return None

    check_sources(report, where, "actuator", act)

    # The voltage is the index of a row, not an annotation, so a second row at the same one makes
    # both unlookupable (ADR-0014). A stepper's torque is set by the current per phase, so that is
    # what its rows are looked up by (ADR-0023).
    holding = act.get("holding_torque_nm") or []
    for field, index, unit in [*((f, "at_volts", "V") for f in BY_VOLTAGE),
                               ("holding_torque_nm", "at_amps", "A")]:
        for at, rows in Counter(row[index] for row in act.get(field) or []).items():
            if rows > 1:
                report.fail(where, f"{field} has two rows at {at} {unit} — that is the index a "
                                   f"derivation looks the row up by")

    # Newtons are not newton-metres (ADR-0025). Unlike the stall/holding mixup
    # below, which is two conventions for one quantity and is reported, this is a
    # unit error: it is refused. A linear actuator does not produce a torque and a
    # rotary one does not produce a force, whatever the mechanism downstream does
    # with it.
    LINEAR = "linear-actuator"
    kind_now = act.get("type")
    torque_fields = ("stall_torque_nm", "continuous_torque_nm", "holding_torque_nm")
    force_fields = ("stall_force_n", "continuous_force_n")
    if kind_now == LINEAR:
        for f in torque_fields:
            if act.get(f):
                report.fail(where, f"type 'linear-actuator' carries {f}. A linear "
                                   f"actuator's output is a FORCE in newtons, not a "
                                   f"torque in newton-metres. Use stall_force_n or "
                                   f"continuous_force_n (ADR-0025)")
    else:
        for f in force_fields:
            if act.get(f):
                report.fail(where, f"type {kind_now!r} carries {f}. Only a "
                                   f"linear-actuator produces a force; a rotary "
                                   f"actuator's output is a torque (ADR-0025)")

    # Continuous force obeys the rules continuous torque obeys.
    stall_f = {row["at_volts"]: row["value"] for row in act.get("stall_force_n") or []}
    for row in act.get("continuous_force_n") or []:
        volts, how = row["at_volts"], row["how_determined"]
        if blank(how):
            report.fail(where, f"continuous_force_n at {volts} V has no "
                               f"how_determined (ADR-0004, ADR-0025)")
        elif RULE_OF_THUMB.search(how):
            report.fail(where, f"continuous_force_n at {volts} V determined by a rule "
                               f"of thumb; that is a guess wearing a citation")
        if volts in stall_f and row["value"] >= stall_f[volts]:
            report.fail(where, f"continuous_force_n at {volts} V is not less than "
                               f"stall_force_n at the same voltage")
    if act.get("stall_force_n") and not act.get("continuous_force_n"):
        report.warn(where, "stall force only, continuous is null: capacity is "
                           "underivable and that is the honest answer (ADR-0004)")

    # The two headline fields are indexed differently because the actuators are
    # driven differently. Using the wrong one is not a schema error -- both are
    # legal shapes -- so it is reported rather than refused.
    kind = act.get("type")
    if kind in ("stepper", "bldc") and act.get("stall_torque_nm"):
        report.warn(where, f"type '{kind}' with stall_torque_nm: a current-controlled "
                           f"actuator publishes HOLDING torque against current, not "
                           f"stall against voltage. See holding_torque_nm (ADR-0023)")
    if kind in ("hobby-servo", "smart-servo") and holding:
        report.warn(where, f"type '{kind}' with holding_torque_nm: a voltage-driven "
                           f"servo publishes stall torque against voltage. See "
                           f"stall_torque_nm (ADR-0014, ADR-0023)")
    if not any((act.get("stall_torque_nm"), act.get("continuous_torque_nm"), holding,
                act.get("stall_force_n"), act.get("continuous_force_n"))):
        report.warn(where, "no torque or force figure of any kind: this actuator can size nothing, "
                           "and every capacity answer naming it is 'incomplete'. Legitimate "
                           "for a part no datasheet describes (ADR-0024); measuring one is "
                           "what closes it")
    if holding and not act.get("continuous_torque_nm"):
        report.warn(where, "holding torque only, continuous is null: capacity is "
                           "underivable and that is the honest answer (ADR-0004)")

    cont = act.get("continuous_torque_nm") or []
    stall = {row["at_volts"]: row["value"] for row in act.get("stall_torque_nm") or []}
    for row in cont:
        volts, how = row["at_volts"], row["how_determined"]
        if blank(how):
            report.fail(where, f"continuous_torque_nm at {volts} V has no "
                               f"how_determined (ADR-0004)")
        elif RULE_OF_THUMB.search(how):
            report.fail(
                where,
                f"continuous_torque_nm at {volts} V has a how_determined that reads "
                f"like a rule of thumb ({how!r}). ADR-0004: only a datasheet continuous "
                f"rating or a measurement with its method. A fraction of stall torque "
                f"is a guess wearing a citation",
            )
        if not row.get("thermal_basis"):
            report.warn(where, f"continuous_torque_nm at {volts} V has no thermal_basis "
                               f"— a torque held for ten seconds is not a continuous one")
        if volts in stall and row["value"] >= stall[volts]:
            report.fail(where, f"continuous_torque_nm at {volts} V is not less than "
                               f"stall_torque_nm at the same voltage")
    if not cont and act.get("stall_torque_nm"):
        report.warn(where, "stall torque only, continuous is null: capacity is "
                           "underivable and that is the honest answer (ADR-0004)")

    travel = act.get("travel") or {}
    for f in ("lower_rad", "upper_rad"):
        check_rad(report, where, f"travel.{f}", travel.get(f))
    for words in reversed_ends(travel):
        report.fail(where, f"travel.{words}")

    gearbox = act.get("gearbox") or {}
    check_rad(report, where, "gearbox.backlash_rad", gearbox.get("backlash_rad"), most=math.inf)
    if gearbox.get("backlash_rad") == 0:
        report.warn(where, "gearbox.backlash_rad is 0 — absent means UNKNOWN; a "
                           "measured zero is extraordinary and needs its method")

    # ADR-0018: a value may describe a product line or the unit on your bench.
    for row in gearbox.get("measured_efficiency") or []:
        speed = row.get("input_speed_rad_s")
        if blank(row["how_determined"]):
            report.fail(where, "measured_efficiency row has no how_determined")
        if speed == 0:
            report.warn(
                where,
                "measured_efficiency at zero input speed: published efficiency curves "
                "describe a gearbox that is TURNING. What governs a stationary geartrain "
                "is starting and backdriving torque, which are different quantities "
                "(ADR-0018)")
    # ADR-0021: ranges whose two ends answer opposite questions.
    for field in ("starting_torque_nm", "backdriving_torque_nm"):
        rng = gearbox.get(field)
        if not rng:
            continue
        lo, hi = rng.get("min"), rng.get("max")
        if lo is not None and hi is not None and lo > hi:
            report.fail(where, f"gearbox.{field} has min {lo} above max {hi}")
        elif lo is not None and hi is not None and lo == hi:
            report.warn(
                where,
                f"gearbox.{field} has min == max, which is a value wearing a range. "
                f"If the vendor really publishes one figure, say so in how_determined "
                f"— unit-to-unit variation is the reason this field is a range "
                f"(ADR-0021)")
        how_rng = rng["how_determined"]
        if blank(how_rng):
            report.fail(where, f"gearbox.{field} has no how_determined")
        elif NON_STATEMENT.match(how_rng):
            report.fail(
                where,
                f"gearbox.{field} has a how_determined that states nothing "
                f"({how_rng!r}). A range is stored rather than collapsed because the "
                f"vendor explained its ends; where they did not, the figure is ABSENT "
                f"and the published span goes in note. Absent says 'nobody knows what "
                f"these ends mean', which is true. This field says 'they were "
                f"explained', which would not be (ADR-0021, ADR-0026)")

    # ADR-0027: a ceiling refuses, it never sizes.
    limit = gearbox.get("torque_limit")
    if limit:
        cont_lim = limit.get("continuous_nm")
        inter = limit.get("intermittent_nm")
        if cont_lim is not None and inter is not None and inter < cont_lim:
            report.fail(where, f"gearbox.torque_limit has intermittent_nm {inter} below "
                               f"continuous_nm {cont_lim}; an intermittent limit that is "
                               f"lower than the continuous one is not an intermittent limit")
        how_lim = limit["how_determined"]
        if blank(how_lim):
            report.fail(where, "gearbox.torque_limit has no how_determined")
        elif NON_STATEMENT.match(how_lim):
            report.fail(where, f"gearbox.torque_limit has a how_determined that states "
                               f"nothing ({how_lim!r}) (ADR-0026)")
        # The cross-check that makes this field earn its place today.
        for row in cont:
            if cont_lim is not None and row.get("value", 0) > cont_lim:
                report.fail(
                    where,
                    f"continuous_torque_nm at {row.get('at_volts')} V is "
                    f"{row.get('value')} N.m, above the gearbox's continuous ceiling of "
                    f"{cont_lim}. The vendor said do not exceed it; recording a "
                    f"sustained torque above it claims the geartrain tolerates what "
                    f"its maker said it should not (ADR-0027)")
        if not cont:
            report.warn(where, "a gearbox ceiling with no continuous_torque_nm: capacity "
                               "is still underivable, but a required torque ABOVE the "
                               "ceiling is a sound refusal (ADR-0015, ADR-0027)")

    if gearbox.get("spread_pct") is not None and gearbox.get("basis") is None:
        report.warn(where, "gearbox.spread_pct is declared with no basis — a spread is a "
                           "statement about a population, so the basis should say "
                           "'model-typical'")
    if gearbox.get("basis") == "model-typical" and gearbox.get("spread_pct") is None:
        report.warn(where, "gearbox.basis is model-typical with no spread_pct: the "
                           "figure describes a population of unknown width. Absent means "
                           "UNKNOWN, not zero (ADR-0018)")

    return act.get("actuator_id")


# ----------------------------------------------------------- assembly and harness

def check_assembly(path: Path, report: Report, robots: dict) -> None:
    where = filed(path)
    asm = read(path, "assembly", report)
    if asm is None:
        return

    check_sources(report, where, "assembly", asm)
    model = robots.get(asm.get("robot_id"))
    if asm.get("robot_id") and model is None:
        report.warn(where, f"robot_id '{asm.get('robot_id')}' has no complete record in "
                           f"data/robots/, so this file was not checked against it")

    steps = asm.get("steps") or []
    for sid in used_twice(steps, "step_id"):
        report.fail(where, f"step_id '{sid}' is the name of more than one step, so a depends_on "
                           f"with this name does not say which one comes first (ADR-0011)")
    waits_for: dict[str, list[str]] = {step["step_id"]: [] for step in steps}
    for step in steps:
        swhere = f"{where} step '{step['step_id']}'"
        waits_for[step["step_id"]] += step.get("depends_on") or []
        for dep in step.get("depends_on") or []:
            if dep not in waits_for:
                report.fail(swhere, f"depends_on '{dep}', which is not a step")
        if model:
            for lid in step.get("joins") or []:
                if lid not in model["links"]:
                    report.fail(swhere, f"joins link '{lid}', not in the robot record")
        for fault in fastener_faults(step):
            report.fail(swhere, fault)
        for f in step.get("fasteners") or []:
            if not f.get("torque_nm") and step.get("irreversible"):
                report.warn(swhere, "irreversible step with an untorqued fastener — "
                                    "absent means UNKNOWN, not hand tight (ADR-0011)")

    # DAG (ADR-0011)
    state: dict[str, int] = {}

    def visit(sid: str) -> bool:
        if state.get(sid) == 1:
            return False
        if state.get(sid) == 2:
            return True
        state[sid] = 1
        for dep in waits_for[sid]:
            if dep in waits_for and not visit(dep):
                return False
        state[sid] = 2
        return True

    for sid in waits_for:
        if not visit(sid):
            report.fail(where, f"step dependency cycle involving '{sid}' (ADR-0011)")
            break

    mbt = asm.get("measured_build_time")
    if mbt and blank(mbt["how_measured"]):
        report.fail(where, "measured_build_time has no how_measured (ADR-0011)")


def check_harness(path: Path, report: Report, robots: dict) -> None:
    def types_in(h: dict) -> dict[str, str]:
        joints = robots[h["robot_id"]]["joints"] if h["robot_id"] in robots else {}
        return {jid: joint["type"] for jid, joint in joints.items()}

    where = filed(path)
    h = read(path, "harness", report, lambda h: {
        (f"run '{run['run_id']}'", f"travel_limit[{i}].{field}") for run in h.get("routing", [])
        for i, tl in enumerate(run.get("travel_limit") or [])
        for field in misplaced(tl, types_in(h).get(tl["joint_id"]))})
    if h is None:
        return

    check_sources(report, where, "harness", h)
    model = robots.get(h["robot_id"])
    if model is None:
        report.warn(where, f"robot_id '{h['robot_id']}' has no complete record in "
                           f"data/robots/, so this file was not checked against it")

    types = types_in(h)
    never = still(model["robot"]["joints"]) if model else {}
    seen_addr: dict[tuple, str] = {}
    driven: set[str] = set()
    for ch in h.get("channels") or []:
        jid = ch.get("joint_id")
        cwhere = f"{where} channel for '{jid}'"
        if model and jid not in model["joints"]:
            report.fail(cwhere, f"joint '{jid}' is not in the robot record")
        if jid in driven:
            report.fail(cwhere, f"joint '{jid}' is driven by two channels")
        driven.add(jid)
        check_rad(report, cwhere, "zero_offset_rad", ch.get("zero_offset_rad"))
        if ch.get("bus_address") is not None:
            key = (ch.get("bus"), ch.get("bus_address"))
            if key in seen_addr:
                report.fail(cwhere, f"bus address {key[1]} on {key[0]} is already used "
                                    f"by joint '{seen_addr[key]}'")
            seen_addr[key] = jid
        if ch.get("inverted") is None:
            report.warn(cwhere, "inverted not declared — the most common reason a "
                                "correct model drives a mechanism into its end stop")

    for rid in used_twice(h.get("routing"), "run_id"):
        report.fail(where, f"run_id '{rid}' is the name of more than one cable run, so a message "
                           f"about it does not say which one is meant (ADR-0012)")
    for run in h.get("routing") or []:
        rwhere = f"{where} run '{run.get('run_id')}'"
        crossed = run.get("crosses") or []
        if model:
            for jid in crossed:
                if jid not in model["joints"]:
                    report.fail(rwhere, f"crosses joint '{jid}', not in the robot record")
        full = run.get("permits_full_travel")
        left_open = [jid for jid in unsaid_joints(sourced(run, h)) if jid not in never]
        if left_open:
            report.warn(
                rwhere,
                f"crosses joint {', '.join(f'{jid!r}' for jid in left_open)} with "
                f"permits_full_travel {shown(full)}{' on a placeholder' if full else ''} and no "
                f"travel_limit there: "
                + ("it stops somewhere, and nobody has said where" if full is False else
                   "NOBODY CHECKED")
                + ". Reachability over this robot over-claims and must say so (ADR-0012, ADR-0040)",
            )
        for tl in run.get("travel_limit") or []:
            jid, jtype = tl["joint_id"], types.get(tl["joint_id"])
            what = f"travel_limit of joint '{jid}'"
            if blank(tl["how_determined"]):
                report.fail(rwhere, "travel_limit has no how_determined (ADR-0012)")
            if model and jtype is None:
                report.fail(rwhere, f"{what}, not in the robot record")
            wrong = misplaced(tl, jtype)
            if wrong:
                report.fail(rwhere, f"{what}: {misplaced_detail(wrong, jtype)}")
            for words in reversed_ends(tl):
                report.fail(rwhere, f"{what}: {words}")
            stop = (jid, sourced(tl, sourced(run, h)), f"cable run '{run.get('run_id')}'")
            for _, words in past_a_stop(model["robot"], [stop]) if model else ():
                report.fail(rwhere, f"joint '{jid}' {words}")
            unsaid = [f for f in unsaid_stops(tl, jtype) if f not in wrong.values()]
            if unsaid and jtype in NEEDS_AXIS and jid not in never:
                report.warn(rwhere, f"{what} has no {' and no '.join(unsaid)}: nobody has said how "
                                    f"far the cable lets the joint go that way, so an answer over "
                                    f"this robot over-claims and says so (ADR-0012)")
            for f in ("lower_rad", "upper_rad"):
                if f not in wrong:
                    check_rad(report, rwhere, f"travel_limit.{f}", tl.get(f))


# ----------------------------------------------------------------------------- data

def check_data(data: Path, report: Report) -> dict[str, int]:
    """Every record under `data`, and the references between them. Returns how many
    records of each kind there were.

    The command line and the MCP server both ask here, so neither can call a
    record valid that the other one faults.
    """
    robots: dict[str, dict] = {}
    actuator_ids: set[str] = set()
    counts = {}

    def each(directory: str, kind: str, check) -> None:
        files = sorted((data / directory).glob("*.json"))
        for path in files:
            check(path)
        counts[kind] = len(files)
        field = f"{kind}_id"
        found = [(f"{directory}/{file}", record)
                 for file, record in named(data / directory, field)[0]]
        for unclear in doubled(found, field):
            report.fail(unclear.file, unclear.why)

    def robot_in(path: Path) -> None:
        model = check_robot(path, report)
        if model:
            robots[model["robot"].get("robot_id")] = {**model, "file": filed(path)}

    def actuator_in(path: Path) -> None:
        actuator_id = check_actuator(path, report)
        if actuator_id:
            actuator_ids.add(actuator_id)

    each("robots", "robot", robot_in)
    each("actuators", "actuator", actuator_in)

    # every actuator_id a joint names must exist in data/actuators/
    for model in robots.values():
        for jid, joint in model["joints"].items():
            aid = joint.get("actuator_id")
            if aid and aid not in actuator_ids:
                report.fail(f"{model['file']} joint '{jid}'",
                            f"actuator_id '{aid}' is not in data/actuators/")

    each("assemblies", "assembly", lambda path: check_assembly(path, report, robots))
    each("harnesses", "harness", lambda path: check_harness(path, report, robots))
    return counts


# ----------------------------------------------------------------------------- main

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "data")
    args = parser.parse_args()

    report = Report()
    counts = check_data(args.data, report)

    for failure in report.failures:
        print(f"FAIL {failure}")
    for warning in report.warnings:
        print(f"warn {warning}")

    plural = {"robot": "robots", "actuator": "actuators",
              "assembly": "assemblies", "harness": "harnesses"}
    described = ", ".join(
        f"{n} {k if n == 1 else plural[k]}" for k, n in counts.items())
    print(f"\nchecked {described}")
    if report.todo_sources:
        print(f"{report.todo_sources} TODO(source) placeholder(s) — no answer may use one "
              f"until it is replaced, which is what they are for")
    if not any(counts.values()):
        print("nothing to check: data/ is empty on purpose until a real mechanism "
              "with real datasheets arrives (see data/robots/README.md)")
    print("all valid" if not report.failures
          else f"{len(report.failures)} problem(s)")
    return 1 if report.failures else 0


if __name__ == "__main__":
    sys.exit(main())
