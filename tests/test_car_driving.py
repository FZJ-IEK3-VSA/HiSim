"""Tests of the car's driving as a data source (hisim/components/car_driving.py): which car it is, its series, its outputs.

The LoadProfileGenerator is replaced by :class:`Generator`, whose households all have the same name and cars of the same
names, as the flats of one building may have. Each car drives a distance of its own, so a car that got another's series shows.
"""

import dataclasses
from pathlib import Path
from typing import ClassVar, Dict, List, Sequence

import pandas as pd
import pytest
from pylpg.lpgdata import Households

from hisim import component as cp
from hisim.components import car_driving
from hisim.components.car_driving import CarDriving, CarDrivingConfig, CarDrivingSeries, CarDrivingStep, CarNotFoundError
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.components.generic_car_profile import CarProfileInputs, produce_car_profile
from hisim.components.loadprofilegenerator_utsp_connector import LpgDataAcquisitionMode, UtspLpgConnectorConfig
from hisim.energy_system.executor import build_energy_system
from hisim.loadtypes import ComponentType, InandOutputType
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgCarRecord, LpgHouseholdResult
from hisim.lpg.store import LpgProfileStore
from hisim.preparation.phase import PreparationError, PreparationPhase
from hisim.preparation.plan import PreparationPlanError
from hisim.preparation.step import PreparedKind, PreparedResult
from hisim.preparation.store import PreparedSeriesStore, SeriesNotPreparedError
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from system_setups import household_heatpump_car_building_sizer
from tests import functions_for_testing as fft

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Generator:
    """Stands in for the LoadProfileGenerator: every household is ``CHR01`` with the cars ``Car 1`` and ``Car 2``.

    A car is at home until 10:00 on 1 January, drives for a minute and stays at the workplace. The distance names the car:
    1000 m per seed plus 100 m per number, so ``Car 2`` of the household with the seed 3 drives 3200 m.
    """

    #: Three days, which cover a one-day run from 1 January.
    MINUTES: ClassVar[int] = 3 * 24 * 60
    #: The minute in which every car drives.
    DRIVE: ClassVar[int] = 10 * 60
    #: The names of the two cars, those the LoadProfileGenerator gives the set ``Bus and two 30 km/h Cars``.
    CARS: ClassVar[Sequence[str]] = ("Car 1, 22kW Charging Power, avg. Speed 30 km/h", "Car 2, 22kW Charging Power, avg. Speed 30 km/h")

    @classmethod
    def result_of(cls, seed: int) -> LpgHouseholdResult:
        """Return the result of the household with a seed."""
        nothing = [0.0] * cls.MINUTES
        return LpgHouseholdResult(
            start_time="2021-01-01T00:00:00",
            persons_at_high_activity=nothing,
            persons_at_low_activity=nothing,
            electricity_per_minute_in_kwh=[0.001] * cls.MINUTES,
            electricity_without_flexible_appliances_per_minute_in_kwh=nothing,
            warm_water_per_minute_in_liter=nothing,
            inner_device_heat_gains_per_minute_in_kwh=nothing,
            cars=[
                LpgCarRecord(
                    car_name=name,
                    household_name="CHR01 Couple both at Work HH1",
                    location_code_per_minute=[1] * cls.DRIVE + [0] + [2] * (cls.MINUTES - cls.DRIVE - 1),
                    driven_distance_per_minute_in_meter=[
                        1000.0 * seed + 100.0 * number if minute == cls.DRIVE else 0.0 for minute in range(cls.MINUTES)
                    ],
                )
                for number, name in enumerate(cls.CARS, start=1)
            ],
            flexibility_events=[],
        )

    @classmethod
    def prepared_result(cls, distance_in_meter: float) -> PreparedResult:
        """Return a household's prepared result whose first car drives the distance given."""
        result = cls.result_of(1)
        driven = [distance_in_meter if minute == cls.DRIVE else 0.0 for minute in range(cls.MINUTES)]
        return PreparedResult(key="a" * 64, result=dataclasses.replace(result, cars=[dataclasses.replace(result.cars[0], driven_distance_per_minute_in_meter=driven)]))

    @classmethod
    def install(cls, monkeypatch: pytest.MonkeyPatch) -> None:
        """Let the profile store compute every household with this class."""

        def results_of(store: LpgProfileStore, calcspecs: Sequence[LpgCalcSpec]) -> List[LpgHouseholdResult]:
            """Return the result of each calcspec's seed."""
            del store
            return [cls.result_of(calcspec.random_seed) for calcspec in calcspecs]

        monkeypatch.setattr(LpgProfileStore, "results_of", results_of)


class House:
    """Two flats, ``FlatA`` with one household and ``FlatB`` with two, all three households equal."""

    @staticmethod
    def parameters(cache_directory: Path, seconds_per_timestep: int = 900) -> SimulationParameters:
        """Return the parameters of 1 January 2021."""
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep)
        parameters.cache_directories = [str(cache_directory)]
        return parameters

    @staticmethod
    def flats() -> List[UtspLpgConnectorConfig]:
        """Return the two occupancies; their households get the seeds 1 for ``FlatA``, 2 and 3 for ``FlatB``."""
        household = Households.CHR01_Couple_both_at_Work
        computed = LpgDataAcquisitionMode.USE_LOCAL_LPG
        return [
            UtspLpgConnectorConfig.for_household("FlatA", household=household, data_acquisition_mode=computed),
            UtspLpgConnectorConfig.for_household("FlatB", household=[household, household], data_acquisition_mode=computed),
        ]

    @classmethod
    def prepared(cls, cache_directory: Path, *drivings: CarDrivingConfig) -> PreparedSeriesStore:
        """Run the preparation phase for the flats and the drivings given."""
        store = PreparedSeriesStore()
        PreparationPhase.run([*cls.flats(), *drivings], cls.parameters(cache_directory), store)
        return store


def test_cars_of_equal_names_in_equal_households_keep_their_own_driving(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches one car's profile taking another's place because the household and the car have the same names."""
    Generator.install(monkeypatch)
    first, second = Generator.CARS
    drivings = {
        "A1": (CarDrivingConfig.for_car("A1", first, "FlatA"), 1100.0),
        "A2": (CarDrivingConfig.for_car("A2", second, "FlatA"), 1200.0),
        "B1": (CarDrivingConfig.for_car("B1", first, "FlatB", household_position=1), 2100.0),
        "B2": (CarDrivingConfig.for_car("B2", first, "FlatB", household_position=2), 3100.0),
    }

    store = House.prepared(tmp_path, *(config for config, _distance in drivings.values()))

    for name, (_config, distance_in_meter) in drivings.items():
        series: CarDrivingSeries = store.result_for(name, PreparedKind.CAR_DRIVING_SERIES)
        # 10:00 is the 41st quarter of an hour of the day
        assert series.driven_distance_in_meter[40] == distance_in_meter == series.driven_distance_in_meter.sum(), name
        assert series.location_code[[0, 39, 40, 95]].tolist() == [1, 1, 2, 2]


@pytest.mark.parametrize(
    ("config", "refusal"),
    [
        (CarDrivingConfig.for_car("CarDriving", "Car 3", "FlatB"), "the car 'Car 3' of household 1 of FlatB, which has no car of that name. Its cars: 'Car 1, "),
        (CarDrivingConfig.for_car("CarDriving", Generator.CARS[0], "FlatB", household_position=3), "CarDriving names household 3 of FlatB, which has 2 household"),
        (CarDrivingConfig.for_car("CarDriving", Generator.CARS[0], "FlatB", household_position=0), "CarDriving names household 0 of FlatB, which has 2 household"),
    ],
    ids=["no-such-car", "position-behind-the-list", "position-counted-from-0"],
)
def test_a_reference_to_no_car_fails_before_sizing_and_says_what_there_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: CarDrivingConfig, refusal: str
) -> None:
    """Catches a car that finds no driving simulated as parked, or a position read from the end of the list."""
    Generator.install(monkeypatch)
    with pytest.raises(PreparationError) as raised:
        House.prepared(tmp_path, config)
    assert refusal in str(raised.value)


def test_a_reference_to_an_occupancy_that_does_not_exist_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a car bound to some other occupancy when the one it names is missing or misspelled."""
    Generator.install(monkeypatch)
    with pytest.raises(PreparationPlanError, match="of CarDriving reads LPG_HOUSEHOLD_RESULT of 'FlatC', .* provide it: FlatA, FlatB"):
        House.prepared(tmp_path, CarDrivingConfig.for_car("CarDriving", Generator.CARS[0], "FlatC"))


def test_a_car_that_names_no_occupancy_takes_the_only_one_and_is_refused_beside_several(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a name demanded where there is no choice, or a car bound to the first of several occupancies."""
    Generator.install(monkeypatch)
    unnamed = CarDrivingConfig.for_car("CarDriving", Generator.CARS[1])
    store = PreparedSeriesStore()
    PreparationPhase.run([House.flats()[0], unnamed], House.parameters(tmp_path), store)
    assert store.result_for("CarDriving", PreparedKind.CAR_DRIVING_SERIES).driven_distance_in_meter.sum() == 1200.0

    with pytest.raises(PreparationPlanError, match="CarDriving reads LPG_HOUSEHOLD_RESULT, which several configurations provide: FlatA, FlatB"):
        House.prepared(tmp_path, unnamed)
    with pytest.raises(PreparationError, match="household 1 of the only occupancy, which has no car of that name"):
        PreparationPhase.run([House.flats()[0], CarDrivingConfig.for_car("CarDriving", "Car 3")], House.parameters(tmp_path), PreparedSeriesStore())


def test_a_shipped_household_has_no_car(tmp_path: Path) -> None:
    """Catches a car beside a shipped profile, which carries no cars, running without driving."""
    occupancy = UtspLpgConnectorConfig.preset_couple_both_at_work("Occupancy")
    driving = CarDrivingConfig.for_car("CarDriving", "Car 1", "Occupancy")
    with pytest.raises(PreparationError, match="Its cars: none; only a household the LoadProfileGenerator computes"):
        PreparationPhase.run([occupancy, driving], House.parameters(tmp_path), PreparedSeriesStore())


def test_two_cars_of_one_name_in_one_household_are_ambiguous() -> None:
    """Catches the first of two equally named cars taken silently."""
    car = Generator.result_of(1).cars[0]
    config = CarDrivingConfig.for_car("CarDriving", car.car_name, "FlatA")

    assert CarDrivingStep.car_of(config, [[car]]) is car
    with pytest.raises(CarNotFoundError, match="which has 2 cars of that name"):
        CarDrivingStep.car_of(config, [[car, car]])


def test_the_series_are_filed_once_and_read_back_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a second run computing again, an entry that depends on the component's name, or a value changed by the file."""
    Generator.install(monkeypatch)
    computed: List[CarProfileInputs] = []

    def counted(request: CarProfileInputs) -> pd.DataFrame:
        """Compute as the producer does, and record the request."""
        computed.append(request)
        return produce_car_profile(request)

    monkeypatch.setattr(car_driving, "produce_car_profile", counted)
    parameters = House.parameters(tmp_path, seconds_per_timestep=60)
    # a distance whose shortest exact form pandas' default reader may read one bit off
    awkward = 498.00000000000006
    [request] = CarDrivingStep.requests_of(
        CarDrivingConfig.for_car("CarDriving", Generator.CARS[0], "FlatA"),
        parameters,
        {PreparedKind.LPG_HOUSEHOLD_RESULT: (Generator.prepared_result(awkward),)},
    )
    cold, warm = CarDrivingStep.series_of(request, parameters), CarDrivingStep.series_of(request, parameters)
    assert len(computed) == 1
    assert warm.driven_distance_in_meter.tolist() == cold.driven_distance_in_meter.tolist()
    assert awkward in warm.driven_distance_in_meter
    assert warm.location_code.tolist() == cold.location_code.tolist()

    one, other = (House.prepared(tmp_path, CarDrivingConfig.for_car(name, Generator.CARS[0], "FlatA")) for name in ("One", "Other"))
    keys = {store.prepared_results_for(name, PreparedKind.CAR_DRIVING_SERIES)[0].key for store, name in ((one, "One"), (other, "Other"))}
    assert len(keys) == 1


def test_the_series_have_one_value_per_timestep_and_cannot_be_written() -> None:
    """Catches a corrupt entry that indexes past its end in the middle of a run, or a component changing the shared result."""
    request = CarDrivingStep.requests_of(
        CarDrivingConfig.for_car("CarDriving", Generator.CARS[0], "FlatA"),
        SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900),
        {PreparedKind.LPG_HOUSEHOLD_RESULT: (Generator.prepared_result(1.0),)},
    )[0]
    frame = produce_car_profile(request)
    with pytest.raises(ValueError, match="from here has 95 rows, but the run has 96 timesteps"):
        CarDrivingSeries.of_frame(frame.iloc[:-1], 96, "here")
    with pytest.raises(ValueError, match="read-only"):
        CarDrivingSeries.of_frame(frame, 96, "here").driven_distance_in_meter[0] = 1.0


def test_the_component_publishes_its_series_and_reports_the_distance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the two outputs swapped, another timestep published, or the distance reported in m."""
    Generator.install(monkeypatch)
    config = CarDrivingConfig.for_car("CarDriving", Generator.CARS[1], "FlatB", household_position=2)
    driving = CarDriving(my_simulation_parameters=House.parameters(tmp_path), config=config)
    driving.set_prepared_series(PreparedSeriesStore())
    with pytest.raises(SeriesNotPreparedError, match="CarDriving has no prepared CAR_DRIVING_SERIES"):
        driving.i_prepare_simulation()

    driving.set_prepared_series(House.prepared(tmp_path, config))
    driving.i_prepare_simulation()
    fft.add_global_index_of_components([driving])
    published: Dict[int, List[float]] = {}
    for timestep in (39, 40):
        stsv = cp.SingleTimeStepValues(len(driving.outputs))
        driving.i_simulate(timestep, stsv, False)
        published[timestep] = [stsv.values[output.global_index] for output in (driving.car_location_channel, driving.driven_distance_channel)]
    assert published == {39: [1.0, 0.0], 40: [2.0, 3200.0]}
    [kpi] = driving.get_component_kpi_entries([], None)  # type: ignore[arg-type]
    assert (kpi.name, kpi.value, kpi.unit, kpi.description) == ("Distance driven", 3.2, "km", "CarDriving")


def test_two_cars_of_one_household_drive_and_charge_on_their_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Runs ``two_electric_cars`` for a day: each car uses what its own driving says, from its own battery.

    Catches a car, a battery or a charger wired to the other car's driving. With the seed 1, the cars drive 1100 m and
    1200 m in the quarter of an hour from 10:00, at 0.15 kWh/km.
    """
    Generator.install(monkeypatch)
    file = Path(__file__).resolve().parents[1] / "energy_systems" / "two_electric_cars.energy_system.yaml"
    parameters = House.parameters(tmp_path / "cache")
    parameters.result_directory = str(tmp_path / "results")
    simulator = build_energy_system(str(file), parameters).simulator
    simulator.run_all_timesteps()

    results = {str(column).split(" [", maxsplit=1)[0]: simulator.results_data_frame[column] for column in simulator.results_data_frame.columns}
    for number, distance_in_meter in ((1, 1100.0), (2, 1200.0)):
        power_in_watt = distance_in_meter * 0.15 * 4
        assert results[f"CarDriving_{number} - DrivenDistanceInMeter"].sum() == distance_in_meter
        assert results[f"Car_{number} - ElectricityOutput"].iloc[40] == pytest.approx(power_in_watt)
        assert results[f"CarBattery_{number} - AcBatteryDischargingPower"].iloc[40] == pytest.approx(power_in_watt)


def test_the_energy_manager_steers_each_car_of_the_setup_at_a_rank_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches two cars of the Python setup at one rank of the energy manager, or a car at the home battery's rank 6."""
    fft.LocalLpgStandIn.install(monkeypatch, 4_658.0)
    parameters = House.parameters(tmp_path / "cache")
    parameters.result_directory = str(tmp_path / "results")
    simulator = Simulator(module_directory=str(tmp_path), module_filename="car_setup", my_simulation_parameters=parameters)
    household_heatpump_car_building_sizer.setup_function(simulator, parameters)

    [manager] = [wrapped.my_component for wrapped in simulator.wrapped_components if isinstance(wrapped.my_component, L2GenericEnergyManagementSystem)]
    ranks = [
        connection.source_weight
        for connection in manager.my_component_outputs
        if ComponentType.CAR_BATTERY in connection.source_tags and InandOutputType.ELECTRICITY_TARGET in connection.source_tags
    ]
    assert ranks == [5, 7]
