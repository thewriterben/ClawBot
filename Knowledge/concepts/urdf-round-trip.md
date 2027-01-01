---
title: The URDF round trip, and what it costs ADR-0005
type: concept
updated: 2026-12-31
sources:
  - https://raw.githubusercontent.com/ros/urdfdom/master/xsd/urdf.xsd (retrieved 2026-08-22)
  - https://raw.githubusercontent.com/ros/urdfdom/master/urdf_parser/src/joint.cpp (retrieved 2026-08-22)
  - https://raw.githubusercontent.com/ros-infrastructure/rep/master/rep-0103.rst (retrieved 2026-08-22)
  - https://raw.githubusercontent.com/ros/urdfdom/bfcf29f39cc3e0fa13e5572f36b4b8c42d4f5ce1/xsd/urdf.xsd (retrieved 2026-12-30)
  - https://raw.githubusercontent.com/ros/urdfdom/bfcf29f39cc3e0fa13e5572f36b4b8c42d4f5ce1/urdf_parser/src/joint.cpp (retrieved 2026-12-30)
  - https://raw.githubusercontent.com/ros/urdfdom/bfcf29f39cc3e0fa13e5572f36b4b8c42d4f5ce1/urdf_parser/src/link.cpp (retrieved 2026-12-30)
  - https://raw.githubusercontent.com/ros/urdfdom_headers/d80638ab03ab409eca4873c3e34dd36aa8392125/include/urdf_model/model.hpp (retrieved 2026-12-30)
  - https://raw.githubusercontent.com/ros2/common_interfaces/a24bc1fbaed2fca1ffa916ddb61a2a730f529d95/sensor_msgs/msg/JointState.msg (retrieved 2026-12-30)
  - https://raw.githubusercontent.com/ros2/ros2_documentation/5ff6b51022127957ba0c440292c9f702d3275a9a/source/Capabilities/Simulation/URDF/Building-a-Movable-Robot-Model-with-URDF.rst (retrieved 2026-12-30)
  - https://raw.githubusercontent.com/ros-industrial/universal_robot/f2f8613b357ef5a704b9befbbcb967fd024e9bd4/ur_description/urdf/inc/ur_macro.xacro (retrieved 2026-12-31)
  - ClawBot/schema/robot.schema.json
  - ClawBot/DECISIONS.md (ADR-0003, ADR-0005, ADR-0031, ADR-0032, ADR-0033, ADR-0035, ADR-0036)
---

# The URDF round trip, and what it costs ADR-0005

[[open-questions]] question 1, and [[inherited-invariants]] #8 — the breach ClawBot recorded
against itself on the day it was created. ADR-0005 chose a URDF-shaped tree over DH
parameters and justified it with a claim about a converter nobody had written:

> "Structurally URDF, so a converter is a mapping rather than a reinterpretation."

The sources are now read ([[urdf-spec]], [[rep-103-units]]). **The claim is half right, and
the half that is wrong is the half ClawBot cares about.**

The *structure* does map: links, joints, parent/child, origin, axis, limits. That was never
really in doubt. What does not map is **absence** — and absence is the thing ADR-0003 and
ADR-0004 are built out of.

## Export: ClawBot's honesty is not expressible

ClawBot's whole position on unknown data is that `limits: null` means UNKNOWN, never
unlimited, and that a derivation over it answers "incomplete" and names the joint.

`urdfdom` **will not parse a revolute or prismatic joint without a `limit` element**, and
within one, a missing `effort` or `velocity` is fatal. So a ClawBot record in exactly the
state ADR-0003 was designed to handle — a real mechanism whose joint travel nobody has
sourced yet — **has no valid URDF representation at all.**

There are three ways out and only one is acceptable:

| Option | Verdict |
|---|---|
| Emit `lower="0" upper="0"` | **Refused.** Silently converts UNKNOWN into "locked at zero", inventing a physical claim. Invariant #1 and #3 together. |
| Emit some wide default | **Refused.** Invents travel the mechanism may not have; over-claims in the same direction ADR-0003 already regrets on self-collision. |
| **Refuse to export, name the joint** | The only one consistent with the repo. Export fails loudly the way OpenBuildCore's placeholder envelope failed every fit check. |

So URDF export is **partial by construction** — a fully-sourced robot exports, an honest
incomplete one does not. That is a real limitation and it belongs in the ADR, not here.

A weight stops no export, because there the format can say "unknown": a link needs no
`<inertial>`. So the weight is left out, and the link says so in the file (ADR-0033).

A torque or a speed that nobody gave stops none either, if the joint turns without stops: such a
joint needs no `<limit>`. But a `<limit>` with only one of `effort` and `velocity` is an error on
a joint of any type. So a record with only one of them exports with neither, and the file says
which one the record has (ADR-0035).

**A tool has no word in URDF.** It is written as a link of its own, on a fixed joint at its
offset. The files of ROS-Industrial for the arms of Universal Robots have an empty link `tool0`
in the same way (ADR-0035).

## Import: URDF's defaults must not be believed

The mirror problem, and the more dangerous one because it is silent.

- A joint with `<limit effort="10" velocity="1"/>` and no bounds parses cleanly as
  `lower = upper = 0`. Indistinguishable in the parsed tree from a genuinely locked joint.
- A joint with no `axis` becomes `(1, 0, 0)` with a debug log nobody reads.
- A mass with no `origin` sits at the link's own origin, and nothing is logged. A weight
  there does not load the joint that moves the link (ADR-0031).
- `<limit>` names no unit. `effort` is a torque on a joint that turns and a force on one that
  slides, and `velocity` is in rad/s or in m/s. Nothing in the element says which, so the type of
  the joint has to (ADR-0032).
- Links and joints that are no tree can load. urdfdom refuses a file with no root link or with
  two. It takes a link with two parents, and a ring of joints beside the tree (ADR-0032).
- `effort` and `velocity` have the default `0` in the XSD. So a `0` in a file can stand for a
  number that nobody gave, and imports as unknown (ADR-0035).
- urdfdom's own export writes `lower` and `upper` into every `<limit>`, also where nobody gave
  any. So stops on a `continuous` joint say nothing, and are not imported. On a joint of
  another type `lower="0" upper="0"` imports as it stands, with a note: it can be a joint that
  cannot move, or one whose stops nobody gave (ADR-0035).
- A text where a number belongs, such as `effort="abc"` or an `xyz` with two numbers, is no
  gap. Read as one, such an `xyz` puts the joint at the origin of its parent. So the import
  names every such place and makes no record (ADR-0036).

An importer that trusts the parser's output writes plausible values into a repo whose
entire purpose is refusing them. **The importer must read the XML, not the parsed tree** —
because the parse is where the absence is destroyed. An attribute that was not present
imports as absent; `source.citation` for such a joint records that the value was defaulted
by the format, not stated by the author.

## What else does not survive

| URDF | ClawBot today | Disposition |
|---|---|---|
| `floating`, `planar` joint types | absent from the enum | **being added** — see the base-frame decision |
| `mimic` (coupled joints) | no equivalent | **being added** — coupled tree, not a loop |
| many `visual` / `collision` per link | none | out of scope; geometry is [[opendesigncore]]'s (ADR-0006) |
| full inertia tensor | `mass_g` and `center_of_mass_mm` | the tensor is needed for dynamics, which ADR-0004 refuses. Import keeps the weight and its place, and notes the tensor. Export leaves the weight out, because readers do worse with a weight that has no inertia than with none (ADR-0033) |
| `safety_controller` soft limits | none | a *second* limit set. Which one binds a derivation is undecided. |
| `transmission` / `mechanicalReduction` | `actuator_id` + `gear_ratio` | maps, roughly |
| `dynamics` damping/friction | none | out of scope, and both default to `0` in URDF — the same absence-as-zero trap |
| lengths in **metres** (REP-103) | millimetres (ADR-0005) | converts; one boundary, one factor of 1000. The `multiplier` of a `mimic` between a joint that slides and one that turns has a length in it too (ADR-0031) |
| `effort` and `velocity`: N·m and rad/s where the joint turns, N and m/s where it slides | `effort_nm` and `velocity_rad_s`, or `effort_n` and `velocity_mm_s` | converts by the type of the joint (ADR-0032) |
| no word for a tool | `tool`, with an offset | export writes a link on a fixed joint named `tool_mount`. Import does not know it again: the tool comes back as a link, and a note says so (ADR-0035). The record leaves open whether there is a tool (ADR-0036) |

## The verdict on ADR-0005

**The decision stands; its consequences section is wrong and needs amending.** DH is still
refused for the reason given, and the reason is now better than it was — see
[[dh-conventions]], which adds two arguments ADR-0005 did not make.

But "a converter is a mapping rather than a reinterpretation" was too strong, and it was
made without evidence in the way invariant #8 warns about. The honest form: *structure maps
both ways; absence maps neither way, and the importer and exporter each need an explicit
rule for it.*

This is the second time the platform has learned this. PD-1 chose atopile from documentation
and a web search and it survived four hours. This claim survived a day, and only because
nobody tried it.
