"""The ``air_conditioners`` measure: the house model it changes, and the assembly the translator writes for it.

A unit with a refrigerant is simulated with the assembly ``cooling/simple_air_conditioner``. An evaporative cooler is priced
and not simulated. :class:`~hisim.renovisor.cooling_unit.CoolingUnit` decides which it is.
"""

from typing import TYPE_CHECKING, Any, ClassVar, Dict, Iterable, Mapping, Optional, Tuple

from hisim.economics.evaluator import SubjectCostFacts
from hisim.renovisor.apply_types import HousePaths
from hisim.renovisor.cooling_unit import CoolingUnit
from hisim.renovisor.economics_only import EconomicsOnly, EconomicsOnlySpec
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.roles import ComposedNames, ComposedRoleTable, ProvenanceSpec, WriteOrigin, WriteRole
from hisim.renovisor.vocabulary import EnergyEffect, ReportStatus

if TYPE_CHECKING:
    from hisim.renovisor.apply import MeasureContext


class AirConditioning:
    """What an air conditioner changes in the house, in the energy system and in the mapping report."""

    MEASURE: ClassVar[str] = CoolingUnit.MEASURE

    #: How an occurrence HiSim does not simulate is priced.
    PRICED_ONLY: ClassVar[EconomicsOnlySpec] = EconomicsOnlySpec(
        EnergyEffect.NOT_SIMULATED, (CoolingUnit.TYPE, CoolingUnit.COOLING_POINTS), None
    )
    #: The parameters and the building's field a simulated unit writes.
    ROLES: ClassVar[Tuple[WriteRole, ...]] = (WriteRole.COOLING_POWER, WriteRole.COOLING_RATED_EFFICIENCY, WriteRole.SITE_BUILDING_OPENING_WINDOWS)

    #: The note of a unit with several indoor units.
    SEVERAL_ROOMS_NOTE: ClassVar[str] = "simulated as one unit that cools the whole house; the price is that of the stated type"
    #: The note of an occurrence that states no type.
    DEFAULT_TYPE_NOTE: ClassVar[str] = "no type stated, so a split unit"
    #: The note of an occurrence with more than one cooling point.
    SEVERAL_POINTS_NOTE: ClassVar[str] = (
        "HiSim reads the point nearest 35 °C ({power:g} W); at other temperatures the unit keeps this capacity and its "
        "efficiency follows the Carnot process"
    )
    #: The note of an occurrence without a cooling point.
    ASSUMED_NOTE: ClassVar[str] = (
        "no cooling point stated, so HiSim's default unit of {power:g} W with an efficiency of {efficiency:g} at 35 °C; "
        "heating points do not say how much a unit cools"
    )
    #: The note of a building's unit that is not simulated.
    NOT_SIMULATED_NOTE: ClassVar[str] = "priced and not simulated: HiSim has no model of an evaporative cooler"
    #: The note of an evaporative cooler in a plan, which names the type because the other types are simulated.
    PRICED_ONLY_NOTE: ClassVar[str] = (
        "an evaporative cooler is priced and not simulated: HiSim has no model of one, so the energy figures, the net present "
        "value and the payback leave its effect out"
    )
    #: The note of a simulated unit.
    WINDOWS_NOTE: ClassVar[str] = (
        "the occupants of a house with an air conditioner keep the windows shut in summer; without one they open them to cool the house"
    )

    @classmethod
    def apply(cls, context: "MeasureContext") -> None:
        """Put the unit into the house model, in place of the one the house has, and report how it is handled.

        Only what the measure itself states counts; nothing is taken over from the unit it replaces.

        Args:
            context: The occurrence's context; its line is filled in.
        """
        options = dict(context.measure.options)
        context.effects.replace_block(HousePaths.AIR_CONDITIONING, options)
        unit = CoolingUnit.of(options)
        if unit is None:
            EconomicsOnly.apply(context, cls.PRICED_ONLY, None)
            context.line.note = cls.PRICED_ONLY_NOTE
            return
        for name, (status, note) in cls.option_lines(options, unit).items():
            context.record(name, status, note)
        context.line.note = cls.WINDOWS_NOTE
        context.target(*(ComposedRoleTable.composed_report_target(role) for role in cls.ROLES))

    @classmethod
    def option_lines(cls, options: Mapping[str, Any], unit: CoolingUnit) -> Dict[str, Tuple[ReportStatus, Optional[str]]]:
        """Return the status and the note of the type and of the cooling points of a simulated unit.

        Example: a multi-split unit with one point is ``approximated`` in its type and ``used`` in its points.

        Args:
            options: The unit's options.
            unit: What HiSim simulates for them.
        """
        kind = options.get(CoolingUnit.TYPE)
        lines: Dict[str, Tuple[ReportStatus, Optional[str]]] = {CoolingUnit.TYPE: (ReportStatus.USED, None)}
        if kind is None:
            lines[CoolingUnit.TYPE] = (ReportStatus.DEFAULTED, cls.DEFAULT_TYPE_NOTE)
        elif kind != CoolingUnit.DEFAULT_TYPE:
            lines[CoolingUnit.TYPE] = (ReportStatus.APPROXIMATED, cls.SEVERAL_ROOMS_NOTE)
        power, efficiency = unit.nominal_cooling_power_in_watt, unit.rated_energy_efficiency_ratio
        lines[CoolingUnit.COOLING_POINTS] = (ReportStatus.USED, None)
        if unit.is_assumed:
            lines[CoolingUnit.COOLING_POINTS] = (ReportStatus.DEFAULTED, cls.ASSUMED_NOTE.format(power=power, efficiency=efficiency))
        elif len(options[CoolingUnit.COOLING_POINTS]) > 1:
            lines[CoolingUnit.COOLING_POINTS] = (ReportStatus.APPROXIMATED, cls.SEVERAL_POINTS_NOTE.format(power=power))
        return lines

    @classmethod
    def is_simulated(cls, house: Mapping[str, Any]) -> bool:
        """Return whether a house of the house model has an air conditioner HiSim simulates."""
        return CoolingUnit.of(house.get(HousePaths.AIR_CONDITIONING)) is not None

    @classmethod
    def purchased_as(cls, house: Mapping[str, Any], purchases: Iterable[SubjectCostFacts]) -> Dict[str, str]:
        """Return the simulated air conditioner with the cost subject that is its purchase, or nothing without a unit.

        The costs know the unit by its measure: ``air_conditioners`` for a planned one, ``existing_air_conditioners`` for the
        house's own. Its price depends on the type, which the simulated component does not hold.

        Args:
            house: The house model.
            purchases: The cost facts of the measures priced from the request.
        """
        if not cls.is_simulated(house):
            return {}
        return {ComposedNames.SHARED.cooling: next(item.subject for item in purchases if item.subject.endswith(cls.MEASURE))}

    @classmethod
    def translate(cls, state: Any) -> None:
        """Write the house's unit into the assembly, and report the building's own unit unless a plan replaces it.

        Args:
            state: The translation; its house model, its writer and its report are used.
        """
        options = state.raw.get(HousePaths.AIR_CONDITIONING)
        unit = CoolingUnit.of(options)
        if unit is not None:
            cls._write(state, unit)
        path = InventoryPaths.occurrence(cls.MEASURE)
        if state.planned(cls.MEASURE) is not None:
            cls._report_replaced_type_of_null(state)
            return
        if options is None or not isinstance(state.stated(path), Mapping):
            return
        lines = (
            {CoolingUnit.TYPE: (ReportStatus.APPROXIMATED, cls.NOT_SIMULATED_NOTE)} if unit is None else cls.option_lines(options, unit)
        )
        for name, (status, note) in lines.items():
            leaf = InventoryPaths.occurrence_option(cls.MEASURE, name)
            target = EconomicsOnly.TARGET if unit is None else ComposedRoleTable.composed_report_target(WriteRole.COOLING_POWER)
            if state.stated(leaf) is not None:
                state.report.field(leaf, status, target=target, value=state.stated(leaf), note=note)
            elif unit is not None:
                value = unit.nominal_cooling_power_in_watt if name == CoolingUnit.COOLING_POINTS else CoolingUnit.DEFAULT_TYPE
                state.report.defaulted(leaf, value, str(note), target=target)

    @classmethod
    def _report_replaced_type_of_null(cls, state: Any) -> None:
        """Report the type of the unit a plan replaces when the request states it as null, which says that nobody knows it.

        Example: ``{"type_of_system": null}`` is a split unit in the house before the package, as is a unit without the key.
        """
        leaf = InventoryPaths.occurrence_option(cls.MEASURE, CoolingUnit.TYPE)
        if state.present(leaf) and state.stated(leaf) is None:
            state.report.defaulted(leaf, CoolingUnit.DEFAULT_TYPE, cls.DEFAULT_TYPE_NOTE, target="the house before the package")

    @classmethod
    def _write(cls, state: Any, unit: CoolingUnit) -> None:
        """Write the unit's power and efficiency, and shut the windows."""
        source = InventoryPaths.occurrence_option(cls.MEASURE, CoolingUnit.COOLING_POINTS)
        origin = WriteOrigin.REQUEST_DEFAULT if unit.is_assumed else WriteOrigin.REQUEST_CONVERTED
        planned = state.planned_options(cls.MEASURE)
        sources: Dict[str, Any] = {source: state.stated(source)} if planned is None else {f"package.measures[id={cls.MEASURE}].options": dict(planned)}
        for role, value, note, rule in (
            (
                WriteRole.COOLING_POWER, unit.nominal_cooling_power_in_watt, "the unit's cooling capacity",
                "The capacity of the cooling point nearest 35 °C, or the size HiSim assumes without a cooling point.",
            ),
            (
                WriteRole.COOLING_RATED_EFFICIENCY, unit.rated_energy_efficiency_ratio, "the unit's efficiency at 35 °C",
                "The efficiency of the same point, converted to 35 °C with the Carnot process.",
            ),
        ):
            state.writer.write(role, value, source=source, note=note, provenance=ProvenanceSpec(origin, sources, rule))
        state.writer.write(
            WriteRole.SITE_BUILDING_OPENING_WINDOWS, False, source=InventoryPaths.occurrence(cls.MEASURE), note=cls.WINDOWS_NOTE,
            provenance=ProvenanceSpec(WriteOrigin.REQUEST_CONVERTED, sources, "Windows stay shut in a house with an air conditioner."),
        )
