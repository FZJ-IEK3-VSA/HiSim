"""The heat pump compressor's closed-form laws: capacity, heating COP and cooling EER.

:class:`RelativeCapacityLaw` gives the full-load thermal power relative to the machine's rated power at its
rating point. :class:`CarnotEfficiencyCop` gives the heating COP as a constant share of the Carnot COP, and
:class:`CarnotEfficiencyEer` the cooling EER as the same kind of law on the cold side.
:class:`CompressorResult` is the typed operating point returned by :class:`CarnotCopHeatPump`, which combines
the three laws for the component, the seasonal rating and the SCOP calibration. None of the laws needs the
component, the time step or a file.
"""

import math
from dataclasses import dataclass
from enum import Enum, unique
from typing import ClassVar, Dict, NamedTuple, Optional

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


class CompressorResult(NamedTuple):
    """The compressor's answer at one operating point, the numbers the heat pump computes with.

    A ``NamedTuple`` because one is built on every pass of every step: every field is a plain float with its
    unit in its name. ``thermal_power_in_watt`` is the machine's full-load capacity at the evaluated outlet (or
    negative rated power in cooling), while ``mass_flow_in_kg_per_second`` is the constant nominal pump flow
    sized at the rating point (so ``m_dot * c * delta_t`` equals ``P_th`` at the rating point only).
    """

    #: The water temperature leaving the heat pump's secondary side, in °C.
    outlet_temperature_in_celsius: float
    #: The secondary side's constant nominal mass flow, in kg/s.
    mass_flow_in_kg_per_second: float
    #: The machine's full-load thermal capacity (negative in cooling), in W.
    thermal_power_in_watt: float
    #: The machine's electrical power at full load, in W.
    electrical_power_in_watt: float
    #: The coefficient of performance of heating, dimensionless (0.0 in cooling).
    cop: float
    #: The energy efficiency ratio of cooling, dimensionless (0.0 in heating).
    eer: float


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
    9.6 % (brine) on average; at A-7/W52 by +12 % instead of the former linear COP plane's -33 %.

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
    def harmonic_mean_cop_over_temperature_range(
        cls,
        source_type: HeatSourceType,
        *,
        source_temperature_in_celsius: float,
        start_return_temperature_in_celsius: float,
        end_return_temperature_in_celsius: float,
        lift_in_kelvin: float,
        maximal_outlet_temperature_in_celsius: float,
    ) -> float:
        """Return the exact heat-weighted effective COP as a mixed tank warms from ``start`` to ``end`` °C.

        Each joule ``dQ = C dT`` enters the tank at return temperature ``T`` and costs ``dQ / cop(T_src, u(T))``
        of electrical energy with capped outlet ``u(T) = min(T + lift, maximal_outlet)``, so the step's effective
        COP is the harmonic mean of ``cop(T_src, u(T))`` over ``[start, end]``, evaluated in closed form across
        the minimal-lift and outlet-cap breakpoints (bead ``hisim-3y10``).

        Args:
            source_type: The kind of source, which picks ``eta`` and ``d``.
            source_temperature_in_celsius: Source temperature, °C.
            start_return_temperature_in_celsius: Tank temperature at the start of the step, °C.
            end_return_temperature_in_celsius: Tank temperature at the end of the step, °C.
            lift_in_kelvin: Target condenser temperature lift above the tank return, K (>= 0).
            maximal_outlet_temperature_in_celsius: Upper cap on the compressor outlet temperature, °C.

        Returns:
            The effective (harmonic-mean) COP over the temperature rise, dimensionless.
        """
        t_low = min(start_return_temperature_in_celsius, end_return_temperature_in_celsius)
        t_high = max(start_return_temperature_in_celsius, end_return_temperature_in_celsius)
        span = t_high - t_low
        if span <= 1e-9:
            outlet_c = min(t_low + lift_in_kelvin, maximal_outlet_temperature_in_celsius)
            return cls.cop(source_type, source_temperature_in_celsius, max(outlet_c, t_low))

        eta = cls.CARNOT_EFFICIENCY[source_type]
        offset_k = cls.TEMPERATURE_OFFSET_IN_KELVIN[source_type]
        zero_k = cls.ZERO_CELSIUS_IN_KELVIN
        cap_break = maximal_outlet_temperature_in_celsius - lift_in_kelvin
        min_lift_break = source_temperature_in_celsius + cls.MINIMAL_LIFT_IN_KELVIN - lift_in_kelvin

        cuts = sorted({t_low, t_high} | {b for b in (cap_break, min_lift_break) if t_low < b < t_high})
        integral_inv_cop = 0.0
        for a, b in zip(cuts[:-1], cuts[1:], strict=True):
            mid = 0.5 * (a + b)
            if mid >= cap_break:
                outlet_c = max(maximal_outlet_temperature_in_celsius, mid)
                integral_inv_cop += (b - a) / cls.cop(source_type, source_temperature_in_celsius, outlet_c)
            else:
                u_a = a + lift_in_kelvin
                u_b = b + lift_in_kelvin
                log_ratio = math.log((u_b + zero_k) / (u_a + zero_k))
                if mid <= min_lift_break:
                    integral_inv_cop += ((cls.MINIMAL_LIFT_IN_KELVIN + offset_k) / eta) * log_ratio
                else:
                    integral_inv_cop += (
                        (u_b - u_a) - (source_temperature_in_celsius + zero_k - offset_k) * log_ratio
                    ) / eta
        return span / integral_inv_cop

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

    These are the coefficients of the committed interim fit ``scripts/fit_heat_pump_laws.py``, reproducible from
    the data files in ``scripts/heat_pump_laws/``. ``a`` of an air machine is the median relative slope (normalized
    by each unit's cold A-7 capacity) of six distinct certified W35 datasheet units cited in the two heat-pump
    specs; it is *not* taken from the hplib-1.9 per-model planes, whose air source slope is inverted because those
    planes are fitted to part-load data. ``b`` of an air machine and both interim coefficients of a brine machine
    are the medians of 389 air/water and 106 brine/water planes extracted from hplib 1.9 (hplib's brine planes
    depend only on ``T_out - T_in``, so their interim slopes are equal and opposite at 0.43 %/K). Replacing this
    interim fit with fits on the raw Keymark certificate tables is tracked in
    ``hisim-heat-pump-keymark-raw-laws-9k4m``.

    The law is evidenced for source temperatures from -20 to 20 °C and outlets from 24 to 65 °C. It extrapolates
    linearly outside that band, as a RenoVisor heat pump rated at a derived design-day supply below 24 °C or above
    65 °C needs. The extrapolated law stays positive well beyond the evidenced range, so no clamp hides a shortfall:
    :meth:`CarnotCopHeatPump.heating` refuses loudly when the relative capacity reaches 0 or below.
    """

    #: Relative capacity change per kelvin of source temperature, per source type, in 1/K.
    SOURCE_SLOPE_PER_KELVIN: ClassVar[Dict[HeatSourceType, float]] = {
        HeatSourceType.AIR: 0.01517,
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
        1.276 at A7/W35.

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
    (:attr:`TEMPERATURE_OFFSET_IN_KELVIN`) are fitted to the median EER of 37 reversible air/water models'
    linear cooling planes extracted from hplib 1.9 at the four EN 14511 cooling points A27/W7, A27/W18, A35/W7
    and A35/W18 (``scripts/heat_pump_laws/keymark_cooling_eer.csv`` and ``scripts/fit_heat_pump_laws.py``). The
    largest relative error at those four points is 22.9 %: linear planes fall faster with outdoor temperature
    than a constant-effectiveness Carnot law, so this fit is an interim replaced once raw Keymark cooling tables
    are supplied (bead ``hisim-heat-pump-keymark-raw-laws-9k4m``). For example, A35/W7 gives 3.39 against the
    interim median 3.28, A27/W18 5.71 against 5.82.

    The lift is held at :attr:`MINIMAL_LIFT_IN_KELVIN`, 5 K, below the smallest lift of the fit's points (9 K at
    A27/W18), so a day colder than the chilled water cannot make the EER grow without bound.
    """

    #: The share of the Carnot EER the machine reaches, dimensionless: the interim fit to hplib-1.9 cooling planes.
    CARNOT_EFFICIENCY: ClassVar[float] = 0.601

    #: The approach temperatures of both heat exchangers added to the lift, in K: the same interim fit.
    TEMPERATURE_OFFSET_IN_KELVIN: ClassVar[float] = 21.66

    #: The smallest lift between outdoor air and chilled water the law is evaluated at, in K.
    MINIMAL_LIFT_IN_KELVIN: ClassVar[float] = 5.0

    @classmethod
    def eer(cls, *, outdoor_temperature_in_celsius: float, outlet_temperature_in_celsius: float) -> float:
        """Return the energy efficiency ratio of cooling at one outdoor and one water outlet temperature.

        For example, 35 °C outdoors and a 7 °C chilled-water outlet give 3.39; 27 °C and 18 °C give 5.71.

        Args:
            outdoor_temperature_in_celsius: The outdoor air temperature, in °C.
            outlet_temperature_in_celsius: The chilled water temperature leaving the machine, in °C.

        Returns:
            The energy efficiency ratio, dimensionless, above 0.

        Raises:
            ValueError: If the chilled-water outlet temperature is not above 0 K.
        """
        outlet_in_kelvin = outlet_temperature_in_celsius + CarnotEfficiencyCop.ZERO_CELSIUS_IN_KELVIN
        if outlet_in_kelvin <= 0.0:
            raise ValueError(
                f"The chilled-water outlet temperature must be above 0 K, got {outlet_temperature_in_celsius!r} °C."
            )
        lift_in_kelvin = max(
            outdoor_temperature_in_celsius - outlet_temperature_in_celsius, cls.MINIMAL_LIFT_IN_KELVIN
        )
        return cls.CARNOT_EFFICIENCY * outlet_in_kelvin / (lift_in_kelvin + cls.TEMPERATURE_OFFSET_IN_KELVIN)


@dataclass(frozen=True)
class CarnotCopHeatPump(Subcomponent):
    """The compressor at one operating point: the capacity law, the Carnot COP and the Carnot EER.

    The machine is sized to the building's heating load at its rating point (the heating reference temperature
    and the flow temperature the configuration states), so :attr:`rated_thermal_power_in_watt` is the capacity
    there. :meth:`heating` and :meth:`cooling` evaluate the laws directly at a water outlet temperature and
    return a typed :class:`CompressorResult`. The published ``mass_flow_in_kg_per_second`` is the constant
    nominal pump flow sized from the rated power over :attr:`delta_t_in_kelvin`, while ``thermal_power_in_watt``
    in heating is the full-load capacity from :class:`RelativeCapacityLaw` (so ``m_dot * c * delta_t`` equals
    ``thermal_power_in_watt`` at the rating point only).

    The backup heating rod is not part of this subcomponent: the heat pump component applies it after the
    compressor's answer, where the required unraised outlet lies above the heat pump's configured maximal
    space-heating supply temperature or, for hot water, above the compressor's hot-water outlet ceiling
    :attr:`MAXIMAL_HOT_WATER_OUTLET_TEMPERATURE_IN_CELSIUS`.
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

    #: The compressor's hot-water outlet ceiling, in °C: the 70 to 75 °C upper ceiling of propane (R290) air/water
    #: datasheets, matching the component's default hot-water supply cap. It bounds hot water only; the space-heating
    #: supply limit is configured on the heat pump
    #: (``MoreAdvancedHeatPumpHPLibConfig.maximal_space_heating_supply_temperature_in_celsius``).
    MAXIMAL_HOT_WATER_OUTLET_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 75.0

    def __post_init__(self) -> None:
        """Refuse a rating point, power, lift or flow that would make the machine's answers unusable."""
        if self.group_id not in CarnotEfficiencyCop.SOURCE_TYPE_OF_GROUP:
            raise ValueError(f"The heat pump's group is 1 to 6, got {self.group_id}.")
        if not (math.isfinite(self.rated_thermal_power_in_watt) and self.rated_thermal_power_in_watt > 0.0):
            raise ValueError(
                "The heat pump's rated thermal power must be a finite power above 0 W, got "
                f"{self.rated_thermal_power_in_watt!r} W."
            )
        if not (
            math.isfinite(self.rating_source_temperature_in_celsius)
            and math.isfinite(self.rating_outlet_temperature_in_celsius)
        ):
            raise ValueError(
                "The heat pump's rating temperatures must be finite, got "
                f"source={self.rating_source_temperature_in_celsius!r} °C, "
                f"outlet={self.rating_outlet_temperature_in_celsius!r} °C."
            )
        if self.rating_outlet_temperature_in_celsius <= self.rating_source_temperature_in_celsius:
            raise ValueError(
                "The heat pump's rating outlet temperature must exceed its rating source temperature, got "
                f"outlet={self.rating_outlet_temperature_in_celsius!r} °C <= "
                f"source={self.rating_source_temperature_in_celsius!r} °C."
            )
        if not (math.isfinite(self.delta_t_in_kelvin) and self.delta_t_in_kelvin > 0.0):
            raise ValueError(
                f"The heat pump's lift must be a finite temperature difference above 0 K, got {self.delta_t_in_kelvin!r} K."
            )
        stated_flow = self.stated_nominal_mass_flow_in_kg_per_second
        if stated_flow is not None and not (math.isfinite(stated_flow) and stated_flow > 0.0):
            raise ValueError(
                f"The heat pump's nominal flow must be a finite mass flow above 0 kg/s, got {stated_flow!r} kg/s."
            )

    @property
    def source_type(self) -> HeatSourceType:
        """Return the source type whose coefficients the machine's laws take."""
        return CarnotEfficiencyCop.source_type_of(self.group_id)

    @property
    def nominal_mass_flow_in_kg_per_second(self) -> float:
        """Return the pump's constant nominal flow, in kg/s, stated or sized from the rated power over the lift."""
        stated_flow = self.stated_nominal_mass_flow_in_kg_per_second
        if stated_flow is not None:
            return stated_flow
        return self.rated_thermal_power_in_watt / (
            hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * self.delta_t_in_kelvin
        )

    def heating(
        self, *, source_temperature_in_celsius: float, outlet_temperature_in_celsius: float
    ) -> CompressorResult:
        """Return the compressor's heating operating point at one source and one water outlet temperature.

        The full-load capacity is the rated power times :meth:`RelativeCapacityLaw.relative_capacity`, the COP is
        :meth:`CarnotEfficiencyCop.cop`, and the full-load electrical power is capacity over COP.

        Args:
            source_temperature_in_celsius: The source temperature (outdoor air, brine or well water), in °C.
            outlet_temperature_in_celsius: The water outlet temperature leaving the condenser, in °C.

        Returns:
            The typed heating operating point.

        Raises:
            ValueError: If the temperatures drive the relative capacity to 0 or below.
        """
        relative_capacity = RelativeCapacityLaw.relative_capacity(
            self.source_type,
            source_temperature_in_celsius=source_temperature_in_celsius,
            outlet_temperature_in_celsius=outlet_temperature_in_celsius,
            rating_source_temperature_in_celsius=self.rating_source_temperature_in_celsius,
            rating_outlet_temperature_in_celsius=self.rating_outlet_temperature_in_celsius,
        )
        if relative_capacity <= 0.0:
            raise ValueError(
                "The heat pump's relative capacity law fell to 0 or below "
                f"({relative_capacity:.4g}) at source={source_temperature_in_celsius!r} °C, "
                f"outlet={outlet_temperature_in_celsius!r} °C (rated at "
                f"{self.rating_source_temperature_in_celsius!r}/{self.rating_outlet_temperature_in_celsius!r} °C)."
            )
        thermal_power_in_watt = self.rated_thermal_power_in_watt * relative_capacity
        cop = CarnotEfficiencyCop.cop(self.source_type, source_temperature_in_celsius, outlet_temperature_in_celsius)
        return CompressorResult(
            outlet_temperature_in_celsius=outlet_temperature_in_celsius,
            mass_flow_in_kg_per_second=self.nominal_mass_flow_in_kg_per_second,
            thermal_power_in_watt=thermal_power_in_watt,
            electrical_power_in_watt=thermal_power_in_watt / cop,
            cop=cop,
            eer=0.0,
        )

    def cooling(
        self, *, outdoor_temperature_in_celsius: float, outlet_temperature_in_celsius: float
    ) -> CompressorResult:
        """Return the compressor's active-cooling operating point at one outdoor and one chilled-water outlet.

        Only air/water machines (device groups 1 and 4) carry an active-cooling EER law; brine/water and
        water/water machines are refused by name (brine machines cool passively through the brine loop instead).
        The returned ``thermal_power_in_watt`` is ``-rated_thermal_power_in_watt`` as a nominal reference; the
        component books the cooling power its guarded circuit flow actually carries over the returned EER.

        Args:
            outdoor_temperature_in_celsius: The outdoor air temperature rejecting the heat, in °C.
            outlet_temperature_in_celsius: The guarded chilled-water outlet temperature leaving the machine, in °C.

        Returns:
            The typed active-cooling operating point.

        Raises:
            ValueError: If the machine is not an air/water group, or if the temperatures are invalid.
        """
        if self.source_type is not HeatSourceType.AIR:
            raise ValueError(
                "Active cooling is only supported for air/water heat pumps (groups 1 and 4), "
                f"got group {self.group_id} ({self.source_type.value})."
            )
        eer = CarnotEfficiencyEer.eer(
            outdoor_temperature_in_celsius=outdoor_temperature_in_celsius,
            outlet_temperature_in_celsius=outlet_temperature_in_celsius,
        )
        thermal_power_in_watt = -self.rated_thermal_power_in_watt
        return CompressorResult(
            outlet_temperature_in_celsius=outlet_temperature_in_celsius,
            mass_flow_in_kg_per_second=self.nominal_mass_flow_in_kg_per_second,
            thermal_power_in_watt=thermal_power_in_watt,
            electrical_power_in_watt=-thermal_power_in_watt / eer,
            cop=0.0,
            eer=eer,
        )
