"""The energy manager of a RenoVisor house, which runs the heat pump on surplus solar power.

A house with a battery always has one: it comes with the battery. A house without a battery that has photovoltaics and a heat
pump gets one from the measure ``optimize_behaviour_for_self_consumption_of_pv`` or from a heating control that is an energy
management system (``temperature_control_system``), planned or in place. In the houses the translator writes, a heat pump is
all the energy manager can shift, so ``not_implemented_yet.yaml`` lists the measure for every house without one.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Dict, FrozenSet, Mapping, Optional, Sequence, Tuple

from hisim.loadtypes import ComponentType
from hisim.renovisor.apply_types import HousePaths, MeasureLine
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.request import InventorySchema, Measure
from hisim.renovisor.roles import ComposedRoleTable, ProvenanceSpec, WriteOrigin, WriteRole
from hisim.renovisor.vocabulary import HeatGenerator, ReportStatus, TemperatureControl

if TYPE_CHECKING:
    from hisim.renovisor.apply import MeasureContext


@dataclass(frozen=True)
class EnergyManagerOwner:
    """A system that brings the energy manager with it, so that the manager costs nothing of its own.

    Args:
        measure_id: The measure that installs the system, e.g. ``battery_system``.
        house_block: The block of the house model whose installation year the manager shares, or None for a system the request
            gives no installation year.
        asset_class: The class whose service life the manager follows.
        note: The sentence on the manager's row of the costs.
    """

    measure_id: str
    house_block: Optional[str]
    asset_class: ComponentType
    note: str


class EnergyManagement:
    """When a house without a battery has an energy manager, and whose purchase it is."""

    MEASURE: ClassVar[str] = "optimize_behaviour_for_self_consumption_of_pv"
    #: The field of the house model's occupancy that says whether the household has the measure, and its path.
    HOUSE_FIELD: ClassVar[str] = "pv_self_consumption_optimised"
    HOUSE_PATH: ClassVar[str] = f"{HousePaths.OCCUPANCY}.{HOUSE_FIELD}"
    #: The class of the simulated energy manager.
    COMPONENT_CLASS: ClassVar[str] = "L2GenericEnergyManagementSystem"

    #: The measures that decide whether a house has an energy manager, planned or performed already.
    DECIDING_MEASURES: ClassVar[Tuple[str, ...]] = (
        "battery_system", MEASURE, "heating_system", "photovoltaic_system", "temperature_control_system"
    )

    #: The measure that installs a control of the heating, its type that is an energy manager, and where the house model says it.
    CONTROLS_MEASURE: ClassVar[str] = "temperature_control_system"
    MANAGING_CONTROLS: ClassVar[str] = TemperatureControl.ENERGY_MANAGEMENT_SYSTEM.value
    CONTROLS_PATH: ClassVar[str] = f"{HousePaths.TEMPERATURE_CONTROL}.type_of_system"

    BATTERY: ClassVar[EnergyManagerOwner] = EnergyManagerOwner(
        measure_id="battery_system", house_block=HousePaths.BATTERY, asset_class=ComponentType.BATTERY,
        note="part of the battery system: the energy-management controller comes with the battery, is renewed with it and costs "
        "nothing of its own (no investment, maintenance or renewal cost); its row states its dates and no money",
    )
    CONTROLS: ClassVar[EnergyManagerOwner] = EnergyManagerOwner(
        measure_id=CONTROLS_MEASURE, house_block=None, asset_class=ComponentType.ENERGY_MANAGEMENT_SYSTEM,
        note="the energy management system of the measure temperature_control_system does this work, so no second one is bought",
    )

    #: The note of the measure's line where HiSim acts on it.
    NOTE: ClassVar[str] = (
        "an energy manager runs the heat pump on surplus solar power, the battery's own where the house has a battery; the "
        "household's appliances run as without the measure, and in a house without photovoltaics nothing changes and nothing is bought"
    )
    #: The note of an energy management system as heating control, where it has a heat pump to run on solar power.
    CONTROLS_NOTE: ClassVar[str] = (
        "simulated as the energy manager that runs the heat pump on surplus solar power, the battery's own where the house has a "
        "battery; what else such a system controls is not simulated"
    )
    #: The note of its type in a plan, in every house. The capability document publishes it, because no condition of that document
    #: can say that the house has photovoltaics.
    CONTROLS_TYPE_NOTE: ClassVar[str] = (
        "simulated only in a house with a heat pump and photovoltaics, where it runs the heat pump on surplus solar power; the lifecycle "
        "economics read the type in every house to choose the measure's price"
    )
    #: The note of the building's own energy management system, where a planned heating control takes its place.
    REPLACED_CONTROLS_NOTE: ClassVar[str] = (
        "the measure temperature_control_system takes its place; the house before the plan is simulated with it as the energy manager "
        "that runs the heat pump on surplus solar power"
    )
    #: The notes of the written energy manager.
    WITHOUT_BATTERY_NOTE: ClassVar[str] = (
        "the house has a heat pump, photovoltaics and the measure optimize_behaviour_for_self_consumption_of_pv or an energy management "
        "system as heating control, so an energy manager runs the heat pump on surplus solar power"
    )
    WITH_BATTERY_NOTE: ClassVar[str] = "the house has a battery, and the energy manager comes with it"
    ABSENT_NOTE: ClassVar[str] = (
        "the house has no battery, and without one an energy manager needs a heat pump, photovoltaics and the measure "
        "optimize_behaviour_for_self_consumption_of_pv or an energy management system as heating control; the meter sees every device directly"
    )

    #: The note of the measure's own cost row where another system brings the energy manager.
    NOTHING_BOUGHT_NOTE: ClassVar[str] = "nothing is bought: the house has an energy manager with its {system}"
    #: The same where the house has no energy manager, since it has no photovoltaics.
    NO_SURPLUS_NOTE: ClassVar[str] = "nothing is bought: the house has no photovoltaic system, so there is no solar power to use"

    #: The heat generators the energy manager shifts.
    SHIFTED_GENERATORS: ClassVar[FrozenSet[str]] = frozenset(generator.value for generator in HeatGenerator.heat_pumps())

    @classmethod
    def apply(cls, context: "MeasureContext") -> None:
        """Say in the house model that the household optimises its use of solar power.

        Args:
            context: The occurrence's context; its line is filled in.
        """
        context.effects.set(cls.HOUSE_PATH, True)
        context.line.status, context.line.note = ReportStatus.APPROXIMATED, cls.NOTE
        context.target(ComposedRoleTable.composed_report_target(WriteRole.ENERGY_MANAGER_PRESENT))

    @classmethod
    def has_shifted_generator(cls, house: Mapping[str, Any]) -> bool:
        """Return whether the energy manager can shift the house's heat generator, which must be a heat pump."""
        return (house.get(HousePaths.HEATING) or {}).get("type_of_system") in cls.SHIFTED_GENERATORS

    @classmethod
    def has_work(cls, house: Mapping[str, Any]) -> bool:
        """Return whether the house is meant to have an energy manager and the manager has something to do.

        The house is meant to have one by the measure or by a heating control that is an energy management system. Example: with
        a heat pump and a photovoltaic system it has something to do; with a gas boiler or without photovoltaics there is
        nothing to shift. A house without a battery then needs an energy manager of its own.

        Args:
            house: The house model.
        """
        return (
            house.get(HousePaths.PV_SYSTEM) is not None and cls.has_shifted_generator(house)
            and (bool((house.get(HousePaths.OCCUPANCY) or {}).get(cls.HOUSE_FIELD)) or cls.has_managing_control(house))
        )

    @classmethod
    def has_managing_control(cls, house: Mapping[str, Any]) -> bool:
        """Return whether the heating control of the house is an energy management system."""
        return (house.get(HousePaths.TEMPERATURE_CONTROL) or {}).get("type_of_system") == cls.MANAGING_CONTROLS

    @classmethod
    def credit_the_heating_control(cls, lines: Sequence[MeasureLine], house: Mapping[str, Any]) -> None:
        """Say on the line of a planned energy management system that it is simulated, where the house has the energy manager it stands for.

        The control's own handler cannot know it: whether there is a heat pump and an array is settled by the whole package.
        Example: an energy management system planned with a heat pump and an array is simulated, also where a battery brings the
        energy manager already. In a house with a gas boiler or without an array only the note of its type changes, which names
        the houses where it is simulated. The line of a smart thermostat stays as it is: priced, its effect not simulated.

        Args:
            lines: The lines of the acted-on measures. On the control's, the note, the note of its type, the target and whether
                the effect is missing are changed.
            house: The house model with the whole package applied.
        """
        for line in lines:
            if line.id != cls.CONTROLS_MEASURE or not cls.has_managing_control(house):
                continue
            for option in line.options:
                option.note = cls.CONTROLS_TYPE_NOTE
            if cls.has_work(house):
                line.note, line.energy_effect_not_simulated = cls.CONTROLS_NOTE, False
                line.targets.append(ComposedRoleTable.composed_report_target(WriteRole.ENERGY_MANAGER_PRESENT))

    @classmethod
    def owner(cls, house: Mapping[str, Any], controls: Optional[Mapping[str, Any]]) -> Optional[EnergyManagerOwner]:
        """Return the system that brings the energy manager of a house, or None when the manager is a purchase of its own.

        Args:
            house: The house model.
            controls: The options of the house's or the plan's ``temperature_control_system``, or None without one.
        """
        if house.get(HousePaths.BATTERY) is not None:
            return cls.BATTERY
        if controls is not None and controls.get("type_of_system") == cls.MANAGING_CONTROLS:
            return cls.CONTROLS
        return None

    @classmethod
    def nothing_bought_note(cls, house: Mapping[str, Any], controls: Optional[Mapping[str, Any]]) -> str:
        """Return why the measure buys nothing in a house; the arguments are those of :meth:`owner`."""
        owner = cls.owner(house, controls) if house.get(HousePaths.BATTERY) is not None or cls.has_work(house) else None
        return cls.NO_SURPLUS_NOTE if owner is None else cls.NOTHING_BOUGHT_NOTE.format(system=owner.measure_id)

    @classmethod
    def controls_of(cls, document: Mapping[str, Any], occurrences: Sequence[Measure]) -> Optional[Mapping[str, Any]]:
        """Return the options of the ``temperature_control_system`` a plan installs or the building has, or None without one.

        Args:
            document: The request.
            occurrences: The measures of the plan; none for the building before it.
        """
        planned = next((measure.options for measure in occurrences if measure.id == cls.CONTROLS_MEASURE), None)
        stated = (document[InventoryPaths.ROOT].get("already_performed_measures") or {}).get(cls.CONTROLS_MEASURE)
        return planned if planned is not None else stated if isinstance(stated, Mapping) else None

    @classmethod
    def sources(cls, state: Any) -> Dict[str, Any]:
        """Return the statements of the request that decide whether the house has an energy manager, by request path.

        Example: a planned battery gives ``package.measures[id=battery_system].options``, beside the
        ``already_performed_measures`` entries of the battery, the heat generator, the photovoltaics and the measure.

        Args:
            state: The translation; its request and its plan are read.
        """
        sources: Dict[str, Any] = {}
        for measure_id in cls.DECIDING_MEASURES:
            sources[InventoryPaths.occurrence(measure_id)] = state.stated(InventoryPaths.occurrence(measure_id))
            planned = state.planned_options(measure_id)
            if planned is not None:
                sources[f"package.measures[id={measure_id}].options"] = dict(planned)
        return sources

    @classmethod
    def translate(cls, state: Any) -> None:
        """Keep the energy manager or leave it out, and report what the building states of the measure and of its heating control.

        Args:
            state: The translation; its house model, its writer and its report are used.
        """
        path = InventoryPaths.occurrence(cls.MEASURE)
        with_battery = state.raw.get(HousePaths.BATTERY) is not None
        without_battery = not with_battery and cls.has_work(state.raw)
        note = cls.WITH_BATTERY_NOTE if with_battery else cls.WITHOUT_BATTERY_NOTE if without_battery else cls.ABSENT_NOTE
        state.writer.set_present(
            WriteRole.ENERGY_MANAGER_PRESENT, with_battery or without_battery, source=path, note=note,
            provenance=ProvenanceSpec(WriteOrigin.TRANSLATOR_CHOICE, cls.sources(state), f"The energy manager is chosen by the house: {note}."),
        )
        target, stated = state.writer.target_of(WriteRole.ENERGY_MANAGER_PRESENT), state.stated(path)
        if stated == InventorySchema.NOT_PERFORMED:
            state.report.used(path, target, value=InventorySchema.NOT_PERFORMED, note="the building has none")
        elif isinstance(stated, Mapping) and cls.has_shifted_generator(state.raw):
            state.report.approximated(path, cls.NOTE, target=target, value=stated)
        cls._report_the_buildings_control(state, target)

    @classmethod
    def _report_the_buildings_control(cls, state: Any, target: str) -> None:
        """Report the building's own heating control where it is simulated, in this house or in the one before the plan.

        Example: an energy management system in a house with a heat pump and photovoltaics is ``approximated``. Where a planned
        heating control takes its place, it runs the heat pump only in the house before the plan, and the line says so. Every
        other control in place is left to ``not_implemented_yet.yaml``.

        Args:
            state: The translation; its report is written.
            target: The report target of the energy manager.
        """
        control = InventoryPaths.occurrence_option(cls.CONTROLS_MEASURE, "type_of_system")
        if state.planned_options(cls.CONTROLS_MEASURE) is None:
            if cls.has_managing_control(state.raw) and cls.has_work(state.raw):
                state.report.approximated(control, cls.CONTROLS_NOTE, target=target, value=state.stated(control))
            return
        before = state.base_case.report.line(control)
        if before is not None and before.status is ReportStatus.APPROXIMATED:
            state.report.approximated(control, cls.REPLACED_CONTROLS_NOTE, value=state.stated(control))
