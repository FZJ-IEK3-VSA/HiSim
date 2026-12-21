"""Measures HiSim prices in the lifecycle economics only: no simulation target, and an explicit energy effect.

Some catalogue measures change nothing the simulation models (a facade render, a consumer unit, an assessment), and
some change energy use in reality but have no physics in HiSim yet (a ventilation system, hydraulic balancing).
Owner decision of 2026-12-21: both are priced, so every catalogue measure gets a cost. Such a measure is
*economics-only*: its handler writes no HiSim component, reports the measure as handled for the economics, and states
whether its energy effect is missing from the figures.

The handler is :meth:`EconomicsOnly.apply`. :meth:`EconomicsOnly.bind` puts it behind every measure of
:attr:`EconomicsOnly.SPECS` in the measure registry of :mod:`hisim.renovisor.apply`. Where the registry already has
a function for the measure, the handler runs after it: that function records what the measure says about the house
(``building.window.thermocover``, ``ventilation.air_tightness``), which the house model holds and no component reads.

A measure that ``not_implemented_yet.yaml`` lists at measure level stays listed: the list's match overrides the
handler's status and clears its target, so binding the handler changes no report until the entry is removed, which
happens together with the measure's cost row.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Dict, Mapping, Optional, Tuple

from hisim.renovisor.vocabulary import EnergyEffect, ReportStatus

if TYPE_CHECKING:
    from hisim.renovisor.apply import MeasureContext


@dataclass(frozen=True)
class EconomicsOnlySpec:
    """How one economics-only measure is handled.

    Example: ``roof_covering`` is ``EconomicsOnlySpec(EnergyEffect.NONE, priced_by=("type_of_system",
    "reflective_paint"), not_simulated_when=(("reflective_paint", True),))``. A new covering changes no energy use,
    but a reflective paint does, and HiSim does not simulate it.

    Args:
        energy_effect: Whether the measure changes energy use in reality; no default (owner, 2026-12-21).
        priced_by: The options the economics reads to choose the measure's price or size, each reported ``used``.
            An option outside it is left to ``not_implemented_yet.yaml``, as every option nobody maps is.
        not_simulated_when: ``(option, value)`` pairs that make the energy effect ``NOT_SIMULATED`` whatever
            *energy_effect* says; empty for a measure whose effect does not depend on an option.
    """

    energy_effect: EnergyEffect
    priced_by: Tuple[str, ...]
    not_simulated_when: Tuple[Tuple[str, Any], ...]

    def effect_of(self, options: Mapping[str, Any]) -> EnergyEffect:
        """Return the energy effect of one occurrence, given the options it states.

        Example: ``roof_covering`` with ``reflective_paint: true`` is ``NOT_SIMULATED``, without it ``NONE``.

        Args:
            options: The options the occurrence states.

        Returns:
            ``NOT_SIMULATED`` when one pair of :attr:`not_simulated_when` matches, else :attr:`energy_effect`.
        """
        for name, value in self.not_simulated_when:
            if name in options and options[name] == value:
                return EnergyEffect.NOT_SIMULATED
        return self.energy_effect


class EconomicsOnly:
    """The economics-only handler and the measures it handles."""

    #: The target an economics-only line names: the measure writes no simulation component, it feeds the economic
    #: context the engine evaluates. The translator's own economics-only leaves name the same target.
    TARGET: ClassVar[str] = "the economic context the lifecycle engine evaluates"

    #: The status a handled measure starts from. ``approximated`` for a missing energy effect: the measure stands
    #: in the plan by its cost alone, which is close to the measure but not equal to it.
    STATUS: ClassVar[Dict[EnergyEffect, ReportStatus]] = {
        EnergyEffect.NONE: ReportStatus.USED,
        EnergyEffect.NOT_SIMULATED: ReportStatus.APPROXIMATED,
    }

    #: The note of a handled measure's line.
    NOTES: ClassVar[Dict[EnergyEffect, str]] = {
        EnergyEffect.NONE: (
            "economics-only: no simulation target; priced in the lifecycle economics. The measure changes no energy "
            "use HiSim models, so the energy figures are complete without it"
        ),
        EnergyEffect.NOT_SIMULATED: (
            "economics-only: no simulation target; priced in the lifecycle economics. The measure changes energy use, "
            "but HiSim does not simulate its effect yet, so the energy figures, the net present value and the payback "
            "leave out its savings"
        ),
    }

    #: The note of an option in :attr:`EconomicsOnlySpec.priced_by`.
    PRICED_BY_NOTE: ClassVar[str] = "read by the lifecycle economics to choose the measure's price or size"

    #: Every economics-only measure. The nine of ``NONE`` change no energy use; every other one changes energy use
    #: and has a physics bead in ``not_implemented_yet.yaml``.
    SPECS: ClassVar[Dict[str, EconomicsOnlySpec]] = {
        # Changes no energy use (bead hisim-price-zero-energy-measures-c9p1).
        "facade_surface": EconomicsOnlySpec(EnergyEffect.NONE, ("finish", "hydrophobic_coating"), ()),
        "roof_covering": EconomicsOnlySpec(EnergyEffect.NONE, ("type_of_system", "reflective_paint"), (("reflective_paint", True),)),
        "consumer_unit": EconomicsOnlySpec(EnergyEffect.NONE, (), ()),
        "hygrothermal_assessment": EconomicsOnlySpec(EnergyEffect.NONE, ("includes_mould_growth",), ()),
        "ventilation_concept": EconomicsOnlySpec(EnergyEffect.NONE, (), ()),
        "wooden_beam_end_survey": EconomicsOnlySpec(EnergyEffect.NONE, (), ()),
        "airtightness_test": EconomicsOnlySpec(EnergyEffect.NONE, (), ()),
        "overheating_risk_assessment": EconomicsOnlySpec(EnergyEffect.NONE, (), ()),
        "electrical_grid_capacity_check": EconomicsOnlySpec(EnergyEffect.NONE, (), ()),
        # Changes energy use; HiSim has no physics for it yet (bead hisim-price-unsimulated-energy-measures-h2w5).
        "window_shading": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("type_of_system", "area_in_m2"), ()),
        "window_thermal_covers": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), ()),
        "ventilation_system": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("type_of_system",), ()),
        "shallow_air_tightness_measures": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), ()),
        "diy_sealing_of_air_leaks": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), ()),
        "chimney_removal": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("extent",), ()),
        "dehumidifier": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("type_of_system",), ()),
        "hydraulic_balancing": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), ()),
        "radiator_reflector_panels": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), ()),
        "low_energy_lighting": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), ()),
        "white_appliances": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), ()),
        # The rating points would size the unit by its cooling capacity nearest 35 °C (§3.3.6); no twin has an
        # air-conditioner group yet, so the capacity sizes the price only.
        "air_conditioners": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("type_of_system", "cooling_rating_points"), ()),
        "temperature_control_system": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("type_of_system",), ()),
        # A behaviour change: costless, its savings missing.
        "optimize_behaviour_for_self_consumption_of_pv": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), ()),
        "other_electricity_generation": EconomicsOnlySpec(
            EnergyEffect.NOT_SIMULATED, ("rated_power_wind_in_watt", "rated_power_hydro_in_watt"), ()
        ),
        "external_foundation_insulation": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("material",), ()),
        # Priced as the home charger of each electric car charged at home (owner, 2026-12-21), never the car.
        "vehicles": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("cars",), ()),
    }

    @classmethod
    def apply(cls, context: "MeasureContext", spec: EconomicsOnlySpec) -> None:
        """Handle one occurrence of an economics-only measure.

        The occurrence names :attr:`TARGET` and declares that it writes no HiSim target. Its line gets the status
        and the note of its energy effect (:meth:`EconomicsOnlySpec.effect_of`), and states whether that effect is
        not simulated, which the report collects into its list of measures whose savings are missing. Every option of
        :attr:`EconomicsOnlySpec.priced_by` the occurrence states gets a ``used`` line, unless a line for it exists
        already. Example: ``chimney_removal`` with ``extent: complete`` becomes an ``approximated`` line with the
        ``NOT_SIMULATED`` note and a ``used`` line for ``extent``.

        Args:
            context: The occurrence's context; its line is filled in.
            spec: The measure's spec from :attr:`SPECS`.
        """
        effect = spec.effect_of(context.measure.options)
        context.declare_no_target()
        context.target(cls.TARGET)
        context.line.status = ReportStatus.worst_of(context.line.status, cls.STATUS[effect])
        context.line.note = cls.NOTES[effect]
        context.line.energy_effect_not_simulated = effect is EnergyEffect.NOT_SIMULATED
        recorded = {option.name for option in context.line.options}
        for name in spec.priced_by:
            if name in context.measure.options and name not in recorded:
                context.record(name, ReportStatus.USED, cls.PRICED_BY_NOTE)

    @classmethod
    def handler(
        cls, spec: EconomicsOnlySpec, house_state: Optional[Callable[["MeasureContext"], None]]
    ) -> Callable[["MeasureContext"], None]:
        """Return the registry function of one economics-only measure.

        Example: ``handler(SPECS["window_thermal_covers"], MeasureRegistry.window_thermal_covers)`` first writes
        ``building.window.thermocover`` and then applies the handler.

        Args:
            spec: The measure's spec.
            house_state: The function that records what the measure says about the house, or ``None`` when the
                house model holds nothing of it.

        Returns:
            A function of one :class:`~hisim.renovisor.apply.MeasureContext`.
        """

        def handle(context: "MeasureContext") -> None:
            """Record the house state, if any, then handle the occurrence for the economics."""
            if house_state is not None:
                house_state(context)
            cls.apply(context, spec)

        return handle

    @classmethod
    def bind(cls, functions: Mapping[str, Callable[["MeasureContext"], None]]) -> Dict[str, Callable[["MeasureContext"], None]]:
        """Return the registry's functions with the handler behind every measure of :attr:`SPECS`.

        Example: ``bind({"windows": f, "window_thermal_covers": g})`` keeps ``f`` for ``windows``, wraps ``g``
        for ``window_thermal_covers`` and adds a handler without house state for ``consumer_unit`` and every other
        spec measure that has no function.

        Args:
            functions: Catalogue id -> the function that applies it.

        Returns:
            A new mapping; *functions* is not changed.
        """
        bound = dict(functions)
        for measure_id, spec in cls.SPECS.items():
            bound[measure_id] = cls.handler(spec, functions.get(measure_id))
        return bound
