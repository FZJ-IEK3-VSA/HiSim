//! The fixed-flow pump's design-flow branch: finite, positive, and otherwise Python's refusal.

use super::*;

/// Catches a pump that defaults a non-finite or non-positive design flow, or loses the caller's refusal message.
#[test]
fn a_pump_needs_a_positive_finite_design_flow() {
    // A 0.5 kg/s design flow is finite and above zero, so the pump keeps it unchanged.
    assert_eq!(constant_flow_pump_design_flow(0.5).expect("a flow"), 0.5);
    let subnormal = f64::from_bits(1);
    assert_eq!(constant_flow_pump_design_flow(subnormal).expect("a finite positive flow"), subnormal);

    let refusal_prefix = "A ConstantFlowPump needs a finite design flow above 0 kg/s"; // source: Python's `pumps.py`
    for flow in [0.0, -0.0, -1.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
        let error = constant_flow_pump_design_flow(flow).expect_err("a bad flow");
        assert_eq!(error.class_name, "ValueError", "{flow}");
        assert!(error.message.starts_with(refusal_prefix), "{flow}: {}", error.message);
        assert!(error.message.contains("it runs that flow whatever the heat"), "{flow}: {}", error.message);
    }
    let nan = constant_flow_pump_design_flow(f64::NAN).expect_err("NaN is refused");
    assert!(nan.message.contains("got nan"), "{}", nan.message);
    let infinity = constant_flow_pump_design_flow(f64::INFINITY).expect_err("infinity is refused");
    assert!(infinity.message.contains("got inf"), "{}", infinity.message);
}
