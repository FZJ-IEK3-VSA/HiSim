"""Assembly parameter resolution, G9 suppression, and unstated numeric parameter refusals."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hisim.energy_system.assemblies.addresses import config_overrides
from hisim.energy_system.assemblies.parameters import select
from hisim.energy_system.assemblies.reader import AssemblyReader
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.errors import EnergySystemAssemblyError
from tests.assemblies import checks
from tests.assemblies.helpers import EMPTY_CONTRACT
from tests.assemblies.isolation import run_isolation
from tests.assemblies.partners import TestPartnerRegistry
from tests.assemblies.samples import ParameterSpace

LIBRARY = Path(__file__).resolve().parents[2] / "energy_systems" / "assemblies"


@pytest.mark.assemblies
@pytest.mark.parametrize(
    "assembly_path",
    ["heating/air_source_heat_pump", "heating/air_source_heat_pump_space_heating_only"],
)
def test_the_heat_pump_assemblies_feed_the_flow_temperature_and_the_rod_power(
    tmp_path: Path, assembly_path: str
) -> None:
    """Catches the heat-pump assemblies refusing either parameter or not feeding them into the heat pump.

    The isolation day never raises demand above the compressor's 75 °C outlet, so the rod branch is
    exercised by the component test in ``tests/test_heat_pump_backup_rod.py``; here the assembled heat pump
    must carry the overridden flow temperature and the 0 W rod rating.
    """
    resolver = AssemblyResolver([LIBRARY])
    assembly = resolver.resolve(assembly_path, "test")
    defaults = ParameterSpace(assembly.model).defaults()
    assert defaults["flow_temperature_in_celsius"] == 52.0
    assert defaults["heating_rod_power_in_watt"] == "AUTO"
    registry = TestPartnerRegistry.from_directories([LIBRARY])
    values = {
        **defaults,
        "flow_temperature_in_celsius": 35.0,
        "heating_rod_power_in_watt": 0.0,
    }
    run = run_isolation(assembly, values, registry, resolver, tmp_path / "r", f"{assembly_path} rod 0 W")
    try:
        checks.check_run(run)
        checks.check_energy_balance(run)
        heat_pump = run.members["HeatPump"]
        assert heat_pump.config.flow_temperature_in_celsius == 35.0
        assert heat_pump.backup_heating_rod.rated_electrical_power_in_watt == 0.0
    finally:
        run.release()


@pytest.mark.assemblies
@pytest.mark.parametrize(
    "assembly_path",
    ["heating/air_source_heat_pump", "heating/air_source_heat_pump_space_heating_only"],
)
@pytest.mark.parametrize("spelling", ["AUTO", "none"])
def test_the_heat_pump_assemblies_refuse_unstated_flow_temperature(
    assembly_path: str, spelling: str
) -> None:
    """Catches AUTO or none silently leaving the fixed 52 °C rating point of the flow temperature parameter."""
    resolver = AssemblyResolver([LIBRARY])
    assembly = resolver.resolve(assembly_path, "test")
    values = {**ParameterSpace(assembly.model).defaults(), "flow_temperature_in_celsius": spelling}
    with pytest.raises(EnergySystemAssemblyError, match="EF-76") as refusal:
        select(assembly.model, assembly.label, values, "import 'heating'")
    message = str(refusal.value)
    assert "flow_temperature_in_celsius" in message
    assert ("declares no sizing law" if spelling == "AUTO" else "is a fixed field") in message


@pytest.mark.assemblies
@pytest.mark.parametrize(
    "assembly_path",
    ["heating/air_source_heat_pump", "heating/air_source_heat_pump_space_heating_only"],
)
def test_the_heat_pump_assemblies_refuse_none_on_sizable_heating_rod_power(assembly_path: str) -> None:
    """Catches ``heating_rod_power_in_watt: none`` silently triggering the 9 kW AUTO sizing law."""
    resolver = AssemblyResolver([LIBRARY])
    assembly = resolver.resolve(assembly_path, "test")
    defaults = ParameterSpace(assembly.model).defaults()
    assert select(assembly.model, assembly.label, defaults, "import 'heating'").resolved[
        "heating_rod_power_in_watt"
    ] == "AUTO"
    with pytest.raises(EnergySystemAssemblyError, match="EF-76") as refusal:
        select(
            assembly.model,
            assembly.label,
            {**defaults, "heating_rod_power_in_watt": "none"},
            "import 'heating'",
        )
    message = str(refusal.value)
    assert "heating_rod_power_in_watt" in message
    assert "sized automatically when omitted (AUTO)" in message


@pytest.mark.assemblies
def test_optional_scop_parameter_accepts_none_and_refuses_auto() -> None:
    """Catches SCOP accepting AUTO (no sizing law) or rejecting none (its None default)."""
    resolver = AssemblyResolver([LIBRARY])
    assembly = resolver.resolve("heating/air_source_heat_pump", "test")
    defaults = ParameterSpace(assembly.model).defaults()
    selected = select(assembly.model, assembly.label, {**defaults, "scop_en14825_w35": "none"}, "import 'heating'")
    assert selected.resolved["scop_en14825_w35"] is None
    with pytest.raises(EnergySystemAssemblyError, match="EF-76") as refusal:
        select(assembly.model, assembly.label, {**defaults, "scop_en14825_w35": "AUTO"}, "import 'heating'")
    assert "declares no sizing law" in str(refusal.value)


@pytest.mark.assemblies
def test_heat_pump_defaults_suppress_g9_overrides_while_explicit_values_emit() -> None:
    """Catches G9 emitting config lines at defaults or dropping overridden flow temperature / 0 W rod."""
    resolver = AssemblyResolver([LIBRARY])
    assembly = resolver.resolve("heating/air_source_heat_pump", "test")
    defaults = ParameterSpace(assembly.model).defaults()
    default_sel = select(assembly.model, assembly.label, defaults, "import 'heating'")
    hp_member = default_sel.members["HeatPump"]
    assert config_overrides("HeatPump", hp_member.entry, {"$param": default_sel.resolved}, "HeatPump") == {
        "with_domestic_hot_water_preparation": True,
    }
    custom = {**defaults, "flow_temperature_in_celsius": 35.0, "heating_rod_power_in_watt": 0.0}
    custom_sel = select(assembly.model, assembly.label, custom, "import 'heating'")
    overrides = config_overrides("HeatPump", hp_member.entry, {"$param": custom_sel.resolved}, "HeatPump")
    assert overrides == {
        "with_domestic_hot_water_preparation": True,
        "flow_temperature_in_celsius": 35.0,
        "heating_rod_rated_electrical_power_in_watt": 0.0,
    }


@pytest.mark.assemblies
def test_unstated_check_ignores_unselected_variant_members() -> None:
    """Catches an unselected variant member's fixed field falsely refusing AUTO/none on another variant."""
    text = f"""\
schema_version: 6
kind: assembly
name: test/variant
parameters:
  mode: {{type: enum, values: [simple, fixed], default: simple}}
  rating_in_watt: {{type: float, unit: WATT, range: {{min: 0, max: 1000}}, default: none}}
components: {{}}
variants:
  heater_kind:
    selected_by: mode
    options:
      simple:
        when: [simple]
        components:
          Heater:
            class: tests.assemblies.mock_components.MockHeater
            preset: standard
      fixed:
        when: [fixed]
        components:
          Heater:
            class: tests.assemblies.mock_components.MockHeater
            preset: standard
            config: {{power_in_watt: {{$param: rating_in_watt}}}}
{EMPTY_CONTRACT}"""
    model, _ = AssemblyReader.read_text(text, "test/variant.assembly.yaml")
    selected = select(model, "test/variant.assembly.yaml", {"mode": "simple", "rating_in_watt": "none"}, "import 'h'")
    assert selected.variants == {"heater_kind": "simple"}
    with pytest.raises(EnergySystemAssemblyError, match="EF-76"):
        select(model, "test/variant.assembly.yaml", {"mode": "fixed", "rating_in_watt": "none"}, "import 'h'")


@pytest.mark.assemblies
def test_constructor_member_and_nested_config_refuse_unstated_numeric_parameters() -> None:
    """Catches ``none`` silently accepted on a constructor-built member or nested config path."""
    constructor_text = f"""\
schema_version: 6
kind: assembly
name: test/ctor
parameters:
  power_in_watt: {{type: float, unit: WATT, range: {{min: 0, max: 1000}}, default: 500}}
components:
  Heater:
    class: tests.assemblies.mock_components.MockHeater
    constructor: {{preset_standard: {{name: Heater}}}}
    config: {{power_in_watt: {{$param: power_in_watt}}}}
{EMPTY_CONTRACT}"""
    ctor_model, _ = AssemblyReader.read_text(constructor_text, "test/ctor.assembly.yaml")
    with pytest.raises(EnergySystemAssemblyError, match="set by constructor"):
        select(ctor_model, "test/ctor.assembly.yaml", {"power_in_watt": "none"}, "import 'h'")

    nested_text = f"""\
schema_version: 6
kind: assembly
name: test/nested
parameters:
  gain: {{type: float, unit: ANY, range: {{min: 0, max: 10}}, default: 1}}
components:
  Heater:
    class: tests.assemblies.mock_components.MockHeater
    preset: standard
    config:
      nested:
        gain: {{$param: gain}}
{EMPTY_CONTRACT}"""
    nested_model, _ = AssemblyReader.read_text(nested_text, "test/nested.assembly.yaml")
    with pytest.raises(EnergySystemAssemblyError, match="nested config value"):
        select(nested_model, "test/nested.assembly.yaml", {"gain": "AUTO"}, "import 'h'")


@pytest.mark.assemblies
@pytest.mark.parametrize(
    "points", [[], [35.0], [{"outdoor_temperature_in_celsius": 35.0}, 35.0], {"outdoor_temperature_in_celsius": 35.0}, "none stated", 35.0]
)
def test_a_records_parameter_refuses_what_is_no_list_of_mappings(points: Any) -> None:
    """The air conditioner's cooling points are a list with at least one mapping; every other value is refused by name."""
    assembly = AssemblyResolver([LIBRARY]).resolve("cooling/air_conditioner", "test")
    values = {**ParameterSpace(assembly.model).defaults(), "cooling_points": points}
    with pytest.raises(EnergySystemAssemblyError, match="is not a list of at least one mapping") as refusal:
        select(assembly.model, assembly.label, values, "import 'cooling'")
    assert "cooling_points" in str(refusal.value)


@pytest.mark.assemblies
def test_a_records_parameter_takes_its_mappings_unchanged() -> None:
    """Two rating points reach the member as they are written."""
    assembly = AssemblyResolver([LIBRARY]).resolve("cooling/air_conditioner", "test")
    points = [
        {"outdoor_temperature_in_celsius": 23.0, "capacity_in_watt": 4200.0, "efficiency": 5.45},
        {"outdoor_temperature_in_celsius": 35.0, "capacity_in_watt": 3500.0, "efficiency": 4.0},
    ]
    values = {**ParameterSpace(assembly.model).defaults(), "cooling_points": points}
    assert select(assembly.model, assembly.label, values, "import 'cooling'").resolved["cooling_points"] == points


@pytest.mark.assemblies
def test_heating_air_conditioner_accepts_auto_and_stated_rating_points() -> None:
    """heating/air_conditioner defaults to AUTO sizing and also accepts stated cooling_points, heating_points and minimum shares."""
    assembly = AssemblyResolver([LIBRARY]).resolve("heating/air_conditioner", "test")
    defaults = ParameterSpace(assembly.model).defaults()
    assert defaults["cooling_points"] == "AUTO" and defaults["heating_points"] == "AUTO"
    assert select(assembly.model, assembly.label, defaults, "import 'heating'").resolved["cooling_points"] == "AUTO"
    stated = {
        **defaults,
        "cooling_points": [{"outdoor_temperature_in_celsius": 35.0, "capacity_in_watt": 5000.0, "efficiency": 3.5}],
        "heating_points": [{"outdoor_temperature_in_celsius": 7.0, "capacity_in_watt": 5800.0, "efficiency": 3.8}],
        "minimum_cooling_power_share": 0.3,
        "minimum_heating_power_share": 0.25,
    }
    resolved = select(assembly.model, assembly.label, stated, "import 'heating'").resolved
    assert resolved["cooling_points"] == stated["cooling_points"]
    assert resolved["heating_points"] == stated["heating_points"]
    assert resolved["minimum_cooling_power_share"] == 0.3 and resolved["minimum_heating_power_share"] == 0.25
