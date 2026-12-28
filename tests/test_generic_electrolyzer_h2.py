"""Tests for the generic electrolyzer component for hydrogen production.

This module contains tests for the generic_electrolyzer_h2 component, which simulates
green hydrogen production via electrolysis. Tests verify hydrogen flow rate calculations
based on electrical load input and activation state.
"""

import json

import pandas as pd
import pytest

from hisim import component as cp, loadtypes as lt, log
from hisim.components import generic_electrolyzer_h2
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft


@pytest.mark.base
def test_electrolyzer() -> None:
    """Verify hydrogen flow rate output of the generic electrolyzer under a fixed electrical load.

    Constructs an `Electrolyzer` with a PEM configuration (nominal load 987 kW, max load
    ~1028 kW, nominal H2 flow rate 18.875 kg/h), feeds a fake electrical load of 850.6 kW
    and an activation state of 1, then asserts that the produced hydrogen flow rate matches
    the expected value (~0.6218 kg/h) when the electrolyzer is active, and is zero when the
    activation state indicates off or standby.
    """
    seconds_per_timestep = 60
    my_simulation_parameters = SimulationParameters.one_day_only(2021, seconds_per_timestep)

    name: str = "HTecME450"
    electrolyzer_type: str = "PEM"
    nom_load: float = 987.0  # [kW]
    max_load: float = 1028.225  # [kW]
    nom_h2_flow_rate: float = 18.875  # [kg/h]
    faraday_eff: float = 0.999
    i_cell_nom: float = 2.0  # [A/cm^2]
    ramp_up_rate: float = 0.03  # [%/s]
    ramp_down_rate: float = 0.25  # [%/s]

    timestep = 1

    # ===================================================================================================================
    # Setup Electrolyzer
    my_electrolyzer_config = generic_electrolyzer_h2.ElectrolyzerConfig(
        component_id=ComponentID(name=name),
        electrolyzer_type=electrolyzer_type,
        nom_load=nom_load,
        max_load=max_load,
        nom_h2_flow_rate=nom_h2_flow_rate,
        faraday_eff=faraday_eff,
        i_cell_nom=i_cell_nom,
        ramp_up_rate=ramp_up_rate,
        ramp_down_rate=ramp_down_rate,
    )
    my_electrolyzer = generic_electrolyzer_h2.Electrolyzer(
        config=my_electrolyzer_config, my_simulation_parameters=my_simulation_parameters
    )

    # ===================================================================================================================
    # Set Fake Inputs
    load_input = cp.ComponentOutput(
        "FakeLoadInput",
        "LoadInput",
        lt.LoadTypes.ELECTRICITY,
        lt.Units.KILOWATT,
        component_id=ComponentID("FakeLoadInput"),
    )

    input_state = cp.ComponentOutput(
        "FakeInputState",
        "InputState",
        lt.LoadTypes.ACTIVATION,
        lt.Units.ANY,
        component_id=ComponentID("FakeInputState"),
    )

    number_of_outputs = fft.get_number_of_outputs([load_input, input_state])

    my_electrolyzer.load_input.source_output = load_input
    my_electrolyzer.input_state.source_output = input_state

    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_outputs)

    # Add Global Index and set values for fake Inputs
    fft.add_global_index_of_components([load_input, input_state])

    stsv.values[load_input.global_index] = 850.6

    stsv.values[input_state.global_index] = 1

    # Simulate
    my_electrolyzer.i_prepare_simulation()
    my_electrolyzer.i_restore_state()
    my_electrolyzer.i_simulate(timestep, stsv, False)
    log.information(str(stsv.values))

    # Checking differnt values
    if stsv.values[input_state.global_index] == -1:
        assert stsv.values[my_electrolyzer.hydrogen_flow_rate.global_index] == 0

    elif stsv.values[input_state.global_index] == 0:
        assert stsv.values[my_electrolyzer.hydrogen_flow_rate.global_index] == 0

    else:
        assert stsv.values[my_electrolyzer.hydrogen_flow_rate.global_index] == pytest.approx(0.621840650119573)

    # python -m pytest ../tests/test_generic_electrolyzer_h2.py


def _build_config(nom_load: float = 987.0) -> generic_electrolyzer_h2.ElectrolyzerConfig:
    """Build the PEM configuration of the tests above, optionally at another rating.

    Everything else about the machine is held fixed.

    Args:
        nom_load: nominal electrical load in kW.

    Returns:
        ElectrolyzerConfig: the HTecME450 PEM configuration at that rating.
    """
    return generic_electrolyzer_h2.ElectrolyzerConfig(
        component_id=ComponentID(name="HTecME450"),
        electrolyzer_type="PEM",
        nom_load=nom_load,
        max_load=1028.225,
        nom_h2_flow_rate=18.875,
        faraday_eff=0.999,
        i_cell_nom=2.0,
        ramp_up_rate=0.03,
        ramp_down_rate=0.25,
    )


def _build_electrolyzer() -> generic_electrolyzer_h2.Electrolyzer:
    """Construct the PEM electrolyzer of the tests above, for the KPI tests below."""
    return generic_electrolyzer_h2.Electrolyzer(
        config=_build_config(), my_simulation_parameters=SimulationParameters.one_day_only(2021, 60)
    )


@pytest.mark.base
def test_electrolyzer_kpi_entries_read_the_final_cumulative_values() -> None:
    """The three electrolyzer KPIs are the final values of its own cumulative outputs.

    The component integrates hydrogen, energy and operating time per timestep itself, so the KPI
    must read the last value rather than sum the column -- summing a cumulative series
    double-counts, which is exactly what a wrong implementation would do and what the hand-picked
    monotone series here would expose.

    A foreign component's column is prepended the way the real caller hands the whole run's
    outputs over: the component_name filter is what keeps this electrolyzer from reading another
    device's values, and the prepend also moves its own columns off index zero.
    """
    electrolyzer = _build_electrolyzer()
    foreign = cp.ComponentOutput(
        "PVSystem",
        "TotalEnergyConsumed",
        lt.LoadTypes.ELECTRICITY,
        lt.Units.KWH,
        component_id=ComponentID(name="PVSystem"),
    )
    outputs = [
        foreign,
        electrolyzer.total_hydrogen,
        electrolyzer.total_energy_consumed,
        electrolyzer.operating_time,
    ]
    frame = pd.DataFrame({0: [7000.0, 8000.0], 1: [1.0, 2.5], 2: [40.0, 90.0], 3: [0.5, 1.25]})

    entries = {e.name: e for e in electrolyzer.component_kpi_entries(outputs, frame)}

    assert entries["Hydrogen produced"].value == pytest.approx(2.5)
    assert entries["Electrical energy consumed"].value == pytest.approx(90.0)
    assert entries["Operating time"].value == pytest.approx(1.25)
    assert all(e.source == electrolyzer.kpi_source() for e in entries.values()), (
        "every entry carries its component's source, the address its key is qualified with"
    )
    assert all(e.name_of_source_component == electrolyzer.component_name for e in entries.values())
    for entry in entries.values():
        json.dumps(entry.to_dict())  # the KPI JSON writer serializes exactly this; it must not raise


@pytest.mark.base
def test_electrolyzer_kpi_entries_refuse_a_missing_output() -> None:
    """A missing cumulative column raises naming the KPI instead of reporting nothing."""
    electrolyzer = _build_electrolyzer()

    with pytest.raises(ValueError, match="Hydrogen produced"):
        electrolyzer.component_kpi_entries([electrolyzer.total_energy_consumed], pd.DataFrame({0: [1.0]}))


@pytest.mark.base
def test_electrolyzer_kpi_entries_refuse_nan_instead_of_misreading() -> None:
    """A NaN in a cumulative column raises instead of becoming the reported final value.

    The KPIs read the last row, so a NaN there would be reported verbatim as the indicator, and a
    NaN earlier in the series marks a column that was not written every timestep -- either way the
    value cannot be trusted, and a wrong number that looks real is worse than a loud refusal.
    """
    electrolyzer = _build_electrolyzer()
    outputs = [
        electrolyzer.total_hydrogen,
        electrolyzer.total_energy_consumed,
        electrolyzer.operating_time,
    ]
    frame = pd.DataFrame({0: [1.0, float("nan")], 1: [40.0, 90.0], 2: [0.5, 1.25]})

    with pytest.raises(ValueError, match="Hydrogen produced"):
        electrolyzer.component_kpi_entries(outputs, frame)


@pytest.mark.base
def test_electrolyzer_config_refuses_a_non_positive_nominal_load() -> None:
    """A nominal load of zero or less is refused at construction, by value.

    The investment cost is the nominal load times a price per kilowatt, so an unrated machine
    would be costed at zero euros and reported as an answer -- a device that reads as free rather
    than as unsized. The configuration is where that stops.
    """
    for wrong in (0.0, -1.0):
        with pytest.raises(ValueError, match="nominal load"):
            _build_config(nom_load=wrong)


@pytest.mark.base
def test_electrolyzer_config_refuses_a_maximum_load_below_the_nominal_one() -> None:
    """A maximum load below the nominal one is refused at construction, by value.

    Such a machine cannot reach its own rating: the controller would distribute a load it can
    never be given, and the run would report plausible numbers for a device that cannot exist.
    """
    with pytest.raises(ValueError, match="maximum load"):
        # _build_config pins max_load at 1028.225 kW, so a nominal load above that inverts the two.
        _build_config(nom_load=2000.0)


@pytest.mark.base
def test_the_production_curves_go_through_the_nominal_point() -> None:
    """Catches curves scaled to another point than the nominal one, and two curves that disagree.

    At the nominal 2 A/cm² the PEM cell has 1.875 V, so the stack needs 1.875 V * 2 * 96485 C/mol / 2.01588 g/mol / 3600 s/h
    / 0.999 = 49.906 kWh/kg, which is 941.99 kW at 18.875 kg/h. The 45.01 kW left of the 987 kW are the auxiliary power,
    and the curve gives the nominal flow at the nominal load plus that power.
    """
    flow, flow_per_electricity = generic_electrolyzer_h2.Electrolyzer.hydrogen_production_curves(
        electrolyzer_type="PEM",
        nominal_load_in_kilowatt=987.0,
        nominal_hydrogen_flow_in_kilogram_per_hour=18.875,
        faraday_efficiency=0.999,
        nominal_current_density_in_ampere_per_cm2=2.0,
    )

    assert float(flow(1032.012013595)) == pytest.approx(18.875, rel=1e-9)
    assert float(flow_per_electricity(1032.012013595)) == pytest.approx(18.875 / 1032.012013595, rel=1e-9)


@pytest.mark.base
def test_a_technology_without_a_curve_is_refused() -> None:
    """Catches a mistyped technology that runs on another one's curve."""
    with pytest.raises(ValueError, match="Steam is invalid technology.*PEM"):
        generic_electrolyzer_h2.Electrolyzer.read_curve_data(
            generic_electrolyzer_h2.Electrolyzer.POLARIZATION_CURVE_FILE_NAME, "Steam"
        )


@pytest.mark.base
@pytest.mark.parametrize(("state", "efficiency", "hydrogen_in_kilogram_per_hour"), [(1, 0.75, 1.125112511), (0, 0.0, 0.0), (-1, 0.0, 0.0)])
def test_the_solid_oxide_machine_follows_its_efficiency_curve(
    state: int, efficiency: float, hydrogen_in_kilogram_per_hour: float
) -> None:
    """Catches a wrong share of the load: 50 kW of 100 kW lie halfway between 70 and 80 %, and 37.5 kW are 1.125 kg/h."""
    curve = {"load_perc": [0.0, 1.0], "sys_eff": [0.7, 0.8]}

    result = generic_electrolyzer_h2.Electrolyzer.soec_efficiency(curve, current_load_in_kilowatt=50.0, max_load_in_kilowatt=100.0, state=state)

    assert result == pytest.approx((efficiency, hydrogen_in_kilogram_per_hour), rel=1e-9)
