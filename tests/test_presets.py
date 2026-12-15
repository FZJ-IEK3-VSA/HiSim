"""Tests of the typed preset machinery and the config introspection surface.

Covers ``hisim/config/presets.py`` — the ``@preset`` and ``@constructor`` decorators,
their registries and the preset-provenance stamp — and ``hisim/config/introspection.py``,
the ``describe_config`` description a schema exporter, a command line or a sweep reads
instead of the class internals. Also pins the two structural promises the design makes: a
preset name typo and a wrongly typed constructor argument are *static* type errors
(checked by running mypy over a snippet), and a config class living entirely outside
``hisim/config`` resolves through the kernel without the kernel knowing anything about it.
"""

import ast
import dataclasses
import pathlib
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import cast

import pytest
from dataclasses_json import dataclass_json

from hisim.config import (
    AUTO,
    Cardinality,
    ComponentID,
    ConfigBase,
    FactContribution,
    Self,
    Sizable,
    SizableFieldKind,
    Size,
    SizingContext,
    SizingError,
    canonical_preset,
    constructor,
    constructors_of,
    describe_config,
    law,
    preset,
    preset_provenance,
    replace_config,
    presets_of,
    resolve_all,
    sized_field,
)


@dataclass_json
@dataclass
class _StorageConfig(ConfigBase):
    """A test-only config exercising every declaration a converted class makes.

    It has a plain field, a sizable field derived from a scenario fact, a sizable field
    reading a sibling of its own config, an author note, a preset namespace and a fact
    contribution — the full vocabulary, in a module that is not part of ``hisim.config``
    and not part of ``hisim.components`` either.
    """

    component_id: ComponentID
    manufacturer: str = "generic"
    volume_in_liter: Sizable[float] = sized_field(
        rule=0.01 * Size.HEATING_LOAD_IN_WATT, note="VDI 4645 rule of thumb"
    )
    reserve_in_liter: Sizable[float] = sized_field(rule=Self("volume_in_liter") * 0.1)
    heat_loss_in_watt: Sizable[float] = sized_field(rule=25.0)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_presets._StorageConfig"

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "_StorageConfig":
        """The canonical sizable template, leaving every sizable field to the resolver."""
        return cls(component_id=ComponentID(name=name))

    @preset(note="catalogue tank")
    @classmethod
    def preset_fixed_300l(cls, name: str) -> "_StorageConfig":
        """A catalogue tank pinning the volume, so the pinned/AUTO split has both cases."""
        return cls(component_id=ComponentID(name=name), volume_in_liter=300.0)

    @constructor
    @classmethod
    def for_volume(cls, name: str, volume_in_liter: float, manufacturer: str = "generic") -> "_StorageConfig":
        """Builds a tank of any volume, standing in for a real lookup-parameterised class."""
        return cls(component_id=ComponentID(name=name), volume_in_liter=volume_in_liter, manufacturer=manufacturer)


_StorageConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("water_mass_flow_rate_in_kg_per_second",),
        compute=lambda config, ctx: {"water_mass_flow_rate_in_kg_per_second": config.volume_in_liter / 1000.0},
    ),
)


@dataclass_json
@dataclass
class _UndecoratedConfig(ConfigBase):
    """A test-only config with a plain factory classmethod and no decorated builder.

    It exists to prove the negative half of the discovery contract: a classmethod that
    looks exactly like a preset — same signature, same return type, a name a heuristic
    would happily match — stays invisible to the registries because nothing decorated it.
    """

    component_id: ComponentID
    manufacturer: str = "generic"

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_presets._UndecoratedConfig"

    @classmethod
    def looks_like_a_preset(cls, name: str) -> "_UndecoratedConfig":
        """An ordinary factory classmethod, deliberately not decorated."""
        return cls(component_id=ComponentID(name=name))


class MypyProbe:
    """The snippet, invocation and expectations of the in-test static-typing check.

    The whole point of declaring presets and constructors as decorated classmethods is that
    a misspelled name or a wrongly typed argument is caught by the type checker rather than
    at run time, which no run-time assertion can demonstrate — so the check runs mypy over a
    small generated module and inspects its diagnostics. Everything the check needs is
    grouped here so the snippet, the error codes it must produce and the skip condition are
    read in one place.
    """

    #: The snippet handed to mypy: one correct preset call, one misspelled preset name and
    #: one constructor call with a wrongly typed argument. Written to a temporary file so
    #: mypy sees a real module.
    SNIPPET: str = '''
"""Generated snippet: the builder typing contract, checked by mypy in a test."""

from dataclasses import dataclass

from hisim.config import ComponentID, constructor, preset


@dataclass
class ProbeConfig:
    """A minimal config class with a preset and a constructor, standing in for a real one."""

    component_id: ComponentID
    fuel: str = "gas"
    volume_in_liter: float = 100.0

    @preset
    @classmethod
    def preset_condensing_gas(cls, name: str) -> "ProbeConfig":
        """The one preset, whose name the snippet spells right once and wrong once."""
        return cls(component_id=ComponentID(name=name))

    @constructor
    @classmethod
    def for_volume(cls, name: str, volume_in_liter: float) -> "ProbeConfig":
        """The one constructor, called once with a wrongly typed argument."""
        return cls(component_id=ComponentID(name=name), volume_in_liter=volume_in_liter)


def use() -> None:
    """Uses the builders correctly, then in the two ways that must not type-check."""
    good: ProbeConfig = ProbeConfig.preset_condensing_gas("boiler_1")
    bad = ProbeConfig.preset_condensing_gaz("boiler_2")
    wrong_argument = ProbeConfig.for_volume("tank", volume_in_liter="300 litres")
    print(good, bad, wrong_argument)
'''

    #: Error codes mypy must report for the snippet: the misspelled preset name and the
    #: wrongly typed constructor argument.
    EXPECTED_CODES: tuple = ("attr-defined", "arg-type")

    @staticmethod
    def run(snippet_path: pathlib.Path) -> str:
        """Runs mypy over the snippet with the repository configuration and returns stdout."""
        repository_root = pathlib.Path(__file__).resolve().parents[1]
        completed = subprocess.run(
            [sys.executable, "-m", "mypy", "--config-file", str(repository_root / "mypy.ini"), str(snippet_path)],
            capture_output=True,
            text=True,
            cwd=str(repository_root),
            check=False,
        )
        return completed.stdout + completed.stderr


@pytest.mark.base
def test_a_preset_builds_only_with_an_instance_name_and_stamps_its_provenance():
    """A preset is a builder taking the instance name, and stamps the name it was declared as.

    Failure mode caught: a preset that carries a hard-coded ``component_id`` again (two
    instances of the same class would then collide), or a build that forgets the provenance
    stamp so a template creator can no longer tell which preset a config came from.
    """
    first = _StorageConfig.preset_standard("TankA")
    second = _StorageConfig.preset_standard("TankB")
    assert first is not second
    assert first.component_id.name == "TankA"
    assert second.component_id.name == "TankB"
    assert preset_provenance(first) == "standard"
    assert preset_provenance(_StorageConfig.preset_fixed_300l("TankC")) == "fixed_300l"
    assert preset_provenance(_StorageConfig(component_id=ComponentID(name="Manual"))) is None
    with pytest.raises(TypeError):
        _StorageConfig.preset_standard()  # type: ignore[call-arg]  # pylint: disable=no-value-for-parameter


@pytest.mark.base
def test_replace_config_keeps_the_stamp_that_dataclasses_replace_drops():
    """A copy made with ``replace_config`` still knows its preset; a plain ``replace`` does not.

    Failure mode caught: a variant built by copying a preset instance records as a full
    literal block instead of ``preset:`` plus its overrides, because the stamp is an
    attribute and ``dataclasses.replace`` copies fields only (F-13). The twin still loads
    and runs identically, so nothing but this test notices.
    """
    built = _StorageConfig.preset_standard("TankA")
    variant = replace_config(built, volume_in_liter=123.0)
    assert variant.volume_in_liter == 123.0
    assert variant is not built and built.volume_in_liter != 123.0
    assert preset_provenance(variant) == "standard"
    assert preset_provenance(dataclasses.replace(built, volume_in_liter=123.0)) is None
    # No changes at all is a plain copy, stamp included, which is what the executor's
    # per-entry copy needs; and an unstamped config stays unstamped rather than gaining one.
    assert preset_provenance(replace_config(built)) == "standard"
    assert preset_provenance(replace_config(_StorageConfig(component_id=ComponentID(name="M")))) is None


@pytest.mark.base
def test_a_preset_builder_varies_in_nothing_but_the_instance_name():
    """Two builds of one preset differ only in their component_id, never in a field value.

    Failure mode caught: a builder that reads the clock, a global or the environment, which
    would make a scenario's ``"preset": "<name>"`` reference mean different things in two
    runs.
    """
    first = _StorageConfig.preset_fixed_300l("TankA")
    second = _StorageConfig.preset_fixed_300l("TankB")
    assert dataclasses.replace(first, component_id=second.component_id) == second


@pytest.mark.base
def test_the_preset_registry_lists_the_presets_in_declaration_order():
    """``presets_of`` keys, the canonical entry and the notes all follow declaration order.

    Failure mode caught: a registry whose canonical default silently becomes another preset
    (every setup that takes the canonical would change behaviour), or an enumeration that a
    contract test and a GUI palette would see in different orders.
    """
    presets = presets_of(_StorageConfig)
    assert list(presets) == ["standard", "fixed_300l"]
    assert [entry.method_name for entry in presets.values()] == ["preset_standard", "preset_fixed_300l"]
    assert {name: entry.note for name, entry in presets.items()} == {"standard": None, "fixed_300l": "catalogue tank"}
    canonical = canonical_preset(_StorageConfig)
    assert canonical is not None and canonical.name == "standard"
    assert preset_provenance(canonical.build("Tank")) == "standard"
    assert canonical_preset(_UndecoratedConfig) is None


@pytest.mark.base
def test_the_constructor_registry_is_separate_and_callable_with_keywords():
    """A constructor is discoverable, callable through the registry and stamps no provenance.

    Failure mode caught: a constructor discovered as a preset — its wire name would become
    file format and a probe would call it without the arguments it needs — or a constructor
    that stamps a provenance it cannot honour, since what identifies its result is the
    arguments it was called with, not a name.
    """
    constructors = constructors_of(_StorageConfig)
    assert list(constructors) == ["for_volume"]
    assert "for_volume" not in presets_of(_StorageConfig)
    built = constructors["for_volume"].build("TankD", volume_in_liter=450.0, manufacturer="acme")
    assert built.component_id.name == "TankD"
    assert built.volume_in_liter == 450.0
    assert built.manufacturer == "acme"
    assert preset_provenance(built) is None
    assert preset_provenance(_StorageConfig.for_volume("TankE", volume_in_liter=1.0)) is None


@pytest.mark.base
def test_undecorated_classmethods_are_invisible_to_the_registries():
    """Only decorated classmethods are builders; a plain helper is not discovered.

    Failure mode caught: a discovery that matches on the method name or on "returns the
    class", which would drag every helper classmethod of every config into the wire format.
    """
    assert not presets_of(_UndecoratedConfig)
    assert not constructors_of(_UndecoratedConfig)
    assert _UndecoratedConfig.looks_like_a_preset("Tank").component_id.name == "Tank"
    assert preset_provenance(_UndecoratedConfig.looks_like_a_preset("Tank")) is None


@pytest.mark.base
def test_a_builder_name_colliding_with_a_field_is_rejected_at_class_creation():
    """A preset whose wire name is also a field name fails while the class is being created.

    Failure mode caught: ``@dataclass`` silently adopting the classmethod as that field's
    default value, so the field of every instance holds a bound method — a corruption that
    surfaces far away from the class that caused it. The check runs in
    ``ConfigBase.__init_subclass__``, before ``@dataclass`` sees the class.
    """
    with pytest.raises(ValueError, match="collides with field 'standard'"):

        @dataclass
        class _FieldClash(ConfigBase):
            """A config whose field name is exactly the wire name of its preset."""

            component_id: ComponentID
            standard: str = "a field, not a preset"

            @preset
            @classmethod
            def preset_standard(cls, name: str) -> "_FieldClash":
                """The preset whose wire name collides with the field above."""
                return cls(component_id=ComponentID(name=name))


@pytest.mark.base
def test_a_builder_without_its_name_prefix_or_with_a_wrong_signature_is_rejected():
    """The method-name prefixes and the ``name``-first signature are enforced at declaration.

    Failure mode caught: a call site that no longer says what it is doing
    (``Config.oil("B")`` instead of ``Config.preset_oil("B")``), a preset that quietly takes
    parameters and is therefore no default at all, and a decorator applied below
    ``@classmethod``, which would leave an unbound function behind.
    """
    with pytest.raises(ValueError, match="preset_<wire_name>"):

        class _NoPresetPrefix(ConfigBase):
            """A preset declared without the mandatory ``preset_`` method-name prefix."""

            @preset
            @classmethod
            def standard(cls, name: str) -> "_NoPresetPrefix":
                """A preset whose method name lacks the prefix."""
                return cls(component_id=ComponentID(name=name))

    with pytest.raises(ValueError, match="for_<...>|from_<...>"):

        class _NoConstructorPrefix(ConfigBase):
            """A constructor declared without the mandatory ``for_``/``from_`` prefix."""

            @constructor
            @classmethod
            def make_it(cls, name: str, volume_in_liter: float) -> "_NoConstructorPrefix":
                """A constructor whose method name lacks the prefix."""
                del volume_in_liter  # the declaration, not the value, is under test
                return cls(component_id=ComponentID(name=name))

    with pytest.raises(ValueError, match="declare it as a @constructor"):

        class _ParameterisedPreset(ConfigBase):
            """A preset taking more than the instance name, which makes it a constructor."""

            @preset
            @classmethod
            def preset_sized(cls, name: str, volume_in_liter: float) -> "_ParameterisedPreset":
                """A preset with a parameter it has no business taking."""
                del volume_in_liter  # the declaration, not the value, is under test
                return cls(component_id=ComponentID(name=name))

    with pytest.raises(TypeError, match="applied above @classmethod"):

        class _NotAClassmethod(ConfigBase):
            """A preset decorator applied to a plain function instead of a classmethod."""

            @preset
            def preset_standard(self, name: str) -> "_NotAClassmethod":
                """A preset that is not a classmethod at all."""
                return _StorageConfig(component_id=ComponentID(name=name))  # type: ignore[return-value]


@pytest.mark.base
def test_a_misspelled_preset_and_a_wrongly_typed_constructor_argument_are_static_errors(tmp_path):
    """Mypy rejects an unknown preset method and a constructor argument of the wrong type.

    Failure mode caught: the typed-builder promise quietly regressing to ``Any`` — a
    decorator returning ``Callable[..., Any]`` or a ``__getattr__``-based namespace would
    let both mistakes through every check in this repository and only fail in a simulation
    run.

    The snippet is written under ``tmp_path``, not beside this file: under ``pytest -n`` a
    file in the tracked tree is seen by every other worker's stray-file guard.
    """
    if shutil.which("mypy") is None and not (pathlib.Path(sys.prefix) / "bin" / "mypy").exists():
        pytest.skip("mypy is not installed in this environment")
    scratch = tmp_path / "_preset_typing_probe.py"
    scratch.write_text(MypyProbe.SNIPPET, encoding="utf-8")
    output = MypyProbe.run(scratch)
    if "No module named mypy" in output:
        pytest.skip("mypy is not installed in this environment")
    for code in MypyProbe.EXPECTED_CODES:
        assert f"[{code}]" in output, output
    assert "condensing_gaz" in output, output
    assert "volume_in_liter" in output, output


@pytest.mark.base
def test_describe_config_reports_fields_presets_laws_and_facts_of_the_pilots():
    """Every pilot class describes its fields, presets, sizable fields and provided facts.

    Failure mode caught: an introspection surface that cannot answer what a schema exporter
    or a ``describe`` command needs — most importantly which sizable fields a preset pins
    versus leaves to the sizing, and which facts a class contributes to its siblings.
    """
    from hisim.components.generic_boiler import GenericBoilerConfig

    description = describe_config(GenericBoilerConfig)
    assert description.config_class_name == "GenericBoilerConfig"
    field_names = {field.name for field in description.fields}
    assert {"component_id", "energy_carrier", "seasonal_efficiency"} <= field_names
    assert {field.name for field in description.fields if field.sizable} == {
        "minimal_thermal_power_in_watt",
        "maximal_thermal_power_in_watt",
    }
    presets = {preset.name: preset for preset in description.presets}
    assert presets["condensing_gas"].canonical is True
    assert presets["condensing_gas"].auto == ("minimal_thermal_power_in_watt", "maximal_thermal_power_in_watt")
    assert presets["condensing_gas"].pinned == ()
    assert presets["condensing_gas_12kw"].auto == ()
    assert presets["condensing_gas_12kw"].note == "nominal catalogue device"
    # the pellet preset overrides one field's law, which is still "to be sized", not pinned
    assert presets["pellets"].auto == ("minimal_thermal_power_in_watt", "maximal_thermal_power_in_watt")
    # and the law it overrides with travels with the preset, not with the field (F-18)
    assert presets["pellets"].laws == (
        ("minimal_thermal_power_in_watt", '0.08333333333333333 * Self("maximal_thermal_power_in_watt")'),
    )
    assert presets["condensing_gas"].laws == ()
    assert description.facts_provided == (
        "maximal_thermal_power_in_watt",
        "minimal_thermal_power_in_watt",
        # the fuel half, which the gas and fuel meters copy instead of repeating (D-15)
        "energy_carrier",
        "heating_value_of_fuel_in_kwh_per_liter",
        "fuel_density_in_kg_per_m3",
        # the column of the emitters' design point, which the heat-distribution controller reads (D13)
        "generator_design_supply_class",
    )
    maximal = next(f for f in description.sizable_fields if f.name == "maximal_thermal_power_in_watt")
    assert maximal.kind is SizableFieldKind.LAW
    assert maximal.facts_read == (("heating_load_in_watt", "ONE"), ("number_of_apartments", "ONE"))


@pytest.mark.base
def test_a_preset_that_overrides_a_law_describes_that_law_and_not_the_declared_one():
    """A per-preset law is reported under the preset that assigns it (F-18).

    Failure mode caught: the description of a class whose presets compute one field differently
    reading as if they all computed it the declared way. The generic CHP is the sharpest case —
    a gas turbine and a fuel cell derive electricity from heat by different ratios — and before
    this, both presets said only ``AUTO: p_el, p_fuel`` while the ``sizable fields`` section
    printed the gas turbine's ratio as if it were the law of both.
    """
    from hisim.components.generic_chp import CHPConfig

    description = describe_config(CHPConfig)
    presets = {preset.name: preset for preset in description.presets}
    # the gas preset runs on the declared laws and so overrides nothing
    assert presets["gas"].laws == ()
    assert dict(presets["hydrogen"].laws) == {
        "p_el": '1.1162790697674418 * Self("p_th")',
        "p_fuel": '2.3255813953488373 * Self("p_th")',
    }
    # the fields stay AUTO: a law is still something to be resolved, not a pinned value
    assert presets["hydrogen"].auto == ("p_el", "p_fuel")
    assert presets["hydrogen"].pinned == ()
    # and the declared laws, which are the gas turbine's, keep their own section unchanged
    declared = {field.name: field.law for field in description.sizable_fields}
    assert declared == {"p_el": '0.66 * Self("p_th")', "p_fuel": '2.0 * Self("p_th")'}


@pytest.mark.base
def test_a_preset_reports_the_plain_fields_it_moves_off_their_class_default():
    """``PresetInfo.sets`` is the preset's plain half, and it is empty when there is none (F-21).

    Failure mode caught: a description that says only what a preset does to the *sizable* fields,
    so that two presets differing in nothing else — the three simple heat sources, which are a
    kind of source and at most one number each — carry identical information. The second half of
    the promise matters as much: a preset that accepts every default reports nothing, because
    after the common value of a field became that field's default most presets change nothing and
    a line per preset saying so would bury the ones that do.
    """
    from hisim.components.generic_boiler import GenericBoilerControllerConfig
    from hisim.components.simple_heat_source import SimpleHeatSourceConfig, SimpleHeatSourceType

    presets = {preset_info.name: preset_info for preset_info in describe_config(SimpleHeatSourceConfig).presets}
    assert presets["constant_thermal_power"].sets == (
        ("heat_source_type", SimpleHeatSourceType.CONSTANT_THERMAL_POWER),
        ("power_th_in_watt", 5000.0),
    )
    # declaration order, not the order the preset's own constructor call happens to use
    assert presets["near_surface_brine"].sets == (
        ("heat_source_type", SimpleHeatSourceType.NEAR_SURFACE_BRINE_TEMPERATURE),
    )
    # the identity every preset sets from the name it was handed is not a choice and not reported
    assert all(name != "component_id" for preset_info in presets.values() for name, _ in preset_info.sets)

    controller = {
        preset_info.name: preset_info
        for preset_info in describe_config(GenericBoilerControllerConfig).presets
    }
    assert controller["modulating"].sets == ()
    assert dict(controller["on_off"].sets) == {
        "is_modulating": False,
        "minimum_runtime_in_seconds": 0,
        "minimum_resting_time_in_seconds": 0,
    }


@pytest.mark.base
def test_a_sizable_field_a_preset_pins_is_reported_once_and_not_as_a_plain_setting():
    """A pinned sizable field stays under ``pinned`` and never appears under ``sets`` (F-21).

    Failure mode caught: the same field stated twice in one preset's block, once as a number and
    once as a name, which would make the two sizable lines and the plain line disagree about what
    kind of thing the field is. The catalogue boilers pin both ends of their power band, so they
    are the case that would show it.
    """
    from hisim.components.generic_boiler import GenericBoilerConfig

    presets = {preset_info.name: preset_info for preset_info in describe_config(GenericBoilerConfig).presets}
    catalogue = presets["condensing_gas_12kw"]
    assert catalogue.pinned == ("minimal_thermal_power_in_watt", "maximal_thermal_power_in_watt")
    assert [name for name, _ in catalogue.sets] == ["energy_carrier", "boiler_type"]


@pytest.mark.base
def test_a_function_law_describes_itself_by_its_declared_description():
    """``law(description=...)`` is what an opaque law renders as, and only a callable may have one.

    Failure mode caught: a lambda law describing itself as ``<Class>.<lambda>``, which says that
    a law exists and nothing about what it computes — and, where one class borrows another's law,
    names a class that has nothing to do with the field (F-22). The refusal is the other half: an
    expression law already renders as the formula it is, so a description on one would be a
    second spelling of the same thing, free to drift.
    """
    described = law(
        lambda ctx: ctx.heating_load_in_watt / 2,
        reads=(Size.HEATING_LOAD_IN_WATT,),
        description="Size.HEATING_LOAD_IN_WATT / 2",
    )
    assert described.describe() == "Size.HEATING_LOAD_IN_WATT / 2"
    assert described.facts_read() == (("heating_load_in_watt", Cardinality.ONE),)
    # without one, the callable's qualified name is still what it renders as
    assert "<lambda>" in law(lambda ctx: 1.0, reads=()).describe()
    with pytest.raises(SizingError, match="not a function law"):
        law(Size.HEATING_LOAD_IN_WATT, description="the heating load")
    with pytest.raises(SizingError, match="not a function law"):
        law(42.0, description="forty-two")


@pytest.mark.base
def test_describe_config_marks_a_fact_free_law_as_an_author_constant():
    """A law reading no fact and no sibling is reported as a constant, not as a derivation.

    Failure mode caught: a description telling its reader that a hard-coded author default
    ("the usual choice") was derived from the surrounding system, which is exactly the
    misunderstanding the two kinds exist to prevent.
    """
    description = describe_config(_StorageConfig)
    kinds = {field.name: field.kind for field in description.sizable_fields}
    assert kinds["heat_loss_in_watt"] is SizableFieldKind.CONSTANT
    assert kinds["volume_in_liter"] is SizableFieldKind.LAW
    assert kinds["reserve_in_liter"] is SizableFieldKind.LAW
    volume = next(f for f in description.sizable_fields if f.name == "volume_in_liter")
    assert volume.note == "VDI 4645 rule of thumb"
    reserve = next(f for f in description.sizable_fields if f.name == "reserve_in_liter")
    assert reserve.fields_read == ("volume_in_liter",)
    assert SizableFieldKind.CONSTANT.explain() == "author default (constant law)"


@pytest.mark.base
def test_describe_config_covers_the_other_pilots_and_rejects_a_non_dataclass():
    """The heat distribution, EMS and building classes describe as their design says they should.

    Failure mode caught: a description that works only for the class it was written against
    — a class with no preset at all, one with no sizable field, and one that only provides
    facts each exercise a different empty branch.
    """
    from hisim.components.building import BuildingConfig
    from hisim.components.controller_l2_energy_management_system import EMSConfig
    from hisim.components.heat_distribution_system import HeatDistributionConfig

    heat_distribution = describe_config(HeatDistributionConfig)
    assert [preset.name for preset in heat_distribution.presets] == ["building_derived"]
    assert heat_distribution.presets[0].pinned == ()
    assert len(heat_distribution.sizable_fields) == 7
    assert not heat_distribution.facts_provided

    assert not describe_config(HeatDistributionConfig).constructors

    energy_management = describe_config(EMSConfig)
    assert [preset.name for preset in energy_management.presets] == ["optimize_own_consumption"]
    assert not energy_management.sizable_fields

    building = describe_config(BuildingConfig)
    assert [info.name for info in building.presets] == ["german_single_family_home"]
    assert [info.name for info in building.constructors] == ["for_tabula_code", "for_description"]
    tabula = building.constructors[0]
    assert tabula.parameters[0].name == "building_code"
    assert tabula.parameters[0].default is dataclasses.MISSING
    assert {parameter.name for parameter in tabula.parameters} >= {"number_of_apartments", "building_code"}
    # The building sizes three fields: the weather provides two, the design temperature it is computed for and which
    # weather it is computed against (D-21); its own TABULA row decides where its technical room is.
    assert [field.name for field in building.sizable_fields] == [
        "heating_reference_temperature_in_celsius",
        "weather_identity",
        "technical_room_location",
    ]
    assert "heating_load_in_watt" in building.facts_provided

    with pytest.raises(TypeError, match="config dataclass"):
        describe_config(int)


@pytest.mark.base
def test_the_building_preset_is_exactly_its_tabula_constructor_call():
    """``preset_german_single_family_home`` builds the same building as the constructor it delegates to.

    Failure mode caught: the preset and the constructor drifting apart — the reference
    single-family house is what every setup and every stored result of this repository was
    computed with, so a value that changes when the preset delegates is a silent change of
    every simulation the repository ships.
    """
    from hisim.components.building import BuildingConfig

    delegated = BuildingConfig.for_tabula_code(
        "Building",
        building_code="DE.N.SFH.05.Gen.ReEx.001.002",
        absolute_conditioned_floor_area_in_m2=121.2,
    )
    assert BuildingConfig.preset_german_single_family_home("Building") == delegated
    assert preset_provenance(BuildingConfig.preset_german_single_family_home("Building")) == "german_single_family_home"
    assert preset_provenance(delegated) is None


@pytest.mark.base
def test_a_config_class_outside_the_kernel_resolves_through_resolve_all():
    """A config declared in this test module — presets, laws, contribution — resolves untouched.

    Failure mode caught: the kernel growing a registry, a lookup table or a special case per
    converted class, which would mean converting a component's config could no longer be a
    change to that component's module alone.
    """
    from hisim.components.building import BuildingConfig

    building = BuildingConfig.preset_german_single_family_home("Building")
    storage = _StorageConfig.preset_standard("Tank")
    # No weather in this scenario, so the two facts the building now reads are seeded by the test.
    resolved = resolve_all(
        [building, storage],
        seed=SizingContext(
            weather_identity="test weather", heating_reference_temperature_in_celsius=-7.0
        ),
    )
    resolved_storage = next(config for config in resolved if isinstance(config, _StorageConfig))
    volume = cast(float, resolved_storage.volume_in_liter)  # resolved: nothing left to size
    assert volume > 0.0
    assert resolved_storage.reserve_in_liter == pytest.approx(volume * 0.1)
    assert resolved_storage.heat_loss_in_watt == 25.0
    assert preset_provenance(resolved_storage) == "standard"
    assert resolved_storage.volume_in_liter is not AUTO


@pytest.mark.base
def test_a_preset_that_pins_a_field_wins_over_its_declared_law():
    """A pinned sizable field survives resolution and still feeds the siblings that read it.

    Failure mode caught: the resolver re-deriving a value the preset author deliberately
    pinned, which would make "preset plus sparse override" — the whole point of presets —
    unreliable.
    """
    resolved = _StorageConfig.preset_fixed_300l("Tank").resolve(SizingContext(heating_load_in_watt=8_000.0))
    assert resolved.volume_in_liter == 300.0
    assert resolved.reserve_in_liter == pytest.approx(30.0)


@pytest.mark.base
def test_the_config_kernel_imports_nothing_from_the_component_layer():
    """No module under ``hisim/config`` imports ``hisim.components`` at module level.

    Failure mode caught: the layering rule quietly breaking — a module-level component
    import in the kernel closes an import cycle, because every component config imports the
    kernel. The one sanctioned exception is a function-body import, which this check ignores
    by looking only at the module's top-level statements.
    """
    package = pathlib.Path(__file__).resolve().parents[1] / "hisim" / "config"
    offenders = []
    for module_path in sorted(package.glob("*.py")):
        tree = ast.parse(module_path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("hisim.components"):
                offenders.append(f"{module_path.name}:{node.lineno}")
            if isinstance(node, ast.Import):
                offenders += [
                    f"{module_path.name}:{node.lineno}"
                    for alias in node.names
                    if alias.name.startswith("hisim.components")
                ]
    assert offenders == []


@pytest.mark.base
def test_the_deleted_scoping_vocabulary_is_gone_from_the_source_tree():
    """No trace of the fact scoping, adjacency or pre-seeding the binding rule replaced.

    Failure mode caught: a leftover ``FactScope``, ``adjacency`` or ``preseeded_facts``
    keeping the superseded three-way scope alive next to the binding rule, which would give
    a reader two contradictory answers to "how does a consumer find its provider".
    """
    package = pathlib.Path(__file__).resolve().parents[1] / "hisim"
    forbidden = ("FactScope", "preseeded_facts", "adjacency")
    offenders = [
        f"{path}:{word}"
        for path in package.rglob("*.py")
        for word in forbidden
        if word in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


@pytest.mark.base
def test_the_description_reports_exactly_what_the_registries_hold():
    """``describe_config`` and the registries agree on names, order and canonical preset.

    Failure mode caught: the description and the registry drifting apart — a description
    built from a second, private discovery would keep reporting presets that the executor
    can no longer find, or lose the declaration order that decides which preset is
    canonical.
    """
    from hisim.components.generic_boiler import GenericBoilerConfig

    description = describe_config(GenericBoilerConfig)
    assert [info.name for info in description.presets] == list(presets_of(GenericBoilerConfig))
    assert [info.name for info in description.constructors] == list(constructors_of(GenericBoilerConfig))
    canonical = canonical_preset(GenericBoilerConfig)
    assert canonical is not None
    assert [info.name for info in description.presets if info.canonical] == [canonical.name]
