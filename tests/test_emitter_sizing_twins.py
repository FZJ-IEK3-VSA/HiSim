"""The emitters' size reaches the room: a too-small emitter leaves it cold, an oversized one runs on a cooler curve.

The gas twin (``household_gas_building_sizer``, floor heating sized to its house) is simulated over the coldest day of
2021, 3 January, at 900 s, with the emitters' rating written into its file. Two cases:

* the floor heating at half the house's heating load, while the heating curve is drawn for emitters sized to the
  house: the circuit runs at the emitter type's design supply, its emitters give about half the building's need, and
  the room falls below 19.5 °C; the emitters' shortfall is published;
* the floor heating at 2.7 times the load, the curve drawn for it: the curve's supply follows the emitters' scale, and
  the emitters fall short only in steps whose supply lies well below the curve. Such steps occur: while the boiler
  charges the hot-water cylinder with priority, the space-heating buffer drains, and on the cooler curve it holds less
  heat above the room, so the room dips further than with emitters sized to the house.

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
from hisim.components.heat_distribution_system import EmitterDesign, HeatDistribution, HeatDistributionSystemType
from hisim.components.heating_curve import HeatingCurveController
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system


class EmitterTwin:
    """The gas twin over its coldest day, run with written emitter ratings, and the columns the tests read."""

    #: The repository's root.
    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: The recorded twin the cases change.
    TWIN: ClassVar[str] = "household_gas_building_sizer"

    #: The coldest day of 2021 by its mean outside temperature, -4.0 °C.
    COLD_DAY: ClassVar[Tuple[str, str]] = ("2021-01-03T00:00:00", "2021-01-04T00:00:00")

    #: The step length of the runs, in s.
    SECONDS_PER_TIMESTEP: ClassVar[int] = 900

    #: The twin's building heating load, in W: the standard single-family house at -7 °C.
    HEATING_LOAD_IN_WATT: ClassVar[float] = 7780.7522

    #: The air temperature below which a step counts as underheated, in °C: the 20 °C set point less 0.5 K.
    UNDERHEATED_BELOW_IN_CELSIUS: ClassVar[float] = 19.5

    @classmethod
    def run(
        cls, directory: Path, *, distribution_rating_in_watt: Optional[float], curve_rating_in_watt: Optional[float]
    ) -> Dict[str, np.ndarray]:
        """Simulate the twin over :attr:`COLD_DAY` with the emitters' ratings written, and return the columns read.

        Args:
            directory: The directory to write the files and results into.
            distribution_rating_in_watt: The rating written for the heat-distribution controller, in W, which sizes the
                circuit's emitters and flow; None leaves it to the sizing law.
            curve_rating_in_watt: The rating written for the heating curve, in W, which draws the curve; None takes
                the controller's.

        Returns:
            The room air temperature, the circuit's supply and the emitters' shortfall per step, and the curve's
            supply set point, by short name.
        """
        model = yaml.safe_load((cls.ROOT / "energy_systems" / f"{cls.TWIN}.energy_system.yaml").read_text(encoding="utf-8"))
        components = model["components"]
        for entry in components.values():
            if str(entry.get("class", "")).endswith("UtspLpgConnector"):
                entry.setdefault("config", {})["data_acquisition_mode"] = "USE_PREDEFINED_PROFILE"
        if distribution_rating_in_watt is not None:
            components["HeatDistributionController"].setdefault("config", {})["emitter_design_load_in_watt"] = (
                distribution_rating_in_watt
            )
        if curve_rating_in_watt is not None:
            components["HeatingCurveController"].setdefault("config", {})["emitter_design_load_in_watt"] = curve_rating_in_watt
        energy_system = directory / f"{cls.TWIN}.energy_system.yaml"
        energy_system.write_text(yaml.safe_dump(model, sort_keys=False), encoding="utf-8")
        parameters_path = directory / "cold_day.simulation.yaml"
        start, end = cls.COLD_DAY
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

    @staticmethod
    def column(results: pd.DataFrame, prefix: str) -> np.ndarray:
        """Return the one column whose name starts with ``"<prefix> ["``."""
        matches = [name for name in results.columns if name.startswith(f"{prefix} [")]
        assert len(matches) == 1, (prefix, matches)
        values: np.ndarray = results[matches[0]].to_numpy(dtype=float)
        return values


@pytest.mark.extendedbase2
def test_an_emitter_half_the_load_at_the_design_supply_leaves_the_room_cold(tmp_path: Path) -> None:
    """Catches emitters whose size does not reach the room: ideal delivery would hold it at 20 °C.

    The curve is drawn for floor heating sized to the house, so it asks for the design supply on the design day; the
    floor heating itself is rated at half the heating load, so at that supply it gives half the house's need.
    """
    columns = EmitterTwin.run(
        tmp_path,
        distribution_rating_in_watt=0.5 * EmitterTwin.HEATING_LOAD_IN_WATT,
        curve_rating_in_watt=EmitterDesign.EMITTER_SIZING_MARGIN * EmitterTwin.HEATING_LOAD_IN_WATT,
    )
    assert columns["air"].min() < EmitterTwin.UNDERHEATED_BELOW_IN_CELSIUS
    assert np.count_nonzero(columns["shortfall"] > 0.0) > 0


@pytest.mark.extendedbase2
def test_oversized_emitters_get_a_cooler_curve_and_fall_short_only_below_it(tmp_path: Path) -> None:
    """Catches a curve that ignores the emitters' size, or oversized emitters that fall short at the curve's supply.

    Floor heating at 2.7 times the heating load runs on a curve scaled by 1 / 2.7 x 1.1; on the cold day, at a mean of
    -4.0 °C, its set supply is 26.0 °C against 33.5 °C for floor heating sized to the house. At a supply within 2 K of
    that curve the emitters give the building's whole demand.
    """
    oversized = EmitterTwin.run(
        tmp_path, distribution_rating_in_watt=2.7 * EmitterTwin.HEATING_LOAD_IN_WATT, curve_rating_in_watt=None
    )
    emitter_design = EmitterDesign.for_type(HeatDistributionSystemType.FLOORHEATING)
    load_fraction = (20.0 - (-4.001871)) / (20.0 - (-7.0))
    expected_curve_in_celsius = HeatingCurveController.supply_temperature_for_load_fraction_in_celsius(
        scaled_load_fraction=load_fraction / 2.7 * EmitterDesign.EMITTER_SIZING_MARGIN,
        room_temperature_in_celsius=20.0,
        emitter_design=emitter_design,
    )
    assert float(np.median(oversized["curve"])) == pytest.approx(expected_curve_in_celsius, abs=0.01)
    short = oversized["shortfall"] > 0.0
    assert np.all(
        oversized["supply"][short] < oversized["curve"][short] - HeatDistribution.SUPPLY_BELOW_CURVE_TOLERANCE_IN_KELVIN
    )
