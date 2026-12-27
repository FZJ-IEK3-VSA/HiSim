"""A heat generator priced or billed as another kind says so on its row of the result."""

import copy
import json
import re
from pathlib import Path
from typing import Any, Dict

import pytest

import hisim
from hisim.components.gas_meter import GasMeter, GasMeterConfig
from hisim.economics.bridge import MeterExchangeBilling
from hisim.economics.carriers import EnergyCarrier
from hisim.loadtypes import GasSupply, LoadTypes
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics_assets import GeneratorAssets
from hisim.renovisor.vocabulary import HeatGenerator
from hisim.simulationparameters import SimulationParameters
from tests.renovisor.test_emitters import realized, translate

pytestmark = pytest.mark.base


class Plans:
    """The contract's mockup with one generator, planned or in place."""

    @staticmethod
    def planned(generator: str) -> Dict[str, Any]:
        """Return the mockup whose package installs the generator and nothing else."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": generator}}]
        return document

    @staticmethod
    def in_place(generator: str) -> Dict[str, Any]:
        """Return the mockup without a package whose house has the generator."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["package"]["measures"] = []
        document["home_inventory"]["already_performed_measures"]["heating_system"] = {"type_of_system": generator}
        return document


@pytest.mark.parametrize("generator", [HeatGenerator.HYBRID_HEAT_PUMP, HeatGenerator.GROUND_SOURCE_HEAT_PUMP, HeatGenerator.HVO_HEATING])
def test_a_stand_in_is_flagged_on_its_cost_row(generator: HeatGenerator) -> None:
    """The report's subject notes, which the result prints beside the price, name it for a new and for a kept generator."""
    for document in (Plans.planned(generator.value), Plans.in_place(generator.value)):
        notes = translate(document).report.to_json()["subject_notes"]
        assert GeneratorAssets.STAND_IN_NOTES[generator] in notes.values(), document["package"]["measures"]


def test_a_generator_of_its_own_kind_has_no_note() -> None:
    """An air-source heat pump is what HiSim prices and simulates."""
    notes = translate(Plans.planned("air_source_heat_pump")).report.to_json()["subject_notes"]
    assert not set(GeneratorAssets.STAND_IN_NOTES.values()) & set(notes.values())
    assert not GeneratorAssets.stand_in_note("HeatPump", HeatGenerator.AIR_SOURCE_HEAT_PUMP, "IE")


def test_the_note_is_keyed_by_the_cost_subject() -> None:
    """The result finds the note by the generator's component name."""
    generator = HeatGenerator.HYBRID_HEAT_PUMP
    assert GeneratorAssets.stand_in_note("HeatPump", generator, "IE") == {"HeatPump": GeneratorAssets.STAND_IN_NOTES[generator]}


LPG_BOILERS = [HeatGenerator.CONVENTIONAL_LPG_HEATING, HeatGenerator.CONDENSING_LPG_HEATING]


@pytest.mark.parametrize("generator", LPG_BOILERS)
def test_an_lpg_boiler_in_ireland_burns_gas_out_of_a_tank(generator: HeatGenerator) -> None:
    """Ireland has an LPG price, so the meter names the tank and nothing stands in for the bill."""
    system = translate(Plans.in_place(generator.value))
    assert realized(system)["gas-GasMeter"].gas_supply is GasSupply.LPG_TANK
    assert not [note for note in system.report.to_json()["subject_notes"].values() if "LPG" in note]


def test_a_gas_boiler_burns_gas_out_of_the_network() -> None:
    """The meter of the base file keeps its default."""
    assert realized(translate(Plans.in_place("conventional_gas_heating")))["gas-GasMeter"].gas_supply is GasSupply.NETWORK


@pytest.mark.parametrize("generator", LPG_BOILERS)
def test_a_country_without_an_lpg_price_bills_natural_gas_and_says_so(generator: HeatGenerator) -> None:
    """The generator is an LPG boiler everywhere, for the grants; the note names what the bill is short of."""
    assert GeneratorAssets.of(generator)[1] is EnergyCarrier.LPG
    assert GeneratorAssets.gas_supply(generator, "NL") is GasSupply.NETWORK
    assert GeneratorAssets.stand_in_note("Boiler", generator, "NL") == {"Boiler": GeneratorAssets.LPG_AS_GAS_NOTE.format(country="NL")}
    assert not GeneratorAssets.stand_in_note("Boiler", generator, "IE")


def test_a_grant_for_leaving_gas_pays_for_leaving_lpg() -> None:
    """LPG is a carrier of its own only for the bill; a condition that lists the old heating's fuels names it beside natural gas."""
    conditions = []
    for path in sorted((Path(hisim.__file__).parent / "subsidy_catalog").glob("??.json")):
        text = json.dumps(json.loads(path.read_text(encoding="utf-8")))
        conditions += [(path.stem, fuels) for fuels in re.findall(r'"building.existing_heating.energy_carrier", "op": "in", "value": (\[[^]]*\])', text)]
    with_gas = [(country, fuels) for country, fuels in conditions if "NATURAL_GAS" in fuels]

    assert {country for country, _fuels in with_gas} == {"AT", "DE", "IE"}
    assert not [country for country, fuels in with_gas if '"LPG"' not in fuels]


@pytest.mark.parametrize("supply, carrier", [(GasSupply.LPG_TANK, EnergyCarrier.LPG), (GasSupply.NETWORK, EnergyCarrier.NATURAL_GAS)])
def test_the_meter_bills_what_the_supply_names(supply: GasSupply, carrier: EnergyCarrier) -> None:
    """The gas meter's declared exchange carries the billing carrier matching its supply."""
    config = GasMeterConfig.preset_standard("GasMeter")
    config.gas_loadtype = LoadTypes.GAS
    config.gas_supply = supply
    meter = GasMeter(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2024, seconds_per_timestep=900),
        config=config,
    )
    (exchange,) = meter.metered_exchanges()
    assert MeterExchangeBilling.billing_carrier_of(exchange) is carrier
