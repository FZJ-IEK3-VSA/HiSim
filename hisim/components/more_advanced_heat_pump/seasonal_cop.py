"""The seasonal COP of the heat pump by EN 14825 and the calibration of its COP to a datasheet SCOP.

:class:`StandardizedSeasonalCop` rates a machine by the bin method of EN 14825 (average climate) for the two
applications of :class:`ScopApplication`, W35 and W55. :class:`ScopCalibration` finds the factors on the compressor's
COP that make that rating give exactly the SCOPs a datasheet states, so a heat pump configured with a stated SCOP
performs like it. Every bin whose demand lies below the machine's minimum output carries EN 14825's cycling
degradation coefficient: for an on/off unit nearly the whole season, for an inverter only the bins below its minimum.
So the factors no longer absorb a machine's cycling losses. For example,
``ScopCalibration.of(heatpump=heatpump, scop_w35=4.6, scop_w55=3.4, part_load=PartLoadRating.of_config(config))``
returns the calibration the component applies to every heating compressor result.
"""

import math
from dataclasses import dataclass
from enum import Enum, unique
from typing import Callable, ClassVar, Dict, Optional, Protocol, Tuple

from hisim import hydronics
from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotEfficiencyCop, CompressorResult, HeatSourceType
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl, PartLoadRating
from hisim.config import ConfigurationRefusedError
from hisim.subcomponents.base import Subcomponent


class HeatingCompressor(Protocol):
    """What the EN 14825 rating asks of a compressor model: its device group and its heating operating points.

    The rating needs the operating point at every outdoor bin, and the calibration repeats the rating some hundred
    times, so both take the model itself and not its values. They know nothing else of it, so any model with these two
    members can be rated, for example :class:`CarnotCopHeatPump`.
    """

    @property
    def group_id(self) -> int:
        """Return the device group (1 for air/water, 2 for brine/water)."""

    def heating(
        self, *, source_temperature_in_celsius: float, outlet_temperature_in_celsius: float
    ) -> CompressorResult:
        """Return the heating operating point at one source and one water outlet temperature."""


@unique
class ScopApplication(str, Enum):
    """The two EN 14825 applications a datasheet rates a heat pump's SCOP for."""

    W35 = "W35"
    W55 = "W55"


class StandardizedSeasonalCop(Subcomponent):
    """The seasonal COP of a heat pump by the bin method of EN 14825, average climate.

    What a manufacturer states on the datasheet or ErP fiche is a SCOP rated this way, so
    computing the same figure for the simulated machine (:class:`CarnotCopHeatPump`: the sourced capacity
    law, the Carnot-efficiency COP) is what lets it be calibrated to it (:class:`ScopCalibration`).
    The method, in the simplified form the calibration needs:

    * the heating season is :attr:`BINS`, one outdoor temperature per bin with its hours;
    * the building's demand falls linearly from the design load at :attr:`DESIGN_TEMPERATURE` to
      zero at :attr:`HEATING_LIMIT_TEMPERATURE`;
    * the design load is the machine's thermal output at A-7/W52 divided by the part load of
      A-7, :attr:`DESIGN_SIZING_PART_LOAD` (the machine covers A-7 exactly, as EN 14825's
      reference sizing has it);
    * the outlet temperature follows the application's line, :attr:`FLOW_LINES`, through two
      points and extended beyond them;
    * the machine runs at the full-load COP it has in the bin while the demand reaches its minimum
      output; below it the bin cycles and its COP is ``COP_full * CR / (Cdh * CR + 1 - Cdh)``
      with ``CR = demand / minimum output`` (:meth:`cycling_cop`). The minimum output is the
      configuration's minimum for an inverter and the machine's full output in the bin for an
      on/off unit, whose compressor cannot modulate; Cdh is 1.0 for an inverter and 0.9 for an
      on/off unit (:class:`PartLoadRating`). Whatever the demand exceeds the machine's output is
      met by an electric back-up heater at COP 1, as is a bin whose COP, after the cycling term,
      is 1 or less.

    Source: EN 14825:2022, average climate (bins -10 to +15 °C, 4910 h) and the variable-outlet
    lines of its low- (W35) and medium-temperature (W55) applications. For a brine/water machine
    (group 2) the brine enters at :attr:`BRINE_TEMPERATURE` in every bin, EN 14825's rating
    condition. Any other device group is refused. The cycling term is what a datasheet's SCOP
    contains in every bin whose demand lies below the minimum output -- for an on/off unit nearly
    the whole season, for an inverter only the bins below its minimum -- so the calibration factor
    :class:`ScopCalibration` solves for no longer absorbs a machine's cycling losses.

    Example::

        part_load = PartLoadRating(CompressorControl.INVERTER, 2500.0)
        StandardizedSeasonalCop.of(heatpump=heatpump, application=ScopApplication.W55, part_load=part_load)
    """

    #: Outdoor bin temperature in °C and its hours in the EN 14825 average heating season.
    BINS: ClassVar[Tuple[Tuple[int, int], ...]] = (
        (-10, 1), (-9, 25), (-8, 23), (-7, 24), (-6, 27), (-5, 68), (-4, 91), (-3, 89), (-2, 165),
        (-1, 173), (0, 240), (1, 280), (2, 320), (3, 357), (4, 356), (5, 303), (6, 330), (7, 326),
        (8, 348), (9, 335), (10, 315), (11, 215), (12, 169), (13, 151), (14, 105), (15, 74),
    )

    #: Design outdoor temperature of the average climate, °C.
    DESIGN_TEMPERATURE: ClassVar[float] = -10.0

    #: Outdoor temperature at which the heating demand is zero, °C.
    HEATING_LIMIT_TEMPERATURE: ClassVar[float] = 16.0

    #: The rating point the design load is taken from: A-7/W52.
    SIZING_OUTDOOR_TEMPERATURE: ClassVar[float] = -7.0
    SIZING_FLOW_TEMPERATURE: ClassVar[float] = 52.0

    #: Part load at A-7, (-7 - 16) / (-10 - 16) ≈ 0.885: the design load is the A-7 output over it.
    DESIGN_SIZING_PART_LOAD: ClassVar[float] = (SIZING_OUTDOOR_TEMPERATURE - HEATING_LIMIT_TEMPERATURE) / (
        DESIGN_TEMPERATURE - HEATING_LIMIT_TEMPERATURE
    )

    #: Brine temperature of every bin for a brine/water machine, °C.
    BRINE_TEMPERATURE: ClassVar[float] = 0.0

    #: The coefficient of performance of the electric back-up heater, at or below which the rating uses it alone.
    BACKUP_HEATER_COP: ClassVar[float] = 1.0

    #: The device groups the rating covers, by the kind of machine each is.
    RATED_GROUPS: ClassVar[Dict[int, str]] = {1: "air/water", 2: "brine/water"}

    #: Outlet-temperature line per application, as two (outdoor °C, outlet °C) points.
    FLOW_LINES: ClassVar[Dict[ScopApplication, Tuple[Tuple[float, float], Tuple[float, float]]]] = {
        ScopApplication.W35: ((-7.0, 34.0), (12.0, 24.0)),
        ScopApplication.W55: ((-7.0, 52.0), (12.0, 30.0)),
    }

    @classmethod
    def flow_temperature_in_celsius(
        cls, *, application: ScopApplication, outdoor_temperature_in_celsius: float
    ) -> float:
        """Return the application's outlet temperature at one outdoor temperature, in °C."""
        (t_1, f_1), (t_2, f_2) = cls.FLOW_LINES[application]
        return f_1 + (f_2 - f_1) * (outdoor_temperature_in_celsius - t_1) / (t_2 - t_1)

    @classmethod
    def part_load_ratio(cls, *, outdoor_temperature_in_celsius: float) -> float:
        """Return the building's demand at one outdoor temperature as a share of the design load, dimensionless."""
        return (outdoor_temperature_in_celsius - cls.HEATING_LIMIT_TEMPERATURE) / (
            cls.DESIGN_TEMPERATURE - cls.HEATING_LIMIT_TEMPERATURE
        )

    @classmethod
    def mean_outlet_temperature_in_celsius(cls, *, application: ScopApplication) -> float:
        """Return the application's outlet temperature averaged over the season, weighted by heat, in °C.

        28.9 °C for W35 and 40.7 °C for W55: where the rating actually spends its heat, which is
        why :class:`ScopCalibration` anchors each rating's factor there.
        """
        weights = [(hours * cls.part_load_ratio(outdoor_temperature_in_celsius=outdoor), outdoor) for outdoor, hours in cls.BINS]
        return sum(
            weight * cls.flow_temperature_in_celsius(application=application, outdoor_temperature_in_celsius=outdoor)
            for weight, outdoor in weights
        ) / sum(weight for weight, _outdoor in weights)

    @classmethod
    def cycling_cop(cls, *, full_load_cop: float, capacity_ratio: float, cycling_degradation_coefficient: float) -> float:
        """Return the COP of a bin that cycles below the machine's minimum output, dimensionless.

        EN 14825:2022 degrades the full-load COP by ``CR / (Cdh * CR + 1 - Cdh)``, where the capacity ratio
        ``CR`` is the bin's demand over the machine's minimum output and Cdh is the cycling degradation
        coefficient. For example, a full-load COP of 4.0 cycling at CR 0.5 with Cdh 0.9 gives 3.636; with
        the inverter's Cdh of 1.0 it gives 4.0, and at CR 1.0 it gives 4.0 for either machine.

        Args:
            full_load_cop: The machine's COP at the bin's temperatures, dimensionless, above 0.
            capacity_ratio: Demand over minimum output, dimensionless, in (0, 1]: a bin with no demand
                does not cycle, and at 0 the inverter's Cdh of 1.0 would divide by zero.
            cycling_degradation_coefficient: Cdh, dimensionless, in (0, 1].

        Returns:
            The bin's COP, dimensionless.

        Raises:
            ValueError: If a COP, a capacity ratio or a degradation coefficient lies outside its range.
        """
        if not full_load_cop > 0.0:
            raise ValueError(f"A bin's full-load COP is above 0, got {full_load_cop!r}.")
        if not 0.0 < capacity_ratio <= 1.0:
            raise ValueError(f"A cycling bin's capacity ratio lies in (0, 1], got {capacity_ratio!r}.")
        if not 0.0 < cycling_degradation_coefficient <= 1.0:
            raise ValueError(f"Cdh lies in (0, 1], got {cycling_degradation_coefficient!r}.")
        return (
            full_load_cop
            * capacity_ratio
            / (cycling_degradation_coefficient * capacity_ratio + 1.0 - cycling_degradation_coefficient)
        )

    @classmethod
    def of(
        cls,
        *,
        heatpump: HeatingCompressor,
        application: ScopApplication,
        calibration: Optional["ScopCalibration"] = None,
        part_load: PartLoadRating,
    ) -> float:
        """Return the seasonal COP of one heat pump for one application.

        Args:
            heatpump: The compressor model (:class:`HeatingCompressor`), of device group 1 (air/water) or 2
                (brine/water); it is only read.
            application: The rating's application, which picks the outlet-temperature line.
            calibration: Applied to every call when given, so the calibrated machine is rated.
            part_load: The machine's compressor control and minimum thermal output, in W; a heat
                pump's configuration gives it through :meth:`PartLoadRating.of_config`.

        Returns:
            Heat delivered over electricity drawn across the season.

        Raises:
            ValueError: When the machine is of any other device group, for which the bins' source
                temperature is not defined here.
        """
        if heatpump.group_id not in cls.RATED_GROUPS:
            raise ValueError(
                "the EN 14825 rating here covers air/water (group 1) and brine/water (group 2) "
                f"machines only, and this one is group {heatpump.group_id:g}."
            )

        def run(outdoor: float, flow: float) -> Tuple[float, float]:
            source = outdoor if heatpump.group_id == 1 else cls.BRINE_TEMPERATURE
            result: CompressorResult = heatpump.heating(
                source_temperature_in_celsius=source,
                outlet_temperature_in_celsius=flow,
            )
            if calibration is not None:
                result = calibration.apply(result=result)
            return result.thermal_power_in_watt, result.cop

        design_load, _cop = run(cls.SIZING_OUTDOOR_TEMPERATURE, cls.SIZING_FLOW_TEMPERATURE)
        design_load /= cls.DESIGN_SIZING_PART_LOAD
        heat = 0.0
        electricity = 0.0
        for outdoor, hours in cls.BINS:
            demand = design_load * cls.part_load_ratio(outdoor_temperature_in_celsius=outdoor)
            output, cop = run(
                outdoor,
                cls.flow_temperature_in_celsius(application=application, outdoor_temperature_in_celsius=outdoor),
            )
            by_heat_pump = min(demand, output) if cop > cls.BACKUP_HEATER_COP else 0.0
            minimum_output = output
            if (
                part_load.compressor_control is CompressorControl.INVERTER
                and part_load.minimum_thermal_output_power_in_watt is not None
            ):
                minimum_output = part_load.minimum_thermal_output_power_in_watt
            if by_heat_pump and demand < minimum_output:
                cop = cls.cycling_cop(
                    full_load_cop=cop,
                    capacity_ratio=demand / minimum_output,
                    cycling_degradation_coefficient=part_load.cycling_degradation_coefficient,
                )
                if cop <= cls.BACKUP_HEATER_COP:
                    # the back-up heater rule holds after the cycling term too, which keeps each rating
                    # continuous and non-decreasing in its factor (ScopCalibration's solve rests on it)
                    by_heat_pump = 0.0
            heat += hours * demand
            electricity += hours * ((by_heat_pump / cop if by_heat_pump else 0.0) + demand - by_heat_pump)
        return heat / electricity


@dataclass(frozen=True, kw_only=True)
class ScopCalibration(Subcomponent):
    """Scales a heat pump's COP to the SCOP its datasheet states (hisim-component-physics-4g9.15).

    The simulated machine's COP is the Carnot-efficiency law fitted to the whole Keymark population
    of its source type (:class:`CarnotEfficiencyCop`), so uncalibrated it is the average certified
    unit. A stated standardised SCOP says how much better or worse the real unit is. Every heating
    call multiplies the COP by a factor for its own outlet temperature and divides the compressor's
    electricity by it; the thermal output is unchanged, so the building gets the same heat for
    less or more electricity. The factors are solved (:meth:`of`) so that the calibrated machine,
    rated by :class:`StandardizedSeasonalCop`, gives exactly the stated SCOPs.

    * Both ratings stated: the factor is linear in the outlet temperature between the two
      :attr:`ANCHORS` and held at the nearer anchor's value outside. The anchors are the
      heat-weighted mean outlets of the two rating lines (28.9 and 40.7 °C), where each rating
      spends its heat; anchoring at the nominal 35 / 55 °C instead is ill-conditioned and drives
      the 55 °C factor to 0.2–0.5 for wide pairs (decision with Noah, 2026-09-23; the check against
      measured units is hisim-x2mu).
    * One stated: its factor at both anchors, so everywhere.
    * None stated: 1 at both anchors, which changes nothing (:meth:`uncalibrated`).
    * The compressor has no heating rod of its own (:class:`CarnotCopHeatPump`), so every heating
      call is the compressor's and is scaled.
    * Cooling is out of scope: the Carnot-efficiency EER is not calibrated.
    * The bin method applies EN 14825's Cdh in the bins where the machine cycles below its minimum
      output (:class:`PartLoadRating`), so the factor is calibrated to a datasheet SCOP that already
      contains those losses; the simulated machine books what each start costs instead (:class:`StartUpProfile`).

    What the solve rests on: each rating is continuous and non-decreasing in each factor (a bin
    whose calibrated COP falls to 1 switches to the back-up heater at COP 1, which draws the same
    electricity, so there is no jump); it is 1 when the factors are so small that every bin runs
    its back-up heater, and however large they grow it stays bounded by the back-up heater's share
    of the season, which no factor scales. So a bracketed solve finds a rating's factor whenever
    one exists, and a stated SCOP outside what the fit can reach is refused by name.

    Example::

        calibration = ScopCalibration.of(heatpump=heatpump, scop_w35=4.6, scop_w55=3.4, part_load=part_load)
        calibration.apply(
            result=heatpump.heating(source_temperature_in_celsius=2.0, outlet_temperature_in_celsius=35.0)
        )
    """

    #: The largest standardised SCOP a machine may be stated with, dimensionless.
    MAXIMUM_STANDARDIZED_SCOP: ClassVar[float] = 10.0

    #: How close the calibrated rating must come to the stated SCOP.
    TOLERANCE: ClassVar[float] = 1e-5

    #: The factors the solve searches between. At 0.001 no calibrated COP comes near 1, so every bin
    #: runs its back-up heater and the rating is 1; at 1000 the compressor draws a thousandth of
    #: its electricity, and the back-up heater's share is all that still bounds a rating.
    MINIMUM_FACTOR: ClassVar[float] = 1e-3
    MAXIMUM_FACTOR: ClassVar[float] = 1e3

    #: The rounds one bracketed solve may take; the Illinois method needs twenty to thirty.
    MAXIMUM_ITERATIONS: ClassVar[int] = 100

    #: How many temperatures along the tank's rise the COP of a hot-water charge is taken at; ten times as many change it
    #: by less than 0.1 %, even for a rise from 20 to 90 °C.
    POINTS_ALONG_THE_TANK_S_RISE: ClassVar[int] = 20
    #: The outlet temperatures the W35 and the W55 factor hold at, °C (28.9 and 40.7): the
    #: heat-weighted mean outlets of the two rating lines, computed once.
    ANCHORS: ClassVar[Tuple[float, float]] = (
        StandardizedSeasonalCop.mean_outlet_temperature_in_celsius(application=ScopApplication.W35),
        StandardizedSeasonalCop.mean_outlet_temperature_in_celsius(application=ScopApplication.W55),
    )

    #: The factor on the COP at the W35 anchor's outlet temperature and below, dimensionless.
    factor_at_w35_anchor: float
    #: The factor on the COP at the W55 anchor's outlet temperature and above, dimensionless.
    factor_at_w55_anchor: float

    def __post_init__(self) -> None:
        """Refuse a factor no COP can be multiplied by.

        Raises:
            ValueError: If a factor is not finite or not above 0.
        """
        for name, factor in (
            ("factor_at_w35_anchor", self.factor_at_w35_anchor),
            ("factor_at_w55_anchor", self.factor_at_w55_anchor),
        ):
            if not 0.0 < factor < math.inf:
                raise ValueError(f"ScopCalibration.{name} must be finite and above 0, got {factor!r}.")

    @classmethod
    def uncalibrated(cls) -> "ScopCalibration":
        """Return the calibration of a machine without a stated SCOP: a factor of 1 at every outlet temperature."""
        return cls(factor_at_w35_anchor=1.0, factor_at_w55_anchor=1.0)

    @classmethod
    def of(
        cls,
        *,
        heatpump: HeatingCompressor,
        scop_w35: Optional[float],
        scop_w55: Optional[float],
        machine: str = "the Carnot-efficiency COP",
        part_load: PartLoadRating,
    ) -> "ScopCalibration":
        """Return the factors that bring the machine, rated by the bin method, to the stated SCOPs.

        One rating: its factor is the root of ``rated(factor) = stated`` (:meth:`solve`). Two
        ratings: for a given W55 factor the W35 factor that rates W35 exactly is solved, and the
        W55 rating of that pair rises with the W55 factor (the W55 factor moves the W55 line's hot
        bins more than the W35 factor it displaces moves its mild ones; checked on the pooled
        air/water and brine/water laws for W35 ratings from 1.1 to 10 over the whole factor range,
        and on the Carnot-efficiency law of both source types for the pairs of the tests), so the
        W55 factor is solved on it in turn. A single ratio ``stated / rated`` is not exact:
        the back-up heater's share of the season is not scaled, and with two ratings each factor
        reaches into the other rating's line. A typical pair takes a few hundred ratings, some tens
        of milliseconds.

        Args:
            heatpump: The compressor model (:class:`HeatingCompressor`), of device group 1 or 2, only read.
            scop_w35: The stated W35 rating, or ``None``.
            scop_w55: The stated W55 rating, or ``None``.
            machine: How a refusal names the machine, e.g. "the air/water Carnot-efficiency COP".
            part_load: The machine's compressor control and minimum thermal output, in W, applied to
                every rating of the solve (:meth:`PartLoadRating.of_config`).

        Returns:
            The calibration; :meth:`uncalibrated` when neither rating is stated.

        Raises:
            ConfigurationRefusedError: When the W55 rating exceeds the W35 one: each may be valid, their combination
                is not.
            ValueError: When a stated SCOP is not above 1 and at most :attr:`MAXIMUM_STANDARDIZED_SCOP`, or when no
                factors between :attr:`MINIMUM_FACTOR` and :attr:`MAXIMUM_FACTOR` reach the stated SCOPs; the message
                names the rating that cannot be met and the limit the fit reaches.
        """
        stated = {
            application: float(value)
            for application, value in ((ScopApplication.W35, scop_w35), (ScopApplication.W55, scop_w55))
            if value is not None
        }
        if not stated:
            return cls.uncalibrated()
        for application, value in stated.items():
            if not 1.0 < value <= cls.MAXIMUM_STANDARDIZED_SCOP:
                raise ValueError(
                    f"the stated {application.value} SCOP is {value}; a standardised SCOP is above 1 and at most "
                    f"{cls.MAXIMUM_STANDARDIZED_SCOP}."
                )
        if scop_w35 is not None and scop_w55 is not None and scop_w55 > scop_w35:
            raise ConfigurationRefusedError(
                f"the W55 SCOP {scop_w55} is above the W35 SCOP {scop_w35}; a unit rated for 55 °C water cannot "
                "outperform its 35 °C rating."
            )
        ratings = " and ".join(f"{application.value} {value}" for application, value in stated.items())
        refused = f"the stated SCOP{'s' if len(stated) > 1 else ''} {ratings} cannot be met: "
        lowest, highest = cls.MINIMUM_FACTOR, cls.MAXIMUM_FACTOR
        if len(stated) == 1:
            ((application, target),) = stated.items()

            def single(factor: float) -> float:
                """Return the rating of this application with one factor."""
                return StandardizedSeasonalCop.of(
                    heatpump=heatpump,
                    application=application,
                    calibration=cls(factor_at_w35_anchor=factor, factor_at_w55_anchor=factor),
                    part_load=part_load,
                )

            at_lowest, at_highest = single(lowest), single(highest)
            if target <= at_lowest:
                raise ValueError(
                    refused
                    + cls.unreachable(
                        machine=machine, application=application, limit=at_lowest, above=False, factor_above=False, anchor=None
                    )
                )
            if target >= at_highest:
                raise ValueError(
                    refused
                    + cls.unreachable(
                        machine=machine, application=application, limit=at_highest, above=True, factor_above=True, anchor=None
                    )
                )
            factor = cls.solve(rating=single, target=target, tolerance=cls.TOLERANCE / 10)
            return cls(factor_at_w35_anchor=factor, factor_at_w55_anchor=factor)

        w35, w55 = stated[ScopApplication.W35], stated[ScopApplication.W55]

        def rated(application: ScopApplication, factor_w35: float, factor_w55: float) -> float:
            calibration = cls(factor_at_w35_anchor=factor_w35, factor_at_w55_anchor=factor_w55)
            return StandardizedSeasonalCop.of(
                heatpump=heatpump, application=application, calibration=calibration, part_load=part_load
            )

        def w35_factor(factor_w55: float) -> float:
            # Solved finer than the outer solve's tolerance, so its rest does not stall that solve.
            return cls.solve(
                rating=lambda factor: rated(ScopApplication.W35, factor, factor_w55), target=w35, tolerance=cls.TOLERANCE / 1000
            )

        def w55_rating(factor_w55: float) -> float:
            return rated(ScopApplication.W55, w35_factor(factor_w55), factor_w55)

        highest_w35 = rated(ScopApplication.W35, highest, highest)
        if w35 >= highest_w35:
            raise ValueError(
                refused
                + cls.unreachable(
                    machine=machine, application=ScopApplication.W35, limit=highest_w35, above=True, factor_above=True, anchor=None
                )
            )
        # The W55 factors at which some W35 factor in range still rates W35 exactly: from where the
        # highest W35 factor just reaches it to where the lowest one just does.
        first = cls.solve(
            rating=lambda factor: rated(ScopApplication.W35, highest, factor), target=w35, tolerance=cls.TOLERANCE / 1000
        )
        last = cls.solve(
            rating=lambda factor: rated(ScopApplication.W35, lowest, factor), target=w35, tolerance=cls.TOLERANCE / 1000
        )
        condition = f"with W35 at {w35}, "
        lowest_w55 = w55_rating(first)
        if w55 <= lowest_w55:
            # At the lowest W55 factor the W55 factor itself would have to go lower; above it, the W35
            # factor that holds W35 would have to go above the range.
            anchor, beyond = (ScopApplication.W55, False) if first <= lowest else (ScopApplication.W35, True)
            raise ValueError(
                refused
                + condition
                + cls.unreachable(
                    machine=machine,
                    application=ScopApplication.W55,
                    limit=lowest_w55,
                    above=False,
                    factor_above=beyond,
                    anchor=anchor,
                )
            )
        highest_w55 = w55_rating(last)
        if w55 >= highest_w55:
            # Mirrored: the W55 factor would have to go higher, or the W35 factor below the range.
            anchor, beyond = (ScopApplication.W55, True) if last >= highest else (ScopApplication.W35, False)
            raise ValueError(
                refused
                + condition
                + cls.unreachable(
                    machine=machine,
                    application=ScopApplication.W55,
                    limit=highest_w55,
                    above=True,
                    factor_above=beyond,
                    anchor=anchor,
                )
            )
        factor_w55 = cls.solve(rating=w55_rating, target=w55, tolerance=cls.TOLERANCE / 10)
        return cls(factor_at_w35_anchor=w35_factor(factor_w55), factor_at_w55_anchor=factor_w55)

    @classmethod
    def unreachable(
        cls,
        *,
        machine: str,
        application: ScopApplication,
        limit: float,
        above: bool,
        factor_above: bool,
        anchor: Optional[ScopApplication],
    ) -> str:
        """Return the sentence that refuses one rating beyond what the fit reaches.

        Args:
            machine: How the sentence names the fit.
            application: The rating that cannot be met.
            limit: The furthest the fit rates it.
            above: Whether the stated rating is above that limit (else below it).
            factor_above: Whether reaching it would need a factor above :attr:`MAXIMUM_FACTOR`
                (else below :attr:`MINIMUM_FACTOR`).
            anchor: The anchor whose factor would have to leave the range, or ``None`` for a
                single rating, whose factor holds everywhere.
        """
        bound = f"above {cls.MAXIMUM_FACTOR:g}" if factor_above else f"below {cls.MINIMUM_FACTOR:g}"
        where = ""
        if anchor is not None:
            temperature = cls.ANCHORS[0 if anchor is ScopApplication.W35 else 1]
            where = f" at the {anchor.value} anchor ({temperature:.1f} °C)"
        sentence = (
            f"{machine} cannot rate {'above' if above else 'below'} {application.value} {limit:.2f}; a "
            f"{'higher' if above else 'lower'} {application.value} rating would need a factor {bound}{where}"
        )
        if above and factor_above and anchor in (None, application):
            sentence += ", and the back-up heater's share of the season, which no factor scales, caps it there"
        return sentence + "."

    @classmethod
    def solve(cls, *, rating: Callable[[float], float], target: float, tolerance: float) -> float:
        """Return the factor at which a non-decreasing rating meets a target, to a tolerance.

        The Illinois method (regula falsi that halves the stale end's miss when the same end moves
        twice) on the factor's logarithm between :attr:`MINIMUM_FACTOR` and :attr:`MAXIMUM_FACTOR`;
        a step that would leave the bracket bisects instead. A target the rating does not cross
        in that range returns the nearer bound: the callers check the bounds first where a miss
        must be refused, and the nested solve relies on the clamp.

        Raises:
            RuntimeError: When :attr:`MAXIMUM_ITERATIONS` rounds pass without meeting the
                tolerance, which a continuous rating does not allow.
        """
        low, high = math.log(cls.MINIMUM_FACTOR), math.log(cls.MAXIMUM_FACTOR)
        miss_low = rating(cls.MINIMUM_FACTOR) - target
        if miss_low >= 0:
            return cls.MINIMUM_FACTOR
        miss_high = rating(cls.MAXIMUM_FACTOR) - target
        if miss_high <= 0:
            return cls.MAXIMUM_FACTOR
        moved = 0
        for _round in range(cls.MAXIMUM_ITERATIONS):
            point = (low * miss_high - high * miss_low) / (miss_high - miss_low)
            if not low < point < high:
                point = (low + high) / 2
            miss = rating(math.exp(point)) - target
            if abs(miss) < tolerance:
                return math.exp(point)
            if miss < 0:
                low, miss_low = point, miss
                if moved < 0:
                    miss_high /= 2
                moved = -1
            else:
                high, miss_high = point, miss
                if moved > 0:
                    miss_low /= 2
                moved = 1
        raise RuntimeError(
            f"the SCOP calibration's solve for a rating of {target} did not converge in "
            f"{cls.MAXIMUM_ITERATIONS} rounds (bracket {math.exp(low):.6g} to {math.exp(high):.6g})."
        )

    def factor(self, *, outlet_temperature_in_celsius: float) -> float:
        """Return the factor for one outlet temperature in °C: linear between the anchors, held outside."""
        low_temperature, high_temperature = self.ANCHORS
        low_factor, high_factor = self.factor_at_w35_anchor, self.factor_at_w55_anchor
        if outlet_temperature_in_celsius <= low_temperature:
            return low_factor
        if outlet_temperature_in_celsius >= high_temperature:
            return high_factor
        return low_factor + (high_factor - low_factor) * (outlet_temperature_in_celsius - low_temperature) / (
            high_temperature - low_temperature
        )

    def cop_while_the_tank_warms(
        self,
        *,
        source_type: HeatSourceType,
        source_temperature_in_celsius: float,
        start_temperature_in_celsius: float,
        end_temperature_in_celsius: float,
        lift_in_kelvin: float,
        supply_limit_in_celsius: float,
    ) -> float:
        """Return the compressor's COP over a hot-water charge that warms the tank from a start to an end temperature.

        Each kilowatt hour of heat costs ``1 / COP`` at the outlet the tank has at that moment, so the COP of the charge is
        the inverse of the mean of ``1 / COP`` over the rise, taken at :attr:`POINTS_ALONG_THE_TANK_S_RISE` temperatures
        spread evenly. The outlet is the tank's temperature plus the lift, at most the supply limit and never below the
        tank. For example, the uncalibrated air/water machine at 2 °C outside that warms a tank from 40 to 50 °C with a
        lift of 5 K has a COP of 2.78, between 3.02 at the start and 2.58 at the end.

        Args:
            source_type: The kind of source, which picks the law's parameters.
            source_temperature_in_celsius: The source temperature, in °C.
            start_temperature_in_celsius: The tank's temperature at the start of the step, in °C.
            end_temperature_in_celsius: The tank's temperature at the end of the step, in °C.
            lift_in_kelvin: By how much the machine warms the water that passes it, in K.
            supply_limit_in_celsius: The highest supply temperature of the charge, in °C.

        Returns:
            The COP, dimensionless.
        """
        rise_in_kelvin = end_temperature_in_celsius - start_temperature_in_celsius
        electricity_per_heat = 0.0
        for point in range(self.POINTS_ALONG_THE_TANK_S_RISE):
            tank_in_celsius = start_temperature_in_celsius + (point + 0.5) / self.POINTS_ALONG_THE_TANK_S_RISE * rise_in_kelvin
            outlet_in_celsius = hydronics.throttled_supply_temperature_c(
                unthrottled_supply_c=tank_in_celsius + lift_in_kelvin, return_c=tank_in_celsius, supply_limit_c=supply_limit_in_celsius
            )
            cop = CarnotEfficiencyCop.cop(source_type, source_temperature_in_celsius, outlet_in_celsius) * self.factor(
                outlet_temperature_in_celsius=outlet_in_celsius
            )
            electricity_per_heat += 1.0 / cop
        return self.POINTS_ALONG_THE_TANK_S_RISE / electricity_per_heat

    def apply(self, *, result: CompressorResult) -> CompressorResult:
        """Return a compressor's operating point with the calibration applied.

        In heating (``result.cop > 0``) the COP is multiplied by the factor at the operating point's outlet and
        the electrical power divided by it; the thermal power stays. For example, a W55 factor of 0.8 turns a COP
        of 3.0 at 6 kW into 2.4, and 2.0 kW of electricity into 2.5 kW. At a factor of 1, and in cooling, the
        operating point is returned unchanged.

        Args:
            result: The compressor's operating point at one source and one outlet temperature.

        Returns:
            The calibrated operating point.
        """
        if result.cop <= 0.0:
            return result
        factor = self.factor(outlet_temperature_in_celsius=result.outlet_temperature_in_celsius)
        if factor == 1.0:
            return result
        return CompressorResult(
            outlet_temperature_in_celsius=result.outlet_temperature_in_celsius,
            mass_flow_in_kg_per_second=result.mass_flow_in_kg_per_second,
            thermal_power_in_watt=result.thermal_power_in_watt,
            electrical_power_in_watt=result.electrical_power_in_watt / factor,
            cop=result.cop * factor,
            eer=result.eer,
        )
