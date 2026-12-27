"""Tests of the room thermostat: the band it publishes, the fact it provides and where it stands in a pass.

The room thermostat (``hisim/components/room_thermostat.py``) is the one owner of a building's room band. These tests pin
what it publishes from the two L2 shifts, the sizing fact it contributes, that the L2 order puts it between the
signals it reads and the heating curve that reads it, and that the building's read of its band leaves the physics
order as it would be without that read.
"""

from pathlib import Path
from typing import ClassVar, Dict, FrozenSet, List, Tuple

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.controller_l2_energy_management_system import EMSConfig, L2GenericEnergyManagementSystem
from hisim.components.heating_curve import HeatingCurveController, HeatingCurveControllerConfig
from hisim.components.night_setback_controller import NightSetbackConfig, NightSetbackController
from hisim.components.room_thermostat import RoomThermostat, RoomThermostatConfig
from hisim.config import ComponentID, SizingContext
from hisim.energy_system.executor import EnergySystemExecutor
from hisim.energy_system.loader import load_energy_system
from hisim.evaluation_order import evaluation_order_of, evaluation_positions
from hisim.loadtypes import HeatDistributionSystemType
from hisim.simulationparameters import SimulationParameters


class ThermostatRig:
    """One thermostat whose two modifier inputs read stand-in outputs, and the step values they share."""

    PARAMETERS: ClassVar[SimulationParameters] = SimulationParameters.one_day_only(2021, 900)

    @classmethod
    def build(cls, config: RoomThermostatConfig) -> Tuple[RoomThermostat, cp.ComponentOutput, cp.ComponentOutput, cp.SingleTimeStepValues]:
        """Return a thermostat wired to a stand-in raise and setback, and step values holding all of their outputs.

        Args:
            config: The thermostat's configuration.

        Returns:
            The thermostat, the raise output, the setback output and the step values.
        """
        thermostat = RoomThermostat(my_simulation_parameters=cls.PARAMETERS, config=config)
        raise_output = cp.ComponentOutput(
            "EMS", "Raise", lt.LoadTypes.TEMPERATURE, lt.Units.KELVIN, component_id=ComponentID(name="EMS")
        )
        setback_output = cp.ComponentOutput(
            "NightSetback", "Setback", lt.LoadTypes.TEMPERATURE, lt.Units.KELVIN, component_id=ComponentID(name="NightSetback")
        )
        thermostat.energy_manager_modifier_channel.source_output = raise_output
        thermostat.night_setback_modifier_channel.source_output = setback_output
        outputs = [raise_output, setback_output, *thermostat.outputs]
        for index, output in enumerate(outputs):
            output.global_index = index
        return thermostat, raise_output, setback_output, cp.SingleTimeStepValues(len(outputs))

    @staticmethod
    def published(thermostat: RoomThermostat, stsv: cp.SingleTimeStepValues) -> Dict[str, float]:
        """Return the thermostat's four outputs of the last pass, by field name, in °C."""
        return {output.field_name: stsv.values[output.global_index] for output in thermostat.outputs}


@pytest.mark.base
@pytest.mark.parametrize(
    ("raise_in_kelvin", "setback_in_kelvin", "expected_in_celsius"),
    [(0.0, 0.0, 20.0), (2.0, 0.0, 22.0), (0.0, -4.0, 16.0), (2.0, -4.0, 18.0)],
)
def test_the_effective_heating_set_point_adds_both_shifts(
    raise_in_kelvin: float, setback_in_kelvin: float, expected_in_celsius: float
) -> None:
    """Catches a shift that is dropped or applied twice: 20 °C with +2 K and -4 K is 18 °C."""
    assert (
        RoomThermostat.effective_heating_set_temperature_in_celsius(
            set_heating_temperature_in_celsius=20.0,
            energy_manager_modifier_in_kelvin=raise_in_kelvin,
            night_setback_modifier_in_kelvin=setback_in_kelvin,
        )
        == expected_in_celsius
    )


@pytest.mark.base
def test_a_stepped_thermostat_publishes_the_configured_and_the_effective_band() -> None:
    """Catches outputs that do not follow the inputs: with +2 K and -4 K it publishes 20, 25, 18 and 25 °C.

    The cooling set point has no L2 signal, so its effective value is the configured one. Without a shift the
    effective band is the configured band.
    """
    thermostat, raise_output, setback_output, stsv = ThermostatRig.build(
        RoomThermostatConfig.preset_reference_band("RoomThermostat")
    )
    stsv.set_output_value(raise_output, 2.0)
    stsv.set_output_value(setback_output, -4.0)
    thermostat.i_simulate(0, stsv, False)
    assert ThermostatRig.published(thermostat, stsv) == {
        RoomThermostat.SetHeatingTemperatureInCelsius: 20.0,
        RoomThermostat.SetCoolingTemperatureInCelsius: 25.0,
        RoomThermostat.EffectiveSetHeatingTemperatureInCelsius: 18.0,
        RoomThermostat.EffectiveSetCoolingTemperatureInCelsius: 25.0,
    }
    stsv.set_output_value(raise_output, 0.0)
    stsv.set_output_value(setback_output, 0.0)
    thermostat.i_simulate(1, stsv, False)
    assert stsv.values[thermostat.effective_set_heating_temperature_channel.global_index] == 20.0


@pytest.mark.base
def test_a_heating_set_point_above_the_cooling_set_point_is_accepted() -> None:
    """Catches a refusal of an overlapping band: the heating season, not the order of the set points, separates them.

    Owner decision of 2026-12-05: heating applies only inside the heating season and cooling only outside it.
    """
    thermostat, _, _, stsv = ThermostatRig.build(
        RoomThermostatConfig(
            component_id=ComponentID(name="RoomThermostat"),
            set_heating_temperature_in_celsius=26.0,
            set_cooling_temperature_in_celsius=20.0,
        )
    )
    thermostat.i_simulate(0, stsv, False)
    assert stsv.values[thermostat.set_heating_temperature_channel.global_index] == 26.0
    assert stsv.values[thermostat.set_cooling_temperature_channel.global_index] == 20.0


@pytest.mark.base
def test_the_thermostat_provides_the_configured_heating_set_point_as_the_sizing_fact() -> None:
    """Catches a fact that is the effective or the cooling set point instead of the configured heating one."""
    config = RoomThermostatConfig(
        component_id=ComponentID(name="RoomThermostat"), set_heating_temperature_in_celsius=21.5
    )
    assert RoomThermostatConfig.sizing_facts(config, SizingContext()) == {"set_heating_temperature_in_celsius": 21.5}


class SignalHouse:
    """The four L2 controllers of a house whose room band two signals shift, added in the reverse of the order they read."""

    PARAMETERS: ClassVar[SimulationParameters] = SimulationParameters.one_day_only(2021, 900)

    @classmethod
    def components(cls) -> List[cp.Component]:
        """Return the heating curve, the thermostat, the night setback and the energy manager, wired, in that order.

        Returns:
            The four controllers in the order they are added, the reverse of the order they read one another.
        """
        curve = HeatingCurveController(
            my_simulation_parameters=cls.PARAMETERS,
            config=HeatingCurveControllerConfig(
                component_id=ComponentID(name="HeatingCurveController"),
                set_heating_threshold_outside_temperature_in_celsius=18.0,
                heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
                emitter_design_supply_temperature_in_celsius=35.0,
                emitter_design_return_temperature_in_celsius=28.0,
                heating_reference_temperature_in_celsius=-7.0,
                set_heating_temperature_for_building_in_celsius=20.0,
                building_heating_load_in_watt=6000.0,
                emitter_design_load_in_watt=6600.0,
            ),
        )
        thermostat = RoomThermostat(
            my_simulation_parameters=cls.PARAMETERS, config=RoomThermostatConfig.preset_reference_band("RoomThermostat")
        )
        night_setback = NightSetbackController(
            my_simulation_parameters=cls.PARAMETERS, config=NightSetbackConfig.preset_standard("NightSetbackController")
        )
        energy_manager = L2GenericEnergyManagementSystem(
            my_simulation_parameters=cls.PARAMETERS, config=EMSConfig.preset_optimize_own_consumption("EMS")
        )
        thermostat.connect_only_predefined_connections(energy_manager, night_setback)
        curve.connect_input(curve.EffectiveSetHeatingTemperatureInCelsius, thermostat.component_name, thermostat.EffectiveSetHeatingTemperatureInCelsius)
        return [curve, thermostat, night_setback, energy_manager]


@pytest.mark.base
def test_the_l2_order_puts_the_thermostat_after_both_signals_and_the_curve_after_the_thermostat() -> None:
    """Catches a thermostat that applies the shifts of the pass before, or a curve that reads the band of the pass before.

    The four are added in the reverse of the order they read one another; the L2 order still evaluates the energy
    manager and the night setback first, then the thermostat, then the heating curve.
    """
    components = SignalHouse.components()
    for component in components:
        for component_input in component.inputs:
            if component_input.src_object_name is not None:
                component_input.source_output = next(
                    output
                    for source in components
                    for output in source.outputs
                    if output.component_name == component_input.src_object_name
                    and output.field_name == component_input.src_field_name
                )
    order = [components[position].component_name for position in evaluation_order_of(components).positions]
    assert order.index("RoomThermostat") > order.index("EMS")
    assert order.index("RoomThermostat") > order.index("NightSetbackController")
    assert order.index("HeatingCurveController") > order.index("RoomThermostat")


class GasBoilerHousehold:
    """The reference gas-boiler household, built from its energy-system file, and the evaluation order of its pass."""

    FILE: ClassVar[Path] = Path(__file__).resolve().parent.parent / "energy_systems" / "gas_boiler_household.energy_system.yaml"

    @classmethod
    def components(cls, result_directory: Path) -> List[cp.Component]:
        """Return the household's components, their inputs resolved to their sources, in the order the simulator holds them.

        Args:
            result_directory: Where the simulator puts its results.

        Returns:
            The components.
        """
        parameters = SimulationParameters.one_day_only(2021, 900)
        parameters.result_directory = str(result_directory)
        simulator = EnergySystemExecutor(load_energy_system(cls.FILE), parameters).build().simulator
        simulator.connect_all_components()
        return [wrapped.my_component for wrapped in simulator.wrapped_components]

    @staticmethod
    def physics_order(components: List[cp.Component], sources: List[FrozenSet[int]]) -> List[str]:
        """Return the names of the physics components in the order a pass evaluates them, from given sources.

        Args:
            components: The components, in the order added.
            sources: For each component, the positions of the components its inputs read.

        Returns:
            The physics components' names in evaluation order.
        """
        kinds = [cp.ComponentKinds.of(type(component)) for component in components]
        order = evaluation_positions(kinds, sources)
        return [components[position].component_name for position in order.positions if kinds[position] is cp.PhysicsComponent]


@pytest.mark.base
def test_the_buildings_read_of_the_band_leaves_the_physics_order_as_without_it(tmp_path: Path) -> None:
    """Catches the building becoming a device of a controller through the band, which would move it before its heater.

    The thermostat is an L2 controller, so its band reaching the building adds no constraint between physics
    components: the physics order with the building's four set-point wires is the order without them, the heat
    distribution before the building, as before the thermostat existed.
    """
    components = GasBoilerHousehold.components(tmp_path)
    position_of_output = {output: position for position, component in enumerate(components) for output in component.outputs}
    thermostat_position = next(position for position, component in enumerate(components) if isinstance(component, RoomThermostat))
    sources = [
        frozenset(
            position_of_output[component_input.source_output]
            for component_input in component.inputs
            if component_input.source_output is not None and component_input.source_output in position_of_output
        )
        for component in components
    ]
    assert any(thermostat_position in source for source in sources)
    without_the_band = [source - {thermostat_position} for source in sources]
    with_the_band_order = GasBoilerHousehold.physics_order(components, sources)
    assert with_the_band_order == GasBoilerHousehold.physics_order(components, without_the_band)
    assert with_the_band_order.index("hds") < with_the_band_order.index("building")
