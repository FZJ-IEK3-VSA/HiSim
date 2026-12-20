"""Tests of the sizing-fact engine (``hisim/config/engine.py``) and its binding rule.

Covers the three phases (registration, graph validation, fixed-point resolution) and the
one binding rule that replaced the old fact scoping: a bare fact binds only when exactly
one config in the resolved set declares it, an explicit ``sources`` mapping decides every
other case, the seed context is a provider like any other, and a provider whose value is
``None`` still counts. Also covers the sibling-read machinery (``Self`` terms, intra-config
ordering, the cycle error), the many read and its one aggregation ``Sum``, and the provenance the resolution
leaves behind in ``sizing_record`` and the ``ResolutionReport``.
"""

import json
import random
from dataclasses import dataclass
from typing import ClassVar, Dict, Optional

import pytest
from dataclasses_json import dataclass_json

from hisim.config import (
    AUTO,
    ComponentID,
    ConfigBase,
    ConfigSizingError,
    Many,
    Self,
    Sizable,
    Size,
    SizingContext,
    SizingError,
    SizingFactEngine,
    Sum,
    law,
    sized_field,
)
from hisim.config.contributions import FactContribution
from hisim.config.engine import resolve_all
from hisim.config.sizing import resolve_config
from hisim.config.report import LookupMode
from hisim.loadtypes import HeatDistributionSystemType


@dataclass_json
@dataclass
class _ProducerConfig(ConfigBase):
    """A fixture producer contributing its own resolved power as a sizing fact."""

    component_id: ComponentID
    power_in_watt: Sizable[float] = sized_field(rule=1.0 * Size.HEATING_LOAD_IN_WATT)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._ProducerConfig"


_ProducerConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("maximal_thermal_power_in_watt",),
        compute=lambda config, ctx: {"maximal_thermal_power_in_watt": config.power_in_watt},
    ),
)


@dataclass_json
@dataclass
class _NullProducerConfig(ConfigBase):
    """A fixture producer whose declared fact is switched off, hence contributed as null."""

    component_id: ComponentID

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._NullProducerConfig"


_NullProducerConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("maximal_thermal_power_in_watt",),
        compute=lambda config, ctx: {"maximal_thermal_power_in_watt": None},
    ),
)


@dataclass_json
@dataclass
class _FlowProducerConfig(ConfigBase):
    """A fixture producer of a fact that only one config in the fixtures declares."""

    component_id: ComponentID

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._FlowProducerConfig"


_FlowProducerConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("water_mass_flow_rate_in_kg_per_second",),
        compute=lambda config, ctx: {"water_mass_flow_rate_in_kg_per_second": 0.27},
    ),
)


@dataclass_json
@dataclass
class _ConsumerConfig(ConfigBase):
    """A fixture consumer sized from a producer's contributed power fact."""

    component_id: ComponentID
    band_in_watt: Sizable[float] = sized_field(rule=0.5 * Size.MAXIMAL_THERMAL_POWER_IN_WATT)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._ConsumerConfig"


@dataclass_json
@dataclass
class _OptionalConsumerConfig(ConfigBase):
    """A fixture consumer whose one sized field may legitimately end up holding nothing."""

    component_id: ComponentID
    band_in_watt: Sizable[Optional[float]] = sized_field(
        rule=0.5 * Size.MAXIMAL_THERMAL_POWER_IN_WATT, optional=True
    )

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._OptionalConsumerConfig"


@dataclass_json
@dataclass
class _MixedConsumerConfig(ConfigBase):
    """A fixture consumer reading one fact from both an optional and a required field."""

    component_id: ComponentID
    band_in_watt: Sizable[Optional[float]] = sized_field(
        rule=0.5 * Size.MAXIMAL_THERMAL_POWER_IN_WATT, optional=True
    )
    floor_in_watt: Sizable[float] = sized_field(rule=0.25 * Size.MAXIMAL_THERMAL_POWER_IN_WATT)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._MixedConsumerConfig"


@dataclass_json
@dataclass
class _FlowConsumerConfig(ConfigBase):
    """A fixture consumer of the unambiguous mass-flow fact, which needs no mapping."""

    component_id: ComponentID
    flow_in_kg_per_second: Sizable[float] = sized_field(
        rule=Size.WATER_MASS_FLOW_RATE_IN_KG_PER_SECOND.rounded(2)
    )

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._FlowConsumerConfig"


@dataclass_json
@dataclass
class _FailingProducerConfig(ConfigBase):
    """A fixture producer whose contribution raises the exception it is given, as a profile that cannot be loaded."""

    component_id: ComponentID

    #: What the contribution raises; set by the test before resolving.
    ERROR: ClassVar[Exception] = RuntimeError("the profile source is unreachable")

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._FailingProducerConfig"

    @staticmethod
    def raise_error(config: "_FailingProducerConfig", ctx: SizingContext) -> Dict[str, float]:
        """Raises :attr:`ERROR`, whatever is asked."""
        del config, ctx
        raise _FailingProducerConfig.ERROR


_FailingProducerConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(facts=("minimal_thermal_power_in_watt",), compute=_FailingProducerConfig.raise_error),
)


def _producer(name: str) -> _ProducerConfig:
    """Builds a producer fixture with the given instance name."""
    return _ProducerConfig(component_id=ComponentID(name=name))


def _consumer(name: str) -> _ConsumerConfig:
    """Builds a consumer fixture with the given instance name."""
    return _ConsumerConfig(component_id=ComponentID(name=name))


# ---------------------------------------------------------------- T-1: the pilots


@pytest.mark.base
def test_the_pilot_chain_resolves_without_any_sources_mapping():
    """Building → room thermostat → HDS controller → HDS / boiler resolves seedlessly and keeps its numbers.

    Failure mode caught: the binding rule demanding a ``sources`` entry for a scenario in
    which every fact has exactly one provider — the unambiguous case must stay free of
    declarations — or the rework quietly changing a resolved pilot value.
    """
    from hisim.components.building import BuildingConfig
    from hisim.components.generic_boiler import GenericBoilerConfig
    from hisim.components.heat_distribution_system import HeatDistributionConfig, HeatDistributionControllerConfig
    from hisim.components.room_thermostat import RoomThermostatConfig

    building = BuildingConfig.preset_german_single_family_home("Building")
    # The design temperature is the weather's (D-21); the chain below seeds it as a fact, and the
    # heating load this line reads has to be the one the same number produces.
    stated = BuildingConfig.preset_german_single_family_home("Building")
    stated.heating_reference_temperature_in_celsius = -7.0
    heating_load = SizingContext.for_building(stated).one("heating_load_in_watt")
    controller = HeatDistributionControllerConfig.preset_building_derived("HeatDistributionController")
    hds = HeatDistributionConfig.preset_building_derived("HeatDistributionSystem")
    boiler = GenericBoilerConfig.preset_condensing_gas("CondensingGasBoiler")
    # The room thermostat owns the room band and is the one provider of the heating set point the controller reads.
    thermostat = RoomThermostatConfig.preset_reference_band("RoomThermostat")
    # The chain has no weather, and the building now reads two facts the weather provides -- which
    # weather it is computed against and the design temperature it is computed for -- so both are
    # seeded: the seed is the surrounding system, and here the system is the test.
    resolved = resolve_all(
        [hds, boiler, building, controller, thermostat],
        seed=SizingContext(
            weather_identity="pilot weather", heating_reference_temperature_in_celsius=-7.0
        ),
    )  # deliberately shuffled
    resolved_hds, resolved_boiler = resolved[0], resolved[1]
    # the design flow carries the emitters' rating, 1.1 times the heating load, at the floor heating's 7 K
    assert resolved_hds.water_mass_flow_rate_in_kg_per_second == 0.29
    assert resolved_hds.emitter_design_load_in_watt == pytest.approx(heating_load * 1.1)
    assert resolved_hds.heating_system is HeatDistributionSystemType.FLOORHEATING
    assert resolved_hds.absolute_conditioned_floor_area_in_m2 == pytest.approx(121.2)
    assert heating_load is not None
    assert resolved_boiler.maximal_thermal_power_in_watt == pytest.approx(heating_load * 1.1)
    assert resolved_boiler.minimal_thermal_power_in_watt == pytest.approx(heating_load * 1.1 * 0.2)
    assert resolved_boiler.sizing_record  # provenance for the audit trail


@pytest.mark.base
def test_a_single_provider_binds_without_a_mapping_and_leaves_the_input_untouched():
    """One declared provider makes the bare fact bind; the input configs are never mutated."""
    template = _consumer("Controller")
    assert template.band_in_watt is AUTO
    resolved = resolve_all(
        [_producer("Boiler"), template], seed=SizingContext(heating_load_in_watt=4_000.0)
    )
    assert template.band_in_watt is AUTO
    assert resolved[1].band_in_watt == 2_000.0


# ------------------------------------------------- T-2: ambiguity and explicit sources


@pytest.mark.base
def test_two_providers_of_one_fact_raise_with_both_candidates_and_a_paste_ready_mapping():
    """Ambiguity names every candidate and the exact ``sources`` snippet that resolves it.

    Failure mode caught: the engine picking one of two equally declared providers — the
    resolved numbers would look plausible while silently depending on listing order — or
    an error that says "ambiguous" without telling the author what to write.
    """
    with pytest.raises(ConfigSizingError) as raised:
        resolve_all(
            [_producer("pv_east"), _producer("pv_south"), _consumer("battery")],
            seed=SizingContext(heating_load_in_watt=10_000.0),
        )
    message = str(raised.value)
    assert "'maximal_thermal_power_in_watt' needed by 'battery' is provided by pv_east, pv_south" in message
    assert (
        "sources={'battery': {'maximal_thermal_power_in_watt': "
        "'<one of pv_east.maximal_thermal_power_in_watt or "
        "pv_south.maximal_thermal_power_in_watt>'}}"
    ) in message


@pytest.mark.base
def test_an_explicit_mapping_binds_the_named_provider():
    """With the mapping written, the consumer sizes from exactly the provider it names."""
    resolved = resolve_all(
        [_producer("pv_east"), _producer("pv_south"), _consumer("battery")],
        seed=SizingContext(heating_load_in_watt=10_000.0),
        sources={"battery": {"maximal_thermal_power_in_watt": "pv_south.maximal_thermal_power_in_watt"}},
    )
    assert resolved[2].band_in_watt == 5_000.0
    engine_lookup = [entry for entry in _run_engine_lookups(
        [_producer("pv_east"), _producer("pv_south"), _consumer("battery")],
        {"battery": {"maximal_thermal_power_in_watt": "pv_south.maximal_thermal_power_in_watt"}},
    ) if entry.consumer == "battery"]
    assert engine_lookup[0].source == "pv_south"
    assert engine_lookup[0].mode == LookupMode.EXPLICIT
    assert engine_lookup[0].candidates == ("pv_east", "pv_south")


def _run_engine_lookups(configs, sources):
    """Runs an engine over the fixtures and returns its recorded fact lookups."""
    engine = SizingFactEngine(seed=SizingContext(heating_load_in_watt=10_000.0), sources=sources)
    engine.resolve_all(configs)
    return engine.report.lookups


@pytest.mark.base
def test_a_mapping_to_a_config_that_does_not_declare_the_fact_is_rejected():
    """Pointing at a non-provider is an error naming what that config actually declares."""
    with pytest.raises(ConfigSizingError, match="does not declare 'maximal_thermal_power_in_watt'"):
        resolve_all(
            [_producer("pv_east"), _producer("pv_south"), _consumer("battery")],
            seed=SizingContext(heating_load_in_watt=10_000.0),
            sources={"battery": {"maximal_thermal_power_in_watt": "battery.maximal_thermal_power_in_watt"}},
        )


@pytest.mark.base
def test_the_seed_context_is_a_provider_and_collides_with_a_declared_one():
    """A seeded fact that a present config also declares is an ambiguity, not a preference.

    Failure mode caught: the seed silently winning over (or losing to) a component that
    computes the same fact, so a setup that seeds *and* passes the provider would size
    against a value nobody can point at afterwards.
    """
    with pytest.raises(ConfigSizingError, match=r"provided by <seed>, Boiler"):
        resolve_all(
            [_producer("Boiler"), _consumer("Controller")],
            seed=SizingContext(heating_load_in_watt=10_000.0, maximal_thermal_power_in_watt=8_000.0),
        )


@pytest.mark.base
def test_a_seeded_fact_binds_as_the_seed_provider():
    """A fact only the seed carries binds to ``<seed>`` and is recorded under that mode."""
    engine = SizingFactEngine(seed=SizingContext(heating_load_in_watt=10_000.0))
    engine.resolve_all([_producer("Boiler")])
    entry = engine.report.lookups[0]
    assert entry.source == "<seed>"
    assert entry.mode == LookupMode.SEED


@pytest.mark.base
def test_an_unprovided_fact_is_rejected_before_any_computation():
    """Validation names consumer and fact when nobody in the set could provide it."""
    with pytest.raises(ConfigSizingError, match="'maximal_thermal_power_in_watt' needed by 'Controller'"):
        resolve_all([_consumer("Controller")])


# ------------------------------------------- T-3: null providers and order independence


@pytest.mark.base
def test_a_null_valued_provider_still_counts_for_the_ambiguity_rule():
    """A provider whose feature is off still forces the consumer to say which it means.

    Failure mode caught: providership being decided from computed values instead of
    declarations — flipping a feature flag on one component would then silently re-bind a
    different component's size, which is exactly the surprise the binding rule forbids.
    """
    with pytest.raises(ConfigSizingError, match=r"provided by Boiler, HeatPump"):
        resolve_all(
            [
                _producer("Boiler"),
                _NullProducerConfig(component_id=ComponentID(name="HeatPump")),
                _consumer("DhwController"),
            ],
            seed=SizingContext(heating_load_in_watt=10_000.0),
        )


@pytest.mark.base
def test_binding_to_the_null_provider_names_it_in_the_error():
    """Reading a fact whose bound provider computed ``None`` fails, attributed to that provider."""
    with pytest.raises(ConfigSizingError, match="provided as null by 'HeatPump'"):
        resolve_all(
            [
                _producer("Boiler"),
                _NullProducerConfig(component_id=ComponentID(name="HeatPump")),
                _consumer("DhwController"),
            ],
            seed=SizingContext(heating_load_in_watt=10_000.0),
            sources={"DhwController": {"maximal_thermal_power_in_watt": "HeatPump.maximal_thermal_power_in_watt"}},
        )


@pytest.mark.base
def test_a_null_fact_resolves_an_optional_field_to_nothing():
    """A fact only optional fields read is answered by ``None``, not refused.

    The fuel meter beside a district heating connection is the real case: the connection
    burns nothing in the house, so it contributes no heating value and no density, and both
    of the meter's fields are declared ``optional=True``. Before F-12 the setup had to assign
    the two ``None``s before resolving, which left them out of the sizing and put two
    ``null`` lines into the twin.
    """
    resolved = resolve_all(
        [
            _NullProducerConfig(component_id=ComponentID(name="HeatPump")),
            _OptionalConsumerConfig(component_id=ComponentID(name="Meter")),
        ],
    )

    meter = next(config for config in resolved if config.component_id.name == "Meter")
    assert meter.band_in_watt is None
    # The audit still names the law that answered, so an empty field is explained rather
    # than merely empty.
    entry = next(entry for entry in meter.sizing_record if entry.field == "band_in_watt")
    assert entry.law == "0.5 * Size.MAXIMAL_THERMAL_POWER_IN_WATT"
    assert entry.value is None
    assert entry.inputs == (("HeatPump.maximal_thermal_power_in_watt", None),)


@pytest.mark.base
def test_a_null_fact_is_still_refused_where_a_required_field_reads_it():
    """One optional reader does not make a fact nullable for the field beside it.

    Failure mode caught: a config with an optional and a required field over the same fact
    resolving the required one from nothing, which is the invention of a number the null
    rule exists to prevent.
    """
    with pytest.raises(ConfigSizingError, match="provided as null by 'HeatPump'"):
        resolve_all(
            [
                _NullProducerConfig(component_id=ComponentID(name="HeatPump")),
                _MixedConsumerConfig(component_id=ComponentID(name="Meter")),
            ],
        )


@pytest.mark.base
def test_only_the_reader_of_the_contested_fact_needs_a_mapping_and_order_never_matters():
    """The unambiguous consumer stays declaration-free, and 20 shuffles give one result.

    Failure mode caught: providership or resolution outcome depending on the order the
    configs happen to be listed in — a scenario that resolves in one setup and fails, or
    resolves differently, in another that lists the same components differently.
    """
    sources = {"DhwController": {"maximal_thermal_power_in_watt": "Boiler.maximal_thermal_power_in_watt"}}
    shuffler = random.Random(20250825)
    outcomes = set()
    for _ in range(20):
        configs = [
            _producer("Boiler"),
            _NullProducerConfig(component_id=ComponentID(name="HeatPump")),
            _consumer("DhwController"),
            _FlowProducerConfig(component_id=ComponentID(name="HdsController")),
            _FlowConsumerConfig(component_id=ComponentID(name="Hds")),
        ]
        shuffler.shuffle(configs)
        resolved = {config.component_id.name: config for config in resolve_all(
            configs, seed=SizingContext(heating_load_in_watt=10_000.0), sources=sources)}
        outcomes.add((resolved["DhwController"].band_in_watt, resolved["Hds"].flow_in_kg_per_second))
    assert outcomes == {(5_000.0, 0.27)}


# ------------------------------------------------------ T-4: the mapping never computes


@pytest.mark.base
@pytest.mark.parametrize(
    "bad_value",
    [4200.0, "sum(a,b)", ["Boiler.maximal_thermal_power_in_watt"], "Boiler.some_other_fact"],
)
def test_a_sources_value_that_is_not_a_qualified_reference_is_rejected(bad_value):
    """Numbers, expressions, lists for a scalar read and wrong-fact references all fail.

    Failure mode caught: the mapping growing into a place where values are computed or
    overridden — it may only redirect an input, so anything that is not a
    ``"<name>.<fact>"`` reference must be refused at the API boundary rather than
    silently accepted and then mis-used.
    """
    with pytest.raises(ConfigSizingError, match=r"expected (one|a list of) reference\(s\)"):
        resolve_all(
            [_producer("Boiler"), _consumer("Controller")],
            seed=SizingContext(heating_load_in_watt=10_000.0),
            sources={"Controller": {"maximal_thermal_power_in_watt": bad_value}},
        )


# ------------------------------------------------------------ T-5: depth and cycles


@dataclass_json
@dataclass
class _WeatherLikeConfig(ConfigBase):
    """Root of the depth-four fixture chain: contributes a fact it needs nothing for."""

    component_id: ComponentID

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._WeatherLikeConfig"


_WeatherLikeConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("heating_reference_temperature_in_celsius",),
        compute=lambda config, ctx: {"heating_reference_temperature_in_celsius": -7.0},
    ),
)


@dataclass_json
@dataclass
class _BuildingLikeConfig(ConfigBase):
    """Second link of the depth-four chain: sizes from the weather, contributes a load."""

    component_id: ComponentID
    load_in_watt: Sizable[float] = sized_field(
        rule=-1_000.0 * Size.HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS
    )

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._BuildingLikeConfig"


_BuildingLikeConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("heating_load_in_watt",),
        compute=lambda config, ctx: {"heating_load_in_watt": config.load_in_watt},
    ),
)


@pytest.mark.base
def test_a_four_deep_chain_resolves_in_the_order_the_dependencies_demand():
    """Weather → building → generator → controller resolves from a shuffled input list.

    Failure mode caught: the fixed point terminating before a late link is reachable, so
    a deep but perfectly acyclic scenario would report a deadlock instead of resolving.
    """
    configs = [
        _consumer("Controller"),
        _producer("Generator"),
        _BuildingLikeConfig(component_id=ComponentID(name="Building")),
        _WeatherLikeConfig(component_id=ComponentID(name="Weather")),
    ]
    engine = SizingFactEngine()
    resolved = engine.resolve_all(configs)
    assert resolved[2].load_in_watt == 7_000.0
    assert resolved[1].power_in_watt == 7_000.0
    assert resolved[0].band_in_watt == 3_500.0
    assert engine.resolution_order == ["Weather", "Building", "Generator", "Controller"]


@dataclass_json
@dataclass
class _CycleAConfig(ConfigBase):
    """One half of a two-node cycle: needs the power fact, contributes the load fact."""

    component_id: ComponentID
    value_in_watt: Sizable[float] = sized_field(rule=1.0 * Size.MAXIMAL_THERMAL_POWER_IN_WATT)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._CycleAConfig"


_CycleAConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("heating_load_in_watt",),
        compute=lambda config, ctx: {"heating_load_in_watt": config.value_in_watt},
    ),
)


@pytest.mark.base
def test_a_two_node_cycle_is_diagnosed_naming_both_members_and_the_history():
    """Two configs waiting on each other's fact report who waits for what, plus the history.

    Failure mode caught: a bare "no progress" error in a scenario with dozens of configs,
    which says nothing about which pair actually closed the loop.
    """
    with pytest.raises(ConfigSizingError) as raised:
        resolve_all([
            _CycleAConfig(component_id=ComponentID(name="Alpha")),
            _producer("Beta"),
        ])
    message = str(raised.value)
    assert "'Alpha' waits for ['maximal_thermal_power_in_watt']" in message
    assert "'Beta' waits for ['heating_load_in_watt']" in message
    assert "Resolution history up to the deadlock" in message


# ------------------------------------------------------- T-6: Many with its one aggregation, Sum


@dataclass_json
@dataclass
class _SummingConfig(ConfigBase):
    """Fixture whose law sums every provider of one fact its sources list names."""

    component_id: ComponentID
    total_in_watt: Sizable[float] = sized_field(rule=Sum(Many(Size.MAXIMAL_THERMAL_POWER_IN_WATT)))

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._SummingConfig"


@dataclass_json
@dataclass
class _FixedProducerConfig(ConfigBase):
    """A fixture producer contributing a fixed, configurable power."""

    component_id: ComponentID
    power_in_watt: float = 0.0

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._FixedProducerConfig"


_FixedProducerConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("maximal_thermal_power_in_watt",),
        compute=lambda config, ctx: {"maximal_thermal_power_in_watt": config.power_in_watt},
    ),
)


def _fixed(name: str, power_in_watt: float) -> _FixedProducerConfig:
    """A fixed producer of the given power."""
    return _FixedProducerConfig(component_id=ComponentID(name=name), power_in_watt=power_in_watt)


def _summing(*providers: str) -> SizingFactEngine:
    """An engine whose summing consumer 'Aggregator' reads the given providers, in that order."""
    return SizingFactEngine(sources={"Aggregator": {
        "maximal_thermal_power_in_watt": [f"{name}.maximal_thermal_power_in_watt" for name in providers]}})


@pytest.mark.base
def test_sum_adds_the_listed_providers_and_the_record_names_each_of_them():
    """``Sum(Many(...))`` reads every listed provider, in the written order, and records each.

    Failure mode caught: a sum that drops or duplicates a provider, or a record that names the
    list as one source -- the battery's capacity would then not be traceable to its arrays.
    """
    engine = _summing("East", "West")
    resolved = engine.resolve_all(
        [_fixed("East", 3000.0), _fixed("West", 2000.0), _SummingConfig(component_id=ComponentID(name="Aggregator"))]
    )

    assert resolved[2].total_in_watt == 5000.0
    assert resolved[2].sizing_record[0].law == "Sum(Many(Size.MAXIMAL_THERMAL_POWER_IN_WATT))"
    assert resolved[2].sizing_record[0].inputs == (
        ("East.maximal_thermal_power_in_watt", 3000.0),
        ("West.maximal_thermal_power_in_watt", 2000.0),
    )
    many = [
        (entry.source, entry.value, entry.many) for entry in engine.report.lookups if entry.consumer == "Aggregator"
    ]
    assert many == [("East", 3000.0, True), ("West", 2000.0, True)]
    assert engine.report.unconsumed == []
    assert engine.report.to_dict()["lookups"][-1]["many"] is True


@pytest.mark.base
def test_the_order_of_the_list_changes_the_record_but_never_the_sum():
    """A shuffled list reorders the providers in the record; the sum is bit-identical.

    Failure mode caught: a float sum depending on the order the arrays are listed in, which
    would make two files describing the same house size the battery differently.
    """
    powers = {"A": 0.1, "B": 0.2, "C": 0.3, "D": 1e16, "E": -1e16}
    names = list(powers)
    results = set()
    generator = random.Random(4)
    for _ in range(6):
        generator.shuffle(names)
        engine = _summing(*names)
        resolved = engine.resolve_all(
            [_fixed(name, power) for name, power in powers.items()]
            + [_SummingConfig(component_id=ComponentID(name="Aggregator"))]
        )
        results.add(resolved[-1].total_in_watt)
        assert [entry.source for entry in engine.report.lookups if entry.consumer == "Aggregator"] == names
    assert len(results) == 1


@pytest.mark.base
def test_the_sum_of_one_provider_is_the_providers_value_unchanged():
    """One provider: the sum is that provider's value itself, so a one-array record cannot move."""
    resolved = resolve_all([_fixed("Only", 22272.28), _SummingConfig(component_id=ComponentID(name="Aggregator"))])
    assert resolved[1].total_in_watt == 22272.28
    assert resolved[1].sizing_record[0].inputs == (("Only.maximal_thermal_power_in_watt", 22272.28),)


@pytest.mark.base
def test_a_many_read_without_a_line_binds_every_provider_in_the_order_given():
    """With two providers and no list, a sum reads both, in the order the configs are given.

    Failure mode caught: a many read refusing to bind (or binding one provider) where every provider
    is meant, or binding them in a sorted order the file does not state.
    """
    engine = SizingFactEngine()
    resolved = engine.resolve_all(
        [_fixed("West", 2.0), _fixed("East", 1.0), _SummingConfig(component_id=ComponentID(name="Aggregator"))]
    )
    assert resolved[2].total_in_watt == 3.0
    assert [entry.source for entry in engine.report.lookups if entry.consumer == "Aggregator"] == ["West", "East"]


@pytest.mark.base
def test_one_config_reading_a_fact_once_and_many_fold_is_refused():
    """Two fields of one config, one reading the fact from one provider and one from all: refused."""

    @dataclass_json
    @dataclass
    class _MixedConfig(ConfigBase):
        """Fixture reading one fact both ways."""

        component_id: ComponentID
        total_in_watt: Sizable[float] = sized_field(rule=Sum(Many(Size.MAXIMAL_THERMAL_POWER_IN_WATT)))
        one_in_watt: Sizable[float] = sized_field(rule=Size.MAXIMAL_THERMAL_POWER_IN_WATT)

        @classmethod
        def get_main_classname(cls) -> str:
            """Returns a dummy classname, as the ConfigBase contract requires."""
            return "tests.test_sizing_engine._MixedConfig"

    with pytest.raises(ConfigSizingError, match="is read many-fold by 'Mixed' and also once"):
        resolve_all([_fixed("Only", 1.0), _MixedConfig(component_id=ComponentID(name="Mixed"))])


@pytest.mark.base
def test_an_empty_or_repeating_many_list_is_refused():
    """A list naming nobody would sum to zero, one naming a provider twice would count it twice."""
    with pytest.raises(ConfigSizingError, match="its providers are none"):
        _summing().resolve_all([_fixed("Only", 1.0), _SummingConfig(component_id=ComponentID(name="Aggregator"))])
    with pytest.raises(ConfigSizingError, match="list Only twice"):
        _summing("Only", "Only").resolve_all(
            [_fixed("Only", 1.0), _SummingConfig(component_id=ComponentID(name="Aggregator"))]
        )


@pytest.mark.base
def test_a_scalar_reference_for_a_many_read_and_a_list_for_a_scalar_read_are_refused():
    """The shape of a sources line must match the cardinality of the law reading it."""
    reference = "Only.maximal_thermal_power_in_watt"
    summing = SizingFactEngine(sources={"Aggregator": {"maximal_thermal_power_in_watt": reference}})
    with pytest.raises(ConfigSizingError, match="expected a list of reference"):
        summing.resolve_all([_fixed("Only", 1.0), _SummingConfig(component_id=ComponentID(name="Aggregator"))])
    scalar = SizingFactEngine(sources={"battery": {"maximal_thermal_power_in_watt": [reference]}})
    with pytest.raises(ConfigSizingError, match="expected one reference"):
        scalar.resolve_all([_fixed("Only", 1.0), _consumer("battery")])


@pytest.mark.base
def test_a_null_provider_of_a_many_read_is_refused():
    """A switched-off provider in the list is a refusal, not a zero term of the sum."""
    with pytest.raises(ConfigSizingError, match="provided as null by 'Off'"):
        _summing("On", "Off").resolve_all([
            _fixed("On", 1.0),
            _NullProducerConfig(component_id=ComponentID(name="Off")),
            _SummingConfig(component_id=ComponentID(name="Aggregator")),
        ])


@dataclass_json
@dataclass
class _OptionalSummingConfig(ConfigBase):
    """Fixture whose one sized field sums every provider and may legitimately hold nothing."""

    component_id: ComponentID
    total_in_watt: Sizable[Optional[float]] = sized_field(
        rule=Sum(Many(Size.MAXIMAL_THERMAL_POWER_IN_WATT)), optional=True
    )

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing_engine._OptionalSummingConfig"


@pytest.mark.base
def test_a_null_provider_of_a_many_read_only_optional_fields_read_resolves_them_to_nothing():
    """A many read honours nullable as a scalar read does: the optional sum is ``None``, the record names each.

    Failure mode caught: the same switched-off provider answering an optional scalar field with
    ``None`` but refusing an optional sum.
    """
    resolved = _summing("On", "Off").resolve_all([
        _fixed("On", 1.0),
        _NullProducerConfig(component_id=ComponentID(name="Off")),
        _OptionalSummingConfig(component_id=ComponentID(name="Aggregator")),
    ])
    assert resolved[2].total_in_watt is None
    assert resolved[2].sizing_record[0].inputs == (
        ("On.maximal_thermal_power_in_watt", None),
        ("Off.maximal_thermal_power_in_watt", None),
    )


@pytest.mark.base
def test_a_law_reading_one_provider_over_a_many_read_is_refused_by_name():
    """Catches a scalar law over a many-bound context silently computing on the tuple (a doubled tuple for ``* 2``)."""
    with pytest.raises(ConfigSizingError) as raised:
        (Size.PV_PEAK_POWER_IN_WATT * 2).evaluate(SizingContext(pv_peak_power_in_watt=(3000.0, 2000.0)))
    message = str(raised.value)
    for name in ("'pv_peak_power_in_watt' is read from one provider", "(3000.0, 2000.0)", "Sum(Many(...))"):
        assert name in message, f"{name!r} is not in: {message}"


@pytest.mark.base
def test_a_many_read_whose_providers_and_values_differ_in_length_is_refused():
    """Catches the audit dropping a provider silently when the providers outnumber the values (zip truncation)."""
    config = _SummingConfig(component_id=ComponentID(name="Aggregator"))
    with pytest.raises(ConfigSizingError) as raised:
        resolve_config(
            config,
            SizingContext(maximal_thermal_power_in_watt=(3000.0, 2000.0)),
            {"maximal_thermal_power_in_watt": ("East", "West", "North")},
        )
    message = str(raised.value)
    for name in ("East, West, North", "(3000.0, 2000.0)", "one value per provider"):
        assert name in message, f"{name!r} is not in: {message}"


@pytest.mark.base
def test_a_many_read_must_be_aggregated_by_sum_and_only_sum():
    """``Many`` alone, ``Many`` under another operator and many-reading functions fail on import."""
    with pytest.raises(SizingError, match=r"without an aggregation; write Sum"):
        sized_field(rule=Many(Size.MAXIMAL_THERMAL_POWER_IN_WATT))
    with pytest.raises(SizingError, match=r"without an aggregation"):
        sized_field(rule=(Many(Size.MAXIMAL_THERMAL_POWER_IN_WATT) * 2.0).rounded(1))
    with pytest.raises(SizingError, match=r"Sum\(\) aggregates a many read"):
        Sum(Size.MAXIMAL_THERMAL_POWER_IN_WATT)
    with pytest.raises(SizingError, match=r"Many\(\) wraps one fact term"):
        Many(Size.MAXIMAL_THERMAL_POWER_IN_WATT * 2.0)
    with pytest.raises(SizingError, match=r"Many\(\) wraps one fact term"):
        Many(Many(Size.MAXIMAL_THERMAL_POWER_IN_WATT))
    with pytest.raises(SizingError, match="aggregated by an expression law"):
        law(lambda ctx: 0.0, reads=(Many(Size.MAXIMAL_THERMAL_POWER_IN_WATT),))


@pytest.mark.base
def test_sum_against_a_hand_built_context_with_one_value_is_refused():
    """``.resolve(ctx)`` with a scalar for a many read fails naming the engine's list binding."""
    with pytest.raises(ConfigSizingError, match="binds a many read to the list of its providers"):
        _SummingConfig(component_id=ComponentID(name="Aggregator")).resolve(
            SizingContext(maximal_thermal_power_in_watt=5.0)
        )


@pytest.mark.base
def test_a_law_reading_one_and_many_of_the_same_fact_is_rejected_at_declaration():
    """Declaring a fact at both cardinalities in one law is contradictory and fails on import."""
    with pytest.raises(SizingError, match="both as one provider and as many"):
        law(
            lambda ctx: 0.0,
            reads=(Size.MAXIMAL_THERMAL_POWER_IN_WATT, Many(Size.MAXIMAL_THERMAL_POWER_IN_WATT)),
        )


# --------------------------------------------------------------- T-7: provenance


@pytest.mark.base
def test_the_sizing_record_names_the_provider_each_fact_came_from():
    """Every recorded input is qualified with the instance that provided it.

    Failure mode caught: a record that says a value came from
    ``maximal_thermal_power_in_watt`` in a scenario with two providers of that fact —
    the number would be unverifiable after the run, which is the whole point of the record.
    """
    resolved = resolve_all(
        [_producer("pv_east"), _producer("pv_south"), _consumer("battery")],
        seed=SizingContext(heating_load_in_watt=10_000.0),
        sources={"battery": {"maximal_thermal_power_in_watt": "pv_south.maximal_thermal_power_in_watt"}},
    )
    entry = resolved[2].sizing_record[0]
    assert entry.field == "band_in_watt"
    assert entry.inputs == (("pv_south.maximal_thermal_power_in_watt", 10_000.0),)
    producer_entry = resolved[0].sizing_record[0]
    assert producer_entry.inputs == (("<seed>.heating_load_in_watt", 10_000.0),)


@pytest.mark.base
def test_a_sibling_read_is_recorded_as_a_self_input():
    """A law reading its own config's field records it as ``self.<field>`` with its value."""
    from hisim.components.generic_boiler import GenericBoilerConfig

    pellet = GenericBoilerConfig.preset_pellets("ConventionalPelletBoiler")
    pellet.maximal_thermal_power_in_watt = 12_000.0
    resolved = pellet.resolve(SizingContext())
    entry = {item.field: item for item in resolved.sizing_record}["minimal_thermal_power_in_watt"]
    assert entry.inputs == (("self.maximal_thermal_power_in_watt", 12_000.0),)


# ------------------------------------------------- T-14: sibling reads and ordering


@pytest.mark.base
def test_a_pinned_sibling_is_what_the_dependent_field_sizes_from():
    """Pinning the boiler's maximum to 12000 makes the pellet minimum exactly a twelfth of it.

    Failure mode caught: the dependent field re-evaluating the sibling's *law* instead of
    reading its final value — the resolved config would then carry a minimum computed
    from a maximum it does not actually have, silently and only when the author pins one
    of the two.
    """
    from hisim.components.generic_boiler import GenericBoilerConfig

    pellet = GenericBoilerConfig.preset_pellets("ConventionalPelletBoiler")
    pellet.maximal_thermal_power_in_watt = 12_000.0
    resolved = pellet.resolve(SizingContext())
    assert resolved.minimal_thermal_power_in_watt == 1_000.0
    assert resolved.maximal_thermal_power_in_watt == 12_000.0


@pytest.mark.base
def test_a_sized_sibling_is_read_at_its_computed_value():
    """With both fields sized, the dependent one still reads the sibling's computed result."""
    from hisim.components.generic_boiler import GenericBoilerConfig

    resolved = GenericBoilerConfig.preset_pellets("ConventionalPelletBoiler").resolve(
        SizingContext(heating_load_in_watt=8_000.0, number_of_apartments=1)
    )
    expected_max = max(8_000.0, 2_500.0) * 1.1
    assert resolved.maximal_thermal_power_in_watt == expected_max
    assert resolved.minimal_thermal_power_in_watt == expected_max * (1 / 12)


@pytest.mark.base
def test_a_law_reads_a_plain_sibling_field_at_its_overridden_value():
    """A sized field reading an ordinary field of the same config honours an override.

    Failure mode caught: the class law assuming the plain field's default while the author
    overrode it — the config would then be sized for a share of the potential nobody asked
    for, with nothing in the result pointing at the discrepancy.
    """

    @dataclass_json
    @dataclass
    class _ShareConfig(ConfigBase):
        """Fixture sizing a power from a plain share field of the same config."""

        component_id: ComponentID
        share_of_maximum_potential: float = 1.0
        power_in_watt: Sizable[float] = sized_field(
            rule=law(
                lambda ctx, own: ctx.heating_load_in_watt * own.value_of("share_of_maximum_potential"),
                reads=(Size.HEATING_LOAD_IN_WATT,),
                fields=("share_of_maximum_potential",),
            )
        )

        @classmethod
        def get_main_classname(cls) -> str:
            """Returns a dummy classname, as the ConfigBase contract requires."""
            return "tests.test_sizing_engine._ShareConfig"

    resolved = _ShareConfig(
        component_id=ComponentID(name="Pv"), share_of_maximum_potential=0.5
    ).resolve(SizingContext(heating_load_in_watt=10_000.0))
    assert resolved.power_in_watt == 5_000.0
    assert resolved.sizing_record[0].inputs == (
        ("heating_load_in_watt", 10_000.0), ("self.share_of_maximum_potential", 0.5)
    )


@pytest.mark.base
def test_two_sized_fields_reading_each_other_are_rejected_naming_both():
    """A cycle of sibling reads inside one config is a hard error naming the two fields.

    Failure mode caught: an intra-config cycle surfacing as a recursion error or as a
    field silently resolving against an unresolved sentinel, instead of an error the
    author can act on.
    """

    @dataclass_json
    @dataclass
    class _SelfCycleConfig(ConfigBase):
        """Fixture whose two sized fields each read the other."""

        component_id: ComponentID
        first_in_watt: Sizable[float] = sized_field(rule=Self("second_in_watt") * 2.0)
        second_in_watt: Sizable[float] = sized_field(rule=Self("first_in_watt") * 0.5)

        @classmethod
        def get_main_classname(cls) -> str:
            """Returns a dummy classname, as the ConfigBase contract requires."""
            return "tests.test_sizing_engine._SelfCycleConfig"

    with pytest.raises(ConfigSizingError, match="first_in_watt and second_in_watt read each other"):
        _SelfCycleConfig(component_id=ComponentID(name="Snake")).resolve(SizingContext())


@pytest.mark.base
def test_a_self_reference_to_a_field_the_class_does_not_have_is_rejected():
    """A typo in a ``Self`` field name fails with the known field names, not a silent None."""

    @dataclass_json
    @dataclass
    class _TypoConfig(ConfigBase):
        """Fixture whose sibling read names a field that does not exist."""

        component_id: ComponentID
        value_in_watt: Sizable[float] = sized_field(rule=Self("no_such_field") * 2.0)

        @classmethod
        def get_main_classname(cls) -> str:
            """Returns a dummy classname, as the ConfigBase contract requires."""
            return "tests.test_sizing_engine._TypoConfig"

    with pytest.raises(ConfigSizingError, match="reads the sibling field 'no_such_field'"):
        _TypoConfig(component_id=ComponentID(name="Typo")).resolve(SizingContext())


@pytest.mark.base
def test_the_result_does_not_depend_on_the_order_the_fields_are_declared_in():
    """The same two fields declared in either order resolve to the same two values.

    Failure mode caught: the resolver falling back to declaration order, which would make
    a purely cosmetic reordering of a config class change the numbers it produces.
    """

    @dataclass_json
    @dataclass
    class _MaxFirstConfig(ConfigBase):
        """Fixture declaring the sibling before the field that reads it."""

        component_id: ComponentID
        maximum_in_watt: Sizable[float] = sized_field(rule=1.0 * Size.HEATING_LOAD_IN_WATT)
        minimum_in_watt: Sizable[float] = sized_field(rule=Self("maximum_in_watt") * (1 / 12))

        @classmethod
        def get_main_classname(cls) -> str:
            """Returns a dummy classname, as the ConfigBase contract requires."""
            return "tests.test_sizing_engine._MaxFirstConfig"

    @dataclass_json
    @dataclass
    class _MinFirstConfig(ConfigBase):
        """Fixture declaring the reading field before the sibling it reads."""

        component_id: ComponentID
        minimum_in_watt: Sizable[float] = sized_field(rule=Self("maximum_in_watt") * (1 / 12))
        maximum_in_watt: Sizable[float] = sized_field(rule=1.0 * Size.HEATING_LOAD_IN_WATT)

        @classmethod
        def get_main_classname(cls) -> str:
            """Returns a dummy classname, as the ConfigBase contract requires."""
            return "tests.test_sizing_engine._MinFirstConfig"

    ctx = SizingContext(heating_load_in_watt=12_000.0)
    first = _MaxFirstConfig(component_id=ComponentID(name="A")).resolve(ctx)
    second = _MinFirstConfig(component_id=ComponentID(name="B")).resolve(ctx)
    assert (first.maximum_in_watt, first.minimum_in_watt) == (12_000.0, 1_000.0)
    assert (second.maximum_in_watt, second.minimum_in_watt) == (12_000.0, 1_000.0)


# ------------------------------------------------------- registration and reporting


@pytest.mark.base
def test_two_configs_with_one_instance_name_are_rejected_at_registration():
    """Two configs named alike could not be addressed or blamed separately."""
    with pytest.raises(SizingError, match="two configs named 'Twin'"):
        resolve_all([_producer("Twin"), _producer("Twin")])


@pytest.mark.base
def test_a_config_without_an_instance_name_is_rejected_at_registration():
    """A config the mapping cannot point at must not enter a resolution."""

    nameless = _producer("Nameless")
    nameless.component_id = None  # type: ignore[assignment]  # a hand-built or half-deserialized config
    with pytest.raises(SizingError, match="has no component_id.name"):
        resolve_all([nameless])


@pytest.mark.base
def test_a_contribution_must_name_only_registry_facts():
    """Declared fact names outside the SizingContext registry fail at declaration time."""
    with pytest.raises(SizingError, match="unknown fact"):
        FactContribution(facts=("no_such_fact",), compute=lambda config, ctx: {})


@pytest.mark.base
def test_the_report_groups_resolution_into_sweeps_with_waits():
    """The report shows per sweep what resolved and what was still waiting on which facts.

    Failure mode caught: a dependency-ordering regression (a config resolving one sweep
    earlier or later than intended) that changes nothing about the final values in the
    happy case but would surface as wrong values once laws read stale facts — without
    the sweep record such a regression is undetectable by value assertions alone.
    """
    engine = SizingFactEngine(seed=SizingContext(heating_load_in_watt=10_000.0))
    engine.resolve_all([_consumer("Controller"), _producer("Boiler")])
    first_sweep = engine.report.sweeps[0]
    assert "Boiler" in first_sweep.resolved
    assert dict(first_sweep.waiting)["Controller"] == ("maximal_thermal_power_in_watt",)
    assert any("Controller" in sweep.resolved for sweep in engine.report.sweeps[1:])


@pytest.mark.base
def test_the_report_lists_the_facts_nobody_read():
    """A contributed fact that no consumer bound to is recorded as unconsumed.

    Failure mode caught: a provider added to a scenario for nothing, or a consumer bound
    to a different provider than its author assumed — both leave a contributed fact
    unread, which is the one non-error condition worth surfacing after a run.
    """
    engine = SizingFactEngine(seed=SizingContext(heating_load_in_watt=10_000.0))
    engine.resolve_all([_producer("Boiler"), _FlowProducerConfig(component_id=ComponentID(name="Hds"))])
    assert ("Boiler", "maximal_thermal_power_in_watt") in engine.report.unconsumed
    assert ("Hds", "water_mass_flow_rate_in_kg_per_second") in engine.report.unconsumed
    assert ("<seed>", "heating_load_in_watt") not in engine.report.unconsumed


@pytest.mark.base
def test_an_unread_seed_is_listed_but_an_unread_run_year_is_not():
    """Catches the filter of the run's year hiding every unread seeded fact.

    The run seeds its year into every sizing, and only a contribution reads it, so it would always be listed and is
    left out; any other seeded fact nobody reads is still the caller's mistake and is listed.
    """
    engine = SizingFactEngine(seed=SizingContext(heating_load_in_watt=10_000.0, number_of_residents=4.0, simulation_year=2021))
    engine.resolve_all([_producer("Boiler")])
    assert ("<seed>", "number_of_residents") in engine.report.unconsumed
    assert ("<seed>", "heating_load_in_watt") not in engine.report.unconsumed
    assert ("<seed>", "simulation_year") not in engine.report.unconsumed


@pytest.mark.base
def test_a_contribution_that_raises_is_refused_naming_its_producer_and_facts():
    """Catches an exception of a contribution (a profile that cannot be loaded) escaping the sizing's failure channel.

    It becomes a ConfigSizingError naming the producer and the facts it was computing, chained to the original; a
    SizingError of the contribution's own passes unchanged.
    """
    with pytest.raises(ConfigSizingError) as refusal:
        SizingFactEngine().resolve_all([_FailingProducerConfig(component_id=ComponentID(name="Occupancy"))])
    message = str(refusal.value)
    assert message.startswith("the contribution of 'Occupancy' (_FailingProducerConfig) failed to compute minimal_thermal_power_in_watt")
    assert "RuntimeError: the profile source is unreachable" in message
    assert refusal.value.__cause__ is _FailingProducerConfig.ERROR

    own = SizingError("refused by the contribution itself")
    original, _FailingProducerConfig.ERROR = _FailingProducerConfig.ERROR, own
    try:
        with pytest.raises(SizingError) as passed:
            SizingFactEngine().resolve_all([_FailingProducerConfig(component_id=ComponentID(name="Occupancy"))])
    finally:
        _FailingProducerConfig.ERROR = original
    assert passed.value is own


@pytest.mark.base
def test_the_fields_reading_a_fact_are_the_auto_fields_whose_law_reads_it():
    """Catches the refusal of a fact only a run knows naming the wrong law, or a field that is stated, not sized."""
    # pylint: disable=protected-access
    engine = SizingFactEngine()
    nodes = engine.register([_producer("Boiler"), _consumer("Controller"), _consumer("Stated")])
    nodes[2].config = _ConsumerConfig(component_id=ComponentID(name="Stated"), band_in_watt=1.0)
    assert SizingFactEngine._fields_reading(nodes, {"maximal_thermal_power_in_watt"}) == ["Controller.band_in_watt"]
    assert SizingFactEngine._fields_reading(nodes, {"heating_load_in_watt", "maximal_thermal_power_in_watt"}) == [
        "Boiler.power_in_watt",
        "Controller.band_in_watt",
    ]
    assert not SizingFactEngine._fields_reading(nodes, {"simulation_year"})


@pytest.mark.base
def test_the_remedy_for_a_fact_only_a_run_knows_names_the_run_and_the_seed():
    """Catches a refusal of the run's year that offers only one of its two remedies, or that of a component fact."""
    # pylint: disable=protected-access
    nodes = SizingFactEngine().register([_producer("Boiler")])
    run_remedy = SizingFactEngine._remedy_for_unprovided(nodes[0], "simulation_year", nodes)
    assert "run the system with its simulation parameters" in run_remedy
    assert "seed SizingContext(simulation_year=...)" in run_remedy
    component_remedy = SizingFactEngine._remedy_for_unprovided(nodes[0], "heating_load_in_watt", nodes)
    assert component_remedy == "Add the contributing component or seed the fact via the SizingContext."


@pytest.mark.base
def test_the_report_serializes_to_plain_json():
    """The report's dict form is json-dumpable without custom encoders.

    Failure mode caught: the audit-artifact writer crashing at the end of an otherwise
    successful run because a report entry smuggled a non-serializable object (an enum
    member, a config instance) into the record.
    """
    engine = SizingFactEngine(seed=SizingContext(heating_load_in_watt=10_000.0))
    engine.resolve_all([_producer("Boiler"), _consumer("Controller")])
    dumped = json.dumps(engine.report.to_dict())
    assert "maximal_thermal_power_in_watt" in dumped
