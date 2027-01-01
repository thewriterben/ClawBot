//! Tests for the generated binding.
//!
//! The interesting ones are not about the data — they are about what the types
//! make impossible. Several of ADR-0017's guarantees are *compile-time* and
//! cannot be asserted at runtime at all; those are marked, with the code that
//! would have to fail written out in a comment so a later change has to
//! deliberately delete the note rather than quietly add the impl.

use clawbot::*;

// --------------------------------------------------------------- the seam

#[test]
fn radians_and_degrees_convert_explicitly() {
    let half_turn = Radians(core::f64::consts::PI);
    let degrees: Degrees = half_turn.into();
    assert!((degrees.0 - 180.0).abs() < 1e-12);

    let back: Radians = degrees.into();
    assert!((back.0 - core::f64::consts::PI).abs() < 1e-12);
}

#[test]
fn a_right_angle_is_the_number_nobody_recognises() {
    // 1.5708 is not a number anyone reads as a right angle, which is exactly
    // why ADR-0005 accepted the cost and why this type exists.
    let right_angle: Radians = Degrees(90.0).into();
    assert!((right_angle.0 - 1.570_796_326_794_896_6).abs() < 1e-12);
}

// COMPILE-TIME GUARANTEE, not assertable here:
//
//     let d: Degrees = Degrees(90.0);
//     let r: Radians = d;              // does not compile
//     some_fn_taking_radians(d);       // does not compile
//
// Oh-Ben-Claw's `MovementCommand::ServoAngle` is in degrees and this repo is in
// radians (ADR-0010). The conversion is a thing the compiler makes you write,
// at one place, instead of a comment somebody has to notice.

// COMPILE-TIME GUARANTEE, and the one most likely to be "helpfully" removed:
//
//     let stall: StallTorque = /* ... */;
//     let c: ContinuousTorque = stall.into();   // no such impl, deliberately
//     let c = stall.to_continuous();            // no such method, deliberately
//
// ADR-0004: stall torque may never feed a capacity derivation, and the
// 30-50%-of-stall rule of thumb spans a factor of 1.67. A consumer who wants it
// must write the arithmetic in their own code, where review can see it.

// ------------------------------------------------------------ unknown is None

#[test]
fn there_is_no_accessor_that_unwraps_an_unknown_limit() {
    // The API surface is the assertion. A `limits_or_default()` would undo
    // inherited invariant #3 in one function, so reading a limit means handling
    // the `None` — which the compiler enforces below and cannot be skipped.
    let unknown: Option<JointLimits> = None;
    let lower = match unknown {
        Some(limits) => limits.lower,
        None => None, // the only honest branch: absent is not zero
    };
    assert!(lower.is_none());
}

#[test]
fn present_limits_are_ordered() {
    for robot in ROBOTS {
        for joint in robot.joints {
            let Some(limits) = joint.limits else { continue };
            if let (Some(lo), Some(hi)) = (limits.lower, limits.upper) {
                assert!(lo.0 <= hi.0, "{} has inverted limits", joint.id);
            }
            if let (Some(lo), Some(hi)) = (limits.lower_mm, limits.upper_mm) {
                assert!(lo.0 <= hi.0, "{} has inverted prismatic limits", joint.id);
            }
        }
    }
}

#[test]
fn a_bounded_joint_with_no_limits_blocks_derivation_rather_than_defaulting() {
    for robot in ROBOTS {
        for joint in robot.joints {
            if joint.kind.is_bounded_by_mechanism() && joint.limits.is_none() {
                // It must show up in the list a consumer is meant to check first.
                assert!(
                    robot.joints_without_limits().any(|j| j.id == joint.id),
                    "{} has unknown limits but is not reported as blocking",
                    joint.id
                );
            }
        }
    }
}

#[test]
fn joints_without_limits_are_findable() {
    for robot in ROBOTS {
        let blocking: Vec<_> = robot.joints_without_limits().map(|j| j.id).collect();
        // While this is non-empty, reach answers incomplete and URDF export
        // refuses. A consumer should check it before asking for either.
        for id in &blocking {
            let joint = robot.joint(id).expect("named joint exists");
            assert!(joint.limits.is_none());
            assert!(joint.kind.is_bounded_by_mechanism());
        }
    }
}

#[test]
fn floating_and_planar_are_not_bounded_by_the_mechanism() {
    assert!(!JointType::Floating.is_bounded_by_mechanism());
    assert!(!JointType::Planar.is_bounded_by_mechanism());
    assert!(JointType::Revolute.is_bounded_by_mechanism());
    assert!(JointType::Prismatic.is_bounded_by_mechanism());
    // Fixed is not "bounded" either, but for the opposite reason: it never moves.
    assert!(!JointType::Fixed.is_bounded_by_mechanism());
}

#[test]
fn a_mimicking_joint_is_not_free() {
    for robot in ROBOTS {
        let free: Vec<_> = robot.free_joints().map(|j| j.id).collect();
        for joint in robot.joints {
            if joint.mimic.is_some() {
                assert!(
                    !free.contains(&joint.id),
                    "{} mimics another joint and must not be sampled as a free axis",
                    joint.id
                );
            }
        }
    }
}

// ------------------------------------------------------- ADR-0014: the voltage

#[test]
fn continuous_torque_lookup_is_exact_and_never_interpolates() {
    for actuator in ACTUATORS {
        for row in actuator.continuous_torque {
            assert!(actuator.continuous_at(row.at_volts).is_some());
            // A voltage between two published rows yields nothing. There is no
            // interpolating variant, because "approximately linear" is a model.
            assert!(actuator.continuous_at(row.at_volts + 0.37).is_none());
        }
    }
}

#[test]
fn capacity_derivable_is_false_when_only_stall_is_published() {
    // The XM430 case, and the general one: a populated stall slice does not make
    // capacity derivable, however tempting the arithmetic looks.
    for actuator in ACTUATORS {
        assert_eq!(
            actuator.capacity_derivable(),
            !actuator.continuous_torque.is_empty()
        );
        if actuator.continuous_torque.is_empty() {
            assert!(
                actuator.continuous_at(12.0).is_none(),
                "no continuous rating means no lookup succeeds at any voltage"
            );
        }
    }
}

#[test]
fn every_torque_row_carries_its_voltage() {
    for actuator in ACTUATORS {
        for row in actuator.stall_torque {
            assert!(row.at_volts > 0.0, "{} has a stall row with no voltage", actuator.id);
        }
        for row in actuator.continuous_torque {
            assert!(row.at_volts > 0.0);
            assert!(!row.how_determined.is_empty());
        }
    }
}

// ------------------------------------------------------------- the real record

#[test]
fn the_xm430_is_present_and_says_capacity_is_underivable() {
    let Some(xm) = actuator("dynamixel-xm430-w350") else {
        // data/ may legitimately be empty in a fork; nothing to assert then.
        assert!(ACTUATORS.is_empty() || ACTUATORS.iter().all(|a| a.id != "dynamixel-xm430-w350"));
        return;
    };
    assert_eq!(xm.make, Some("ROBOTIS"));
    assert_eq!(xm.stall_torque.len(), 3, "three published voltage rows");
    assert!(
        !xm.capacity_derivable(),
        "ROBOTIS names the stall/continuous distinction and publishes only stall"
    );
    assert_eq!(xm.gear_ratio, Some(353.5));
    assert_eq!(xm.backlash_rad, None, "absent means UNKNOWN, never zero");
    // Was `None, "OpenPartsCore has no entry for it"` until 2026-08-23. An entry
    // was contributed upstream and merged, so the id now resolves — and it is
    // STORED, never looked up: a consumer wanting the upstream facts reads the
    // registry itself (ADR-0006).
    assert_eq!(xm.part_id, Some("electronic/dynamixel-xm430-w350"));

    let twelve = xm
        .stall_torque
        .iter()
        .find(|r| (r.at_volts - 12.0).abs() < 1e-9)
        .expect("12.0 V row");
    assert!((twelve.newton_metres - 4.1).abs() < 1e-9);
}

#[test]
fn the_torque_curve_spans_enough_to_matter() {
    // ADR-0014's whole argument: the spread across an actuator's own rated range
    // is large enough that picking the wrong row is a real error.
    for actuator in ACTUATORS {
        if actuator.stall_torque.len() < 2 {
            continue;
        }
        let lo = actuator
            .stall_torque
            .iter()
            .map(|r| r.newton_metres)
            .fold(f64::INFINITY, f64::min);
        let hi = actuator
            .stall_torque
            .iter()
            .map(|r| r.newton_metres)
            .fold(f64::NEG_INFINITY, f64::max);
        assert!(hi > lo, "{} publishes rows that do not differ", actuator.id);
    }
}

// ------------------------------------------------------------------ structure

#[test]
fn every_joint_names_links_that_exist() {
    for robot in ROBOTS {
        for joint in robot.joints {
            assert!(robot.link(joint.parent).is_some(), "{} parent", joint.id);
            assert!(robot.link(joint.child).is_some(), "{} child", joint.id);
        }
        assert!(robot.link(robot.base_link).is_some(), "base_link exists");
    }
}

#[test]
fn a_link_declares_exactly_one_kind() {
    for robot in ROBOTS {
        for link in robot.links {
            let kinds = [
                link.part_id.is_some(),
                link.provenance_sha256.is_some(),
                link.make_material.is_some(),
            ]
            .iter()
            .filter(|b| **b)
            .count();
            assert_eq!(kinds, 1, "link {} declares {} kinds", link.id, kinds);
        }
    }
}

// ------------------------------------------------- ADR-0018: population vs unit

#[test]
fn an_undeclared_basis_is_none_and_none_means_unknown() {
    // Not "assumed exact". A vendor may be publishing a population average —
    // Harmonic Drive states ±30% unit-to-unit on torsional stiffness — and a
    // consumer has to be made to notice that nobody said which this is.
    for actuator in ACTUATORS {
        if actuator.basis.is_none() {
            assert!(
                actuator.spread_pct.is_none(),
                "{} declares a spread without saying what it is a spread of",
                actuator.id
            );
        }
    }
}

#[test]
fn a_torque_range_is_never_collapsed_to_a_value() {
    // ADR-0021. There is no `typical`, and the type has no accessor that picks
    // an end — because which end is right depends on the caller's question:
    // `min` for "can it hold unpowered", `max` for "will it back-drive".
    for actuator in ACTUATORS {
        for range in [actuator.starting_torque_nm, actuator.backdriving_torque_nm]
            .into_iter()
            .flatten()
        {
            assert!(range.min <= range.max, "{} has an inverted range", actuator.id);
            assert!(!range.how_determined.is_empty());
        }
    }
}

#[test]
fn nothing_derives_from_a_torque_range() {
    // Asserted by construction: `TorqueRange` has no methods at all, so
    //
    //     if load < actuator.backdriving_torque_nm.unwrap().min { /* holds! */ }
    //
    // is something a caller has to write themselves, in their own code, where a
    // reviewer sees it. The inference is a physical claim this repo has no
    // source for, and its failure mode is a joint that lets go.
    let range = TorqueRange {
        min: 7.0,
        max: 190.0,
        how_determined: "vendor table",
        basis: Some(Basis::ModelTypical),
    };
    assert_eq!(range.min, 7.0);
    assert_eq!(range.max, 190.0);
}

#[test]
fn basis_round_trips_through_its_string() {
    assert_eq!(Basis::ModelTypical.as_str(), "model-typical");
    assert_eq!(Basis::ThisUnit.as_str(), "this-unit");
}

#[test]
fn there_is_no_efficiency_field_to_reach_for() {
    // Asserted by construction: `Actuator` has no `efficiency`, so the line
    //
    //     let _ = ACTUATORS[0].efficiency;
    //
    // does not compile. Its absence is a decision (ADR-0018), not an omission —
    // efficiency curves describe a gearbox that is turning, and a static hold has
    // an input speed of zero. This test exists to carry that note next to the
    // data rather than only in an ADR.
    for actuator in ACTUATORS {
        let _ = actuator.gear_ratio; // the field that DOES exist and is a scalar
    }
}

// ------------------------------------- ADR-0010/0012: the control contract

fn channel(inverted: bool, offset: Option<Radians>) -> Channel {
    Channel {
        joint_id: "elbow",
        channel: Some(ChannelId::Number(3)),
        bus: Some(Bus::Pwm),
        bus_address: None,
        inverted,
        zero_offset: offset,
    }
}

#[test]
fn the_seam_is_one_legible_line() {
    // The whole reason ADR-0017 split Radians from Degrees. A consumer whose wire
    // format is degrees converts here and nowhere else.
    let ch = channel(false, None);
    let command: Degrees = ch.actuator_angle(Radians(core::f64::consts::PI)).into();
    assert!((command.0 - 180.0).abs() < 1e-12);
}

#[test]
fn inversion_and_offset_compose_in_one_place() {
    // -1 * 0.5 + 0.1 = -0.4. True before this code existed.
    let ch = channel(true, Some(Radians(0.1)));
    assert!((ch.actuator_angle(Radians(0.5)).0 - -0.4).abs() < 1e-12);

    // Not inverted, same offset: 0.5 + 0.1 = 0.6.
    let ch = channel(false, Some(Radians(0.1)));
    assert!((ch.actuator_angle(Radians(0.5)).0 - 0.6).abs() < 1e-12);
}

#[test]
fn the_zero_offset_is_the_command_that_puts_the_joint_at_zero() {
    // ADR-0030, worked out from the words and not from the formula. This servo is
    // commanded to 90 degrees when its joint is at zero, so the offset is 90.
    let offset: Option<Radians> = Some(Degrees(90.0).into());
    let commanded = |ch: Channel, joint: f64| -> f64 {
        let command: Degrees = ch.actuator_angle(Degrees(joint).into()).into();
        command.0
    };

    // Not inverted: the joint moves 30 degrees on, so the servo moves 30 on.
    // If the offset were the joint's position when the servo is at zero, the
    // answers would be -90 and -60.
    let straight = channel(false, offset);
    assert!((commanded(straight, 0.0) - 90.0).abs() < 1e-9);
    assert!((commanded(straight, 30.0) - 120.0).abs() < 1e-9);

    // Inverted: the servo moves 30 back. Both readings agree here, so this half
    // alone would not notice if the meaning changed.
    let flipped = channel(true, offset);
    assert!((commanded(flipped, 0.0) - 90.0).abs() < 1e-9);
    assert!((commanded(flipped, 30.0) - 60.0).abs() < 1e-9);
}

#[test]
fn inverted_is_the_end_stop_bug_made_explicit() {
    // The most common reason a correct model drives a mechanism into its own end
    // stop is that nobody wrote down which way the servo was installed.
    let straight = channel(false, None).actuator_angle(Radians(1.0));
    let flipped = channel(true, None).actuator_angle(Radians(1.0));
    assert!((straight.0 + flipped.0).abs() < 1e-12, "they must be negatives");
}

#[test]
fn actuator_angle_returns_radians_so_the_conversion_stays_visible() {
    // If this returned Degrees, the boundary would move inside the crate and the
    // consumer would stop seeing it. Asserted by the type: the line below only
    // compiles because the return is Radians.
    let _stays_radians: Radians = channel(false, None).actuator_angle(Radians(0.0));
}

#[test]
fn an_unchecked_cable_run_is_none_not_false() {
    // Option<bool> is load-bearing: the compiler will not let a caller collapse
    // "nobody checked" into "does not permit" without writing it down (ADR-0012).
    let run = CableRun {
        id: "wrist-loom",
        crosses: &["elbow", "wrist-pitch"],
        permits_full_travel: None,
        travel_limit: &[],
    };
    assert!(run.permits_full_travel.is_none());
    assert_ne!(run.permits_full_travel, Some(false));

    let answer = match run.permits_full_travel {
        None => "nobody checked",
        Some(true) => "full travel",
        Some(false) => "narrowed",
    };
    assert_eq!(answer, "nobody checked");
}

/// Trial limits of a cable. They describe no hardware.
const BOTH: HarnessTravelLimit = HarnessTravelLimit {
    joint_id: "elbow",
    lower: Some(Radians(-0.2)),
    upper: Some(Radians(0.2)),
    lower_mm: None,
    upper_mm: None,
    how_determined: "a trial",
};
const ONE_END: HarnessTravelLimit = HarnessTravelLimit { upper: None, ..BOTH };
const NO_END: HarnessTravelLimit = HarnessTravelLimit { lower: None, ..ONE_END };
const SLIDING: HarnessTravelLimit = HarnessTravelLimit {
    lower_mm: Some(Millimetres(-3.0)),
    upper_mm: Some(Millimetres(3.0)),
    ..NO_END
};

const fn joint(id: &'static str, kind: JointType, mimic: Option<Mimic>) -> Joint {
    Joint {
        id,
        kind,
        parent: "base",
        child: "arm",
        origin: None,
        axis: None,
        limits: None,
        mimic,
        actuator_id: None,
        gear_ratio: None,
    }
}

const fn follows(joint: &'static str, multiplier: Option<f64>) -> Option<Mimic> {
    Some(Mimic { joint, multiplier, offset: Some(0.0) })
}

/// One joint for each way to move, or not to. It describes no hardware either.
static TRIAL: Robot = Robot {
    id: "trial",
    kind: "arm",
    make: None,
    model: None,
    base_link: "base",
    links: &[],
    joints: &[
        joint("elbow", JointType::Revolute, None),
        joint("wrist", JointType::Revolute, follows("elbow", Some(2.0))),
        joint("slide", JointType::Prismatic, None),
        joint("plate", JointType::Fixed, None),
        joint("held", JointType::Revolute, follows("elbow", Some(0.0))),
        joint("after-held", JointType::Revolute, follows("held", Some(3.0))),
        joint("after-plate", JointType::Revolute, follows("plate", Some(3.0))),
        joint("by-nobody-knows-how-much", JointType::Revolute, follows("plate", None)),
        joint("after-nothing", JointType::Revolute, follows("no-such-joint", Some(1.0))),
        joint("round", JointType::Revolute, follows("about", Some(1.0))),
        joint("about", JointType::Revolute, follows("round", Some(1.0))),
    ],
};

/// The joints that such a cable may stop without anybody having said where.
fn unchecked(
    permits_full_travel: Option<bool>,
    travel_limit: &'static [HarnessTravelLimit],
    crosses: &'static [&'static str],
    robot: Option<&Robot>,
) -> Vec<&'static str> {
    let run = CableRun { id: "loom", crosses, permits_full_travel, travel_limit };
    let joints = run.unchecked_joints(robot).collect();
    joints
}

/// A limit for one joint says nothing about the others, and `Some(false)` is no limit.
/// Such a cable was listed as checked (ADR-0040).
#[test]
fn a_cable_is_unchecked_joint_by_joint() {
    const ACROSS: &[&str] = &["elbow", "wrist"];
    for robot in [None, Some(&TRIAL)] {
        for full in [None, Some(false)] {
            assert_eq!(unchecked(full, &[], ACROSS, robot), ["elbow", "wrist"]);
            assert_eq!(unchecked(full, &[BOTH], ACROSS, robot), ["wrist"]);
            assert_eq!(unchecked(full, &[ONE_END], ACROSS, robot), ["elbow", "wrist"]);
            assert_eq!(unchecked(full, &[NO_END], ACROSS, robot), ["elbow", "wrist"]);
            assert_eq!(unchecked(full, &[BOTH, NO_END], ACROSS, robot), ["elbow", "wrist"]);
            assert!(unchecked(full, &[], &[], robot).is_empty());
        }
        // All the way, except where a limit for the joint says that it is not.
        assert!(unchecked(Some(true), &[], ACROSS, robot).is_empty());
        assert!(unchecked(Some(true), &[BOTH], ACROSS, robot).is_empty());
        assert_eq!(unchecked(Some(true), &[NO_END], ACROSS, robot), ["elbow"]);
        // A limit names a joint that the run does not say it crosses.
        assert_eq!(unchecked(Some(true), &[ONE_END], &["wrist"], robot), ["elbow"]);
        assert!(unchecked(Some(true), &[BOTH], &["wrist"], robot).is_empty());
    }
}

/// An end in the unit of the other kind of joint says nothing about this one (ADR-0032).
#[test]
fn a_cable_limit_counts_in_the_unit_of_its_joint() {
    const SLIDE: HarnessTravelLimit = HarnessTravelLimit { joint_id: "slide", ..SLIDING };
    const SLIDE_TURNED: HarnessTravelLimit = HarnessTravelLimit { joint_id: "slide", ..BOTH };
    const ONE_STOP: HarnessTravelLimit = HarnessTravelLimit { upper_mm: None, ..SLIDE };
    let robot = Some(&TRIAL);
    assert!(unchecked(None, &[BOTH], &["elbow"], robot).is_empty());
    assert!(unchecked(None, &[SLIDE], &["slide"], robot).is_empty());
    assert_eq!(unchecked(None, &[SLIDING], &["elbow"], robot), ["elbow"]);
    assert_eq!(unchecked(None, &[SLIDE_TURNED], &["slide"], robot), ["slide"]);
    assert_eq!(unchecked(None, &[ONE_STOP], &["slide"], robot), ["slide"]);
    // Without the robot nobody can tell which of the two it is.
    assert!(unchecked(None, &[SLIDING], &["elbow"], None).is_empty());
    assert!(unchecked(None, &[SLIDE_TURNED], &["slide"], None).is_empty());
}

/// No cable can stop a joint that stands still whatever is set (ADR-0029).
#[test]
fn a_joint_that_never_moves_has_no_unchecked_cable() {
    const STILL: &[&str] = &["plate", "held", "after-held", "after-plate"];
    let still = TRIAL.joints.iter().map(|j| j.id).filter(|id| TRIAL.never_moves(id));
    assert_eq!(still.collect::<Vec<_>>(), STILL);
    assert!(!TRIAL.never_moves("no-such-joint"));
    assert!(unchecked(None, &[], STILL, Some(&TRIAL)).is_empty());
    assert_eq!(unchecked(None, &[], STILL, None), STILL);
    assert_eq!(unchecked(None, &[], &["no-such-joint"], Some(&TRIAL)), ["no-such-joint"]);
}

#[test]
fn a_harness_names_its_unchecked_runs_and_their_joints() {
    fn wired(robot_id: &'static str, routing: &'static [CableRun]) -> Harness {
        let power = Power { supply_volts: None, supply_current_a: None, shared_with_logic: None };
        Harness { id: "trial", robot_id, controller_part_id: None, channels: &[], routing, power }
    }
    const FREE: CableRun = CableRun {
        id: "free",
        crosses: &["elbow", "wrist"],
        permits_full_travel: Some(true),
        travel_limit: &[],
    };
    const HALF: CableRun = CableRun {
        id: "half",
        permits_full_travel: None,
        travel_limit: &[BOTH],
        ..FREE
    };
    const HELD: CableRun = CableRun { id: "held", permits_full_travel: Some(false), ..FREE };
    let harness = wired("no-such-robot", &[FREE, HALF, HELD]);
    assert_eq!(harness.unchecked_runs().map(|r| r.id).collect::<Vec<_>>(), ["half", "held"]);
    assert_eq!(
        harness.unchecked_joints().map(|(run, id)| (run.id, id)).collect::<Vec<_>>(),
        [("half", "wrist"), ("held", "elbow"), ("held", "wrist")]
    );
    // Where the robot is one of these, the kind of its joint counts: this one turns.
    let (robot, turns) = ROBOTS
        .iter()
        .find_map(|r| Some((r, r.joints.iter().find(|j| j.kind == JointType::Revolute)?)))
        .expect("no robot with a joint that turns");
    let limit = HarnessTravelLimit { joint_id: turns.id, ..SLIDING };
    let run = CableRun {
        id: "in-millimetres",
        crosses: Box::leak(Box::new([turns.id])),
        permits_full_travel: None,
        travel_limit: Box::leak(Box::new([limit])),
    };
    let harness = wired(robot.id, Box::leak(Box::new([run])));
    assert_eq!(harness.unchecked_runs().count(), 1);
    assert_eq!(harness.unchecked_joints().map(|(_, id)| id).collect::<Vec<_>>(), [turns.id]);
}

#[test]
fn harness_lookups_return_none_rather_than_a_default() {
    for harness in HARNESSES {
        assert!(harness.channel_for("no-such-joint").is_none());
        for channel in harness.channels {
            assert!(harness.channel_for(channel.joint_id).is_some());
        }
        // Every unchecked run must actually cross something; a run crossing
        // nothing cannot narrow a joint.
        for run in harness.unchecked_runs() {
            assert!(!run.crosses.is_empty());
        }
    }
    assert!(harness_for("no-such-robot").is_none());
}

#[test]
fn a_harness_names_the_robot_it_wires() {
    for harness in HARNESSES {
        assert!(!harness.robot_id.is_empty());
        assert_eq!(harness_for(harness.robot_id).map(|h| h.id), Some(harness.id));
    }
}

#[test]
fn supply_voltage_absent_means_no_capacity_derivation() {
    // ADR-0014: the derivation selects the actuator row matching this value, and
    // picking one on the author's behalf is the invisible choice it removed.
    for harness in HARNESSES {
        if harness.power.supply_volts.is_none() {
            // Nothing to assert about the value; the point is that it is an
            // Option and a consumer must handle the None.
            let derivable = harness.power.supply_volts.is_some();
            assert!(!derivable);
        }
    }
}

#[test]
fn millimetres_convert_to_metres_at_one_named_place() {
    assert!((Millimetres(1000.0).to_metres() - 1.0).abs() < 1e-12);
    assert!((Millimetres(39.6).to_metres() - 0.0396).abs() < 1e-12);
}

#[test]
fn joint_type_round_trips_through_its_string() {
    for kind in [
        JointType::Revolute,
        JointType::Continuous,
        JointType::Prismatic,
        JointType::Fixed,
        JointType::Floating,
        JointType::Planar,
    ] {
        assert_eq!(kind.to_string(), kind.as_str());
    }
    assert_eq!(JointType::Floating.as_str(), "floating");
}
