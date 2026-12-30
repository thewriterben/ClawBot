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
Where the format would have supplied a value, the citation says so. Links and joints
that are no tree come in as they are, and a note says where (ADR-0008).

**Export refuses rather than defaults.** `urdfdom` will not parse a revolute or
prismatic joint with no `limit`, and inside one, a missing `effort` or `velocity`
is fatal. A ClawBot record in exactly the state ADR-0003 exists to handle —
travel nobody has sourced — therefore has no valid URDF at all. Emitting a zero
would manufacture a physical claim. So export is **partial by construction**: a
fully-sourced robot exports, an honest incomplete one does not, and the failure
names every joint responsible rather than the first. A joint that moves and has no
axis is refused the same way, and so are links and joints that are no tree (ADR-0008).

**A weight is left out, and the file says so.** The format wants an `<inertia>` beside
a `<mass>`, and a record has none. A link needs no `<inertial>` at all, though, so
here the format can say "unknown", which it cannot for a limit (ADR-0033).

Lengths convert at exactly one place: URDF is metres (REP-103), this repo is
millimetres (ADR-0005). What a joint's own numbers mean depends on its type: a slide
has metres, metres per second and newtons there, and millimetres, millimetres per
second and newtons here (ADR-0032). Stdlib only.
"""
from __future__ import annotations

import validate   # the citation gate lives there; ADR-0028 reuses it

import argparse
import json
import re
import sys
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.dom import minidom

ROOT = Path(__file__).resolve().parent.parent
MM_PER_M = 1000.0
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")
NEEDS_LIMIT = {"revolute", "prismatic"}


def slugify(name: str) -> str:
    """URDF names routinely contain underscores; ClawBot ids may not. Renaming is a
    transformation, so every rename is reported rather than done quietly."""
    slug = re.sub(r"[^a-z0-9-]+", "-", name.strip().lower()).strip("-")
    return slug or "unnamed"


def floats(text: str | None, count: int = 3) -> list | None:
    if text is None:
        return None
    parts = [float(p) for p in text.replace(",", " ").split()]
    return parts if len(parts) == count else None


# ------------------------------------------------------------------------ import

def in_record(joint_type: str | None) -> float:
    """What a joint's value in URDF is multiplied by to be one in a record. A slide is in
    metres there and in millimetres here, and an angle is in radians in both."""
    return MM_PER_M if joint_type == "prismatic" else 1.0


def shape_faults(robot: dict) -> list[str]:
    """Where links and joints are not one tree, in words that name the joint."""
    return [f"joint '{jid}': {fault}" if jid else fault
            for jid, fault in validate.tree_faults(robot)]


def import_urdf(path: Path, robot_id: str | None) -> tuple[dict, list]:
    tree = ET.parse(path)
    root = tree.getroot()
    notes: list[str] = []
    renames: dict[str, str] = {}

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

        inertial = element.find("inertial")
        mass = inertial.find("mass") if inertial is not None else None
        if mass is not None and mass.get("value") is not None:
            # URDF mass is kilograms (REP-103); this repo is grams.
            link["mass_g"] = float(mass.get("value")) * 1000.0
            # THE SAME RULE AS FOR A LIMIT. A missing origin is the link's own to urdfdom,
            # and a weight there does not load the joint that moves the link. Here it is
            # absent (ADR-0031).
            origin = inertial.find("origin")
            xyz = floats(origin.get("xyz")) if origin is not None else None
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
    types = {slugify(e.get("name", "")): e.get("type", "") for e in root.findall("joint")}
    for element in root.findall("joint"):
        name = element.get("name", "")
        jtype = element.get("type", "")
        jid = slugify(name)
        if jid != name:
            renames[name] = jid
        # `or` is wrong on an Element: one with no children is falsy, so a present
        # <parent> would fall through to the fallback every time.
        parent_el, child_el = element.find("parent"), element.find("child")
        joint = {
            "joint_id": jid,
            "type": jtype,
            "parent": link_id(parent_el.get("link", "") if parent_el is not None else ""),
            "child": link_id(child_el.get("link", "") if child_el is not None else ""),
            "origin": {},
            "source": {"citation": f"URDF import from {path.name}"},
        }

        origin = element.find("origin")
        if origin is not None:
            xyz = floats(origin.get("xyz"))
            rpy = floats(origin.get("rpy"))
            if xyz:
                joint["origin"]["xyz_mm"] = {k: v * MM_PER_M for k, v in zip("xyz", xyz)}
            if rpy:
                joint["origin"]["rpy_rad"] = dict(zip("rpy", rpy))

        # THE AXIS RULE. urdfdom defaults a missing axis to (1,0,0) with a debug
        # log. Absent here means absent; if it was absent and the type needs one,
        # the fact that the FORMAT would have supplied it is recorded as the source.
        axis = element.find("axis")
        if axis is not None and (vec := floats(axis.get("xyz"))):
            joint["axis"] = dict(zip("xyz", vec))
        elif jtype in ("revolute", "continuous", "prismatic"):
            joint["axis"] = {"x": 1.0, "y": 0.0, "z": 0.0}
            joint["source"] = {"citation": f"URDF import from {path.name}; axis "
                                           f"DEFAULTED by the format, not stated by "
                                           f"the author"}
            notes.append(f"joint '{jid}': no <axis> element. urdfdom would silently "
                         f"use (1,0,0); recorded as a format default, not a claim")

        # THE LIMIT RULE. A missing lower/upper is 0 to urdfdom. Here it is absent.
        # What its numbers are measured in depends on the type, and so do the names here.
        limit = element.find("limit")
        if limit is not None and jtype not in validate.NEEDS_AXIS:
            unmeasured.append(f"'{jid}'")
            joint["limits"] = None
        elif limit is not None:
            own, bounds = validate.limit_fields(jtype), {}
            lower, upper = limit.get("lower"), limit.get("upper")
            if lower is not None and upper is not None:
                bounds[own["lower"]] = float(lower) * in_record(jtype)
                bounds[own["upper"]] = float(upper) * in_record(jtype)
            elif jtype in NEEDS_LIMIT:
                notes.append(
                    f"joint '{jid}': <limit> present with no lower/upper. urdfdom "
                    f"reads this as a joint LOCKED AT ZERO; imported as UNKNOWN, "
                    f"because the document does not distinguish them (ADR-0007)")
            if limit.get("effort") is not None:
                bounds[own["effort"]] = float(limit.get("effort"))
            if limit.get("velocity") is not None:
                bounds[own["velocity"]] = float(limit.get("velocity")) * in_record(jtype)
            joint["limits"] = dict(
                bounds, source={"citation": f"URDF import from {path.name}"}
            ) if bounds else None
        else:
            joint["limits"] = None
            if jtype in NEEDS_LIMIT:
                notes.append(f"joint '{jid}': type '{jtype}' with no <limit>. "
                             f"urdfdom refuses to parse this document")

        mimic = element.find("mimic")
        if mimic is not None:
            lead = slugify(mimic.get("joint", ""))
            joint["mimic"] = {"joint": lead}
            # Between a slide and an angle the multiplier has a length in it, and an absent
            # one is 1 m per radian there and 1 mm per radian here. So it is written out.
            ratio = in_record(jtype) / in_record(types.get(lead))
            if mimic.get("multiplier") is not None or ratio != 1:
                joint["mimic"]["multiplier"] = float(mimic.get("multiplier", 1)) * ratio
            if mimic.get("offset") is not None:
                joint["mimic"]["offset"] = float(mimic.get("offset")) * in_record(jtype)

        if element.find("safety_controller") is not None:
            notes.append(f"joint '{jid}': <safety_controller> soft limits present and "
                         f"not imported — a second limit set, and which one binds a "
                         f"derivation is undecided (urdf-round-trip.md)")
        joints.append(joint)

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
        "tool": None,
        "measured_payload": None,
        "source": {"citation": f"URDF import from {path.name}"},
        "note": ("Imported from URDF. `kind` is a label and defaults to 'arm' — the "
                 "format does not carry one. `tool` is null, which is a DECLARATION "
                 "of no tool; if this mechanism has one, its offset must be stated, "
                 "because a reach answer without it is meaningless (ADR-0003)."),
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


def weights_left_out(robot: dict) -> list[str]:
    """The parts that have a weight in the record and none in a URDF file.

    A weight of 0 is one of them: a reader may count a link without a weight as 1 kg
    (ADR-0033). The tool's is another, because the file has no tool."""
    parts = [(f"link '{link['link_id']}'", link) for link in robot.get("links", [])]
    parts.append(("the tool", robot.get("tool") or {}))
    return [name for name, part in parts if part.get("mass_g") is not None]


def export_urdf(robot: dict) -> tuple[str | None, list]:
    """Returns (xml, refusals). A non-empty refusal list means no document. What the
    document goes without is in `weights_left_out`."""
    refusals = []

    # ADR-0028. A URDF is the most quotable form this repo emits — it goes into
    # a simulator and comes back as a screenshot — so a placeholder reaching one
    # would travel further than any other wrong number here. `links` is not among
    # these: nothing of a link but its name gets into the file (ADR-0033).
    placeheld = validate.consumed_placeholders(
        robot, ("joints", "mimic", "limits", "tool"))
    if placeheld:
        refusals.append(validate.placeholder_detail(placeheld))
    refusals += shape_faults(robot)
    for joint in robot.get("joints", []):
        jid, jtype = joint["joint_id"], joint.get("type")
        if jtype in validate.NEEDS_AXIS and validate.axis_of(joint) is None:
            refusals.append(
                f"joint '{jid}': type '{jtype}' and no axis, or one of length zero. urdfdom reads "
                f"a joint without an <axis> as (1,0,0), which nobody established (ADR-0007)")
        if jtype not in NEEDS_LIMIT:
            continue
        limits = joint.get("limits")
        if not limits:
            refusals.append(
                f"joint '{jid}': type '{jtype}' has no limits. URDF cannot say "
                f"'unknown' — urdfdom refuses to parse a {jtype} joint without a "
                f"<limit>, and emitting lower=0 upper=0 would claim the joint is "
                f"locked at zero, which nobody established (ADR-0007)")
            continue
        wrong, own = validate.misplaced(limits, jtype), validate.limit_fields(jtype)
        if wrong:
            refusals.append(f"joint '{jid}': {validate.misplaced_detail(wrong, jtype)}")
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

    types = {joint["joint_id"]: joint["type"] for joint in robot.get("joints", [])}
    for joint in robot.get("joints", []):
        element = ET.SubElement(root, "joint", {"name": joint["joint_id"],
                                                "type": joint["type"]})
        ET.SubElement(element, "parent", {"link": joint["parent"]})
        ET.SubElement(element, "child", {"link": joint["child"]})

        origin = joint.get("origin") or {}
        xyz = origin.get("xyz_mm") or {}
        rpy = origin.get("rpy_rad") or {}
        if xyz or rpy:
            ET.SubElement(element, "origin", {
                "xyz": " ".join(f"{xyz.get(k, 0.0) / MM_PER_M:.9g}" for k in "xyz"),
                "rpy": " ".join(f"{rpy.get(k, 0.0):.9g}" for k in "rpy"),
            })
        if joint.get("axis"):
            ET.SubElement(element, "axis", {
                "xyz": " ".join(f"{joint['axis'].get(k, 0.0):.9g}" for k in "xyz")})

        limits = joint.get("limits")
        if limits and joint["type"] in NEEDS_LIMIT:
            own, unit = validate.limit_fields(joint["type"]), in_record(joint["type"])
            ET.SubElement(element, "limit", {
                "lower": f"{limits[own['lower']] / unit:.9g}",
                "upper": f"{limits[own['upper']] / unit:.9g}",
                "effort": f"{limits[own['effort']]:.9g}",
                "velocity": f"{limits[own['velocity']] / unit:.9g}"})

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

    xml = minidom.parseString(ET.tostring(root)).toprettyxml(indent="  ")
    header = ("<!-- Exported by ClawBot. Lengths are metres (REP-103); the source\n"
              "     record is millimetres (ADR-0005). Provenance does not survive:\n"
              "     URDF has nowhere to record where a joint limit came from. -->\n")
    left_out = weights_left_out(robot)
    if left_out:
        # No id in here: one may contain `--`, which XML does not allow in a comment.
        text = ("This file has no weights. Where the source record has one for a link, the "
                "link says so below. "
                + ("The record has one for the tool, and the tool itself is not in this file. "
                   if "the tool" in left_out else "") + NO_WEIGHT)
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
        robot, notes = import_urdf(args.file, args.robot_id)
        print(json.dumps(robot, indent=2))
        for note in notes:
            print(f"note: {note}", file=sys.stderr)
        if notes:
            print(f"\n{len(notes)} note(s) above. Read them before using the record: each is a "
                  f"place where it differs from the file, or where the file leaves something open "
                  f"or says something no robot can be.", file=sys.stderr)
        return 0

    for path in sorted((ROOT / "data" / "robots").glob("*.json")):
        robot = json.loads(path.read_text(encoding="utf-8"))
        if robot.get("robot_id") == args.robot_id:
            break
    else:
        print(f"no robot '{args.robot_id}' in data/robots/", file=sys.stderr)
        return 1

    xml, refusals = export_urdf(robot)
    if refusals:
        print(f"REFUSED: cannot export '{args.robot_id}' as URDF.\n", file=sys.stderr)
        for refusal in refusals:
            print(f"  {refusal}", file=sys.stderr)
        print(f"\nThis is ADR-0007 working, not a bug. URDF has no way to say "
              f"'unknown' for a\nlimit, so a record honest about what nobody sourced has no "
              f"valid representation\nin it. Fill in the sources, or keep the record and "
              f"lose the export.", file=sys.stderr)
        return 1
    print(xml)
    left_out = weights_left_out(robot)
    for part in left_out:
        print(f"note: the weight of {part} is not in this file", file=sys.stderr)
    if left_out:
        print(f"\n{len(left_out)} note(s) above. {NO_WEIGHT}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
