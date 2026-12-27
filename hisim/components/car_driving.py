"""Where a household's car is and how far it drives: a data source per car, its configuration and its preparation step.

The LoadProfileGenerator computes the driving of every car together with the household it belongs to, so a car's series
are part of that household's result (:class:`hisim.lpg.household_result.LpgCarRecord`). A :class:`CarDriving` names one of
these cars. The preparation phase finds the car in the household's result
after the LoadProfileGenerator ran and before sizing, and puts its series onto the run's timesteps
(:mod:`hisim.components.generic_car_profile`). In the time loop the component publishes them: the car
(:mod:`hisim.components.generic_car`) reads the distance, the charge controller
(:mod:`hisim.components.controller_l1_generic_ev_charge`) the location.
"""

from dataclasses import dataclass
from typing import Any, ClassVar, Iterator, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
from dataclasses_json import dataclass_json

from hisim import component as cp, loadtypes as lt
from hisim.components import generic_car_profile
from hisim.components.generic_car_profile import CarProfileInputs, produce_car_profile
from hisim.config import ComponentID, ConfigBase, DisplayConfig, constructor
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.kpi_structure import KpiEntry, KpiTagEnumClass
from hisim.lpg.household_result import LpgCarRecord
from hisim.preparation.step import PreparationStep, PreparedKind, PreparedResult
from hisim.simulationparameters import SimulationParameters

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


class CarNotFoundError(ValueError):
    """Raised when a ``CarDriving`` names no car, or more than one, of the LoadProfileGenerator's results."""


@dataclass(frozen=True, eq=False)
class CarDrivingSeries:
    """One car's driving over the run's window, one value per timestep, as read-only arrays."""

    #: Where the car is for most of the timestep: 1 at home, 2 at the workplace, 0 anywhere else, which includes driving.
    location_code: np.ndarray
    #: The distance the car drives in the timestep, in m.
    driven_distance_in_meter: np.ndarray

    @classmethod
    def of_frame(cls, frame: pd.DataFrame, number_of_timesteps: int, origin: str) -> "CarDrivingSeries":
        """Take the series out of the producer's frame, the same way for a cache hit and a fresh computation.

        Args:
            frame: the frame from the cache or from the producer.
            number_of_timesteps: the length the request asked for.
            origin: where the frame came from, the cache entry's path or the producer, named in an error.

        Returns:
            CarDrivingSeries: the series.

        Raises:
            ValueError: if the frame does not have one row per timestep.
        """
        if len(frame) != number_of_timesteps:
            raise ValueError(f"The car's driving series from {origin} has {len(frame)} rows, but the run has {number_of_timesteps} timesteps.")
        location_code = np.array(frame[CarProfileInputs.LOCATION_COLUMN], dtype=int)
        driven_distance_in_meter = np.array(frame[CarProfileInputs.DISTANCE_COLUMN], dtype=float)
        location_code.setflags(write=False)
        driven_distance_in_meter.setflags(write=False)
        return cls(location_code=location_code, driven_distance_in_meter=driven_distance_in_meter)

    def to_frame(self) -> pd.DataFrame:
        """Return the location and distance series as the producer's frame, to write into a CSV cache entry."""
        return pd.DataFrame(
            {
                CarProfileInputs.LOCATION_COLUMN: self.location_code,
                CarProfileInputs.DISTANCE_COLUMN: self.driven_distance_in_meter,
            }
        )


class CarDrivingStep:
    """The functions of the step ``CAR_DRIVING_SERIES``, which :class:`CarDrivingConfig` declares."""

    @staticmethod
    def occupancy_name_of(config: Any) -> Optional[str]:
        """Return the name of the occupancy whose results the step reads, or ``None`` for the only one there is.

        Args:
            config: the configuration, as the phase's unsized view.
        """
        name: Optional[str] = config.occupancy_name
        return name

    @classmethod
    def requests_of(
        cls, config: Any, simulation_parameters: SimulationParameters, upstream: Mapping[PreparedKind, Tuple[PreparedResult, ...]]
    ) -> List[CarProfileInputs]:
        """Return the request of a car: the producer's single argument, with the car's record as payload.

        Args:
            config: the configuration, as the phase's unsized view.
            simulation_parameters: the run's parameters, for its window and timestep.
            upstream: the occupancy's results, one per household in the order of its list.

        Returns:
            One request.

        Raises:
            CarNotFoundError: if the occupancy's households do not hold exactly the car named (:meth:`car_of`).
            ValueError: if the run's timestep is not a whole number of minutes.
        """
        household_results = upstream[PreparedKind.LPG_HOUSEHOLD_RESULT]
        car = cls.car_of(config, [prepared.result.cars for prepared in household_results])
        household = household_results[config.household_position - 1]
        return [
            CarProfileInputs(
                lpg_result_key=household.key,
                car_name=car.car_name,
                profile_start=household.result.start_time,
                seconds_per_timestep=simulation_parameters.seconds_per_timestep,
                timesteps=simulation_parameters.timesteps,
                window_start=simulation_parameters.start_date.isoformat(),
                location_code_per_minute=car.location_code_per_minute,
                driven_distance_per_minute_in_meter=car.driven_distance_per_minute_in_meter,
            )
        ]

    @staticmethod
    def car_of(config: Any, cars_of_the_households: Sequence[Sequence[LpgCarRecord]]) -> LpgCarRecord:
        """Return the record of the car a configuration names.

        The household is identified by its position in the occupancy's list, because two households may have the same name;
        the car by its name in that household. Example: ``household_position=2`` and ``car_name="Car 2, ..."`` name the
        second household's ``Car 2``, also beside a first household of the same type with a car of the same name.

        Args:
            config: the configuration: its occupancy, the household's position and the car's name.
            cars_of_the_households: the cars of each household, in the order of the occupancy's list.

        Returns:
            LpgCarRecord: the car.

        Raises:
            CarNotFoundError: if the occupancy has no household at that position, or the household no car or several of
                that name. The message names the cars there are.
        """
        households = len(cars_of_the_households)
        occupancy = config.occupancy_name or "the only occupancy"
        if not 1 <= config.household_position <= households:
            raise CarNotFoundError(
                f"{config.component_id.key} names household {config.household_position} of {occupancy}, which has {households} "
                "household(s), counted from 1."
            )
        cars = cars_of_the_households[config.household_position - 1]
        named = [car for car in cars if car.car_name == config.car_name]
        if len(named) != 1:
            present = ", ".join(f"'{car.car_name}'" for car in cars) or (
                "none; only a household the LoadProfileGenerator computes with a transportation device set that holds a car has one"
            )
            raise CarNotFoundError(
                f"{config.component_id.key} names the car '{config.car_name}' of household {config.household_position} of "
                f"{occupancy}, which has {'no car' if not named else f'{len(named)} cars'} of that name. Its cars: {present}."
            )
        car: LpgCarRecord = named[0]
        return car

    @classmethod
    def produce_missing(
        cls, requests: Sequence[CarProfileInputs], simulation_parameters: SimulationParameters
    ) -> Iterator[CarDrivingSeries]:
        """Yield the computed driving series for each request missing from the disk cache, one by one.

        Args:
            requests: the requests missing from the shared disk cache.
            simulation_parameters: unused; the requests carry every input the producer reads.

        Yields:
            CarDrivingSeries: one result per request, in their order.
        """
        del simulation_parameters
        for request in requests:
            yield cls.series_of(request)

    @staticmethod
    def series_of(request: CarProfileInputs) -> CarDrivingSeries:
        """Compute the driving series of one request via the car profile producer.

        Args:
            request: the request.

        Returns:
            CarDrivingSeries: the computed series.
        """
        frame = produce_car_profile(request)
        return CarDrivingSeries.of_frame(frame, request.timesteps, "the car's producer")

    @staticmethod
    def read_entry(path: str, request: CarProfileInputs) -> CarDrivingSeries:
        """Read one car driving series from a validated CSV cache entry.

        Args:
            path: the cache entry's file path.
            request: the request, for the expected timestep count.

        Returns:
            CarDrivingSeries: the series read from disk.
        """
        # pandas gives back the very float that was written, since its version 3.1.
        return CarDrivingSeries.of_frame(pd.read_csv(path), request.timesteps, path)

    @staticmethod
    def write_entry(path: str, series: CarDrivingSeries) -> None:
        """Write one car driving series to ``path`` as CSV for the shared disk cache.

        Args:
            path: the temporary file path provided by the shared disk cache.
            series: the computed series.
        """
        series.to_frame().to_csv(path, index=False)


@dataclass_json
@dataclass
class CarDrivingConfig(ConfigBase):
    """Which car of which household a :class:`CarDriving` publishes.

    Example in an energy-system file, the second car of the only household of ``Occupancy``::

        CarDriving_2:
          class: hisim.components.car_driving.CarDriving
          config:
            car_name: Car 2, 22kW Charging Power, avg. Speed 30 km/h
            occupancy_name: Occupancy
            household_position: 1
    """

    MAIN_CLASS = "hisim.components.car_driving.CarDriving"

    component_id: ComponentID
    #: The car's name as the LoadProfileGenerator writes it, e.g. ``Car 2, 22kW Charging Power, avg. Speed 30 km/h``. A name
    #: the household does not have is refused with a list of those it has.
    car_name: str
    #: The component name of the occupancy whose household the car belongs to, with its path where it has one. It may be
    #: left out where the calculation has only one occupancy; with several, a car that names none is refused.
    occupancy_name: Optional[str] = None
    #: The household's position in the occupancy's list of households, counted from 1; 1 for an occupancy of one household.
    household_position: int = 1

    #: The car's preparation step: its series, from the result of the household it names.
    PREPARATION_STEPS: ClassVar[Tuple[PreparationStep, ...]] = (
        PreparationStep(
            kind=PreparedKind.CAR_DRIVING_SERIES,
            reads=(PreparedKind.LPG_HOUSEHOLD_RESULT,),
            provider_name_of=CarDrivingStep.occupancy_name_of,
            requests_of=CarDrivingStep.requests_of,
            produce_missing=CarDrivingStep.produce_missing,
            key_module=generic_car_profile,
            read_entry=CarDrivingStep.read_entry,
            write_entry=CarDrivingStep.write_entry,
        ),
    )

    @constructor(note="one car of one household of one occupancy; the LoadProfileGenerator decides which cars there are")
    @classmethod
    def for_car(cls, name: str, car_name: str, occupancy_name: Optional[str] = None, household_position: int = 1) -> "CarDrivingConfig":
        """Return the configuration of one car's driving.

        It is a constructor and not a preset, because the cars are whatever the LoadProfileGenerator gives a household.

        Args:
            name: the component's name.
            car_name: the car's name as the LoadProfileGenerator writes it.
            occupancy_name: the component name of the occupancy; ``None`` where there is only one.
            household_position: the household's position in the occupancy's list, counted from 1.

        Returns:
            CarDrivingConfig: the configuration.
        """
        return cls(component_id=ComponentID(name=name), car_name=car_name, occupancy_name=occupancy_name, household_position=household_position)


class CarDriving(cp.DataSourceComponent):
    """Publishes where one car is and how far it drives, as the LoadProfileGenerator computed it for the car's household."""

    cost_relevance = CostRelevance.FREE_OF_COST

    #: Why this component declares no energy port; the balance lists it as exempt and never draws it
    #: (:attr:`hisim.component.Component.ENERGY_PORTS_EXEMPT_BECAUSE`).
    ENERGY_PORTS_EXEMPT_BECAUSE = "it publishes where the car is and how far it drives, no energy: the car books what it uses for it"

    #: A schedule and no device: nothing to buy or to run. It reports one KPI, the distance.
    MODELS_NO_DEVICE: ClassVar[bool] = True

    # Outputs
    CarLocation = "CarLocation"
    DrivenDistanceInMeter = "DrivenDistanceInMeter"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: CarDrivingConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Declares the two outputs.

        Args:
            my_simulation_parameters: the run's parameters.
            config: which car it is.
            my_display_config: the name under which the results show this component.
        """
        self.config = config
        super().__init__(
            name=self.get_component_name(),
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        #: The car's series, a reference to the calculation's prepared result. Set in :meth:`i_prepare_simulation`.
        self.series: CarDrivingSeries
        self.car_location_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.CarLocation,
            load_type=lt.LoadTypes.ANY,
            unit=lt.Units.ANY,
            output_description="Where the car is for most of the step: 1 at home, 2 at the workplace, 0 anywhere else, which includes driving.",
            aggregation=lt.OutputAggregation.NONE,
        )
        self.driven_distance_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.DrivenDistanceInMeter,
            load_type=lt.LoadTypes.ANY,
            unit=lt.Units.METER,
            output_description="The distance the car drives in the step, in m.",
        )

    def i_save_state(self) -> None:
        """Does nothing: the component has no state."""

    def i_restore_state(self) -> None:
        """Does nothing: the component has no state."""

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Checks nothing."""

    def i_prepare_simulation(self) -> None:
        """Looks the car's series up in the calculation's prepared series.

        Raises:
            SeriesNotPreparedError: if the configuration did not pass the preparation phase.
        """
        self.series = self.prepared_series.result_for(self.component_name, PreparedKind.CAR_DRIVING_SERIES)

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Publishes the car's location and the distance it drives in the step."""
        stsv.set_output_value(self.car_location_channel, self.series.location_code[timestep])
        stsv.set_output_value(self.driven_distance_channel, self.series.driven_distance_in_meter[timestep])

    def write_to_report(self) -> List[str]:
        """Writes the configuration to the report."""
        return self.config.get_string_dict()

    def get_component_kpi_entries(self, all_outputs: List, postprocessing_results: pd.DataFrame) -> List[KpiEntry]:
        """Returns the distance the car drives in the simulated period, in km."""
        return [
            KpiEntry(
                name="Distance driven",
                unit="km",
                value=round(sum(self.series.driven_distance_in_meter.tolist()) / 1000, 1),
                tag=KpiTagEnumClass.CAR,
                description=self.component_name,
            )
        ]
