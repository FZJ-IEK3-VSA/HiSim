""" Enum classes to help against string constants.

Guidelines for enum classes:
    1. Write members names extensively, with no abbreviation, i.e., 'Watt' instead of 'W'.
    2. Attributes should follow the International System of Units (SI)
       [https://en.wikipedia.org/wiki/International_System_of_Units], i.e., for power the attribute is 'W'.
    3. Do not use multipliers such as 'Kilowatt'.

    Exceptions to this rule are: 'Kilometer', 'Kilogram'.
    In case of an exception, the simple form should be avoided altogether, e.g., given the 'Kilometer'
    is a Unit, then 'Meter' should not be used.

"""
from __future__ import annotations

import enum
import typing
from typing import ClassVar


@enum.unique
class Locations(str, enum.Enum):

    """To parse locations for climate data."""

    AACHEN = "Aachen"
    MADRID = "Madrid"
    FR = "FR"


@enum.unique
class ChargingLocations(str, enum.Enum):

    """To parse locations for EV Charging."""

    AT_HOME = "AtHome"
    AT_WORK = "AtWork"


@enum.unique
class HeatingMode(enum.Enum):
    """Heating mode of the district heating component."""

    OFF = 0
    SPACE_HEATING = 1
    DOMESTIC_HOT_WATER = 2
    SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL = 3


@enum.unique
class HeatDistributionSystemType(str, enum.Enum):
    """Set Heating System Types.

    Every member carries its own name as its value so that a serialized
    configuration names the heating system explicitly instead of encoding it as
    an integer. Only member identity is meaningful; no ordinal is used anywhere.
    """

    RADIATOR = "RADIATOR"
    FLOORHEATING = "FLOORHEATING"
    LOW_TEMPERATURE_RADIATOR = "LOW_TEMPERATURE_RADIATOR"


@enum.unique
class OccupancyProfiles(str, enum.Enum):

    """To parse LPG predefined household strings."""

    CHR01 = "CHR01 Couple both at Work"


class BuildingCodes(str, enum.Enum):
    # TODO: Discussed DN & JG: don't use enums for building types. Raise exception in building component if code doesn't exist.

    """To parse predefined house types from tabula."""

    DE_N_SFH_05_GEN_REEX_001_002 = "DE.N.SFH.05.Gen.ReEx.001.002"


@enum.unique
class DisplayNames(str, enum.Enum):

    """For the sankey plotting."""

    ELECTRICITY_OUTPUT = "ElectricityOutput"
    ELECTRICITY_INPUT = "ElectricityInput"


@enum.unique
class Termination(str, enum.Enum):

    """For the simulation status of modular household."""

    SUCCESSFUL = "Sucessful"
    INVESTMENT_EXCEEDED = "InvestmentExceeded"


@enum.unique
class LoadTypes(str, enum.Enum):

    """Load type named constants so that they are the same everywhere and no typos happen.

    The members mix three orthogonal ideas - physical quantities (TEMPERATURE, PRESSURE),
    media/substances (WARM_WATER, GAS, GREEN_HYDROGEN) and energy domains (ELECTRICITY,
    HEATING) - so without a rule, two authors will label the same port differently and the
    load-type check in ``component_wrapper.connect_inputs`` will reject their wiring.
    Choose the load type of a port by the first matching rule:

    1. **Temperature signals** (unit CELSIUS or KELVIN): always ``TEMPERATURE``, regardless
       of the medium. Consumers of a temperature care about the quantity; the medium is
       evident from the port name, and the dimension lives in the unit.
    2. **Flow rates** (KG_PER_SEC, LITER, ...): the **medium** being transported -
       ``WARM_WATER`` for heating and DHW water loops, ``WATER`` for cold, feed or brine
       water, ``GAS``/``OIL``/``GREEN_HYDROGEN``/``OXYGEN``/``AIR`` for the respective
       fluids. There is deliberately no generic mass-flow quantity type; the dimension is
       already expressed by the unit. Every loop that attaches to one of the water storages
       or to the heat distribution system - including the solar-thermal collector loop - is
       ``WARM_WATER``, while ``WATER`` is reserved for heat-pump source-side circuits
       (brine, ground, air) and for cold or feed water.
    3. **Power and energy** (WATT, WATT_HOUR, ...): the **energy domain** - ``ELECTRICITY``,
       ``HEATING`` for space heat, ``WARM_WATER`` for DHW heat - or the **fuel carrier**
       when the value represents fuel consumption (the generic boiler's energy-demand
       outputs carry ``config.energy_carrier``, so a gas boiler reports GAS and an oil
       boiler OIL).
    4. **Control and state signals** without a physical flow: ``ANY`` for counters,
       accumulators and continuous internal states (cycle counts, states of charge,
       modulation degrees), which connects to any counterpart without triggering the
       load-type check; ``ON_OFF`` where the signal genuinely is a binary on/off flag and
       ``ACTIVATION`` where it is an activation or mode command. For the latter two the
       resulting constraint on the wiring is intended: only another on/off respectively
       activation port may be connected.
    """

    ANY = "Any"

    ELECTRICITY = "Electricity"
    IRRADIANCE = "Irradiance"
    SPEED = "Speed"
    HEATING = "Heating"
    COOLING = "Cooling"

    TEMPERATURE = "Temperature"
    PRESSURE = "Pressure"
    # The relative humidity of air, in percent; a physical quantity like the two above
    HUMIDITY = "Humidity"
    TIME = "Time"
    PRICE = "Price"
    # Substance
    GAS = "Gas"
    AIR = "Air"
    GREEN_HYDROGEN = "Green Hydrogen"
    OXYGEN = "Oxygen"
    WATER = "Water"
    WARM_WATER = "WarmWater"
    DIESEL = "Diesel"
    OIL = "Oil"
    PELLETS = "Pellets"
    WOOD_CHIPS = "WoodChips"
    DISTRICTHEATING = "DistrictHeating"

    # Controllers:
    ON_OFF = "OnOff"  # encoding: 0 means off and 1 means on
    ACTIVATION = "Activation"


@enum.unique
class CalorificBasis(str, enum.Enum):
    """The calorific value an amount of fuel energy is stated on: the gross (GCV) or the net (NCV) calorific value.

    The gross calorific value (GCV, Brennwert, Hs) counts the heat the water vapour of the flue gas gives off when it
    condenses; the net calorific value (NCV, Heizwert, Hi) does not. One cubic metre of natural gas is 11.06 kWh on the
    GCV and 9.97 kWh on the NCV (``PhysicsConfig``), so a kWh of fuel is a quantity only once its basis is named. The
    same boiler likewise has a higher efficiency on the NCV than on the GCV, by the fuel's ratio GCV/NCV; Ecodesign
    product fiches state the GCV, IWU 2002 and most German test reports the NCV.
    """

    GROSS = "GROSS"
    NET = "NET"

    @classmethod
    def reported_for(cls, fuel: LoadTypes) -> "CalorificBasis":
        """Return the basis HiSim reports a fuel's energy on: in the meters, the KPIs, the CO2 and the fuel costs.

        Every fuel has one basis, the one its price and emission factor are stated on (owner decision of 2026-11-13,
        bead hisim-boiler-fuel-one-basis-b7e2). Each fuel row of the cost database (``hisim/cost_database``) declares
        its ``calorific_basis``, and the database refuses a row that declares another basis than this one. A boiler
        converts the fuel it burns to this basis, so a condensing and a conventional boiler of the same fuel report
        energy in proportion to the fuel they burn.

        - Natural gas and hydrogen: GCV. Gas is billed per kWh of GCV (DVGW G 685, "Gasabrechnung": the volume times
          the Zustandszahl times the billing Brennwert), and the Ecodesign seasonal efficiency of Regulation (EU)
          813/2013 is stated on the GCV. Hydrogen follows gas.
        - Heating oil, pellets, wood chips and diesel: NCV. The cost database's rows of these fuels are published
          quotes per litre or tonne, converted to kWh with a net calorific value: 9.82167 kWh/l for heating oil
          (35.358 MJ/l, ``PhysicsConfig``), 5000 kWh/t for pellets (18 MJ/kg, "Heizwert Hi", ``PhysicsConfig``),
          4333.3 kWh/t for wood chips (15.6 GJ/t, the UBA's lower heating value) and 9.8 kWh/l for diesel
          (``PhysicsConfig``), with which ``generic_car`` books its diesel.

        Args:
            fuel: The fuel.

        Returns:
            The basis of every kWh of that fuel HiSim reports.

        Raises:
            ValueError: If ``fuel`` is no fuel: electricity, district heating and water have no calorific basis.
        """
        reported_bases = {
            LoadTypes.GAS: cls.GROSS,
            LoadTypes.GREEN_HYDROGEN: cls.GROSS,
            LoadTypes.OIL: cls.NET,
            LoadTypes.PELLETS: cls.NET,
            LoadTypes.WOOD_CHIPS: cls.NET,
            LoadTypes.DIESEL: cls.NET,
        }
        if fuel not in reported_bases:
            fuels = ", ".join(load_type.value for load_type in reported_bases)
            raise ValueError(f"{fuel.value} is no fuel and has no calorific basis; the fuels are {fuels}.")
        return reported_bases[fuel]


@enum.unique
class Units(str, enum.Enum):

    """Unit Constants."""

    # Unphysical
    ANY = "-"
    # A percentage from 0 to 100; a share from 0 to 1 is a FRACTION
    PERCENT = "%"
    # A dimensionless share of a whole, such as a part-load ratio from 0 to 1, or from -1 to 1 where the sign is a direction,
    # as an air conditioner's signal is negative while it cools; aggregated as a mean, never summed
    FRACTION = "fraction"

    # Power
    WATT = "W"
    KILOWATT = "kW"
    KWH_PER_TIMESTEP = "kWh per timestep"

    # Power per area
    WATT_PER_METER = "W per meter"
    WATT_PER_SQUARE_METER = "W per square meter"
    WATT_PER_SQUARE_METER_PER_KELVIN = "W per square meter per kelvin"
    WATT_HOUR_PER_SQUARE_METER = "Wh per square meter"

    # Speed
    METER_PER_SECOND = "m/s"

    # Distance
    METER = "m"

    # Area
    SQUARE_METER = "m2"

    # Energy
    WATT_HOUR = "Wh"
    KWH = "kWh"
    JOULE = "J"
    KILOJOULE = "kJ"

    # Volume
    LITER = "L"
    CUBICMETERS = "m3"

    # Volume per time
    LITER_PER_TIMESTEP = "Liter per timestep"
    CUBICMETERS_PER_SECOND = "Cubic meters per second"

    # Mass
    KG = "kg"

    # Mass flow
    KG_PER_SEC = "kg/s"

    # Degrees
    CELSIUS = "°C"
    # Also the unit of a difference of two temperatures
    KELVIN = "K"

    # Degrees
    DEGREES = "Degrees"

    # Pressure
    BAR = "bar"
    PASCAL = "Pa"

    # Time
    SECONDS = "s"
    HOURS = "h"
    TIMESTEPS = "timesteps"
    YEARS = "years"

    # Cost
    EUR_PER_KWH = "Euros per kWh"
    EURO = "Euro"

    # Binary for controllers
    BINARY = "binary"


@enum.unique
class OutputAggregation(str, enum.Enum):
    """How the time steps of one output are combined into a monthly value and a run total.

    Every component output has one of these (``ComponentOutput.aggregation``). Post-processing
    reads it to form the monthly bar charts and result tables, the run
    totals and the values on the network chart. An output that declares nothing gets the rule of
    its unit (:meth:`of_unit`): a rate or a state such as W, °C or a fraction is averaged, an
    amount such as Wh is summed.

    The unit is not enough for every output, so a component declares the aggregation where the
    unit's rule is wrong:

    - a running total or a counter (``CumulativeConsumption`` in Wh, ``CounterOnOff``) is ``LAST``:
      its monthly value is its value at the end of the month, its run total the final value;
    - a stored energy (``ThermalEnergyInStorage`` in Wh) is ``MEAN``: the energy held on average;
    - an on/off flag (``HeatingSeason``, 0 or 1) is ``MEAN``: the share of the time it was on;
    - a state with more than two values (a controller mode such as -1 cooling, 0 off, 1 heating),
      a timer that restarts at every switch, or an angle of the sun is ``NONE``: no monthly
      value or run total of it means anything. Such an output gets no charts, and its cells in
      the aggregated tables are empty (NaN); the per-time-step exports still contain it;
    - a ratio of two powers, such as a COP or an efficiency, is ``RATIO``: it is 0 while the device
      stands still, so its mean says nothing, and it has no monthly value or run total either. The monthly
      table has the ratio of the energies instead, in a column of its own
      (:meth:`hisim.component.Component.energy_ratios`). The values of the steps do mean something, so
      such an output gets the charts of its steps, unless it never changes, but no monthly bars.

    The KPIs do not read these aggregations; they are computed from the time series.
    """

    #: The sum over the period, for amounts per time step such as an energy in Wh.
    SUM = "sum"
    #: The mean over the period, for rates and states such as a power in W or a temperature.
    MEAN = "mean"
    #: The value of the period's last time step, for running totals and counters.
    LAST = "last"
    #: No aggregate: a monthly value or run total of this output means nothing.
    NONE = "none"
    #: No aggregate, as for ``NONE``, but the values of the single steps are worth a chart: a COP or an efficiency.
    RATIO = "ratio"

    @property
    def has_aggregate(self) -> bool:
        """Return whether the steps combine into a monthly value and a run total; false for a mode and for a COP."""
        return self not in (OutputAggregation.NONE, OutputAggregation.RATIO)

    @classmethod
    def units_averaged_by_default(cls) -> frozenset[Units]:
        """Return the units whose outputs are averaged when they declare no aggregation.

        These are rates and states, which keep their unit when averaged: a power, a temperature,
        a pressure, a fraction. Every other unit (an energy, a volume, a mass, a cost) is summed
        to a total. Example: ``Units.WATT`` is in the set, ``Units.WATT_HOUR`` is not.

        Returns:
            The units averaged by default.
        """
        return frozenset(
            {
                Units.CELSIUS,
                Units.KELVIN,
                Units.ANY,
                Units.METER_PER_SECOND,
                Units.DEGREES,
                Units.WATT,
                Units.KILOWATT,
                Units.WATT_PER_SQUARE_METER,
                Units.WATT_PER_SQUARE_METER_PER_KELVIN,
                Units.KG_PER_SEC,
                Units.PERCENT,
                Units.FRACTION,
                Units.PASCAL,
            }
        )

    @classmethod
    def of_unit(cls, unit: typing.Any) -> "OutputAggregation":
        """Return the aggregation an output of this unit gets when it declares none.

        This is the rule post-processing applied to every output before outputs declared their
        aggregation, so an output that declares nothing is aggregated as before. Example:
        ``of_unit(Units.WATT)`` is ``MEAN``, ``of_unit(Units.WATT_HOUR)`` is ``SUM``.

        Args:
            unit: The output's unit, a :class:`Units` member or its string value.

        Returns:
            ``MEAN`` for the units in :meth:`units_averaged_by_default`, ``SUM`` for all others.
        """
        unit_value = unit.value if isinstance(unit, Units) else unit
        mean_unit_values = {mean_unit.value for mean_unit in cls.units_averaged_by_default()}
        return cls.MEAN if unit_value in mean_unit_values else cls.SUM


@enum.unique
class EnergyRole(str, enum.Enum):

    """What an energy port of a component is in that component's energy balance (hisim-energy-sankeys-9uoo.1).

    The balance a component closes is ``sum(CONSUMPTION) - sum(PRODUCTION) - sum(LOSS) - sum(STORED_CHANGE) = 0``
    over all its ports, per timestep. A port's value is read with its own sign: a negative ``CONSUMPTION``
    is energy leaving through that port, a negative ``STORED_CHANGE`` is energy the component
    gave up from its store.
    """

    #: Energy entering the component (a fuel burnt, heat received, ambient heat drawn).
    CONSUMPTION = "consumption"
    #: Useful energy leaving the component to another component or to a consumer.
    PRODUCTION = "production"
    #: Energy leaving the component unused, to the environment (a standby loss, a flue loss).
    LOSS = "loss"
    #: Increase of the energy the component holds during the step (negative when it discharges).
    STORED_CHANGE = "stored_change"


@enum.unique
class EnergyBalanceCarrier(str, enum.Enum):

    """The energy carrier an energy port carries, for the balance check and the Sankey (hisim-energy-sankeys-9uoo.1).

    Distinct from :class:`hisim.economics.carriers.EnergyCarrier`, which names what is *priced* at the
    system boundary: this one also names the heat inside the house. Heat is split by what it is used
    for, space heating, domestic hot water and cooling, and a water flow counts by the heat it
    carries, ``m c dT``, never by its mass. ``AMBIENT_HEAT`` and ``SOLAR`` are what the environment
    gives a heat pump or a collector; a port of either carrier is linked to the environment node of
    the same name. ``ROOM_HEAT`` is heat released into or lost from the heated zone: the carrier of
    the internal gains, of the building's losses and of its thermal mass, so that ``SPACE_HEATING_HEAT``
    stays the heat the heating system delivers up to the building (complete Sankey spec, Q-G).
    ``DRIVING`` is the energy a car's drive takes to move the car, whatever it runs on: an electric car
    turns the electricity of its battery into it, a diesel car its fuel. The losses of the motor or the engine are part
    of it; it leaves the system at the ``DRIVING`` environment node.
    ``VEHICLE_ELECTRICITY`` is the electricity a car battery gives its car's drive: it flows from one component
    straight into the other, past every meter, so it is a carrier of its own, which no meter reads and the KPIs do not
    count; the battery takes its charge as ``ELECTRICITY`` through the meter.
    ``VEHICLE_DIESEL`` is the diesel a diesel car buys at a filling station and burns while driving: bought off-site
    past every meter of the house, so it is a carrier of its own that no meter reads and whose ``CONSUMPTION`` port
    comes from the ``diesel supply`` boundary node, as every other diesel does.
    ``WIND_ELECTRICITY`` is the electricity a wind turbine that the run does not model delivers at its terminals, read
    from a series: like the sun of a PV system it enters at a boundary node, ``WIND_TURBINE``, which the port of the
    component that reads the series names, and it is a carrier of its own because no meter reads it; the component
    turns it into ``ELECTRICITY`` (owner decision of 2026-10-28 on bead hisim-component-physics-4g9.69).
    A port whose wiring names no peer takes its carrier's boundary default where one exists
    (:meth:`hisim.contracts.energy_ports.EnergyPort.default_boundary`); electricity and heat have none, and such a port is
    unlinked.
    """

    ELECTRICITY = "electricity"
    NATURAL_GAS = "natural_gas"
    HEATING_OIL = "heating_oil"
    PELLETS = "pellets"
    WOOD_CHIPS = "wood_chips"
    HYDROGEN = "hydrogen"
    DIESEL = "diesel"
    DISTRICT_HEAT = "district_heat"
    SPACE_HEATING_HEAT = "space_heating_heat"
    DOMESTIC_HOT_WATER_HEAT = "domestic_hot_water_heat"
    COOLING = "cooling"
    AMBIENT_HEAT = "ambient_heat"
    SOLAR = "solar"
    ROOM_HEAT = "room_heat"
    DRIVING = "driving"
    VEHICLE_ELECTRICITY = "vehicle_electricity"
    VEHICLE_DIESEL = "vehicle_diesel"
    WIND_ELECTRICITY = "wind_electricity"


@enum.unique
class StatisticRole(str, enum.Enum):
    """What an output represents for the statistics of ``balance_report.json``.

    A component tags an output with a :class:`hisim.contracts.energy_ports.StatisticTag` in
    :meth:`hisim.component.Component.add_output`. The report then derives runtimes, full-load hours, battery cycles
    and temperature ranges (:class:`hisim.postprocessing.energy_balance.statistics.StateStatistics`) without knowing
    any component class.
    """

    #: The heat a generator gives to its water, in W. A generator with an output per circuit tags each of them with
    #: its whole rating; the report adds them up.
    THERMAL_OUTPUT_POWER = "thermal_output_power"
    #: The AC power of an electricity generator, in W. The rating of a PV array is the peak power of its modules, a DC
    #: power, so behind an inverter smaller than the modules its peak stays below the rating.
    ELECTRIC_OUTPUT_POWER = "electric_output_power"
    #: A counter that grows by one with every start of a device.
    START_COUNTER = "start_counter"
    #: The temperature of a storage's water, in °C.
    STORAGE_TEMPERATURE = "storage_temperature"
    #: A battery's state of charge as a share of its capacity, between 0 and 1, not in percent.
    STATE_OF_CHARGE = "state_of_charge"
    #: The air temperature of a building, in °C.
    INDOOR_AIR_TEMPERATURE = "indoor_air_temperature"
    #: The air temperature outside, in °C.
    OUTDOOR_AIR_TEMPERATURE = "outdoor_air_temperature"
    #: The number of people at home.
    OCCUPANTS = "occupants"


@enum.unique
class InstallationLocation(str, enum.Enum):

    """Where a device stands: inside the building's heated zone, in an unheated space under its roof, or outdoors.

    The heated zone is the zone inside the building's thermal envelope, the one the building's 5R1C model simulates.
    An unheated space is an unheated cellar or utility room outside the envelope but under the house. Outdoors is
    outside the house altogether: a roof, a garage, a wall-mounted inverter. For example, a buffer tank in the cellar
    of a 1995 house with an unheated cellar stands in ``UNHEATED_SPACE``, the same tank in the utility room of a 2005
    house without a cellar in ``HEATED_ZONE``.

    The location decides the temperature a device's loss is computed against and where the loss goes: into the
    heated zone as an internal gain, or out of the house. The building's ``technical_room_location`` is one of the
    first two values; a device follows it unless its own configuration names another place. An energy-system file
    spells a member by its name (``HEATED_ZONE``), as it does every enum field, and the decoder also accepts the value
    (``heated_zone``).
    """

    HEATED_ZONE = "heated_zone"
    UNHEATED_SPACE = "unheated_space"
    OUTDOORS = "outdoors"

    @property
    def releases_into_heated_zone(self) -> bool:
        """Whether a device standing here releases its heat into the building's heated zone.

        True for ``HEATED_ZONE`` only. A device in an unheated space or outdoors loses its heat out of the house: the
        building counts an unheated cellar as outside its envelope, and nothing brings the heat back. A located device
        has two fixed outputs of the heat it releases, one into the heated zone and one lost out of the house; this
        property picks the one its location fills, and the other is 0 in every step.
        """
        return self is InstallationLocation.HEATED_ZONE


@enum.unique
class GasSupply(str, enum.Enum):

    """Where the gas a house burns comes from, which decides what its bill and its CO2 are.

    ``NETWORK`` is gas out of the public network, natural gas or hydrogen; ``LPG_TANK`` is liquefied petroleum gas out of
    a tank or cylinders at the house. The burner is simulated alike: a kilowatt hour of either gas gives the same heat.
    """

    NETWORK = "NETWORK"
    LPG_TANK = "LPG_TANK"


@enum.unique
class AirConditionerType(str, enum.Enum):

    """What kind of air conditioner with a refrigerant a unit is, which decides what it costs.

    ``SPLIT`` has one indoor unit, ``MULTI_SPLIT`` several on one outdoor unit, and ``VRF`` (variable refrigerant flow) many,
    each with its own share of the refrigerant. All three are simulated alike, as one unit that cools the whole house.
    """

    SPLIT = "SPLIT"
    MULTI_SPLIT = "MULTI_SPLIT"
    VRF = "VRF"


@enum.unique
class DesignSupplyClass(str, enum.Enum):

    """The supply temperatures a heat generator with a water circuit is built for, which set its emitters' design point.

    The class picks the column of the design point table (``EmitterDesign.for_type_and_class``): a ``CONVENTIONAL``
    generator -- a boiler, district heating, every generator with a water circuit that is no heat pump -- feeds
    radiators at 70/55 °C and low-temperature radiators at 55/45 °C; a ``LOW_TEMPERATURE`` generator, a heat pump
    (air-source, ground-source, hybrid), feeds them at 55/45 °C and 45/35 °C. Floor heating is 35/28 °C under both.
    For example, a gas boiler's config contributes ``CONVENTIONAL`` as the sizing fact
    ``generator_design_supply_class``, and the heat-distribution controller beside it sizes its radiators at 70/55 °C.

    The class is a property of the generator, published at configuration time, so the emitter circuit never learns
    which device feeds it. It has no unit: it is a class, not a temperature. Source: owner decisions D11 and D13 of
    2026-12-10 (``roadmap/emitters_and_room_temperature_spec.md``; SEAI DEAP heat-pump defaults; German practice).
    """

    CONVENTIONAL = "conventional"
    LOW_TEMPERATURE = "low_temperature"


@enum.unique
class EnvironmentNode(str, enum.Enum):

    """The boundary nodes of the balance and the Sankey: where energy comes from or goes to outside the house.

    A ``CONSUMPTION`` port of carrier ``AMBIENT_HEAT`` comes from ``AMBIENT_HEAT_SOURCE`` (the outside air or the
    ground a device takes heat from), a ``PRODUCTION`` port of it goes to ``AMBIENT_HEAT_SINK`` (the outside air a
    cooling device rejects heat to), and a ``CONSUMPTION`` port of carrier ``SOLAR`` comes from ``SOLAR`` (the sun). A
    ``LOSS`` port of carrier ``SOLAR`` goes to ``UNCONVERTED_SUNLIGHT`` (the sunlight a PV module or a collector takes
    in and does not convert) and every other ``LOSS`` port to ``HEAT_LOSS_TO_OUTDOORS`` (heat that leaves the house:
    the envelope's losses, a tank's standby loss in a cellar, a boiler's flue loss), chosen by the carrier (owner
    decision D-e of ``roadmap/device_location_spec.md``). A port that names its node itself goes there instead
    (:meth:`hisim.contracts.energy_ports.EnergyPort.default_boundary`). The source and the sink of ambient heat are two nodes, so
    the Sankey draws the one left and the other right (owner decision Q-M of
    ``roadmap/complete_energy_sankeys_spec.md``). ``HEAT_SOURCE`` is the fixed heat source of a ground collector
    (``SimpleHeatSource``), which its ports name (Q-O). ``GRID_IMPORT`` and ``GRID_EXPORT`` are where the
    electricity meter's published import comes from and its export goes to, which no port names
    (:meth:`hisim.contracts.energy_ports.MeteredExchange.import_node`). ``HOT_WATER_USE`` is the hot water drawn
    at the taps, ``RESIDENTS`` the residents' body heat, ``DRIVING`` the energy cars use to drive and ``WIND_TURBINE``
    the wind turbine a series stands for, whose electricity the component that reads the series takes (carrier
    ``WIND_ELECTRICITY``). The supply node of a bought carrier, such as
    "natural gas supply", is derived from its carrier and not listed here
    (:meth:`hisim.contracts.energy_ports.EnergyPort.supply_node_name`).
    """

    AMBIENT_HEAT_SOURCE = "ambient heat source"
    AMBIENT_HEAT_SINK = "ambient heat sink"
    HEAT_SOURCE = "heat source"
    SOLAR = "sun"
    UNCONVERTED_SUNLIGHT = "unconverted sunlight"
    HEAT_LOSS_TO_OUTDOORS = "heat loss to outdoors"
    GRID_IMPORT = "grid import"
    GRID_EXPORT = "grid export"
    HOT_WATER_USE = "hot water drawn at the taps"
    RESIDENTS = "residents' body heat"
    DRIVING = "driving"
    WIND_TURBINE = "wind turbine"


@enum.unique
class ComponentType(str, enum.Enum):

    """Component types for use in dynamic controllers."""

    PV = "PV"
    WINDTURBINE = "Windturbine"
    SMART_DEVICE = "SmartDevice"
    SURPLUS_CONTROLLER = "SurplusController"
    SURPLUS_CONTROLLER_DISTRICT = "SurplusControllerDistrict"
    PREDICTIVE_CONTROLLER = "PredictiveControllerforSmartDevices"
    HEAT_PUMP = "HeatPump"
    GAS_HEATER = "GasHeater"
    OIL_HEATER = "OilHeater"
    PELLET_HEATER = "PelletHeater"
    WOOD_CHIP_HEATER = "WoodChipHeater"
    HYDROGEN_HEATER = "HydrogenHeater"
    DISTRICT_HEATING = "DistrictHeating"
    BATTERY = "Battery"
    CAR_BATTERY = "CarBattery"
    CAR = "Car"
    FUEL_CELL = "FuelCell"
    ELECTROLYZER = "Electrolyzer"
    # The grid-side conversion stage in front of a DC load: the step-down transformer and the
    # rectifier are bought, rated and replaced as one unit, so they are one cost subject here.
    TRANSFORMER_AND_RECTIFIER = "TransformerAndRectifier"
    CHP = "CHP"
    H2_STORAGE = "H2Storage"
    ELECTRIC_VEHICLE = "ElectricVehicle"
    ELECTRIC_HEATER = "ElectricHeater"
    ELECTRIC_HEATING_SH = "ElectricBoilerSH"  # Electric heating for space heating
    ELECTRIC_HEATING_DHW = "ElectricBoilerDHW"  # Electric heating for domnestic hot water
    BOILER = "Boiler"
    BUFFER = "Buffer"
    THERMAL_ENERGY_STORAGE = "ThermalEnergyStorage"
    # The two water vessels of a household, told apart because the lifecycle cost engine's
    # existing-asset register matches by asset class: the space-heating buffer goes with the heat
    # generator, the domestic-hot-water cylinder with the hot-water supply, and a measure that
    # replaces one must not look like it replaced the other. THERMAL_ENERGY_STORAGE stays for
    # any vessel that is neither.
    SPACE_HEATING_STORAGE = "SpaceHeatingStorage"
    DOMESTIC_HOT_WATER_STORAGE = "DomesticHotWaterStorage"
    HEATERS: ClassVar = [HEAT_PUMP, GAS_HEATER]
    RESIDENTS = "Residents"
    BUILDINGS = "Buildings"
    SOLAR_THERMAL_SYSTEM = "SolarThermalSystem"
    ELECTRICITY_METER = "ElectricityMeter"
    GAS_METER = "GasMeter"
    ENERGY_MANAGEMENT_SYSTEM = "EnergyManagementSystem"
    HEAT_DISTRIBUTION_SYSTEM_FLOORHEATING = "Floorheating"
    HEAT_DISTRIBUTION_SYSTEM_RADIATOR = "Conventional Radiator"
    HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR = "Low Temperature Radiator"
    NO_HDS = "No HDS"

    # Building envelope measures (lifecycle cost engine, roadmap/cost_spec.md Q7). These are cost
    # subjects sized in m2 of the respective envelope element, the door in m2 of door
    # (VENTILATION_SYSTEM per unit); the building physics sees them only as changed U-values.
    # The taxonomy follows the renovation measure database, element by element: external wall,
    # roof, top floor ceiling, basement ceiling, basement walls, ground-contacting components,
    # windows (review round 3, PR 556).
    WALL_EXTERNAL_INSULATION = "WallExternalInsulation"
    WALL_INTERNAL_INSULATION = "WallInternalInsulation"
    ROOF_INSULATION_BETWEEN_JOISTS = "RoofInsulationBetweenJoists"
    ROOF_INSULATION_OVER_JOISTS = "RoofInsulationOverJoists"
    WARM_ROOF_INSULATION = "WarmRoofInsulation"
    TOP_CEILING_UPPER_INSULATION = "TopCeilingUpperInsulation"
    BASEMENT_CEILING_BOTTOM_INSULATION = "BasementCeilingBottomInsulation"
    BASEMENT_WALLS_INTERNAL_INSULATION = "BasementWallsInternalInsulation"
    GROUND_EXTERNAL_INSULATION = "GroundExternalInsulation"
    WINDOWS_TRIPLE_GLAZED = "WindowsTripleGlazed"
    EXTERIOR_DOOR = "ExteriorDoor"
    AIR_SEALING = "AirSealing"
    VENTILATION_SYSTEM = "VentilationSystem"

    # different heat_pump types
    HEAT_PUMP_BUILDING = "HeatPumpBuilding"  # Heatpump for heating the house
    HEAT_PUMP_DHW = "HeatPumpDHW"  # heatpump for heating domnestic hot water

    # The parts an economics-only measure buys (hisim/renovisor/economics_only_costs.py):
    # a facade finish and a roof covering, each in m2 of its element, and the add-ons priced beside them.
    FACADE_RENDER = "FacadeRender"
    FACADE_IMPERVIOUS_CLADDING = "FacadeImperviousCladding"
    FACADE_FACING_MASONRY = "FacadeFacingMasonry"
    VENTILATED_FACADE = "VentilatedFacade"
    FACADE_HYDROPHOBIC_COATING = "FacadeHydrophobicCoating"
    ROOF_COVERING_CONCRETE_TILES = "RoofCoveringConcreteTiles"
    ROOF_COVERING_CLAY_TILES = "RoofCoveringClayTiles"
    ROOF_COVERING_SLATE = "RoofCoveringSlate"
    ROOF_COVERING_METAL = "RoofCoveringMetal"
    ROOF_COVERING_BITUMEN_MEMBRANE = "RoofCoveringBitumenMembrane"
    GREEN_ROOF = "GreenRoof"
    ROOF_REFLECTIVE_PAINT = "RoofReflectivePaint"
    # The consumer unit (fuse box) together with the electrical installation behind it: one job, as the catalogue's
    # example says ("the consumer unit and the installation behind it have been renewed"), never the box alone.
    CONSUMER_UNIT = "ConsumerUnit"
    # Assessments and surveys: one flat amount each, bought once.
    HYGROTHERMAL_ASSESSMENT = "HygrothermalAssessment"
    MOULD_GROWTH_ASSESSMENT = "MouldGrowthAssessment"
    VENTILATION_CONCEPT = "VentilationConcept"
    WOODEN_BEAM_END_SURVEY = "WoodenBeamEndSurvey"
    AIRTIGHTNESS_TEST = "AirtightnessTest"
    OVERHEATING_RISK_ASSESSMENT = "OverheatingRiskAssessment"
    ELECTRICAL_GRID_CAPACITY_CHECK = "ElectricalGridCapacityCheck"
    # Ventilation systems other than heat recovery, which is VENTILATION_SYSTEM; one unit per dwelling.
    MECHANICAL_EXTRACT_VENTILATION = "MechanicalExtractVentilation"
    DEMAND_CONTROLLED_EXTRACT_VENTILATION = "DemandControlledExtractVentilation"
    INTERMITTENT_EXTRACT_VENTILATION = "IntermittentExtractVentilation"
    WINDOW_TRICKLE_VENTS = "WindowTrickleVents"
    PASSIVE_STACK_VENTILATION = "PassiveStackVentilation"
    DIY_AIR_LEAK_SEALING = "DiyAirLeakSealing"
    CHIMNEY_REMOVAL_COMPLETE = "ChimneyRemovalComplete"
    CHIMNEY_REMOVAL_INTERNAL = "ChimneyRemovalInternal"
    # Window shading, one class per type of system of the catalogue, in m2 of shaded window.
    SHADING_OUTSIDE_AUTOMATED_EXTERIOR = "ShadingOutsideAutomatedExterior"
    SHADING_OUTSIDE_AUTOMATED_IN_WALL = "ShadingOutsideAutomatedInWall"
    SHADING_OUTSIDE_AUTOMATED_IN_WALL_INSULATED = "ShadingOutsideAutomatedInWallInsulated"
    SHADING_OUTSIDE_MANUAL_EXTERIOR = "ShadingOutsideManualExterior"
    SHADING_OUTSIDE_MANUAL_IN_WALL = "ShadingOutsideManualInWall"
    SHADING_OUTSIDE_MANUAL_IN_WALL_INSULATED = "ShadingOutsideManualInWallInsulated"
    SHADING_INSIDE_PERMANENT = "ShadingInsidePermanent"
    SHADING_INSIDE_MANUAL = "ShadingInsideManual"
    SHADING_INSIDE_AUTOMATIC = "ShadingInsideAutomatic"
    WINDOW_THERMAL_COVERS = "WindowThermalCovers"
    HYDRAULIC_BALANCING = "HydraulicBalancing"
    HOT_WATER_TANK_AND_PIPE_INSULATION = "HotWaterTankAndPipeInsulation"
    OIL_TANK_REMOVAL = "OilTankRemoval"
    RADIATOR_REFLECTOR_PANELS = "RadiatorReflectorPanels"
    LOW_ENERGY_LIGHTING = "LowEnergyLighting"
    DEHUMIDIFIER_STAND_ALONE = "DehumidifierStandAlone"
    DEHUMIDIFIER_VENTILATING = "DehumidifierVentilating"
    WHITE_APPLIANCES = "WhiteAppliances"
    AIR_CONDITIONER_SPLIT = "AirConditionerSplit"
    AIR_CONDITIONER_MULTI_SPLIT = "AirConditionerMultiSplit"
    AIR_CONDITIONER_VRF = "AirConditionerVrf"
    EVAPORATIVE_COOLER = "EvaporativeCooler"
    TRADITIONAL_THERMOSTATS = "TraditionalThermostats"
    SMART_HEATING_CONTROLS = "SmartHeatingControls"
    SMALL_HYDRO_TURBINE = "SmallHydroTurbine"
    # The wallbox and its installation for one electric car charged at home; never the car, which a household buys with or without a renovation.
    HOME_CHARGER = "HomeCharger"


@enum.unique
class InandOutputType(str, enum.Enum):

    """For dynamic controllers."""

    MASS_FLOW = "Massflow"
    CONTROL_SIGNAL = "ControlSignal"
    ELECTRICITY_TARGET = "ElectricityTarget"

    # L3
    LAST_ACTIVATION = "LastActivation"
    LATEST_ACTIVATION = "LatestActivation"
    EARLIEST_ACTIVATION = "EarliestActivation"
    RECOMMENDED_ACTIVATION = "RecommendedActivation"

    # Energy Management System / Postprocessing Options
    ELECTRICITY_PRODUCTION = "ElectricityProduction"
    ELECTRICITY_INJECTION = "ElectricityInjection"
    ELECTRICITY_CONSUMPTION = "ElectricityConsumption"
    ELECTRICITY_CONSUMPTION_EMS_CONTROLLED = "Consumption with EMS control"
    ELECTRICITY_CONSUMPTION_UNCONTROLLED = "Consumption without any EMS control"
    STORAGE_CONTENT = "StorageContent"
    #: The increase of the energy a storage holds over the step, in Wh; negative while it gives energy up. Summed
    #: over a run it is the stored energy at the end minus the stored energy at the start, which a storage's losses
    #: subtract from what was charged minus what was discharged.
    STORED_ENERGY_INCREASE = "StoredEnergyIncrease"
    #: The largest power a storage can take in the current step, given its state at the step's start.
    MAXIMUM_CHARGING_POWER = "MaximumChargingPower"
    #: The smallest power a storage charges with; an offer at or below it is not taken.
    MINIMUM_CHARGING_POWER = "MinimumChargingPower"
    #: The electrical power a device draws at full load, from the temperatures at the step's start; a signal, no energy.
    FULL_LOAD_ELECTRICITY = "FullLoadElectricity"
    #: The electrical power a device draws at its minimum load, from the temperatures at the step's start; a signal.
    MINIMUM_LOAD_ELECTRICITY = "MinimumLoadElectricity"
    #: The electrical power a device's L1 controller would run it at without the energy manager's raise, from the
    #: state at the step's start; a signal, no energy.
    OWN_NEED_ELECTRICITY = "OwnNeedElectricity"
    #: 1 while a charge runs that its L1 controller would run without the energy manager's raise, else 0; a signal.
    OWN_NEED_CHARGE = "OwnNeedCharge"
    CHARGE_DISCHARGE = "ChargeDischarge"
    #: The part of a battery's CHARGE_DISCHARGE power it draws for standby while it neither charges nor discharges, in
    #: W. The KPIs take it out of the battery's charging and count it with the consumption.
    STANDBY_CONSUMPTION = "StandbyConsumption"
    CHARGE = "Charge"
    DISCHARGE = "Discharge"
    GAS_PRODUCTION = "GasProduction"
    GAS_CONSUMPTION_UNCONTROLLED = "Gas consumption without any control"
    HEAT_DELIVERED = "HEAT_DELIVERED"
    HEAT_CONSUMPTION = "HEAT_CONSUMPTION"

    # Heating
    HEAT_TO_BUILDING = "HeatToBuilding"
    #: The heat a device gives to the air of the room it stands in, to warm it, in W, >= 0. The building it is wired to adds it up.
    HEATING_OF_ROOM_AIR = "HeatingOfRoomAir"
    #: The heat a device takes from the air of the room it stands in, to cool it, in W, >= 0. The building it is wired to adds it up.
    COOLING_OF_ROOM_AIR = "CoolingOfRoomAir"
    HEAT_TO_BUFFER = "HeatToBuffer"
    THERMAL_PRODUCTION = "ThermalProduction"
    FUEL_CONSUMPTION = "FuelConsumption"

    WATER_HEATING = "WaterHeating"
    HEATING = "Heating"


@enum.unique
class LpgSourceKind(enum.Enum):

    """Who computes the households of a run with the LoadProfileGenerator (``SimulationParameters.lpg_source``).

    It says where a profile is computed, not which: the same request gives the same profile from both, so the choice is
    in no cache key and no written parameter file. A profile shipped with HiSim is read from its files either way.
    """

    #: The LoadProfileGenerator of the installed pylpg, on this machine.
    LOCAL_PYLPG = "LOCAL_PYLPG"
    #: The backend's pylpg service (``SimulationParameters.lpg_service_address``).
    PYLPG_SERVICE = "PYLPG_SERVICE"


@enum.unique
class DistrictNames(str, enum.Enum):

    """Names of Districts."""

    QUARTIER = "Quartier"
    BEZIRK = "Bezirk"
    DISTRICT = "District"
    AREA = "Area"
    NEIGHBORHOOD = "Neighborhood"

    @classmethod
    def is_district(cls, building: typing.Optional[str]) -> bool:
        """Tells whether a building object denotes a district rather than a single building.

        District system setups give their aggregating components a building whose value is one
        of the members of this enum, while ordinary buildings use names such as ``"BUI1"``.
        Postprocessing used to decide this by searching every enum value as a substring of the
        component name; now that a component carries its building as a structured field, the
        same question is answered by comparing that field against the enum members. A missing
        building (``None``) is never a district.
        """
        if building is None:
            return False
        return building in {member.value for member in cls}
