# clawbot_mcp

Stdio MCP server exposing the mechanism model.

```
pip install -r clawbot_mcp/requirements.txt
python -m clawbot_mcp.server
```

## Tools

| Tool | Answers |
|---|---|
| `list_robots` | what records exist, and `derivable`: whether `reach` has an answer over one, or what it lacks for that |
| `list_actuators` | what drives them, and `capacity_derivable`: whether there is a continuous torque rating with a source |
| `describe_robot` | the record verbatim; nothing is resolved. `warnings` names a joint that stands past its own stop (ADR-0040) |
| `forward_kinematics` | where every link and the tool sit at a pose |
| `reach` | sampled reachability, with sample count and seed |
| `hold` | static gravity load per joint, labelled an upper bound |
| `can_it` | the affordance verdict — four answers, none of them an unqualified yes |
| `bill_of_parts` | the parts list in OpenBuildCore's vocabulary, with `size_is_placeholder` on every size that still cites `TODO(source)`, and the same warning among its `warnings` |
| `export_urdf` | URDF with the weights and the limits it leaves out, or what in the record stops the export |
| `validate` | every rule, read-only |

## Two things about this surface

**Everything executes; nothing proposes.** OpenDesignCore ADR-0009 splits MCP tools into reads
and deterministic runs that execute, and effects reaching a fabricator that only propose.
ClawBot's propose side is **empty** — not unused, empty. It has no side effects by construction:
ADR-0010 put every actuating loop behind Oh-Ben-Claw's Track 0, and `data/` is edited by people.
Nothing can be added to the propose side without first reversing an ADR.

**No tool takes a filesystem path.** `urdf.py import` reads a file you name, and exposed here
that would be an arbitrary file read wearing a domain-specific name. It stays on the CLI. A
tool taking URDF *text* is a different thing and may be added if the need is real.

## The caveats are the answer

Every tool returns its whole verdict object. A tool returning a bare boolean or a bare distance
would strip the assumptions that ADR-0003, ADR-0004, ADR-0013 and ADR-0015 each require to
travel *inside* the value — the tool offset, the base frame, the sample count and seed, the
"joint-limit result, not a collision result" warning, the "static upper bound" label.

That matters more over MCP than on a CLI, because a tool result is usually summarised by a model
before a human reads it, and a stripped caveat is exactly what a summary drops. If you are
building on this surface, carry the caveats through.

## A refusal says why

An input that cannot be used comes back as an error whose text says which one, and why: a
`robot_id`, `assembly_id` or `harness_id` with no record; an assembly or a harness recorded for
another robot; a `pose_json` that is not JSON, is not finite numbers (`true` and `false` are none,
ADR-0039), names a joint the robot does not have, gives one twice (ADR-0038), or puts one where it
cannot stand (ADR-0029); a `target_mm`
that is not three finite numbers; a `tolerance_mm`, `payload_g` or `samples` that is not finite or is below zero;
`true` or `false` for one of these three or for `seed`; an angle, a position, a tolerance or a payload of more
than 1e75 in size, with which nothing can be worked out (ADR-0040). It is
raised as a `ToolError`, because from SDK 2.1 on an ordinary exception counts as a crash: the
caller reads only which tool failed, and the rest is in the server's log.

A joint left out of `pose_json` stands at zero. Where that is past its stop, the pose is refused
for a joint it does not mention, and so is an empty one.

A fault in a record is not a mistake of the caller. The answer is `incomplete` then, and names
the fault: a joint that leads to a link nobody declared, a number without a source, a field
that the schema does not know (ADR-0034), a joint that never moves and stands past its stop
(ADR-0039). `list_robots` and `list_actuators` show such a record
with its id and its `fault`, and the others in full.

A file that cannot be read leaves nothing to answer from, and neither do two files of one name.
That is an error too. Its text names the file, what is wrong with it, and the folder of `data/`
in which it is corrected, so that nobody looks for the mistake in the question (ADR-0037). A file
that gives a field twice gets the same text, with the field and both values: a JSON reader keeps
only the last one, and nothing in an answer would show that there was another (ADR-0038).

A verdict of `incomplete` or `refused` is an answer, not an error. A robot with several ends whose
record does not say which one carries the tool gets `incomplete`, with `tool.attached_to` under
`missing` (ADR-0029). `hold` answers the same way for a link with a weight and no
`center_of_mass_mm`, with `link centre of mass` under `missing` (ADR-0031).

## Sample counts are clamped, and the clamp is reported

`reach` and `can_it` cap `samples` at 200,000. A large enough N is a denial of service against
the process, and silently honouring it is as bad as silently refusing it — so a clamped request
comes back with a `clamped` field saying what was asked for and what was actually run.
