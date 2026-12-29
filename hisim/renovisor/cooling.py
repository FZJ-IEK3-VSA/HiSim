"""The ``air_conditioners`` measure: the house model it changes, and the assembly the translator writes for it.

A unit with a refrigerant is simulated with the assembly ``cooling/air_conditioner`` and priced as the component it is
there. An evaporative cooler is priced from the request and not simulated. :class:`~hisim.renovisor.cooling_unit.CoolingUnit`
decides which it is.
"""

from typing import TYPE_CHECKING, Any, ClassVar, Dict, List, Mapping, Optional, Tuple

from hisim.components.air_conditioner.rating import TypicalSplitUnits
from hisim.loadtypes import AirConditionerType
from hisim.renovisor.apply_types import HousePaths
from hisim.renovisor.cooling_load import HouseCoolingLoad
from hisim.renovisor.cooling_unit import CoolingUnit
from hisim.renovisor.economics_only import EconomicsOnly, EconomicsOnlySpec
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.roles import ComposedRoleTable, ProvenanceSpec, WriteOrigin, WriteRole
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
    #: The parameters a simulated unit writes.
    ROLES: ClassVar[Tuple[WriteRole, ...]] = (WriteRole.COOLING_TYPE, WriteRole.COOLING_POINTS, WriteRole.COOLING_MINIMUM_POWER_SHARE)

    #: What the smallest share of its power, which no request states, is taken from.
    TYPICAL_NOTE: ClassVar[str] = f"typical of {TypicalSplitUnits.SOURCE}"
    #: What the efficiency at that power is taken from, which fewer makers state.
    TYPICAL_RATIO_NOTE: ClassVar[str] = (
        "The ratio of the efficiency there to that at full power is typical of the "
        f"{TypicalSplitUnits.MAKERS_BEHIND_THE_RATIOS[0]} to {TypicalSplitUnits.MAKERS_BEHIND_THE_RATIOS[1]} of these makers that state it."
    )
    #: What the note of a sized unit adds when it is smaller or larger than those units.
    NEAREST_SIZE_NOTE: ClassVar[str] = " (their size nearest to it, {nearest:g} W)"
    #: The note of a unit with several indoor units.
    SEVERAL_ROOMS_NOTE: ClassVar[str] = (
        "simulated as one unit that cools the whole house; the price is that of the stated type. The request states no smallest power, "
        f"so it is the one of a single outdoor unit of the whole size, {TYPICAL_NOTE}, none of them a multi-split or VRF system"
    )
    #: The note of an occurrence that states no type.
    DEFAULT_TYPE_NOTE: ClassVar[str] = "no type stated, so a split unit"
    #: The note of an occurrence with points at part load.
    PART_LOAD_NOTE: ClassVar[str] = (
        "at {temperatures} °C the unit is rated at part load, since it cools less there than at its size of {power:g} W; it is simulated with "
        "this size there, and the efficiency counts for the stated power; it is lower at more power, as soon as the unit runs without stopping"
    )
    #: The note of an occurrence with an efficiency the simulated unit cannot have.
    LOWERED_EFFICIENCY_NOTE: ClassVar[str] = (
        "the efficiency at {temperatures} °C is above what a unit with a refrigerant and the heat exchangers HiSim assumes can reach, so it is "
        "lowered to that limit; data sheets state such values for part load"
    )
    #: The note of an occurrence without a cooling point, and what it adds when no usual size is large enough.
    SIZED_NOTE: ClassVar[str] = (
        "no cooling point stated, so the unit is sized for {house}: the smallest usual size that covers the cooling it needs at its "
        "set point on all but the three days of the weather year with the highest load. It needs {load:.0f} W and gets {power:g} W{above}, with "
        "an efficiency of {efficiency:g} at 35 °C, " + TYPICAL_NOTE + "{nearest}; heating points do not say how much a unit cools"
    )
    ABOVE_THE_SIZES_NOTE: ClassVar[str] = " (the load rounded up to a multiple of {step:g} W, because the largest usual unit has {largest:g} W)"
    LARGEST_NOTE: ClassVar[str] = " (less than the load, because it is the largest unit HiSim simulates)"
    #: The house a unit is sized for: the one it is installed in.
    HOUSE_AFTER_THE_PACKAGE: ClassVar[str] = "the house after the package"
    HOUSE_BEFORE_THE_PACKAGE: ClassVar[str] = "the house before the package"
    HOUSE_WITHOUT_A_PACKAGE: ClassVar[str] = "the house"
    #: The note of a building's unit that is not simulated.
    NOT_SIMULATED_NOTE: ClassVar[str] = (
        "priced by the capacity of its cooling point, without one it has no price; not simulated: HiSim has no model of an evaporative cooler"
    )
    #: The note of an evaporative cooler in a plan, which names the type because the other types are simulated.
    PRICED_ONLY_NOTE: ClassVar[str] = (
        "an evaporative cooler is priced by the capacity of its cooling point, and without one it has no price. It is not simulated: "
        "HiSim has no model of one, so the energy figures, the net present "
        "value and the payback leave its effect out"
    )
    #: The note of a simulated unit.
    WINDOWS_NOTE: ClassVar[str] = (
        "outside the heating season the unit cools and the occupants keep the windows shut; in the heating season the unit "
        "rests and they open them when it is too warm, as in a house without a unit"
    )

    @classmethod
    def apply(cls, context: "MeasureContext") -> None:
        """Put the unit into the house model, in place of the one the house has, and report how it is handled.

        Only what the measure itself states counts; nothing is taken over from the unit it replaces. The note of a unit
        that is sized for the house follows in :meth:`translate`, when that house is written.

        Args:
            context: The occurrence's context; its line is filled in.
        """
        options = dict(context.measure.options)
        context.effects.replace_block(HousePaths.AIR_CONDITIONING, options)
        if not CoolingUnit.is_simulated(options):
            EconomicsOnly.apply(context, cls.PRICED_ONLY, None)
            context.line.note = cls.PRICED_ONLY_NOTE
            return
        for name, (status, note) in cls.option_lines(options).items():
            context.record(name, status, note)
        context.line.note = cls.WINDOWS_NOTE
        context.target(*(ComposedRoleTable.composed_report_target(role) for role in cls.ROLES))

    @classmethod
    def option_lines(cls, options: Mapping[str, Any]) -> Dict[str, Tuple[ReportStatus, Optional[str]]]:
        """Return the status and the note of the type and of the cooling points of a simulated unit.

        Example: a multi-split unit with one point is ``approximated`` in its type and ``used`` in its points. Points that
        are not stated are ``defaulted``, without a note: :meth:`translate` adds that of :meth:`sized_note`.

        Args:
            options: The unit's options.
        """
        kind = options.get(CoolingUnit.TYPE)
        lines: Dict[str, Tuple[ReportStatus, Optional[str]]] = {CoolingUnit.TYPE: (ReportStatus.USED, None)}
        if kind is None:
            lines[CoolingUnit.TYPE] = (ReportStatus.DEFAULTED, cls.DEFAULT_TYPE_NOTE)
        elif CoolingUnit.type_of(options) is not AirConditionerType.SPLIT:
            lines[CoolingUnit.TYPE] = (ReportStatus.APPROXIMATED, cls.SEVERAL_ROOMS_NOTE)
        lines[CoolingUnit.COOLING_POINTS] = (ReportStatus.USED, None)
        if CoolingUnit.is_sized_for_the_house(options):
            lines[CoolingUnit.COOLING_POINTS] = (ReportStatus.DEFAULTED, None)
        elif notes := cls.notes_of_changed_points(options):
            lines[CoolingUnit.COOLING_POINTS] = (ReportStatus.APPROXIMATED, "; ".join(notes))
        return lines

    @classmethod
    def notes_of_changed_points(cls, options: Mapping[str, Any]) -> List[str]:
        """Return a note for each way in which the simulated cooling points differ from the stated ones; empty when they are equal.

        Args:
            options: The options of a unit that states a cooling point.
        """
        return [
            note.format(temperatures=", ".join(f"{temperature:g}" for temperature in temperatures), power=CoolingUnit.stated_capacity_in_watt(options))
            for note, field in ((cls.PART_LOAD_NOTE, CoolingUnit.CAPACITY), (cls.LOWERED_EFFICIENCY_NOTE, CoolingUnit.EFFICIENCY))
            if (temperatures := CoolingUnit.changed_temperatures(options, field))
        ]

    @classmethod
    def sized_note(cls, unit: CoolingUnit, house: str) -> str:
        """Return the note of a unit that is sized for the house: the house, its cooling load and the size.

        Args:
            unit: The unit, with its design load.
            house: The house it is sized for, one of the three ``HOUSE_...`` texts.
        """
        power_in_watt, load_in_watt = unit.nominal_cooling_power_in_watt, unit.design_load_in_watt
        above = ""
        if load_in_watt is not None and load_in_watt > power_in_watt:
            above = cls.LARGEST_NOTE
        elif power_in_watt > CoolingUnit.SIZES_IN_WATT[-1]:
            above = cls.ABOVE_THE_SIZES_NOTE.format(step=CoolingUnit.STEP_ABOVE_THE_SIZES_IN_WATT, largest=CoolingUnit.SIZES_IN_WATT[-1])
        nearest_in_watt = min(max(power_in_watt, TypicalSplitUnits.SIZES_IN_WATT[0]), TypicalSplitUnits.SIZES_IN_WATT[-1])
        return cls.SIZED_NOTE.format(
            house=house, load=load_in_watt, power=power_in_watt, efficiency=unit.cooling_points[0][CoolingUnit.EFFICIENCY], above=above,
            nearest="" if nearest_in_watt == power_in_watt else cls.NEAREST_SIZE_NOTE.format(nearest=nearest_in_watt),
        )

    @classmethod
    def is_simulated(cls, house: Mapping[str, Any]) -> bool:
        """Return whether a house of the house model has an air conditioner HiSim simulates."""
        return CoolingUnit.is_simulated(house.get(HousePaths.AIR_CONDITIONING))

    @classmethod
    def translate(cls, state: Any) -> None:
        """Write the house's unit into the assembly, and report the building's own unit unless a plan replaces it.

        The line of a planned unit is there already (:meth:`apply`); one that is sized for the house gets its note here.

        Args:
            state: The translation; its house model, its writer and its report are used.
        """
        options = state.raw.get(HousePaths.AIR_CONDITIONING)
        planned = state.planned(cls.MEASURE) is not None
        unit = cls._unit(state, options, planned) if CoolingUnit.is_simulated(options) else None
        if unit is not None:
            cls._write(state, unit)
        house_before = cls.HOUSE_WITHOUT_A_PACKAGE if state.base_case is None else cls.HOUSE_BEFORE_THE_PACKAGE
        house = cls.HOUSE_AFTER_THE_PACKAGE if planned else house_before
        note_of_the_size = cls.sized_note(unit, house) if unit is not None and unit.design_load_in_watt is not None else None
        if planned and note_of_the_size is not None:
            measure = next(line for line in state.applied.measures if line.id == cls.MEASURE)
            next(line for line in measure.options if line.name == CoolingUnit.COOLING_POINTS).note = note_of_the_size
        path = InventoryPaths.occurrence(cls.MEASURE)
        if planned:
            cls._report_unstated_type_of_the_replaced_unit(state)
            return
        if options is None or not isinstance(state.stated(path), Mapping):
            return
        lines = {CoolingUnit.TYPE: (ReportStatus.APPROXIMATED, cls.NOT_SIMULATED_NOTE)} if unit is None else cls.option_lines(options)
        for name, (status, note) in lines.items():
            leaf = InventoryPaths.occurrence_option(cls.MEASURE, name)
            role = WriteRole.COOLING_TYPE if name == CoolingUnit.TYPE else WriteRole.COOLING_POINTS
            target = EconomicsOnly.TARGET if unit is None else ComposedRoleTable.composed_report_target(role)
            if unit is not None and name == CoolingUnit.COOLING_POINTS and note_of_the_size is not None:
                state.report.defaulted(leaf, [dict(point) for point in unit.cooling_points], note_of_the_size, target=target)
            elif state.stated(leaf) is not None:
                state.report.field(leaf, status, target=target, value=state.stated(leaf), note=note)
            elif unit is not None:
                state.report.defaulted(leaf, cls.default_type_as_stated(), str(note), target=target)

    @classmethod
    def _unit(cls, state: Any, options: Mapping[str, Any], planned: bool) -> CoolingUnit:
        """Return the simulated unit: of the size its occurrence states, or sized for the house it was installed in.

        That is the house after the package for a planned unit, and the house before it for one the house has already.
        """
        if not CoolingUnit.is_sized_for_the_house(options):
            return CoolingUnit.stated(options)
        editor = state.editor if planned or state.base_case is None else state.base_case.editor
        load_in_watt = HouseCoolingLoad.in_watt(editor, state.writer.names, state.house.occupancy.number_of_residents)
        return CoolingUnit.for_load(load_in_watt, CoolingUnit.type_of(options))

    @classmethod
    def _report_unstated_type_of_the_replaced_unit(cls, state: Any) -> None:
        """Report that the unit a plan replaces is simulated and priced as a split unit when the inventory states no type.

        Example: ``{"type_of_system": null}``, which says that nobody knows it, and ``{}`` are both a split unit in the house
        before the package.
        """
        leaf = InventoryPaths.occurrence_option(cls.MEASURE, CoolingUnit.TYPE)
        if isinstance(state.stated(InventoryPaths.occurrence(cls.MEASURE)), Mapping) and state.stated(leaf) is None:
            state.report.defaulted(leaf, cls.default_type_as_stated(), cls.DEFAULT_TYPE_NOTE, target="the house before the package")

    @staticmethod
    def default_type_as_stated() -> str:
        """Return the default type in the request's spelling, ``split``."""
        return CoolingUnit.DEFAULT_TYPE.value.lower()

    @classmethod
    def _write(cls, state: Any, unit: CoolingUnit) -> None:
        """Write the unit's type, its cooling points and its smallest power."""
        source = InventoryPaths.occurrence_option(cls.MEASURE, CoolingUnit.COOLING_POINTS)
        type_source = InventoryPaths.occurrence_option(cls.MEASURE, CoolingUnit.TYPE)
        origin = WriteOrigin.REQUEST_DEFAULT if unit.design_load_in_watt is not None else WriteOrigin.REQUEST_CONVERTED
        planned = state.planned_options(cls.MEASURE)
        options = state.stated(InventoryPaths.occurrence(cls.MEASURE)) if planned is None else planned
        type_origin = WriteOrigin.REQUEST_DEFAULT if (options or {}).get(CoolingUnit.TYPE) is None else WriteOrigin.REQUEST_CONVERTED
        package = {f"package.measures[id={cls.MEASURE}].options": dict(planned or {})}
        sources: Dict[str, Any] = {source: state.stated(source)} if planned is None else package
        type_sources: Dict[str, Any] = {type_source: state.stated(type_source)} if planned is None else package
        state.writer.write(
            WriteRole.COOLING_TYPE, unit.air_conditioner_type.name, source=type_source, note="the kind of unit, which decides its price",
            provenance=ProvenanceSpec(type_origin, type_sources, "The stated type_of_system, or a split unit when none is stated."),
        )
        state.writer.write(
            WriteRole.COOLING_POINTS, [dict(point) for point in unit.cooling_points], source=source,
            note="the unit's cooling capacity and efficiency at each outdoor temperature",
            provenance=ProvenanceSpec(
                origin, sources,
                "The stated cooling points by rising temperature, below 35 °C with at least the unit's size and nowhere more efficient than a "
                "loss-free refrigerant cycle, or without a cooling point the unit size that covers the house's cooling load, with the efficiency usual for it at 35 °C.",
            ),
        )
        state.writer.write(
            WriteRole.COOLING_MINIMUM_POWER_SHARE, unit.minimum_power_share, source=source,
            note=f"the smallest share of its power the unit runs at, {cls.TYPICAL_NOTE}",
            provenance=ProvenanceSpec(
                WriteOrigin.TRANSLATOR_CHOICE, {**sources, **type_sources},
                f"The request states none, so it is {cls.TYPICAL_NOTE}, for the unit's size, but at least 2.5 and at most 7.1 kW. {cls.TYPICAL_RATIO_NOTE}",
            ),
        )
