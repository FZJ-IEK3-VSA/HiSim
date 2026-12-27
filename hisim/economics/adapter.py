"""Compatibility adapter: reads cost facts from components by class name.

Facts come from a component's own `get_cost_facts()` where it has one, and otherwise from the
class-name table here, so `hisim.economics` imports no component module. `bridge.py` is the only
caller; an entry becomes dead once its component implements the hook. Metered energy flows are
read from each meter's declared `metered_exchanges()` directly in `bridge.py`, not through a
meter table here.
"""

from __future__ import annotations

import numbers
from dataclasses import dataclass
from typing import Any, Callable, ClassVar, Dict, List, Optional, Sequence, Tuple

from hisim import loadtypes as lt, log
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts, CostRelevance, EnergyFlowFacts
from hisim.contracts.economics_input import ComponentEconomicsRecord
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.loadtypes import ComponentType, Units


def _quantity_value(value: Any) -> float:
    """Return the plain float of a `hisim.units` Quantity, or the value itself if it is already a number.

    Config fields are typed `Quantity` in some components and bare floats in others. No unit conversion is done; each
    caller applies its own factor (e.g. `* 1e-3` for W to kW).
    """
    return float(getattr(value, "value", value))


def _resolved_float(value: Any, field_name: str) -> float:
    """Return a plain float from a resolved numeric value, refusing unresolved or non-numeric values."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise TypeError(f"expected a concrete numeric value for {field_name}, got {value!r}")
    return float(value)


def class_name_of(component: Any) -> str:
    """Return the component class name for either a frozen :class:`ComponentEconomicsRecord` or a component stub."""
    if isinstance(component, ComponentEconomicsRecord):
        return component.class_name
    return type(component).__name__


def _config_of(component: Any) -> Any:
    """Return the resolved scalar config view of a :class:`ComponentEconomicsRecord`, or ``component.config``."""
    if isinstance(component, ComponentEconomicsRecord):
        return component.config_view()
    return component.config


def _boiler_facts(config: Any) -> Optional[ComponentCostFacts]:
    """Return the cost facts of a `GenericBoiler`, whose asset class depends on the fuel it burns.

    Gas, oil, hydrogen, pellet and wood-chip boilers are separately priced asset classes, so the configured fuel
    carrier decides the `ComponentType` and the KPI tag. The size is the maximal thermal power in kW.

    Returns:
        The facts, or None for a carrier with no boiler asset class; `extract_cost_facts` turns that None into an
            unresolved subject.
    """
    carrier_map = {
        lt.LoadTypes.GAS: (ComponentType.GAS_HEATER, KpiTagEnumClass.GAS_BOILER),
        lt.LoadTypes.OIL: (ComponentType.OIL_HEATER, KpiTagEnumClass.OIL_BOILER),
        lt.LoadTypes.GREEN_HYDROGEN: (ComponentType.HYDROGEN_HEATER, KpiTagEnumClass.HYDROGEN_BOILER),
        lt.LoadTypes.PELLETS: (ComponentType.PELLET_HEATER, KpiTagEnumClass.PELLET_BOILER),
        lt.LoadTypes.WOOD_CHIPS: (ComponentType.WOOD_CHIP_HEATER, KpiTagEnumClass.WOOD_CHIP_BOILER),
    }
    mapping = carrier_map.get(config.energy_carrier)
    if mapping is None:
        return None
    asset_class, kpi_tag = mapping
    return ComponentCostFacts(
        asset_class=asset_class,
        size=_resolved_float(config.maximal_thermal_power_in_watt, "maximal_thermal_power_in_watt") * 1e-3,
        size_unit=Units.KILOWATT,
        kpi_tag=kpi_tag,
    )


def _hds_facts(config: Any) -> Optional[ComponentCostFacts]:
    """Return the cost facts of a `HeatDistribution`, whose asset class depends on the emitter type.

    Floor heating and radiators are separately priced, sized in m² of conditioned floor area. The emitter type is
    matched by the name of its `HeatDistributionSystemType` member, so an enum member and a serialized string both
    work.

    Returns:
        The facts, or None for an emitter type with no cost database entry; that None
            becomes an unresolved subject.
    """
    heating_system = getattr(config, "heating_system", None)
    heating_name = getattr(heating_system, "name", heating_system)
    if heating_name == "FLOORHEATING":
        asset_class = ComponentType.HEAT_DISTRIBUTION_SYSTEM_FLOORHEATING
    elif heating_name == "RADIATOR":
        asset_class = ComponentType.HEAT_DISTRIBUTION_SYSTEM_RADIATOR
    elif heating_name == "LOW_TEMPERATURE_RADIATOR":
        asset_class = ComponentType.HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR
    else:
        return None
    return ComponentCostFacts(
        asset_class=asset_class,
        size=_resolved_float(config.absolute_conditioned_floor_area_in_m2, "absolute_conditioned_floor_area_in_m2"),
        size_unit=Units.SQUARE_METER,
        kpi_tag=KpiTagEnumClass.HEAT_DISTRIBUTION_SYSTEM,
    )


def _air_conditioner_facts(air_conditioner_type: lt.AirConditionerType, nominal_cooling_power_in_watt: float) -> ComponentCostFacts:
    """Return the cost facts of an air conditioner, whose asset class is that of its kind, in kW of nominal cooling power."""
    asset_class_by_type = {
        lt.AirConditionerType.SPLIT: ComponentType.AIR_CONDITIONER_SPLIT,
        lt.AirConditionerType.MULTI_SPLIT: ComponentType.AIR_CONDITIONER_MULTI_SPLIT,
        lt.AirConditionerType.VRF: ComponentType.AIR_CONDITIONER_VRF,
    }
    return ComponentCostFacts(
        asset_class=asset_class_by_type[air_conditioner_type],
        size=nominal_cooling_power_in_watt / 1000.0,
        size_unit=Units.KILOWATT,
        kpi_tag=KpiTagEnumClass.AIR_CONDITIONER,
    )


class FactsExtractors:
    """Component class name -> function turning that component's config into `ComponentCostFacts`.

    Keyed by class name so `hisim.economics` imports no component module.
    `tests/test_economics_adapter_contract.py` resolves every key against the real classes and runs every extractor on
    the real default configs, so a renamed class or config field fails a test. Each entry states the asset class, the
    config field the size comes from, the unit conversion and the KPI tag; entries are removed as components implement
    `get_cost_facts()`.
    """

    BY_CLASS_NAME: ClassVar[Dict[str, Callable[[Any], Optional[ComponentCostFacts]]]] = {
        # HeatPumpHplib has no entry: it is not a class in hisim.components, and the
        # contract test refuses such a key. The heat pump is MoreAdvancedHeatPumpHPLib below.
        "MoreAdvancedHeatPumpHPLib": lambda config: ComponentCostFacts(
            asset_class=ComponentType.HEAT_PUMP,
            size=_quantity_value(config.set_thermal_output_power_in_watt) * 1e-3,
            size_unit=Units.KILOWATT,
            kpi_tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING_AND_DOMESTIC_HOT_WATER,
        ),
        "Battery": lambda config: ComponentCostFacts(
            asset_class=ComponentType.BATTERY,
            size=config.custom_battery_capacity_generic_in_kilowatt_hour,
            size_unit=Units.KWH,
            kpi_tag=KpiTagEnumClass.BATTERY,
        ),
        "AirConditioner": lambda config: _air_conditioner_facts(config.air_conditioner_type, config.nominal_cooling_power_in_watt),
        "PVSystem": lambda config: ComponentCostFacts(
            asset_class=ComponentType.PV,
            size=config.power_in_watt * 1e-3,
            size_unit=Units.KILOWATT,
            kpi_tag=KpiTagEnumClass.ROOFTOP_PV,
        ),
        "GenericBoiler": _boiler_facts,
        "DistrictHeating": lambda config: ComponentCostFacts(
            asset_class=ComponentType.DISTRICT_HEATING,
            size=config.connected_load_in_w * 1e-3,
            size_unit=Units.KILOWATT,
            kpi_tag=KpiTagEnumClass.DISTRICT_HEATING,
        ),
        "ElectricHeating": lambda config: ComponentCostFacts(
            asset_class=ComponentType.ELECTRIC_HEATER,
            size=config.maximum_electric_power_w * 1e-3,
            size_unit=Units.KILOWATT,
            kpi_tag=KpiTagEnumClass.ELECTRIC_HEATING,
        ),
        "HeatDistribution": _hds_facts,
        # The two vessels are two asset classes, priced alike, because the existing-asset register
        # matches by class: a RenoVisor heating_system measure replaces the buffer and keeps the
        # hot-water cylinder, and with one class the register could not say which was kept.
        "SimpleHotWaterStorage": lambda config: ComponentCostFacts(
            asset_class=ComponentType.SPACE_HEATING_STORAGE,
            size=_resolved_float(config.volume_heating_water_storage_in_liter, "volume_heating_water_storage_in_liter"),
            size_unit=Units.LITER,
            kpi_tag=KpiTagEnumClass.STORAGE_HOT_WATER_SPACE_HEATING,
        ),
        "StratifiedHotWaterStorage": lambda config: ComponentCostFacts(
            asset_class=ComponentType.SPACE_HEATING_STORAGE,
            size=_resolved_float(config.volume_heating_water_storage_in_liter, "volume_heating_water_storage_in_liter"),
            size_unit=Units.LITER,
            kpi_tag=KpiTagEnumClass.STORAGE_HOT_WATER_SPACE_HEATING,
        ),
        "SimpleDHWStorage": lambda config: ComponentCostFacts(
            asset_class=ComponentType.DOMESTIC_HOT_WATER_STORAGE,
            size=_resolved_float(config.volume_heating_water_storage_in_liter, "volume_heating_water_storage_in_liter"),
            size_unit=Units.LITER,
            kpi_tag=KpiTagEnumClass.STORAGE_DOMESTIC_HOT_WATER,
        ),
        "StratifiedDHWStorage": lambda config: ComponentCostFacts(
            asset_class=ComponentType.DOMESTIC_HOT_WATER_STORAGE,
            size=_resolved_float(config.volume_heating_water_storage_in_liter, "volume_heating_water_storage_in_liter"),
            size_unit=Units.LITER,
            kpi_tag=KpiTagEnumClass.STORAGE_DOMESTIC_HOT_WATER,
        ),
        "SolarThermalSystem": lambda config: ComponentCostFacts(
            asset_class=ComponentType.SOLAR_THERMAL_SYSTEM,
            size=_resolved_float(config.area_m2, "area_m2"),
            size_unit=Units.SQUARE_METER,
            kpi_tag=KpiTagEnumClass.SOLAR_THERMAL,
        ),
        "ElectricityMeter": lambda config: ComponentCostFacts(
            asset_class=ComponentType.ELECTRICITY_METER,
            size=1.0,
            size_unit=Units.ANY,
            kpi_tag=KpiTagEnumClass.ELECTRICITY_METER,
        ),
        "GasMeter": lambda config: ComponentCostFacts(
            asset_class=ComponentType.GAS_METER,
            size=1.0,
            size_unit=Units.ANY,
            kpi_tag=KpiTagEnumClass.GAS_METER,
        ),
        "L2GenericEnergyManagementSystem": lambda config: ComponentCostFacts(
            asset_class=ComponentType.ENERGY_MANAGEMENT_SYSTEM,
            size=1.0,
            size_unit=Units.ANY,
            kpi_tag=KpiTagEnumClass.ENERGY_MANAGEMENT_SYSTEM,
        ),
        # The two devices of the electrolyzer setup. Both are industrial equipment priced from the
        # proposed rows migrated into devices_DE.json, not household appliances; see the `notes` of
        # those entries for what "proposed" means for a figure that rests on them.
        "Electrolyzer": lambda config: ComponentCostFacts(
            asset_class=ComponentType.ELECTROLYZER,
            size=config.nom_load,
            size_unit=Units.KILOWATT,
            kpi_tag=KpiTagEnumClass.ELECTROLYZER,
        ),
        "Transformer": lambda config: ComponentCostFacts(
            asset_class=ComponentType.TRANSFORMER_AND_RECTIFIER,
            size=config.rated_power_in_kilowatt,
            size_unit=Units.KILOWATT,
            kpi_tag=KpiTagEnumClass.TRANSFORMER,
        ),
    }


@dataclass
class FactsExtraction:
    """The outcome of asking one component for its cost facts, with a reason when there are none.

    At most one field is set. `facts` means resolved. `unresolved_reason` means the component should have produced
    facts and did not; `bridge.py` then aborts the evaluation. `not_installed_reason` means the component is configured
    at zero size and is left out of the cost model, as if the setup had not built it. All three None is what a
    `FREE_OF_COST` class or an unknown, undeclared class returns. The adapter returns this record instead of raising
    because it is also used for inspection and in tests; the bridge decides what fails.
    """

    facts: Optional[ComponentCostFacts] = None
    #: Why a component that should have had facts produced none; None when there is nothing to
    #: report (an unknown, undeclared class, or facts extracted successfully).
    unresolved_reason: Optional[str] = None
    #: Why a component that *could* be described contributes nothing anyway: it is configured at
    #: zero size. Reported and logged, never a failure — see the class docstring.
    not_installed_reason: Optional[str] = None

    def __post_init__(self) -> None:
        """Refuse a record that states more than one answer.

        Raises:
            ValueError: If more than one of `facts`, `unresolved_reason` and `not_installed_reason` is set.
        """
        stated = [
            name
            for name, value in (
                ("facts", self.facts),
                ("unresolved_reason", self.unresolved_reason),
                ("not_installed_reason", self.not_installed_reason),
            )
            if value is not None
        ]
        if len(stated) > 1:
            raise ValueError(
                f"FactsExtraction states {' and '.join(stated)} at once; at most one of facts, "
                "unresolved_reason and not_installed_reason may be set, because the caller reads "
                "them by branch order and would silently drop the rest."
            )


# The returns state the precedence order: hook, declared free of cost, declared priced but
# undescribable, unknown class, unpriceable configuration, extractor failure, no facts, facts.
def extract_cost_facts(component: Any) -> FactsExtraction:  # pylint: disable=too-many-return-statements
    """Return the cost facts of one component: its own `get_cost_facts()` first, the adapter table second.

    Precedence: a component's `get_cost_facts()` wins; if it returns None on a class declared `FREE_OF_COST`,
    the component has no cost and the table is not consulted; any other None falls through to the table. Without a
    reason only an unknown, undeclared class comes back. An unresolved reason is returned when a registered extractor
    yields None, when a class declared `PRICED` has neither hook nor table entry, when an extractor fails on a missing
    config field, and when a `CostDataError` is raised. Facts describing a zero-size component come back as
    `not_installed_reason` (e.g. a PV system sized at zero share of the roof), so they skip the component instead of
    aborting the evaluation.

    Args:
        component: The component's frozen record, whose hook was asked when the record was made, or a component; of a
            component only its class name, `cost_relevance`, `config` and the optional hook are read.

    Returns:
        A `FactsExtraction` with facts, an unresolved reason, a not-installed reason, or nothing for an unknown
            undeclared class.
    """
    if isinstance(component, ComponentEconomicsRecord):
        if component.declared_cost_facts_error is not None:
            return FactsExtraction(unresolved_reason=component.declared_cost_facts_error)
        if component.declared_cost_facts is not None:
            return _resolved_or_not_installed(component, component.declared_cost_facts)
        relevance = component.cost_relevance
        if relevance == CostRelevance.FREE_OF_COST:
            return FactsExtraction()
    else:
        relevance = getattr(type(component), "cost_relevance", CostRelevance.UNDECLARED)
        getter = getattr(component, "get_cost_facts", None)
        if getter is not None:
            facts: Optional[ComponentCostFacts]
            try:
                facts = getter()
            except NotImplementedError:
                facts = None
            if facts is not None:
                return _resolved_or_not_installed(component, facts)
            if relevance == CostRelevance.FREE_OF_COST:
                return FactsExtraction()
    class_name = class_name_of(component)
    extractor = FactsExtractors.BY_CLASS_NAME.get(class_name)
    if extractor is None:
        if relevance == CostRelevance.PRICED:
            return FactsExtraction(
                unresolved_reason=(
                    f"class {class_name} declares cost_relevance PRICED, but neither "
                    "get_cost_facts() nor the adapter table FactsExtractors.BY_CLASS_NAME "
                    "yields facts for it, so nothing can describe it to the cost model"
                )
            )
        return FactsExtraction()
    try:
        extracted: Optional[ComponentCostFacts] = extractor(_config_of(component))
    except CostDataError as err:
        return FactsExtraction(unresolved_reason=str(err))
    except (AttributeError, TypeError, ValueError) as err:
        log.warning(f"Cost adapter could not extract facts from {class_name}: {err}")
        return FactsExtraction(
            unresolved_reason=(
                f"the registered cost extractor for class {class_name} failed with "
                f"{type(err).__name__}: {err} — most likely a config field it reads has been "
                "renamed, which would drop the component from the cost model"
            )
        )
    if extracted is None:
        return FactsExtraction(
            unresolved_reason=(
                f"the registered cost extractor for class {class_name} returned no facts "
                "(unmapped fuel or unpriced variant?), so the component would be dropped from "
                "the cost model while counting as priced"
            )
        )
    return _resolved_or_not_installed(component, extracted)


def _resolved_or_not_installed(component: Any, facts: ComponentCostFacts) -> FactsExtraction:
    """Return resolved facts, or a not-installed skip if the facts say the component has zero size.

    Shared by the hook and the table branch of `extract_cost_facts`, so both treat a zero-size component the same way:
    it is left out of pricing. `bridge.py` separately checks that such a component moved no energy
    (`_non_zero_energy_flows`).

    Args:
        component: Only its class name is read, for the reason string.
        facts: The facts the hook or the extractor produced.

    Returns:
        A resolved `FactsExtraction`, or one carrying only `not_installed_reason`.
    """
    if not facts.is_not_installed():
        return FactsExtraction(facts=facts)
    return FactsExtraction(
        not_installed_reason=(
            f"{class_name_of(component)} ({facts.asset_class.value}) is configured at zero size — "
            "not installed, so it is excluded from pricing"
        )
    )


def get_cost_facts(component: Any) -> Optional[ComponentCostFacts]:
    """Return just the facts of `extract_cost_facts`, dropping any reason, for callers that only inspect.

    For interactive inspection. `bridge.py` uses `extract_cost_facts`, because dropping the reason
    would let a component vanish from the cost results silently.
    """
    return extract_cost_facts(component).facts


def get_energy_flow_facts(
    component: Any, all_outputs: Any, postprocessing_results: Any
) -> Optional[EnergyFlowFacts]:
    """Return the component's own energy flow declaration, or None if it has none.

    `bridge.py` asks this first and bills from the component's declared `metered_exchanges()` otherwise.
    `EnergyFlowFacts` carries carrier and kWh but no capacity peaks, so peaks still come from the electricity
    exchange's import output when one is declared.

    Args:
        component: The component to ask, or its frozen record, which holds the answer already; one without the hook, or
            with the base implementation, yields None.
        all_outputs: The run's output declarations, passed through to the hook.
        postprocessing_results: The results frame, passed through to the hook.

    Returns:
        The declared flows, or None. A hook raising `NotImplementedError` counts as not implemented; any other
            exception propagates, so a failing meter is never billed as zero.
    """
    if isinstance(component, ComponentEconomicsRecord):
        if component.declared_energy_flow_facts_error is not None:
            raise CostDataError(component.declared_energy_flow_facts_error)
        return component.declared_energy_flow_facts
    getter = getattr(component, "get_energy_flow_facts", None)
    if getter is None:
        return None
    try:
        flows: Optional[EnergyFlowFacts] = getter(all_outputs, postprocessing_results)
    except NotImplementedError:
        return None
    return flows


def effective_cost_relevance(component: Any) -> CostRelevance:
    """Return the component class's declared cost role.

    Only the class's `cost_relevance` declaration is read; nothing is inferred from the adapter tables, so a class that
    declares nothing is `UNDECLARED`, which `bridge.py` treats as fatal. A meter that also costs money declares `METER`
    and is still asked for cost facts.

    Args:
        component: The component to classify; only its class's `cost_relevance` attribute is read, so this never
            raises.

    Returns:
        The declared `CostRelevance`, or `CostRelevance.UNDECLARED`.
    """
    if isinstance(component, ComponentEconomicsRecord):
        return component.cost_relevance
    declared: CostRelevance = getattr(type(component), "cost_relevance", CostRelevance.UNDECLARED)
    return declared


def effective_weather_year(
    explicit_weather_year: Optional[int],
    components: Sequence[Any],
) -> Optional[int]:
    """Return the effective weather year of a simulation run, or ``None`` when none is uniquely known.

    When the run sets an explicit ``weather_year`` on its simulation parameters, that year wins. Otherwise each
    weather component's declared calendar years are collected (from a frozen :class:`ComponentEconomicsRecord` or a
    live component's ``declared_weather_years()`` hook): if at least one weather component is present and every
    weather component declares the same single year, that year is returned; otherwise ``None``.

    Args:
        explicit_weather_year: ``SimulationParameters.weather_year`` (or ``RunParameters.weather_year``), or
            ``None`` when unset.
        components: Frozen :class:`ComponentEconomicsRecord` entries or live component instances.

    Returns:
        The single effective weather year, or ``None`` (no weather component, yearless source such as DWD TRY or EPW,
        multi-year file without an explicit selection, or disagreeing weather components).
    """
    if explicit_weather_year is not None:
        return explicit_weather_year
    declared_per_weather: List[Tuple[int, ...]] = []
    for component in components:
        if isinstance(component, ComponentEconomicsRecord):
            if component.declared_weather_years is not None:
                declared_per_weather.append(component.declared_weather_years)
            continue
        getter = getattr(component, "declared_weather_years", None)
        if callable(getter):
            years = getter()
            declared_per_weather.append(() if years is None else tuple(sorted(years)))
    if not declared_per_weather or any(len(years) != 1 for years in declared_per_weather):
        return None
    distinct = {years[0] for years in declared_per_weather}
    return next(iter(distinct)) if len(distinct) == 1 else None
