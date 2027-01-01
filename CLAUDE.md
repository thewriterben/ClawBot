# ClawBot — working rules

Read [`DECISIONS.md`](DECISIONS.md) before changing anything structural. The ADRs are the reasoning, not a changelog; a decision reversed without a superseding ADR is a decision lost.

## The invariant

**Never invent physical data.** Every number that describes hardware — a joint limit, a link length, a torque — comes from a cited source, or it is absent, or it is a `TODO(source)` placeholder that fails loudly until a real source arrives. A plausible number is worse than a missing one, because a missing number announces itself and a plausible one does not.

This is inherited from the platform, not local policy. See `Knowledge/concepts/inherited-invariants.md`.

## Specific refusals

These are decided. If a change would introduce one, it needs a superseding ADR, not a commit message.

| Refused | Why | ADR |
|---|---|---|
| A `reach_mm` field | A vendor reach figure is a radius to an unstated frame, before a tool, over a sphere the arm cannot fill | ADR-0003 |
| A scalar `payload_kg` | Capacity is a function of pose; one number is true at one configuration | ADR-0004 |
| Stall torque in a capacity derivation | It is an instantaneous figure the actuator cannot sustain | ADR-0004 |
| DH parameters as the stored form | Two incompatible conventions; the table does not record which — and it cannot carry the tool transform or branch | ADR-0005, ADR-0007 |
| Degrees in a data file | `_rad` in the file, degrees only in rendered output | ADR-0005 |
| Importing a peer repo | The peers meet at data that already had to exist | ADR-0006 |
| Exporting URDF with a zero for an unknown limit | The format cannot say "unknown"; export refuses and names the joint instead | ADR-0007 |
| Importing URDF through the parsed tree | The parse is where absence is destroyed — missing bounds become `0`, a missing axis becomes `(1,0,0)` | ADR-0007 |
| A world-coordinate reach or capacity answer | Every answer is relative to `base_link`; a world pose has no source here | ADR-0009 |
| Assuming z-up for a non-fixed base | Gravity direction is unknown, so a static capacity answers incomplete rather than assuming level ground | ADR-0009 |
| Commanding an actuator, or solving IK | ClawBot publishes the contract; the loop stays behind Oh-Ben-Claw's Track 0 | ADR-0010 |
| Writing another repo's config format | That takes its format as a dependency, which is the coupling ADR-0006 prevents | ADR-0010 |
| A modelled build time, or summed per-step estimates | Summing guesses produces a total more precise than any of its inputs | ADR-0011 |
| A fastener torque defaulting to "hand tight" | Absent means UNKNOWN; a stripped insert in a printed part is unrecoverable | ADR-0011 |
| Reading `permits_full_travel: null` as true | Null means nobody checked, and an unchecked cable run makes reach over-claim | ADR-0012 |
| Inventing a `size_mm` for a `provenance_ref` link | ClawBot holds the hash and not the bounding box; OBC's `can-print --from-sidecar` judges the real geometry | ADR-0006 |
| A torque figure as a scalar wearing a voltage | Torque against voltage is a curve; the XM430 spans 26% across its own rated range | ADR-0014 |
| Interpolating between published torque rows | "Approximately linear" is an unsourced model whose output is indistinguishable from a datasheet value | ADR-0014 |
| An affordance score in [0,1] | A float is a frequency estimate and no trials were run — and SayCan consumers *multiply* it, so it would vanish into a product | ADR-0015 |
| A `can` verdict | Sampled reach is sound positive, static capacity sound negative; no combination yields a provable yes | ADR-0015 |
| An MCP tool taking a filesystem path | That is an arbitrary file read wearing a domain-specific name | ADR-0016 |
| An MCP tool that repairs what `validate` finds | A write to `data/` is a person's judgement about physical hardware | ADR-0016 |
| A scalar `gearbox.efficiency` | Efficiency varies with input speed, ratio, load, temperature and lubricant — eight curves, no scalar | ADR-0018 |
| A running efficiency applied to a static hold | Efficiency curves are indexed by input speed; a held pose has none. Wrong in kind, not in value | ADR-0018 |
| Treating a catalogue figure as a fact about your unit | A vendor may be publishing a population average — ±30% unit-to-unit is stated in one datasheet | ADR-0018 |
| Borrowing a branded part's figures for an unbranded clone | `basis` separates a population from a member; a clone is not a member of it, so there is no population it is typical of | ADR-0024 |
| Answering for a pose the robot cannot take | There are no conditions under which a joint stands past its own stop or a cable's; the refusal names the joint and what stops it | ADR-0029 |
| Choosing an end for the tool when the robot has several | The order in which a record lists its joints says nothing about the hardware; the answer is incomplete until the record names the link | ADR-0029 |
| Counting a weight at its link's own joint because nobody said where it sits | There it does not load that joint at all, so a heavy arm passes; `hold` is incomplete until the record gives `center_of_mass_mm` | ADR-0031 |
| Judging a joint that follows another as if it had a motor of its own | One motor carries every joint it moves, each load times its multiplier, and the sum can come out larger or smaller | ADR-0031 |
| A joint's number in a field of the other kind of joint | What turns is measured in radians and N·m, what slides in millimetres and newtons; stops at 90 mm on a hinge were read as 90 rad | ADR-0032 |
| Writing a weight into a URDF file without its inertia | ROS reads the missing inertia as zero, and PyBullet refuses the file; the weight is left out, and each link concerned says so in the file | ADR-0033 |
| An answer over a record that is not what its schema says | `fk` gave coordinates over a joint that leads to a link nobody declared; the answer is incomplete now, and names the fault | ADR-0034 |
| A schema keyword that `validate.py` skips | A rule that nobody checks reads like one that holds; the evaluator stops at a keyword it does not know | ADR-0034 |
| A URDF file that is silent about the tool | It ends where the arm ends, and a reader takes that for the tool; the tool is a link of its own, at its offset | ADR-0035 |
| Taking a 0 for `effort` or `velocity` in a URDF file for a number | The format's own schema puts a 0 where nobody gave one; the import stores unknown and says so | ADR-0035 |
| An answer about a name that two files hold | The file that is read first would decide, and nobody chose it; both files are named instead | ADR-0036 |
| A list of parts or a Rust binding from a record with a fault | A part that the fault hides is missing, one that is there twice is counted twice, and the list looks like any other | ADR-0036 |
| Taking a text that is no number in a URDF file for a missing one | With two numbers in an `xyz`, the joint came to sit at the origin of its parent, in a record that looks finished; the import stops and names the place | ADR-0036 |
| Taking a record that says nothing about a tool for a robot without one | `null` says that there is none; without the line nobody has said so, and a gripper that nobody wrote down has a length and a weight | ADR-0036 |
| Leaving the reason for a missing answer in the server's log | Whoever asks cannot read it there and learns only that the tool failed; a broken file is named to the caller, with its folder | ADR-0037 |
| Answering from a record that gives a field twice | A JSON reader keeps the last value and says nothing of the first, so a joint limit can get lost in a record that looks finished; the file, the place and both values are named instead | ADR-0038 |
| A rule of its own for what a list calls `derivable` | The list said yes where `reach` answered `incomplete`; it goes through the same checks as the answer | ADR-0038 |
| A placeholder as a number in the Rust binding | It stood there like a measured one, and `Option` is there to say what nobody knows; it is `None`, or its row is left out | ADR-0039 |
| Blaming a pose for a joint that never moves | It stands past its stop in every pose; the record is at fault, so the joint, its place and the stop are named and every answer is `incomplete` | ADR-0039 |
| Taking the first of two equal elements in a URDF file | Nothing says which one counts; the import names the element and stops | ADR-0039 |
| Calling a cable checked because one of its joints has a limit | That limit says nothing about the next joint it crosses; each one counts on its own, in the check and the binding as in `reach` | ADR-0040 |
| Working with a number beyond 1e75 | The product of four such numbers no longer fits a float, and the answer was an error of the program that named no number of the record | ADR-0040 |
| `true` as an amount | It is read as 1, so a payload that nobody stated would weigh one gram | ADR-0040 |
| Computing over a `TODO(source)` placeholder | A placeholder is not an assumption a caveat can carry: there are no conditions under which it is right | ADR-0028 |
| Turning a gearbox ceiling into a capacity | 'Do not exceed X' and 'can sustain X' are different claims, and at 9.7:1 the ceiling sits above the motor's own stall torque | ADR-0027 |
| Storing a range whose ends the vendor never explained | `torqueRange` asserts unit-to-unit variation; a source that says nothing has not claimed that, and absent means UNKNOWN | ADR-0026 |
| A `how_determined` that states nothing | A required field can always be satisfied with a word, and the record then *looks* explained | ADR-0026 |
| A force written into a torque field | Newtons are not newton-metres; a linear actuator's output is a force, and a unit error is refused rather than reported | ADR-0025 |
| A stepper's torque indexed by voltage | The published "rated voltage" is rated current times phase resistance — 2.0 A × 1.4 Ω = 2.8 V — not the supply it runs on | ADR-0023 |
| An `at_volts` on a current-indexed torque row | It would make one field name mean two different quantities across two actuator types | ADR-0023 |
| A scalar starting or backdriving torque | Published as ranges spanning an order of magnitude, varying unit to unit | ADR-0021 |
| A `typical` beside a range | It gets read as the answer and the range becomes decoration | ADR-0021 |
| Deriving a passive hold from backdriving torque | That a load below the minimum is held unpowered is a physical claim with no source here, and it fails by letting go | ADR-0021 |
| Inferring a policy category from geometry | A declaration is the author's claim about intent, not something a bounding box implies | ADR-0019 |
| Emitting a fabrication-bound manifest for an undeclared record | BINGO reads an absent declaration AS `none` declared, so emitting makes that claim on the author's behalf | ADR-0019 |
| A `policy_categories` enum in the schema | That forks a taxonomy whose own spec says growth needs a spec revision | ADR-0019 |
| Refusing to *describe* a mechanism in a refused category | A notation that cannot express a thing does not prevent it — it prevents it being described accurately | ADR-0019 |

## Units

- Lengths: millimetres, field suffix `_mm` (OpenPartsCore rule, OpenDesignCore ADR-0004).
- Angles: radians, field suffix `_rad` (ADR-0005).
- Anything else names its unit in the field: `mass_g`, `torque_nm`, `velocity_rad_s`.
- The limits of a joint are in the unit of how it moves: `lower_rad`, `upper_rad`, `effort_nm` and
  `velocity_rad_s` where it turns, `lower_mm`, `upper_mm`, `effort_n` and `velocity_mm_s` where it
  slides (ADR-0032).

## When an answer cannot be given

Say so, and say which input is missing. "Incomplete: joint `shoulder_pitch` has no limits" is a useful answer. A default that lets the computation proceed is not. Absence of evidence is recorded as absence and never as a negative finding — no machines declared means `makeable: null` in OpenBuildCore, and the same rule holds here.

## The knowledge base

[`Knowledge/`](Knowledge/) is an LLM-maintained wiki. Its schema is [`Knowledge/CLAUDE.md`](Knowledge/CLAUDE.md) and it governs everything under that directory. Two rules matter most from outside it:

- **Wiki pages are never evidence.** A number entering a schema, a data file or a computation cites a raw source, never a wiki page.
- **The robotics pages were empty on purpose, and the rule that emptied them still stands.** Six sources were ingested on 2026-08-22 and **all eight topics are answered** — gearbox efficiency last, and it closed by establishing that the number it would have licensed does not apply to the computation it was wanted for (ADR-0018). A seventh source on 2026-08-23 upgraded the one claim those eight left under-sourced; see [[backlash-measurement]]. Filling a page from recall would still manufacture the exact uncited content the invariant refuses, and that rule did not stop applying when the reading list emptied. `Knowledge/concepts/open-questions.md` records what closed and how.

## Status

Pre-alpha. Four schemas (`robot`, `actuator`, `assembly`, `harness`), forty ADRs, seven stdlib
scripts (`validate`, `kinematics`, `affordance`, `manifest`, `urdf`, `emit_rust`,
`check_claims`), an MCP
surface and a zero-dependency Rust binding. 610 Python tests, 42 Rust tests, all run by CI. `data/` holds three
actuator records and one robot record — a two-DOF pan-tilt, written BEFORE the build so
`validate.py` is the checklist rather than the audit. Its structure and actuator wiring are real;
every dimension is a `TODO(source)` placeholder and both joints have `limits: null`, so `reach`,
`affordance` and URDF export all refuse and name the joint. That is the record working, not a
record half-done.

Do not write a README claim the code does not support. Equally: do not leave a status claim
standing after the code has moved past it — this section said "no code" for exactly as long as
that was true.

## Verify with

```
python scripts/validate.py
python scripts/emit_rust.py --check
python -m pytest tests/ -q
cd bindings/rust && cargo test
```

`bindings/rust/src/lib.rs` is **generated and committed**. Never edit it — the types live in
`scripts/emit_rust.py`, and a hand edit works right up until the next regeneration reverts it.

Tests are **known answers, not pinned outputs** — OpenDesignCore's distinction. A pinned-output
test says the code still does what it did; a known-answer test says it does the right thing.
When a test fails, check the arithmetic before changing the expectation.

Stdlib only for `scripts/`, matching OpenPartsCore and OpenBuildCore. `tests/` may use
`jsonschema` to check output against a **peer's own schema file**, and must *skip* rather than
pass when that peer is not checked out — a skipped test is an honest "not checked".
