#!/usr/bin/env python3
"""The URDF boundary: import that does not believe defaults, export that refuses.

    python scripts/urdf.py import <file.urdf> [--robot-id ID]
    python scripts/urdf.py export <robot_id>

ADR-0007 decided this is a **boundary with an explicit absence rule in each
direction**, not a mapping. The reason is in
`Knowledge/concepts/urdf-round-trip.md`: structure survives the round trip and
absence does not.

**Import reads the XML, never the parsed tree.** `urdfdom` fills in a missing
`lower`/`upper` with `0` and a missing `axis` with `(1, 0, 0)`, both with only a
debug log. A mass with no `origin` it puts at the link's own, with no log at all
(ADR-0031). An importer built on that parser cannot be correct however carefully it
is written, because the parse is where absence is destroyed. So this walks the
document with `xml.etree` and an attribute that is not present imports as absent.
Where the format would have supplied a value, the citation says so. An `effort` or a
`velocity` of 0 is absent too: the format's own schema puts a 0 where nobody gave one
(ADR-0035). Links and joints that are no tree come in as they are, and a note says
where (ADR-0008). A text where the format has a number stops the import, and so does a
file that is no XML or has no `<robot>` around it (ADR-0036).

**Export refuses rather than defaults.** `urdfdom` will not parse a revolute or
prismatic joint with no `limit`, and inside one, a missing `effort` or `velocity`
is fatal. A ClawBot record in exactly the state ADR-0003 exists to handle —
travel nobody has sourced — therefore has no valid URDF at all. Emitting a zero
would manufacture a physical claim. So export is **partial by construction**: a
fully-sourced robot exports, an honest incomplete one does not, and the failure
names every joint responsible rather than the first. A joint that moves and has no
axis is refused the same way, and so are links and joints that are no tree (ADR-0008)
and a record that is not what its schema says (ADR-0034).

**A joint that turns without stops needs no `<limit>`.** It gets one where the record
has both its torque and its speed, because the format takes the two together or not at
all. One of them alone is left out, and the file says so (ADR-0035).

**A weight is left out, and the file says so.** The format wants an `<inertia>` beside
a `<mass>`, and a record has none. A link needs no `<inertial>` at all, though, so
here the format can say "unknown", which it cannot for a limit (ADR-0033).

**The tool is a link of its own in the file.** The format has no word for a tool, and
without it a reader takes the end of the arm for the end of the tool. So the file has
one link more than the record, fixed at the tool's offset to the link that carries it
(ADR-0035). An import gives that link back as a link, and leaves open whether there is a
tool (ADR-0036).

Lengths convert at exactly one place: URDF is metres (REP-103), this repo is
millimetres (ADR-0005). What a joint's own numbers mean depends on its type: a slide
has metres, metres per second and newtons there, and millimetres, millimetres per
second and newtons here (ADR-0032). Stdlib only.
"""
from __future__ import annotations

import validate   # the citation gate lives there; ADR-0028 reuses it

import argparse
import json
import math
import re
import sys
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.dom import minidom

ROOT = Path(__file__).resolve().parent.parent
MM_PER_M = 1000.0
# The largest number that an import takes: in millimetres or grams it is the largest that a record
# may have (ADR-0040).
MOST = validate.LARGEST / MM_PER_M
# The parts of a record that an export reads (ADR-0034).
WRITTEN = ("robot_id", "base_link", "links", "joints", "tool", "source")


def slugify(name: str) -> str:
    """URDF names routinely contain underscores; ClawBot ids may not. Renaming is a
    transformation, so every rename is reported rather than done quietly."""
    slug = re.sub(r"[^a-z0-9-]+", "-", name.strip().lower()).strip("-")
    return slug or "unnamed"


class Unreadable(Exception):
    """A file that no record can be made from. `places` has one text for each reason."""

    def __init__(self, places: list[str]):
        super().__init__("; ".join(places))
        self.places = places


# ------------------------------------------------------------------------ import

def in_record(joint_type: str | None, name: str = "") -> float:
    """What a joint's value in URDF is multiplied by to be one in a record. A slide is in
    metres there and in millimetres here, an angle is in radians in both, and an effort is the
    same in both."""
    return MM_PER_M if joint_type == "prismatic" and name != "effort" else 1.0


def shape_faults(robot: dict) -> list[str]:
    """Where links and joints are not one tree, or a joint follows one that it cannot, in words
    that name the joint."""
    return [f"joint '{jid}': {fault}" if jid else fault
            for jid, fault in [*validate.tree_faults(robot), *validate.mimic_faults(robot)]]


def says_something(name: str, value: float) -> bool:
    """Whether a number of a <limit> is one. An effort or a velocity has to be above 0: a 0 is
    what the format's own schema puts where nobody gave one (ADR-0035). One that is too large to
    work with says as little as an infinite one (ADR-0040)."""
    return abs(value) <= MOST and (value > 0 or name in ("lower", "upper"))


def import_urdf(path: Path, robot_id: str | None) -> tuple[dict, list]:
    """Returns (record, notes). Raises `Unreadable` for a file that is no XML, and for one that has
    something else where the format has a number: no record can hold that, and one without it
    would say something else than the file does (ADR-0036)."""
    try:
        root = ET.parse(path).getroot()
    except OSError as exc:
        raise Unreadable([f"it cannot be opened: {exc.strerror}"]) from None
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise Unreadable([f"it cannot be read as XML: {exc}"]) from None
    if root.tag != "robot":
        raise Unreadable([f"its outermost element is <{root.tag}>, not <robot>"])
    notes: list[str] = []
    renames: dict[str, str] = {}
    unreadable: list[str] = []

    def numbers(element, field: str, part: str, count: int = 1, finite: bool = True):
        """The numbers of an attribute. None where the file does not give it."""
        text = None if element is None else element.get(field)
        if text is None:
            return None
        try:
            found = [float(piece) for piece in text.replace(",", " ").split()]
        except ValueError:
            found = []
        if len(found) != count or finite and not all(map(math.isfinite, found)):
            unreadable.append(f'{part}: <{element.tag} {field}="{text}"> has to be '
                              f'{"a finite number" if count == 1 else "three finite numbers"}')
            return [math.nan] * count       # nobody gets these: the import stops further down
        if finite and max(map(abs, found)) > MOST:
            unreadable.append(f'{part}: <{element.tag} {field}="{text}"> has to be '
                              f'{"a number" if count == 1 else "three numbers, each"} between '
                              f'{-MOST:g} and {MOST:g} (ADR-0040)')
            return [math.nan] * count
        return found

    def one(element, tag: str, part: str):
        """The element of this kind inside another one, or None where the file has none. Of two,
        nothing says which one counts: the import names them and stops (ADR-0039)."""
        found = element.findall(tag)
        if len(found) > 1:
            inside = " in <inertial>" if element.tag == "inertial" else ""
            unreadable.append(f"{part}: <{tag}>{inside} is given {len(found)} times; it has to be "
                              f"given once, because nothing says which one counts (ADR-0039)")
        return found[0] if found else None

    def link_id(name: str) -> str:
        slug = slugify(name)
        if slug != name:
            renames[name] = slug
        return slug

    links = []
    for element in root.findall("link"):
        name = element.get("name", "")
        link = {"link_id": link_id(name),
                "source": {"citation": f"URDF import from {path.name}"}}

        part = f"link '{link['link_id']}'"
        inertial = one(element, "inertial", part)
        mass = None if inertial is None else numbers(one(inertial, "mass", part), "value", part)
        if mass is not None:
            # URDF mass is kilograms (REP-103); this repo is grams.
            link["mass_g"] = mass[0] * 1000.0
            # THE SAME RULE AS FOR A LIMIT. A missing origin is the link's own to urdfdom,
            # and a weight there does not load the joint that moves the link. Here it is
            # absent (ADR-0031).
            xyz = numbers(one(inertial, "origin", part), "xyz", part, 3)
            if xyz is not None:
                link["center_of_mass_mm"] = {k: v * MM_PER_M for k, v in zip("xyz", xyz)}
            elif link["mass_g"]:
                notes.append(f"link '{link['link_id']}': a mass, and no <origin xyz> to say "
                             f"where it sits; imported as unknown, not as zero. urdfdom puts "
                             f"a mass with no <origin> at the link's own, and logs nothing "
                             f"(ADR-0031)")
        # No part_id, make or provenance_ref: URDF does not carry one, and
        # inventing a `make` box from a <visual> mesh would be a fabricated size.
        note = []
        if len(element.findall("visual")) + len(element.findall("collision")):
            note.append("URDF carried visual/collision geometry, which is not "
                        "imported: geometry is OpenDesignCore's (ADR-0006)")
        if inertial is not None and inertial.find("inertia") is not None:
            note.append("URDF carried a full inertia tensor; only the mass and its "
                        "centre are modelled here, because ADR-0004 stops at static "
                        "gravity load")
        if note:
            link["note"] = ". ".join(note)
        links.append(link)

    joints = []
    unmeasured = []                 # joints with a <limit> whose numbers have no unit
    endless = []                    # joints that turn without stops, with a <limit> that has some
    types = {slugify(e.get("name", "")): e.get("type", "") for e in root.findall("joint")}
    for element in root.findall("joint"):
        name = element.get("name", "")
        jtype = element.get("type", "")
        jid = slugify(name)
        if jid != name:
            renames[name] = jid
        part = f"joint '{jid}'"
        # `or` is wrong on an Element: one with no children is falsy, so a present
        # <parent> would fall through to the fallback every time.
        parent_el, child_el = one(element, "parent", part), one(element, "child", part)
        joint = {
            "joint_id": jid,
            "type": jtype,
            "parent": link_id(parent_el.get("link", "") if parent_el is not None else ""),
            "child": link_id(child_el.get("link", "") if child_el is not None else ""),
            "origin": {},
            "source": {"citation": f"URDF import from {path.name}"},
        }

        origin = one(element, "origin", part)
        xyz, rpy = numbers(origin, "xyz", part, 3), numbers(origin, "rpy", part, 3)
        if xyz:
            joint["origin"]["xyz_mm"] = {k: v * MM_PER_M for k, v in zip("xyz", xyz)}
        if rpy:
            joint["origin"]["rpy_rad"] = dict(zip("rpy", rpy))

        # THE AXIS RULE. urdfdom defaults a missing axis to (1,0,0) with a debug
        # log. Absent here means absent; if it was absent and the type needs one,
        # the fact that the FORMAT would have supplied it is recorded as the source.
        axis = numbers(one(element, "axis", part), "xyz", part, 3)
        if axis:
            joint["axis"] = dict(zip("xyz", axis))
        elif jtype in ("revolute", "continuous", "prismatic"):
            joint["axis"] = {"x": 1.0, "y": 0.0, "z": 0.0}
            joint["source"] = {"citation": f"URDF import from {path.name}; axis "
                                           f"DEFAULTED by the format, not stated by "
                                           f"the author"}
            notes.append(f"joint '{jid}': no <axis xyz>. urdfdom would silently "
                         f"use (1,0,0); recorded as a format default, not a claim")

        # THE LIMIT RULE. A missing lower/upper is 0 to urdfdom. Here it is absent.
        # What its numbers are measured in depends on the type, and so do the names here.
        limit = one(element, "limit", part)
        if limit is not None and jtype not in validate.NEEDS_AXIS:
            unmeasured.append(f"'{jid}'")
            joint["limits"] = None
        elif limit is not None:
            own = validate.limit_fields(jtype)
            given = {name: limit.get(name) for name in own if limit.get(name) is not None}
            gone = [name for name in ("lower", "upper") if name not in given]
            if jtype == "continuous" and len(gone) < 2:
                endless.append(f"'{jid}'")
                given = {name: text for name, text in given.items()
                         if name in ("effort", "velocity")}
            # A number here that is not finite has a rule of its own below (ADR-0035).
            value = {name: numbers(limit, name, part, finite=False)[0] for name in given}
            if jtype in validate.NEEDS_LIMITS_IN_URDF and gone:
                notes.append(
                    f"joint '{jid}': <limit> present with no {'/'.join(gone)}. urdfdom reads "
                    + ("this as a joint LOCKED AT ZERO" if len(gone) == 2 else "that as 0")
                    + "; imported as UNKNOWN, because the document does not distinguish them "
                      "(ADR-0007)")
            elif jtype in validate.NEEDS_LIMITS_IN_URDF and value["lower"] == value["upper"] == 0:
                notes.append(
                    f"joint '{jid}': <limit> has lower and upper 0: imported as it stands, a "
                    f"joint that cannot move. urdfdom writes the same where nobody gave stops "
                    f"(ADR-0035)")
            unknown = [name for name in given if not says_something(name, value[name])]
            if unknown:
                said = " ".join(f'{name}="{given[name]}"' for name in unknown)
                notes.append(
                    f"joint '{jid}': <limit> has {said}: imported as UNKNOWN. Each has to be a "
                    f"finite number of at most {MOST:g}, and an effort or a velocity one above 0: "
                    f"a 0 is what the format's own schema puts where nobody gave one (ADR-0035, "
                    f"ADR-0040)")
            bounds = {own[name]: value[name] * in_record(jtype, name)
                      for name in given if name not in unknown}
            joint["limits"] = dict(
                bounds, source={"citation": f"URDF import from {path.name}"}
            ) if bounds else None
        else:
            joint["limits"] = None
            if jtype in validate.NEEDS_LIMITS_IN_URDF:
                notes.append(f"joint '{jid}': type '{jtype}' with no <limit>. "
                             f"urdfdom refuses to parse this document")

        mimic = one(element, "mimic", part)
        if mimic is not None:
            lead = slugify(mimic.get("joint", ""))
            joint["mimic"] = {"joint": lead}
            # Between a slide and an angle the multiplier has a length in it, and an absent
            # one is 1 m per radian there and 1 mm per radian here. So it is written out.
            ratio = in_record(jtype) / in_record(types.get(lead))
            multiplier, offset = (numbers(mimic, name, part) for name in ("multiplier", "offset"))
            if multiplier or ratio != 1:
                joint["mimic"]["multiplier"] = (multiplier or [1.0])[0] * ratio
            if offset:
                joint["mimic"]["offset"] = offset[0] * in_record(jtype)

        if element.find("safety_controller") is not None:
            notes.append(f"joint '{jid}': <safety_controller> soft limits present and "
                         f"not imported — a second limit set, and which one binds a "
                         f"derivation is undecided (urdf-round-trip.md)")
        joints.append(joint)

    if unreadable:
        raise Unreadable(unreadable)
    if endless:
        notes.append(f"the stops of joint {', '.join(endless)}: not imported. A joint of type "
                     f"'continuous' turns without any; one that has them is 'revolute' "
                     f"(ADR-0035)")
    if unmeasured:
        notes.append(f"<limit> on joint {', '.join(unmeasured)}: not imported. Its numbers have a "
                     f"unit on a joint that turns or slides, and on no other (ADR-0032)")

    parented = {j["child"] for j in joints}
    roots = [l["link_id"] for l in links if l["link_id"] not in parented]

    robot = {
        "schema_version": 0,
        "robot_id": robot_id or slugify(root.get("name", "imported")),
        "kind": "arm",
        "base_link": roots[0] if roots else (links[0]["link_id"] if links else ""),
        "links": links,
        "joints": joints,
        "measured_payload": None,
        "source": {"citation": f"URDF import from {path.name}"},
        "note": ("Imported from URDF. `kind` is a label and defaults to 'arm' — the "
                 "format does not carry one. `tool` is left out, because the format has no "
                 "word for that either: no position, reach or load is answered until the record "
                 "says whether there is one (ADR-0036). Write the tool with its offset, or null "
                 "for none. Null is right too where a link of the file stands for the tool "
                 "already, as in one that ClawBot wrote: its joint has the offset, and a second "
                 "one would count it twice (ADR-0035)."),
    }
    if len(roots) > 1:
        notes.append(f"{len(roots)} unparented links ({', '.join(roots)}); "
                     f"'{robot['base_link']}' chosen as base_link. A URDF with "
                     f"several roots is not one tree")
    notes += shape_faults(robot)
    for original, slug in sorted(renames.items()):
        notes.append(f"renamed '{original}' -> '{slug}': ClawBot ids are lowercase "
                     f"slugs and may not contain underscores")
    return robot, notes


# ------------------------------------------------------------------------ export

# Said in the file itself and on the command line.
NO_WEIGHT = ("URDF wants an inertia beside a weight, and a record has none (ADR-0033). Add "
             "both before a simulation: without them a simulator may put in numbers of its "
             "own, or leave out the link.")
NO_LIMIT = "URDF takes the torque and the speed of a joint together, or neither (ADR-0035)."
# The joint that holds the tool's link. No joint of a record can have this name: an id there has
# no `_`.
TOOL_JOINT = "tool_mount"
# Said with every refusal, on the command line and by the server.
REFUSED = ("Each line names what the record lacks, or what is wrong in it. That is no bug: URDF "
           "cannot say 'unknown' for a limit (ADR-0007). Fill in the sources, or keep the record "
           "and lose the export.")
# Said with every import that stops.
NOT_IMPORTED = ("No record was made. What cannot be read would be missing from it, and nothing in "
                "it would say so (ADR-0036). Mend the file, and import it again.")


def weights_left_out(robot: dict) -> list[str]:
    """The parts that have a weight in the record and none in a URDF file. A weight of 0 is one
    of them: a reader may count a link without a weight as 1 kg (ADR-0033)."""
    parts = [(f"link '{link['link_id']}'", link) for link in robot.get("links", [])]
    parts.append(("the tool", robot.get("tool") or {}))
    return [name for name, part in parts if part.get("mass_g") is not None]


def unpaired(joint: dict) -> tuple[str, str] | None:
    """For a joint that has only one of its torque and its speed: that one, and the one it lacks.
    A file with one of them alone would not parse. In a robot that can be exported, only a joint
    that turns without stops is ever like this (ADR-0035)."""
    limits, own = joint.get("limits") or {}, validate.limit_fields(joint["type"])
    pair = [own["effort"], own["velocity"]]
    given = [field for field in pair if limits.get(field) is not None]
    if len(given) != 1:
        return None
    return given[0], next(field for field in pair if field not in given)


def limits_left_out(robot: dict) -> list[str]:
    """The torque or the speed that the record has and the file does not (`unpaired`)."""
    return [f"{alone[0]} of joint '{joint['joint_id']}'" for joint in robot.get("joints") or []
            if (alone := unpaired(joint))]


def tool_link(robot: dict) -> str | None:
    """The name of the link that stands for the tool in a file: its `tool_id`, or `tool` where it
    has none. None for a robot without a tool (ADR-0035)."""
    tool = robot.get("tool")
    return None if tool is None else tool.get("tool_id", "tool")


def add_origin(joint: ET.Element, origin: dict | None) -> None:
    """Where the child of a joint sits, in metres."""
    xyz, rpy = ((origin or {}).get(part) or {} for part in ("xyz_mm", "rpy_rad"))
    if xyz or rpy:
        ET.SubElement(joint, "origin", {
            "xyz": " ".join(f"{xyz.get(k, 0.0) / MM_PER_M:.9g}" for k in "xyz"),
            "rpy": " ".join(f"{rpy.get(k, 0.0):.9g}" for k in "rpy"),
        })


def export_urdf(robot: dict) -> tuple[str | None, list]:
    """Returns (xml, refusals). A non-empty refusal list means no document. What the
    document goes without is in `weights_left_out` and `limits_left_out`."""
    # ADR-0034. A part that is not what its schema says is not written, and where it has not even
    # the schema's shape, nothing else can be asked about it.
    found, shaped = validate.faults(robot, "robot", WRITTEN)
    refusals = [f"{one.entry}: {one.words}" if one.entry else one.words for one in found]
    if not shaped:
        return None, refusals

    # ADR-0028. A URDF is the most quotable form this repo emits — it goes into
    # a simulator and comes back as a screenshot — so a placeholder reaching one
    # would travel further than any other wrong number here. `links` is not among
    # these: nothing of a link but its name gets into the file (ADR-0033).
    placeheld = validate.consumed_placeholders(
        robot, ("joints", "mimic", "limits", "tool"))
    if placeheld:
        refusals.append(validate.placeholder_detail(placeheld))
    links, tool = [link["link_id"] for link in robot["links"]], tool_link(robot)
    broken, carrier = shape_faults(robot), None
    refusals += broken
    if tool in links:
        refusals.append(f"the tool becomes a link of its own in the file, with the name '{tool}', "
                        f"and the record has a link of that name. Give the tool a tool_id that "
                        f"no link has (ADR-0035)")
    if tool and not broken:
        carrier, lacking = validate.tool_carrier(robot, links)
        if lacking:
            refusals.append(lacking[1])
    for joint in robot["joints"]:
        jid, jtype = joint["joint_id"], joint["type"]
        refusals += [f"joint '{jid}': {words}" for words in validate.limit_faults(joint)]
        if jtype in validate.NEEDS_AXIS and validate.axis_of(joint) is None:
            refusals.append(
                f"joint '{jid}': type '{jtype}' and no axis, or one of length zero. urdfdom reads "
                f"a joint without an <axis> as (1,0,0), which nobody established (ADR-0007)")
        if jtype not in validate.NEEDS_LIMITS_IN_URDF:
            continue
        limits = joint.get("limits")
        if not limits:
            refusals.append(
                f"joint '{jid}': type '{jtype}' has no limits. URDF cannot say "
                f"'unknown' — urdfdom refuses to parse a {jtype} joint without a "
                f"<limit>, and emitting lower=0 upper=0 would claim the joint is "
                f"locked at zero, which nobody established (ADR-0007)")
            continue
        own = validate.limit_fields(jtype)
        if limits.get(own["lower"]) is None or limits.get(own["upper"]) is None:
            refusals.append(f"joint '{jid}': limits present but carry no travel bounds")
        if limits.get(own["effort"]) is None:
            refusals.append(f"joint '{jid}': no limits.{own['effort']}. urdfdom treats a "
                            f"missing effort as fatal, and a default would be invented")
        if limits.get(own["velocity"]) is None:
            refusals.append(f"joint '{jid}': no limits.{own['velocity']}. Same as effort — "
                            f"urdfdom treats a missing velocity as fatal")
    if refusals:
        return None, refusals

    root = ET.Element("robot", {"name": robot["robot_id"]})
    for link in robot.get("links", []):
        element = ET.SubElement(root, "link", {"name": link["link_id"]})
        if link.get("mass_g") is not None:
            element.append(ET.Comment(" The record gives a weight for this link. Add it "
                                      "here, together with its inertia. "))
    if tool:
        element = ET.SubElement(root, "link", {"name": tool})
        element.append(ET.Comment(" The tool of the record, at the point where it works. URDF has "
                                  "no word for a tool, so it is a link of its own here. "))
        if robot["tool"].get("mass_g") is not None:
            element.append(ET.Comment(" The record gives a weight for the tool. Add it here, "
                                      "together with its inertia. In the record, the place of "
                                      "that weight is measured from the link that carries the "
                                      "tool, not from here. "))

    types = {joint["joint_id"]: joint["type"] for joint in robot.get("joints", [])}
    for joint in robot.get("joints", []):
        element = ET.SubElement(root, "joint", {"name": joint["joint_id"],
                                                "type": joint["type"]})
        ET.SubElement(element, "parent", {"link": joint["parent"]})
        ET.SubElement(element, "child", {"link": joint["child"]})

        add_origin(element, joint.get("origin"))
        if joint.get("axis"):
            ET.SubElement(element, "axis", {
                "xyz": " ".join(f"{joint['axis'].get(k, 0.0):.9g}" for k in "xyz")})

        if validate.in_urdf(joint):
            limits, own = joint["limits"], validate.limit_fields(joint["type"])
            ET.SubElement(element, "limit", {
                name: f"{limits[own[name]] / in_record(joint['type'], name):.9g}"
                for name in own if limits.get(own[name]) is not None})
        elif alone := unpaired(joint):
            element.append(ET.Comment(f" The record gives {alone[0]} for this joint and no "
                                      f"{alone[1]}. URDF takes both or neither. "))

        if joint.get("mimic"):
            mimic = joint["mimic"]
            attrs = {"joint": mimic["joint"]}
            times = mimic.get("multiplier")
            ratio = in_record(types.get(mimic["joint"])) / in_record(joint["type"])
            if times is not None or ratio != 1:
                attrs["multiplier"] = f"{(1 if times is None else times) * ratio:.9g}"
            if mimic.get("offset") is not None:
                attrs["offset"] = f"{mimic['offset'] / in_record(joint['type']):.9g}"
            ET.SubElement(element, "mimic", attrs)
    if tool:
        element = ET.SubElement(root, "joint", {"name": TOOL_JOINT, "type": "fixed"})
        ET.SubElement(element, "parent", {"link": carrier})
        ET.SubElement(element, "child", {"link": tool})
        add_origin(element, robot["tool"]["offset"])

    xml = minidom.parseString(ET.tostring(root)).toprettyxml(indent="  ")
    header = ("<!-- Exported by ClawBot. Lengths are metres (REP-103); the source\n"
              "     record is millimetres (ADR-0005). Provenance does not survive:\n"
              "     URDF has nowhere to record where a joint limit came from. -->\n")
    if weights_left_out(robot):
        # No id in here: one may contain `--`, which XML does not allow in a comment.
        text = ("This file has no weights. Where the source record has one, the link says so "
                "below. " + NO_WEIGHT)
        header += textwrap.fill(f"<!-- {text} -->", 78, subsequent_indent="     ") + "\n"
    lines = xml.splitlines()
    return lines[0] + "\n" + header + "\n".join(lines[1:]) + "\n", []


# --------------------------------------------------------------------------- cli

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_in = sub.add_parser("import")
    p_in.add_argument("file", type=Path)
    p_in.add_argument("--robot-id")

    p_out = sub.add_parser("export")
    p_out.add_argument("robot_id")

    args = parser.parse_args()

    if args.command == "import":
        if not args.file.exists():
            print(f"no such file: {args.file}", file=sys.stderr)
            return 1
        try:
            robot, notes = import_urdf(args.file, args.robot_id)
        except Unreadable as exc:
            print(f"REFUSED: cannot import {args.file}.\n", file=sys.stderr)
            for place in exc.places:
                print(f"  {place}", file=sys.stderr)
            print(f"\n{textwrap.fill(NOT_IMPORTED, 78)}", file=sys.stderr)
            return 1
        print(json.dumps(robot, indent=2))
        for note in notes:
            print(f"note: {note}", file=sys.stderr)
        if notes:
            print(f"\n{len(notes)} note(s) above. Read them before using the record: each is a "
                  f"place where it differs from the file, or where the file leaves something open "
                  f"or says something no robot can be.", file=sys.stderr)
        return 0

    try:
        found = validate.the_one(ROOT / "data" / "robots", "robot_id", args.robot_id)
    except validate.Unclear as exc:
        print(exc, file=sys.stderr)
        return 1
    if found is None:
        print(f"no robot '{args.robot_id}' in data/robots/", file=sys.stderr)
        return 1
    robot = found[1]

    xml, refusals = export_urdf(robot)
    if refusals:
        print(f"REFUSED: cannot export '{args.robot_id}' as URDF.\n", file=sys.stderr)
        for refusal in refusals:
            print(f"  {refusal}", file=sys.stderr)
        print(f"\n{textwrap.fill(REFUSED, 78)}", file=sys.stderr)
        return 1
    print(xml)
    weights, limits = weights_left_out(robot), limits_left_out(robot)
    for part in [*(f"the weight of {name}" for name in weights), *limits]:
        print(f"note: {part} is not in this file", file=sys.stderr)
    if weights or limits:
        why = " ".join(filter(None, (weights and NO_WEIGHT, limits and NO_LIMIT)))
        print(f"\n{len(weights) + len(limits)} note(s) above. {why}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
