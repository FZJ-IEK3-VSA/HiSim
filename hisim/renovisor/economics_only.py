"""Measures HiSim prices in the lifecycle economics only: no simulation target, and an explicit energy effect.

Some catalogue measures change nothing the simulation models (a facade render, a consumer unit, an assessment), and
some change energy use in reality but have no physics in HiSim yet (a ventilation system, hydraulic balancing).
Both are priced, because a plan that leaves a measure's cost out looks cheaper than it is. Such a measure is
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
from functools import partial
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Dict, FrozenSet, Mapping, Optional, Tuple

from hisim.renovisor.vocabulary import EnergyEffect, ReportStatus

if TYPE_CHECKING:
    from hisim.renovisor.apply import MeasureContext


class UnsimulatedOccurrence:
    """The conditions under which one occurrence of a measure changes energy use, where the measure alone does not say."""

    #: The drivetrains that draw nothing from the home.
    COMBUSTION_DRIVETRAINS: ClassVar[FrozenSet[str]] = frozenset({"gasoline", "diesel"})
    #: The charging location of a car the home does not charge.
    CHARGED_ELSEWHERE: ClassVar[str] = "work"

    @staticmethod
    def paints_the_roof_reflectively(options: Mapping[str, Any]) -> bool:
        """Return whether a roof covering is painted reflectively, which keeps the summer sun out of the house.

        Example: ``{"reflective_paint": True}`` is True; False or no statement is False.

        Args:
            options: The options the ``roof_covering`` occurrence states.
        """
        return options.get("reflective_paint") is True

    @classmethod
    def charges_a_car_at_home(cls, options: Mapping[str, Any]) -> bool:
        """Return whether the home charges one of the household's cars, fully or partly.

        Example: an electric car charged at ``home`` or ``mixed`` is True; a diesel car, or an electric car charged at
        ``work``, is False. The catalogue makes both fields optional: a car that states neither a combustion engine
        nor a charging location elsewhere counts as charged at home, because its electricity may be missing.

        Args:
            options: The options the ``vehicles`` occurrence states; ``cars`` holds one record per car.
        """
        return any(
            car.get("drivetrain") not in cls.COMBUSTION_DRIVETRAINS and car.get("charging_location") != cls.CHARGED_ELSEWHERE
            for car in options.get("cars") or ()
        )


@dataclass(frozen=True)
class EconomicsOnlySpec:
    """How one economics-only measure is handled.

    Example: ``roof_covering`` is ``EconomicsOnlySpec(EnergyEffect.NONE, priced_by=("type_of_system",
    "reflective_paint"), not_simulated_when=UnsimulatedOccurrence.paints_the_roof_reflectively)``. A new covering
    changes no energy use, but a reflective paint does, and HiSim does not simulate it.

    Args:
        energy_effect: Whether the measure changes the home's energy use in reality; no default, because a forgotten
            statement would hide a missing effect.
        priced_by: The options the economics reads to choose the measure's price or size, each reported ``used``.
            An option outside it is left to ``not_implemented_yet.yaml``, as every option nobody maps is.
        not_simulated_when: Whether an occurrence that states the given options has the energy effect
            ``NOT_SIMULATED`` whatever *energy_effect* says; ``None`` for a measure whose effect does not depend on
            its options.
    """

    energy_effect: EnergyEffect
    priced_by: Tuple[str, ...]
    not_simulated_when: Optional[Callable[[Mapping[str, Any]], bool]]

    def effect_of(self, options: Mapping[str, Any]) -> EnergyEffect:
        """Return the energy effect of one occurrence, given the options it states.

        Example: ``roof_covering`` with ``reflective_paint: true`` is ``NOT_SIMULATED``, without it ``NONE``.

        Args:
            options: The options the occurrence states.

        Returns:
            ``NOT_SIMULATED`` when :attr:`not_simulated_when` holds for the options, else :attr:`energy_effect`.
        """
        if self.not_simulated_when is not None and self.not_simulated_when(options):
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
            "leave that effect out"
        ),
    }

    #: The measures that change how much electricity the home buys, generates or uses itself, and nothing in the rooms or
    #: their heating: the comfort and heating figures of a result are complete without them.
    ELECTRICITY_ONLY: ClassVar[FrozenSet[str]] = frozenset({
        "vehicles", "other_electricity_generation", "optimize_behaviour_for_self_consumption_of_pv",
    })

    #: The note of an option in :attr:`EconomicsOnlySpec.priced_by`.
    PRICED_BY_NOTE: ClassVar[str] = "read by the lifecycle economics to choose the measure's price or size"

    #: Every economics-only measure. The first group changes no energy use, but for an occurrence its condition picks
    #: out; every other measure does, and ``not_implemented_yet.yaml`` tracks the physics it lacks.
    SPECS: ClassVar[Dict[str, EconomicsOnlySpec]] = {
        # Changes no energy use.
        "facade_surface": EconomicsOnlySpec(EnergyEffect.NONE, ("finish", "hydrophobic_coating"), None),
        "roof_covering": EconomicsOnlySpec(
            EnergyEffect.NONE, ("type_of_system", "reflective_paint"), UnsimulatedOccurrence.paints_the_roof_reflectively
        ),
        "consumer_unit": EconomicsOnlySpec(EnergyEffect.NONE, (), None),
        "hygrothermal_assessment": EconomicsOnlySpec(EnergyEffect.NONE, ("includes_mould_growth",), None),
        "ventilation_concept": EconomicsOnlySpec(EnergyEffect.NONE, (), None),
        "wooden_beam_end_survey": EconomicsOnlySpec(EnergyEffect.NONE, (), None),
        "airtightness_test": EconomicsOnlySpec(EnergyEffect.NONE, (), None),
        "overheating_risk_assessment": EconomicsOnlySpec(EnergyEffect.NONE, (), None),
        "electrical_grid_capacity_check": EconomicsOnlySpec(EnergyEffect.NONE, (), None),
        # Priced as the home charger of each electric car charged at home, never the car. Only such a car changes the
        # home's energy use.
        "vehicles": EconomicsOnlySpec(EnergyEffect.NONE, ("cars",), UnsimulatedOccurrence.charges_a_car_at_home),
        # Changes energy use; HiSim has no physics for it yet.
        "window_shading": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("type_of_system", "area_in_m2"), None),
        "window_thermal_covers": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), None),
        "ventilation_system": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("type_of_system",), None),
        "shallow_air_tightness_measures": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), None),
        "diy_sealing_of_air_leaks": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), None),
        "chimney_removal": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("extent",), None),
        "dehumidifier": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("type_of_system",), None),
        "hydraulic_balancing": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), None),
        "radiator_reflector_panels": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), None),
        "low_energy_lighting": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), None),
        "white_appliances": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), None),
        # The rating points state the unit's cooling capacity per outside temperature; no base file has an
        # air conditioner yet, so the capacity sizes the price only.
        "air_conditioners": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("type_of_system", "cooling_rating_points"), None),
        "temperature_control_system": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("type_of_system",), None),
        # A behaviour change: costless, its energy effect missing.
        "optimize_behaviour_for_self_consumption_of_pv": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, (), None),
        "other_electricity_generation": EconomicsOnlySpec(
            EnergyEffect.NOT_SIMULATED, ("rated_power_wind_in_watt", "rated_power_hydro_in_watt"), None
        ),
        "external_foundation_insulation": EconomicsOnlySpec(EnergyEffect.NOT_SIMULATED, ("material",), None),
    }

    @classmethod
    def apply(cls, context: "MeasureContext", spec: EconomicsOnlySpec, house_state: Optional[Callable[["MeasureContext"], None]]) -> None:
        """Handle one occurrence of an economics-only measure, after recording what it says about the house.

        The occurrence names :attr:`TARGET` and declares that it writes no HiSim target. Its line gets the status
        and the note of its energy effect (:meth:`EconomicsOnlySpec.effect_of`), and states whether that effect is
        not simulated, which the report collects into its list of measures whose effect is missing. Every option of
        :attr:`EconomicsOnlySpec.priced_by` the occurrence states gets a ``used`` line, unless a line for it exists
        already. Example: ``chimney_removal`` with ``extent: complete`` becomes an ``approximated`` line with the
        ``NOT_SIMULATED`` note and a ``used`` line for ``extent``.

        Args:
            context: The occurrence's context; its line is filled in.
            spec: The measure's spec from :attr:`SPECS`.
            house_state: The function that records what the measure says about the house, e.g. the window covers that
                ``building.window.thermocover`` states; ``None`` when the house model holds nothing of it.
        """
        if house_state is not None:
            house_state(context)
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
            bound[measure_id] = partial(cls.apply, spec=spec, house_state=functions.get(measure_id))
        return bound
