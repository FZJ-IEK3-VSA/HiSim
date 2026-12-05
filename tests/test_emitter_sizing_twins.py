"""The emitters' size reaches the room: radiators rated below the house's load leave it cold, radiators sized to it do not.

The twin without hot water (``basic_household_only_heating``: radiators, a 12 kW condensing gas boiler and a buffer)
is simulated over 2 to 4 January at 900 s, days with mean outside temperatures of -1.8, -4.0 and -0.4 °C. The
emitters' rating is written into its file, and in both cases the heating curve is drawn for radiators sized to the
house, so the curve asks for the same supply in both:

* radiators rated at 0.6 times the house's heating load fall short of the building's ideal demand in 211 of the 288
  steps (64 kWh), and the room is below its set point in each of them, down to 18.3 °C. In every one of those steps the
  supply lies at least 2.2 K above the curve, since without hot water the boiler never interrupts the space heating to
  charge a cylinder; the radiators' cap is the only reason the room falls short;
* radiators sized to the house, 1.1 times its load, give the whole demand in every step, and the room holds its set
  point in the steps where the smaller radiators left it cold.

Each run simulates a whole energy system and so runs in the ``extendedbase2`` shard. The load-profile generator is
replaced by the shipped predefined profile.
"""

from pathlib import Path
from typing import ClassVar, Dict, Optional, Tuple

import numpy as np
import pandas as pd
import pytest
import yaml

from hisim.calculation_scope import CalculationScope
from hisim.components.building.building import Building
from hisim.components.heat_distribution_system import EmitterDesign, HeatDistribution
from hisim.components.heating_curve import HeatingCurveController
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system


class EmitterTwin:
    """The twin without hot water over three cold days, run with a written emitter rating, and the columns the tests read."""

    #: The repository's root.
    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: The recorded twin the cases change: no hot-water preparation, so nothing interrupts the space heating.
    TWIN: ClassVar[str] = "basic_household_only_heating"

    #: The simulated days, 2 to 4 January 2021.
    COLD_DAYS: ClassVar[Tuple[str, str]] = ("2021-01-02T00:00:00", "2021-01-05T00:00:00")

    #: The step length of the runs, in s.
    SECONDS_PER_TIMESTEP: ClassVar[int] = 900

    #: The twin's building heating load, in W: the standard single-family house at its design day; :meth:`run` checks
    #: it against the building.
    HEATING_LOAD_IN_WATT: ClassVar[float] = 7780.7522

    #: The twin's room set temperature for heating, in °C; :meth:`run` checks it against the building.
    SET_HEATING_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 20.0

    #: How far below the set temperature the room air must be for a step to count as cold, in K. The building holds
    #: its set point to within 1e-8 K when the heat suffices, so this separates a held room from one left cold.
    COLD_BELOW_THE_SET_TEMPERATURE_IN_KELVIN: ClassVar[float] = 0.01

    #: The rating of the radiators too small for the house, as a share of its heating load.
    UNDERSIZED_SHARE_OF_THE_LOAD: ClassVar[float] = 0.6

    @classmethod
    def run(cls, directory: Path, *, distribution_rating_in_watt: Optional[float]) -> Dict[str, np.ndarray]:
        """Simulate the twin over :attr:`COLD_DAYS` with the emitters' rating written, and return the columns read.

        The heating curve is drawn for radiators sized to the house, rated at
        :attr:`EmitterDesign.EMITTER_SIZING_MARGIN` times the heating load, whatever the rating under test, so the
        supply it asks for is the same in every case.

        Args:
            directory: The directory to write the files and results into.
            distribution_rating_in_watt: The rating written for the heat-distribution controller, in W, which sizes the
                circuit's emitters and flow; None leaves it to the sizing law, 1.1 times the heating load.

        Returns:
            The room air temperature, the circuit's supply, the emitters' shortfall and the curve's supply set point per
            step, by short name.
        """
        model = yaml.safe_load((cls.ROOT / "energy_systems" / f"{cls.TWIN}.energy_system.yaml").read_text(encoding="utf-8"))
        components = model["components"]
        for entry in components.values():
            if str(entry.get("class", "")).endswith("UtspLpgConnector"):
                entry.setdefault("config", {})["data_acquisition_mode"] = "USE_PREDEFINED_PROFILE"
        if distribution_rating_in_watt is not None:
            components["HeatDistributionController"].setdefault("config", {})["emitter_design_load_in_watt"] = distribution_rating_in_watt
        components["HeatingCurveController"].setdefault("config", {})["emitter_design_load_in_watt"] = (
            EmitterDesign.EMITTER_SIZING_MARGIN * cls.HEATING_LOAD_IN_WATT
        )
        energy_system = directory / f"{cls.TWIN}.energy_system.yaml"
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
            simulator = build_energy_system(energy_system, parameters, assembly_resolver=None).simulator
            # read before the run: the simulator releases its components when it has finished
            components_built = [wrapped.my_component for wrapped in simulator.wrapped_components]
            (building,) = [component for component in components_built if isinstance(component, Building)]
            (distribution,) = [component for component in components_built if isinstance(component, HeatDistribution)]
            (curve,) = [component for component in components_built if isinstance(component, HeatingCurveController)]
            assert building.my_building_information.max_thermal_building_demand_in_watt == pytest.approx(cls.HEATING_LOAD_IN_WATT)
            assert building.set_heating_temperature_in_celsius == cls.SET_HEATING_TEMPERATURE_IN_CELSIUS
            names = (building.component_name, distribution.component_name, curve.component_name)
            simulator.run_all_timesteps()
            results = simulator.results_data_frame
        building_name, distribution_name, curve_name = names
        return {
            "air": cls.column(results, f"{building_name} - {Building.TemperatureIndoorAir}"),
            "supply": cls.column(results, f"{distribution_name} - {HeatDistribution.WaterTemperatureInlet}"),
            "shortfall": cls.column(results, f"{distribution_name} - {HeatDistribution.EmitterShortfallInWatt}"),
            "curve": cls.column(results, f"{curve_name} - {HeatingCurveController.SpaceHeatingSupplyTemperatureSetInCelsius}"),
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


@pytest.fixture(scope="module", name="twin_runs")
def fixture_twin_runs(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Dict[str, np.ndarray]]:
    """Run the twin once with undersized and once with sized radiators; both tests read the two runs."""
    return {
        "undersized": EmitterTwin.run(
            tmp_path_factory.mktemp("undersized"),
            distribution_rating_in_watt=EmitterTwin.UNDERSIZED_SHARE_OF_THE_LOAD * EmitterTwin.HEATING_LOAD_IN_WATT,
        ),
        "sized": EmitterTwin.run(tmp_path_factory.mktemp("sized"), distribution_rating_in_watt=None),
    }


@pytest.mark.extendedbase2
def test_radiators_rated_below_the_load_leave_the_room_below_its_set_point(twin_runs: Dict[str, Dict[str, np.ndarray]]) -> None:
    """Catches emitters whose size does not reach the room: ideal delivery would hold it at its set point.

    In every step the radiators fall short the supply lies no more than 2 K below the curve, so the boiler delivered
    what the curve asks for, and the room is below its set point.
    """
    undersized = twin_runs["undersized"]
    short = undersized["shortfall"] > 0.0
    assert np.count_nonzero(short) > 0
    assert np.all(
        undersized["supply"][short] >= undersized["curve"][short] - HeatDistribution.SUPPLY_BELOW_CURVE_TOLERANCE_IN_KELVIN
    )
    assert np.all(EmitterTwin.is_cold(undersized["air"][short]))


@pytest.mark.extendedbase2
def test_radiators_sized_to_the_house_give_the_whole_demand_where_smaller_ones_fall_short(
    twin_runs: Dict[str, Dict[str, np.ndarray]],
) -> None:
    """Catches emitters that fall short although sized to the house, or a room left cold with them.

    The radiators at 1.1 times the load never fall short, and in the steps where the radiators at 0.6 times the load
    left the room cold, they hold it at its set point.
    """
    sized, undersized = twin_runs["sized"], twin_runs["undersized"]
    assert np.count_nonzero(sized["shortfall"] > 0.0) == 0
    cold_with_the_small_radiators = EmitterTwin.is_cold(undersized["air"])
    assert np.count_nonzero(cold_with_the_small_radiators) > 0
    assert not np.any(EmitterTwin.is_cold(sized["air"][cold_with_the_small_radiators]))
