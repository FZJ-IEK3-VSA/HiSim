"""The heat distribution system caps the emitters' supply internally and draws only the flow that carries its heat.

A buffer charged on PV surplus can be far hotter than a floor heating is designed for. A circuit with its own pump
mixes that water with its own return instead of letting it into the floor: the emitters see
``min(T_in, T_design + 5 K)``, the flow published on the fluid loop is reduced so both ends book the same heat, and the
hot inlet stays visible in its own output and KPI family. A circuit without its own pump cannot mix, and a converged
step that carries a hotter inlet into its emitters is refused.
"""

import json
import math
from pathlib import Path
from typing import Any, ClassVar, Dict, List, NamedTuple, Sequence, Tuple

import numpy as np
import pandas as pd
import pytest
import yaml

from hisim import component as cp, loadtypes as lt
from hisim.components import heat_distribution_system as hds_module
from hisim.components.building.building import Building
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.heating_curve import HeatingCurveController
from hisim.components.simple_water_storage import SimpleHotWaterStorage
from hisim.config import ComponentID
from hisim.energy_system.executor import run_energy_system
from hisim.hydronics import NegativeMassFlowError, Water
from hisim.postprocessing.kpi_computation.kpi_address import ALL_KPIS_FILE_NAME
from hisim.simulationparameters import SimulationParameters
from scripts.golden_kpis import load_golden
from tests.part_load_rigs import AllInputsRig
from tests.test_energy_balance_generators import balance_entry
from tests.test_heat_distribution_pump import HdsRig
from tests.time_resolution_tolerances import RELAXED_TOLERANCES


@pytest.fixture(name="floor_cap_in_celsius")
def fixture_floor_cap_in_celsius() -> float:
    """The rig's floor heating's maximal emitter supply, in °C, read from the component: 35 °C design + 5 K."""
    return float(HdsRig().hds.maximal_emitter_supply_temperature_in_celsius)


@pytest.mark.base
def test_the_floor_cap_is_the_configured_design_supply_plus_the_margin(floor_cap_in_celsius: float) -> None:
    """Catches a cap that no longer follows the configured design supply (35 °C for the rig's floor) plus 5 K."""
    assert floor_cap_in_celsius == 35.0 + HeatDistribution.SUPPLY_MARGIN_ABOVE_DESIGN_IN_KELVIN == 40.0


@pytest.mark.base
def test_a_hot_inlet_is_capped_and_the_drawn_flow_carries_exactly_the_same_heat(floor_cap_in_celsius: float) -> None:
    """Catches a supply above the emitters' limit or a drawn flow that books more or less heat than they deliver.

    With 50 °C in, 28 °C back and a 40 °C limit the emitters see 40 °C and the circuit draws 12/22 of their flow;
    ``m_drawn c (50 - 28)`` then equals ``m_emitter c (40 - 28)``.
    """
    inlet_temperature_in_celsius = 50.0
    return_temperature_in_celsius = 28.0
    emitter_mass_flow_in_kg_per_second = 0.27
    effective = HeatDistribution.emitter_supply_temperature_in_celsius(
        inlet_temperature_in_celsius=inlet_temperature_in_celsius,
        maximal_emitter_supply_temperature_in_celsius=floor_cap_in_celsius,
    )
    drawn = HeatDistribution.mass_flow_drawn_in_kg_per_second(
        inlet_temperature_in_celsius=inlet_temperature_in_celsius,
        effective_supply_temperature_in_celsius=effective,
        return_temperature_in_celsius=return_temperature_in_celsius,
        emitter_mass_flow_in_kg_per_second=emitter_mass_flow_in_kg_per_second,
    )
    assert effective == 40.0
    assert drawn == pytest.approx(emitter_mass_flow_in_kg_per_second * 12.0 / 22.0)
    heat_from_hot_end_in_watt = drawn * Water.SPECIFIC_HEAT_J_PER_KG_K * (inlet_temperature_in_celsius - return_temperature_in_celsius)
    heat_to_emitters_in_watt = (
        emitter_mass_flow_in_kg_per_second * Water.SPECIFIC_HEAT_J_PER_KG_K * (effective - return_temperature_in_celsius)
    )
    assert heat_from_hot_end_in_watt == pytest.approx(heat_to_emitters_in_watt, abs=1e-9)


@pytest.mark.base
@pytest.mark.parametrize("inlet_temperature_in_celsius", [28.0, 35.0, 40.0])
def test_an_inlet_below_or_at_the_limit_draws_the_whole_emitter_flow(
    inlet_temperature_in_celsius: float, floor_cap_in_celsius: float
) -> None:
    """Catches mixing arithmetic applied below the limit, which would change every unchanged result."""
    effective = HeatDistribution.emitter_supply_temperature_in_celsius(
        inlet_temperature_in_celsius=inlet_temperature_in_celsius,
        maximal_emitter_supply_temperature_in_celsius=floor_cap_in_celsius,
    )
    drawn = HeatDistribution.mass_flow_drawn_in_kg_per_second(
        inlet_temperature_in_celsius=inlet_temperature_in_celsius,
        effective_supply_temperature_in_celsius=effective,
        return_temperature_in_celsius=25.0,
        emitter_mass_flow_in_kg_per_second=0.27,
    )
    assert effective == inlet_temperature_in_celsius
    assert drawn == 0.27


@pytest.mark.base
@pytest.mark.parametrize(
    ("inlet_temperature_in_celsius", "effective_supply_temperature_in_celsius", "return_temperature_in_celsius"),
    [(28.0, 28.0, 28.0), (25.0, 25.0, 30.0), (50.0, 40.0, 50.0), (50.0, 40.0, 45.0)],
    ids=["inlet-at-return", "inlet-below-return", "capped-inlet-at-return", "return-above-capped-supply"],
)
def test_each_guard_draws_the_whole_flow_without_dividing(
    inlet_temperature_in_celsius: float,
    effective_supply_temperature_in_celsius: float,
    return_temperature_in_celsius: float,
) -> None:
    """Catches a division by zero, a negative drawn flow, or a mixing ratio applied where the circuit cannot mix.

    The rows reach the three guards of :meth:`HeatDistribution.mass_flow_drawn_in_kg_per_second`: an inlet at or below
    the cap (first two), an inlet at or below the return (first three), and a return above the capped supply, which a
    cooling circuit or a shut valve's standing water can give (last row, 50 °C in, 40 °C capped, 45 °C back).
    """
    assert HeatDistribution.mass_flow_drawn_in_kg_per_second(
        inlet_temperature_in_celsius=inlet_temperature_in_celsius,
        effective_supply_temperature_in_celsius=effective_supply_temperature_in_celsius,
        return_temperature_in_celsius=return_temperature_in_celsius,
        emitter_mass_flow_in_kg_per_second=0.27,
    ) == 0.27


@pytest.mark.base
def test_zero_heat_at_a_capped_supply_draws_nothing() -> None:
    """Catches a hot inlet that keeps drawing water although the emitters exchange no heat."""
    assert HeatDistribution.mass_flow_drawn_in_kg_per_second(
        inlet_temperature_in_celsius=50.0,
        effective_supply_temperature_in_celsius=40.0,
        return_temperature_in_celsius=40.0,
        emitter_mass_flow_in_kg_per_second=0.27,
    ) == 0.0


@pytest.mark.base
def test_a_step_with_mixing_caps_the_supply_publishes_the_drawn_flow_and_closes_its_balance() -> None:
    """Catches a component that caps only its KPI, publishes the emitter flow, or books heat on the wrong side."""
    rig = HdsRig()
    cap_in_celsius = rig.hds.maximal_emitter_supply_temperature_in_celsius
    step = rig.step(valve_state=1, supply_in_celsius=50.0, room_in_celsius=20.0)
    outputs = step.outputs
    drawn_in_kg_per_second = outputs[HeatDistribution.WaterMassFlowHDS]
    delivered_in_watt = outputs[HeatDistribution.ThermalPowerDelivered]
    # Hand-derived EN 442-2 value for floor heating rated Q_n = 7900.2 W at 35/28 °C in 20 °C (n = 1.1, K = 557.5048 W/K^1.1):
    # at 40 °C supply, 20 °C room and 0.27 kg/s, Q = K * ΔT_lm**1.1 = m c (40 - T_ret) gives T_ret = 30.478156 °C and 10746.3527 W.
    emitter_return_in_celsius = 30.478156
    expected_drawn_kg_per_s = (
        HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND * (cap_in_celsius - emitter_return_in_celsius) / (50.0 - emitter_return_in_celsius)
    )
    # Analytical pipe-water mean from 21 °C towards T_inf = 30.478156 °C over 900 s (C = 889,207 J/K).
    pipe_a = expected_drawn_kg_per_s * Water.SPECIFIC_HEAT_J_PER_KG_K * 900.0 / 889_207.0
    pipe_phi = -math.expm1(-pipe_a) / pipe_a
    expected_pipe_mean_in_celsius = emitter_return_in_celsius + (21.0 - emitter_return_in_celsius) * pipe_phi
    published_return_in_celsius = outputs[HeatDistribution.WaterTemperatureOutput]

    assert outputs[HeatDistribution.WaterTemperatureInlet] == 50.0
    assert outputs[HeatDistribution.EffectiveSupplyTemperatureInCelsius] == cap_in_celsius
    assert delivered_in_watt == pytest.approx(10746.3527, rel=1e-6)
    assert published_return_in_celsius == pytest.approx(expected_pipe_mean_in_celsius, abs=1e-4)
    assert drawn_in_kg_per_second < HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
    assert drawn_in_kg_per_second == pytest.approx(expected_drawn_kg_per_s, rel=1e-5)
    heat_from_hot_end_in_watt = drawn_in_kg_per_second * Water.SPECIFIC_HEAT_J_PER_KG_K * (50.0 - emitter_return_in_celsius)
    heat_to_emitters_in_watt = (
        HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND * Water.SPECIFIC_HEAT_J_PER_KG_K * (cap_in_celsius - emitter_return_in_celsius)
    )
    assert heat_from_hot_end_in_watt == pytest.approx(delivered_in_watt, rel=1e-5)
    booked_in_watt = drawn_in_kg_per_second * Water.SPECIFIC_HEAT_J_PER_KG_K * (50.0 - published_return_in_celsius)
    stored_in_watt = outputs[HeatDistribution.ThermalEnergyIncreaseInPipeWater] * 3600.0 / 900.0
    assert booked_in_watt == pytest.approx(delivered_in_watt + stored_in_watt, abs=1e-9)
    assert heat_from_hot_end_in_watt == pytest.approx(heat_to_emitters_in_watt, rel=1e-6)


@pytest.mark.base
def test_a_shut_valve_behind_a_hot_inlet_returns_the_pipe_water() -> None:
    """Catches a shut valve that publishes the hot inlet as the emitters' return, or leaks 50 °C inlet heat.

    With the valve shut no water moves; the 21 °C pipe water cools towards the 20 °C room over 900 s (mean 20.7749 °C,
    giving 408.64 W and losing 102.16 Wh), independent of the 50 °C inlet.
    """
    rig = HdsRig()
    outputs = rig.step(valve_state=0, supply_in_celsius=50.0, room_in_celsius=20.0).outputs
    assert outputs[HeatDistribution.WaterTemperatureInlet] == 50.0
    assert outputs[HeatDistribution.EffectiveSupplyTemperatureInCelsius] == rig.hds.maximal_emitter_supply_temperature_in_celsius
    assert outputs[HeatDistribution.WaterTemperatureOutput] == pytest.approx(20.7749, abs=1e-4)
    assert outputs[HeatDistribution.ThermalPowerDelivered] == pytest.approx(408.64, rel=1e-4)
    assert outputs[HeatDistribution.ThermalEnergyIncreaseInPipeWater] == pytest.approx(-102.16, rel=1e-4)
    assert outputs[HeatDistribution.WaterMassFlowHDS] == 0.0


@pytest.mark.base
def test_a_step_below_the_limit_is_bit_identical_to_the_unmixed_law() -> None:
    """Catches a cap, a mixing division or a changed exchange applied when the inlet needs no mixing."""
    rig = HdsRig()
    step = rig.step(valve_state=1, supply_in_celsius=35.0, room_in_celsius=20.0)
    # 35 °C supply into a 20 °C room at 0.27 kg/s is the rig's exact 35/28 °C design point: 28 °C return, 7900.2 W delivered.
    outputs = step.outputs
    assert outputs[HeatDistribution.EffectiveSupplyTemperatureInCelsius] == 35.0
    assert outputs[HeatDistribution.WaterTemperatureInlet] == 35.0
    assert outputs[HeatDistribution.WaterTemperatureOutput] == pytest.approx(23.8274, abs=1e-4)
    assert outputs[HeatDistribution.ThermalPowerDelivered] == pytest.approx(HdsRig.EMITTER_DESIGN_LOAD_IN_WATT, rel=1e-9)
    assert outputs[HeatDistribution.WaterMassFlowHDS] == HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
    assert outputs[HeatDistribution.ActualPartLoadRatio] == 1.0


@pytest.mark.base
def test_a_chain_without_a_buffer_publishes_the_drawn_flow_to_its_generator() -> None:
    """Catches a boiler or district-heating substation that still reads the emitter circuit's design flow.

    The generator of a chain without a buffer reads ``WaterMassFlowHDS``; with a hot inlet that channel carries
    the reduced drawn flow in the same step. That flow carries, from the 50 °C inlet to the emitters' return, the heat
    the emitters give, which at 40 °C is more than their rating at 35 °C.
    """
    rig = HdsRig()
    cap_in_celsius = rig.hds.maximal_emitter_supply_temperature_in_celsius
    step = rig.step(valve_state=1, supply_in_celsius=50.0, room_in_celsius=20.0)
    outputs = step.outputs
    heat_in_watt = outputs[HeatDistribution.ThermalPowerDelivered]
    assert heat_in_watt > HdsRig.EMITTER_DESIGN_LOAD_IN_WATT
    emitter_return_in_celsius = cap_in_celsius - heat_in_watt / (HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND * Water.SPECIFIC_HEAT_J_PER_KG_K)
    expected_in_kg_per_second = heat_in_watt / (Water.SPECIFIC_HEAT_J_PER_KG_K * (50.0 - emitter_return_in_celsius))
    assert outputs[HeatDistribution.WaterMassFlowHDS] == pytest.approx(expected_in_kg_per_second)
    assert outputs[HeatDistribution.WaterMassFlowHDS] < HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
    assert outputs[HeatDistribution.EffectiveSupplyTemperatureInCelsius] == cap_in_celsius


@pytest.mark.base
def test_a_chain_without_a_buffer_publishes_this_steps_flow_and_closes_the_pipe_water_node() -> None:
    """Without a buffer, flow, temperatures, delivered heat and pipe-water stored change belong to the same step."""
    rig = HdsRig()
    shut = rig.step(valve_state=0, supply_in_celsius=35.0, room_in_celsius=20.0).outputs
    assert shut[HeatDistribution.WaterMassFlowHDS] == 0.0
    shut_delivered_wh = shut[HeatDistribution.ThermalPowerDelivered] * 900.0 / 3600.0
    # the pipe water of 21 °C cools towards the room's 20 °C by exp(-900 s / 1686.2 s), to 20.5864 °C, and gives 102.16 Wh
    assert shut_delivered_wh == pytest.approx(102.16, rel=1e-4)
    assert shut[HeatDistribution.ThermalEnergyIncreaseInPipeWater] == pytest.approx(-shut_delivered_wh, rel=1e-12, abs=1e-9)
    running = rig.step(valve_state=1, supply_in_celsius=35.0, room_in_celsius=20.0).outputs
    assert running[HeatDistribution.WaterMassFlowHDS] == HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
    loop_wh = (
        running[HeatDistribution.WaterMassFlowHDS]
        * Water.SPECIFIC_HEAT_J_PER_KG_K
        * (running[HeatDistribution.WaterTemperatureInlet] - running[HeatDistribution.WaterTemperatureOutput])
        * 900.0
        / 3600.0
    )
    # 35 °C into a 20 °C room is the floor heating's design point, at which it gives its rating
    assert running[HeatDistribution.ThermalPowerDelivered] == pytest.approx(HdsRig.EMITTER_DESIGN_LOAD_IN_WATT, rel=1e-9)
    delivered_wh = running[HeatDistribution.ThermalPowerDelivered] * 900.0 / 3600.0
    stored_wh = running[HeatDistribution.ThermalEnergyIncreaseInPipeWater]
    assert loop_wh == pytest.approx(delivered_wh + stored_wh, rel=1e-12, abs=1e-9)
    # the start-of-step temperature a controller decides on: the end of the shut step, then the end of the running one
    assert running[HeatDistribution.WaterTemperatureAtStartOfStepInCelsius] == pytest.approx(20.5864, abs=1e-4)
    # flowing water closes in on 35 °C - Q / (m c) by exp(-m c 900 s / C), with the 889.21 kJ/K of 1066.56 m of 16 mm pipe
    following = rig.step(valve_state=1, supply_in_celsius=35.0, room_in_celsius=20.0).outputs
    heat_capacity_flow_in_watt_per_kelvin = HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND * Water.SPECIFIC_HEAT_J_PER_KG_K
    equilibrium_in_celsius = 35.0 - HdsRig.EMITTER_DESIGN_LOAD_IN_WATT / heat_capacity_flow_in_watt_per_kelvin
    end_in_celsius = equilibrium_in_celsius + (20.5864 - equilibrium_in_celsius) * math.exp(-heat_capacity_flow_in_watt_per_kelvin * 900.0 / 889_207.0)
    assert following[HeatDistribution.WaterTemperatureAtStartOfStepInCelsius] == pytest.approx(end_in_celsius, abs=1e-3)
    assert stored_wh > following[HeatDistribution.ThermalEnergyIncreaseInPipeWater] > 0.0


@pytest.mark.base
def test_a_standing_circuit_does_not_count_as_a_supply_below_the_curve() -> None:
    """Catches a generator blamed for a supply nobody draws: idle on a standing circuit it publishes its return.

    Four quarter hours against a 35 °C curve: 35 °C and 30 °C with flow, then two at 21 °C with the pump standing.
    """
    hds = HdsRig().hds
    outputs = [
        *hds.outputs,
        cp.ComponentOutput("Building", "TheoreticalHeatingDemand", lt.LoadTypes.HEATING, lt.Units.WATT, component_id=ComponentID("Building")),
        cp.ComponentOutput("Curve", HeatingCurveController.HeatingSeason, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Curve")),
        cp.ComponentOutput(
            "Curve",
            HeatingCurveController.SpaceHeatingSupplyTemperatureSetInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            component_id=ComponentID("Curve"),
        ),
    ]
    columns = {
        HeatDistribution.WaterTemperatureInlet: [35.0, 30.0, 21.0, 21.0],
        HeatDistribution.WaterMassFlowHDS: [0.27, 0.27, 0.0, 0.0],
        HeatingCurveController.HeatingSeason: [1.0] * 4,
        HeatingCurveController.SpaceHeatingSupplyTemperatureSetInCelsius: [35.0] * 4,
    }
    results = pd.DataFrame({index: columns.get(output.field_name, [0.0] * 4) for index, output in enumerate(outputs)})
    entries = {entry.name: entry.value for entry in hds.get_component_kpi_entries(all_outputs=outputs, postprocessing_results=results)}
    assert entries[HeatDistribution.SUPPLY_BELOW_CURVE_HOURS_KPI] == 0.25


class NonPumpingRig:
    """A heat distribution system whose heat generator pumps its circuit, on fake inputs, simulated for single steps.

    The circuit has no pump of its own (``pumps_the_distribution_loop: false``) and reads its flow at
    ``WaterMassFlowInput``. The floor heating is the one of :class:`tests.test_heat_distribution_pump.HdsRig`.
    """

    def __init__(self) -> None:
        """Build the heat distribution system and its fake sources."""
        config = hds_module.HeatDistributionConfig(
            component_id=ComponentID(name="HeatDistributionSystem"),
            water_mass_flow_rate_in_kg_per_second=HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND,
            absolute_conditioned_floor_area_in_m2=HdsRig.FLOOR_AREA_IN_M2,
            emitter_design_load_in_watt=HdsRig.EMITTER_DESIGN_LOAD_IN_WATT,
            heating_system=lt.HeatDistributionSystemType.FLOORHEATING,
            emitter_design_supply_temperature_in_celsius=35.0,
            emitter_design_return_temperature_in_celsius=28.0,
            cooling_enabled=False,
            pumps_the_distribution_loop=False,
        )
        self.hds = HeatDistribution(config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 900))
        self.stsv, self.fakes = AllInputsRig.build(self.hds)

    def step(self, *, supply_in_celsius: float, flow_in_kg_per_second: float, timestep: int = 0) -> Dict[str, float]:
        """Run one heating step from the saved state, check it as the simulator does, save it and return the outputs.

        Args:
            supply_in_celsius: The inlet temperature the generator sends, in °C.
            flow_in_kg_per_second: The flow the generator pumps, in kg/s.
            timestep: The step number.

        Returns:
            The published outputs by field name.
        """
        values = {
            HeatDistribution.State: 1,
            HeatDistribution.ValveOpening: 1.0,
            HeatDistribution.WaterTemperatureInput: supply_in_celsius,
            HeatDistribution.ResidenceTemperatureIndoorAir: 20.0,
            HeatDistribution.RequestedPartLoadRatio: 1.0,
            HeatDistribution.WaterMassFlowInput: flow_in_kg_per_second,
        }
        self.hds.i_restore_state()
        outputs = AllInputsRig.step(self.hds, self.stsv, self.fakes, values, timestep=timestep)
        self.hds.i_doublecheck(timestep, self.stsv)
        self.hds.i_save_state()
        return outputs


@pytest.mark.base
def test_a_circuit_without_its_own_pump_refuses_a_hot_inlet() -> None:
    """Catches a circuit without its own pump that mixes silently, or lets a hot inlet into its emitters unnoticed.

    Without a pump on the emitter side no return can be recirculated, so a 50 °C inlet with flow into a floor capped at
    40 °C is refused once the step has converged; the message names the temperatures and what to change.
    """
    rig = NonPumpingRig()
    with pytest.raises(ValueError, match=r"no pump of its own.*50\.00 °C.*40\.00 °C.*own pump"):
        rig.step(supply_in_celsius=50.0, flow_in_kg_per_second=0.27, timestep=7)


@pytest.mark.base
@pytest.mark.parametrize("bad_flow", [-0.1, math.nan, math.inf, -math.inf])
def test_a_circuit_without_its_own_pump_refuses_negative_or_non_finite_generator_flow(bad_flow: float) -> None:
    """Catches a negative or non-finite generator mass flow being zeroed by a shut valve instead of raising."""
    rig = NonPumpingRig()
    values = {
        HeatDistribution.State: 0,
        HeatDistribution.ValveOpening: 0.0,
        HeatDistribution.WaterTemperatureInput: 35.0,
        HeatDistribution.ResidenceTemperatureIndoorAir: 20.0,
        HeatDistribution.RequestedPartLoadRatio: 1.0,
        HeatDistribution.WaterMassFlowInput: bad_flow,
    }
    rig.hds.i_restore_state()
    with pytest.raises(NegativeMassFlowError):
        AllInputsRig.step(rig.hds, rig.stsv, rig.fakes, values, timestep=0)


@pytest.mark.base
@pytest.mark.parametrize(
    ("supply_in_celsius", "flow_in_kg_per_second"), [(38.0, 0.27), (40.0, 0.27), (50.0, 0.0)], ids=["below", "at", "no-flow"]
)
def test_a_circuit_without_its_own_pump_passes_its_flow_on_unmixed(
    supply_in_celsius: float, flow_in_kg_per_second: float
) -> None:
    """Catches a refusal of an inlet at or below the cap or of a hot inlet without flow, or a flow that is not passed on.

    Such a circuit does not mix: its emitters see the inlet, and it publishes the flow its generator pumps unchanged. The
    heat that flow brings is what the emitters give and the pipe water stores.
    """
    rig = NonPumpingRig()
    outputs = rig.step(supply_in_celsius=supply_in_celsius, flow_in_kg_per_second=flow_in_kg_per_second, timestep=0)
    assert outputs[HeatDistribution.WaterMassFlowHDS] == flow_in_kg_per_second
    assert outputs[HeatDistribution.EffectiveSupplyTemperatureInCelsius] == outputs[HeatDistribution.WaterTemperatureInlet]
    return_in_celsius = outputs[HeatDistribution.WaterTemperatureOutput]
    heat_brought_in_watt = flow_in_kg_per_second * Water.SPECIFIC_HEAT_J_PER_KG_K * (supply_in_celsius - return_in_celsius)
    heat_stored_in_watt = outputs[HeatDistribution.ThermalEnergyIncreaseInPipeWater] * 3600.0 / 900.0
    assert heat_brought_in_watt == pytest.approx(outputs[HeatDistribution.ThermalPowerDelivered] + heat_stored_in_watt, rel=1e-9)
    if flow_in_kg_per_second > 0.0:
        assert outputs[HeatDistribution.ThermalPowerDelivered] > HdsRig.EMITTER_DESIGN_LOAD_IN_WATT
        assert heat_stored_in_watt > 0.0


@pytest.mark.base
def test_the_two_kpi_families_read_the_emitter_side_and_the_inlet_side() -> None:
    """Catches an emitter KPI that reads the hot inlet, or an inlet KPI that hides the hot buffer.

    Two steps: 35 °C in and out at 30 °C, then 50 °C in, capped at 40 °C, back at 28 °C. The emitter family (the old
    names) reads 35/40 °C flow and 5/12 K spread; the inlet family reads 35/50 °C and 5/22 K.
    """
    rig = HdsRig()
    hds = rig.hds
    demand = cp.ComponentOutput("Building", "TheoreticalHeatingDemand", lt.LoadTypes.HEATING, lt.Units.WATT, component_id=ComponentID("Building"))
    outputs = [*hds.outputs, demand]
    values = np.zeros((2, len(outputs)))
    by_field: Dict[str, int] = {output.field_name: index for index, output in enumerate(outputs)}
    values[:, by_field[HeatDistribution.WaterTemperatureInlet]] = [35.0, 50.0]
    values[:, by_field[HeatDistribution.EffectiveSupplyTemperatureInCelsius]] = [35.0, 40.0]
    values[:, by_field[HeatDistribution.WaterTemperatureOutput]] = [30.0, 28.0]
    values[:, by_field[HeatDistribution.ThermalPowerDelivered]] = [100.0, 200.0]
    results = pd.DataFrame(values)
    entries = {
        entry.name: (entry.value, entry.unit)
        for entry in hds.get_component_kpi_entries(all_outputs=outputs, postprocessing_results=results)
    }
    expected = {
        HeatDistribution.MEAN_FLOW_TEMPERATURE_KPI: (37.5, "°C"),
        HeatDistribution.MAXIMAL_FLOW_TEMPERATURE_KPI: (40.0, "°C"),
        HeatDistribution.MINIMAL_FLOW_TEMPERATURE_KPI: (35.0, "°C"),
        HeatDistribution.MEAN_RETURN_TEMPERATURE_KPI: (29.0, "°C"),
        HeatDistribution.MAXIMAL_RETURN_TEMPERATURE_KPI: (30.0, "°C"),
        HeatDistribution.MINIMAL_RETURN_TEMPERATURE_KPI: (28.0, "°C"),
        HeatDistribution.MEAN_FLOW_RETURN_DIFFERENCE_KPI: (8.5, "°C"),
        HeatDistribution.MAXIMAL_FLOW_RETURN_DIFFERENCE_KPI: (12.0, "°C"),
        HeatDistribution.MINIMAL_FLOW_RETURN_DIFFERENCE_KPI: (5.0, "°C"),
        HeatDistribution.MEAN_INLET_TEMPERATURE_KPI: (42.5, "°C"),
        HeatDistribution.MAXIMAL_INLET_TEMPERATURE_KPI: (50.0, "°C"),
        HeatDistribution.MINIMAL_INLET_TEMPERATURE_KPI: (35.0, "°C"),
        HeatDistribution.MEAN_INLET_RETURN_DIFFERENCE_KPI: (13.5, "K"),
        HeatDistribution.MAXIMAL_INLET_RETURN_DIFFERENCE_KPI: (22.0, "K"),
        HeatDistribution.MINIMAL_INLET_RETURN_DIFFERENCE_KPI: (5.0, "K"),
    }
    assert {name: entries[name] for name in expected} == expected
    # the old names stay with the emitter family, the one the system reported before it mixed
    assert HeatDistribution.MAXIMAL_FLOW_TEMPERATURE_KPI == "Max flow temperature of heat distribution system"


class TwinRun(NamedTuple):
    """One run of the floor-heated heat-pump twin: its columns, outputs, KPI leaves, result path and emitters' cap."""

    results: pd.DataFrame
    outputs: List[cp.ComponentOutput]
    leaves: Dict[str, Any]
    results_path: Path
    maximal_emitter_supply_in_celsius: float

    def column(self, component_name: str, field_name: str) -> pd.Series:
        """Return one output's column of the run, by its component and field name."""
        matches = [output for output in self.outputs if output.component_name == component_name and output.field_name == field_name]
        assert len(matches) == 1, (component_name, field_name, len(matches))
        return self.results.iloc[:, matches[0].global_index]


class FloorHeatingGoldens:
    """The committed full-year goldens of the floor-heated heat-pump twin and its mixing KPIs."""

    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]
    TWIN: ClassVar[str] = "household_heatpump_building_sizer"
    PARAMETER_SETS: ClassVar[Tuple[str, ...]] = ("full_year_60s", "full_year_900s")

    @classmethod
    def kpi(cls, parameter_set: str, kpi_name: str, member: str, unit: str) -> float:
        """The one KPI of ``member`` named ``kpi_name`` in the twin's golden of ``parameter_set``.

        Raises:
            AssertionError: When the golden holds not exactly one such KPI, or its unit is not ``unit``.
        """
        path = cls.ROOT / "golden_references" / f"{cls.TWIN}__{parameter_set}.json"
        matches = [
            leaf
            for leaf in load_golden(path).values()
            if leaf["name"] == kpi_name
            and leaf["building"] == "BUI1"
            and leaf["source"] is not None
            and leaf["source"]["member"] == member
        ]
        assert len(matches) == 1, (str(path), kpi_name, len(matches))
        assert matches[0]["unit"] == unit, (str(path), kpi_name, matches[0]["unit"])
        return float(matches[0]["value"])


class FloorHeatingRuns:
    """Runs the recorded floor-heated heat-pump twin and gives its per-step columns and KPIs to the live spring-week test."""

    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]
    TWIN: ClassVar[Path] = ROOT / "energy_systems" / "household_heatpump_building_sizer.composed.energy_system.yaml"
    HDS_COMPONENT: ClassVar[str] = "HeatDistributionSystem"
    EMS_COMPONENT: ClassVar[str] = "control-EMS"
    BUFFER_COMPONENT: ClassVar[str] = "heating-Buffer"
    #: A sunny heating-season week at 60 s where the energy manager raises the buffer well above 40 °C while
    #: HeatingSeason is active (outside the heating season, e.g. July, the raise is gated off).
    SPRING_WEEK: ClassVar[Tuple[str, str]] = ("2021-04-12T00:00:00", "2021-04-19T00:00:00")

    @classmethod
    def run(
        cls,
        work: Path,
        seconds_per_timestep: int,
        window: Tuple[str, str],
        options: Sequence[str],
        *,
        predefined_profile: bool = True,
    ) -> TwinRun:
        """Run the twin over one window and return its results, outputs, KPI leaves, result directory and cap.

        Args:
            work: A directory of the test, in which the parameters and results are written.
            seconds_per_timestep: The step length, in s.
            window: The window's start and end as ISO timestamps.
            options: The post-processing options of the run.
            predefined_profile: Whether the occupancy reads the shipped profile instead of the local LPG.

        Returns:
            The run.
        """
        work.mkdir(parents=True, exist_ok=True)
        text = cls.TWIN.read_text(encoding="utf-8")
        energy_system = work / "twin.composed.energy_system.yaml"
        energy_system.write_text(text.replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE") if predefined_profile else text, encoding="utf-8")
        start, end = window
        parameters = work / "run.simulation.yaml"
        parameters.write_text(
            yaml.safe_dump(
                {
                    "start_date": start,
                    "end_date": end,
                    "seconds_per_timestep": seconds_per_timestep,
                    "country": "DE",
                    "logging_level": 3,
                    "post_processing_options": list(options),
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        results = work / "results"
        built = run_energy_system(energy_system, parameters, result_directory=str(results))
        kpis = json.loads((results / ALL_KPIS_FILE_NAME).read_text(encoding="utf-8"))
        leaves = {
            leaf["name"]: leaf["value"]
            for building in kpis.values()
            for group in building.values()
            for leaf in (group.values() if isinstance(group, dict) else [])
            if isinstance(leaf, dict) and "name" in leaf
        }
        (hds,) = [component for _, component in built.wired.components if isinstance(component, HeatDistribution)]
        return TwinRun(
            results=built.simulator.results_data_frame,
            outputs=built.simulator.all_outputs,
            leaves=leaves,
            results_path=results,
            maximal_emitter_supply_in_celsius=hds.maximal_emitter_supply_temperature_in_celsius,
        )


@pytest.mark.extendedbase
@pytest.mark.xdist_group("tests/test_heat_distribution_mixing.py::spring-week")
def test_a_spring_week_with_the_raise_on_mixes_and_closes_the_component_balance(tmp_path: Path) -> None:
    """Catches a floor that sees the PV-raised buffer, or a reduced flow that no longer balances the circuit.

    In a sunny April heating-season week at 60 s the energy manager raises the space-heating storage in thousands of
    steps and the buffer goes above 40 °C; the emitters must never follow it, their return never exceeds their supply,
    and the declared component balance must close in every step of the week.
    """
    run = FloorHeatingRuns.run(
        tmp_path, 60, FloorHeatingRuns.SPRING_WEEK, ("EXPORT_ENERGY_BALANCE", "COMPUTE_KPIS", "WRITE_KPIS_TO_JSON")
    )
    hds = FloorHeatingRuns.HDS_COMPONENT
    inlet = run.column(hds, HeatDistribution.WaterTemperatureInlet)
    effective = run.column(hds, HeatDistribution.EffectiveSupplyTemperatureInCelsius)
    raise_modifier = run.column(
        FloorHeatingRuns.EMS_COMPONENT, L2GenericEnergyManagementSystem.SpaceHeatingWaterStorageTemperatureModifier
    )
    drawn = run.column(hds, HeatDistribution.WaterMassFlowHDS)
    returned = run.column(hds, HeatDistribution.WaterTemperatureOutput)
    buffer_flow = run.column(FloorHeatingRuns.BUFFER_COMPONENT, SimpleHotWaterStorage.WaterMassFlowRateToHeatDistributionSystem)
    buffer_draw = run.column(FloorHeatingRuns.BUFFER_COMPONENT, SimpleHotWaterStorage.ThermalPowerConsumptionHeatDistribution)
    assert (raise_modifier > 0).any()
    assert inlet.max() > run.maximal_emitter_supply_in_celsius
    assert effective.max() <= run.maximal_emitter_supply_in_celsius + 1e-9
    assert run.leaves[HeatDistribution.MAXIMAL_FLOW_TEMPERATURE_KPI] == pytest.approx(effective.max(), abs=1e-9)
    assert run.leaves[HeatDistribution.MAXIMAL_INLET_TEMPERATURE_KPI] == pytest.approx(inlet.max(), abs=1e-9)
    assert (returned <= effective + 1e-9).all()
    # the buffer's start-of-step node, and therefore the part-load lowering rule, books the reduced drawn flow
    assert np.allclose(buffer_flow.to_numpy(), drawn.to_numpy(), rtol=0, atol=1e-12)
    # the buffer books m_drawn c (T_in - T_ret) on the values of its own pass, which may lie one pass before the
    # circuit's: a return that moved less than the convergence threshold, so each step's heat agrees within
    # m_drawn c times that threshold (measured: at most 4e-6 W, 2e-6 relative, in this week)
    booked_by_the_circuit_in_watt = drawn.to_numpy() * Water.SPECIFIC_HEAT_J_PER_KG_K * (inlet.to_numpy() - returned.to_numpy())
    convergence_bound_in_watt = drawn.to_numpy() * Water.SPECIFIC_HEAT_J_PER_KG_K * cp.SingleTimeStepValues.CONVERGENCE_THRESHOLD
    assert (np.abs(buffer_draw.to_numpy() - booked_by_the_circuit_in_watt) <= convergence_bound_in_watt + 1e-9).all()
    entry = balance_entry(run.results_path, FloorHeatingRuns.HDS_COMPONENT)
    assert entry["verdict"] == "closes" and entry["worst_step"] is None
    assert abs(entry["residual_kwh"]) <= 1e-6


@pytest.mark.base
@pytest.mark.parametrize("parameter_set", FloorHeatingGoldens.PARAMETER_SETS)
def test_the_floor_heating_keeps_its_design_supply_and_the_hot_buffer_visible_over_the_year(parameter_set: str) -> None:
    """Catches a blessed year whose effective supply exceeds the emitters' floor cap, or whose mixing did not run.

    The committed full-year goldens of the floor-heated heat-pump twin at 60 s and 900 s carry the maximal flow
    temperature (the effective supply) and maximal inlet temperature. The effective supply must stay at or below the
    floor's 35 °C design supply plus the 5 K margin, while a hotter inlet keeps the buffer visible and proves the
    mixing is exercised in the year.
    """
    maximal_flow_in_celsius = FloorHeatingGoldens.kpi(
        parameter_set,
        HeatDistribution.MAXIMAL_FLOW_TEMPERATURE_KPI,
        "HeatDistributionSystem",
        "°C",
    )
    maximal_inlet_in_celsius = FloorHeatingGoldens.kpi(
        parameter_set,
        HeatDistribution.MAXIMAL_INLET_TEMPERATURE_KPI,
        "HeatDistributionSystem",
        "°C",
    )
    cap_in_celsius = 35.0 + HeatDistribution.SUPPLY_MARGIN_ABOVE_DESIGN_IN_KELVIN
    assert maximal_inlet_in_celsius > cap_in_celsius
    assert maximal_flow_in_celsius > 0.0
    assert maximal_flow_in_celsius <= cap_in_celsius + 1e-9
    assert maximal_flow_in_celsius < maximal_inlet_in_celsius


@pytest.mark.base
def test_the_floor_heating_keeps_its_comfort_within_the_registered_exception_over_the_year() -> None:
    """Catches a 900 s golden whose underheating hours exceed the 60 s golden beyond the registered 12 % bound.

    The 60 s golden has 14.15 h of heating-season underheating and the 900 s golden 15.75 h (+11.31 %); the wider
    tolerance is the registered relaxation for bead hisim-component-physics-4g9.141. Fork pull requests run no
    goldens and only re-check the committed ones here.
    """
    underheating_at_60_s = FloorHeatingGoldens.kpi(
        "full_year_60s",
        Building.HEATING_SEASON_UNDERHEATING_HOURS_KPI,
        "Building",
        "h",
    )
    underheating_at_900_s = FloorHeatingGoldens.kpi(
        "full_year_900s",
        Building.HEATING_SEASON_UNDERHEATING_HOURS_KPI,
        "Building",
        "h",
    )
    relaxation = RELAXED_TOLERANCES["underheating_hours_60s_vs_900s"]
    assert underheating_at_60_s > 0.0
    assert underheating_at_900_s <= underheating_at_60_s * (1.0 + relaxation.tolerance)
