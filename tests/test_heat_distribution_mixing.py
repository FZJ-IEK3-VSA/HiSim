"""The heat distribution system caps the emitters' supply internally and draws only the flow that carries its heat.

A buffer charged on PV surplus can be far hotter than a floor heating is designed for. The circuit mixes that water
with its own return instead of letting it into the floor: the emitters see ``min(T_in, T_design + 5 K)``, the flow
published on the fluid loop is reduced so both ends book the same heat, and the hot inlet stays visible in its own
output and KPI. The hot end may keep its temperature; the floor does not see it.
"""

import json
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Sequence, Tuple

import numpy as np
import pandas as pd
import pytest
import yaml

from hisim import component as cp
from hisim.components.building import Building
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.components.heat_distribution_system import HeatDistribution, HeatDistributionSystemType, PositionHotWaterStorageInSystemSetup
from hisim.components.heating_curve import EmitterDesign
from hisim.components.simple_water_storage import SimpleHotWaterStorage
from hisim.energy_system.executor import run_energy_system
from hisim.hydronics import Water
from tests.test_energy_balance_generators import balance_entry
from tests.test_heat_distribution_pump import HdsRig

#: The emitters' design supply plus the sourced mixing margin, in °C: 35 °C + 5 K for a floor heating.
MAXIMAL_EMITTER_SUPPLY_IN_CELSIUS: float = (
    EmitterDesign.for_type(HeatDistributionSystemType.FLOORHEATING).maximal_supply_temperature_in_celsius
    + HeatDistribution.SUPPLY_MARGIN_ABOVE_DESIGN_IN_KELVIN
)


@pytest.mark.base
def test_a_hot_inlet_is_capped_and_the_drawn_flow_carries_exactly_the_same_heat() -> None:
    """Catches a supply above the emitters' limit or a drawn flow that books more or less heat than they deliver.

    With 50 °C in, 28 °C back and a 40 °C limit the emitters see 40 °C and the circuit draws 12/22 of their flow;
    ``m_drawn c (50 - 28)`` then equals ``m_emitter c (40 - 28)``.
    """
    inlet_temperature_in_celsius = 50.0
    return_temperature_in_celsius = 28.0
    emitter_mass_flow_in_kg_per_second = 0.27
    effective = HeatDistribution.emitter_supply_temperature_in_celsius(
        inlet_temperature_in_celsius=inlet_temperature_in_celsius,
        maximal_emitter_supply_temperature_in_celsius=MAXIMAL_EMITTER_SUPPLY_IN_CELSIUS,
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
def test_an_inlet_below_or_at_the_limit_draws_the_whole_emitter_flow(inlet_temperature_in_celsius: float) -> None:
    """Catches mixing arithmetic applied below the limit, which would change every unchanged result."""
    effective = HeatDistribution.emitter_supply_temperature_in_celsius(
        inlet_temperature_in_celsius=inlet_temperature_in_celsius,
        maximal_emitter_supply_temperature_in_celsius=MAXIMAL_EMITTER_SUPPLY_IN_CELSIUS,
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
@pytest.mark.parametrize(("inlet_temperature_in_celsius", "return_temperature_in_celsius"), [(28.0, 28.0), (25.0, 30.0), (50.0, 50.0)])
def test_an_inlet_at_or_below_the_return_does_not_divide(inlet_temperature_in_celsius: float, return_temperature_in_celsius: float) -> None:
    """Catches a division by zero or a negative drawn flow when the inlet is no hotter than the return."""
    effective = HeatDistribution.emitter_supply_temperature_in_celsius(
        inlet_temperature_in_celsius=inlet_temperature_in_celsius,
        maximal_emitter_supply_temperature_in_celsius=MAXIMAL_EMITTER_SUPPLY_IN_CELSIUS,
    )
    assert HeatDistribution.mass_flow_drawn_in_kg_per_second(
        inlet_temperature_in_celsius=inlet_temperature_in_celsius,
        effective_supply_temperature_in_celsius=effective,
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
    rig = HdsRig(PositionHotWaterStorageInSystemSetup.PARALLEL)
    step = rig.step(valve_state=1, supply_in_celsius=50.0, demand_in_watt=3000.0, room_in_celsius=20.0)
    outputs = step.outputs
    return_temperature_in_celsius = outputs[HeatDistribution.WaterTemperatureOutput]
    drawn_in_kg_per_second = outputs[HeatDistribution.WaterMassFlowHDS]
    delivered_in_watt = outputs[HeatDistribution.ThermalPowerDelivered]

    assert outputs[HeatDistribution.WaterTemperatureInlet] == 50.0
    assert outputs[HeatDistribution.EffectiveSupplyTemperatureInCelsius] == MAXIMAL_EMITTER_SUPPLY_IN_CELSIUS
    assert delivered_in_watt == pytest.approx(3000.0)
    assert drawn_in_kg_per_second < HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
    assert drawn_in_kg_per_second == pytest.approx(
        HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
        * (MAXIMAL_EMITTER_SUPPLY_IN_CELSIUS - return_temperature_in_celsius)
        / (50.0 - return_temperature_in_celsius)
    )
    heat_from_hot_end_in_watt = drawn_in_kg_per_second * Water.SPECIFIC_HEAT_J_PER_KG_K * (50.0 - return_temperature_in_celsius)
    heat_to_emitters_in_watt = (
        HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
        * Water.SPECIFIC_HEAT_J_PER_KG_K
        * (MAXIMAL_EMITTER_SUPPLY_IN_CELSIUS - return_temperature_in_celsius)
    )
    assert heat_from_hot_end_in_watt == pytest.approx(delivered_in_watt, abs=1e-9)
    assert heat_from_hot_end_in_watt == pytest.approx(heat_to_emitters_in_watt, abs=1e-9)


@pytest.mark.base
def test_a_step_below_the_limit_is_bit_identical_to_the_unmixed_law() -> None:
    """Catches a cap, a mixing division or a changed exchange applied when the inlet needs no mixing."""
    rig = HdsRig(PositionHotWaterStorageInSystemSetup.PARALLEL)
    step = rig.step(valve_state=1, supply_in_celsius=35.0, demand_in_watt=3000.0, room_in_celsius=20.0)
    expected = HeatDistribution.exchange_with_the_building(
        emitter_law=rig.hds.emitter_law,
        supply_temperature_in_celsius=35.0,
        room_temperature_in_celsius=20.0,
        mass_flow_in_kg_per_second=HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND,
        ideal_demand_in_watt=3000.0,
    )
    outputs = step.outputs
    assert outputs[HeatDistribution.EffectiveSupplyTemperatureInCelsius] == 35.0
    assert outputs[HeatDistribution.WaterTemperatureInlet] == 35.0
    assert outputs[HeatDistribution.WaterTemperatureOutput] == expected.return_temperature_in_celsius
    assert outputs[HeatDistribution.ThermalPowerDelivered] == expected.thermal_power_delivered_in_watt
    assert outputs[HeatDistribution.WaterMassFlowHDS] == HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
    assert outputs[HeatDistribution.ActualPartLoadRatio] == 1.0


@pytest.mark.base
def test_a_chain_without_a_buffer_publishes_the_drawn_flow_to_its_generator() -> None:
    """Catches a boiler or district-heating substation that still reads the emitter circuit's design flow.

    The generator of a chain without a buffer reads ``WaterMassFlowHDS``; with a hot inlet that channel must carry
    the reduced drawn flow, not the emitter circuit's flow. Outputs of that position lag one step, so two identical
    steps run before they are read.
    """
    rig = HdsRig(PositionHotWaterStorageInSystemSetup.NO_STORAGE_MASS_FLOW_FIX)
    for _ in range(2):
        step = rig.step(valve_state=1, supply_in_celsius=50.0, demand_in_watt=3000.0, room_in_celsius=20.0)
    outputs = step.outputs
    return_temperature_in_celsius = outputs[HeatDistribution.WaterTemperatureOutput]
    expected_in_kg_per_second = (
        HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
        * (MAXIMAL_EMITTER_SUPPLY_IN_CELSIUS - return_temperature_in_celsius)
        / (50.0 - return_temperature_in_celsius)
    )
    assert outputs[HeatDistribution.WaterMassFlowHDS] == pytest.approx(expected_in_kg_per_second)
    assert outputs[HeatDistribution.WaterMassFlowHDS] < HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
    assert outputs[HeatDistribution.EffectiveSupplyTemperatureInCelsius] == MAXIMAL_EMITTER_SUPPLY_IN_CELSIUS


@pytest.mark.base
def test_the_maximal_flow_kpi_reads_the_effective_supply_and_the_inlet_kpi_the_hot_buffer() -> None:
    """Catches a maximal-supply KPI still reading the inlet, or a new KPI that hides the hot buffer."""
    rig = HdsRig(PositionHotWaterStorageInSystemSetup.PARALLEL)
    hds = rig.hds
    outputs = hds.outputs
    values = np.zeros((2, len(outputs)))
    by_field: Dict[str, int] = {output.field_name: index for index, output in enumerate(outputs)}
    values[:, by_field[HeatDistribution.WaterTemperatureInlet]] = [35.0, 50.0]
    values[:, by_field[HeatDistribution.EffectiveSupplyTemperatureInCelsius]] = [35.0, 40.0]
    values[:, by_field[HeatDistribution.WaterTemperatureOutput]] = [30.0, 28.0]
    values[:, by_field[HeatDistribution.ThermalPowerDelivered]] = [100.0, 200.0]
    results = pd.DataFrame(values)
    entries = {
        entry.name: entry.value
        for entry in hds.get_component_kpi_entries(all_outputs=list(outputs), postprocessing_results=results)
    }
    assert entries["Max flow temperature of heat distribution system"] == 40.0
    assert entries[HeatDistribution.MAXIMAL_INLET_TEMPERATURE_KPI] == 50.0


class FloorHeatingRuns:
    """Runs the recorded floor-heated heat-pump twin and gives its per-step columns and KPIs to the tests."""

    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]
    TWIN: ClassVar[Path] = ROOT / "energy_systems" / "household_heatpump_building_sizer.energy_system.yaml"
    HDS_COMPONENT: ClassVar[str] = "HeatDistributionSystem"
    EMS_COMPONENT: ClassVar[str] = "L2EMSElectricityController"
    BUFFER_COMPONENT: ClassVar[str] = "SimpleHotWaterStorage"
    BUILDING_COMPONENT: ClassVar[str] = "Building"
    YEAR: ClassVar[Tuple[str, str]] = ("2021-01-01T00:00:00", "2022-01-01T00:00:00")
    JULY_WEEK: ClassVar[Tuple[str, str]] = ("2021-07-12T00:00:00", "2021-07-19T00:00:00")
    #: Hours with the indoor air below 20 °C over 2021 before the internal mixing existed, measured on this branch
    #: with the twin as committed (local occupancy, Aachen TRY, 2021). The comfort test allows 1 % more.
    HOURS_BELOW_20_CELSIUS_BEFORE_MIXING: ClassVar[Dict[int, float]] = {900: 1490.75, 60: 1238.72}
    COMFORT_TOLERANCE: ClassVar[float] = 1.01

    @classmethod
    def run(
        cls,
        work: Path,
        seconds_per_timestep: int,
        window: Tuple[str, str],
        options: Sequence[str],
        *,
        predefined_profile: bool = True,
    ) -> Tuple[pd.DataFrame, List[cp.ComponentOutput], Dict[str, Any], Path]:
        """Run the twin over one window and return its results, outputs, KPI leaves and result directory.

        Args:
            work: A directory of the test, in which the parameters and results are written.
            seconds_per_timestep: The step length, in s.
            window: The window's start and end as ISO timestamps.
            options: The post-processing options of the run.
            predefined_profile: Whether the occupancy reads the shipped profile instead of the local LPG.

        Returns:
            The per-step results, the outputs in the order of their columns, the KPIs by name and the results path.
        """
        work.mkdir(parents=True, exist_ok=True)
        text = cls.TWIN.read_text(encoding="utf-8")
        energy_system = work / "twin.energy_system.yaml"
        energy_system.write_text(text.replace("USE_LOCAL_LPG", "USE_PREDEFINED_PROFILE") if predefined_profile else text, encoding="utf-8")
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
        kpis = json.loads((results / "all_kpis.json").read_text(encoding="utf-8"))
        leaves = {
            leaf["name"]: leaf["value"]
            for building in kpis.values()
            for group in building.values()
            for leaf in (group.values() if isinstance(group, dict) else [])
            if isinstance(leaf, dict) and "name" in leaf
        }
        return built.simulator.results_data_frame, built.simulator.all_outputs, leaves, results

    @staticmethod
    def column(
        results: pd.DataFrame, outputs: Sequence[cp.ComponentOutput], component_name: str, field_name: str
    ) -> pd.Series:
        """Return one output's column of a run, by its component and field name."""
        matches = [output for output in outputs if output.component_name == component_name and output.field_name == field_name]
        assert len(matches) == 1, (component_name, field_name, len(matches))
        return results.iloc[:, matches[0].global_index]


@pytest.mark.extendedbase
@pytest.mark.xdist_group("tests/test_heat_distribution_mixing.py::july-week")
def test_a_july_week_with_the_raise_on_mixes_and_closes_the_component_balance(tmp_path: Path) -> None:
    """Catches a floor that sees the PV-raised buffer, or a reduced flow that no longer balances the circuit.

    In the July week at 60 s the energy manager raises the space-heating storage in thousands of steps and the
    buffer goes above 40 °C; the emitters must never follow it, and the declared component balance must close in
    every step of the week.
    """
    results, outputs, _, results_path = FloorHeatingRuns.run(
        tmp_path, 60, FloorHeatingRuns.JULY_WEEK, ("EXPORT_ENERGY_BALANCE", "COMPUTE_KPIS", "WRITE_KPIS_TO_JSON")
    )
    inlet = FloorHeatingRuns.column(results, outputs, FloorHeatingRuns.HDS_COMPONENT, HeatDistribution.WaterTemperatureInlet)
    effective = FloorHeatingRuns.column(
        results, outputs, FloorHeatingRuns.HDS_COMPONENT, HeatDistribution.EffectiveSupplyTemperatureInCelsius
    )
    raise_modifier = FloorHeatingRuns.column(
        results,
        outputs,
        FloorHeatingRuns.EMS_COMPONENT,
        L2GenericEnergyManagementSystem.SpaceHeatingWaterStorageTemperatureModifier,
    )
    drawn = FloorHeatingRuns.column(results, outputs, FloorHeatingRuns.HDS_COMPONENT, HeatDistribution.WaterMassFlowHDS)
    returned = FloorHeatingRuns.column(results, outputs, FloorHeatingRuns.HDS_COMPONENT, HeatDistribution.WaterTemperatureOutput)
    buffer_flow = FloorHeatingRuns.column(
        results, outputs, FloorHeatingRuns.BUFFER_COMPONENT, SimpleHotWaterStorage.WaterMassFlowRateToHeatDistributionSystem
    )
    buffer_draw = FloorHeatingRuns.column(
        results, outputs, FloorHeatingRuns.BUFFER_COMPONENT, SimpleHotWaterStorage.ThermalPowerConsumptionHeatDistribution
    )
    assert (raise_modifier > 0).any()
    assert inlet.max() > MAXIMAL_EMITTER_SUPPLY_IN_CELSIUS
    assert effective.max() <= MAXIMAL_EMITTER_SUPPLY_IN_CELSIUS + 1e-9
    # the buffer's start-of-step node, and therefore the part-load lowering rule, books the reduced drawn flow
    assert np.allclose(buffer_flow.to_numpy(), drawn.to_numpy(), atol=1e-12)
    assert np.allclose(
        buffer_draw.to_numpy(),
        drawn.to_numpy() * Water.SPECIFIC_HEAT_J_PER_KG_K * (inlet.to_numpy() - returned.to_numpy()),
        atol=1e-9,
    )
    entry = balance_entry(results_path, FloorHeatingRuns.HDS_COMPONENT)
    assert entry["verdict"] == "closes" and entry["worst_step"] is None
    assert abs(entry["residual_kwh"]) <= 1e-6


@pytest.mark.extendedbase
@pytest.mark.parametrize("seconds_per_timestep", [900, 60])
def test_the_floor_heating_keeps_its_design_supply_and_its_comfort_over_the_year(
    seconds_per_timestep: int, tmp_path: Path
) -> None:
    """Catches a supply above the emitters' limit in either resolution, or a comfort loss of more than 1 %.

    The twin runs over 2021 as committed, with the local occupancy profile, at 900 s and at 60 s. The maximal
    effective supply must stay at the floor's 35 °C design supply plus the 5 K margin; hours below 20 °C may not
    grow by more than 1 % against the measured pre-mixing year; the maximal-flow KPI reads the effective supply
    and the maximal-inlet KPI keeps the hot buffer visible.
    """
    results, outputs, leaves, _ = FloorHeatingRuns.run(
        tmp_path,
        seconds_per_timestep,
        FloorHeatingRuns.YEAR,
        ("COMPUTE_KPIS", "WRITE_KPIS_TO_JSON"),
        predefined_profile=False,
    )
    inlet = FloorHeatingRuns.column(results, outputs, FloorHeatingRuns.HDS_COMPONENT, HeatDistribution.WaterTemperatureInlet)
    effective = FloorHeatingRuns.column(
        results, outputs, FloorHeatingRuns.HDS_COMPONENT, HeatDistribution.EffectiveSupplyTemperatureInCelsius
    )
    room = FloorHeatingRuns.column(results, outputs, FloorHeatingRuns.BUILDING_COMPONENT, Building.TemperatureIndoorAir)
    assert inlet.max() > MAXIMAL_EMITTER_SUPPLY_IN_CELSIUS  # the mixing is exercised in this year
    assert effective.max() <= MAXIMAL_EMITTER_SUPPLY_IN_CELSIUS + 1e-9
    hours_below_20_celsius = float((room < 20.0).sum()) * seconds_per_timestep / 3600
    assert hours_below_20_celsius <= (
        FloorHeatingRuns.HOURS_BELOW_20_CELSIUS_BEFORE_MIXING[seconds_per_timestep] * FloorHeatingRuns.COMFORT_TOLERANCE
    )
    assert leaves["Max flow temperature of heat distribution system"] == pytest.approx(effective.max(), abs=1e-9)
    assert leaves[HeatDistribution.MAXIMAL_INLET_TEMPERATURE_KPI] == pytest.approx(inlet.max(), abs=1e-9)
