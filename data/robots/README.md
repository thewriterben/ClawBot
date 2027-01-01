# data/robots/

One robot per file, validated against [`schema/robot.schema.json`](../../schema/robot.schema.json), every entry citing its sources.

**The first record is `pan-tilt-mg90s`**, a two-DOF pan-tilt on unbranded MG90S clones. It was written before the build, so that `validate.py` is the checklist rather than the audit. Its structure and its actuator wiring are real. Every dimension is a `TODO(source)` placeholder and both joints have `limits: null`, so `reach` and `hold` answer `incomplete`, a URDF export is refused, and each of them names the joints.

**No number from recall.** A placeholder stays one until somebody has measured the built mechanism. A plausible arm written from recall — 300 mm links, ±90° joints, a 2 Nm servo — would validate cleanly and be entirely fictional, which is the precise failure the schema exists to prevent. It would also be the worst kind of seed data, because everything built afterwards would be tested against it. That is why this folder had no record until there was a mechanism to build.

Robot *designs* are shareable reference data and live here. Robots *you own* are mutable user state and do not — `owned-robots.json` is git-ignored, the same split OpenBuildCore applies to `inventory.json` and `machines.json` (its ADR-0001, platform decision PD-2).

See [`ROADMAP.md`](../../ROADMAP.md): the next step for this record is to measure the built mechanism and to replace the placeholders.
