"""Static asset-class lookup tables mapping RenoVisor vocabulary to HiSim cost-database classes."""

from dataclasses import dataclass
from typing import Any, ClassVar, Collection, Dict, Mapping, Optional, Tuple

from hisim.economics.bridge import CostlessPart
from hisim.economics.carriers import EnergyCarrier
from hisim.loadtypes import ComponentType, GasSupply, Units
from hisim.renovisor.asset_age import UnknownAge
from hisim.renovisor.constants import Placement
from hisim.renovisor.energy_management import EnergyManagement, EnergyManagerOwner
from hisim.renovisor.request import SemanticChecks
from hisim.renovisor.roles import ComposedNames
from hisim.renovisor.vocabulary import HeatGenerator, ThermalElement
from hisim.renovisor.whitelist import TranslatorError


class GeneratorAssets:
    """Which cost-database asset class and energy carrier each heat generator is.

    The request names a generator in the measure catalogue's vocabulary
    (:class:`~hisim.renovisor.vocabulary.HeatGenerator`); the engine prices one by
    :class:`~hisim.loadtypes.ComponentType` and asks subsidy conditions about its
    :class:`~hisim.economics.carriers.EnergyCarrier`. This is the whole translation between the
    two, as one table, so a catalogue rename is a change here and nowhere else.

    Nothing in the table is a number: it is a naming correspondence, and where HiSim has no class
    of its own for a generator the closest one it does have is used, which is recorded in the
    comment beside that row rather than hidden.
    """

    #: Generator -> (asset class the cost database prices it under, carrier it burns).
    BY_GENERATOR: ClassVar[Dict[HeatGenerator, Tuple[ComponentType, EnergyCarrier]]] = {
        HeatGenerator.AIR_SOURCE_HEAT_PUMP: (ComponentType.HEAT_PUMP, EnergyCarrier.ELECTRICITY),
        HeatGenerator.GROUND_SOURCE_HEAT_PUMP: (ComponentType.HEAT_PUMP, EnergyCarrier.ELECTRICITY),
        # A hybrid is a heat pump with a boiler beside it; the register entry is the heat pump,
        # which is the asset a later measure replaces.
        HeatGenerator.HYBRID_HEAT_PUMP: (ComponentType.HEAT_PUMP, EnergyCarrier.ELECTRICITY),
        HeatGenerator.ELECTRIC_HEATING: (ComponentType.ELECTRIC_HEATER, EnergyCarrier.ELECTRICITY),
        # HiSim prices solid biomass as a pellet heater; woodchip and generic biomass share it.
        HeatGenerator.BIOMASS_HEATING: (ComponentType.PELLET_HEATER, EnergyCarrier.PELLETS),
        HeatGenerator.PELLET_HEATING: (ComponentType.PELLET_HEATER, EnergyCarrier.PELLETS),
        HeatGenerator.WOODCHIP_HEATING: (ComponentType.WOOD_CHIP_HEATER, EnergyCarrier.WOOD_CHIPS),
        HeatGenerator.DISTRICT_HEATING: (ComponentType.DISTRICT_HEATING, EnergyCarrier.DISTRICT_HEATING),
        # HVO is a drop-in replacement burned in an oil boiler, so the asset is an oil heater.
        HeatGenerator.HVO_HEATING: (ComponentType.OIL_HEATER, EnergyCarrier.HEATING_OIL),
        HeatGenerator.HYDROGEN_HEATING: (ComponentType.HYDROGEN_HEATER, EnergyCarrier.HYDROGEN),
        HeatGenerator.CONVENTIONAL_GAS_HEATING: (ComponentType.GAS_HEATER, EnergyCarrier.NATURAL_GAS),
        HeatGenerator.CONVENTIONAL_OIL_HEATING: (ComponentType.OIL_HEATER, EnergyCarrier.HEATING_OIL),
        # An LPG boiler is a gas boiler on a tank; its bill is LPG's where HiSim has a price (:meth:`gas_supply`).
        HeatGenerator.CONVENTIONAL_LPG_HEATING: (ComponentType.GAS_HEATER, EnergyCarrier.LPG),
        HeatGenerator.CONDENSING_GAS_HEATING: (ComponentType.GAS_HEATER, EnergyCarrier.NATURAL_GAS),
        HeatGenerator.CONDENSING_OIL_HEATING: (ComponentType.OIL_HEATER, EnergyCarrier.HEATING_OIL),
        HeatGenerator.CONDENSING_LPG_HEATING: (ComponentType.GAS_HEATER, EnergyCarrier.LPG),
        # solid_fuel_heating has no row: HiSim has no coal or peat carrier, so the request
        # validation refuses it by name (SemanticChecks.UNSUPPORTED_GENERATORS).
    }

    #: Generator -> why its price is another generator's, for the note on its row of the result. A hybrid
    #: heat pump keeps the price of a full one and is flagged.
    STAND_IN_NOTES: ClassVar[Dict[HeatGenerator, str]] = {
        HeatGenerator.HYBRID_HEAT_PUMP: (
            "HiSim has no hybrid heat pump: this one is priced and simulated as a full air-source heat pump. A real one costs several "
            "thousand euro less and burns gas on cold days, so its price, its electricity and its CO2 here are not a hybrid's"
        ),
        HeatGenerator.GROUND_SOURCE_HEAT_PUMP: (
            "HiSim has no ground-source heat pump yet: this one is priced and simulated as an air-source heat pump. The ground loop, "
            "5,000 to 25,000 euro by the sources read so far, is missing from the price"
        ),
        HeatGenerator.HVO_HEATING: "HVO is billed with the price and the CO2 of heating oil, because HiSim has no figures for it",
    }

    #: The note on an LPG boiler in a country without an LPG price.
    LPG_AS_GAS_NOTE: ClassVar[str] = (
        "the LPG this boiler burns is billed as natural gas, its price, its connection to the network and its CO2 included, because HiSim has no "
        "LPG price for {country}"
    )

    @classmethod
    def gas_supply(cls, generator: HeatGenerator, country: str) -> GasSupply:
        """Return where a generator's gas comes from: a tank for an LPG boiler in a country with an LPG price, else the network.

        Example: ``conventional_lpg_heating`` in Ireland is ``LPG_TANK``, so its bill and CO2 are LPG's; in the Netherlands,
        which has no price yet, it is ``NETWORK`` and the result carries `LPG_AS_GAS_NOTE`.
        """
        burns_lpg = cls.of(generator)[1] is EnergyCarrier.LPG
        return GasSupply.LPG_TANK if burns_lpg and UnknownAge.database().has_energy_price(EnergyCarrier.LPG, country) else GasSupply.NETWORK

    @classmethod
    def stand_in_note(cls, subject: str, generator: HeatGenerator, country: str) -> Dict[str, str]:
        """Return the note on a generator that is priced or billed as another kind, keyed by its cost subject; empty for every other one.

        Example: a hybrid heat pump of the component ``MoreAdvancedHeatPumpHPLib`` gives that subject the sentence that it is
        priced as a full air-source heat pump; an air-source heat pump gives nothing.
        """
        if cls.of(generator)[1] is EnergyCarrier.LPG and cls.gas_supply(generator, country) is GasSupply.NETWORK:
            return {subject: cls.LPG_AS_GAS_NOTE.format(country=country)}
        return {subject: cls.STAND_IN_NOTES[generator]} if generator in cls.STAND_IN_NOTES else {}

    @classmethod
    def of(cls, generator: HeatGenerator) -> Tuple[ComponentType, EnergyCarrier]:
        """The asset class and carrier of one generator.

        Args:
            generator: The generator the request named.

        Returns:
            ``(asset class, energy carrier)``.

        Raises:
            TranslatorError: If the generator has no row, naming it. Either the request validation
                refuses it (``SemanticChecks.UNSUPPORTED_GENERATORS``) and the request reached the
                translator without :meth:`Request.parse`, or the vocabulary has grown a generator
                this table does not know; both are translator bugs and not a bad request.
        """
        if generator not in cls.BY_GENERATOR:
            raise TranslatorError(SemanticChecks.missing_row_message(generator, "no asset class and carrier"))
        return cls.BY_GENERATOR[generator]


class EnvelopeAssets:
    """Which asset class each envelope element and each envelope measure is priced under.

    Two tables, because the register and the cost subjects ask different questions. The register
    needs a class for the *element that is already there* — a facade, a roof, a window — and the
    cost subjects need a class for the *measure* that improves it, which is finer: an external
    insulation layer and an internal dry lining are two different rows of the cost database.

    As in :class:`GeneratorAssets` nothing here is a number; it is the correspondence between the
    measure catalogue's build-up positions and HiSim's own envelope asset classes.
    """

    #: The element that is already there -> the class its register entry carries.
    BY_ELEMENT: ClassVar[Dict[ThermalElement, ComponentType]] = {
        ThermalElement.FACADE: ComponentType.WALL_EXTERNAL_INSULATION,
        ThermalElement.ROOF: ComponentType.WARM_ROOF_INSULATION,
        ThermalElement.FLOOR: ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION,
        ThermalElement.WINDOW: ComponentType.WINDOWS_TRIPLE_GLAZED,
        ThermalElement.DOOR: ComponentType.EXTERIOR_DOOR,
    }

    #: The build-up position a measure writes to -> the class the new layer is priced under.
    BY_PLACEMENT: ClassVar[Dict[str, ComponentType]] = {
        Placement.EXTERNAL_WALL_EXTERNAL.value: ComponentType.WALL_EXTERNAL_INSULATION,
        Placement.EXTERNAL_WALL_INTERNAL.value: ComponentType.WALL_INTERNAL_INSULATION,
        Placement.EXTERNAL_WALL_CAVITY.value: ComponentType.WALL_INTERNAL_INSULATION,
        Placement.BASEMENT_CEILING.value: ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION,
        Placement.BASEMENT_FLOOR_AND_WALLS_INSIDE.value: (
            ComponentType.BASEMENT_WALLS_INTERNAL_INSULATION
        ),
        Placement.BASEMENT_FLOOR_AND_WALLS_OUTSIDE.value: ComponentType.GROUND_EXTERNAL_INSULATION,
        Placement.FLOOR_AND_CEILING.value: ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION,
        Placement.ROOF_EXTERNAL_RAFTER.value: ComponentType.ROOF_INSULATION_OVER_JOISTS,
        Placement.ROOF_BETWEEN_RAFTER.value: ComponentType.ROOF_INSULATION_BETWEEN_JOISTS,
        Placement.TOP_FLOOR_CEILING.value: ComponentType.TOP_CEILING_UPPER_INSULATION,
    }

    #: What the build refuses with when a layer names a build-up position this table has no row
    #: for. It is a translator bug and not a bad request: the placement comes from
    #: ``apply.MeasureBinding.INSULATION``, never from the request.
    UNKNOWN_PLACEMENT_MESSAGE: ClassVar[str] = (
        "no cost-database asset class for build-up position {placement!r}. "
        "EnvelopeAssets.BY_PLACEMENT knows {known}; a placement the measure catalogue added has "
        "to be given a row there, because pricing a layer at the wrong class is a plausible "
        "number for a different build-up."
    )

    #: The two measures that replace a whole unit rather than adding a layer -> its element.
    UNIT_REPLACEMENTS: ClassVar[Dict[str, ThermalElement]] = {
        "windows": ThermalElement.WINDOW,
        "external_doors": ThermalElement.DOOR,
    }

    #: The cost subject an existing element the package keeps is filed under (hisim-ryw1): the
    #: do-nothing reference, and every stage that leaves the element alone, renews it like-for-like
    #: at the end of its service life. A measure's own subject is named by the measure id instead.
    SUBJECT_PREFIX: ClassVar[str] = "envelope_"

    @classmethod
    def of_element(cls, element: ThermalElement) -> ComponentType:
        """The class the register entry of one existing element carries."""
        return cls.BY_ELEMENT[element]

    @classmethod
    def subject_of(cls, element: ThermalElement) -> str:
        """The cost subject of one existing element, e.g. ``envelope_facade``."""
        return f"{cls.SUBJECT_PREFIX}{element.value}"

    @classmethod
    def of_placement(cls, placement: str) -> ComponentType:
        """The class a new layer at one build-up position is priced under.

        Args:
            placement: The ``materials.yaml`` build-up position the applied layer records.

        Returns:
            The cost-database asset class the layer is priced under.

        Raises:
            TranslatorError: If the table has no row for the placement. Like
                :meth:`GeneratorAssets.of`, an unmapped key is a build failure (exit 3) and not a
                bad request: every catalogue placement is exercised by the capability probe set,
                so a gap here is a table that was not extended with the catalogue. The earlier
                fallback to the external-wall class published a plausible price for a different
                build-up with nothing in the mapping report to say so.
        """
        if placement not in cls.BY_PLACEMENT:
            raise TranslatorError(
                cls.UNKNOWN_PLACEMENT_MESSAGE.format(
                    placement=placement, known=", ".join(sorted(cls.BY_PLACEMENT))
                )
            )
        return cls.BY_PLACEMENT[placement]


class DeviceAssets:
    """The two non-heating devices with one unit a request's inventory can carry, and what replaces them.

    Keeping the component name, the asset class and the measure that supersedes each device in
    one row is what lets the register be built by iterating a table rather than by two
    near-identical blocks, and is where a reader looks to see whether a device is in the register
    at all.
    """

    @dataclass(frozen=True)
    class Device:
        """One inventory device: where it lives in the request and what it is to the engine.

        Args:
            house_block: The ``house`` key the request carries it under.
            component: The HiSim component name the engine files its cost flows under, which is
                the same name the energy-system file gives the component. It must stay equal to
                the corresponding ``translate.Targets`` constant, which
                ``tests/renovisor/test_economics_context.py`` pins, because the two spell the same
                identifier on either side of an import cycle.
            asset_class: What the cost database prices it as.
            measure_id: The catalogue measure that replaces it, so the register can say so.
            size_key: The request field holding its size, when it has one.
            size_unit: The unit of the request's field and of the register, which is the unit the cost
                database prices that asset class per.
        """

        house_block: str
        component: str
        asset_class: ComponentType
        measure_id: str
        size_key: Optional[str]
        size_unit: Units

    #: The devices the register carries besides the generator, the envelope and the solar arrays (:class:`SolarArrayCosts`).
    ALL: ClassVar[Tuple["DeviceAssets.Device", ...]] = (
        Device(
            house_block="battery",
            component=ComposedNames.SHARED.battery,
            asset_class=ComponentType.BATTERY,
            measure_id="battery_system",
            size_key="custom_battery_capacity_generic_in_kilowatt_hour",
            size_unit=Units.KWH,
        ),
        Device(
            house_block="solar_thermal_system",
            component=ComposedNames.SHARED.solar_thermal,
            asset_class=ComponentType.SOLAR_THERMAL_SYSTEM,
            measure_id="solar_thermal_system",
            size_key="area_m2",
            size_unit=Units.SQUARE_METER,
        ),
    )

    @classmethod
    def of_measure(cls, measure_id: str) -> "DeviceAssets.Device":
        """The device one catalogue measure installs.

        Raises:
            KeyError: If no device of the table is installed by the measure.
        """
        for device in cls.ALL:
            if device.measure_id == measure_id:
                return device
        raise KeyError(f"no device of DeviceAssets is installed by the measure {measure_id!r}")


class TwinEquipment:
    """The equipment every twin carries that the request never describes, and what replaces it.

    Every recorded twin has a hot-water cylinder and an electricity meter, and — unless its
    generator heats the rooms directly — a space-heating buffer and the radiators or floor circuits
    the heat is carried through; a gas twin has a gas meter and a twin with a battery an energy
    management system. The request says nothing about them because they are simply there, and
    that is exactly why they must be in the register: under brownfield accounting a component
    whose class the register does not hold is bought new, so the do-nothing reference used to buy
    the house's own cylinder, buffer, radiators and meter in year 0 (renovisorissues #48).

    Each row names the component class, the catalogue measure that replaces it and the request
    block whose ``installation_year`` dates it. The size and the asset class are not in the table:
    they are what the twin realizes (:class:`RealizedTwin`), read through the cost adapter's own
    extractor so the register and the engine can never describe one vessel two ways.

    Owner decisions of 2026-09-26: ``heating_system`` replaces the buffer like-for-like as part of
    the new heating and keeps the cylinder, the emitters and the meters; ``heat_distribution_system``
    replaces the emitters and ``hot_water_system`` the cylinder, each the same way. The buffer,
    the cylinder and the emitters take ``house.heating.installation_year`` and the controller
    ``house.battery.installation_year`` (it goes with the battery it runs) when the request states
    it. The meters have no block that dates them. Every row without a stated year is at mid-life
    (:class:`UnknownAge`, for its own asset class), never before the construction year.

    The energy-management controller is part of the battery system where the house has a battery
    (:meth:`owner_of`). It stays a cost subject of its own, but a costless one --
    no investment, maintenance or renewal cost of its own
    (:attr:`~hisim.economics.bridge.EconomicContext.costless_subjects`), for a kept battery as for
    a new one -- and it carries the battery's measure where the package installs the battery. It
    follows the battery's life: dated with the battery's installation year, renewed on the
    battery's service life and replaced when the battery is, so it has no due years of its own.
    A heating control that is an energy management system (``temperature_control_system``) brings the controller too.
    Without either it is a device of its own, bought by the measure
    ``optimize_behaviour_for_self_consumption_of_pv`` at the price of the class ``ENERGY_MANAGEMENT_SYSTEM``.
    """

    @dataclass(frozen=True)
    class Equipment:
        """One component class of the twins, the measure that replaces it and what dates it.

        Args:
            component_class: The HiSim component class name, which is also the key of
                :attr:`~hisim.economics.adapter.FactsExtractors.BY_CLASS_NAME` its facts come from.
            measure_id: The catalogue measure that replaces it, or ``None`` when no measure does.
            dated_by: The ``house`` block whose ``installation_year`` it shares when the request
                states one, or ``None`` when no block dates it; either way an unstated year is the
                :class:`UnknownAge` mid-life year.
            additional_component_classes: Other component classes that do the same job in some twins, e.g.
                ``StratifiedDHWStorage`` beside ``SimpleDHWStorage``.
            additional_measure_ids: Further measures that replace it. They come before ``measure_id`` when a package has both,
                e.g. ``solar_thermal_system`` installs a cylinder with two coils, so ``hot_water_system`` buys none.
        """

        component_class: str
        measure_id: Optional[str]
        dated_by: Optional[str]
        additional_component_classes: Tuple[str, ...] = ()
        additional_measure_ids: Tuple[str, ...] = ()

        def all_component_classes(self) -> Tuple[str, ...]:
            """Return every component class that does this job in some twin."""
            return (self.component_class, *self.additional_component_classes)

        def all_measure_ids(self) -> Tuple[str, ...]:
            """Return every measure that replaces the equipment. The first one a package has buys it, wherever it stands in the package."""
            return self.additional_measure_ids if self.measure_id is None else (*self.additional_measure_ids, self.measure_id)

        def replacing_measure(self, measure_ids: Collection[str]) -> Optional[str]:
            """Return the measure of a package that replaces the equipment, or None when the package keeps it."""
            return next((measure_id for measure_id in self.all_measure_ids() if measure_id in measure_ids), None)

    #: Every row, in the order the register lists them.
    ALL: ClassVar[Tuple["TwinEquipment.Equipment", ...]] = (
        Equipment(
            component_class="SimpleHotWaterStorage",
            measure_id="heating_system",
            dated_by="heating",
            additional_component_classes=("StratifiedHotWaterStorage",),
        ),
        Equipment(
            component_class="SimpleDHWStorage",
            measure_id="hot_water_system",
            dated_by="heating",
            additional_component_classes=("StratifiedDHWStorage",),
            additional_measure_ids=("solar_thermal_system",),
        ),
        Equipment(component_class="HeatDistribution", measure_id="heat_distribution_system", dated_by="heating"),
        Equipment(component_class="ElectricityMeter", measure_id=None, dated_by=None),
        Equipment(component_class="GasMeter", measure_id=None, dated_by=None),
        Equipment(component_class=EnergyManagement.COMPONENT_CLASS, measure_id=EnergyManagement.MEASURE, dated_by=None),
    )

    #: Why a measure buys nothing when another one of the package buys the same equipment, by (that measure, the other one). Every
    #: two measures of one row need an entry.
    SUPERSEDED_MEASURE_NOTES: ClassVar[Dict[Tuple[str, str], str]] = {
        ("hot_water_system", "solar_thermal_system"): (
            "the package also carries solar_thermal_system, which installs the bivalent stratified "
            "hot-water cylinder; hot_water_system buys no second cylinder"
        ),
    }

    @classmethod
    def superseded_measures(cls, twin: Any, measure_ids: Collection[str]) -> Dict[str, str]:
        """Return the measures of a package that buy nothing because another one buys the same equipment, each with its note.

        Example: a package with ``solar_thermal_system`` and ``hot_water_system`` buys one cylinder, that of the solar system.

        Args:
            twin: The realized twin of the calculation, or None in a test without twins, which has no such measure.
            measure_ids: The measures of the package.
        """
        notes: Dict[str, str] = {}
        for equipment in cls.ALL if twin is not None else ():
            buyer = equipment.replacing_measure(measure_ids)
            others = [measure_id for measure_id in equipment.all_measure_ids() if measure_id in measure_ids and measure_id != buyer]
            if buyer is not None and others and twin.cost_facts(equipment.all_component_classes()) is not None:
                notes.update({measure_id: cls.SUPERSEDED_MEASURE_NOTES[(measure_id, buyer)] for measure_id in others})
        return notes

    @staticmethod
    def owner_of(equipment: Equipment, house: Mapping[str, Any], controls: Optional[Mapping[str, Any]]) -> Optional[EnergyManagerOwner]:
        """Return the system that brings a piece of equipment with it, or None when the equipment is a purchase of its own.

        Only the energy manager can be part of another system (:meth:`EnergyManagement.owner`).

        Args:
            equipment: The row.
            house: The house model of the twin the equipment is in.
            controls: The options of that house's ``temperature_control_system``, or None without one.
        """
        return EnergyManagement.owner(house, controls) if equipment.component_class == EnergyManagement.COMPONENT_CLASS else None

    @classmethod
    def costless_parts(cls, twin: Any, house: Mapping[str, Any], controls: Optional[Mapping[str, Any]]) -> Dict[str, CostlessPart]:
        """Return the equipment of a twin that another system brings with it, each with why it costs nothing.

        The energy manager is one where a battery or a heating control brings it, whether the house keeps that system or the
        package installs it. The engine sets its costs to zero and renews it on the life of the system it is part of, so it has
        no due years of its own. A battery itself is priced as bought: only its controller is costless.

        Args:
            twin: The realized twin of the calculation, or None in a test without twins, which has no such part.
            house: The house model of the twin.
            controls: The options of the house's ``temperature_control_system``, or None without one.
        """
        parts: Dict[str, CostlessPart] = {}
        for equipment in cls.ALL if twin is not None else ():
            owner = cls.owner_of(equipment, house, controls)
            installed = None if owner is None else twin.cost_facts(equipment.all_component_classes())
            if owner is not None and installed is not None:
                parts[installed[0]] = CostlessPart(reason=owner.note, lifetime_of_asset_class=owner.asset_class)
        return parts
