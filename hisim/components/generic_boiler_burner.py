"""Burner modulation, combustion efficiency curve, firing value object, and minimum burner times."""

import dataclasses
import math
from dataclasses import dataclass
from enum import Enum, unique
from typing import ClassVar, Dict, List, NamedTuple, Optional, Tuple

from hisim import hydronics, loadtypes as lt
from hisim.physics_constants import PhysicsConfig
from hisim.subcomponents.base import Subcomponent


@unique
class BoilerType(str, Enum):
    """Set Boiler Types.

    CONVENTIONAL uses only the heat of combustion, i.e. the lower heating value
    of the fuel; CONDENSING additionally recovers the heat of the water vapour
    in the waste gases, i.e. the higher heating value. The type picks the basis
    of the boiler's efficiency curve (:meth:`BoilerEfficiencySources.curve_basis`),
    not the basis its fuel is reported on, which is the fuel's own. Every member carries its
    own name as its value so that a serialized boiler configuration names the
    type explicitly instead of encoding it as an integer.
    """

    CONVENTIONAL = "CONVENTIONAL"
    CONDENSING = "CONDENSING"


@unique
class BoilerVintage(str, Enum):
    """Which generation of boilers an efficiency row describes, chosen by the boiler's installation year.

    IWU 2002 tabulates existing boilers by decade of installation, the 1970s, 1980s and 1990s (Tab. 2 and Tab. 3).
    A boiler with no stated installation year, or one installed from 2000 on, is a current boiler and takes the
    efficiency of a current product's Ecodesign fiche (owner decision of 2026-10-20). For example, 1975 is
    ``SEVENTIES``, 1990 and 1999 are ``NINETIES``, 2000 and ``None`` are ``CURRENT``.
    """

    SEVENTIES = "SEVENTIES"
    EIGHTIES = "EIGHTIES"
    NINETIES = "NINETIES"
    CURRENT = "CURRENT"

    @classmethod
    def of_installation_year(cls, installation_year: Optional[int]) -> "BoilerVintage":
        """Return the vintage of a boiler installed in a year, or of a current boiler when the year is ``None``.

        Args:
            installation_year: The year the boiler was installed, or ``None`` when it is not stated.

        Returns:
            The vintage whose efficiency row the boiler takes.
        """
        if installation_year is None or installation_year >= InstallationYearBands.FIRST_YEAR_OF_CURRENT_BOILERS:
            return cls.CURRENT
        if installation_year >= InstallationYearBands.FIRST_YEAR_OF_THE_NINETIES:
            return cls.NINETIES
        if installation_year >= InstallationYearBands.FIRST_YEAR_OF_THE_EIGHTIES:
            return cls.EIGHTIES
        return cls.SEVENTIES


class InstallationYearBands:
    """The first installation year of each :class:`BoilerVintage`, a namespace of class constants.

    IWU 2002 groups existing boilers by decade ("70er / 80er / 90er Jahre", Tab. 2 and Tab. 3); its newest row is
    the 1990s, so a boiler installed from 2000 on is a current boiler (owner decision of 2026-10-20). A year before
    1980 takes the 1970s row.
    """

    #: First year of IWU 2002's "80er Jahre" rows.
    FIRST_YEAR_OF_THE_EIGHTIES: ClassVar[int] = 1980
    #: First year of IWU 2002's "90er Jahre" rows.
    FIRST_YEAR_OF_THE_NINETIES: ClassVar[int] = 1990
    #: First year a boiler takes a current product's Ecodesign fiche: IWU 2002's newest rows end with the 1990s.
    FIRST_YEAR_OF_CURRENT_BOILERS: ClassVar[int] = 2000


@dataclass(frozen=True)
class EfficiencyTestPoints:
    """One source's two test points of a boiler type: its efficiency at full load and at 30 % load.

    The full-load point is taken at a 60 °C return (80/60 °C, the "high-temperature regime" of Regulation (EU)
    813/2013, Annex II, Table 1 footnote, which is the 70 °C mean boiler water temperature of Directive 92/42/EEC and
    IWU 2002 Tab. 2). The 30 % point is taken at a 30 °C return for a condensing boiler (813/2013, same footnote; IWU
    2002 Tab. 3 states a 30 °C mean boiler temperature, read here as the return). A non-condensing boiler has no
    return-temperature term, so its test temperatures do not enter its curve. For example, the Vitodens 200-W fiche
    gives ``EfficiencyTestPoints(0.877, 0.978, lt.CalorificBasis.GROSS, 0.0030)``.
    """

    #: The efficiency at full load (100 % of the rated output), dimensionless, on :attr:`calorific_basis`.
    efficiency_at_full_load: float
    #: The efficiency at 30 % load, dimensionless, on :attr:`calorific_basis`.
    efficiency_at_part_load: float
    #: The calorific value both efficiencies are stated on.
    calorific_basis: lt.CalorificBasis
    #: The efficiency a condensing boiler gains per kelvin its return is below the full-load test return, on the
    #: GCV, per K; 0 for a non-condensing boiler.
    condensing_gain_on_gross_basis_per_kelvin: float = 0.0
    #: Whether the points are IWU 2002's 20 kW values that IWU's eq. 2-1 moves to the boiler's size.
    follows_size_law: bool = False


@dataclass(frozen=True, kw_only=True)
class CombustionEfficiencyCurve(Subcomponent):
    """A boiler's combustion efficiency over its load and its return temperature, on one calorific basis.

    The combustion efficiency is the heat into the water over the fuel power. :meth:`BoilerEfficiencySources.curve`
    states it on the boiler's curve basis (:meth:`BoilerEfficiencySources.curve_basis`); the boiler burns by it on the
    basis its fuel is reported on (:meth:`BurnerModulation.on_reported_basis`). The load ratio ``beta`` is the
    burner (fuel) power over the maximal burner power. The curve passes through the two test points: ``eta_100`` at full load and the 60 °C test
    return, ``eta_30`` at 30 % load and the 30 °C test return. Between them it is linear in load, and a condensing
    boiler gains ``g`` per kelvin its return is below 60 °C (BRE, SAP 10 Technical Paper S10TP-12 issue 1.2, 2023:
    0.30 percentage points per kelvin on the GCV for gas, §4.5, and 0.20 for oil, Fig. 2):

    ``eta(beta, T) = eta_100 + (eta_30 - eta_100 - g (60 - 30)) (1 - beta) / 0.7 + g (60 - T)``

    with ``beta`` limited to ``[0.3, 1]`` and ``T`` to ``[30, 60]`` °C. Below 30 % load the burner keeps its 30 %
    value: the standards measure no lower point, and cycling losses are not modelled. Outside the two test returns
    the condensing gain stays constant: above 60 °C natural gas condenses almost nothing (dew point about 55 °C, oil
    about 47 °C), and below 30 °C both standards are silent. For example, the Vitodens curve (0.877, 0.978,
    g = 0.0030) gives ``0.877 + (0.978 - 0.877 - 0.09) * 0.5 / 0.7 + 0.0030 * 20 = 0.945`` at half load and a 40 °C
    return.
    """

    #: The return temperature of the full-load test point, in °C: 813/2013, Annex II, Table 1, footnote (80/60 °C).
    RETURN_TEMPERATURE_AT_FULL_LOAD_TEST_IN_CELSIUS: ClassVar[float] = 60.0
    #: The return temperature of a condensing boiler's 30 % test point, in °C: 813/2013, Annex II, Table 1, footnote.
    RETURN_TEMPERATURE_AT_PART_LOAD_TEST_IN_CELSIUS: ClassVar[float] = 30.0
    #: The load ratio of the part-load test point, dimensionless: 30 % of the rated output (92/42/EEC Art. 5,
    #: 813/2013 Annex II, 2015/1189 Annex I).
    PART_LOAD_TEST_RATIO: ClassVar[float] = 0.3
    #: The weight of the 30 % point in the active-mode seasonal efficiency, dimensionless: ``eta_son = 0,85 x eta_1
    #: + 0,15 x eta_4``, Commission communication 2014/C 207/02, point 4.3(a) (for 813/2013), and Regulation (EU)
    #: 2015/1189, Annex IV, point 4(b) (``eta_son = 0,85 x eta_p + 0,15 x eta_n``).
    SEASONAL_WEIGHT_OF_PART_LOAD: ClassVar[float] = 0.85
    #: The weight of the full-load point in the same sum, dimensionless.
    SEASONAL_WEIGHT_OF_FULL_LOAD: ClassVar[float] = 0.15
    #: The highest efficiency a curve may reach on any calorific basis, dimensionless. A boiler gives at most the
    #: fuel's GCV as heat, so on the NCV its efficiency ends at the fuel's GCV over its NCV; hydrogen has the largest
    #: of HiSim's fuels, 1.182.
    HIGHEST_POSSIBLE_EFFICIENCY: ClassVar[float] = 1.2

    #: ``eta_100``: the efficiency at full load and the full-load test return, dimensionless.
    efficiency_at_full_load: float
    #: ``eta_30``: the efficiency at 30 % load and the part-load test return, dimensionless.
    efficiency_at_part_load: float
    #: ``g``: the efficiency gained per kelvin of return below the full-load test return, per K; 0 when the boiler
    #: does not condense.
    condensing_gain_per_kelvin: float = 0.0

    def __post_init__(self) -> None:
        """Refuse a curve that gives an impossible efficiency anywhere, or a negative condensing gain.

        Two plausible test points are not enough: with 0.9 at full load, 0.4 at 30 % load and a gain of 0.05 per K the
        curve gives -1.1 at 30 % load on a 60 °C return. So the efficiency is checked at every corner of the curve
        (:meth:`corner_efficiencies`), between which it is linear.

        Raises:
            ValueError: If the condensing gain is negative or not finite, or if the curve's efficiency anywhere is not
                above 0 and at most :attr:`HIGHEST_POSSIBLE_EFFICIENCY`; so also if a test point is not finite.
        """
        if not 0.0 <= self.condensing_gain_per_kelvin < math.inf:
            raise ValueError(
                f"CombustionEfficiencyCurve.condensing_gain_per_kelvin must be finite and at least 0 per K, "
                f"got {self.condensing_gain_per_kelvin!r}."
            )
        for (load_ratio, return_in_celsius), efficiency in self.corner_efficiencies().items():
            if not 0.0 < efficiency <= self.HIGHEST_POSSIBLE_EFFICIENCY:
                raise ValueError(
                    f"CombustionEfficiencyCurve must stay above 0 and at most {self.HIGHEST_POSSIBLE_EFFICIENCY}, but "
                    f"its efficiency is {efficiency!r} at a load ratio of {load_ratio} on a {return_in_celsius} °C "
                    f"return, with {self.efficiency_at_full_load!r} at full load, {self.efficiency_at_part_load!r} at "
                    f"30 % load and a condensing gain of {self.condensing_gain_per_kelvin!r} per K."
                )

    def efficiency_at(self, *, load_ratio: float, return_temperature_in_celsius: float) -> float:
        """Return the combustion efficiency at a load ratio and a return temperature, dimensionless.

        Args:
            load_ratio: The burner power over the maximal burner power, dimensionless; limited to [0.3, 1].
            return_temperature_in_celsius: The return temperature of the circuit the burner fires, in °C; limited to
                the two test returns, [30, 60] °C.

        Returns:
            The share of the fuel power that becomes heat.
        """
        full_load_return_in_celsius = self.RETURN_TEMPERATURE_AT_FULL_LOAD_TEST_IN_CELSIUS
        part_load_return_in_celsius = self.RETURN_TEMPERATURE_AT_PART_LOAD_TEST_IN_CELSIUS
        test_return_difference_in_kelvin = full_load_return_in_celsius - part_load_return_in_celsius
        limited_load_ratio = min(max(load_ratio, self.PART_LOAD_TEST_RATIO), 1.0)
        limited_return_in_celsius = min(
            max(return_temperature_in_celsius, part_load_return_in_celsius), full_load_return_in_celsius
        )
        load_term = (
            (
                self.efficiency_at_part_load
                - self.efficiency_at_full_load
                - self.condensing_gain_per_kelvin * test_return_difference_in_kelvin
            )
            * (1.0 - limited_load_ratio)
            / (1.0 - self.PART_LOAD_TEST_RATIO)
        )
        return_term = self.condensing_gain_per_kelvin * (full_load_return_in_celsius - limited_return_in_celsius)
        return float(self.efficiency_at_full_load + load_term + return_term)

    def active_mode_seasonal_efficiency(self) -> float:
        """Return the Ecodesign active-mode seasonal efficiency of the curve, ``0.85 eta_30 + 0.15 eta_100``.

        It is the weighted average both regulations define for a fuel boiler (813/2013 through the communication
        2014/C 207/02, point 4.3(a); 2015/1189, Annex IV, point 4(b)), on the curve's own calorific basis. For
        example, the Vitodens curve gives ``0.85 * 0.978 + 0.15 * 0.877 = 0.963``.

        Returns:
            The active-mode seasonal efficiency, dimensionless.
        """
        return (
            self.SEASONAL_WEIGHT_OF_PART_LOAD * self.efficiency_at_part_load
            + self.SEASONAL_WEIGHT_OF_FULL_LOAD * self.efficiency_at_full_load
        )

    def corner_efficiencies(self) -> Dict[Tuple[float, float], float]:
        """Return the efficiency at each corner of the curve: full or 30 % load, on a 30 °C or a 60 °C return.

        The curve is linear in both limited arguments, so its lowest and its highest efficiency each lie on a corner.

        Returns:
            The efficiency, dimensionless, by load ratio, dimensionless, and return temperature, in °C.
        """
        return {
            (load_ratio, return_in_celsius): self.efficiency_at(
                load_ratio=load_ratio, return_temperature_in_celsius=return_in_celsius
            )
            for load_ratio in (self.PART_LOAD_TEST_RATIO, 1.0)
            for return_in_celsius in (
                self.RETURN_TEMPERATURE_AT_PART_LOAD_TEST_IN_CELSIUS,
                self.RETURN_TEMPERATURE_AT_FULL_LOAD_TEST_IN_CELSIUS,
            )
        }

    def highest_efficiency(self) -> float:
        """Return the highest efficiency anywhere on the curve, dimensionless (:meth:`corner_efficiencies`)."""
        return max(self.corner_efficiencies().values())

    def scaled(self, *, factor: float) -> "CombustionEfficiencyCurve":
        """Return the curve multiplied by a factor everywhere: both test points and the condensing gain.

        Args:
            factor: The dimensionless factor, finite and above 0.

        Returns:
            The scaled curve, whose efficiency at every load and return is ``factor`` times this one's.

        Raises:
            ValueError: If ``factor`` is not finite or not above 0, or if the scaled curve gives an impossible efficiency.
        """
        if not 0.0 < factor < math.inf:
            raise ValueError(f"CombustionEfficiencyCurve.scaled needs a finite factor above 0, got {factor!r}.")
        return CombustionEfficiencyCurve(
            efficiency_at_full_load=self.efficiency_at_full_load * factor,
            efficiency_at_part_load=self.efficiency_at_part_load * factor,
            condensing_gain_per_kelvin=self.condensing_gain_per_kelvin * factor,
        )


@dataclass(frozen=True, kw_only=True)
class BurnerModulation(Subcomponent):
    """A boiler burner's power band and its combustion efficiency across it, on the basis its fuel is reported on.

    The burner modulates between a minimal and a maximal power. Its combustion efficiency, the share of the fuel
    power that becomes heat, follows the boiler's :class:`CombustionEfficiencyCurve` over the load ratio, the burner
    power over the maximal power, and the return temperature of the circuit it fires. A subcomponent built once from
    the boiler's configuration (:meth:`on_reported_basis`), so its methods are pure functions of their arguments. For
    example, a 2-20 kW band on the current condensing gas curve burns at 0.945 at 10 kW on a 40 °C return.
    """

    #: The lowest power the burner modulates down to, in W.
    minimal_power_in_watt: float
    #: The highest power the burner reaches, in W, above 0.
    maximal_power_in_watt: float
    #: The combustion efficiency over load and return temperature, on the same calorific basis as the two powers.
    efficiency_curve: CombustionEfficiencyCurve

    def __post_init__(self) -> None:
        """Refuse a power band that is not ``0 <= minimal <= maximal`` with a finite maximal power above 0.

        Raises:
            ValueError: If the maximal power is not finite or not above 0 W
                (:meth:`BoilerEfficiencySources.require_finite_positive_power`), or if the minimal power is not a
                number from 0 W to the maximal power.
        """
        BoilerEfficiencySources.require_finite_positive_power(self.maximal_power_in_watt)
        if not 0.0 <= self.minimal_power_in_watt <= self.maximal_power_in_watt:
            raise ValueError(
                f"BurnerModulation.minimal_power_in_watt must lie from 0 W to the maximal power of "
                f"{self.maximal_power_in_watt!r} W, got {self.minimal_power_in_watt!r}."
            )

    @classmethod
    def on_reported_basis(
        cls,
        *,
        minimal_power_in_watt: float,
        maximal_power_in_watt: float,
        curve_on_curve_basis: CombustionEfficiencyCurve,
        reported_over_curve_basis: float,
    ) -> "BurnerModulation":
        """Return the burner with its power band and curve moved from the boiler's curve basis to the reported basis.

        The configured burner powers and the curve are stated on the boiler's curve basis
        (:meth:`BoilerEfficiencySources.curve_basis`); the boiler reports its fuel on the fuel's basis
        (:meth:`hisim.loadtypes.CalorificBasis.reported_for`). The burner multiplies both powers by ``k``, the kWh on
        the reported basis per kWh on the curve basis (:meth:`BoilerEfficiencySources.reported_over_curve_basis`), and
        divides the curve by it. The heat at every control signal, ``P eta``, stays what it is on the curve basis; the
        fuel it burns is ``k`` times the fuel on the curve basis. For example, a 20 kW current conventional gas boiler
        (curve on the NCV, ``eta_100`` = 0.937) becomes a 22.19 kW burner on the GCV with ``eta_100`` = 0.845, and
        makes 18.74 kW of heat at full power on either basis.

        Args:
            minimal_power_in_watt: The configured minimal burner power, in W, on the curve basis.
            maximal_power_in_watt: The configured maximal burner power, in W, on the curve basis.
            curve_on_curve_basis: The boiler's curve on its curve basis (:meth:`BoilerEfficiencySources.curve`).
            reported_over_curve_basis: ``k``, dimensionless, finite and above 0.

        Returns:
            The burner whose powers and fuel are on the reported basis.

        Raises:
            ValueError: If ``reported_over_curve_basis`` is not finite or not above 0, if the power band is not valid
                (:class:`BurnerModulation`), or if the scaled curve gives an impossible efficiency.
        """
        if not 0.0 < reported_over_curve_basis < math.inf:
            raise ValueError(
                f"BurnerModulation.on_reported_basis needs a finite reported_over_curve_basis above 0, "
                f"got {reported_over_curve_basis!r}."
            )
        return cls(
            minimal_power_in_watt=minimal_power_in_watt * reported_over_curve_basis,
            maximal_power_in_watt=maximal_power_in_watt * reported_over_curve_basis,
            efficiency_curve=curve_on_curve_basis.scaled(factor=1.0 / reported_over_curve_basis),
        )

    def commanded_power_in_watt(self, *, control_signal: float) -> float:
        """Return the burner power a control signal commands, in W: its share of the maximum, at least the minimum.

        A burner cannot modulate below its minimal power, so a signal that asks for less burns at the minimum. For
        example, a 2-20 kW burner burns 2 kW at a signal of 0.05 and 10 kW at 0.5.

        Args:
            control_signal: The share of the maximal power, dimensionless, 0 to 1.

        Returns:
            The burner power, in W.
        """
        requested_power_in_watt = control_signal * self.maximal_power_in_watt
        if requested_power_in_watt < self.minimal_power_in_watt:
            return self.minimal_power_in_watt
        return requested_power_in_watt

    def part_load_power_in_watt(
        self,
        *,
        commanded_power_in_watt: float,
        part_load_ratio: float,
        available_fraction: float = 1.0,
    ) -> float:
        """Return the modulating burner power a part-loaded step burns at, in W: ``max(r P_whole / b, P_min)``.

        The part-load ratio ``r`` is the share of time the burner runs times the share of power it runs at: a step
        whose whole-step firing has mean burner power ``commanded_power_in_watt`` for a fraction ``r`` of the step has
        the part-load ratio ``r * commanded_power / maximal_power``. A modulating burner runs at
        ``p = max(r, p_min)`` for ``tau = r / p`` of the step, so the power during the run is
        ``max(r * commanded_power, minimal_power)``; below the minimal power it cycles at the minimum. When only
        ``available_fraction`` of the step is left to the circuit (the space-heating remainder of a hot-water step),
        the same energy is delivered in that window, so the power during the run is
        ``max(r * commanded_power / available_fraction, minimal_power)`` and its run time is at most that fraction.
        An on/off burner does not take this law: it runs at its commanded power for the ratio's fraction of the step,
        so its power during the run is ``commanded_power_in_watt``. A ratio of 0 is idle and returns 0 W. For example,
        a 2-20 kW modulating burner commanded 20 kW at a ratio of 0.25 burns at 5 kW; at 0.05 it burns at its 2 kW
        minimum; in half a step a ratio of 0.25 runs at 10 kW for the half.

        Args:
            commanded_power_in_watt: The whole-step mean burner power, in W.
            part_load_ratio: The requested part-load ratio, from 0 to 1.
            available_fraction: The fraction of the step the circuit may run, in (0, 1]; 1 for a whole-hot-water step.

        Returns:
            The burner power during the run, in W; 0 when the ratio is 0.

        Raises:
            ValueError: If ``available_fraction`` is not in (0, 1], if ``part_load_ratio`` is negative,
                or if the requested ratio exceeds the available fraction (the burner cannot exceed its commanded power
                to fit more energy than the window holds).
        """
        if not 0.0 < available_fraction <= 1.0:
            raise ValueError(
                f"Expected the available fraction of the step to lie in (0, 1], not {available_fraction!r}"
            )
        if not 0.0 <= part_load_ratio:
            raise ValueError(f"Expected a part-load ratio of at least 0, not {part_load_ratio!r}")
        if part_load_ratio <= 0.0:
            return 0.0
        if part_load_ratio > available_fraction + 1e-12:
            raise ValueError(
                f"The requested part-load ratio {part_load_ratio!r} exceeds the {available_fraction!r} of the step "
                "available to the circuit: the burner cannot deliver more than its commanded power in that window."
            )
        effective_ratio = min(part_load_ratio, available_fraction)
        return max(
            effective_ratio * commanded_power_in_watt / available_fraction,
            self.minimal_power_in_watt,
        )

    def run_time_fraction_in_step(
        self,
        *,
        commanded_power_in_watt: float,
        part_load_ratio: float,
        available_fraction: float = 1.0,
    ) -> float:
        """Return the fraction of the step a part-loaded modulating burner runs, dimensionless.

        It is ``r * P_whole / p`` with the power during the run from :meth:`part_load_power_in_watt`; at most
        ``available_fraction``. Below the minimal power the burner cycles at the minimum and runs the shorter time
        that delivers the requested energy. For example, a 2-20 kW burner at 20 kW and ratio 0.25 runs 5 kW for the
        whole step, and ratio 0.05 runs at 2 kW for half the step.

        Args:
            commanded_power_in_watt: The whole-step mean burner power, in W.
            part_load_ratio: The requested part-load ratio, from 0 to 1.
            available_fraction: The fraction of the step the circuit may run, in (0, 1].

        Returns:
            The fraction of the step the burner runs, from 0 to ``available_fraction``.
        """
        power_in_watt = self.part_load_power_in_watt(
            commanded_power_in_watt=commanded_power_in_watt,
            part_load_ratio=part_load_ratio,
            available_fraction=available_fraction,
        )
        if power_in_watt <= 0.0:
            return 0.0
        return min(available_fraction, part_load_ratio * commanded_power_in_watt / power_in_watt)

    def efficiency_at(self, *, burner_power_in_watt: float, return_temperature_in_celsius: float) -> float:
        """Return the combustion efficiency at a burner power and a return temperature, dimensionless.

        It is :meth:`CombustionEfficiencyCurve.efficiency_at` at the load ratio ``burner power / maximal power``.

        Args:
            burner_power_in_watt: The burner power, in W.
            return_temperature_in_celsius: The return temperature of the circuit the burner fires, in °C.

        Returns:
            The share of the fuel power that becomes heat.
        """
        return self.efficiency_curve.efficiency_at(
            load_ratio=burner_power_in_watt / self.maximal_power_in_watt,
            return_temperature_in_celsius=return_temperature_in_celsius,
        )

    def heat_power_in_watt(self, *, burner_power_in_watt: float, return_temperature_in_celsius: float) -> float:
        """Return the heat the burner turns a burner power into, in W: the power times its combustion efficiency."""
        return burner_power_in_watt * self.efficiency_at(
            burner_power_in_watt=burner_power_in_watt,
            return_temperature_in_celsius=return_temperature_in_celsius,
        )

    def fuel_power_for_heat_in_watt(
        self,
        *,
        heat_power_in_watt: float,
        return_temperature_in_celsius: float,
        is_modulating: bool,
    ) -> float:
        """Return the fuel power, in W, needed to deliver ``heat_power_in_watt`` on ``return_temperature_in_celsius``.

        A modulating burner modulates continuously inside ``[P_min, P_max]`` (solving ``P * eta(P, T_ret) == Q``) and
        cycles at ``P_min`` below its minimal heat; an on/off burner cycles at ``P_max``. The efficiency changes little
        with the power, so the fixed-point iteration ``P = Q / eta(P)`` gains about a digit per pass, and seven passes
        suffice. For example, at an efficiency of 0.95 a modulating burner needs 10 kW for 9500 W.

        Args:
            heat_power_in_watt: The heat to deliver, in W, at most what the burner gives at its maximal power.
            return_temperature_in_celsius: The return temperature of the circuit the burner fires, in °C.
            is_modulating: Whether the burner modulates rather than switching on and off.

        Returns:
            The mean fuel power over the step, in W.
        """
        if heat_power_in_watt <= 0.0:
            return 0.0
        if not is_modulating:
            return heat_power_in_watt / self.efficiency_at(
                burner_power_in_watt=self.maximal_power_in_watt,
                return_temperature_in_celsius=return_temperature_in_celsius,
            )
        min_heat = self.heat_power_in_watt(
            burner_power_in_watt=self.minimal_power_in_watt,
            return_temperature_in_celsius=return_temperature_in_celsius,
        )
        if heat_power_in_watt <= min_heat:
            return heat_power_in_watt / self.efficiency_at(
                burner_power_in_watt=self.minimal_power_in_watt,
                return_temperature_in_celsius=return_temperature_in_celsius,
            )
        fuel_power = self.maximal_power_in_watt
        for _ in range(7):
            needed_power = heat_power_in_watt / self.efficiency_at(
                burner_power_in_watt=fuel_power,
                return_temperature_in_celsius=return_temperature_in_celsius,
            )
            fuel_power = min(self.maximal_power_in_watt, max(self.minimal_power_in_watt, needed_power))
        return fuel_power

    def fired_on_distribution_flow_to_setpoint(
        self,
        *,
        mass_flow_in_kg_per_second: float,
        return_temperature_in_celsius: float,
        supply_limit_in_celsius: float,
        is_modulating: bool,
    ) -> "BoilerFiring":
        """Return the bufferless space-heating firing that heats ``mass_flow_in_kg_per_second`` up to ``supply_limit_in_celsius``.

        Flow-gated: with no flow or a return already at or above the supply limit, the burner does not fire and
        the supply equals the return. Otherwise the burner heats the flow up to ``supply_limit_in_celsius`` within its
        maximal thermal power and burns :meth:`fuel_power_for_heat_in_watt`. For example, 0.27 kg/s returning at 25 °C
        with a limit of 35 °C carry 11286 W; a burner that gives 9000 W at most supplies 33 °C instead.

        Args:
            mass_flow_in_kg_per_second: The circuit's flow the distribution system pumps, in kg/s, at least 0.
            return_temperature_in_celsius: The circuit's return temperature, in °C.
            supply_limit_in_celsius: The supply temperature the burner heats the flow to, in °C.
            is_modulating: Whether the burner modulates rather than switching on and off.

        Returns:
            The fuel power, the heat, the mass flow (the one read) and the supply temperature of the circuit.

        Raises:
            NegativeMassFlowError: If the flow is negative.
        """
        if mass_flow_in_kg_per_second == 0.0:
            return BoilerFiring(fuel_power_in_watt=0.0, stream=hydronics.FluidStream.idle(t_return_c=return_temperature_in_celsius))
        max_heat = self.heat_power_in_watt(
            burner_power_in_watt=self.maximal_power_in_watt,
            return_temperature_in_celsius=return_temperature_in_celsius,
        )
        unthrottled_supply = return_temperature_in_celsius + max_heat / (
            hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * mass_flow_in_kg_per_second
        )
        # the limit first: min() and max() then pass a NaN limit on to the supply, where the check of the results names it
        supply_c = max(min(supply_limit_in_celsius, unthrottled_supply), return_temperature_in_celsius)
        stream = hydronics.FluidStream.carrying(
            mass_flow_kg_per_s=mass_flow_in_kg_per_second,
            t_supply_c=supply_c,
            t_return_c=return_temperature_in_celsius,
        )
        fuel_power = self.fuel_power_for_heat_in_watt(
            heat_power_in_watt=stream.power_w,
            return_temperature_in_celsius=return_temperature_in_celsius,
            is_modulating=is_modulating,
        )
        return BoilerFiring(fuel_power_in_watt=fuel_power, stream=stream)


class BoilerFiring(NamedTuple):
    """What one firing circuit of a boiler burns, and the flow, supply and heat its circuit publishes, in one step.

    A value object returned by :meth:`GenericBoiler.fired_circuit`. The circuit's flow, supply and heat are a
    :class:`hydronics.FluidStream`, so a firing at part load scales its circuit by the rule every circuit owner uses
    (:meth:`hydronics.FluidStream.at_part_load`). A ``NamedTuple``, not a dataclass, because the boiler returns one in
    every pass of every step (``coding_style.md``, §2 rule 12).
    """

    #: The fuel power the burner burns, in W.
    fuel_power_in_watt: float
    #: The circuit's mass flow in kg/s, its supply temperature in °C and the heat its water carries in W.
    stream: hydronics.FluidStream


class CommandedFiring(NamedTuple):
    """The firing of the circuit a controller commands, and the shares of the step it was asked for and takes.

    For example, a 2-20 kW modulating burner commanded 20 kW at a ratio of 0.05 burns at its 2 kW minimum, so its
    requested ratio is 0.05 and its run-time fraction 0.5. A ``NamedTuple``, not a dataclass, because the boiler
    returns one in every pass of every step (``coding_style.md``, §2 rule 12).
    """

    #: The circuit's fuel, flow, supply and heat, averaged over the step.
    firing: BoilerFiring
    #: The part-load ratio the circuit fired at, from 0 to 1.
    requested_ratio: float
    #: The share of the step the burner burns for the circuit, from 0 to 1; 0 for a firing without fuel.
    run_time_fraction: float


class BurnerState(NamedTuple):
    """Whether a boiler's burner is lit, and for how long it has been lit or out, at the end of a step.

    The boiler commits one of these at the end of every step and decides the next step's firing on it
    (:meth:`BurnerTimes.burner_is_lit`). For example, a burner lit for the last two 900 s steps is
    ``BurnerState(is_lit=True, seconds_in_state=1800.0)``. A ``NamedTuple``, not a dataclass, because
    :meth:`BurnerState.after_step` builds one in every pass of every step (``coding_style.md``, §2 rule 12).
    """

    #: Whether the burner burnt fuel in the step.
    is_lit: bool
    #: How long the burner has been in that state, lit or out, at the end of the step, in s.
    seconds_in_state: float

    def after_step(self, *, is_lit: bool, seconds_per_timestep: float) -> "BurnerState":
        """Return the state at the end of a step in which the burner was lit or out.

        A burner that stays in its state adds the step to its time; one that changes starts counting again from the
        step. For example, a burner out for 900 s that lights in a 900 s step has been lit for 900 s.

        Args:
            is_lit: Whether the burner burnt fuel in the step.
            seconds_per_timestep: The step length, in s.

        Returns:
            The state after the step.
        """
        if is_lit == self.is_lit:
            return BurnerState(is_lit=is_lit, seconds_in_state=self.seconds_in_state + seconds_per_timestep)
        return BurnerState(is_lit=is_lit, seconds_in_state=seconds_per_timestep)


@dataclass(frozen=True, kw_only=True)
class BurnerTimes(Subcomponent):
    """A burner's minimum firing time and minimum pause: the device's protection against short cycling.

    Lit, a burner keeps burning for at least its minimum firing time even when its controller asks it to stop; out, it
    does not light again before its minimum pause has passed. Every start costs fuel, emissions and wear, so boilers
    of every fuel ship with such times. The pause of a gas, oil or hydrogen burner holds back a start for space heating
    only: a hot-water charge lights it at once, as the makers' manuals say. A pellet or wood-chip burner pauses whatever
    it is asked for, since its new ignition takes its time either way.

    The burner keeps both times in whole timesteps, rounded down (:meth:`whole_steps`): 1800 s are 2 steps of 900 s and
    30 steps of 60 s. A time shorter than one step does not hold the burner from step to step; above the part-load
    threshold it still sets the estimated number of starts of a step (:class:`hisim.part_load.PartLoadRunTimeEstimator`).
    So the gas, oil and hydrogen times hold in full at 60 s and not at 900 s.

    The times per fuel are class constants. Each states its source beside it, or that it is an estimate without one.

    Two simplifications of the gas, oil and hydrogen pause (the boiler logs them, :meth:`limits_at_step_length`):

    * It is one value at every supply temperature. Vaillant's pause gets shorter as the supply temperature rises: its
      factory setting of 20 minutes gives 16.5 minutes at a set point of 30 °C, 9.5 at 50 °C and 1 at 75 °C.
    * It acts beside a space-heating buffer too, where Weishaupt sets 0 minutes.

    A house without a buffer gets no heat during the pause: for up to 10 minutes the pump circulates water that nobody
    heats, as with the real boiler, and the rooms cool a little.
    """

    #: A gas or oil burner's minimum firing time, in s: "Mindestbrennerlaufzeit", factory setting 120 s, range 0 to
    #: 300 s, for single-stage, two-stage and modulating burners (Buderus, Serviceanleitung of the boiler control unit
    #: Logamatic 4211, 6301 9671, 04/2003, pages 43 and 45). The manuals named below for the pauses state no time a
    #: burner is certain to burn: Broetje's "Brennerlaufzeit Minimum" (1 minute) only raises the switch-off point.
    #: Hydrogen: no source found; an estimate, taken like gas.
    GAS_AND_OIL_MINIMUM_FIRING_TIME_IN_SECONDS: ClassVar[float] = 120.0
    #: A gas burner's minimum pause, in s: "Brennertaktsperre Heizbetrieb", factory setting 10 min, range 0 to 30 min
    #: (Weishaupt, Montage- und Betriebsanleitung WTC-GW 15 ... 32-B, 83307201, 1/2025-01, pages 72 and 178). It lies
    #: between two other makers' settings: 3 min in Broetje's EcoTherm Plus WGB 15-38 E (Installationshandbuch 396 284,
    #: 06.10, page 66) and Vaillant's "Brennersperrzeit" of 20 min, shortened with the supply temperature (Installations-
    #: und Wartungsanleitung ecoTEC plus VC DE .../5-5, 0020107252_14, page 24).
    #: Hydrogen: no source found; an estimate, taken like gas.
    GAS_MINIMUM_PAUSE_IN_SECONDS: ClassVar[float] = 10 * 60.0
    #: An oil burner's minimum pause, in s: "Brennertaktsperre", factory setting 5 min, range 1 to 15 min (Weishaupt,
    #: Montage- und Betriebsanleitung WTC-OB 18-B, 83311001, 1/2019-03, pages 43 and 49), and "Brennerpausenzeit
    #: Minimum", 5 min (Broetje, Installationshandbuch NovoCondens WOB 20 V1.2, 7304882-01, 09.11, pages 50 and 82).
    OIL_MINIMUM_PAUSE_IN_SECONDS: ClassVar[float] = 5 * 60.0
    #: A pellet burner's minimum firing time, in s. A start that is stopped at once occupies the burner for about 24
    #: minutes: 10.5 minutes of start-up (purge, fuel fill, ignition, stabilisation), 10 minutes of burn-out and 3
    #: minutes of post-combustion ventilation (McDowell, Yousef, Siegenthaler and Butcher, "A new detailed model of
    #: wood pellet boilers", SimBuild 2020, Table 1); rounded up to 30 minutes.
    PELLET_MINIMUM_FIRING_TIME_IN_SECONDS: ClassVar[float] = 30 * 60.0
    #: A pellet burner's minimum pause, in s: an estimate, rounded up from the burn-out and the ventilation above.
    PELLET_MINIMUM_PAUSE_IN_SECONDS: ClassVar[float] = 15 * 60.0
    #: A wood chip burner's minimum firing time, in s: an estimate without a source, twice a pellet burner's, since a
    #: larger fuel bed ignites and burns out more slowly.
    WOOD_CHIP_MINIMUM_FIRING_TIME_IN_SECONDS: ClassVar[float] = 60 * 60.0
    #: A wood chip burner's minimum pause, in s: an estimate without a source, twice a pellet burner's, as above.
    WOOD_CHIP_MINIMUM_PAUSE_IN_SECONDS: ClassVar[float] = 30 * 60.0

    #: The shortest time the burner burns once lit, in s, at least 0.
    minimum_firing_time_in_seconds: float
    #: The shortest time the burner stays out once it went out, in s, at least 0.
    minimum_pause_in_seconds: float
    #: Whether the pause also holds back a start for hot water; otherwise it holds back a start for space heating only.
    pause_holds_back_hot_water: bool

    def __post_init__(self) -> None:
        """Refuse a minimum time that is negative, not finite or a truth value.

        Raises:
            ValueError: If the minimum firing time or the minimum pause is no finite number of at least 0 s.
        """
        for name, time_in_seconds in (
            ("minimum_firing_time_in_seconds", self.minimum_firing_time_in_seconds),
            ("minimum_pause_in_seconds", self.minimum_pause_in_seconds),
        ):
            if isinstance(time_in_seconds, bool) or not 0.0 <= time_in_seconds < math.inf:
                raise ValueError(f"BurnerTimes.{name} must be finite and at least 0 s, got {time_in_seconds!r}.")

    @classmethod
    def of_fuel(cls, *, energy_carrier: lt.LoadTypes) -> "BurnerTimes":
        """Return the minimum times of a burner of this fuel.

        For example, ``BurnerTimes.of_fuel(energy_carrier=lt.LoadTypes.PELLETS)`` gives 1800 s and 900 s with a pause
        for hot water too, ``lt.LoadTypes.GAS`` 120 s and 600 s with a pause for space heating only.

        Args:
            energy_carrier: The fuel the boiler burns.

        Returns:
            The burner's minimum firing time and minimum pause.

        Raises:
            ValueError: If the carrier has no minimum times here, so that a new fuel does not get none unnoticed.
        """
        gas = (cls.GAS_AND_OIL_MINIMUM_FIRING_TIME_IN_SECONDS, cls.GAS_MINIMUM_PAUSE_IN_SECONDS, False)
        times_by_carrier = {
            lt.LoadTypes.GAS: gas,
            lt.LoadTypes.GREEN_HYDROGEN: gas,  # an estimate: no source states a hydrogen burner's times
            lt.LoadTypes.OIL: (cls.GAS_AND_OIL_MINIMUM_FIRING_TIME_IN_SECONDS, cls.OIL_MINIMUM_PAUSE_IN_SECONDS, False),
            lt.LoadTypes.PELLETS: (cls.PELLET_MINIMUM_FIRING_TIME_IN_SECONDS, cls.PELLET_MINIMUM_PAUSE_IN_SECONDS, True),
            lt.LoadTypes.WOOD_CHIPS: (cls.WOOD_CHIP_MINIMUM_FIRING_TIME_IN_SECONDS, cls.WOOD_CHIP_MINIMUM_PAUSE_IN_SECONDS, True),
        }
        if energy_carrier not in times_by_carrier:
            raise ValueError(
                f"No burner minimum times for the carrier {energy_carrier.value}, only for "
                f"{', '.join(carrier.value for carrier in times_by_carrier)}."
            )
        firing_time_in_seconds, pause_in_seconds, pause_holds_back_hot_water = times_by_carrier[energy_carrier]
        return cls(
            minimum_firing_time_in_seconds=firing_time_in_seconds,
            minimum_pause_in_seconds=pause_in_seconds,
            pause_holds_back_hot_water=pause_holds_back_hot_water,
        )

    @classmethod
    def resolved(
        cls,
        *,
        energy_carrier: lt.LoadTypes,
        minimum_firing_time_in_seconds: Optional[float] = None,
        minimum_pause_in_seconds: Optional[float] = None,
    ) -> "BurnerTimes":
        """Return the minimum times of a burner of ``energy_carrier``, with each stated time in place of the fuel's.

        For example, pellets with a stated pause of 60 s give 1800 s and 60 s. What the pause holds back stays the
        fuel's.
        """
        times = cls.of_fuel(energy_carrier=energy_carrier)
        if minimum_firing_time_in_seconds is not None:
            times = dataclasses.replace(times, minimum_firing_time_in_seconds=minimum_firing_time_in_seconds)
        if minimum_pause_in_seconds is not None:
            times = dataclasses.replace(times, minimum_pause_in_seconds=minimum_pause_in_seconds)
        return times

    @staticmethod
    def whole_steps(*, duration_in_seconds: float, seconds_per_timestep: float) -> int:
        """Return how many whole timesteps a duration in seconds holds at a step length, rounded down.

        For example, 600 s hold 10 steps of 60 s and no step of 900 s. Rounded up, a pause or a burn would last longer
        than configured: a pause of 10 minutes would keep the heat off for an hour at hourly steps.

        The burner asks this in every pass of a step, so nothing is checked here: the durations are checked when the
        times are built, and the step length by :class:`~hisim.simulationparameters.SimulationParameters`, which
        accepts only a finite one above 0 s, and by :meth:`times_shorter_than_a_step`, which a boiler calls once.

        Args:
            duration_in_seconds: The duration, in s, finite and at least 0.
            seconds_per_timestep: The step length, in s, finite and above 0.

        Returns:
            The number of whole steps.
        """
        return math.floor(duration_in_seconds / seconds_per_timestep)

    @classmethod
    def whole_steps_in_seconds(cls, *, duration_in_seconds: float, seconds_per_timestep: float) -> float:
        """Return a duration in seconds rounded down to whole timesteps, in s."""
        return (
            cls.whole_steps(duration_in_seconds=duration_in_seconds, seconds_per_timestep=seconds_per_timestep)
            * seconds_per_timestep
        )

    def times_shorter_than_a_step(self, *, seconds_per_timestep: float) -> List[str]:
        """Return the names of the minimum times that are above 0 but shorter than one step.

        Such a time does not hold the burner from step to step: at hourly steps a pellet burner lights and goes out as
        asked, whatever its 30 and 15 minutes. Above the part-load threshold it still sets the estimated number of
        starts of a step (:class:`hisim.part_load.PartLoadRunTimeEstimator`). For example,
        ``BurnerTimes.of_fuel(energy_carrier=lt.LoadTypes.PELLETS).times_shorter_than_a_step(seconds_per_timestep=3600.0)``
        is ``["minimum firing time", "minimum pause"]``, and at 900 s it is empty.

        Args:
            seconds_per_timestep: The step length, in s.

        Returns:
            The names of these times, possibly none.

        Raises:
            ValueError: If ``seconds_per_timestep`` is not finite or not above 0 s.
        """
        if not 0.0 < seconds_per_timestep < math.inf:
            raise ValueError(f"A burner's step length must be finite and above 0 s, got {seconds_per_timestep!r}.")
        return [
            name
            for name, seconds in (
                ("minimum firing time", self.minimum_firing_time_in_seconds),
                ("minimum pause", self.minimum_pause_in_seconds),
            )
            if 0 < seconds < seconds_per_timestep
        ]

    def limits_at_step_length(self, *, seconds_per_timestep: float) -> List[str]:
        """Return a sentence for each limit of these times at a step length, which the boiler logs once when it is built.

        A limit is a minimum time shorter than one step (:meth:`times_shorter_than_a_step`), or a pause for space
        heating only that holds at least one step, since it is simplified (:class:`BurnerTimes`). For example, a gas
        burner has one sentence at 60 s, on its simplified pause, and two at 900 s, one for each time that is shorter
        than the step. A pellet burner has none at either.

        Args:
            seconds_per_timestep: The step length, in s.

        Returns:
            The sentences, possibly none.

        Raises:
            ValueError: If ``seconds_per_timestep`` is not finite or not above 0 s.
        """
        limits = [
            f"the burner's {name} is shorter than one timestep of {seconds_per_timestep} s, so it does not hold the "
            "burner from step to step; above the part-load threshold it still sets the estimated number of starts of a step."
            for name in self.times_shorter_than_a_step(seconds_per_timestep=seconds_per_timestep)
        ]
        if not self.pause_holds_back_hot_water and self.minimum_pause_in_seconds >= seconds_per_timestep:
            limits.append(
                f"the burner's minimum pause of {self.minimum_pause_in_seconds:g} s is a simplification: it is as long at "
                "every supply temperature and beside a buffer, where a real boiler shortens it or has none."
            )
        return limits

    def burner_is_lit(
        self,
        *,
        committed: BurnerState,
        asked_to_burn: bool,
        asked_for_hot_water: bool,
        seconds_per_timestep: float,
    ) -> bool:
        """Return whether the burner burns in this step: as asked, unless a minimum time holds it lit or out.

        A burner lit for less than its minimum firing time burns on although it is not asked to; a burner out for less
        than its minimum pause stays out although it is asked to burn, except for hot water where the pause does not
        hold it back (:attr:`pause_holds_back_hot_water`). For example, with a pellet burner's 1800 s and 900 s at
        900 s per step, a burner lit for 900 s burns on, one lit for 1800 s stops when asked, and one out for 900 s
        lights when asked. A gas burner out for 60 s lights for hot water and stays out for space heating.

        Args:
            committed: The burner's state at the end of the previous step.
            asked_to_burn: Whether the controller's command would burn fuel in this step.
            asked_for_hot_water: Whether it would burn fuel for hot water, alone or beside space heating.
            seconds_per_timestep: The step length, in s, finite and above 0; not checked here (:meth:`whole_steps`).

        Returns:
            Whether the burner burns in this step.
        """
        if committed.is_lit:
            return asked_to_burn or committed.seconds_in_state < self.whole_steps_in_seconds(
                duration_in_seconds=self.minimum_firing_time_in_seconds, seconds_per_timestep=seconds_per_timestep
            )
        if asked_for_hot_water and not self.pause_holds_back_hot_water:
            return True
        return asked_to_burn and committed.seconds_in_state >= self.whole_steps_in_seconds(
            duration_in_seconds=self.minimum_pause_in_seconds, seconds_per_timestep=seconds_per_timestep
        )


class BoilerEfficiencySources:
    """The sourced test points of every boiler type and vintage, and the curve a configured boiler gets from them.

    Every number is a class constant with its source. Gas and oil boilers installed before 2000 follow IWU 2002
    (Diefenbach, Loga, Born, Grossklos, Herbert, "Energetische Kenngroessen fuer Heizungsanlagen im Bestand",
    Institut Wohnen und Umwelt, Darmstadt, 1 November 2002, https://www.iwu.de/fileadmin/publikationen/energie/
    werkzeuge/2002_IWU_DiefenbachEtAl_Energetische-Kenngr%C3%B6%C3%9Fen-f%C3%BCr-Heizungsanlagen-im_Bestand.pdf):
    Tab. 2 gives ``eta_k,70`` at a 70 °C mean boiler temperature and Tab. 3 ``eta_30%`` at the type's mean boiler
    temperature, both on the NCV for a 20 kW boiler, and eq. 2-1 moves both to other sizes. A current boiler (no
    stated year, or installed from 2000 on) takes a current product's data. Pellet and wood-chip boilers take their
    product data whatever the year, since IWU's solid-fuel rows describe log boilers. Hydrogen has no published curve
    and takes the gas boiler's (owner decision of 2026-10-20, a stated estimate).

    HiSim's conventional boiler is IWU's low-temperature boiler ("Kessel mit gleitender Temperaturregelung") in the
    1980s and 1990s rows, and its standard boiler ("Spezialkessel") in the 1970s, the only conventional row of that
    decade. A condensing boiler has no 1970s row and takes the 1980s one.
    """

    #: ``g`` of a condensing gas (and hydrogen) boiler on the GCV, per K of return below 60 °C: BRE, SAP 10 Technical
    #: Paper S10TP-12 issue 1.2 (2023), §4.5, theoretical maximum gross efficiency of a gas condensing boiler 97.3 %
    #: at a 30 °C and 88.3 % at a 60 °C return, 9.0 points over 30 K. The paper's Fig. 2 gas curve gives the same,
    #: 96.82 % and 87.54 %, 0.0031 per K.
    CONDENSING_GAS_GAIN_ON_GROSS_BASIS_PER_KELVIN: ClassVar[float] = 0.0030
    #: ``g`` of a condensing oil boiler on the GCV, per K of return below 60 °C: BRE, SAP 10 Technical Paper
    #: S10TP-12 issue 1.2 (2023), §4.1, Fig. 2 "Boiler efficiency - return water temperature relationship by fuel"
    #: (p. 18), oil curve 96.74 % at a 30 °C and 90.83 % at a 60 °C return (GCV, read off the figure's vector data),
    #: 5.9 points over 30 K, 0.00197 per K; linear between the two returns as for gas. Oil gains less than gas because
    #: its flue gas carries less water vapour: the latent heat is about 6.2 % of its GCV against 9.8 % for natural
    #: gas, and 0.0030 * 6.2 / 9.8 = 0.0019. Cross-check: Viessmann, Planungsanleitung Vitorondens 200-T /
    #: Vitoladens 300-C / Vitoladens 300-T, document 5811441 DE (4/2025), technical data: the rated heat output at
    #: 50/30 °C and at 80/60 °C for the same rated heat input gives 0.0022 per K (0.0018 to 0.0023 over 18 ratings).
    CONDENSING_OIL_GAIN_ON_GROSS_BASIS_PER_KELVIN: ClassVar[float] = 0.0020

    #: Current condensing gas boiler: Viessmann Vitodens 200-W B2HF-11 (10 kW), product fiche to (EU) 811/2013 and
    #: 813/2013, document 5593552-01: eta_4 = 87.7 % (full load, 80/60 °C), eta_1 = 97.8 % (30 % load, 30 °C
    #: return), GCV.
    VITODENS_200W_B2HF_11: ClassVar[EfficiencyTestPoints] = EfficiencyTestPoints(
        0.877, 0.978, lt.CalorificBasis.GROSS, CONDENSING_GAS_GAIN_ON_GROSS_BASIS_PER_KELVIN
    )
    #: Current condensing oil boiler: Buderus Logano plus GB125-22 (22 kW, article 7736604146), product fiche to
    #: (EU) 811/2013 and 813/2013, document 6721825297 (2020/10): eta_4 = 91.0 %, eta_1 = 97.5 %, GCV.
    LOGANO_PLUS_GB125_22: ClassVar[EfficiencyTestPoints] = EfficiencyTestPoints(
        0.910, 0.975, lt.CalorificBasis.GROSS, CONDENSING_OIL_GAIN_ON_GROSS_BASIS_PER_KELVIN
    )
    #: Current conventional (low-temperature) boiler: Buderus Logano G125-21 (21 kW oil low-temperature boiler),
    #: Planungsunterlage Logano G125 (Ausgabe 08/2004), section 1.4, "Kennwerte zur Ermittlung der
    #: Anlagen-Aufwandszahl nach DIN 4701-10": eta_100% = 93.7 %, eta_30% = 96.0 %, NCV. No Ecodesign fiche exists:
    #: 813/2013 bars non-condensing boilers up to 400 kW from sale for space heating since 2015 (B1 boilers aside),
    #: so this is the newest household low-temperature boiler data found. Used for gas as well, as IWU 2002 gives gas
    #: and oil low-temperature boilers the same rows.
    LOGANO_G125_21: ClassVar[EfficiencyTestPoints] = EfficiencyTestPoints(0.937, 0.960, lt.CalorificBasis.NET)
    #: Pellet boiler: Froeling PE1 Pellet 15, "Produktdaten PE1 Pellet" T6390021_de, data to (EU) 2015/1189:
    #: eta_n = 87.8 % (nominal load), eta_p = 84.5 % (30 % load), GCV.
    FROELING_PE1_PELLET_15: ClassVar[EfficiencyTestPoints] = EfficiencyTestPoints(0.878, 0.845, lt.CalorificBasis.GROSS)
    #: Wood-chip boiler: Hargassner Eco-HK 20 (6-20 kW), brochure "Hackgut" 2020, technical data, "Wirkungsgrad
    #: Volllast / Teillast 93,9 / 91,4 %", NCV (its smallest load, 6 kW, is 30 %).
    HARGASSNER_ECO_HK_20: ClassVar[EfficiencyTestPoints] = EfficiencyTestPoints(0.939, 0.914, lt.CalorificBasis.NET)

    #: IWU 2002, "Gas-Niedertemperatur-/Brennwertkessel", 80er Jahre: Tab. 2 eta_k,70 = 0.89, Tab. 3
    #: "Gas-Brennwertkessel" eta_30% = 0.97 at 30 °C; NCV, 20 kW.
    IWU_GAS_CONDENSING_1980S: ClassVar[EfficiencyTestPoints] = EfficiencyTestPoints(
        0.89, 0.97, lt.CalorificBasis.NET, CONDENSING_GAS_GAIN_ON_GROSS_BASIS_PER_KELVIN, follows_size_law=True
    )
    #: IWU 2002, the same rows, 90er Jahre: Tab. 2 eta_k,70 = 0.92, Tab. 3 eta_30% = 1.01; NCV, 20 kW.
    IWU_GAS_CONDENSING_1990S: ClassVar[EfficiencyTestPoints] = EfficiencyTestPoints(
        0.92, 1.01, lt.CalorificBasis.NET, CONDENSING_GAS_GAIN_ON_GROSS_BASIS_PER_KELVIN, follows_size_law=True
    )
    #: IWU 2002, "Oel-Niedertemperaturkessel/Brennwertkessel", 80er Jahre: Tab. 2 eta_k,70 = 0.89, Tab. 3
    #: "Oel-Brennwertkessel" eta_30% = 0.94 at 30 °C; NCV, 20 kW.
    IWU_OIL_CONDENSING_1980S: ClassVar[EfficiencyTestPoints] = EfficiencyTestPoints(
        0.89, 0.94, lt.CalorificBasis.NET, CONDENSING_OIL_GAIN_ON_GROSS_BASIS_PER_KELVIN, follows_size_law=True
    )
    #: IWU 2002, the same rows, 90er Jahre: Tab. 2 eta_k,70 = 0.92, Tab. 3 eta_30% = 0.97; NCV, 20 kW.
    IWU_OIL_CONDENSING_1990S: ClassVar[EfficiencyTestPoints] = EfficiencyTestPoints(
        0.92, 0.97, lt.CalorificBasis.NET, CONDENSING_OIL_GAIN_ON_GROSS_BASIS_PER_KELVIN, follows_size_law=True
    )
    #: IWU 2002, "Gas-/Oel-Niedertemperaturkessel", 80er Jahre: Tab. 2 eta_k,70 = 0.89, Tab. 3 eta_30% = 0.88 at
    #: 40 °C; NCV, 20 kW (the gas and the oil rows are equal).
    IWU_LOW_TEMPERATURE_1980S: ClassVar[EfficiencyTestPoints] = EfficiencyTestPoints(
        0.89, 0.88, lt.CalorificBasis.NET, follows_size_law=True
    )
    #: IWU 2002, the same rows, 90er Jahre: Tab. 2 eta_k,70 = 0.92, Tab. 3 eta_30% = 0.92 at 40 °C; NCV, 20 kW.
    IWU_LOW_TEMPERATURE_1990S: ClassVar[EfficiencyTestPoints] = EfficiencyTestPoints(
        0.92, 0.92, lt.CalorificBasis.NET, follows_size_law=True
    )
    #: IWU 2002, "Gas-Spezialkessel", 70er Jahre: Tab. 2 eta_k,70 = 0.85, Tab. 3 eta_30% = 0.80 at 50 °C; NCV, 20 kW.
    IWU_GAS_STANDARD_1970S: ClassVar[EfficiencyTestPoints] = EfficiencyTestPoints(
        0.85, 0.80, lt.CalorificBasis.NET, follows_size_law=True
    )
    #: IWU 2002, "Oel-Spezialkessel", 70er Jahre: Tab. 2 eta_k,70 = 0.84, Tab. 3 eta_30% = 0.79 at 50 °C; NCV, 20 kW.
    IWU_OIL_STANDARD_1970S: ClassVar[EfficiencyTestPoints] = EfficiencyTestPoints(
        0.84, 0.79, lt.CalorificBasis.NET, follows_size_law=True
    )

    #: IWU 2002 eq. 2-1, ``eta_k,70 = eta_k,70,20kW - 0.0195 + 0.015 lg Q_n`` (Q_n in kW), constant term,
    #: dimensionless. IWU applies it to eta_30% as well ("setze: eta_30% statt eta_K,70").
    SIZE_LAW_OFFSET: ClassVar[float] = -0.0195
    #: IWU 2002 eq. 2-1, the coefficient of ``lg Q_n``, dimensionless per decade of kW.
    SIZE_LAW_SLOPE_PER_DECADE_OF_KILOWATT: ClassVar[float] = 0.015

    #: Wood pellets, GCV over NCV, dimensionless: 18.89 / 17.52 MJ/kg, measured on the A1 test pellets of TUeV SUeD
    #: report 2212100-1 (Froeling P1 Pellet 10 to EN 303-5). ``PhysicsConfig`` has only the NCV of pellets.
    PELLETS_GROSS_OVER_NET: ClassVar[float] = 18.89 / 17.52
    #: Wood chips at 15 % water content (the basis of HiSim's UBA heating value), GCV over NCV, dimensionless, a
    #: stated estimate: EN ISO 18125 Annex E, ``q_net,ar = (q_gr,d - 212.2 H_d - 0.8 (O_d + N_d)) (1 - M/100) -
    #: 24.43 M`` (J/g, contents in % of dry mass), with q_gr,d = 20 000 J/g, H_d = 6.0 %, O_d + N_d = 43.2 % (stated
    #: estimates for wood, not taken from a cited table) and M = 15: q_net = 15 522 J/g against q_gr = 17 000 J/g,
    #: 1.095. The same inputs give UBA's 15.6 MJ/kg NCV within 0.5 %.
    WOOD_CHIPS_GROSS_OVER_NET: ClassVar[float] = 17000.0 / 15522.0

    #: ``F(1)``, the correction for temperature controls that both regulations subtract from the active-mode
    #: seasonal efficiency of a boiler, dimensionless: 3 %, Commission communication 2014/C 207/02, point 4.4(a)
    #: (for 813/2013), and Regulation (EU) 2015/1189, Annex IV, point 4(a). The other corrections, auxiliary
    #: electricity F(2), standby loss F(3) and ignition burner F(4), need product data HiSim does not model, and are
    #: left out.
    TEMPERATURE_CONTROL_CORRECTION: ClassVar[float] = 0.03

    @classmethod
    def gross_over_net(cls, energy_carrier: lt.LoadTypes) -> float:
        """Return a fuel's GCV over its NCV, dimensionless: the factor between its two efficiency bases.

        ``eta_NCV = eta_GCV * GCV / NCV``. Gas, oil and hydrogen take ``PhysicsConfig``'s own two heating values
        (natural gas 39.819 / 35.895 = 1.109, heating oil 37.682 / 35.358 = 1.066, hydrogen 12.745 / 10.783 =
        1.182); pellets and wood chips, which have only an NCV there, take :attr:`PELLETS_GROSS_OVER_NET` and
        :attr:`WOOD_CHIPS_GROSS_OVER_NET`.

        Args:
            energy_carrier: The fuel.

        Returns:
            The ratio of the gross to the net calorific value.
        """
        if energy_carrier == lt.LoadTypes.PELLETS:
            return cls.PELLETS_GROSS_OVER_NET
        if energy_carrier == lt.LoadTypes.WOOD_CHIPS:
            return cls.WOOD_CHIPS_GROSS_OVER_NET
        properties = PhysicsConfig.get_properties_for_energy_carrier(energy_carrier=energy_carrier)
        return properties.higher_heating_value_in_joule_per_m3 / properties.lower_heating_value_in_joule_per_m3

    @classmethod
    def curve_basis(cls, energy_carrier: lt.LoadTypes, boiler_type: BoilerType) -> lt.CalorificBasis:
        """Return the basis a boiler's efficiency curve and burner powers are stated on, and on which its curve stays at most 1.

        A condensing boiler recovers the latent heat of its flue gas, so its heat is bounded by the fuel's GCV; a
        conventional one loses it, so its heat is bounded by the NCV. The curve basis is the GCV for a condensing
        boiler of a fuel whose two heating values differ in ``PhysicsConfig``, and the NCV for every other boiler
        (pellets and wood chips have only an NCV there). It is not the basis the boiler reports its fuel on, which is
        the fuel's own (:meth:`hisim.loadtypes.CalorificBasis.reported_for`): :meth:`reported_over_curve_basis` moves
        the one to the other. For example, a condensing gas boiler has its curve on the GCV, a conventional oil and
        every pellet boiler on the NCV.

        Args:
            energy_carrier: The fuel the boiler burns.
            boiler_type: Condensing or conventional.

        Returns:
            The calorific basis of the boiler's curve and burner powers.
        """
        properties = PhysicsConfig.get_properties_for_energy_carrier(energy_carrier=energy_carrier)
        has_gross_value = (
            properties.higher_heating_value_in_joule_per_m3 > properties.lower_heating_value_in_joule_per_m3
        )
        if boiler_type == BoilerType.CONDENSING and has_gross_value:
            return lt.CalorificBasis.GROSS
        return lt.CalorificBasis.NET

    @classmethod
    def reported_over_curve_basis(cls, energy_carrier: lt.LoadTypes, boiler_type: BoilerType) -> float:
        """Return the kWh of fuel on its reported basis per kWh on the boiler's curve basis, dimensionless.

        The boiler burns by a curve on its curve basis (:meth:`curve_basis`) and reports its fuel on the fuel's basis
        (:meth:`hisim.loadtypes.CalorificBasis.reported_for`), the one its price and emission factor are stated on.
        The factor is 1 where the two agree, the fuel's GCV/NCV (:meth:`gross_over_net`) for a curve on the NCV and a
        fuel reported on the GCV, and its inverse for a curve on the GCV and a fuel reported on the NCV. Hydrogen
        takes the gas boiler's curve, but the factor is hydrogen's own: it converts the fuel, not the curve. For
        example, a conventional gas boiler gives 1.109 (gas is reported on the GCV), a condensing oil boiler
        1 / 1.066 = 0.938 (oil is reported on the NCV), a condensing gas, a conventional oil and every pellet boiler 1.

        Args:
            energy_carrier: The fuel the boiler burns.
            boiler_type: Condensing or conventional.

        Returns:
            The fuel energy on the reported basis over the same fuel's energy on the curve basis.
        """
        curve_basis = cls.curve_basis(energy_carrier, boiler_type)
        reported_basis = lt.CalorificBasis.reported_for(energy_carrier)
        if curve_basis == reported_basis:
            return 1.0
        if curve_basis == lt.CalorificBasis.NET:
            return cls.gross_over_net(energy_carrier)
        return 1.0 / cls.gross_over_net(energy_carrier)

    @classmethod
    def test_points(
        cls, energy_carrier: lt.LoadTypes, boiler_type: BoilerType, vintage: BoilerVintage
    ) -> EfficiencyTestPoints:
        """Return the source row of a boiler of this fuel, type and vintage.

        Hydrogen takes the gas row of its type. For example, a condensing gas boiler of the 1990s gets
        :attr:`IWU_GAS_CONDENSING_1990S`, a conventional oil boiler with no stated year :attr:`LOGANO_G125_21`, and
        a pellet boiler of 1985 :attr:`FROELING_PE1_PELLET_15`.

        Args:
            energy_carrier: The fuel the boiler burns.
            boiler_type: Condensing or conventional.
            vintage: The boiler's vintage.

        Returns:
            The two test points of the source.

        Raises:
            ValueError: If no source covers the fuel (every carrier but gas, oil, hydrogen, pellets and wood chips).
        """
        if energy_carrier == lt.LoadTypes.PELLETS:
            return cls.FROELING_PE1_PELLET_15
        if energy_carrier == lt.LoadTypes.WOOD_CHIPS:
            return cls.HARGASSNER_ECO_HK_20
        if energy_carrier not in (lt.LoadTypes.GAS, lt.LoadTypes.OIL, lt.LoadTypes.GREEN_HYDROGEN):
            raise ValueError(
                f"No sourced combustion efficiency for a boiler burning {energy_carrier}: the sources cover gas, oil, "
                "hydrogen (as gas), pellets and wood chips."
            )
        is_oil = energy_carrier == lt.LoadTypes.OIL
        if boiler_type == BoilerType.CONDENSING:
            rows = {
                BoilerVintage.CURRENT: cls.LOGANO_PLUS_GB125_22 if is_oil else cls.VITODENS_200W_B2HF_11,
                BoilerVintage.NINETIES: cls.IWU_OIL_CONDENSING_1990S if is_oil else cls.IWU_GAS_CONDENSING_1990S,
                BoilerVintage.EIGHTIES: cls.IWU_OIL_CONDENSING_1980S if is_oil else cls.IWU_GAS_CONDENSING_1980S,
                BoilerVintage.SEVENTIES: cls.IWU_OIL_CONDENSING_1980S if is_oil else cls.IWU_GAS_CONDENSING_1980S,
            }
        else:
            rows = {
                BoilerVintage.CURRENT: cls.LOGANO_G125_21,
                BoilerVintage.NINETIES: cls.IWU_LOW_TEMPERATURE_1990S,
                BoilerVintage.EIGHTIES: cls.IWU_LOW_TEMPERATURE_1980S,
                BoilerVintage.SEVENTIES: cls.IWU_OIL_STANDARD_1970S if is_oil else cls.IWU_GAS_STANDARD_1970S,
            }
        return rows[vintage]

    @staticmethod
    def require_finite_positive_power(maximal_power_in_watt: float) -> None:
        """Refuse a boiler power that is not finite or not above 0 W.

        The efficiency's size law and the burner (:class:`BurnerModulation`) both ask it. Both are built once per run,
        with the component, so the check never runs in a simulated step.

        Args:
            maximal_power_in_watt: The boiler's maximal burner power, in W.

        Raises:
            ValueError: If the power is not finite or not above 0 W.
        """
        if not math.isfinite(maximal_power_in_watt) or maximal_power_in_watt <= 0.0:
            raise ValueError(
                f"The boiler's maximal_thermal_power_in_watt must be a finite power above 0 W, got "
                f"{maximal_power_in_watt!r}: the efficiency's size law and the pump's largest flow need it."
            )

    @classmethod
    def size_correction(cls, maximal_power_in_watt: float) -> float:
        """Return IWU 2002 eq. 2-1's correction of a 20 kW efficiency to a boiler's size, dimensionless.

        ``-0.0195 + 0.015 lg(P_n / 1 kW)``; 0 at 20 kW, -0.0045 at 10 kW. ``P_n`` is the maximal burner power, which
        HiSim's ``maximal_thermal_power_in_watt`` holds (it is the fuel input, hisim-component-physics-4g9.29); the
        rated heat output is about 8 % lower, which moves the correction by 0.0005.

        Args:
            maximal_power_in_watt: The boiler's maximal burner power, in W, above 0.

        Returns:
            The correction to add to both 20 kW efficiencies.

        Raises:
            ValueError: If the power is not finite or not above 0 W.
        """
        cls.require_finite_positive_power(maximal_power_in_watt)
        return cls.SIZE_LAW_OFFSET + cls.SIZE_LAW_SLOPE_PER_DECADE_OF_KILOWATT * math.log10(
            maximal_power_in_watt / 1000.0
        )

    @classmethod
    def unscaled_curve(
        cls,
        *,
        energy_carrier: lt.LoadTypes,
        boiler_type: BoilerType,
        installation_year: Optional[int],
        maximal_power_in_watt: float,
    ) -> CombustionEfficiencyCurve:
        """Return a boiler's curve from its source row, moved to its size and put on its curve basis.

        Hydrogen takes the gas boiler's curve as it is: the same efficiencies on the same basis. For example, a
        20 kW condensing gas boiler of 1995 gets IWU's 0.92 / 1.01 (NCV) on the GCV, 0.829 / 0.910.

        Args:
            energy_carrier: The fuel the boiler burns.
            boiler_type: Condensing or conventional.
            installation_year: The year the boiler was installed, or ``None`` for a current boiler.
            maximal_power_in_watt: The maximal burner power, in W, above 0.

        Returns:
            The curve on the boiler's curve basis (:meth:`curve_basis`).
        """
        size_correction = cls.size_correction(maximal_power_in_watt)
        source_carrier = lt.LoadTypes.GAS if energy_carrier == lt.LoadTypes.GREEN_HYDROGEN else energy_carrier
        points = cls.test_points(source_carrier, boiler_type, BoilerVintage.of_installation_year(installation_year))
        efficiency_at_full_load = points.efficiency_at_full_load
        efficiency_at_part_load = points.efficiency_at_part_load
        if points.follows_size_law:
            efficiency_at_full_load += size_correction
            efficiency_at_part_load += size_correction
        gross_over_net = cls.gross_over_net(source_carrier)
        curve_basis = cls.curve_basis(source_carrier, boiler_type)
        gain_per_kelvin = points.condensing_gain_on_gross_basis_per_kelvin
        if curve_basis == lt.CalorificBasis.NET:
            gain_per_kelvin *= gross_over_net
        if points.calorific_basis == lt.CalorificBasis.NET and curve_basis == lt.CalorificBasis.GROSS:
            efficiency_at_full_load /= gross_over_net
            efficiency_at_part_load /= gross_over_net
        elif points.calorific_basis == lt.CalorificBasis.GROSS and curve_basis == lt.CalorificBasis.NET:
            efficiency_at_full_load *= gross_over_net
            efficiency_at_part_load *= gross_over_net
        return CombustionEfficiencyCurve(
            efficiency_at_full_load=efficiency_at_full_load,
            efficiency_at_part_load=efficiency_at_part_load,
            condensing_gain_per_kelvin=gain_per_kelvin,
        )

    @classmethod
    def gross_to_curve_basis_factor(cls, energy_carrier: lt.LoadTypes, boiler_type: BoilerType) -> float:
        """Return the factor that puts an efficiency on the GCV onto the boiler's curve basis, dimensionless.

        It is the fuel's GCV/NCV for a boiler whose curve is on the NCV (:meth:`curve_basis`) and 1 for one whose curve
        is on the GCV. Hydrogen takes the gas boiler's curve as it is, so it takes the gas factor as well. For
        example, a conventional gas boiler gives 1.109, a condensing gas boiler 1, a pellet boiler 1.078.

        Args:
            energy_carrier: The fuel the boiler burns.
            boiler_type: Condensing or conventional.

        Returns:
            ``eta_curve_basis / eta_GCV``.
        """
        source_carrier = lt.LoadTypes.GAS if energy_carrier == lt.LoadTypes.GREEN_HYDROGEN else energy_carrier
        if cls.curve_basis(source_carrier, boiler_type) == lt.CalorificBasis.NET:
            return cls.gross_over_net(source_carrier)
        return 1.0

    @classmethod
    def highest_seasonal_efficiency(
        cls,
        *,
        energy_carrier: lt.LoadTypes,
        boiler_type: BoilerType,
        installation_year: Optional[int],
        maximal_power_in_watt: float,
    ) -> float:
        """Return the highest stated seasonal efficiency ``eta_s`` (GCV) this boiler can take, dimensionless.

        A stated ``eta_s`` scales the boiler's curve by ``s = (eta_s + 0.03) k / eta_son`` (:meth:`curve`), so the
        curve's highest point becomes ``s H``, with ``eta_son = 0.85 eta_30 + 0.15 eta_100`` and ``H`` the highest
        point of the unscaled curve, both on the curve basis, and ``k`` from :meth:`gross_to_curve_basis_factor`. The
        scaled curve must stay at or below 1 on its curve basis: above it, the heat exceeds the fuel burnt for it and
        the combustion loss turns negative. Solving ``s H <= 1`` gives the ceiling ``eta_s <= eta_son / (H k) - 0.03``.
        For a condensing gas or oil boiler, whose curve is on the GCV, that is 1 on the GCV (current condensing gas
        0.9545). A non-condensing boiler and every pellet and wood-chip boiler has its curve on the NCV, where a
        non-condensing boiler cannot reach 1 either, so its ceiling lies a fuel's GCV/NCV lower: current conventional
        gas 0.8682, conventional oil 0.9050, pellets 0.8678, wood chips 0.8624. :meth:`curve` refuses exactly what lies
        above it, and the RenoVisor request check calls it to refuse such a request before anything runs.

        Only the IWU rows whose two test points differ depend on the size, through eq. 2-1 (the 1990s and 1980s
        condensing, the 1980s low-temperature and the 1970s standard rows): it adds the same correction to both
        points, so their ceiling rises with the power, by 0.2 points for the 1970s conventional gas row between
        1 kW (0.8253) and 400 kW (0.8274).

        Args:
            energy_carrier: The fuel the boiler burns.
            boiler_type: Condensing or conventional.
            installation_year: The year the boiler was installed, or ``None`` for a current boiler.
            maximal_power_in_watt: The maximal burner power, in W, above 0.

        Returns:
            The highest ``eta_s`` on the GCV whose scaled curve stays at or below 1 on the curve basis.

        Raises:
            ValueError: If the power is not finite or not above 0 W, or no source covers the fuel.
        """
        unscaled = cls.unscaled_curve(
            energy_carrier=energy_carrier,
            boiler_type=boiler_type,
            installation_year=installation_year,
            maximal_power_in_watt=maximal_power_in_watt,
        )
        gross_to_curve_basis = cls.gross_to_curve_basis_factor(energy_carrier, boiler_type)
        return (
            unscaled.active_mode_seasonal_efficiency() / (unscaled.highest_efficiency() * gross_to_curve_basis)
            - cls.TEMPERATURE_CONTROL_CORRECTION
        )

    @classmethod
    def curve(
        cls,
        *,
        energy_carrier: lt.LoadTypes,
        boiler_type: BoilerType,
        installation_year: Optional[int],
        maximal_power_in_watt: float,
        seasonal_efficiency: Optional[float],
    ) -> CombustionEfficiencyCurve:
        """Return the curve a configured boiler burns by: its type's curve, scaled to a stated seasonal efficiency.

        Without a stated seasonal efficiency the curve is :meth:`unscaled_curve`. With one, the curve is scaled so
        that its active-mode seasonal efficiency minus :attr:`TEMPERATURE_CONTROL_CORRECTION`, on the GCV, is the
        stated value: ``s = (eta_s + 0.03) * k / (0.85 eta_30 + 0.15 eta_100)``, where ``k`` is the fuel's GCV/NCV
        for a boiler whose curve is on the NCV and 1 for one on the GCV (:meth:`gross_to_curve_basis_factor`). For
        example, a stated 0.90 on the current condensing gas curve gives ``s = 0.93 / 0.963 = 0.966``. A stated value
        above :meth:`highest_seasonal_efficiency` is refused: it would lift the curve above 1 on its curve basis.

        Args:
            energy_carrier: The fuel the boiler burns.
            boiler_type: Condensing or conventional.
            installation_year: The year the boiler was installed, or ``None`` for a current boiler.
            maximal_power_in_watt: The maximal burner power, in W, above 0.
            seasonal_efficiency: The Ecodesign seasonal space heating efficiency ``eta_s`` on the GCV,
                dimensionless, or ``None``.

        Returns:
            The curve on the boiler's curve basis.

        Raises:
            ValueError: If the stated value is above :meth:`highest_seasonal_efficiency`, so the scaled curve would
                exceed 1 somewhere on the boiler's curve basis: the GCV for a condensing gas, oil or
                hydrogen boiler, the NCV for every other one.
        """
        unscaled = cls.unscaled_curve(
            energy_carrier=energy_carrier,
            boiler_type=boiler_type,
            installation_year=installation_year,
            maximal_power_in_watt=maximal_power_in_watt,
        )
        if seasonal_efficiency is None:
            return unscaled
        gross_to_curve_basis = cls.gross_to_curve_basis_factor(energy_carrier, boiler_type)
        highest_seasonal_efficiency = cls.highest_seasonal_efficiency(
            energy_carrier=energy_carrier,
            boiler_type=boiler_type,
            installation_year=installation_year,
            maximal_power_in_watt=maximal_power_in_watt,
        )
        if seasonal_efficiency > highest_seasonal_efficiency:
            on_net_basis = cls.curve_basis(energy_carrier, boiler_type) == lt.CalorificBasis.NET
            basis = "net" if on_net_basis else "gross"
            year = f"installed in {installation_year}" if installation_year is not None else "a current one"
            hint = (
                "the boiler's efficiency curve is stated on the net calorific value, on which a boiler that does not "
                "condense cannot exceed 1: its heat would exceed the fuel it burns"
                if on_net_basis
                else "the stated value must be the Ecodesign seasonal space heating efficiency eta_s of the energy "
                "label, on the gross calorific value"
            )
            raise ValueError(
                f"A seasonal efficiency of {seasonal_efficiency!r} is above {highest_seasonal_efficiency:.4f}, the "
                f"highest a {boiler_type.value} {energy_carrier.value} boiler of {maximal_power_in_watt:g} W "
                f"({year}) can take: it would scale the boiler's curve above 1 on the {basis} calorific value; "
                f"{hint}."
            )
        target_on_curve_basis = (seasonal_efficiency + cls.TEMPERATURE_CONTROL_CORRECTION) * gross_to_curve_basis
        return unscaled.scaled(factor=target_on_curve_basis / unscaled.active_mode_seasonal_efficiency())
