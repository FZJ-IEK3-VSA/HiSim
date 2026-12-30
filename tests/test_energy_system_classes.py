"""Tests for the class-bound half of validation: a file checked against the classes it names.

Structural validation says a file is well formed; this stage says the system it describes can
exist. Every rule here needs a component class in memory — the dotted path has to import and
name a component, the preset or the named constructor has to be declared on the configuration
class, the arguments have to match the constructor's parameters, a ``config`` key has to be a
field and a ``sizing_sources`` key has to be a fact the class actually reads.

There is one test per rejection, each built from the smallest file that can trigger it and
each asserting the identifier, the offending entry's name in the message and — wherever the
set of valid values is closed — that the set is listed. Alongside them sits the pinned set of
entries the three normative mockups currently fail on: those files are written against classes
that have not been converted to presets and laws yet, so the honest statement of where the
work stands is a list that shrinks with every conversion, checked by a test so it cannot
silently rot.

Each test states the failure mode it catches.
"""

import importlib
import re
from typing import ClassVar, Dict, Mapping

import pytest

from hisim.energy_system import EnergySystemBindingError, EnergySystemErrorId, EnergySystemFile, EnergySystemFormatError, PathResolver, expand_groups, parse_energy_system
from hisim.energy_system.bindings import facts_read_by
from hisim.energy_system.classes import ClassBinder, collect_class_failures, validate_classes
from hisim.energy_system.document import RawDocument
from hisim.energy_system.loader import EnergySystemReader
from tests.test_energy_system_loader import Mockups


class Systems:
    """Renders the small files the class-bound rule tests break.

    Every test needs a document that is structurally valid and wrong in exactly one
    class-bound way, so the helpers here render one entry at a time around a fixed, converted
    skeleton. Only classes that already carry presets, constructors and laws appear, because a
    fixture built on an unconverted class would fail for the wrong reason.
    """

    #: A building configured by its preset: the one entry every other fixture can lean on,
    #: since it provides the facts a boiler reads.
    BUILDING: ClassVar[str] = """  building:
    class: hisim.components.building.Building
    preset: german_single_family_home
"""

    @classmethod
    def of(cls, entries: str) -> EnergySystemFile:
        """Parses one inline document made of the given component entries.

        Args:
            entries: The body of the ``components`` block, indented by two spaces.

        Returns:
            The parsed, unexpanded file.
        """
        text = f"schema_version: 6\nname: class rule under test\nsetup_kind: demo\ncomponents:\n{entries}"
        return EnergySystemReader.build(RawDocument.parse_text(text, "inline"), "inline")


class ExpectedFailures:
    """The entries of each normative mockup that class-bound validation rejects today.

    The mockups are written against the format, not against the current state of HiSim's
    component classes, so most of their entries name presets and constructors that do not
    exist yet. Pinning the exact set — entry name to catalogue identifier — turns that gap
    from an unwritten assumption into a checked fact: a conversion that lands removes lines
    here in the same change, and a conversion that regresses adds one.

    ``EF-13`` means the configuration class declares no such preset (usually none at all),
    ``EF-15`` means it declares no such named constructor, ``EF-10`` means the module the
    entry names does not exist in this repository at all, and ``EF-43`` means the class reads
    no such sizing fact.

    Four entries moved from ``EF-13`` to ``EF-10`` when the component sweep retired
    ``controller_l1_heatpump`` to ``obsolete/`` (decision D-2, 2026-09-10): the mockups still name
    ``L1HeatPumpController`` because they are written against the format rather than against the
    classes that exist today, and the class is now missing outright rather than merely missing a
    preset. Those entries need a live controller when a conversion reaches them, which is a
    decision for the batch that converts the heat-pump controllers, not for the sweep that
    retired a class nothing built.

    The two heat-pump controllers moved from ``EF-13`` to ``EF-43`` when they gained their
    ``standard`` preset: the preset they name now exists, and what is left is the
    ``sizing_sources`` block the mockups write for them. Neither controller reads
    ``maximal_thermal_power_in_watt`` -- the space-heating one reads the emitter type and the
    heating threshold, the hot-water one reads nothing -- so the block has to go from the mockups,
    which is a change to the normative files and not to a class.
    """

    #: The minimal mockup is empty: every class it names is converted, which is what makes it
    #: the file the executor test builds and runs end to end.
    MINIMAL: ClassVar[Mapping[str, str]] = {}

    HEAT_PUMP: ClassVar[Mapping[str, str]] = {
        "heat_pump_controller_sh": "EF-43",
        "heat_pump_controller_dhw": "EF-43",
        "buffer_storage": "EF-13",
        "dhw_storage": "EF-13",
        "ems": "EF-43",
        "heating_rod": "EF-13",
        # `controller_l1_heatpump` retired to `obsolete/` under D-2: module gone, not preset gone.
        "heating_rod_controller": "EF-10",
    }

    MULTI_FAMILY: ClassVar[Mapping[str, str]] = {
        "heat_pump_controller_sh": "EF-43",
        "buffer_storage": "EF-13",
        "ems": "EF-43",
        **{
            f"apt{index}_{suffix}": error_id
            for index in (1, 2, 3)
            for suffix, error_id in (
                ("hds_controller", "EF-13"),
                ("hds", "EF-13"),
                ("dhw_storage", "EF-13"),
                ("dhw_heater", "EF-13"),
                # `controller_l1_heatpump` retired to `obsolete/` under D-2 (see above).
                ("dhw_controller", "EF-10"),
                ("car", "EF-13"),
                ("charger", "EF-13"),
            )
        },
    }

    BY_MOCKUP: ClassVar[Mapping[str, Mapping[str, str]]] = {
        "energy_system_mockup_minimal.yaml": MINIMAL,
        "energy_system_mockup.yaml": HEAT_PUMP,
        "energy_system_mockup_mfh.yaml": MULTI_FAMILY,
    }


@pytest.mark.base
@pytest.mark.parametrize("name", Mockups.NAMES)
def test_each_mockup_fails_on_exactly_the_pinned_entries(name: str) -> None:
    """Catches a conversion landing or regressing without the pin being updated with it.

    The set is expected to shrink to nothing as the component classes gain their presets,
    constructors and laws; until then it is the honest statement of how far a normative mockup
    is from running, and a difference in either direction is a change somebody has to see.
    """
    expanded, _ = expand_groups(parse_energy_system(Mockups.path(name)))
    actual: Dict[str, str] = {
        failure.name: failure.error_id.value for failure in collect_class_failures(expanded)
    }

    assert actual == dict(ExpectedFailures.BY_MOCKUP[name])


@pytest.mark.base
def test_a_file_of_converted_classes_binds_without_complaint() -> None:
    """Catches a class-bound rule that rejects a file the converted classes fully support.

    Every rejection below is only meaningful if the passing case actually passes: a validator
    that refuses everything would satisfy each error test on its own.
    """
    bindings = validate_classes(
        Systems.of(
            Systems.BUILDING
            + """  boiler:
    class: hisim.components.generic_boiler.GenericBoiler
    preset: condensing_gas
  hds:
    class: hisim.components.heat_distribution_system.HeatDistribution
    preset: building_derived
  ems:
    class: hisim.components.controller_l2_energy_management_system.L2GenericEnergyManagementSystem
    preset: optimize_own_consumption
"""
        )
    )

    assert bindings.names() == ("building", "boiler", "hds", "ems")
    assert bindings["boiler"].config_class.__name__ == "GenericBoilerConfig"
    assert bindings["boiler"].preset is not None and bindings["boiler"].preset.name == "condensing_gas"
    assert bindings["building"].component_class.__name__ == "Building"


@pytest.mark.base
def test_a_class_path_whose_module_does_not_exist_is_refused() -> None:
    """Catches a missing or renamed component module being reported as something else.

    A dotted path is data in a file, so a wrong one has to be a format rejection naming the
    entry rather than a bare ``ModuleNotFoundError`` from somewhere inside an import.
    """
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(
            Systems.of(
                """  ghost:
    class: hisim.components.no_such_module.Ghost
    preset: standard
"""
            )
        )

    assert raised.value.error_id is EnergySystemErrorId.CLASS_NOT_IMPORTABLE
    assert "ghost" in str(raised.value) and "hisim.components.no_such_module" in str(raised.value)


@pytest.mark.base
def test_a_class_path_naming_a_configuration_class_is_refused_with_the_components() -> None:
    """Catches an entry naming the config class instead of the component it configures.

    The two live in the same module and their names differ by one suffix, so the mistake is
    easy to make and worth a message that lists the component classes of that very module, also when a
    folder holds them, as the boiler's does.
    """
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(
            Systems.of(
                """  boiler:
    class: hisim.components.generic_boiler.GenericBoilerConfig
    preset: condensing_gas
"""
            )
        )

    message = str(raised.value)
    assert raised.value.error_id is EnergySystemErrorId.CLASS_NOT_IMPORTABLE
    assert re.search(r"\bGenericBoiler\b", message)
    assert re.search(r"\bGenericBoilerController\b", message)


@pytest.mark.base
def test_an_unknown_preset_is_refused_and_the_known_presets_are_listed() -> None:
    """Catches a misspelled preset reported without the names that would have worked.

    Preset names are wire format and closed per class, so the rejection can and must print
    the whole set; without it an author has to read the class's source to find the typo.
    """
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(
            Systems.of(
                """  boiler:
    class: hisim.components.generic_boiler.GenericBoiler
    preset: condensing_gaz
"""
            )
        )

    message = str(raised.value)
    assert raised.value.error_id is EnergySystemErrorId.UNKNOWN_PRESET
    assert "boiler" in message and "condensing_gaz" in message
    assert "condensing_gas" in message and "wood_chips" in message


@pytest.mark.base
def test_an_unknown_constructor_is_refused_and_the_known_constructors_are_listed() -> None:
    """Catches a wrong constructor name reported without the class's actual constructors.

    A constructor is chosen from a small declared set exactly like a preset, so the same rule
    applies: name the entry, name what was written, list what may be written instead.
    """
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(
            Systems.of(
                """  building:
    class: hisim.components.building.Building
    constructor:
      for_tabula:
        building_code: DE.N.SFH.05.Gen.ReEx.001.002
"""
            )
        )

    message = str(raised.value)
    assert raised.value.error_id is EnergySystemErrorId.UNKNOWN_CONSTRUCTOR
    assert "building" in message and "for_tabula" in message and "for_tabula_code" in message


@pytest.mark.base
def test_an_unknown_constructor_argument_is_refused_with_the_parameter_list() -> None:
    """Catches a mistyped argument name reported without the parameters it could have been.

    The parameters carry their types and defaults in the message, because an author who got
    the name wrong usually also needs to know what the right one expects.
    """
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(
            Systems.of(
                """  building:
    class: hisim.components.building.Building
    constructor:
      for_tabula_code:
        tabula_code: DE.N.SFH.05.Gen.ReEx.001.002
"""
            )
        )

    message = str(raised.value)
    assert raised.value.error_id is EnergySystemErrorId.CONSTRUCTOR_ARGUMENT
    assert "building" in message and "tabula_code" in message
    assert "building_code: str" in message


@pytest.mark.base
def test_a_missing_mandatory_constructor_argument_is_refused() -> None:
    """Catches a constructor called without the one argument it cannot default.

    Omitting a mandatory argument would otherwise surface as a ``TypeError`` from deep inside
    the builder, naming the Python method rather than the entry that called it.
    """
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(
            Systems.of(
                """  building:
    class: hisim.components.building.Building
    constructor:
      for_tabula_code:
        number_of_apartments: 2
"""
            )
        )

    message = str(raised.value)
    assert raised.value.error_id is EnergySystemErrorId.CONSTRUCTOR_ARGUMENT
    assert "building_code" in message and "building" in message


@pytest.mark.base
def test_a_config_key_that_is_no_field_is_refused_with_the_field_list() -> None:
    """Catches a misspelled override silently doing nothing at all.

    An override that names no field is the most dangerous kind of typo: the run succeeds, the
    value is ignored, and the results are the defaults the author thought they had changed.
    """
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(
            Systems.of(
                """  boiler:
    class: hisim.components.generic_boiler.GenericBoiler
    preset: condensing_gas
    config:
      seasonal_eficiency: 0.9
"""
            )
        )

    message = str(raised.value)
    assert raised.value.error_id is EnergySystemErrorId.UNKNOWN_CONFIG_FIELD
    assert "boiler" in message and "seasonal_eficiency" in message and "seasonal_efficiency" in message


@pytest.mark.base
@pytest.mark.parametrize("line", ["profile_with_washing_machine_and_dishwasher: false", "predictive_control: false", "result_dir_path: ${utsp_results}", "cars: null"])
def test_an_old_file_that_states_a_removed_household_field_is_refused_by_name(line: str) -> None:
    """Catches an old file whose line is ignored: with ``false`` for the appliances it would run, with them, and say nothing.

    Nothing read three of these fields, and the household always publishes the electricity with the washing machine and the
    dishwasher. A realized file of an earlier version states all four. The path variable of the third is gone too.
    """
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(
            Systems.of(
                f"""  household:
    class: hisim.components.lpg_household.LpgHousehold
    preset: couple_both_at_work
    config:
      {line}
"""
            )
        )

    field = line.split(":", maxsplit=1)[0]
    assert raised.value.error_id is EnergySystemErrorId.UNKNOWN_CONFIG_FIELD
    assert f"'household' sets '{field}', which is no field of LpgHouseholdConfig" in str(raised.value)
    with pytest.raises(EnergySystemFormatError, match="names no registered path variable. Valid path variables: cache, cwd, inputs"):
        PathResolver.default().resolve("${utsp_results}")


@pytest.mark.base
@pytest.mark.parametrize(
    ("component", "preset", "config_class", "field"),
    [
        ("hisim.components.building.Building", "german_single_family_home", "BuildingConfig", "weather_identity"),
        ("hisim.components.generic_pv_system.PVSystem", "rooftop", "PVSystemConfig", "weather_identity"),
        ("hisim.components.generic_car.Car", "electric", "CarConfig", "occupancy_identity"),
    ],
)
def test_an_old_file_that_states_an_identity_fact_is_refused_by_name(component: str, preset: str, config_class: str, field: str) -> None:
    """Catches an old file whose line is ignored, in its configuration or among the sources a realized file writes down.

    Recorded and realized files of earlier versions state the field for the building, the PV system and the car.
    """
    entry = f"  thing:\n    class: {component}\n    preset: {preset}\n"

    with pytest.raises(EnergySystemBindingError) as stated:
        validate_classes(Systems.of(entry + f"    config:\n      {field}: Aachen/DWD_TRY/aachen_center\n"))
    with pytest.raises(EnergySystemBindingError) as sourced:
        validate_classes(Systems.of(entry + f"    sizing_sources:\n      {field}: provider.{field}\n"))

    assert stated.value.error_id is EnergySystemErrorId.UNKNOWN_CONFIG_FIELD
    assert f"'thing' sets '{field}', which is no field of {config_class}" in str(stated.value)
    assert sourced.value.error_id.value == "EF-43"
    assert "'thing'" in str(sourced.value) and field in str(sourced.value)


@pytest.mark.base
@pytest.mark.parametrize(
    ("component", "preset", "config_class", "value"),
    [
        ("hisim.components.simple_water_storage.SimpleHotWaterStorage", "buffer", "SimpleHotWaterStorageConfig", "PARALLEL_TO_HEAT_SOURCE"),
        ("hisim.components.stratified_hot_water_storage.StratifiedHotWaterStorage", "buffer", "StratifiedHotWaterStorageConfig", "PARALLEL_TO_HEAT_SOURCE"),
        ("hisim.components.more_advanced_heat_pump.MoreAdvancedHeatPumpHPLib", "air_water", "MoreAdvancedHeatPumpHPLibConfig", "PARALLEL"),
        ("hisim.components.heat_distribution_system.HeatDistribution", "building_derived", "HeatDistributionConfig", "PARALLEL"),
    ],
    ids=["buffer", "layered_buffer", "heat_pump", "heat_distribution"],
)
def test_a_file_stating_position_hot_water_storage_in_system_is_refused_by_name(
    component: str, preset: str, config_class: str, value: str
) -> None:
    """Catches an old file whose removed storage-position setting is silently ignored instead of refused by name."""
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(
            Systems.of(
                f"""  unit:
    class: {component}
    preset: {preset}
    config:
      position_hot_water_storage_in_system: {value}
"""
            )
        )

    assert raised.value.error_id is EnergySystemErrorId.UNKNOWN_CONFIG_FIELD
    assert f"'unit' sets 'position_hot_water_storage_in_system', which is no field of {config_class}" in str(raised.value)


@pytest.mark.base
def test_an_old_household_entry_is_refused_naming_the_new_class_and_mode() -> None:
    """Catches a stored file, every one of which has a household, refused without a word on what its class is called now."""
    old = """  household:
    class: hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector
    preset: couple_both_at_work
    config:
      data_acquisition_mode: USE_LOCAL_LPG
"""
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(Systems.of(old))
    assert raised.value.error_id is EnergySystemErrorId.CLASS_NOT_IMPORTABLE
    assert "of 'household' was renamed. Write 'class: hisim.components.lpg_household.LpgHousehold'" in str(raised.value)
    assert "'data_acquisition_mode: USE_COMPUTED_PROFILE' where the entry says USE_LOCAL_LPG." in str(raised.value)


@pytest.mark.base
def test_every_renamed_class_is_gone_and_its_remedy_names_one_that_exists() -> None:
    """Catches a remedy that sends the author to a class path that does not import, or a renamed path that still does."""
    for old_path, remedy in ClassBinder.RENAMED_CLASSES.items():
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(old_path.rpartition(".")[0])
        new_module, _, new_class = remedy.split("'class: ")[1].split("'")[0].rpartition(".")
        assert hasattr(importlib.import_module(new_module), new_class), remedy


@pytest.mark.base
@pytest.mark.parametrize(
    ("old_path", "new_path"),
    [
        (
            "hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector",
            "hisim.components.lpg_household.LpgHousehold",
        ),
        (
            "hisim.components.car_driving.CarDriving",
            "hisim.components.generic_car.CarDriving",
        ),
        (
            "hisim.components.controller_l1_electrolyzer_h2.ElectrolyzerController",
            "hisim.components.generic_electrolyzer_h2.ElectrolyzerController",
        ),
    ],
)
def test_every_renamed_class_path_is_refused_with_its_remedy(old_path: str, new_path: str) -> None:
    """Catches a removed RENAMED_CLASSES entry leaving a renamed class with only a generic import error."""
    document = f"""  renamed:
    class: {old_path}
    preset: standard
"""
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(Systems.of(document))
    message = str(raised.value)
    assert raised.value.error_id is EnergySystemErrorId.CLASS_NOT_IMPORTABLE
    assert "was renamed" in message
    assert new_path in message


@pytest.mark.base
def test_broken_lazy_facade_import_error_becomes_ef10_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a lazy facade's ImportError escaping ClassBinder instead of producing EF-10."""
    import types  # pylint: disable=import-outside-toplevel

    class FailingLazyModule(types.ModuleType):
        """Stand-in lazy package whose __getattr__ fails with ImportError."""

        def __getattr__(self, name: str) -> object:
            raise ImportError(f"optional dependency missing for {name}")

    fake = FailingLazyModule("hisim.components.fake_lazy_pkg")
    monkeypatch.setattr(importlib, "import_module", lambda module_path: fake if module_path == "hisim.components.fake_lazy_pkg" else None)
    document = """  battery:
    class: hisim.components.fake_lazy_pkg.Battery
    preset: standard
"""
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(Systems.of(document))
    assert raised.value.error_id is EnergySystemErrorId.CLASS_NOT_IMPORTABLE
    assert "optional dependency missing for Battery" in str(raised.value)


@pytest.mark.base
def test_component_classes_of_skips_broken_lazy_attributes() -> None:
    """Catches a failing lazy attribute replacing an EF-10 refusal with an unhandled ImportError."""
    import types  # pylint: disable=import-outside-toplevel

    from hisim.components.generic_boiler import GenericBoiler  # pylint: disable=import-outside-toplevel

    class BrokenLazyModule(types.ModuleType):
        """Stand-in module whose __getattr__ fails on one name while resolving another."""

        def __dir__(self) -> list[str]:
            return ["Broken", "Good"]

        def __getattr__(self, name: str) -> object:
            if name == "Broken":
                raise ImportError("optional dependency missing")
            if name == "Good":
                return GenericBoiler
            raise AttributeError(name)

    fake = BrokenLazyModule("hisim.components.generic_boiler")
    assert ClassBinder._component_classes_of(fake) == ("Good",)  # pylint: disable=protected-access


@pytest.mark.base
def test_an_old_car_entry_is_refused_naming_every_field_that_moved_to_its_driving() -> None:
    """Catches an old car entry, which named its household and car itself, read as a car without a driving."""
    old = """  car:
    class: hisim.components.generic_car.Car
    preset: electric
    config:
      household_name: CHR01_Couple_both_at_Work_HH1
      car_name: Car_2_22kW_Charging_Power_avg_Speed_30_kmh
"""
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(Systems.of(old))
    assert "'household_name'" in str(raised.value)


@pytest.mark.base
def test_writing_the_component_identity_into_a_config_block_is_refused() -> None:
    """Catches a file carrying a second, contradictable spelling of a component's identity.

    The entry's key is the component's whole identity in this format; an identity in the block
    as well could disagree with it, and then two lines of the same entry would name different
    components.
    """
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(
            Systems.of(
                """  boiler:
    class: hisim.components.generic_boiler.GenericBoiler
    preset: condensing_gas
    config:
      component_id:
        name: something_else
"""
            )
        )

    assert raised.value.error_id is EnergySystemErrorId.UNKNOWN_CONFIG_FIELD
    assert "component_id" in str(raised.value)


@pytest.mark.base
def test_auto_on_a_field_without_a_law_is_refused_with_the_sizable_fields() -> None:
    """Catches an ``AUTO`` that nothing would ever fill in.

    ``AUTO`` re-opens a field for resolution, which only means something where a law can close
    it again; on any other field it would leave a sentinel object in a configuration and fail
    much later inside the component that reads it.
    """
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(
            Systems.of(
                """  boiler:
    class: hisim.components.generic_boiler.GenericBoiler
    preset: condensing_gas
    config:
      seasonal_efficiency: AUTO
"""
            )
        )

    message = str(raised.value)
    assert raised.value.error_id is EnergySystemErrorId.AUTO_ON_CONCRETE_FIELD
    assert "boiler" in message and "seasonal_efficiency" in message
    assert "maximal_thermal_power_in_watt" in message


@pytest.mark.base
def test_a_sizing_source_for_a_fact_the_class_never_reads_is_refused() -> None:
    """Catches a source line that would be accepted and then ignored.

    A ``sizing_sources`` entry answers "where does this component take that fact from", so a
    fact the class never reads makes the line unanswerable — and silently ignoring it would
    leave the author believing a number came from where the line says it did.
    """
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(
            Systems.of(
                Systems.BUILDING
                + """  boiler:
    class: hisim.components.generic_boiler.GenericBoiler
    preset: condensing_gas
    sizing_sources:
      conditioned_floor_area_in_m2: building.conditioned_floor_area_in_m2
"""
            )
        )

    message = str(raised.value)
    assert raised.value.error_id is EnergySystemErrorId.FACT_NOT_READ
    assert "boiler" in message and "conditioned_floor_area_in_m2" in message
    assert "heating_load_in_watt" in message


@pytest.mark.base
def test_a_sizing_source_for_the_runs_year_is_refused() -> None:
    """Catches a source line for a fact only the run seeds being accepted and then ignored.

    The occupancy's yearly electricity reads the run's year, which no component provides and no line can point at,
    so ``simulation_year`` is no fact the occupancy reads as far as a file is concerned, and the schema offers no key.
    """
    from hisim.components.lpg_household import LpgHouseholdConfig

    assert "simulation_year" not in facts_read_by(LpgHouseholdConfig)
    with pytest.raises(EnergySystemBindingError) as raised:
        validate_classes(
            Systems.of(
                """  weather:
    class: hisim.components.weather.Weather
    preset: aachen
  occupancy:
    class: hisim.components.lpg_household.LpgHousehold
    preset: couple_both_at_work
    sizing_sources:
      simulation_year: weather.simulation_year
"""
            )
        )

    assert raised.value.error_id is EnergySystemErrorId.FACT_NOT_READ
    assert "occupancy" in str(raised.value) and "simulation_year" in str(raised.value)


@pytest.mark.base
def test_the_facts_a_class_reads_cover_its_laws_and_its_contributions() -> None:
    """Catches a facts-read list that misses one of the two ways a class can read a fact.

    A class reads facts through its sizing laws and, separately, through the inputs its own
    fact contributions need; a source line may legitimately target either, so a list built
    from only one of them would reject a correct file.
    """
    from hisim.components.generic_boiler import GenericBoilerConfig
    from hisim.components.heat_distribution_system import HeatDistributionConfig

    assert facts_read_by(GenericBoilerConfig) == ("heating_load_in_watt", "number_of_apartments")
    assert "water_mass_flow_rate_in_kg_per_second" in facts_read_by(HeatDistributionConfig)
