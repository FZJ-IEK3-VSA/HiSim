"""The audit's ``computed_facts``: what a number that one component computed for another was computed from.

That every component names exactly the fields its computation uses is checked in ``tests/test_contribution_inputs.py``.
These tests check how the names become ``(source, value)`` pairs, and that every input of every sized field of a
RenoVisor house and of a composed heat-pump house leads back to configuration fields.
"""

from __future__ import annotations

import copy
import dataclasses
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Mapping, Tuple

import pytest
import yaml

from hisim.components.more_advanced_heat_pump.defrost import AirSourceDefrost
from hisim.config import ComponentID, ConfigBase, FactContribution, SizingContext, SizingError, SizingFactEngine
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


@dataclass
class _Producer(ConfigBase):
    """A configuration whose contribution reads a field, a fact of the run and a constant."""

    MAIN_CLASS = "tests.test_computed_fact_provenance.TestDouble"

    component_id: ComponentID
    profile_name: str
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
        FactContribution(
            facts=("household_electricity_consumption_in_kwh_per_year", "generator_design_supply_class"),
            reads=("simulation_year",),
            compute=lambda _config, ctx: {
                "household_electricity_consumption_in_kwh_per_year": float(ctx.one("simulation_year")),
                "generator_design_supply_class": None,
            },
            provenance={
                "household_electricity_consumption_in_kwh_per_year": ("profile_name", "simulation_year"),
                "generator_design_supply_class": (),
            },
        ),
        FactContribution(facts=("roof_area_in_m2",), compute=lambda _config, _ctx: {"roof_area_in_m2": 42.0}),
    )


def _assert_every_sized_input_traces_to_config_fields(built: BuiltEnergySystem, audit_document: Mapping[str, Any]) -> None:
    """Assert that every input of a sized field is a configuration field or has an entry in ``computed_facts``.

    The inputs of such an entry are fields of the component that computed the fact, or facts of the run, and no entry
    stands there that no sized field read.
    """
    computed_facts: Mapping[str, Any] = audit_document["computed_facts"]
    read = {
        source
        for component in audit_document["components"].values()
        for sized in component["sized_fields"]
        for source, _value in sized["inputs"]
        if not source.startswith("self.")
    }
    assert read and set(computed_facts) <= read
    for source in read:
        producer, _dot, fact = source.partition(".")
        if source in computed_facts:
            assert {name.partition(".")[0] for name, _value in computed_facts[source]} <= {producer, SizingFactEngine.SEED_PROVIDER}
        else:
            fields = {field.name for field in dataclasses.fields(built.configured.config_of(producer))}
            assert fact in fields, f"{source} is neither a configuration field nor in computed_facts"


def _build_renovisor_system(document: Mapping[str, Any], tmp_path: Path, stem: str) -> BuiltEnergySystem:
    """Translate one RenoVisor request document and build its energy system without running a simulation."""
    whitelist = Whitelist.load()
    request = Request.parse(copy.deepcopy(dict(document)))
    applied = apply(request, request.measures, whitelist)
    translated = Translator(whitelist).translate(request, applied)
    es_path = tmp_path / f"{stem}.energy_system.yaml"
    es_path.write_text(dump_energy_system(translated.model), encoding="utf-8")
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    params.result_directory = str(tmp_path / f"{stem}_results")
    return build_energy_system(es_path, params)


@pytest.mark.base
def test_declared_inputs_are_recorded_with_their_source_and_value() -> None:
    """A field is named after its configuration and a read fact after its provider; a constant has no inputs."""
    engine = SizingFactEngine(seed=SizingContext(simulation_year=2024))
    engine.resolve_all([_Producer(ComponentID("Occupancy"), profile_name="CHR01")])
    inputs = {record.fact: record.inputs for sweep in engine.report.sweeps for record in sweep.contributed}
    assert inputs == {
        "household_electricity_consumption_in_kwh_per_year": (("Occupancy.profile_name", "CHR01"), ("<seed>.simulation_year", 2024)),
        "generator_design_supply_class": (),
        "roof_area_in_m2": None,
    }


@pytest.mark.base
@pytest.mark.parametrize(
    "provenance, message",
    [({}, "declares provenance for"), ({"roof_area_in_m2": ("no_field",)}, "declares 'no_field' as an input of 'roof_area_in_m2'")],
)
def test_a_declaration_that_misses_a_fact_or_names_no_field_is_refused(provenance: Mapping[str, Tuple[str, ...]], message: str) -> None:
    """The declaration covers every fact and names only fields of the configuration and facts the contribution reads."""
    contribution = FactContribution(facts=("roof_area_in_m2",), compute=lambda _config, _ctx: {}, provenance=provenance)
    with pytest.raises(SizingError, match=message):
        contribution.resolve_provenance("Roof", _Producer(ComponentID("Roof"), profile_name=""), SizingContext(), {})


@pytest.mark.base
def test_minimal_audit_emits_computed_facts_and_rerun_leaves_it_empty(tmp_path: Path) -> None:
    """The audit file has ``computed_facts`` without the facts that are plain fields, and none after a re-run, which sizes nothing."""
    first_dir = tmp_path / "run1"
    run_energy_system(MINIMAL_MOCKUP, MINIMAL_PARAMS, result_directory=str(first_dir))
    first_audit = yaml.safe_load((first_dir / AuditWriter.AUDIT_FILENAME).read_text(encoding="utf-8"))

    computed = first_audit["computed_facts"]
    assert dict(computed["building.heating_load_in_watt"])["building.heating_reference_temperature_in_celsius"] == -7.0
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
    # the wall's 1.78 W/(m2 K) with the package's external insulation
    assert hl_inputs["Building.facade_u_value_in_watt_per_m2_per_kelvin"] == pytest.approx(0.2537, abs=1e-4)
    assert hl_inputs["Building.roof_u_value_in_watt_per_m2_per_kelvin"] == pytest.approx(0.4)
    assert hl_inputs["Building.window_u_value_in_watt_per_m2_per_kelvin"] == pytest.approx(3.7)
    assert hl_inputs["Building.heating_reference_temperature_in_celsius"] == pytest.approx(-3.0)

    # Also verify downstream hops: buffer -> heat pump power -> heat pump field, and controller -> buffer capacity -> volume.
    assert computed["heating-HeatPump.maximal_thermal_power_in_watt"] == [
        ["heating-HeatPump.set_thermal_output_power_in_watt", hp_power["value"]]
    ]
    volume_in_liter = built.configured.config_of("heating-Buffer").volume_heating_water_storage_in_liter
    assert computed["heating-Buffer.storage_heat_capacity_in_joule_per_kelvin"] == [
        ["heating-Buffer.volume_heating_water_storage_in_liter", volume_in_liter]
    ]


@pytest.mark.base
def test_composed_heatpump_house_traces_every_sized_input_including_class_constant(tmp_path: Path) -> None:
    """A composed heat-pump house with a shipped load profile traces every sized input, the household's electricity too."""
    source = (ENERGY_SYSTEMS_DIR / "household_heatpump_building_sizer.composed.energy_system.yaml").read_text(encoding="utf-8")
    composed = tmp_path / "composed_hp_predefined.energy_system.yaml"
    composed.write_text(source.replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"), encoding="utf-8")
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    params.result_directory = str(tmp_path / "composed_results")
    built = build_energy_system(composed, params)
    audit_doc = build_audit(built).to_document()

    _assert_every_sized_input_traces_to_config_fields(built, audit_doc)

    computed = audit_doc["computed_facts"]
    assert computed["heating-HeatPump.generator_design_supply_class"] == []
    assert computed["Household.household_electricity_consumption_in_kwh_per_year"] == [
        ["Household.data_acquisition_mode", "USE_PREDEFINED_PROFILE"],
        ["Household.name_of_predefined_loadprofile", "CHR01 Couple both at Work"],
        ["Household.predefined_loadprofile_filepaths", None],
        ["<seed>.simulation_year", 2021],
    ]
