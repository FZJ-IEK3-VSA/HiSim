"""A house without photovoltaics imports no ``pv``; the battery's PV fact is optional while its sizes are stated (D36)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from hisim.cli import main
from hisim.cli_exit import ExitCodes
from hisim.energy_system.errors import EnergySystemAssemblyError
from hisim.energy_system.model import AggregatorFeed
from tests.assemblies.helpers import Real, build_text, expand_text, imports, site


def gas_house_without_pv(battery_parameters: Dict[str, Any]) -> str:
    """The gas composed file without its ``pv`` import, with the given battery instance parameters."""
    document: Dict[str, Any] = yaml.safe_load(Real.GAS_HOUSE.read_text(encoding="utf-8"))
    document["imports"]["battery"]["instances"]["battery"] = dict(battery_parameters)
    del document["imports"]["pv"]
    return str(yaml.safe_dump(document, sort_keys=False))


@pytest.mark.assemblies
def test_a_composed_house_without_pv_and_a_stated_battery_expands_builds_wires_and_runs(tmp_path: Path) -> None:
    """A no-pv composed file beside a stated battery builds, wires its heat and runs a day with a closing balance."""
    text = gas_house_without_pv({"capacity_in_kwh": 10, "power_in_watt": 5000})
    flat, record = expand_text(text)
    assert "pv-PVSystem" not in flat.components
    battery = flat.components["battery-battery-Battery"]
    assert battery.config == {
        "custom_battery_capacity_generic_in_kilowatt_hour": 10,
        "custom_pv_inverter_power_generic_in_watt": 5000,
    }
    assert "pv_peak_power_in_watt" not in battery.sizing_sources
    assert "household_electricity_consumption_in_kwh_per_year" not in battery.sizing_sources
    (pv_port,) = [port for port in record.instance("battery", "battery").ports if port.port == "pv_peak_power"]
    assert (pv_port.state, pv_port.decision, pv_port.lowered_to) == ("inactive", "inactive", ())
    (household_port,) = [
        port for port in record.instance("battery", "battery").ports if port.port == "household_electricity"
    ]
    assert (household_port.state, household_port.decision, household_port.lowered_to) == ("inactive", "inactive", ())

    built = build_text(text, tmp_path / "build")
    heat = [item for item in built.model.components["Building"].inputs if isinstance(item, AggregatorFeed)]
    assert [(item.source, item.output) for item in heat] == [
        ("heating-Buffer", "HeatToHeatedZoneInWatt"),
        ("dhw-DHWStorage", "HeatToHeatedZoneInWatt"),
        ("battery-battery-Battery", "HeatToHeatedZoneInWatt"),
    ]
    wired = {(wire.source_name, wire.target_name, wire.source_output) for wire in built.wired.wires}
    assert ("battery-battery-Battery", "Building", "HeatToHeatedZoneInWatt") in wired

    house = tmp_path / "no_pv.energy_system.yaml"
    house.write_text(text, encoding="utf-8")
    result = tmp_path / "run"
    assert main(["energy-system", "run", str(house), str(Real.PARAMETERS), "--result-dir", str(result)]) == ExitCodes.OK
    assert json.loads((result / "balance_report.json").read_text(encoding="utf-8"))["verdict"] == "closes"


@pytest.mark.assemblies
def test_a_composed_house_without_pv_and_an_auto_battery_is_refused_by_name() -> None:
    """A no-pv composed file whose battery leaves both sizes AUTO is refused at expansion by the fact port's name."""
    with pytest.raises(EnergySystemAssemblyError, match="EF-7A") as refusal:
        expand_text(gas_house_without_pv({}))
    message = str(refusal.value)
    for name in ("import 'battery'", "pv_peak_power", "pv_peak_power_in_watt", "finds none"):
        assert name in message, f"{name!r} is not in: {message}"


def site_without_occupancy(battery_parameters: Dict[str, Any]) -> str:
    """A site with Weather, PV, battery, EMS and grid, and no occupancy provider."""
    pv = "pv: {assembly: pv/array, parameters: {power_in_watt: 10000, inverter_location: OUTDOORS}}"
    params = dict(battery_parameters)
    params.setdefault("location", "OUTDOORS")
    battery = f"battery: {{assembly: storage/battery, parameters: {json.dumps(params)}}}"
    return site(Real.WEATHER) + imports(pv, battery, Real.CONTROL, Real.GRID)


@pytest.mark.assemblies
def test_a_site_without_occupancy_expands_with_a_stated_battery_and_refuses_auto() -> None:
    """D36 symmetry: a stated battery needs no occupancy fact provider, while an AUTO battery is refused by port name."""
    flat, record = expand_text(site_without_occupancy({"capacity_in_kwh": 10, "power_in_watt": 5000}))
    battery = flat.components["battery-Battery"]
    assert battery.config == {
        "custom_battery_capacity_generic_in_kilowatt_hour": 10,
        "custom_pv_inverter_power_generic_in_watt": 5000,
        "installation_location": "OUTDOORS",
    }
    assert "household_electricity_consumption_in_kwh_per_year" not in battery.sizing_sources
    (household_port,) = [port for port in record.instance("battery").ports if port.port == "household_electricity"]
    assert (household_port.state, household_port.decision, household_port.lowered_to) == ("inactive", "inactive", ())

    with pytest.raises(EnergySystemAssemblyError, match="EF-7A") as refusal:
        expand_text(site_without_occupancy({}))
    message = str(refusal.value)
    for name in (
        "import 'battery'",
        "household_electricity",
        "household_electricity_consumption_in_kwh_per_year",
        "has no partner",
    ):
        assert name in message, f"{name!r} is not in: {message}"
