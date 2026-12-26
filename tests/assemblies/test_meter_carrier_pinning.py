"""Tests that a fuel meter reads its fuel from the device bound to it, in files with one burner and with several."""

from pathlib import Path
from typing import Any, ClassVar, Dict, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.classes import validate_classes
from hisim.energy_system.configure import configure_energy_system
from hisim.energy_system.errors import EnergySystemImportsError
from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.model import EnergySystemFile

pytestmark = pytest.mark.assemblies


class Burners:
    """Small files of one or two burners with their fuel supplies, and the houses of energy_systems/."""

    DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parents[2] / "energy_systems"

    #: A burner of the site: its name, its preset and the fuel its port names.
    BURNER: ClassVar[str] = """
  {name}:
    class: hisim.components.generic_boiler.GenericBoiler
    preset: {preset}
    ports:
      fuel: {{carrier: {carrier}, outputs: [EnergyDemandSh]}}"""

    #: The facts a gas meter and an oil, pellet or heat meter read.
    GAS_FACTS: ClassVar[Tuple[str, ...]] = ("energy_carrier",)
    FUEL_FACTS: ClassVar[Tuple[str, ...]] = ("energy_carrier", "heating_value_of_fuel_in_kwh_per_liter", "fuel_density_in_kg_per_m3")

    @classmethod
    def text(cls, burners: Dict[str, Tuple[str, str]], supplies: Dict[str, str]) -> str:
        """Return a file with these burners, by name their preset and carrier, and these supplies, by import their assembly."""
        components = "".join(cls.BURNER.format(name=name, preset=preset, carrier=carrier) for name, (preset, carrier) in burners.items())
        imports = "".join(f"\n  {name}: {{assembly: {assembly}}}" for name, assembly in supplies.items())
        return f"schema_version: 6\nname: burners\nsetup_kind: demo\ndescription: Burners.\ncomponents:{components}\nimports:{imports}\n"

    @staticmethod
    def expanded(text: Any) -> EnergySystemFile:
        """Return a file, by its text or its path, with its imports replaced by their components."""
        return expand_imports(load_energy_system(text), AssemblyResolver.default())[0]

    @staticmethod
    def sources_of(model: EnergySystemFile, meter: str) -> Dict[str, Any]:
        """Return the component a meter reads each fact from, as far as the file states one."""
        return {fact: getattr(source, "component", source) for fact, source in model.components[meter].sizing_sources.items()}

    @staticmethod
    def config_of(model: EnergySystemFile, component: str) -> Any:
        """Return the sized configuration of one component."""
        return configure_energy_system(model, bindings=validate_classes(model)).config_of(component)


@pytest.mark.parametrize(
    ("house", "meter"),
    [
        ("gas", "gas-GasMeter"),
        ("oil", "oil-FuelMeter"),
        ("pellets", "pellets-FuelMeter"),
        ("wood_chips", "wood_chips-FuelMeter"),
        ("hydrogen_boiler", "hydrogen-GasMeter"),
        ("district_heating", "district_heat-FuelMeter"),
    ],
)
def test_a_house_with_one_heat_generator_states_no_source(house: str, meter: str) -> None:
    """Catches a line that adds nothing, in the files the golden references are computed from."""
    model = Burners.expanded(Burners.DIRECTORY / f"household_{house}_building_sizer.composed.energy_system.yaml")
    assert not Burners.sources_of(model, meter)


def test_a_gas_and_an_oil_boiler_are_metered_each_by_its_own_fuel() -> None:
    """Catches a meter that takes the other boiler's fuel, whose bill would then be the wrong one."""
    model = Burners.expanded(
        Burners.text(
            {"GasBoiler": ("condensing_gas_12kw", "natural_gas"), "OilBoiler": ("oil_12kw", "heating_oil")},
            {"gas": "supply/gas_connection", "oil": "supply/oil_tank"},
        )
    )
    assert Burners.sources_of(model, "gas-GasMeter") == dict.fromkeys(Burners.GAS_FACTS, "GasBoiler")
    assert Burners.sources_of(model, "oil-FuelMeter") == dict.fromkeys(Burners.FUEL_FACTS, "OilBoiler")
    assert Burners.config_of(model, "gas-GasMeter").gas_loadtype is lt.LoadTypes.GAS
    oil_meter = Burners.config_of(model, "oil-FuelMeter")
    assert oil_meter.fuel_loadtype is lt.LoadTypes.OIL
    assert oil_meter.heating_value_of_fuel_in_kwh_per_liter == pytest.approx(10.0, rel=0.1)


def test_a_gas_boiler_beside_district_heating_is_metered_by_its_gas() -> None:
    """The heat meter counts the network's heat, which has no heating value, and the gas meter the boiler's gas."""
    connection = """
  Network:
    class: hisim.components.generic_district_heating.DistrictHeating
    preset: standard
    config: {connected_load_in_w: 10000.0}
    ports:
      fuel: {carrier: district_heat, outputs: [ThermalOutputShEnergy]}
"""
    text = Burners.text(
        {"GasBoiler": ("condensing_gas_12kw", "natural_gas")},
        {"gas": "supply/gas_connection", "district_heat": "supply/district_heating_connection"},
    ).replace("\nimports:", f"{connection}imports:")
    model = Burners.expanded(text)
    assert Burners.sources_of(model, "gas-GasMeter") == dict.fromkeys(Burners.GAS_FACTS, "GasBoiler")
    assert Burners.sources_of(model, "district_heat-FuelMeter") == dict.fromkeys(Burners.FUEL_FACTS, "Network")
    heat_meter = Burners.config_of(model, "district_heat-FuelMeter")
    assert heat_meter.fuel_loadtype is lt.LoadTypes.DISTRICTHEATING and heat_meter.heating_value_of_fuel_in_kwh_per_liter is None


def test_two_burners_of_one_fuel_share_a_meter() -> None:
    """Catches a second gas boiler that makes the file unusable."""
    model = Burners.expanded(
        Burners.text(
            {"First": ("condensing_gas_12kw", "natural_gas"), "Second": ("condensing_gas_12kw", "natural_gas")}, {"gas": "supply/gas_connection"}
        )
    )
    assert Burners.sources_of(model, "gas-GasMeter") == {"energy_carrier": "First"}
    assert Burners.config_of(model, "gas-GasMeter").gas_loadtype is lt.LoadTypes.GAS


def test_two_burners_of_different_fuels_on_one_meter_are_refused() -> None:
    """Catches hydrogen counted and billed as natural gas: the second boiler burns it, but its port says natural gas."""
    text = Burners.text(
        {"First": ("condensing_gas_12kw", "natural_gas"), "Second": ("hydrogen", "natural_gas")}, {"gas": "supply/gas_connection"}
    )
    with pytest.raises(EnergySystemImportsError, match="has to count one fuel, but First burns .*, Second burns .*ydrogen"):
        Burners.expanded(text)


def test_burners_that_state_no_fuel_are_refused_on_one_meter() -> None:
    """Catches a meter that takes the fuel of one of two burners although nobody has said what either burns."""
    unstated = "    config: {energy_carrier: AUTO}\n    ports:"
    text = Burners.text(
        {"First": ("condensing_gas_12kw", "natural_gas"), "Second": ("condensing_gas_12kw", "natural_gas")}, {"gas": "supply/gas_connection"}
    ).replace("    ports:", unstated)
    with pytest.raises(EnergySystemImportsError, match="First burns a fuel its configuration does not state, Second burns a fuel"):
        Burners.expanded(text)


def test_two_heat_networks_share_a_meter() -> None:
    """A connection to a heat network has no field for its carrier: the class states it, and both have the same one."""
    connection = """
  {name}:
    class: hisim.components.generic_district_heating.DistrictHeating
    preset: standard
    config: {{connected_load_in_w: 10000.0}}
    ports:
      fuel: {{carrier: district_heat, outputs: [ThermalOutputShEnergy]}}"""
    connections = "".join(connection.format(name=name) for name in ("First", "Second"))
    text = Burners.text({}, {"district_heat": "supply/district_heating_connection"}).replace("\nimports:", f"{connections}\nimports:")
    model = Burners.expanded(text)
    assert Burners.sources_of(model, "district_heat-FuelMeter") == dict.fromkeys(Burners.FUEL_FACTS, "First")


def test_a_source_the_file_states_is_kept() -> None:
    """Catches the author's choice between two boilers overwritten with the first one bound."""
    text = Burners.text({"First": ("condensing_gas_12kw", "natural_gas"), "Second": ("condensing_gas_12kw", "natural_gas")}, {}).replace(
        "\nimports:\n",
        """
  OwnMeter:
    class: hisim.components.gas_meter.GasMeter
    preset: standard
    sizing_sources: {energy_carrier: Second.energy_carrier}
    inputs:
      - {$port: connection}
    ports:
      connection: {carrier: natural_gas}
imports: {}
""",
    )
    assert Burners.sources_of(Burners.expanded(text), "OwnMeter") == {"energy_carrier": "Second"}


def test_a_mistake_in_a_burners_configuration_is_named() -> None:
    """Catches a misspelled value that is passed over here and shows up later as a meter without a source."""
    text = Burners.text(
        {"First": ("condensing_gas_12kw", "natural_gas"), "Second": ("condensing_gas_12kw", "natural_gas")}, {"gas": "supply/gas_connection"}
    ).replace("    ports:", "    config: {energy_carrier: GASS}\n    ports:", 1)
    with pytest.raises(Exception, match="GASS"):
        Burners.expanded(text)


def test_a_meter_that_states_its_fuel_gets_no_source() -> None:
    """Catches a line written over what the file's author decided."""
    text = Burners.text(
        {"GasBoiler": ("condensing_gas_12kw", "natural_gas"), "OilBoiler": ("oil_12kw", "heating_oil")}, {"oil": "supply/oil_tank"}
    ).replace(
        "\nimports:",
        """
  OwnMeter:
    class: hisim.components.gas_meter.GasMeter
    preset: standard
    config: {gas_loadtype: GAS}
    inputs:
      - {$port: connection}
    ports:
      connection: {carrier: natural_gas}
imports:""",
    )
    model = Burners.expanded(text)
    assert not Burners.sources_of(model, "OwnMeter")
    assert Burners.sources_of(model, "oil-FuelMeter") == dict.fromkeys(Burners.FUEL_FACTS, "OilBoiler")
