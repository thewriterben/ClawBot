#!/usr/bin/env python3
"""Validate robots, actuators, assemblies and harnesses — and the claims they make.

    python scripts/validate.py [--data <dir>]

Structure is the easy half and the JSON Schema files already describe it. What a
schema cannot express is the half that matters here:

* **The graph is a tree.** A robot's joints must form a tree rooted at
  `base_link` — every link reachable, no cycles, no second root. JSON Schema
  cannot see across array elements, so this is the first thing checked.
* **Radians are hostile to hand-authoring.** `1.5708` is not a number anyone
  recognises as a right angle, and a typed `90` in a `_rad` field is a plausible
  mistake. ADR-0005 accepted that cost and named the range check as "the main
  defence this decision leaves standing". It is implemented here, plus a
  *warning* for the middle cases a range check cannot catch.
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
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
RAD_LIMIT = 4 * math.pi                      # +/- 4*pi, the schema's own bound
NEEDS_AXIS = {"revolute", "continuous", "prismatic"}
NEEDS_LIMITS_IN_URDF = {"revolute", "prismatic"}
UNBOUNDED_BASE = {"floating", "planar"}      # ADR-0009: no meaningful limits
JOINT_TYPES = {"revolute", "continuous", "prismatic", "fixed", "floating", "planar"}
# What the four numbers of a limit are measured in, by how the joint moves (ADR-0032). The keys
# are URDF's names for them.
TURNS = {"lower": "lower_rad", "upper": "upper_rad",
         "effort": "effort_nm", "velocity": "velocity_rad_s"}
SLIDES = {"lower": "lower_mm", "upper": "upper_mm",
          "effort": "effort_n", "velocity": "velocity_mm_s"}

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
                  if j.get("type") in NEEDS_LIMITS_IN_URDF
                  and cites_placeholder((j.get("limits") or {}).get("source"))]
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


def tree_faults(robot: dict) -> list[tuple[str, str]]:
    """Where links and joints are not one tree from base_link on (ADR-0008): each time the joint at
    fault, or "" for the robot as a whole, and what is wrong. The URDF import and export ask here."""
    links = {link.get("link_id") for link in robot.get("links", [])} - {None}
    base, faults, above = robot.get("base_link"), [], {}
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


def require_source(report: Report, where: str, what: str, source) -> None:
    """Asked only where a record must have one. What it says, `check_sources` reads."""
    if source is None:
        report.fail(where, f"{what} has no source; a physical claim needs a citation")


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


def check_sources(report: Report, where: str, kind: str, record: dict) -> None:
    """Every source in the record has a citation. TODO(source) counts and is reported.

    This walks the record instead of asking place by place, because a placeholder that
    nobody counts looks like a number that somebody has vouched for.
    """
    for what, source in sources(record, kind):
        citation = (source.get("citation") or "") if isinstance(source, dict) else None
        if not isinstance(citation, str):
            report.fail(where, f"{what} has a source of the wrong type; "
                               f"schema/{kind}.schema.json has the types")
        elif not citation.strip():
            report.fail(where, f"{what} has a source with no citation")
        elif cites_placeholder(source):
            report.todo_sources += 1
            report.warn(where, f"{what} cites TODO(source) — a placeholder, and no answer "
                               f"may use it (ADR-0028)")


def check_rad(report: Report, where: str, field: str, value) -> None:
    """The main defence ADR-0005 leaves standing, plus the case it cannot catch."""
    if value is None:
        return
    if not isinstance(value, (int, float)):
        report.fail(where, f"{field} is not a number")
        return
    if abs(value) > RAD_LIMIT:
        report.fail(
            where,
            f"{field} = {value} is outside +/-4*pi ({RAD_LIMIT:.3f}). "
            f"If this is degrees, it is {math.radians(value):.4f} rad",
        )
        return
    # 6.29 < |v| <= 4*pi is legal (multi-turn) but 90, 180, 45 are not in range at
    # all, so the dangerous survivors are small integers: 3 is plausibly 3 rad and
    # plausibly a typo for 30 degrees. open-questions.md #4 names this exactly.
    if isinstance(value, int) and 2 <= abs(value) <= 12:
        report.warn(
            where,
            f"{field} = {value} is a bare integer in radians ({math.degrees(value):.1f} deg). "
            f"In range, so not refused — but if degrees were meant this is the error "
            f"ADR-0005's range check cannot catch",
        )


# --------------------------------------------------------------------------- robot

def check_robot(path: Path, report: Report) -> dict | None:
    where = path.name
    try:
        robot = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        report.fail(where, f"invalid JSON: {exc}")
        return None

    missing = [field for field in ("schema_version", "robot_id", "kind", "base_link",
                                   "links", "joints") if field not in robot]
    for field in missing:
        report.fail(where, f"missing required field '{field}'")
    if missing:       # this record's own; the report also holds the ones before it
        return None

    require_source(report, where, "robot", robot.get("source"))
    check_sources(report, where, "robot", robot)

    # ADR-0019: the author's declaration, never ClawBot's inference.
    policy = robot.get("policy")
    if policy:
        if not (policy.get("taxonomy_version") or "").strip():
            report.fail(where, "policy declares categories with no taxonomy_version. A "
                               "category id without the version of the list it came "
                               "from is a string whose meaning lives somewhere else")
        if not policy.get("categories"):
            report.fail(where, "policy is present with no categories; omit the field "
                               "entirely rather than declaring nothing")
        if not policy.get("declared_by"):
            report.warn(where, "policy has no declared_by — a declaration is a claim a "
                               "person makes, so it has an author rather than a method")
    else:
        report.warn(where, "no policy declaration (PD-5). Every derivation still runs; "
                           "what this blocks is manifest.py --as-project, because "
                           "emitting a fabrication-bound document would make the 'none' "
                           "declaration on your behalf (ADR-0019)")

    # ---- links: exactly one kind (ADR-0006)
    links: dict[str, dict] = {}
    for link in robot.get("links", []):
        lid = link.get("link_id", "<unnamed>")
        if not ID_RE.match(lid or ""):
            report.fail(where, f"link id '{lid}' is not a lowercase slug")
        if lid in links:
            report.fail(where, f"duplicate link_id '{lid}'")
        links[lid] = link
        kinds = [k for k in ("part_id", "make", "provenance_ref") if link.get(k)]
        if len(kinds) != 1:
            report.fail(
                where,
                f"link '{lid}' declares {len(kinds)} of part_id/make/provenance_ref; "
                f"exactly one is required (ADR-0006)",
            )

    base = robot.get("base_link")
    for jid, fault in tree_faults(robot):
        report.fail(f"{where} joint '{jid}'" if jid else where, fault)

    # Named, it has to be there. Left out, it is the only end; a robot with several gets
    # a warning further down, once the tree is known.
    attached = (robot.get("tool") or {}).get("attached_to")
    if attached is not None and attached not in links:
        report.fail(where, f"tool.attached_to '{attached}' is not a declared link")

    # Left out, it is `hold` that says so, when a load is asked for. Half given is wrong.
    parts = [(f"link '{link.get('link_id')}'", link) for link in robot.get("links", [])]
    for name, part in [*parts, ("the tool", robot.get("tool") or {})]:
        if "center_of_mass_mm" in part and center_of_mass(part) is None:
            report.fail(where, f"{name}: center_of_mass_mm needs x, y and z, each a finite number. "
                               f"A coordinate that nobody gave is unknown, not zero (ADR-0031)")
        # A weight, where it sits and where a tool ends are claims about hardware, a zero
        # included. A link without a weight and a tool with an empty offset claim nothing.
        if part.get("offset") or any(part.get(field) is not None
                                     for field in ("mass_g", "center_of_mass_mm")):
            require_source(report, where, name, part.get("source"))

    # ---- joints
    joints: dict[str, dict] = {}
    for joint in robot.get("joints", []):
        jid = joint.get("joint_id", "<unnamed>")
        jwhere = f"{where} joint '{jid}'"
        if jid in joints:
            report.fail(where, f"duplicate joint_id '{jid}'")
        joints[jid] = joint

        jtype = joint.get("type")
        if jtype not in JOINT_TYPES:
            report.fail(jwhere, f"type '{jtype}' is not one of URDF's six")

        require_source(report, jwhere, "joint", joint.get("source"))

        # axis: required except fixed, and never the zero vector
        if jtype in NEEDS_AXIS:
            if not joint.get("axis"):
                report.fail(jwhere, f"type '{jtype}' requires an axis")
            elif axis_of(joint) is None:
                report.fail(jwhere, "axis is the zero vector, or not finite")

        # limits
        limits = joint.get("limits")
        if limits:
            if jtype in UNBOUNDED_BASE:
                report.fail(
                    jwhere,
                    f"type '{jtype}' carries limits; its travel is bounded by an "
                    f"environment, which this repo does not model (ADR-0009)",
                )
            stops = [f for f in ("lower_rad", "upper_rad", "lower_mm", "upper_mm")
                     if limits.get(f) is not None]
            if jtype == "continuous" and stops:
                report.fail(
                    jwhere,
                    f"type 'continuous' carries {', '.join(stops)}; it turns without "
                    f"stops. A joint that turns between stops is 'revolute', and what a "
                    f"cable allows goes in the harness record (ADR-0012)",
                )
            wrong = misplaced(limits, jtype)
            if jtype == "continuous":
                wrong = {f: own for f, own in wrong.items() if f not in stops}
            if wrong:
                report.fail(jwhere, f"limits: {misplaced_detail(wrong, jtype)}")
            for f in ("lower_rad", "upper_rad"):
                if f not in wrong:
                    check_rad(report, jwhere, f"limits.{f}", limits.get(f))
            lo, hi = limits.get("lower_rad"), limits.get("upper_rad")
            if lo is not None and hi is not None and lo > hi:
                report.fail(jwhere, f"limits.lower_rad ({lo}) exceeds upper_rad ({hi})")
            lo, hi = limits.get("lower_mm"), limits.get("upper_mm")
            if lo is not None and hi is not None and lo > hi:
                report.fail(jwhere, f"limits.lower_mm ({lo}) exceeds upper_mm ({hi})")
            require_source(report, jwhere, "joint limits", limits.get("source"))
        elif jtype in NEEDS_LIMITS_IN_URDF:
            # Not a failure. This is the honest state ADR-0003 exists to handle.
            report.warn(
                jwhere,
                f"type '{jtype}' has no limits: UNKNOWN, never unlimited. Reachability "
                f"answers 'incomplete' naming this joint, and URDF export refuses "
                f"(ADR-0003, ADR-0007)",
            )

        if joint.get("origin", {}).get("rpy_rad"):
            for k in ("r", "p", "y"):
                check_rad(report, jwhere, f"origin.rpy_rad.{k}",
                          joint["origin"]["rpy_rad"].get(k))

    # ---- mimic (ADR-0008)
    for jid, joint in joints.items():
        mimic = joint.get("mimic")
        if not mimic:
            continue
        jwhere = f"{where} joint '{jid}'"
        target = mimic.get("joint")
        if target not in joints:
            report.fail(jwhere, f"mimic names joint '{target}', which does not exist")
            continue
        if target == jid:
            report.fail(jwhere, "mimic names itself")
        if joints[target].get("type") == "fixed":
            report.fail(jwhere, f"mimic names fixed joint '{target}', which never moves")
        if joint.get("type") == "fixed":
            report.fail(jwhere, "a fixed joint cannot mimic; it has no value to follow")
        if mimic.get("multiplier") == 0:
            report.warn(
                jwhere,
                f"mimic has multiplier 0, so this joint never moves, whatever '{target}' "
                f"does, and nothing checks where it stands against its limits (ADR-0029). "
                f"A joint that never moves is 'fixed'; a multiplier left out is 1",
            )

    # mimic cycles
    for jid in joints:
        seen, cur = set(), jid
        while cur and (m := joints.get(cur, {}).get("mimic")):
            cur = m.get("joint")
            if cur in seen or cur == jid:
                report.fail(where, f"mimic cycle involving joint '{jid}' (ADR-0008)")
                break
            seen.add(cur)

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
            check_rad(report, mwhere, f"pose_rad.{jid}", value)
        if not (mp.get("how_measured") or "").strip():
            report.fail(mwhere, "measured payload has no how_measured (ADR-0004)")
        if mp.get("sustained") is None:
            report.warn(mwhere, "sustained not declared — a mass lifted once is not a "
                                "mass the mechanism can hold")

    return {"robot": robot, "links": links, "joints": joints}


# ----------------------------------------------------------------------- actuator

def check_actuator(path: Path, report: Report) -> str | None:
    where = path.name
    try:
        act = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        report.fail(where, f"invalid JSON: {exc}")
        return None

    for field in ("schema_version", "actuator_id", "type"):
        if field not in act:
            report.fail(where, f"missing required field '{field}'")
    require_source(report, where, "actuator", act.get("source"))
    check_sources(report, where, "actuator", act)

    # Voltage-indexed arrays (ADR-0014). The voltage is the index, not an
    # annotation, so a duplicate or missing one makes the row unlookupable.
    for field in ("stall_torque_nm", "continuous_torque_nm", "no_load_speed_rad_s",
                  "stall_force_n", "continuous_force_n"):
        rows = act.get(field)
        if rows is None:
            continue
        if not isinstance(rows, list):
            report.fail(where, f"{field} is not an array. Torque against voltage is a "
                               f"curve and one point on it is not the figure (ADR-0014)")
            continue
        seen_volts = set()
        for row in rows:
            volts = row.get("at_volts")
            if volts is None:
                report.fail(where, f"{field} row has no at_volts; a torque or speed "
                                   f"figure without its supply voltage is not a figure")
            elif volts in seen_volts:
                report.fail(where, f"{field} has two rows at {volts} V — the voltage "
                                   f"is the index a derivation looks the row up by")
            else:
                seen_volts.add(volts)

    # Current-indexed rows (ADR-0023). Same rule, different index: a stepper's
    # torque is set by current per phase, and its datasheet's "rated voltage" is
    # just current times phase resistance.
    holding = act.get("holding_torque_nm")
    if holding is not None:
        if not isinstance(holding, list):
            report.fail(where, "holding_torque_nm is not an array (ADR-0023)")
            holding = []
        seen_amps = set()
        for row in holding:
            # The schema says additionalProperties: false, but this validator is
            # hand-rolled and stdlib-only, so the rule is stated here where the
            # failure can explain itself.
            if "at_volts" in row:
                report.fail(where, "holding_torque_nm row carries at_volts. A stepper "
                                   "datasheet's 'rated voltage' is rated current times "
                                   "phase resistance - for the 17HS19-2004S1, 2.0 A x "
                                   "1.4 ohm = 2.8 V - so it is not the supply the motor "
                                   "runs on, and admitting it here would let at_volts "
                                   "mean two different quantities in one schema. A real "
                                   "supply voltage belongs in electrical (ADR-0023)")
            amps = row.get("at_amps")
            if amps is None:
                report.fail(where, "holding_torque_nm row has no at_amps; a holding "
                                   "torque without its current is not a figure (ADR-0023)")
            elif amps in seen_amps:
                report.fail(where, f"holding_torque_nm has two rows at {amps} A — the "
                                   f"current is the index a lookup uses")
            else:
                seen_amps.add(amps)
    holding = holding or []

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
    elif kind_now is not None:
        for f in force_fields:
            if act.get(f):
                report.fail(where, f"type {kind_now!r} carries {f}. Only a "
                                   f"linear-actuator produces a force; a rotary "
                                   f"actuator's output is a torque (ADR-0025)")

    # Continuous force obeys the rules continuous torque obeys.
    stall_f = {r.get("at_volts"): r.get("value")
               for r in (act.get("stall_force_n") or [])
               if isinstance(r, dict)}
    for row in (act.get("continuous_force_n") or []):
        volts = row.get("at_volts")
        how = (row.get("how_determined") or "").strip()
        if not how:
            report.fail(where, f"continuous_force_n at {volts} V has no "
                               f"how_determined (ADR-0004, ADR-0025)")
        elif RULE_OF_THUMB.search(how):
            report.fail(where, f"continuous_force_n at {volts} V determined by a rule "
                               f"of thumb; that is a guess wearing a citation")
        if volts in stall_f and row.get("value", 0) >= stall_f[volts]:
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

    # Guarded: a non-list here was already reported above, and iterating a dict
    # would yield its keys and crash on the next .get().
    cont = act.get("continuous_torque_nm")
    cont = cont if isinstance(cont, list) else []
    stall_rows = act.get("stall_torque_nm")
    stall = {r.get("at_volts"): r.get("value")
             for r in (stall_rows if isinstance(stall_rows, list) else [])}
    for row in cont:
        volts = row.get("at_volts")
        how = (row.get("how_determined") or "").strip()
        if not how:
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
        if volts in stall and row.get("value", 0) >= stall[volts]:
            report.fail(where, f"continuous_torque_nm at {volts} V is not less than "
                               f"stall_torque_nm at the same voltage")
    if not cont and act.get("stall_torque_nm"):
        report.warn(where, "stall torque only, continuous is null: capacity is "
                           "underivable and that is the honest answer (ADR-0004)")

    travel = act.get("travel") or {}
    for f in ("lower_rad", "upper_rad"):
        check_rad(report, where, f"travel.{f}", travel.get(f))

    gearbox = act.get("gearbox") or {}
    if gearbox.get("backlash_rad") == 0:
        report.warn(where, "gearbox.backlash_rad is 0 — absent means UNKNOWN; a "
                           "measured zero is extraordinary and needs its method")
    if "efficiency" in gearbox:
        report.fail(where, "gearbox.efficiency is a scalar and was removed (ADR-0018). "
                           "Efficiency varies with input speed, ratio, load, temperature "
                           "and lubricant — use measured_efficiency, which requires the "
                           "operating point that makes a figure mean something")

    # ADR-0018: a value may describe a product line or the unit on your bench.
    for row in gearbox.get("measured_efficiency") or []:
        speed = row.get("input_speed_rad_s")
        if not (row.get("how_determined") or "").strip():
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
        how_rng = (rng.get("how_determined") or "").strip()
        if not how_rng:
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
        how_lim = (limit.get("how_determined") or "").strip()
        if not how_lim:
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
    where = path.name
    try:
        asm = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        report.fail(where, f"invalid JSON: {exc}")
        return

    require_source(report, where, "assembly", asm.get("source"))
    check_sources(report, where, "assembly", asm)
    model = robots.get(asm.get("robot_id"))
    if asm.get("robot_id") and model is None:
        report.warn(where, f"robot_id '{asm.get('robot_id')}' has no complete record in "
                           f"data/robots/, so this file was not checked against it")

    steps = {s.get("step_id"): s for s in asm.get("steps", [])}
    for sid, step in steps.items():
        swhere = f"{where} step '{sid}'"
        for dep in step.get("depends_on") or []:
            if dep not in steps:
                report.fail(swhere, f"depends_on '{dep}', which is not a step")
        if model:
            for lid in step.get("joins") or []:
                if lid not in model["links"]:
                    report.fail(swhere, f"joins link '{lid}', not in the robot record")
        for f in step.get("fasteners") or []:
            kinds = [k for k in ("part_id", "spec") if f.get(k)]
            if len(kinds) != 1:
                report.fail(swhere, "fastener needs exactly one of part_id or spec")
            torque = f.get("torque_nm")
            if torque:
                require_source(report, swhere, "fastener torque", torque.get("source"))
            elif step.get("irreversible"):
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
        for dep in steps.get(sid, {}).get("depends_on") or []:
            if dep in steps and not visit(dep):
                return False
        state[sid] = 2
        return True

    for sid in steps:
        if not visit(sid):
            report.fail(where, f"step dependency cycle involving '{sid}' (ADR-0011)")
            break

    mbt = asm.get("measured_build_time")
    if mbt and not (mbt.get("how_measured") or "").strip():
        report.fail(where, "measured_build_time has no how_measured (ADR-0011)")


def check_harness(path: Path, report: Report, robots: dict) -> None:
    where = path.name
    try:
        h = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        report.fail(where, f"invalid JSON: {exc}")
        return

    require_source(report, where, "harness", h.get("source"))
    check_sources(report, where, "harness", h)
    model = robots.get(h.get("robot_id"))
    if h.get("robot_id") and model is None:
        report.warn(where, f"robot_id '{h.get('robot_id')}' has no complete record in "
                           f"data/robots/, so this file was not checked against it")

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

    for run in h.get("routing") or []:
        rwhere = f"{where} run '{run.get('run_id')}'"
        crossed = run.get("crosses") or []
        if model:
            for jid in crossed:
                if jid not in model["joints"]:
                    report.fail(rwhere, f"crosses joint '{jid}', not in the robot record")
        if crossed and run.get("permits_full_travel") is None and not run.get("travel_limit"):
            report.warn(
                rwhere,
                f"crosses {len(crossed)} joint(s) with permits_full_travel null and no "
                f"travel_limit: NOBODY CHECKED. Reachability over this robot over-claims "
                f"and must say so (ADR-0012)",
            )
        for tl in run.get("travel_limit") or []:
            if not (tl.get("how_determined") or "").strip():
                report.fail(rwhere, "travel_limit has no how_determined (ADR-0012)")
            jid = tl.get("joint_id")
            jtype = (model["joints"].get(jid) or {}).get("type") if model else None
            wrong = misplaced(tl, jtype)
            if wrong:
                report.fail(rwhere, f"travel_limit of joint '{jid}': "
                                    f"{misplaced_detail(wrong, jtype)}")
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
        """Run `check` on every record of one kind. The schema describes the types, and nothing
        here looks for a wrong one. It ends the check of its own record, and must not end that
        of the others."""
        files = sorted((data / directory).glob("*.json"))
        for path in files:
            try:
                check(path)
            except UnicodeDecodeError as exc:
                report.fail(path.name, f"not UTF-8 text: {exc}")
            except (ArithmeticError, AttributeError, LookupError, RecursionError, TypeError,
                    ValueError) as exc:
                report.fail(path.name, f"the check of this record stopped: {exc}. Most likely a "
                                       f"value is of the wrong type; schema/{kind}.schema.json "
                                       f"has the types")
        counts[kind] = len(files)

    def robot_in(path: Path) -> None:
        model = check_robot(path, report)
        if model:
            robots[model["robot"].get("robot_id")] = model

    def actuator_in(path: Path) -> None:
        actuator_id = check_actuator(path, report)
        if actuator_id:
            actuator_ids.add(actuator_id)

    each("robots", "robot", robot_in)
    each("actuators", "actuator", actuator_in)

    # every actuator_id a joint names must exist in data/actuators/
    for rid, model in robots.items():
        for jid, joint in model["joints"].items():
            aid = joint.get("actuator_id")
            if aid and (not isinstance(aid, str) or aid not in actuator_ids):
                report.fail(f"{rid} joint '{jid}'",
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
