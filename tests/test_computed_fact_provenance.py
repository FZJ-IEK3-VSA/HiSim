"""Tests for 1-step provenance of computed sizing facts in ``realized.audit.yaml``.

Covers:
- ``FactContribution`` static and callable provenance validation and resolution in
  ``hisim.config.contributions`` and ``hisim.config.engine``.
- ``BuildingConfig`` provenance for both envelope-computed and pinned heating loads,
  plus apartment count, conditioned floor area, roof area, and direct pass-through fields.
- ``realized.audit.yaml`` top-level ``computed_facts`` serialization, ``SizedField.inputs``
  backwards compatibility, empty ``computed_facts`` on re-runs, and omission of direct
  config-field pass-throughs (no self-loops).
- End-to-end completeness on the RenoVisor anchor run (gas boiler), the full RenoVisor
  mockup package (11.4 kW heat pump + external insulation + PV), and a composed house:
  every ``sized_fields`` input is either a direct config field or expands one step in
  ``computed_facts`` to real configuration fields.
"""

from __future__ import annotations

import copy
import dataclasses
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Dict, Mapping, Tuple

import pytest
import yaml

from hisim.components.building.config import BuildingConfig
from hisim.components.more_advanced_heat_pump.defrost import AirSourceDefrost
from hisim.components.weather.config import WeatherConfig
from hisim.config import (
    ComponentID,
    ConfigBase,
    ConfigSizingError,
    FactContribution,
    Sizable,
    Size,
    SizingContext,
    SizingError,
    SizingFactEngine,
    sized_field,
)
from hisim.energy_system.audit import AuditWriter, build_audit, write_audit
from hisim.energy_system.executor import BuiltEnergySystem, build_energy_system, run_energy_system
from hisim.energy_system.loader import dump_energy_system
from hisim.renovisor.apply import apply
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.request import Request
from hisim.renovisor.translate import Translator
from hisim.renovisor.whitelist import Whitelist
from hisim.simulationparameters import SimulationParameters

REPO_ROOT = Path(__file__).resolve().parent.parent
ENERGY_SYSTEMS_DIR = REPO_ROOT / "energy_systems"
MINIMAL_MOCKUP = REPO_ROOT / "roadmap" / "declarative_energy_systems" / "energy_system_mockup_minimal.yaml"
MINIMAL_PARAMS = REPO_ROOT / "simulation_parameters" / "one_day_15min_export.simulation.yaml"


class _TestConfig(ConfigBase):
    """Minimal ``ConfigBase`` subclass for in-memory provenance unit tests."""

    MAIN_CLASS = "tests.test_computed_fact_provenance.TestDouble"


def _assert_every_sized_input_traces_to_config_fields(
    built: BuiltEnergySystem,
    audit_document: Mapping[str, Any],
) -> None:
    """Assert every ``sized_fields`` input is either a direct config field or expands in ``computed_facts``.

    Also pins ``SizedField.inputs`` to the strict ``[[source, value], ...]`` shape and checks
    that ``computed_facts`` contains no self-referential ``X -> [[X, ...]]`` single-input entry.
    """
    assert "computed_facts" in audit_document
    computed_facts: Mapping[str, Any] = audit_document["computed_facts"]
    assert isinstance(computed_facts, Mapping)

    checked_inputs = 0
    for component_name, component_audit in audit_document["components"].items():
        component_config = built.configured.config_of(component_name)
        component_fields = {field.name for field in dataclasses.fields(component_config)}
        for sized in component_audit["sized_fields"]:
            raw_inputs = sized["inputs"]
            assert isinstance(raw_inputs, list)
            for item in raw_inputs:
                assert isinstance(item, list) and len(item) == 2, (
                    f"{component_name}.{sized['field']} input must be [source, value], got {item!r}"
                )
                source, _value = item
                assert isinstance(source, str) and "." in source
                checked_inputs += 1
                if source.startswith("self."):
                    sibling = source.removeprefix("self.")
                    assert sibling in component_fields, (
                        f"{component_name}.{sized['field']} references unknown sibling field '{sibling}'"
                    )
                    assert source not in computed_facts
                    continue

                producer, fact = source.split(".", 1)
                producer_config = built.configured.config_of(producer)
                producer_fields = {field.name for field in dataclasses.fields(producer_config)}

                if source in computed_facts:
                    deps = computed_facts[source]
                    assert isinstance(deps, list)
                    if len(deps) == 1:
                        assert deps[0][0] != source, (
                            f"computed_facts[{source!r}] must not be a self-loop"
                        )
                    for dep in deps:
                        assert isinstance(dep, list) and len(dep) == 2
                        dep_source, _dep_value = dep
                        assert isinstance(dep_source, str) and "." in dep_source
                        dep_owner, dep_field = dep_source.split(".", 1)
                        if dep_owner == SizingFactEngine.SEED_PROVIDER:
                            assert dep_field in {
                                f.name for f in dataclasses.fields(SizingContext)
                            }
                        else:
                            owner_config = built.configured.config_of(dep_owner)
                            owner_fields = {f.name for f in dataclasses.fields(owner_config)}
                            assert dep_field in owner_fields, (
                                f"computed_facts[{source!r}] names unknown config field '{dep_source}'"
                            )
                else:
                    assert fact in producer_fields, (
                        f"{component_name}.{sized['field']} input '{source}' is neither a direct config "
                        f"field of '{producer}' nor listed in computed_facts"
                    )
    assert checked_inputs > 0, "expected at least one sized_fields input to verify"


def _build_renovisor_system(document: Mapping[str, Any], tmp_path: Path, stem: str) -> BuiltEnergySystem:
    """Translate one RenoVisor request document and build its energy system without running a simulation."""
    whitelist = Whitelist.load()
    request = Request.parse(copy.deepcopy(dict(document)))
    applied = apply(request, request.measures, whitelist)
    translated = Translator(ENERGY_SYSTEMS_DIR, whitelist).translate(request, applied)
    es_path = tmp_path / f"{stem}.energy_system.yaml"
    es_path.write_text(dump_energy_system(translated.model), encoding="utf-8")
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    params.result_directory = str(tmp_path / f"{stem}_results")
    return build_energy_system(es_path, params)


# ------------------------------------------------------------------ unit tests: FactContribution & engine


@pytest.mark.base
def test_static_provenance_rejects_mismatched_keys_and_bad_shapes() -> None:
    """Static provenance validation fails loudly on missing/extra fact keys or non-tuple values."""
    with pytest.raises(SizingError, match="must cover every declared fact"):
        FactContribution(
            facts=("heating_load_in_watt", "roof_area_in_m2"),
            compute=lambda cfg, ctx: {},
            provenance={"heating_load_in_watt": ("a",)},
        )

    with pytest.raises(SizingError, match="must cover every declared fact"):
        FactContribution(
            facts=("heating_load_in_watt",),
            compute=lambda cfg, ctx: {},
            provenance={"heating_load_in_watt": ("a",), "roof_area_in_m2": ("b",)},
        )

    with pytest.raises(SizingError, match="tuple of non-empty field-name strings"):
        FactContribution(
            facts=("heating_load_in_watt",),
            compute=lambda cfg, ctx: {},
            provenance={"heating_load_in_watt": "building_code"},  # type: ignore[dict-item]
        )


@pytest.mark.base
def test_with_provenance_derives_facts_and_records_qualified_inputs() -> None:
    """``FactContribution.with_provenance`` sets ``facts`` in order and qualifies config fields."""

    @dataclass
    class _Producer(_TestConfig):
        component_id: ComponentID
        rated_power_w: float
        SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
            FactContribution.with_provenance(
                {
                    "maximal_thermal_power_in_watt": ("rated_power_w",),
                    "generator_design_supply_class": (),
                },
                compute=lambda cfg, _ctx: {
                    "maximal_thermal_power_in_watt": cfg.rated_power_w,
                    "generator_design_supply_class": None,
                },
            ),
        )

    @dataclass
    class _Consumer(_TestConfig):
        component_id: ComponentID
        power_w: Sizable[float] = sized_field(rule=Size.MAXIMAL_THERMAL_POWER_IN_WATT)

    engine = SizingFactEngine()
    engine.resolve_all([_Producer(ComponentID("Gen"), rated_power_w=9500.0), _Consumer(ComponentID("Ctrl"))])
    contributed = {
        (rec.producer, rec.fact): rec
        for sweep in engine.report.sweeps
        for rec in sweep.contributed
    }
    assert contributed[("Gen", "maximal_thermal_power_in_watt")].inputs == (("Gen.rated_power_w", 9500.0),)
    assert contributed[("Gen", "generator_design_supply_class")].inputs == ()


@pytest.mark.base
def test_static_provenance_rejects_unknown_config_field_at_resolution() -> None:
    """A static provenance entry naming a nonexistent config field fails loudly with ``SizingError``."""

    @dataclass
    class _BadProducer(_TestConfig):
        component_id: ComponentID
        rated_power_w: float
        SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
            FactContribution.with_provenance(
                {"maximal_thermal_power_in_watt": ("nonexistent_field",)},
                compute=lambda cfg, _ctx: {"maximal_thermal_power_in_watt": cfg.rated_power_w},
            ),
        )

    engine = SizingFactEngine()
    with pytest.raises(SizingError, match="unknown field 'nonexistent_field'"):
        engine.resolve_all([_BadProducer(ComponentID("Gen"), rated_power_w=5000.0)])


@pytest.mark.base
def test_callable_provenance_qualifies_own_fields_and_reads_and_validates_errors() -> None:
    """Callable provenance qualifies own fields and ``reads`` facts, and refuses bad returns."""

    @dataclass
    class _DynamicProducer(_TestConfig):
        component_id: ComponentID
        profile_name: str
        SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
            FactContribution(
                facts=("household_electricity_consumption_in_kwh_per_year",),
                reads=("simulation_year",),
                compute=lambda cfg, ctx: {
                    "household_electricity_consumption_in_kwh_per_year": float(ctx.one("simulation_year"))
                },
                provenance=lambda cfg, ctx: {
                    "household_electricity_consumption_in_kwh_per_year": (
                        ("profile_name", cfg.profile_name),
                        ("simulation_year", int(ctx.one("simulation_year"))),
                    )
                },
            ),
        )

    engine = SizingFactEngine(seed=SizingContext(simulation_year=2024))
    engine.resolve_all([_DynamicProducer(ComponentID("Occ"), profile_name="CHR01")])
    rec = engine.report.sweeps[0].contributed[0]
    assert rec.inputs == (("Occ.profile_name", "CHR01"), ("<seed>.simulation_year", 2024))

    @dataclass
    class _MismatchProducer(_TestConfig):
        component_id: ComponentID
        SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
            FactContribution(
                facts=("roof_area_in_m2",),
                compute=lambda _cfg, _ctx: {"roof_area_in_m2": 50.0},
                provenance=lambda _cfg, _ctx: {},
            ),
        )

    with pytest.raises(SizingError, match="computed provenance for"):
        SizingFactEngine().resolve_all([_MismatchProducer(ComponentID("B"))])

    @dataclass
    class _CrashingProducer(_TestConfig):
        component_id: ComponentID
        SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
            FactContribution(
                facts=("roof_area_in_m2",),
                compute=lambda _cfg, _ctx: {"roof_area_in_m2": 50.0},
                provenance=lambda _cfg, _ctx: (_ for _ in ()).throw(RuntimeError("boom")),
            ),
        )

    with pytest.raises(ConfigSizingError, match="failed to compute provenance"):
        SizingFactEngine().resolve_all([_CrashingProducer(ComponentID("B"))])


@pytest.mark.base
def test_legacy_contribution_without_provenance_records_none_inputs() -> None:
    """An anonymous fixture contribution without ``provenance`` continues to resolve cleanly."""

    @dataclass
    class _LegacyProducer(_TestConfig):
        component_id: ComponentID
        SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
            FactContribution(facts=("roof_area_in_m2",), compute=lambda _cfg, _ctx: {"roof_area_in_m2": 42.0}),
        )

    engine = SizingFactEngine()
    engine.resolve_all([_LegacyProducer(ComponentID("Legacy"))])
    assert engine.report.sweeps[0].contributed[0].inputs is None


# ------------------------------------------------------------------ unit tests: BuildingConfig provenance


@pytest.mark.base
def test_building_heating_load_provenance_lists_envelope_fields_with_null_fallbacks() -> None:
    """Envelope-computed ``Building.heating_load_in_watt`` names all envelope fields and nulls for TABULA fallbacks."""
    weather = WeatherConfig.preset_aachen("Weather")
    building = BuildingConfig.for_tabula_code(
        "Building",
        building_code="DE.N.SFH.05.Gen.ReEx.001.002",
        absolute_conditioned_floor_area_in_m2=140.0,
    )
    building.facade_u_value_in_watt_per_m2_per_kelvin = 0.28
    building.facade_area_in_m2 = 140.0

    engine = SizingFactEngine()
    _resolved_weather, resolved_building = engine.resolve_all([weather, building])
    contributed = {
        (rec.producer, rec.fact): rec.inputs
        for sweep in engine.report.sweeps
        for rec in sweep.contributed
    }

    hl_inputs = dict(contributed[("Building", "heating_load_in_watt")] or ())
    assert hl_inputs["Building.building_code"] == "DE.N.SFH.05.Gen.ReEx.001.002"
    assert hl_inputs["Building.absolute_conditioned_floor_area_in_m2"] == 140.0
    assert hl_inputs["Building.total_base_area_in_m2"] is None
    assert hl_inputs["Building.facade_u_value_in_watt_per_m2_per_kelvin"] == 0.28
    assert hl_inputs["Building.facade_area_in_m2"] == 140.0
    assert hl_inputs["Building.roof_u_value_in_watt_per_m2_per_kelvin"] is None
    assert hl_inputs["Building.roof_area_in_m2"] is None
    assert hl_inputs["Building.heating_reference_temperature_in_celsius"] == weather.heating_reference_temperature_in_celsius

    assert contributed[("Building", "technical_room_location")] == (
        ("Building.technical_room_location", resolved_building.technical_room_location),
    )


@pytest.mark.base
def test_building_heating_load_provenance_when_max_demand_is_pinned() -> None:
    """When ``max_thermal_building_demand_in_watt`` is pinned, it is the sole provenance input."""
    weather = WeatherConfig.preset_aachen("Weather")
    building = BuildingConfig.preset_german_single_family_home("Building")
    building.max_thermal_building_demand_in_watt = 9876.5

    engine = SizingFactEngine()
    engine.resolve_all([weather, building])
    contributed = {
        (rec.producer, rec.fact): rec.inputs
        for sweep in engine.report.sweeps
        for rec in sweep.contributed
    }
    assert contributed[("Building", "heating_load_in_watt")] == (
        ("Building.max_thermal_building_demand_in_watt", 9876.5),
    )


# ------------------------------------------------------------------ audit & end-to-end tests


@pytest.mark.base
def test_minimal_audit_emits_computed_facts_and_rerun_leaves_it_empty(tmp_path: Path) -> None:
    """``realized.audit.yaml`` writes ``computed_facts``, keeps ``SizedField.inputs`` intact, and clears it on re-run."""
    first_dir = tmp_path / "run1"
    run_energy_system(MINIMAL_MOCKUP, MINIMAL_PARAMS, result_directory=str(first_dir))
    first_audit = yaml.safe_load((first_dir / AuditWriter.AUDIT_FILENAME).read_text(encoding="utf-8"))

    assert "computed_facts" in first_audit
    computed = first_audit["computed_facts"]
    assert "building.heating_load_in_watt" in computed
    hl_map = dict(computed["building.heating_load_in_watt"])
    assert "building.building_code" in hl_map
    assert "building.heating_reference_temperature_in_celsius" in hl_map
    # Direct config-field pass-throughs are omitted (no self-loops).
    assert "weather.heating_reference_temperature_in_celsius" not in computed
    assert "building.technical_room_location" not in computed
    assert "boiler.maximal_thermal_power_in_watt" not in computed

    # Re-run sizes nothing, so computed_facts is empty.
    second_dir = tmp_path / "run2"
    run_energy_system(
        first_dir / "realized.energy_system.yaml",
        MINIMAL_PARAMS,
        result_directory=str(second_dir),
        rerun=True,
    )
    second_audit = yaml.safe_load((second_dir / AuditWriter.AUDIT_FILENAME).read_text(encoding="utf-8"))
    assert second_audit["computed_facts"] == {}


@pytest.mark.base
def test_renovisor_anchor_every_sized_input_is_config_field_or_in_computed_facts(tmp_path: Path) -> None:
    """Every ``sized_fields`` input of the RenoVisor anchor run is a config field or expands in ``computed_facts``."""
    anchor = copy.deepcopy(ContractFiles.request_mockup())
    anchor["package"]["measures"] = []
    built = _build_renovisor_system(anchor, tmp_path, "anchor")
    audit_path, _wire_path = write_audit(built, str(tmp_path / "anchor_audit"))
    audit_doc = yaml.safe_load(Path(audit_path).read_text(encoding="utf-8"))

    _assert_every_sized_input_traces_to_config_fields(built, audit_doc)

    computed = audit_doc["computed_facts"]
    hl_map = dict(computed["Building.heating_load_in_watt"])
    assert hl_map["Building.facade_u_value_in_watt_per_m2_per_kelvin"] == pytest.approx(1.78)
    assert hl_map["Building.facade_area_in_m2"] == pytest.approx(140.0)
    assert hl_map["Building.roof_u_value_in_watt_per_m2_per_kelvin"] == pytest.approx(0.4)
    assert hl_map["Building.roof_area_in_m2"] is None
    assert hl_map["Building.heating_reference_temperature_in_celsius"] == pytest.approx(-3.0)
    assert "HeatDistributionController.water_mass_flow_rate_in_kg_per_second" in computed
    # Direct pass-through fields are not duplicated in computed_facts.
    assert "Weather.heating_reference_temperature_in_celsius" not in computed
    assert "RoomThermostat.set_heating_temperature_in_celsius" not in computed
    assert "Building.technical_room_location" not in computed


@pytest.mark.base
def test_renovisor_mockup_heat_pump_traces_back_to_building_u_values(tmp_path: Path) -> None:
    """Follows ``heating-HeatPump`` (~12.6 kW with defrost margin) <- ``Building.heating_load_in_watt`` <- U-values & design temp."""
    mockup = copy.deepcopy(ContractFiles.request_mockup())
    built = _build_renovisor_system(mockup, tmp_path, "mockup")
    audit_path, _wire_path = write_audit(built, str(tmp_path / "mockup_audit"))
    audit_doc = yaml.safe_load(Path(audit_path).read_text(encoding="utf-8"))

    _assert_every_sized_input_traces_to_config_fields(built, audit_doc)

    hp_sized = {
        entry["field"]: entry
        for entry in audit_doc["components"]["heating-HeatPump"]["sized_fields"]
    }
    hp_power = hp_sized["set_thermal_output_power_in_watt"]
    expected_margin = AirSourceDefrost.defrost_sizing_margin(
        group_id=1,
        heating_reference_temperature_in_celsius=-3.0,
        flow_temperature_in_celsius=45.0,
    )
    assert hp_power["value"] == pytest.approx(11438.84 * expected_margin, rel=1e-3)
    hp_inputs = dict(hp_power["inputs"])
    assert hp_inputs["Building.heating_load_in_watt"] == pytest.approx(11438.84, rel=1e-3)
    assert hp_inputs["self.group_id"] == 1
    assert hp_inputs["self.heating_reference_temperature_in_celsius"] == pytest.approx(-3.0)
    assert hp_inputs["self.flow_temperature_in_celsius"] == pytest.approx(45.0)

    # Follow one step further through computed_facts to the building's U-values and design temperature.
    computed = audit_doc["computed_facts"]
    hl_inputs = dict(computed["Building.heating_load_in_watt"])
    assert hl_inputs["Building.facade_u_value_in_watt_per_m2_per_kelvin"] < 0.3
    assert hl_inputs["Building.roof_u_value_in_watt_per_m2_per_kelvin"] == pytest.approx(0.4)
    assert hl_inputs["Building.window_u_value_in_watt_per_m2_per_kelvin"] == pytest.approx(3.7)
    assert hl_inputs["Building.heating_reference_temperature_in_celsius"] == pytest.approx(-3.0)

    # Also verify downstream hops: buffer -> heat pump power -> heat pump field, and controller -> buffer capacity -> volume.
    assert computed["heating-HeatPump.maximal_thermal_power_in_watt"] == [
        ["heating-HeatPump.set_thermal_output_power_in_watt", hp_power["value"]]
    ]
    assert computed["heating-Buffer.storage_heat_capacity_in_joule_per_kelvin"][0][0] == (
        "heating-Buffer.volume_heating_water_storage_in_liter"
    )


@pytest.mark.base
def test_composed_heatpump_house_traces_every_sized_input_including_class_constant(tmp_path: Path) -> None:
    """A composed heat-pump house traces every sized input, including class constants and on-demand household electricity."""
    composed_source = (ENERGY_SYSTEMS_DIR / "household_heatpump_building_sizer.composed.energy_system.yaml").read_text(
        encoding="utf-8"
    )
    assert "USE_COMPUTED_PROFILE" in composed_source
    composed_copy = tmp_path / "composed_hp_predefined.energy_system.yaml"
    composed_copy.write_text(
        composed_source.replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"),
        encoding="utf-8",
    )
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    params.result_directory = str(tmp_path / "composed_results")
    built = build_energy_system(composed_copy, params)
    audit_doc = build_audit(built).to_document()

    _assert_every_sized_input_traces_to_config_fields(built, audit_doc)

    # Class-constant facts read by sizing laws appear explicitly as [] in computed_facts.
    constant_entries = {
        key: value
        for key, value in audit_doc["computed_facts"].items()
        if key.endswith(".generator_design_supply_class")
    }
    assert constant_entries and all(value == [] for value in constant_entries.values())

    # On-demand household electricity fact (read by battery sizing) traces to profile fields + simulation_year.
    elec_entries = {
        key: dict(value)
        for key, value in audit_doc["computed_facts"].items()
        if key.endswith(".household_electricity_consumption_in_kwh_per_year")
    }
    assert elec_entries
    elec_inputs = next(iter(elec_entries.values()))
    assert elec_inputs["<seed>.simulation_year"] == 2021
    assert any(k.endswith(".data_acquisition_mode") for k in elec_inputs)

    # PV peak power traces to the PV system's power_in_watt field, and Building.roof_area_in_m2 is traced.
    assert "Building.roof_area_in_m2" in audit_doc["computed_facts"]
    assert any(k.endswith(".pv_peak_power_in_watt") for k in audit_doc["computed_facts"])
