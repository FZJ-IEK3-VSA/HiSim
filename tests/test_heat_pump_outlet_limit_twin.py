"""A heat pump capped at its configured supply temperature on undersized emitters leaves the room below its set point.

The composed ``household_heatpump_building_sizer`` house is simulated over 2 to 4 January 2021 at 900 s, with its
radiators rated at :attr:`HeatPumpOutletLimitTwin.UNDERSIZED_SHARE_OF_THE_LOAD` times the house's load, a configured
maximal space-heating supply of 60 °C and no backup rod. With the emitters rated below the load, the heat pump stops
at its 60 °C limit while the emitters still fall short of the building's demand, so the room air falls below its set
point. The load-profile generator is replaced by the shipped predefined profile.
"""

from pathlib import Path
from typing import ClassVar, Dict, Optional, Tuple

import numpy as np
import pandas as pd
import pytest
import yaml

from hisim.calculation_scope import CalculationScope
from hisim.components.building.building import Building
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.components.room_thermostat import RoomThermostat
from hisim.energy_system.executor import SimulationParametersReader
from hisim.subcomponents.emitters import EmitterDesign
from tests.test_energy_balance_generators import ConfigOverrideExecutor


class HeatPumpOutletLimitTwin:
    """The heat-pump twin over three cold days, with undersized radiators and a 60 °C supply limit."""

    #: The repository's root.
    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: The composed heat-pump house the case changes.
    TWIN: ClassVar[str] = "household_heatpump_building_sizer"

    #: The simulated days, 2 to 4 January 2021.
    COLD_DAYS: ClassVar[Tuple[str, str]] = ("2021-01-02T00:00:00", "2021-01-05T00:00:00")

    #: The step length of the run, in s.
    SECONDS_PER_TIMESTEP: ClassVar[int] = 900

    #: The twin's building heating load, in W; :meth:`run` checks it against the building.
    HEATING_LOAD_IN_WATT: ClassVar[float] = 7727.0123

    #: The twin's room set temperature for heating, in °C; :meth:`run` checks it against the building.
    SET_HEATING_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 20.0

    #: The configured maximal space-heating supply temperature, in °C.
    MAXIMAL_SPACE_HEATING_SUPPLY_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 60.0

    #: How far below the set temperature the room air must be for a step to count as cold, in K (matches Building's
    #: heating-season underheating threshold under the PI room thermostat).
    COLD_BELOW_THE_SET_TEMPERATURE_IN_KELVIN: ClassVar[float] = 0.5

    #: The rating of the radiators too small for the house, as a share of its heating load.
    UNDERSIZED_SHARE_OF_THE_LOAD: ClassVar[float] = 0.4

    @classmethod
    def run(cls, directory: Path, *, distribution_rating_in_watt: Optional[float]) -> Dict[str, np.ndarray]:
        """Simulate the twin over :attr:`COLD_DAYS` with the emitters' rating and the heat-pump limit written.

        The heating curve is drawn for radiators sized to the house, whatever the rating under test, so the supply
        it asks for is the same whatever the emitters' rating.

        Args:
            directory: The directory to write the files and results into.
            distribution_rating_in_watt: The rating written for the heat-distribution controller, in W; None leaves
                it to the sizing law, 1.1 times the heating load.

        Returns:
            The room air temperature, emitters' shortfall, heat-pump space-heating outlet and flow, and rod power.
        """
        model = yaml.safe_load(
            (cls.ROOT / "energy_systems" / f"{cls.TWIN}.composed.energy_system.yaml").read_text(encoding="utf-8")
        )
        components = model["components"]
        matched_households = 0
        for entry in components.values():
            if str(entry.get("class", "")).endswith(("UtspLpgConnector", "LpgHousehold")):
                entry.setdefault("config", {})["data_acquisition_mode"] = "USE_PREDEFINED_PROFILE"
                matched_households += 1
        assert matched_households >= 1, "Expected at least one household component in the twin."
        distribution_config = components["HeatDistributionController"].setdefault("config", {})
        distribution_config["heating_system"] = "RADIATOR"
        distribution_config["emitter_design_supply_class"] = "CONVENTIONAL"
        if distribution_rating_in_watt is not None:
            distribution_config["emitter_design_load_in_watt"] = distribution_rating_in_watt
        components["HeatingCurveController"].setdefault("config", {})["emitter_design_load_in_watt"] = (
            EmitterDesign.EMITTER_SIZING_MARGIN * cls.HEATING_LOAD_IN_WATT
        )
        model["imports"]["heating"].setdefault("parameters", {})["heating_rod_power_in_watt"] = 0.0
        energy_system = directory / f"{cls.TWIN}.composed.energy_system.yaml"
        energy_system.write_text(yaml.safe_dump(model, sort_keys=False), encoding="utf-8")
        parameters_path = directory / "cold_days.simulation.yaml"
        start, end = cls.COLD_DAYS
        parameters_path.write_text(
            yaml.safe_dump(
                {
                    "start_date": start,
                    "end_date": end,
                    "seconds_per_timestep": cls.SECONDS_PER_TIMESTEP,
                    "country": "DE",
                    "logging_level": 3,
                    "post_processing_options": [],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        results_directory = directory / "results"
        with CalculationScope.open(label=str(energy_system), run_directory=str(results_directory)):
            parameters = SimulationParametersReader.read(parameters_path)
            parameters.result_directory = str(results_directory)
            supply_limit = {
                "maximal_space_heating_supply_temperature_in_celsius": cls.MAXIMAL_SPACE_HEATING_SUPPLY_TEMPERATURE_IN_CELSIUS
            }
            simulator = ConfigOverrideExecutor.build_file(energy_system, parameters, {"heating-HeatPump": supply_limit}).simulator
            # read before the run: the simulator releases its components when it has finished
            components_built = [wrapped.my_component for wrapped in simulator.wrapped_components]
            (building,) = [component for component in components_built if isinstance(component, Building)]
            (distribution,) = [component for component in components_built if isinstance(component, HeatDistribution)]
            (heat_pump,) = [
                component for component in components_built if isinstance(component, MoreAdvancedHeatPumpHPLib)
            ]
            assert building.model_parameters.max_thermal_building_demand_in_watt == pytest.approx(
                cls.HEATING_LOAD_IN_WATT
            )
            (thermostat,) = [component for component in components_built if isinstance(component, RoomThermostat)]
            assert thermostat.config.set_heating_temperature_in_celsius == cls.SET_HEATING_TEMPERATURE_IN_CELSIUS
            assert heat_pump.config.maximal_space_heating_supply_temperature_in_celsius == pytest.approx(
                cls.MAXIMAL_SPACE_HEATING_SUPPLY_TEMPERATURE_IN_CELSIUS
            )
            assert heat_pump.config.heating_rod_rated_electrical_power_in_watt == 0.0
            names = (building.component_name, distribution.component_name, heat_pump.component_name)
            simulator.run_all_timesteps()
            results = simulator.results_data_frame
        building_name, distribution_name, heat_pump_name = names
        return {
            "air": cls.column(results, f"{building_name} - {Building.TemperatureIndoorAir}"),
            "shortfall": np.maximum(
                0.0,
                cls.column(results, f"{building_name} - {Building.TheoreticalHeatingDemand}")
                - cls.column(results, f"{distribution_name} - {HeatDistribution.EmitterCapacityAtFullFlowInWatt}"),
            ),
            "hp_outlet": cls.column(
                results, f"{heat_pump_name} - {MoreAdvancedHeatPumpHPLib.TemperatureOutputSH}"
            ),
            "hp_sh_flow": cls.column(results, f"{heat_pump_name} - {MoreAdvancedHeatPumpHPLib.MassFlowOutputSH}"),
            "rod": cls.column(
                results, f"{heat_pump_name} - {MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod}"
            ),
        }

    @classmethod
    def is_cold(cls, air_temperatures_in_celsius: np.ndarray) -> np.ndarray:
        """Return per step whether the room air lies :attr:`COLD_BELOW_THE_SET_TEMPERATURE_IN_KELVIN` below its set point."""
        return air_temperatures_in_celsius < cls.SET_HEATING_TEMPERATURE_IN_CELSIUS - cls.COLD_BELOW_THE_SET_TEMPERATURE_IN_KELVIN

    @staticmethod
    def column(results: pd.DataFrame, prefix: str) -> np.ndarray:
        """Return the one column whose name starts with ``"<prefix> ["``."""
        matches = [name for name in results.columns if name.startswith(f"{prefix} [")]
        assert len(matches) == 1, (prefix, matches)
        values: np.ndarray = results[matches[0]].to_numpy(dtype=float)
        return values


@pytest.fixture(scope="module", name="twin_run")
def fixture_twin_run(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, np.ndarray]:
    """Run the twin once with undersized radiators, the 60 °C limit and no rod."""
    return HeatPumpOutletLimitTwin.run(
        tmp_path_factory.mktemp("undersized_heat_pump"),
        distribution_rating_in_watt=HeatPumpOutletLimitTwin.UNDERSIZED_SHARE_OF_THE_LOAD
        * HeatPumpOutletLimitTwin.HEATING_LOAD_IN_WATT,
    )


@pytest.mark.extendedbase2
def test_a_heat_pump_limited_to_60_on_undersized_emitters_leaves_the_room_below_its_set_point(
    twin_run: Dict[str, np.ndarray],
) -> None:
    """The 60 °C limit stops the compressor, the emitters fall short and the room air falls below its set point.

    Catches a heat pump that ignores the configured supply limit (the old flat 75 °C compressor ceiling would let the
    outlet climb above 60 °C) and a room that would hold its set point despite the undersized emitters.
    """
    running_space_heating = twin_run["hp_sh_flow"] > 0.0
    assert np.count_nonzero(running_space_heating) > 0
    maximal_outlet_in_celsius = float(np.max(twin_run["hp_outlet"][running_space_heating]))
    assert maximal_outlet_in_celsius <= HeatPumpOutletLimitTwin.MAXIMAL_SPACE_HEATING_SUPPLY_TEMPERATURE_IN_CELSIUS + 0.05
    assert maximal_outlet_in_celsius >= HeatPumpOutletLimitTwin.MAXIMAL_SPACE_HEATING_SUPPLY_TEMPERATURE_IN_CELSIUS - 0.5
    assert np.count_nonzero(twin_run["rod"]) == 0
    assert np.count_nonzero(twin_run["shortfall"] > 0.0) > 0
    cold = HeatPumpOutletLimitTwin.is_cold(twin_run["air"])
    assert np.count_nonzero(cold) > 0
    assert not np.any(cold & ~(twin_run["shortfall"] > 0.0))
