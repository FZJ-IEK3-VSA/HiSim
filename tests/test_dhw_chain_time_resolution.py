"""The hot-water chain gives the same heat at 60, 900 and 3600 s.

The hot-water tank is a fully mixed node whose step is exact for constant inflows (``SimpleDHWStorage``), or, in the two
houses with a solar collector, ten layers calculated in sub-steps of at most 60 s (``StratifiedDHWStorage``). Every
generator books the heat its water carries into the tank, so the heat drawn at the tap and the heat the generators deliver
no longer depend on the step length the way they did while the tank mixed masses (the boiler's hot-water heat was 28 %
higher at 900 s than at 60 s, and twice as high at 3600 s). Six recorded twins, a boiler, a district-heating substation, an electric heater,
a heat pump and the two with a solar collector beside a boiler or a heat pump, run the first four weeks of 2021 at
each resolution, and:

* the heat drawn at the tap agrees within 1 % at 900 s and at 3600 s;
* the generators' hot-water heat, net of the heat the tank holds more or less at the end of the window, agrees
  within 1 % at 900 s and within 1.5 % at 3600 s;
* in the two houses with a solar collector, the gas or the electricity of the backup's hot water, net of what the backup
  used for that stored heat, agrees within 1.5 % at 900 s and within 3 % at 3600 s. The layered cylinder divides the heat between the collector and the
  backup, so the sum of both could agree while the backup uses too much.

Each twin runs in its own ``tests/test_dhw_chain_time_resolution_*.py`` module so Pants runs the six 4-week suites in
parallel and caches each twin strictly against the YAML and components it uses. This module holds the shared runner,
tolerances, and the fast coverage check that every twin in :attr:`ResolutionRuns.TWINS` has its own module.
"""

from pathlib import Path
from typing import ClassVar, Dict, Tuple

import pytest
import yaml

from hisim.components.simple_water_storage import SimpleDHWStorage
from hisim.energy_system.executor import run_energy_system
from tests.time_resolution_tolerances import COARSE_STEP_ENERGY_RELATIVE_TOLERANCE, RELAXED_TOLERANCES


class ResolutionRuns:
    """Four weeks of a twin at one resolution, and the hot-water sums read from it."""

    #: The repository's root.
    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: The twins compared: one per kind of hot-water generator with a fixed lift or a set supply temperature.
    TWINS: ClassVar[Tuple[str, ...]] = (
        "household_gas_building_sizer",
        "household_district_heating_building_sizer",
        "household_electric_heating_building_sizer",
        "household_heatpump_building_sizer",
        "household_gas_solar_thermal_building_sizer",
        "household_heatpump_solar_thermal_building_sizer",
    )

    #: The split test module that runs each twin.
    TWIN_MODULES: ClassVar[Dict[str, str]] = {
        "household_gas_building_sizer": "test_dhw_chain_time_resolution_gas.py",
        "household_district_heating_building_sizer": "test_dhw_chain_time_resolution_district_heating.py",
        "household_electric_heating_building_sizer": "test_dhw_chain_time_resolution_electric_heating.py",
        "household_heatpump_building_sizer": "test_dhw_chain_time_resolution_heatpump.py",
        "household_gas_solar_thermal_building_sizer": "test_dhw_chain_time_resolution_gas_solar_thermal.py",
        "household_heatpump_solar_thermal_building_sizer": "test_dhw_chain_time_resolution_heatpump_solar_thermal.py",
    }

    #: The window: the first four weeks of 2021.
    WINDOW: ClassVar[Tuple[str, str]] = ("2021-01-01T00:00:00", "2021-01-29T00:00:00")

    #: The reference resolution and the two compared with it, s.
    REFERENCE_SECONDS: ClassVar[int] = 60

    #: Compared coarse resolutions, s.
    COMPARED_SECONDS: ClassVar[Tuple[int, ...]] = (900, 3600)

    #: Relative tolerance per compared resolution, for the generators' heat net of the stored heat. The 3600 s
    #: value is the registered exception in tests/time_resolution_tolerances.py.
    GENERATOR_HEAT_RELATIVE_TOLERANCE: ClassVar[Dict[int, float]] = {
        900: COARSE_STEP_ENERGY_RELATIVE_TOLERANCE,
        3600: RELAXED_TOLERANCES["dhw_generator_heat_3600s"].tolerance,
    }

    #: Relative tolerance of the heat drawn at the tap, at every compared resolution.
    TAP_HEAT_RELATIVE_TOLERANCE: ClassVar[float] = COARSE_STEP_ENERGY_RELATIVE_TOLERANCE

    #: The backup's energy for hot water in the houses with a collector: the component and its output, given in Wh per step.
    BACKUP_ENERGY_OUTPUT: ClassVar[Dict[str, Tuple[str, str]]] = {
        "household_gas_solar_thermal_building_sizer": ("heating-Boiler", "EnergyDemandDhw"),
        "household_heatpump_solar_thermal_building_sizer": ("heating-HeatPump", "ElectricalEnergyDHW"),
    }

    #: Relative tolerance of the backup's energy for hot water by compared resolution, both registered exceptions.
    BACKUP_ENERGY_RELATIVE_TOLERANCE: ClassVar[Dict[int, float]] = {
        900: RELAXED_TOLERANCES["dhw_backup_energy_beside_a_collector_900s"].tolerance,
        3600: RELAXED_TOLERANCES["dhw_backup_energy_beside_a_collector_3600s"].tolerance,
    }

    #: Strict expected failures, by twin and resolution, each with its reason.
    EXPECTED_FAILURES: ClassVar[Dict[Tuple[str, int], str]] = {}

    #: The sums already computed in this test process, by twin and resolution.
    computed: ClassVar[Dict[Tuple[str, int], Dict[str, float]]] = {}

    @classmethod
    def sums(
        cls, twin: str, seconds_per_timestep: int, factory: pytest.TempPathFactory
    ) -> Dict[str, float]:
        """The window's hot-water sums of one twin at one resolution, in kWh, each run once per test process.

        Returns:
            ``tap_heat_in_kilowatt_hour``: the heat drawn at the tap (positive);
            ``generator_heat_in_kilowatt_hour``: the heat both charging circuits brought;
            ``stored_heat_in_kilowatt_hour``: the change of the heat the tank holds over the window;
            ``net_backup_energy_in_kilowatt_hour``: the backup's gas or electricity for hot water, only for the twins in
            :attr:`BACKUP_ENERGY_OUTPUT`. It is what the backup would have used had the tank ended the window as warm as it
            began it: the stored heat counts as the backup's, at the energy this run's backup used for each kWh of heat. For
            example, 200 kWh of heat from 220 kWh of gas, 2 kWh of it still in the tank, is 217.8 kWh of gas.
        """
        key = (twin, seconds_per_timestep)
        if key not in cls.computed:
            cls.computed[key] = cls.run(twin, seconds_per_timestep, factory.mktemp(f"{twin}_{seconds_per_timestep}"))
        return cls.computed[key]

    @classmethod
    def run(cls, twin: str, seconds_per_timestep: int, work: Path) -> Dict[str, float]:
        """Run one twin over :attr:`WINDOW` at one resolution in ``work`` and sum its tank's heat flows."""
        text = (cls.ROOT / "energy_systems" / f"{twin}.composed.energy_system.yaml").read_text(encoding="utf-8")
        energy_system = work / f"{twin}.composed.energy_system.yaml"
        energy_system.write_text(text.replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"), encoding="utf-8")
        parameters = work / "window.simulation.yaml"
        start, end = cls.WINDOW
        parameters.write_text(
            yaml.safe_dump(
                {
                    "start_date": start,
                    "end_date": end,
                    "seconds_per_timestep": seconds_per_timestep,
                    "country": "DE",
                    "logging_level": 3,
                    "post_processing_options": [],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        built = run_energy_system(energy_system, parameters, result_directory=str(work / "results"))
        results = built.simulator.results_data_frame

        def total_in_kilowatt_hour(field: str, component: str = "dhw-DHWStorage") -> float:
            """Return the sum of an energy output of the tank or another component, given in Wh per step, over the window, in kWh."""
            matches = [name for name in results.columns if name.startswith(f"{component} - {field} [")]
            assert len(matches) == 1, (component, field, matches)
            return float(results[matches[0]].sum()) / 1000.0

        sums = {
            "tap_heat_in_kilowatt_hour": total_in_kilowatt_hour(SimpleDHWStorage.ThermalEnergyConsumptionDHW),
            "generator_heat_in_kilowatt_hour": total_in_kilowatt_hour(SimpleDHWStorage.ThermalEnergyFromHeatGenerator)
            + total_in_kilowatt_hour(SimpleDHWStorage.ThermalEnergyFromSecondaryHeatGenerator),
            "stored_heat_in_kilowatt_hour": total_in_kilowatt_hour(SimpleDHWStorage.ThermalEnergyIncreaseInStorage),
        }
        if twin in cls.BACKUP_ENERGY_OUTPUT:
            component, field = cls.BACKUP_ENERGY_OUTPUT[twin]
            backup_heat_in_kilowatt_hour = total_in_kilowatt_hour(SimpleDHWStorage.ThermalEnergyFromHeatGenerator)
            sums["net_backup_energy_in_kilowatt_hour"] = total_in_kilowatt_hour(field, component) * (
                1.0 - sums["stored_heat_in_kilowatt_hour"] / backup_heat_in_kilowatt_hour
            )
        return sums


def check_hot_water_heat_agrees_across_resolutions(
    twin: str,
    seconds_per_timestep: int,
    tmp_path_factory: pytest.TempPathFactory,
    request: pytest.FixtureRequest,
) -> None:
    """Assert that tap heat, net generator heat and, beside a collector, the backup's net energy at ``seconds_per_timestep`` match the 60 s reference."""
    reason = ResolutionRuns.EXPECTED_FAILURES.get((twin, seconds_per_timestep))
    if reason is not None:
        request.applymarker(pytest.mark.xfail(strict=True, reason=reason))
    reference = ResolutionRuns.sums(twin, ResolutionRuns.REFERENCE_SECONDS, tmp_path_factory)
    compared = ResolutionRuns.sums(twin, seconds_per_timestep, tmp_path_factory)
    assert compared["tap_heat_in_kilowatt_hour"] == pytest.approx(
        reference["tap_heat_in_kilowatt_hour"], rel=ResolutionRuns.TAP_HEAT_RELATIVE_TOLERANCE
    )
    assert compared["generator_heat_in_kilowatt_hour"] - compared["stored_heat_in_kilowatt_hour"] == pytest.approx(
        reference["generator_heat_in_kilowatt_hour"] - reference["stored_heat_in_kilowatt_hour"],
        rel=ResolutionRuns.GENERATOR_HEAT_RELATIVE_TOLERANCE[seconds_per_timestep],
    )
    if twin in ResolutionRuns.BACKUP_ENERGY_OUTPUT:
        assert compared["net_backup_energy_in_kilowatt_hour"] == pytest.approx(
            reference["net_backup_energy_in_kilowatt_hour"], rel=ResolutionRuns.BACKUP_ENERGY_RELATIVE_TOLERANCE[seconds_per_timestep]
        )


@pytest.mark.base
def test_every_dhw_time_resolution_twin_has_a_module() -> None:
    """Every twin in :attr:`ResolutionRuns.TWINS` is mapped to its own split test file."""
    assert set(ResolutionRuns.TWIN_MODULES) == set(ResolutionRuns.TWINS)
    assert len(set(ResolutionRuns.TWIN_MODULES.values())) == len(ResolutionRuns.TWINS)
