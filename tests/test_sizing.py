"""Tests of the sizing machinery (``hisim/config/laws|context|sizing.py``, design B of the config-defaults spec).

Covers the pieces the spike introduces: the copy-stable AUTO sentinel and its wire codec,
expression and function laws, the resolve semantics (no-op vs. NothingToSizeError vs.
missing-fact errors), the per-preset law escape hatch, the sizing_record provenance, the
central ``Component.__init__`` check, and the single-registry invariant between the
``Size`` terms and the ``SizingContext`` fields. The preset machinery itself is covered
by ``tests/test_presets.py``.
"""

import copy
import dataclasses
import enum
import json
from dataclasses import dataclass
from typing import Any, Dict, Optional

import pytest
from dataclasses_json import dataclass_json

from hisim.config import (
    AUTO,
    Cardinality,
    ComponentID,
    ConfigBase,
    ConfigSizingError,
    Many,
    Min,
    NothingToSizeError,
    Self,
    Sizable,
    Size,
    SizingContext,
    SizingError,
    SizingLaw,
    SizingLawFormatter,
    Sum,
    law,
    require_positive_power_or_unsized,
    sized_field,
    sizing,
)
from hisim.loadtypes import HeatDistributionSystemType


@dataclass_json
@dataclass
class _SizableFixtureConfig(ConfigBase):
    """A minimal config with one expression-law field and one constant-law field.

    Deliberately tiny: the machinery under test is generic over dataclass fields, so two
    sizable fields plus one ordinary field exercise every code path without dragging any
    component physics into the test.
    """

    component_id: ComponentID
    plain_value: float = 1.0
    power_in_watt: Sizable[float] = sized_field(rule=1.1 * Size.HEATING_LOAD_IN_WATT)
    floor_value_in_watt: Sizable[float] = sized_field(rule=0.0)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing._SizableFixtureConfig"


@dataclass_json
@dataclass
class _StringSizedFixtureConfig(ConfigBase):
    """A config with one string-typed sizable field, for the wire-format tests.

    ``str`` is the one type whose constructor accepts the ``AUTO`` sentinel without an error
    (``str(AUTO)`` is the wire spelling), which is what made the decoder defect below silent.
    """

    component_id: ComponentID
    upstream_identity: Sizable[str] = sized_field(rule=Size.TECHNICAL_ROOM_LOCATION, value_type=str)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns the class name, as every config does."""
        return cls.__name__


@dataclass_json
@dataclass
class _UnsizableFixtureConfig(ConfigBase):
    """A config declaring no sizable field at all — the NothingToSizeError case."""

    component_id: ComponentID
    plain_value: float = 1.0

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_sizing._UnsizableFixtureConfig"


def _fixture_config() -> _SizableFixtureConfig:
    """Builds the sizable fixture with both sized fields at AUTO."""
    return _SizableFixtureConfig(component_id=ComponentID(name="Fixture"))


@pytest.mark.base
def test_auto_is_a_copy_stable_singleton():
    """'is AUTO' must survive deepcopy, copy and dataclasses.replace."""
    assert copy.deepcopy(AUTO) is AUTO
    assert copy.copy(AUTO) is AUTO
    config = _fixture_config()
    replaced = dataclasses.replace(config, plain_value=2.0)
    assert replaced.power_in_watt is AUTO
    assert copy.deepcopy(config).power_in_watt is AUTO


@pytest.mark.base
def test_expression_laws_read_like_the_formula_and_name_their_facts():
    """Expression trees evaluate, describe themselves, and know the facts they read."""
    ctx = SizingContext(heating_load_in_watt=10_000.0)
    rule = (1.1 * Size.HEATING_LOAD_IN_WATT).at_least(5_000).rounded(1)
    assert rule.evaluate(ctx) == 11_000.0
    assert rule.facts_read() == (("heating_load_in_watt", Cardinality.ONE),)
    assert "Size.HEATING_LOAD_IN_WATT" in rule.describe()
    clamped = (0.1 * Size.HEATING_LOAD_IN_WATT).at_least(5_000)
    assert clamped.evaluate(ctx) == 5_000


@pytest.mark.base
def test_a_suffix_brackets_the_product_it_is_appended_to():
    """A rounded or clamped product renders bracketed, so the suffix cannot read as the term's.

    The rendering is not decoration: a ``ConfigSizingError`` quotes ``describe()``, so a
    failing field would otherwise name a law that differs from the one that ran. Pinned on
    the battery's own two laws, the first compound laws under a rounding in the repository.
    """
    assert (Size.PV_PEAK_POWER_IN_WATT * 0.5).rounded(2).describe() == (
        "(0.5 * Size.PV_PEAK_POWER_IN_WATT).rounded(2)"
    )
    assert (Size.PV_PEAK_POWER_IN_WATT * 1e-3).rounded(2).describe() == (
        "(0.001 * Size.PV_PEAK_POWER_IN_WATT).rounded(2)"
    )
    assert (1.1 * Size.HEATING_LOAD_IN_WATT).at_least(5_000).at_most(9_000).describe() == (
        "(1.1 * Size.HEATING_LOAD_IN_WATT).at_least(5000).at_most(9000)"
    )
    # A bare term takes no brackets, and neither does a suffixed one scaled afterwards:
    # the suffix already binds to the term alone.
    assert Size.HEATING_LOAD_IN_WATT.rounded(2).describe() == "Size.HEATING_LOAD_IN_WATT.rounded(2)"
    assert (Size.HEATING_LOAD_IN_WATT.rounded(2) * 1.1).describe() == (
        "1.1 * Size.HEATING_LOAD_IN_WATT.rounded(2)"
    )


@pytest.mark.base
def test_min_chooses_the_smaller_of_two_laws_and_rounds_to_a_step() -> None:
    """Catches a binary Min that reads only one operand or a step rounding that changes only the decimals."""
    ctx = SizingContext(heating_load_in_watt=10_000.0, pv_peak_power_in_watt=2_000.0)
    rule = Min(0.6 * Size.HEATING_LOAD_IN_WATT, 1.5 * Size.PV_PEAK_POWER_IN_WATT).rounded_to(0.5)
    assert rule.evaluate(ctx) == 3_000.0
    assert Min(Size.HEATING_LOAD_IN_WATT, Size.PV_PEAK_POWER_IN_WATT).evaluate(ctx) == 2_000.0
    assert rule.facts_read() == (("heating_load_in_watt", Cardinality.ONE), ("pv_peak_power_in_watt", Cardinality.ONE))
    assert Min(Size.HEATING_LOAD_IN_WATT, Size.PV_PEAK_POWER_IN_WATT).describe() == (
        "Min(Size.HEATING_LOAD_IN_WATT, Size.PV_PEAK_POWER_IN_WATT)"
    )
    assert (Min(Size.HEATING_LOAD_IN_WATT, Size.PV_PEAK_POWER_IN_WATT) * 2).describe().startswith("2 * Min(")
    assert (Size.HEATING_LOAD_IN_WATT * 0.00033).rounded_to(0.5).evaluate(ctx) == 3.5
    with pytest.raises(SizingError, match="positive step"):
        (Size.HEATING_LOAD_IN_WATT).rounded_to(0.0)


@pytest.mark.base
def test_resolve_computes_auto_fields_and_records_provenance():
    """AUTO fields resolve by their laws; the copy carries a per-field sizing record."""
    resolved = _fixture_config().resolve(SizingContext(heating_load_in_watt=10_000.0))
    assert resolved.power_in_watt == 11_000.0
    assert resolved.floor_value_in_watt == 0.0
    fields = {entry.field: entry for entry in resolved.sizing_record}
    assert fields["power_in_watt"].value == 11_000.0
    assert fields["power_in_watt"].facts_read == ("heating_load_in_watt",)
    # provenance is an attribute, not a field: serialization and equality ignore it
    assert "sizing_record" not in resolved.to_dict()
    assert resolved == dataclasses.replace(resolved)


@pytest.mark.base
def test_the_sizing_record_captures_the_law_input_values():
    """Each record entry keeps the (fact, value) pairs its law actually read.

    Failure mode caught: a mis-sized field that cannot be diagnosed from the record
    alone — knowing that the law read ``heating_load_in_watt`` is useless for checking
    the arithmetic unless the record also says what that fact's value *was* at
    resolution time (a later context would show different numbers).
    """
    resolved = _fixture_config().resolve(SizingContext(heating_load_in_watt=10_000.0))
    fields = {entry.field: entry for entry in resolved.sizing_record}
    assert fields["power_in_watt"].inputs == (("heating_load_in_watt", 10_000.0),)
    assert fields["floor_value_in_watt"].inputs == ()  # a constant law reads nothing


@pytest.mark.base
def test_resolve_is_an_idempotent_noop_on_a_concrete_config():
    """Sizable fields exist but none is AUTO: resolve returns an equal fresh copy."""
    concrete = _SizableFixtureConfig(
        component_id=ComponentID(name="Fixture"), power_in_watt=500.0, floor_value_in_watt=1.0
    )
    resolved = concrete.resolve(SizingContext(heating_load_in_watt=10_000.0))
    assert resolved == concrete and resolved is not concrete
    assert resolved.sizing_record == ()


@pytest.mark.base
def test_resolve_on_a_class_without_sizable_fields_is_an_error():
    """Sizing a component that can never use it is a setup bug and fails loudly."""
    config = _UnsizableFixtureConfig(component_id=ComponentID(name="Fixture"))
    with pytest.raises(NothingToSizeError, match="declares no sizable field"):
        config.resolve(SizingContext(heating_load_in_watt=10_000.0))


@pytest.mark.base
def test_a_missing_context_fact_errors_naming_field_and_fact():
    """Expression laws name the absent fact, and the field it was needed for."""
    with pytest.raises(ConfigSizingError, match="power_in_watt.*heating_load_in_watt"):
        _fixture_config().resolve(SizingContext())


@pytest.mark.base
def test_a_failing_function_law_errors_naming_the_field():
    """Function laws cannot name facts; their failure is wrapped per field."""

    @dataclass_json
    @dataclass
    class _FunctionLawConfig(ConfigBase):
        """Fixture with a function law that reads an absent optional fact."""

        component_id: ComponentID
        value_in_watt: Sizable[float] = sized_field(
            rule=lambda ctx: ctx.heating_load_in_watt * 2, reads=(Size.HEATING_LOAD_IN_WATT,)
        )

        @classmethod
        def get_main_classname(cls) -> str:
            """Returns a dummy classname, as the ConfigBase contract requires."""
            return "tests.test_sizing._FunctionLawConfig"

    with pytest.raises(ConfigSizingError, match="value_in_watt"):
        _FunctionLawConfig(component_id=ComponentID(name="F")).resolve(SizingContext())


@pytest.mark.base
def test_an_optional_field_resolves_to_nothing_when_its_fact_is_nothing():
    """A ``None`` fact answers an optional field and still refuses a required one.

    ``None`` on a fact means two different things depending on the field reading it: for a
    required field it is the absence of an answer, which the fact term refuses by name, and
    for an optional one it is the answer -- district heat has no heating value because it
    burns nothing. Before F-12 both raised, so a setup had to assign the ``None`` itself.
    """

    @dataclass_json
    @dataclass
    class _OptionalFieldConfig(ConfigBase):
        """Fixture reading one fact from an optional field and one from a required field."""

        component_id: ComponentID
        maybe_in_watt: Sizable[Optional[float]] = sized_field(
            rule=Size.HEATING_LOAD_IN_WATT, optional=True
        )
        always_in_watt: Sizable[float] = sized_field(rule=Size.MAXIMAL_THERMAL_POWER_IN_WATT)

        @classmethod
        def get_main_classname(cls) -> str:
            """Returns a dummy classname, as the ConfigBase contract requires."""
            return "tests.test_sizing._OptionalFieldConfig"

    resolved = _OptionalFieldConfig(component_id=ComponentID(name="M")).resolve(
        SizingContext(maximal_thermal_power_in_watt=5_000.0)
    )
    assert resolved.maybe_in_watt is None
    assert resolved.always_in_watt == 5_000.0
    entry = next(entry for entry in resolved.sizing_record if entry.field == "maybe_in_watt")
    assert entry.law == "Size.HEATING_LOAD_IN_WATT" and entry.value is None

    with pytest.raises(ConfigSizingError, match="always_in_watt.*maximal_thermal_power_in_watt"):
        _OptionalFieldConfig(component_id=ComponentID(name="M")).resolve(
            SizingContext(heating_load_in_watt=9_000.0)
        )


@pytest.mark.base
def test_a_preset_may_override_the_class_law_per_field():
    """A SizingLaw as field value resolves with that law instead of the declared one."""
    config = _fixture_config()
    config.floor_value_in_watt = 1 / 12 * law(lambda ctx: ctx.heating_load_in_watt, reads=(Size.HEATING_LOAD_IN_WATT,))
    resolved = config.resolve(SizingContext(heating_load_in_watt=12_000.0))
    assert resolved.floor_value_in_watt == 1_000.0


@pytest.mark.base
def test_a_sized_field_keeps_its_author_note():
    """An optional ``note=`` is stored on the field and readable without touching metadata.

    Failure mode caught: the provenance of a hard-coded constant (a standard, a
    datasheet) living only in a comment, so the audit trail can state the number but
    never where it came from.
    """

    @dataclass_json
    @dataclass
    class _NotedConfig(ConfigBase):
        """Fixture with one annotated and one unannotated sized field."""

        component_id: ComponentID
        volume_in_liter: Sizable[float] = sized_field(rule=50.0, note="VDI 4645 rule of thumb")
        power_in_watt: Sizable[float] = sized_field(rule=0.0)

        @classmethod
        def get_main_classname(cls) -> str:
            """Returns a dummy classname, as the ConfigBase contract requires."""
            return "tests.test_sizing._NotedConfig"

    assert sizing.field_notes(_NotedConfig) == {"volume_in_liter": "VDI 4645 rule of thumb"}


@pytest.mark.base
def test_auto_round_trips_through_the_wire_spelling():
    """to_dict writes "AUTO"; from_dict restores the sentinel; concrete values pass."""
    dumped = _fixture_config().to_dict()
    assert dumped["power_in_watt"] == "AUTO"
    json.dumps(dumped)  # json-serializable as-is
    restored = _SizableFixtureConfig.from_dict(dumped)
    assert restored.power_in_watt is AUTO
    concrete = _SizableFixtureConfig(component_id=ComponentID(name="F"), power_in_watt=750.0)
    assert _SizableFixtureConfig.from_dict(concrete.to_dict()).power_in_watt == 750.0


@pytest.mark.base
def test_a_sizable_list_of_records_round_trips_through_json():
    """Each record is written as a mapping and read back as a record; ``AUTO`` stays ``AUTO`` and the default is the empty list.

    Catches records that arrive as plain dictionaries, and a list shared between two configurations.
    """

    @dataclasses.dataclass
    class _Point:
        temperature_in_celsius: float
        power_in_watt: float

    @dataclass_json
    @dataclass
    class _PointsConfig(ConfigBase):
        """A config with one sizable list of records."""

        points: Any = sized_field(rule=law(lambda _ctx: [_Point(7.0, 1.0)], reads=()), value_type=_Point, default_factory=list)

        @classmethod
        def get_main_classname(cls) -> str:
            """Returns a dummy classname, as the ConfigBase contract requires."""
            return "tests.test_sizing._PointsConfig"

    identity = ComponentID(name="F")
    empty = _PointsConfig(identity)
    assert empty.points == [] and empty.points is not _PointsConfig(identity).points
    for points in ([], [_Point(7.0, 4000.0), _Point(35.0, 3500.0)], AUTO):
        config = _PointsConfig(identity, points=points)
        assert _PointsConfig.from_json(config.to_json()) == config
    assert _PointsConfig(identity, points=AUTO).resolve(SizingContext()).points == [_Point(7.0, 1.0)]

    # Custom from_dict and malformed wire records: field-labelled ValueError, never unlabelled TypeError.
    @dataclasses.dataclass
    class _ScaledPoint:
        value: float

        @classmethod
        def from_dict(cls, mapping: Dict[str, Any]) -> "_ScaledPoint":
            return cls(value=float(mapping["value"]) * 2.0)

    @dataclass_json
    @dataclass
    class _ScaledPointsConfig(ConfigBase):
        points: Any = sized_field(rule=law(lambda _ctx: [_ScaledPoint(1.0)], reads=()), value_type=_ScaledPoint, default_factory=list)

        @classmethod
        def get_main_classname(cls) -> str:
            return "tests.test_sizing._ScaledPointsConfig"

    assert _ScaledPointsConfig.from_dict({"component_id": {"name": "F"}, "points": [{"value": 3.0}]}).points == [_ScaledPoint(6.0)]
    for bad_record in ("not-a-mapping", {"temperature_in_celsius": 7.0}, {"temperature_in_celsius": 7.0, "power_in_watt": 1.0, "extra": 2.0}):
        with pytest.raises(ValueError, match=r"_PointsConfig\.points\[0\].*_Point"):
            _PointsConfig.from_dict({"component_id": {"name": "F"}, "points": [bad_record]})


@pytest.mark.base
def test_size_terms_and_sizing_context_fields_are_one_registry():
    """Every context fact has exactly one Size term and vice versa.

    Failure mode caught: someone adds a SizingContext field without its Size term (laws
    cannot read the new fact) or a Size term without its field (the term reads garbage) —
    the two vocabularies silently drifting apart.
    """
    term_names = {name for name in vars(Size) if name.isupper()}
    field_names = {field.name.upper() for field in dataclasses.fields(SizingContext)}
    assert term_names == field_names
    for field in dataclasses.fields(SizingContext):
        term = getattr(Size, field.name.upper())
        assert term.facts_read() == ((field.name, Cardinality.ONE),)


#: The facts R2.1 added to the vocabulary ahead of the batches that read them, and what each is
#: for. Listed here as literals because a fact name is wire format: a ``sizing_sources`` line in a
#: checked-in energy system spells it out, so a rename is a breaking change and has to fail here.
BATCH_ONE_FACTS: Dict[str, str] = {
    "roof_area_in_m2": "the building's roof, which sizes a PV array",
    "pv_peak_power_in_watt": "the array's peak power, which sizes a battery",
    "energy_carrier": "the fuel the heat generator burns",
    "heating_value_of_fuel_in_kwh_per_liter": "how much of that fuel a kilowatt hour is",
    "fuel_density_in_kg_per_m3": "how heavy a litre of it is",
}


@pytest.mark.base
def test_the_batch_one_facts_are_in_the_shared_vocabulary():
    """The six facts the first conversion batch reads are fields of the context and Size terms.

    Failure mode caught: a batch declaring a contribution for a fact that is not a
    ``SizingContext`` field — ``FactContribution`` refuses it, but only when that batch lands,
    which is exactly the shared-kernel change R2.1 exists to make before anything depends on it.
    """
    field_names = {field.name for field in dataclasses.fields(SizingContext)}
    assert set(BATCH_ONE_FACTS) <= field_names
    for fact in BATCH_ONE_FACTS:
        assert getattr(SizingContext(), fact) is None, "a fact is absent until somebody contributes it"
        assert getattr(Size, fact.upper()).facts_read() == ((fact, Cardinality.ONE),)


@pytest.mark.base
def test_building_sizing_context_snapshots_the_derived_building_facts():
    """BuildingConfig.sizing_context carries every fact the building contributes, and none that others do."""
    from hisim.components.building import BuildingConfig
    from hisim.loadtypes import InstallationLocation

    # The design temperature the lookup runs against is the weather's (D-21). There is no weather
    # here, so the test states it on the building; ``sizing_context`` snapshots the facts the
    # building itself derives and does not pass that one on.
    default_building = BuildingConfig.preset_german_single_family_home("Building")
    default_building.heating_reference_temperature_in_celsius = -7.0
    ctx = default_building.sizing_context()
    contributed = {fact for contribution in BuildingConfig.SIZING_CONTRIBUTIONS for fact in contribution.facts}
    assert {each.name for each in dataclasses.fields(ctx) if getattr(ctx, each.name) is not None} == contributed
    assert ctx.one("heating_load_in_watt") is not None and ctx.one("heating_load_in_watt") > 0
    assert ctx.heating_reference_temperature_in_celsius is None
    assert ctx.number_of_apartments == 1
    assert ctx.conditioned_floor_area_in_m2 == pytest.approx(121.2)
    assert ctx.one("roof_area_in_m2") > 0
    assert isinstance(ctx.technical_room_location, InstallationLocation)
    enriched = ctx.with_facts(water_mass_flow_rate_in_kg_per_second=0.27)
    assert enriched.water_mass_flow_rate_in_kg_per_second == 0.27
    assert ctx.water_mass_flow_rate_in_kg_per_second is None


@pytest.mark.base
def test_building_sizing_context_names_the_design_temperature_it_lacks():
    """Without a weather a preset's design temperature is AUTO, and the refusal has to say which field to state."""
    from hisim.components.building import BuildingConfig

    building_config = BuildingConfig.preset_german_single_family_home("Building")
    with pytest.raises(ConfigSizingError, match="heating_reference_temperature_in_celsius"):
        building_config.sizing_context()


@pytest.mark.base
def test_the_component_init_check_rejects_unresolved_configs():
    """A config still carrying AUTO must never reach a component, with a lawful error."""
    from hisim.components.generic_boiler import GenericBoiler, GenericBoilerConfig
    from hisim.simulationparameters import SimulationParameters

    parameters = SimulationParameters.one_day_only(2021, 3600)
    unresolved = GenericBoilerConfig.preset_condensing_gas("CondensingGasBoiler")
    with pytest.raises(ConfigSizingError, match=r"requires sizing in 2 field\(s\)"):
        GenericBoiler(config=unresolved, my_simulation_parameters=parameters)


@pytest.mark.base
def test_boiler_presets_reproduce_the_former_factory_values():
    """The pilot conversion is value-neutral: presets resolve to the old factory numbers."""
    from hisim.components.generic_boiler import GenericBoilerConfig

    ctx = SizingContext(heating_load_in_watt=8_000.0, number_of_apartments=1)
    expected_max = max(8_000.0, 2_500.0 * 1) * 1.1  # the old scale_thermal_power
    scaled = GenericBoilerConfig.preset_condensing_gas("CondensingGasBoiler").resolve(ctx)
    assert scaled.maximal_thermal_power_in_watt == expected_max
    assert scaled.minimal_thermal_power_in_watt == pytest.approx(0.2 * expected_max)
    pellet = GenericBoilerConfig.preset_pellets("ConventionalPelletBoiler").resolve(ctx)
    assert pellet.minimal_thermal_power_in_watt == 1 / 12 * expected_max
    nominal = GenericBoilerConfig.preset_condensing_gas_12kw("CondensingGasBoiler")
    assert nominal.maximal_thermal_power_in_watt == 12_000.0
    assert nominal.minimal_thermal_power_in_watt == 1_000.0
    assert not sizing.auto_fields(nominal)


@pytest.mark.base
def test_hds_preset_is_sizing_mandatory_and_enum_typed():
    """The heat distribution preset resolves its enum fact and rounds the mass flow."""
    from hisim.components.heat_distribution_system import HeatDistributionConfig

    ctx = SizingContext(
        water_mass_flow_rate_in_kg_per_second=0.2712,
        emitter_design_load_in_watt=7935.0,
        conditioned_floor_area_in_m2=121.2,
        heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
        emitter_design_supply_temperature_in_celsius=35.0,
        emitter_design_return_temperature_in_celsius=28.0,
        heat_distribution_cooling_enabled=False,
    )
    resolved = HeatDistributionConfig.preset_building_derived("HeatDistributionSystem").resolve(ctx)
    assert resolved.water_mass_flow_rate_in_kg_per_second == 0.27  # the old factory's round(.., 2)
    assert resolved.heating_system is HeatDistributionSystemType.FLOORHEATING
    # enum-typed sizable field round-trips as a member, thanks to value_type
    restored = HeatDistributionConfig.from_dict(resolved.to_dict())
    assert restored.heating_system is HeatDistributionSystemType.FLOORHEATING


@pytest.mark.base
def test_an_enum_typed_sizable_field_read_from_json_holds_the_member():
    """Catches the member name in a JSON configuration staying a string after decoding.

    HiSim's configuration enums derive from ``str``, so a decoder that left ``"FLOORHEATING"`` a
    string would pass every equality check; only the identity check below sees the difference,
    and identity is what a component comparing ``is HeatDistributionSystemType.FLOORHEATING``
    relies on.
    """
    from hisim.components.heat_distribution_system import HeatDistributionConfig

    wire = HeatDistributionConfig.preset_building_derived("HeatDistributionSystem").to_dict()
    wire["heating_system"] = "FLOORHEATING"

    decoded = HeatDistributionConfig.from_json(json.dumps(wire))

    assert decoded.heating_system is HeatDistributionSystemType.FLOORHEATING


@pytest.mark.base
def test_an_enum_typed_sizable_field_reads_the_member_name_where_name_and_value_differ():
    """Catches a decoder that coerces only by value, refusing the name every file writes.

    ``LoadTypes.GAS`` holds ``"Gas"``, while files write the member name ``GAS``; both spellings
    have to arrive at the one member.
    """
    from hisim import loadtypes as lt
    from hisim.components.gas_meter import GasMeterConfig

    wire = GasMeterConfig.preset_standard("GasMeter").to_dict()
    for written in ("GAS", "Gas"):
        wire["gas_loadtype"] = written
        assert GasMeterConfig.from_json(json.dumps(wire)).gas_loadtype is lt.LoadTypes.GAS


@pytest.mark.base
def test_an_unknown_member_name_on_a_sizable_enum_field_is_refused_naming_field_and_members():
    """Catches a misspelled member surfacing as a bare enum error that names neither field nor fix.

    The class's own ``from_dict`` is a path no energy-system codec wraps, so the decoder's message
    is the whole report: it has to say which field was wrong and which words it accepts.
    """
    from hisim.components.heat_distribution_system import HeatDistributionConfig

    wire = HeatDistributionConfig.preset_building_derived("HeatDistributionSystem").to_dict()
    wire["heating_system"] = "FLOOR"

    with pytest.raises(ValueError) as raised:
        HeatDistributionConfig.from_dict(wire)

    message = str(raised.value)
    assert "HeatDistributionConfig.heating_system" in message and "'FLOOR'" in message
    for allowed in (*HeatDistributionSystemType.__members__, str(AUTO)):
        assert allowed in message


@pytest.mark.base
def test_the_refusal_of_a_misspelled_member_lists_the_value_where_it_differs_from_the_name():
    """Catches a refusal that lists only member names while the decoder also accepts their values.

    ``LoadTypes.GAS`` holds ``"Gas"``, the word the class's own ``to_json`` writes; a refusal
    listing only ``GAS`` would not tell the author of such a file that ``Gas`` is accepted too.
    """
    from hisim.components.gas_meter import GasMeterConfig

    wire = GasMeterConfig.preset_standard("GasMeter").to_dict()
    wire["gas_loadtype"] = "Gaas"

    with pytest.raises(ValueError) as raised:
        GasMeterConfig.from_dict(wire)

    message = str(raised.value)
    assert "GasMeterConfig.gas_loadtype" in message
    assert "GAS ('Gas')" in message and "WOOD_CHIPS ('WoodChips')" in message


@pytest.mark.base
@pytest.mark.parametrize(
    "members",
    [{"UNKNOWN": "AUTO"}, {"AUTO": "automatic"}, {"FIRST": "SECOND", "SECOND": "second"}],
    ids=["value-is-AUTO", "name-is-AUTO", "value-is-another-name"],
)
def test_a_sizable_enum_whose_words_would_mean_two_things_is_refused(members):
    """Catches an enum whose member could not be read back as itself from its own wire form.

    The decoder reads ``AUTO`` as the sentinel before the enum, and member names before member
    values, so either collision would turn a written member into the sentinel or into another
    member without a word.
    """
    ambiguous = enum.Enum("Ambiguous", members)

    with pytest.raises(TypeError, match="Ambiguous"):
        sized_field(rule=0.0, value_type=ambiguous)


@pytest.mark.base
def test_auto_on_a_sizable_enum_field_still_decodes_to_the_sentinel():
    """Catches the name-based coercion swallowing ``AUTO``, written or left out.

    Turned into a member or into the string ``"AUTO"``, the field would count as set and the
    law that sizes it from the building would never run.
    """
    from hisim.components.heat_distribution_system import HeatDistributionConfig

    wire = HeatDistributionConfig.preset_building_derived("HeatDistributionSystem").to_dict()
    assert wire["heating_system"] == "AUTO"
    assert HeatDistributionConfig.from_json(json.dumps(wire)).heating_system is AUTO
    del wire["heating_system"]
    assert HeatDistributionConfig.from_dict(wire).heating_system is AUTO


@pytest.mark.base
def test_every_member_of_a_sizable_enum_field_survives_an_encode_decode_round_trip():
    """Catches a member that the class writes in a spelling its own decoder does not read back.

    ``to_json`` writes the member's value, a file writes its name; the decoder has to accept the
    first as surely as the second, for every member, or a configuration the class serialized
    itself could not be loaded again.
    """
    from hisim import loadtypes as lt
    from hisim.components.gas_meter import GasMeterConfig
    from hisim.components.heat_distribution_system import HeatDistributionConfig

    heat_distribution = HeatDistributionConfig.preset_building_derived("HeatDistributionSystem")
    for member in HeatDistributionSystemType:
        pinned = dataclasses.replace(heat_distribution, heating_system=member)
        assert HeatDistributionConfig.from_json(pinned.to_json()).heating_system is member
        # to_dict keeps the member object, which the decoder passes through untouched; the dict
        # read back from to_json carries the written word, which it has to coerce.
        assert HeatDistributionConfig.from_dict(json.loads(pinned.to_json())).heating_system is member
    gas_meter = GasMeterConfig.preset_standard("GasMeter")
    for carrier in lt.LoadTypes:
        pinned_meter = dataclasses.replace(gas_meter, gas_loadtype=carrier)
        assert GasMeterConfig.from_json(pinned_meter.to_json()).gas_loadtype is carrier


@pytest.mark.base
def test_ems_preset_has_nothing_to_size():
    """The EMS is the IGNORED case: resolve raises instead of silently no-opping."""
    from hisim.components.controller_l2_energy_management_system import EMSConfig

    config = EMSConfig.preset_optimize_own_consumption("L2EMSElectricityController")
    assert config.strategy == "optimize_own_consumption"
    with pytest.raises(NothingToSizeError):
        config.resolve(SizingContext(heating_load_in_watt=10_000.0))


@pytest.mark.base
def test_a_string_typed_sizable_field_left_out_of_a_dict_is_still_auto():
    """A sized field missing from a dict decodes to the ``AUTO`` sentinel, not to the string ``"AUTO"``.

    ``dataclasses_json`` runs the field decoder on a missing key's default too. The decoder used to
    coerce that default through ``value_type``; for ``str`` that produced the text ``"AUTO"``, which the
    engine then treated as a set value and never sized.
    """
    absent = _StringSizedFixtureConfig.from_dict({"component_id": {"name": "Fixture"}})
    spelled = _StringSizedFixtureConfig.from_dict({"component_id": {"name": "Fixture"}, "upstream_identity": "AUTO"})
    concrete = _StringSizedFixtureConfig.from_dict(
        {"component_id": {"name": "Fixture"}, "upstream_identity": "Aachen/DWD_TRY/aachen_center"}
    )

    assert absent.upstream_identity is AUTO
    assert spelled.upstream_identity is AUTO
    assert concrete.upstream_identity == "Aachen/DWD_TRY/aachen_center"
    assert sizing.auto_fields(absent) == ("upstream_identity",)


@pytest.mark.base
def test_sizing_law_formatter_renders_every_ast_node_without_leaking_tokens() -> None:
    """Every AST operator renders deterministically into clean developer English, and unknown nodes fail fast."""
    assert SizingLawFormatter.format(Size.HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS) == (
        "outside design temperature (°C)"
    )
    assert SizingLawFormatter.format(Self("maximal_thermal_power_in_watt")) == "maximal_thermal_power_in_watt"
    assert SizingLawFormatter.format(1.1 * Size.HEATING_LOAD_IN_WATT) == "1.1 * building heating load (W)"
    assert SizingLawFormatter.format(Size.NUMBER_OF_APARTMENTS.at_least(1) * 250.0) == (
        "250 * (number of apartments, at least 1)"
    )
    assert SizingLawFormatter.format(Self("set_thermal_output_power_in_watt").at_most(9000.0)) == (
        "set_thermal_output_power_in_watt, at most 9000"
    )
    assert SizingLawFormatter.format(Size.HEATING_LOAD_IN_WATT.at_least(1000.0).at_most(5000.0)) == (
        "building heating load (W), at least 1000, at most 5000"
    )
    assert SizingLawFormatter.format(Size.HEATING_LOAD_IN_WATT.rounded(1)) == (
        "building heating load (W), rounded to 1 decimal"
    )
    assert SizingLawFormatter.format(Size.WATER_MASS_FLOW_RATE_IN_KG_PER_SECOND.rounded(2)) == (
        "design water mass flow rate (kg/s), rounded to 2 decimals"
    )
    assert SizingLawFormatter.format(Sum(Many(Size.PV_PEAK_POWER_IN_WATT))) == (
        "sum of PV peak power (W) across providers"
    )
    battery_law = (
        Min(
            2.0 * (1 / 365 * Size.HOUSEHOLD_ELECTRICITY_CONSUMPTION_IN_KWH_PER_YEAR),
            1.5 * (0.001 * Sum(Many(Size.PV_PEAK_POWER_IN_WATT))),
        )
        .at_least(10.0)
        .rounded_to(0.5)
    )
    assert SizingLawFormatter.format(battery_law) == (
        "min(2 * (0.00273973 * annual household electricity consumption (kWh/yr)), "
        "1.5 * (0.001 * (sum of PV peak power (W) across providers))), at least 10, rounded to nearest 0.5"
    )
    assert SizingLawFormatter.format(law(0.0)) == "constant 0"
    assert SizingLawFormatter.format(law(HeatDistributionSystemType.FLOORHEATING)) == "constant FLOORHEATING"
    assert SizingLawFormatter.format(law(True)) == "constant True"
    assert SizingLawFormatter.format(law(None)) == "constant None"
    assert SizingLawFormatter.format(law("fixed")) == "constant 'fixed'"
    fn_law = law(
        lambda ctx: ctx.heating_load_in_watt,
        reads=(Size.HEATING_LOAD_IN_WATT,),
        description="copies the building heating load",
    )
    assert SizingLawFormatter.format(fn_law) == "copies the building heating load"

    class _UnknownLaw(SizingLaw):
        """Synthetic law subclass unknown to SizingLawFormatter."""

        def evaluate(self, ctx, own=None):
            return 0.0

        def describe(self) -> str:
            return "unknown"

    with pytest.raises(SizingError, match="_UnknownLaw"):
        SizingLawFormatter.format(_UnknownLaw())


@pytest.mark.base
@pytest.mark.parametrize(
    ("rule", "sentence"),
    [
        ((1.1 * Size.HEATING_LOAD_IN_WATT).at_least(5000.0), "(1.1 * building heating load (W)), at least 5000"),
        (1.1 * Size.HEATING_LOAD_IN_WATT.at_least(5000.0), "1.1 * (building heating load (W), at least 5000)"),
        ((2.0 * Size.HEATING_LOAD_IN_WATT).rounded(2), "(2 * building heating load (W)), rounded to 2 decimals"),
        (2.0 * Size.HEATING_LOAD_IN_WATT.rounded(2), "2 * (building heating load (W), rounded to 2 decimals)"),
        ((2.0 * Size.HEATING_LOAD_IN_WATT).rounded_to(0.5), "(2 * building heating load (W)), rounded to nearest 0.5"),
        (2.0 * Size.HEATING_LOAD_IN_WATT.rounded_to(0.5), "2 * (building heating load (W), rounded to nearest 0.5)"),
        (
            Min(Size.HEATING_LOAD_IN_WATT.at_least(5000.0), Size.MAXIMAL_THERMAL_POWER_IN_WATT),
            "min((building heating load (W), at least 5000), generator maximal thermal power (W))",
        ),
        (
            2.0 * law(lambda ctx: 1.0, reads=(), description="the load, times 1.1 for a boiler"),
            "2 * (the load, times 1.1 for a boiler)",
        ),
    ],
)
def test_the_sentence_brackets_what_a_factor_a_bound_or_a_rounding_applies_to(rule: SizingLaw, sentence: str) -> None:
    """Catches a sentence that reads as another formula: 1.1 * max(load, 5000) is not max(1.1 * load, 5000)."""
    assert SizingLawFormatter.format(rule) == sentence


@pytest.mark.base
def test_resolve_populates_readable_sentence_in_sizing_record() -> None:
    """``resolve`` stores the formatted sentence beside ``law`` in every ``SizingRecordEntry``."""
    resolved = _fixture_config().resolve(SizingContext(heating_load_in_watt=10_000.0))
    entries = {entry.field: entry for entry in resolved.sizing_record}
    assert entries["power_in_watt"].law == "1.1 * Size.HEATING_LOAD_IN_WATT"
    assert entries["power_in_watt"].sentence == "1.1 * building heating load (W)"
    assert entries["floor_value_in_watt"].law == "0.0"
    assert entries["floor_value_in_watt"].sentence == "constant 0"


@pytest.mark.base
@pytest.mark.parametrize("power", [8000.0, 1, AUTO, None, "", 1.1 * Size.HEATING_LOAD_IN_WATT])
def test_a_stated_power_above_zero_and_an_unsized_one_pass(power: object) -> None:
    """Catches a refusal of a value the sizing still has to fill in."""
    require_positive_power_or_unsized(power, "SomeConfig.power_in_watt")


@pytest.mark.base
@pytest.mark.parametrize("power", [0.0, -5.0, float("nan"), float("inf"), 10**400, True, "8 kW"])
def test_a_power_that_is_no_number_above_zero_is_refused_by_name(power: object) -> None:
    """Catches a power of 1 W read from ``True``, and a text or NaN that fails later without the name of the field."""
    with pytest.raises(ValueError, match="SomeConfig.power_in_watt must be a finite power above 0 W"):
        require_positive_power_or_unsized(power, "SomeConfig.power_in_watt")
