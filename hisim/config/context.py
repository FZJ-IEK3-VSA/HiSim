"""The sizing context: the facts about the surrounding system that sizing laws read.

This module holds the two halves of the sizing-fact vocabulary, deliberately side by
side in one file:
:class:`SizingContext`, the frozen snapshot whose fields *are* the facts, and
:class:`Size`, the expression terms over exactly those fields. Keeping them together is
what makes the single-registry invariant — one term per fact, no drift — reviewable at
a glance; ``tests/test_sizing.py`` asserts it mechanically.

Per the ``hisim.config`` layering rule the module imports nothing from the rest of
HiSim at module level. This module carries one of the package's two sanctioned
exceptions (the other being ``hisim.log``, see the package ``__init__``):
:meth:`SizingContext.for_building` imports the building package inside the method
body — the building physics is what turns a ``BuildingConfig`` into sizing facts, and
the building package necessarily imports ``ConfigBase`` from this package, so a
module-level import here would close the cycle.

A fact whose *type* comes from outside the package — ``heat_distribution_system_type``
from ``hisim.components``, ``energy_carrier`` and ``generator_design_supply_class`` from
``hisim.loadtypes`` — is annotated as a string and its type imported under
``TYPE_CHECKING`` only. Nothing is imported at runtime, so the layering rule holds
exactly as it does for a purely numeric fact, while type checkers and readers still see
what the fact is. ``hisim.loadtypes`` is no
exception to the rule: it sits above this package and is treated like any other module
of the rest of HiSim.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Optional, Tuple, Union

from hisim.config.laws import ConfigSizingError, _FactTerm

#: A numeric fact: one provider's value, or the tuple of every provider's for a consumer whose law
#: reads it many-fold (``Sum(Many(...))``, ``assemblies_spec.md`` §6); :meth:`SizingContext.one`
#: reads it once and refuses the tuple.
FactValue = Optional[Union[float, Tuple[float, ...]]]

if TYPE_CHECKING:
    from hisim.components.building.config import BuildingConfig
    from hisim.components.heating_curve import HeatDistributionSystemType
    from hisim.loadtypes import DesignSupplyClass, InstallationLocation, LoadTypes
    from hisim.sim_repository import SimRepository


@dataclass(frozen=True)
class SizingContext:
    """The facts about the surrounding system that sizing laws may read.

    A small frozen snapshot, scope-resolved: today per building via
    :meth:`for_building`, later per unit/apartment via a ``for_unit`` constructor —
    components never slice building structure themselves. All fields are optional; a law
    reading an absent fact fails precisely, naming field and fact. Facts that derive
    from *sibling components* rather than the building (a boiler controller's power
    band) are added by the setup via :meth:`with_facts`.
    """

    heating_load_in_watt: FactValue = None
    heating_reference_temperature_in_celsius: FactValue = None
    number_of_apartments: FactValue = None
    conditioned_floor_area_in_m2: FactValue = None
    water_mass_flow_rate_in_kg_per_second: FactValue = None
    #: The emitters' rating at their design point, in W: the heat the radiators or the floor heating give the room at
    #: the emitter type's design supply and return temperatures and a 20 °C room. The heat-distribution controller
    #: contributes it; the distribution system and the heating curve read it.
    emitter_design_load_in_watt: FactValue = None
    heat_distribution_system_type: Optional["HeatDistributionSystemType"] = None
    #: The supply temperature of the emitters' design point, in °C: the water's temperature on the design day at a
    #: 20 °C room, by the emitter type and the generator's design-supply class (70 °C for radiators under a boiler,
    #: 55 °C under a heat pump). The heat-distribution controller contributes it; the heating curve and the
    #: distribution system read it.
    emitter_design_supply_temperature_in_celsius: FactValue = None
    #: The return temperature of the emitters' design point, in °C (55 °C for radiators under a boiler, 45 °C under a
    #: heat pump). The heat-distribution controller contributes it beside the supply.
    emitter_design_return_temperature_in_celsius: FactValue = None
    #: Whether the heat distribution controller may open the circuit's valve for cooling; the distribution system
    #: refuses a cooling command when it is false.
    heat_distribution_cooling_enabled: Optional[bool] = None
    number_of_residents: FactValue = None
    #: The household's yearly electricity consumption, in kWh: the sum of the configured occupancy's own load profile
    #: over the whole calendar year the run simulates, even when the run's window is shorter. It is appliances and
    #: lighting as the LoadProfileGenerator profile states them, without electric heating, domestic hot water or a car.
    #: The occupancy contributes it, and only when some law reads it, because computing it loads the profile.
    household_electricity_consumption_in_kwh_per_year: FactValue = None
    maximal_thermal_power_in_watt: FactValue = None
    minimal_thermal_power_in_watt: FactValue = None
    set_heating_temperature_in_celsius: FactValue = None
    set_cooling_temperature_in_celsius: FactValue = None
    roof_area_in_m2: FactValue = None
    pv_peak_power_in_watt: FactValue = None
    #: The heat a water store takes per kelvin it warms, its water mass times water's specific heat, in J/K. The
    #: space-heating buffer contributes it; the heat pump's space-heating controller reads it to estimate how often
    #: the machine cycles on the buffer's hysteresis band where a step is longer than a cycle.
    storage_heat_capacity_in_joule_per_kelvin: FactValue = None
    #: The shortest run a heat generator keeps once it started, in s, its device protection; 0 for none.
    minimum_running_time_in_seconds: FactValue = None
    #: The shortest pause a heat generator keeps once it stopped, in s, its device protection; 0 for none.
    minimum_idle_time_in_seconds: FactValue = None
    #: The supply temperatures the space-heating generator is built for, ``CONVENTIONAL`` for a boiler or district
    #: heating and ``LOW_TEMPERATURE`` for a heat pump: the column of the emitters' design point table. The generator's
    #: config contributes it; the heat-distribution controller reads it.
    generator_design_supply_class: Optional["DesignSupplyClass"] = None
    #: Where the building's technical room is, the heated zone or an unheated space: the place every device stands
    #: unless its own configuration names another one. The building derives it from its TABULA row's cellar code.
    technical_room_location: Optional["InstallationLocation"] = None

    # Fuel facts of the heat generator, for the meters that account its consumption. The
    # carrier is the generator's own field; the two constants derive from it and from the
    # boiler type, and are ``None`` for a carrier that burns nothing (district heating).
    energy_carrier: Optional["LoadTypes"] = None
    heating_value_of_fuel_in_kwh_per_liter: Optional[float] = None
    fuel_density_in_kg_per_m3: Optional[float] = None

    # Identity facts. A component whose cached result depends on another component (PV on the
    # weather, the car on the occupancy) declares that component's identity as a sized field; the
    # other component contributes it here. The cache key hashes the whole config, so it then
    # includes which upstream the result was computed with. See ``roadmap/pylpg_flakiness.md`` F7.
    weather_identity: Optional[str] = None
    occupancy_identity: Optional[str] = None

    #: The calendar year the run simulates, which a contribution that sums a time-series profile reads. No component
    #: provides it: the sizing step of an energy-system run seeds it from the run's simulation parameters, and a Python
    #: setup passes ``SizingContext(simulation_year=my_simulation_parameters.year)``. Sizing without a run (``hisim
    #: energy-system facts``, a recorded twin configured on its own) has no year, so a fact computed from it is refused
    #: there as provided by nobody, naming this fact, and is computed when the system is run.
    simulation_year: Optional[int] = None

    #: The facts only a run knows and seeds into the sizing (``SizingContext(simulation_year=...)``): no component
    #: provides them, so no ``sizing_sources`` line can name a provider for them and the schema offers none, a refusal
    #: for want of one names the run as the remedy, and a seeded one nobody reads is not reported as unread.
    RUN_SEEDED_FACTS: ClassVar[Tuple[str, ...]] = ("simulation_year",)

    def one(self, fact: str) -> Any:
        """The value of a fact read from one provider.

        Raises:
            ConfigSizingError: If the context carries the providers' values of a many read for the
                fact, which only its sum, ``Sum(Many(...))``, reads.
        """
        value = getattr(self, fact)
        if isinstance(value, tuple):
            raise ConfigSizingError(
                f"'{fact}' is read from one provider here, but the context carries the many read {value!r} of it; "
                "a many read is read by its sum, Sum(Many(...))"
            )
        return value

    def with_facts(self, **facts: Any) -> "SizingContext":
        """Returns a copy of this context with the given facts added or replaced.

        This is how a setup enriches the building-derived context with facts only it
        knows — typically values derived from sibling components, like the power band of
        the boiler a controller belongs to.
        """
        return dataclasses.replace(self, **facts)

    @classmethod
    def for_building(cls, building_config: "BuildingConfig") -> "SizingContext":
        """Derives the building-scope facts from a building configuration.

        Runs the TABULA/EPISCOPE lookup (``BuildingInformation``) exactly once and
        snapshots the derived quantities, so no sizing law ever triggers hidden file I/O
        and no setup recomputes the heating load per component. The import is local
        because this module must not import components at module level (see the module
        docstring); it is the one sanctioned exception to the package's layering rule.

        The outside design temperature is not among the facts returned: it is a property of
        the place and ``WeatherConfig`` contributes it, the building itself being one of its
        readers (D-21). A caller that needs it in the same context adds it with
        :meth:`with_facts`, taking the number from the weather.

        Args:
            building_config: The building whose derived facts the returned context carries.

        Returns:
            A context with the building-derived facts filled in.
        """
        from hisim.components.building.information import (  # pylint: disable=import-outside-toplevel
            BuildingInformation,
        )

        information = BuildingInformation(config=building_config)
        return cls(
            heating_load_in_watt=information.max_thermal_building_demand_in_watt,
            number_of_apartments=information.number_of_apartments,
            conditioned_floor_area_in_m2=information.scaled_conditioned_floor_area_in_m2,
            set_heating_temperature_in_celsius=building_config.set_heating_temperature_in_celsius,
            set_cooling_temperature_in_celsius=building_config.set_cooling_temperature_in_celsius,
        )


@dataclass(frozen=True)
class ContributionContext(SizingContext):
    """What a contribution computes from: the facts it reads, and the store of the run it sizes, if any.

    The engine hands every contribution (``FactContribution.compute``) this view rather than a bare
    :class:`SizingContext`. Its facts are the ones the contribution declares it reads; the repository is not a fact,
    so no law reads it and no ``sizing_sources`` line names it. It is the run's ``SimRepository``, which the run
    creates before its sizing and later hands to the simulator, so a contribution that loads something costly can
    leave it there for the component that loads the same thing in the run. Example: the occupancy's yearly
    electricity loads the household's minute profile and stores it, and the run's occupancy takes it from there
    instead of parsing its files again. Sizing without a run, and a Python setup that seeds no repository, give
    ``None``, and a contribution then only computes.
    """

    #: The run's repository, or ``None`` when no run is being sized.
    simulation_repository: Optional["SimRepository"] = None


class Size:
    """Expression terms over the :class:`SizingContext` facts, exactly one per field.

    Terms keep the full field name including its unit — ``Size.HEATING_LOAD_IN_WATT`` —
    matching the repository's unit-explicit naming convention. The one-term-per-field
    invariant (one shared fact vocabulary, so terms and facts cannot drift apart) is
    enforced by ``tests/test_sizing.py``
    rather than by dynamic class construction, so type checkers see every term.
    """

    HEATING_LOAD_IN_WATT: ClassVar[_FactTerm] = _FactTerm("heating_load_in_watt")
    HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS: ClassVar[_FactTerm] = _FactTerm(
        "heating_reference_temperature_in_celsius")
    NUMBER_OF_APARTMENTS: ClassVar[_FactTerm] = _FactTerm("number_of_apartments")
    CONDITIONED_FLOOR_AREA_IN_M2: ClassVar[_FactTerm] = _FactTerm("conditioned_floor_area_in_m2")
    WATER_MASS_FLOW_RATE_IN_KG_PER_SECOND: ClassVar[_FactTerm] = _FactTerm(
        "water_mass_flow_rate_in_kg_per_second")
    EMITTER_DESIGN_LOAD_IN_WATT: ClassVar[_FactTerm] = _FactTerm("emitter_design_load_in_watt")
    HEAT_DISTRIBUTION_SYSTEM_TYPE: ClassVar[_FactTerm] = _FactTerm("heat_distribution_system_type")
    EMITTER_DESIGN_SUPPLY_TEMPERATURE_IN_CELSIUS: ClassVar[_FactTerm] = _FactTerm(
        "emitter_design_supply_temperature_in_celsius")
    EMITTER_DESIGN_RETURN_TEMPERATURE_IN_CELSIUS: ClassVar[_FactTerm] = _FactTerm(
        "emitter_design_return_temperature_in_celsius")
    HEAT_DISTRIBUTION_COOLING_ENABLED: ClassVar[_FactTerm] = _FactTerm("heat_distribution_cooling_enabled")
    NUMBER_OF_RESIDENTS: ClassVar[_FactTerm] = _FactTerm("number_of_residents")
    HOUSEHOLD_ELECTRICITY_CONSUMPTION_IN_KWH_PER_YEAR: ClassVar[_FactTerm] = _FactTerm(
        "household_electricity_consumption_in_kwh_per_year")
    MAXIMAL_THERMAL_POWER_IN_WATT: ClassVar[_FactTerm] = _FactTerm("maximal_thermal_power_in_watt")
    MINIMAL_THERMAL_POWER_IN_WATT: ClassVar[_FactTerm] = _FactTerm("minimal_thermal_power_in_watt")
    SET_HEATING_TEMPERATURE_IN_CELSIUS: ClassVar[_FactTerm] = _FactTerm("set_heating_temperature_in_celsius")
    SET_COOLING_TEMPERATURE_IN_CELSIUS: ClassVar[_FactTerm] = _FactTerm("set_cooling_temperature_in_celsius")
    ROOF_AREA_IN_M2: ClassVar[_FactTerm] = _FactTerm("roof_area_in_m2")
    PV_PEAK_POWER_IN_WATT: ClassVar[_FactTerm] = _FactTerm("pv_peak_power_in_watt")
    STORAGE_HEAT_CAPACITY_IN_JOULE_PER_KELVIN: ClassVar[_FactTerm] = _FactTerm(
        "storage_heat_capacity_in_joule_per_kelvin")
    MINIMUM_RUNNING_TIME_IN_SECONDS: ClassVar[_FactTerm] = _FactTerm("minimum_running_time_in_seconds")
    MINIMUM_IDLE_TIME_IN_SECONDS: ClassVar[_FactTerm] = _FactTerm("minimum_idle_time_in_seconds")
    GENERATOR_DESIGN_SUPPLY_CLASS: ClassVar[_FactTerm] = _FactTerm("generator_design_supply_class")
    TECHNICAL_ROOM_LOCATION: ClassVar[_FactTerm] = _FactTerm("technical_room_location")
    ENERGY_CARRIER: ClassVar[_FactTerm] = _FactTerm("energy_carrier")
    HEATING_VALUE_OF_FUEL_IN_KWH_PER_LITER: ClassVar[_FactTerm] = _FactTerm(
        "heating_value_of_fuel_in_kwh_per_liter")
    FUEL_DENSITY_IN_KG_PER_M3: ClassVar[_FactTerm] = _FactTerm("fuel_density_in_kg_per_m3")
    WEATHER_IDENTITY: ClassVar[_FactTerm] = _FactTerm("weather_identity")
    OCCUPANCY_IDENTITY: ClassVar[_FactTerm] = _FactTerm("occupancy_identity")
    SIMULATION_YEAR: ClassVar[_FactTerm] = _FactTerm("simulation_year")
