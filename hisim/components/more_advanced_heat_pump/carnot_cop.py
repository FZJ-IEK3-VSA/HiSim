"""The heat pump compressor's closed-form laws: capacity, heating COP and cooling EER.

:class:`RelativeCapacityLaw` gives the full-load thermal power relative to the machine's rated power at its
rating point. :class:`CarnotEfficiencyCop` gives the heating COP as a constant share of the Carnot COP, and
:class:`CarnotEfficiencyEer` the cooling EER as the same kind of law on the cold side.
:class:`CarnotCopHeatPump` is the subcomponent that combines them into one operating point, with the keys the
seasonal rating and the SCOP calibration read. None of the laws needs the component, the time step or a file.
"""

import math
from dataclasses import dataclass
from enum import Enum, unique
from typing import Any, ClassVar, Dict, Optional

from hisim import hydronics
from hisim.subcomponents.base import Subcomponent


@unique
class HeatSourceType(str, Enum):
    """The kind of heat source a heat pump draws from, which picks the parameters of its laws.

    Air for an air/water machine, brine for a brine/water (ground-source) machine. A water/water machine takes
    the brine parameters: no certificate data exist for it, and a liquid source behaves like brine.
    """

    AIR = "air"
    BRINE = "brine"


class CarnotEfficiencyCop:
    """The heat pump's coefficient of performance of heating as a constant share of the Carnot COP.

    The law, with every temperature in °C and the lift in K::

        cop = eta * (outlet + 273.15) / (max(outlet - source, minimal lift) + d)

    ``eta`` (:attr:`CARNOT_EFFICIENCY`) is the share of the ideal (Carnot) COP the machine reaches; ``d``
    (:attr:`TEMPERATURE_OFFSET_IN_KELVIN`) adds the temperature differences in the condenser and the evaporator to
    the lift between the water's outlet and the source. This is the constant-Carnot-effectiveness model of the IBPSA
    and AixLib Modelica libraries and the principle of EN 15316-4-2. For example, an air/water machine at A-7/W52
    gets ``0.451 * 325.15 / (59 + 4.45) = 2.31``, at A7/W35 ``4.28``.

    Source of ``eta`` and ``d``: one pooled least-squares fit per source type of the relative error over the ten
    EN 14825 / EN 14511 rating points (A-7/W34, A2/W30, A7/W27, A12/W24, A-7/W52, A2/W42, A7/W36, A12/W30 at part
    load; A7/W35, A7/W55 at full load) of the Keymark-certified units of the population used by
    hisim-heat-pump-model-rework-fpqz.1, 1,743 air/water and 176 brine/water units (brine at 0 °C). Calibrated to
    each unit's own SCOP pair (:class:`ScopCalibration`), the law misses the certified points by 7.7 % (air) and
    9.6 % (brine) on average; at A-7/W52 by +12 % instead of -33 %.

    The law grows without bound as the lift shrinks and turns negative where the source is warmer than the outlet
    (for example air at 30 °C and a 25 °C outlet). The lift is therefore held at no less than
    :attr:`MINIMAL_LIFT_IN_KELVIN`, the smallest lift a certified rating point has (A12/W24, 12 K): below it the law
    is not evidenced, and holding the lift keeps the COP at its value at the edge of the data (air: 8.15 at W24)
    instead of extrapolating towards infinity.
    """

    #: The share of the Carnot COP the machine reaches, dimensionless, per source type: the pooled certificate fit
    #: (1,743 air/water units: 0.4515; 176 brine/water units: 0.5677).
    CARNOT_EFFICIENCY: ClassVar[Dict[HeatSourceType, float]] = {HeatSourceType.AIR: 0.451, HeatSourceType.BRINE: 0.568}

    #: The temperature differences of the condenser and the evaporator added to the lift, in K, per source type: the
    #: same fit (air 4.454 K, brine 4.498 K).
    TEMPERATURE_OFFSET_IN_KELVIN: ClassVar[Dict[HeatSourceType, float]] = {
        HeatSourceType.AIR: 4.45,
        HeatSourceType.BRINE: 4.50,
    }

    #: The smallest lift between outlet and source the law is evaluated at, in K: the lift of the EN 14825 A12/W24
    #: point, the smallest of any certified rating point in the fit.
    MINIMAL_LIFT_IN_KELVIN: ClassVar[float] = 12.0

    #: The offset between °C and K.
    ZERO_CELSIUS_IN_KELVIN: ClassVar[float] = 273.15

    #: The source type of each device group: 1 and 4 air/water (regulated, on/off), 2 and 5 brine/water, 3 and 6
    #: water/water. The certificate data hold no water/water units; a water source is a liquid one like brine, so it
    #: takes the brine parameters.
    SOURCE_TYPE_OF_GROUP: ClassVar[Dict[int, HeatSourceType]] = {
        1: HeatSourceType.AIR,
        4: HeatSourceType.AIR,
        2: HeatSourceType.BRINE,
        5: HeatSourceType.BRINE,
        3: HeatSourceType.BRINE,
        6: HeatSourceType.BRINE,
    }

    @classmethod
    def cop(
        cls, source_type: HeatSourceType, source_temperature_in_celsius: float, outlet_temperature_in_celsius: float
    ) -> float:
        """Return the COP of heating at one source and one outlet temperature, dimensionless.

        For example, ``cop(HeatSourceType.AIR, -7.0, 52.0)`` is 2.31 and ``cop(HeatSourceType.BRINE, 0.0, 35.0)``
        4.43; ``cop(HeatSourceType.AIR, 30.0, 25.0)`` holds the lift at 12 K and gives 8.17.

        Args:
            source_type: The kind of source, which picks ``eta`` and ``d``.
            source_temperature_in_celsius: The temperature of the source the machine draws from, in °C.
            outlet_temperature_in_celsius: The temperature of the water leaving the machine, in °C.

        Returns:
            The coefficient of performance.
        """
        lift_in_kelvin = max(outlet_temperature_in_celsius - source_temperature_in_celsius, cls.MINIMAL_LIFT_IN_KELVIN)
        return (
            cls.CARNOT_EFFICIENCY[source_type]
            * (outlet_temperature_in_celsius + cls.ZERO_CELSIUS_IN_KELVIN)
            / (lift_in_kelvin + cls.TEMPERATURE_OFFSET_IN_KELVIN[source_type])
        )

    @classmethod
    def source_type_of(cls, group: float) -> HeatSourceType:
        """Return the source type of a device group (1 to 6).

        For example, group 1 (regulated air/water) gives :attr:`HeatSourceType.AIR` and group 3 (water/water)
        :attr:`HeatSourceType.BRINE`.

        Args:
            group: The device group, 1 to 6.

        Returns:
            The source type whose parameters the machine's laws take.

        Raises:
            ValueError: For a group the laws do not define.
        """
        number = int(group)
        if number not in cls.SOURCE_TYPE_OF_GROUP:
            raise ValueError(f"The heat pump's group is 1 to 6, got {group:g}.")
        return cls.SOURCE_TYPE_OF_GROUP[number]


class RelativeCapacityLaw:
    """The full-load thermal capacity relative to the rated capacity at the machine's rating point.

    The law is linear in the source and the outlet temperature, in K::

        P_cap / P_rated = 1 + a (T_source - T_source,rated) + b (T_out - T_out,rated)

    with ``a`` (:attr:`SOURCE_SLOPE_PER_KELVIN`) positive: an air/water unit delivers more heat in warm air, and a
    brine/water unit in warm brine. ``b`` (:attr:`OUTLET_SLOPE_PER_KELVIN`) is negative and small: capacity falls
    weakly as the machine has to lift the heat to a hotter outlet. Water/water takes brine's coefficients. For
    example, a machine rated 8 kW at A-7/W52 delivers ``8 kW * (1 - 0.00376 * (35 - 52)) = 8.51 kW`` at A-7/W35.

    These are the coefficients of the committed interim fit ``scripts/fit_heat_pump_laws.py``, reproducible from the
    three data files in ``scripts/heat_pump_laws/``. ``a`` of an air machine is the median relative slope of seven
    certified W35 capacity pairs cited in the two heat-pump specs; it is *not* taken from the per-model capacity
    planes, whose air source slope is inverted because those planes are fitted to part-load data (the fault this law
    replaces). ``b`` of an air machine and both coefficients of a brine machine are the medians of 389 air/water and
    106 brine/water per-model fits of EN 14511 capacity tables. The raw Keymark certificate exports are not in this
    repository, so the fit is an interim with a follow-up bead; the coefficients are fitted, not chosen.

    The law is evidenced for source temperatures from -20 to 20 °C and outlets from 24 to 65 °C. It stays positive
    well beyond that range, so no clamp hides a shortfall: the backup rod covers what the compressor cannot.
    """

    #: Relative capacity change per kelvin of source temperature, per source type, in 1/K.
    SOURCE_SLOPE_PER_KELVIN: ClassVar[Dict[HeatSourceType, float]] = {
        HeatSourceType.AIR: 0.0126,
        HeatSourceType.BRINE: 0.00430,
    }

    #: Relative capacity change per kelvin of outlet temperature, per source type, in 1/K.
    OUTLET_SLOPE_PER_KELVIN: ClassVar[Dict[HeatSourceType, float]] = {
        HeatSourceType.AIR: -0.00376,
        HeatSourceType.BRINE: -0.00430,
    }

    @classmethod
    def relative_capacity(
        cls,
        source_type: HeatSourceType,
        *,
        source_temperature_in_celsius: float,
        outlet_temperature_in_celsius: float,
        rating_source_temperature_in_celsius: float,
        rating_outlet_temperature_in_celsius: float,
    ) -> float:
        """Return the full-load capacity as a share of the rated capacity, dimensionless.

        Exactly 1 at the rating point. For example, the air machine rated at A-7/W52 has 1.064 at A-7/W35 and
        1.240 at A7/W35.

        Args:
            source_type: The kind of source, which picks the two slopes.
            source_temperature_in_celsius: The source temperature of the operating point, in °C.
            outlet_temperature_in_celsius: The water outlet temperature of the operating point, in °C.
            rating_source_temperature_in_celsius: The source temperature of the rating point, in °C.
            rating_outlet_temperature_in_celsius: The outlet temperature of the rating point, in °C.

        Returns:
            The relative capacity.
        """
        return 1.0 + cls.SOURCE_SLOPE_PER_KELVIN[source_type] * (
            source_temperature_in_celsius - rating_source_temperature_in_celsius
        ) + cls.OUTLET_SLOPE_PER_KELVIN[source_type] * (
            outlet_temperature_in_celsius - rating_outlet_temperature_in_celsius
        )


class CarnotEfficiencyEer:
    """The cooling energy efficiency ratio as a constant share of the Carnot EER.

    The cold side is the chilled water leaving the machine, the hot side the outdoor air::

        eer = eta * (outlet + 273.15) / (max(outdoor - outlet, minimal lift) + d)

    with every temperature in °C and the lift in K. ``eta`` (:attr:`CARNOT_EFFICIENCY`) and ``d``
    (:attr:`TEMPERATURE_OFFSET_IN_KELVIN`) are fitted to the median EER of 37 reversible air/water units of the
    Keymark cooling population at the four EN 14511 cooling points A27/W7, A27/W18, A35/W7 and A35/W18, as
    extracted to ``scripts/heat_pump_laws/keymark_cooling_eer.csv`` and fitted by
    ``scripts/fit_heat_pump_laws.py``. The largest relative error at those four points is 23 %: a plane fitted to
    the population falls much faster with the outdoor temperature than a constant-effectiveness Carnot law, so the
    fit is an interim with a follow-up bead for the raw certificate tables. For example, A35/W7 gives 3.39 against
    the population's 3.28, A27/W18 5.71 against 5.82.

    The lift is held at :attr:`MINIMAL_LIFT_IN_KELVIN`, 5 K, below the smallest lift of the fit's points (9 K at
    A27/W18), so a day colder than the chilled water cannot make the EER grow without bound.
    """

    #: The share of the Carnot EER the machine reaches, dimensionless: the fit to the cooling population.
    CARNOT_EFFICIENCY: ClassVar[float] = 0.601

    #: The approach temperatures of both heat exchangers added to the lift, in K: the same fit.
    TEMPERATURE_OFFSET_IN_KELVIN: ClassVar[float] = 21.66

    #: The smallest lift between outdoor air and chilled water the law is evaluated at, in K.
    MINIMAL_LIFT_IN_KELVIN: ClassVar[float] = 5.0

    #: The offset between °C and K.
    ZERO_CELSIUS_IN_KELVIN: ClassVar[float] = 273.15

    @classmethod
    def eer(cls, *, outdoor_temperature_in_celsius: float, outlet_temperature_in_celsius: float) -> float:
        """Return the energy efficiency ratio of cooling at one outdoor and one water outlet temperature.

        For example, 35 °C outdoors and a 7 °C chilled-water outlet give 3.39; 27 °C and 18 °C give 5.71.

        Args:
            outdoor_temperature_in_celsius: The outdoor air temperature, in °C.
            outlet_temperature_in_celsius: The chilled water temperature leaving the machine, in °C.

        Returns:
            The energy efficiency ratio, dimensionless, above 0.
        """
        lift_in_kelvin = max(
            outdoor_temperature_in_celsius - outlet_temperature_in_celsius, cls.MINIMAL_LIFT_IN_KELVIN
        )
        return (
            cls.CARNOT_EFFICIENCY
            * (outlet_temperature_in_celsius + cls.ZERO_CELSIUS_IN_KELVIN)
            / (lift_in_kelvin + cls.TEMPERATURE_OFFSET_IN_KELVIN)
        )


@dataclass(frozen=True)
class CarnotCopHeatPump(Subcomponent):
    """The compressor at one operating point: the capacity law, the Carnot COP and the Carnot EER.

    The machine is sized to the building's heating load at its rating point (the heating reference temperature
    and the flow temperature the configuration states), so :attr:`rated_thermal_power_in_watt` is the capacity
    there. :meth:`simulate` returns a dictionary with the keys the seasonal rating and the SCOP calibration read:
    ``T_in``, ``T_out``, ``T_amb`` (temperatures in °C), ``COP``, ``EER`` (dimensionless), ``P_el``, ``P_th`` (W)
    and ``m_dot`` (kg/s). In heating the outlet is the return plus :attr:`delta_t_in_kelvin`; in cooling it is
    the return minus it, and the heat is negative. The published flow is the nominal flow, sized from the rated
    power over that lift, so the heat the flow carries equals the machine's answer.

    The backup heating rod is not part of this subcomponent: the heat pump component applies it after the
    compressor's answer, where the required outlet lies above :attr:`MAXIMAL_OUTLET_TEMPERATURE_IN_CELSIUS`.
    """

    #: The device group, 1 to 6, which picks the source type of the laws.
    group_id: int
    #: The capacity at the rating point, in W.
    rated_thermal_power_in_watt: float
    #: The source temperature of the rating point, in °C.
    rating_source_temperature_in_celsius: float
    #: The outlet temperature of the rating point, in °C.
    rating_outlet_temperature_in_celsius: float
    #: The lift between the return and the outlet at the rating point, in K: the 5 K spread of EN 14511 W35.
    delta_t_in_kelvin: float = 5.0
    #: The pump's constant nominal flow, in kg/s, when the surrounding configuration states one. Left unset it is
    #: sized from the rated power over the rated lift.
    stated_nominal_mass_flow_in_kg_per_second: Optional[float] = None

    #: The highest outlet the compressor reaches, in °C: the 70 to 75 °C the propane (R290) air/water units'
    #: datasheets state, also the hot-water supply cap of the component's configuration. Above it, and wherever
    #: the capacity falls short, the component's backup rod adds heat at a COP of 1.
    MAXIMAL_OUTLET_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 75.0

    def __post_init__(self) -> None:
        """Refuse a rating point or a lift that would make the machine's answers unusable."""
        if self.group_id not in CarnotEfficiencyCop.SOURCE_TYPE_OF_GROUP:
            raise ValueError(f"The heat pump's group is 1 to 6, got {self.group_id}.")
        if not (math.isfinite(self.rated_thermal_power_in_watt) and self.rated_thermal_power_in_watt > 0.0):
            raise ValueError(
                "The heat pump's rated thermal power must be a finite power above 0 W, got "
                f"{self.rated_thermal_power_in_watt!r} W."
            )
        if not (math.isfinite(self.delta_t_in_kelvin) and self.delta_t_in_kelvin > 0.0):
            raise ValueError(f"The heat pump's lift must be a finite temperature difference above 0 K, got {self.delta_t_in_kelvin!r} K.")
        stated_flow = self.stated_nominal_mass_flow_in_kg_per_second
        if stated_flow is not None and not (math.isfinite(stated_flow) and stated_flow > 0.0):
            raise ValueError(f"The heat pump's nominal flow must be a finite mass flow above 0 kg/s, got {stated_flow!r} kg/s.")

    @property
    def source_type(self) -> HeatSourceType:
        """Return the source type whose coefficients the machine's laws take."""
        return CarnotEfficiencyCop.source_type_of(self.group_id)

    @property
    def p_th_ref(self) -> float:
        """Return the rated thermal power, in W."""
        return self.rated_thermal_power_in_watt

    @property
    def delta_t(self) -> float:
        """Return the lift across the machine at its rating point, in K."""
        return self.delta_t_in_kelvin

    @property
    def nominal_mass_flow_in_kg_per_second(self) -> float:
        """Return the pump's constant nominal flow, in kg/s, stated or sized from the rated power over the lift."""
        stated_flow = self.stated_nominal_mass_flow_in_kg_per_second
        if stated_flow is not None:
            return stated_flow
        return self.rated_thermal_power_in_watt / (
            hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * self.delta_t_in_kelvin
        )

    def maximal_outlet_temperature_in_celsius(
        self, source_temperature_in_celsius: float, ambient_temperature_in_celsius: float
    ) -> float:
        """Return the highest outlet the compressor reaches, in °C, at any source and ambient temperature.

        The limit is the machine's own, from its refrigerant cycle and its datasheet, so it does not move with
        the outdoor temperature or the machine's size. For example, at -10 °C outside it is still 75 °C. The
        arguments are kept in the signature because the component asks for the limit at the step's temperatures.

        Args:
            source_temperature_in_celsius: The source temperature, in °C; the limit does not depend on it.
            ambient_temperature_in_celsius: The outdoor temperature, in °C; the limit does not depend on it.

        Returns:
            :attr:`MAXIMAL_OUTLET_TEMPERATURE_IN_CELSIUS`, in °C.
        """
        del source_temperature_in_celsius, ambient_temperature_in_celsius
        return self.MAXIMAL_OUTLET_TEMPERATURE_IN_CELSIUS

    def simulate(
        self, t_in_primary: float, t_in_secondary: float, t_amb: float, mode: int = 1, p_th_min: float = 0.0
    ) -> Dict[str, Any]:
        """Return the compressor's answer at one operating point, as thermal power, COP, EER and flow.

        In heating (mode 1) the capacity is the rated power times the relative capacity law at the source and
        the outlet, the COP the Carnot-efficiency law, and the electricity the capacity over the COP. In cooling
        (mode 2) the nominal flow carries the rated power over the rated lift out of the circuit, the electricity
        is that heat over the Carnot-efficiency EER, and the thermal power is negative. The minimum thermal
        power is not a property of the compressor: the component's outlet control holds the machine at its
        minimum output, so the argument is accepted and ignored.

        Args:
            t_in_primary: The source temperature, in °C (outdoor air, brine or well water).
            t_in_secondary: The return temperature of the water, in °C.
            t_amb: The outdoor temperature, in °C.
            mode: 1 heating, 2 cooling.
            p_th_min: The component's minimum thermal output, in W; unused by the compressor's laws.

        Returns:
            The machine's answer, with the keys the rating and the calibration read.

        Raises:
            ValueError: If the mode is neither heating nor cooling.
        """
        del p_th_min
        if mode == 1:
            outlet_in_celsius = t_in_secondary + self.delta_t_in_kelvin
            relative_capacity = RelativeCapacityLaw.relative_capacity(
                self.source_type,
                source_temperature_in_celsius=t_in_primary,
                outlet_temperature_in_celsius=outlet_in_celsius,
                rating_source_temperature_in_celsius=self.rating_source_temperature_in_celsius,
                rating_outlet_temperature_in_celsius=self.rating_outlet_temperature_in_celsius,
            )
            thermal_power_in_watt = self.rated_thermal_power_in_watt * max(relative_capacity, 0.0)
            cop = CarnotEfficiencyCop.cop(self.source_type, t_in_primary, outlet_in_celsius)
            electrical_power_in_watt = thermal_power_in_watt / cop
            eer = 0.0
        elif mode == 2:
            outlet_in_celsius = t_in_secondary - self.delta_t_in_kelvin
            eer = CarnotEfficiencyEer.eer(
                outdoor_temperature_in_celsius=t_amb, outlet_temperature_in_celsius=outlet_in_celsius
            )
            thermal_power_in_watt = -self.rated_thermal_power_in_watt
            electrical_power_in_watt = -thermal_power_in_watt / eer
            cop = 0.0
        else:
            raise ValueError(f"The heat pump has a heating (1) and a cooling (2) mode, got {mode}.")
        return {
            "T_in": t_in_primary,
            "T_out": outlet_in_celsius,
            "T_amb": t_amb,
            "COP": cop,
            "EER": eer,
            "P_el": electrical_power_in_watt,
            "P_th": thermal_power_in_watt,
            "m_dot": self.nominal_mass_flow_in_kg_per_second,
        }
