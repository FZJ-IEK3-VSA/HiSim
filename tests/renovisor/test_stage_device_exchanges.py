"""Plans of several RenoVisor stages priced by `python -m hisim.economics staged`: which device of a later stage is paid.

Every stage is a translated request (Ireland). Exchanged devices are paid in full: an air-source heat pump for a ground-source
one, a battery for one of another power, solar modules for others on the same face, and an array of the building that was
taken down and is there again. A battery that grows pays for what is added, and a device that stays costs nothing.
"""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

import pytest

from hisim.economics.__main__ import main as economics_main
from hisim.economics.bridge import _merge_context
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import BillingDeterminants
from hisim.economics.serialization import write_inputs
from hisim.economics.staged_cli import StagedCli
from hisim.economics.staged_record import BatteryDevice, HeatGeneratorDevice, PvArrayDevice
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import EconomicsStageRecords, RealizedTwin
from hisim.renovisor.pv_arrays import PvInstallation
from hisim.renovisor.request import Battery, House, Measure, Request
from hisim.renovisor.roles import ComposedNames
from hisim.renovisor.stage_devices import StageDeviceRecords
from hisim.renovisor.translate import TranslatedSystem
from hisim.renovisor.whitelist import TranslatorError
from tests.renovisor.test_pv_per_array import Roof
from tests.renovisor.test_translate import translate

pytestmark = pytest.mark.base


class StagedRenovisorPlan:
    """Translates real RenoVisor requests into stage directories and prices them with `staged`."""

    PRICE_RISE_PER_YEAR = 1.02
    COUNTRY = "IE"
    PRICE_BASIS_YEAR = 2026

    #: What the Irish cost database asks at the size it states each price for, without a grant (hisim/cost_database/devices_IE.json):
    #: a heat pump 1,725 EUR per kW at 8 kW, a battery 525 EUR per kWh at 8 kWh. An array of another size than its 4 kWp
    #: at 1,750 EUR per kWp is scaled by the size to the power of 0.583.
    HEAT_PUMP_OF_8_KW_IN_EURO = 13800.0
    BATTERY_OF_8_KWH_IN_EURO = 4200.0
    ARRAY_OF_3_KWP_IN_EURO = 7000.0 * (3 / 4) ** 0.583

    @classmethod
    def write_stage(cls, directory: Path, translated: TranslatedSystem) -> None:
        """Write `economic_inputs.json` and `mapping_report.json` (with its `economics_stage`) for one stage."""
        directory.mkdir(parents=True, exist_ok=True)
        twin = RealizedTwin.of(translated.model)
        cost_facts: List[SubjectCostFacts] = []
        for name, _class_name, _config in twin.components:
            facts = twin.facts_of_component(name)
            if facts is not None:
                cost_facts.append(SubjectCostFacts(name, facts))
        inputs = EvaluationInputs(
            simulation_year=cls.PRICE_BASIS_YEAR,
            simulated_period_fraction=1.0,
            cost_facts=cost_facts,
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=4000.0)],
        )
        assert translated.economic_context is not None
        _merge_context(inputs, translated.economic_context)
        write_inputs(inputs, str(directory), country=cls.COUNTRY, price_basis_year=cls.PRICE_BASIS_YEAR)
        report = EconomicsStageRecords.completed(translated.report.to_json())
        (directory / StagedCli.MAPPING_REPORT_FILE_NAME).write_text(json.dumps(report), encoding="utf-8")

    @classmethod
    def price(cls, tmp_path: Path, stages: Sequence[Tuple[int, Mapping[str, Any]]]) -> Dict[str, Any]:
        """Translate each `(from_year, request_document)` stage, run `staged`, and return `economics_result.json`."""
        arguments: List[str] = ["staged", "--perspective", "brownfield_net", "--out", str(tmp_path / "plan" / "economics_result.json")]
        for index, (from_year, document) in enumerate(stages):
            stage_dir = tmp_path / f"stage{index}"
            cls.write_stage(stage_dir, translate(copy.deepcopy(dict(document))))
            arguments += ["--stage", f"{stage_dir}:{from_year}:stage {index}"]
        parameters_path = tmp_path / "parameters.json"
        parameters_path.write_text(
            json.dumps({
                "horizon_years": 20,
                "interest_rate": 0.03,
                "perspective_id": "brownfield_net",
                "financing": {"kind": "cash"},
                "subsidy_mode": "none",
            }),
            encoding="utf-8",
        )
        assert economics_main([*arguments, "--parameters", str(parameters_path)]) == 0
        result: Dict[str, Any] = json.loads((tmp_path / "plan" / "economics_result.json").read_text(encoding="utf-8"))
        return result

    @staticmethod
    def request_with_measures(measures: Sequence[Mapping[str, Any]], battery: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """Return the vendored Irish mockup request with the given package measures, and a battery in the building if one is given."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["package"]["measures"] = [copy.deepcopy(dict(measure)) for measure in measures]
        if battery is not None:
            document["home_inventory"]["already_performed_measures"]["battery_system"] = dict(battery)
        return document

    @staticmethod
    def rows_by_subject(document: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """Return the plan's `by_subject` rows keyed by subject name."""
        return {row["subject"]: row for row in document["plan"]["by_subject"]}

    @classmethod
    def purchases(cls, tmp_path: Path, stages: Sequence[Dict[str, Any]], prefix: str) -> Dict[str, List[Tuple[int, float]]]:
        """Return `(stage, euro)` of every purchase of the parts whose subject begins with `prefix`, by subject.

        The first request is the building; stage 1 begins in year 0 and stage 2 in year 5.
        """
        document = cls.price(tmp_path, list(zip((0, 0, 5), stages, strict=True)))
        return {
            subject: [(part["stage"], part["investment_in_euro"]["best"]) for part in row["investment_by_stage"]]
            for subject, row in cls.rows_by_subject(document).items() if subject.startswith(prefix)
        }


class TestHeatPumpExchange:
    """A later stage states a heat pump again, of the same type or of another one."""

    @staticmethod
    def request(type_of_system: str, *others: Mapping[str, Any]) -> Dict[str, Any]:
        """Return a request whose plan installs a heat pump of 8 kW, beside other measures."""
        options = {"type_of_system": type_of_system, "power_w55_in_watt": 8000}
        return StagedRenovisorPlan.request_with_measures([{"id": "heating_system", "options": options}, *others])

    def test_ground_source_heat_pump_in_stage_2_is_paid_again(self, tmp_path: Path) -> None:
        """8 kW cost 13,800 EUR in year 0 and, 2 % dearer every year, 15,236 EUR in year 5; HiSim has one price for both types."""
        stages = [StagedRenovisorPlan.request_with_measures([]), self.request("air_source_heat_pump"), self.request("ground_source_heat_pump")]

        document = StagedRenovisorPlan.price(tmp_path, list(zip((0, 0, 5), stages, strict=True)))
        rows = StagedRenovisorPlan.rows_by_subject(document)

        air_source, ground_source = rows["heating-HeatPump"], rows["heating-HeatPump#exchange_stage2"]
        [first], [second] = air_source["investment_by_stage"], ground_source["investment_by_stage"]
        price_in_euro = StagedRenovisorPlan.HEAT_PUMP_OF_8_KW_IN_EURO
        assert (first["stage"], second["stage"]) == (1, 2)
        assert first["investment_in_euro"]["best"] == pytest.approx(price_in_euro)
        assert second["investment_in_euro"]["best"] == pytest.approx(price_in_euro * StagedRenovisorPlan.PRICE_RISE_PER_YEAR**5)
        assert air_source["residual_value_in_euro"]["best"] == 0.0
        assert ground_source["residual_value_in_euro"]["best"] < 0.0
        assert "ground-source" in str(ground_source["note"])

    def test_unchanged_air_source_heat_pump_in_stage_2_is_not_paid_again(self, tmp_path: Path) -> None:
        """Repeating the same air-source heat pump in stage 2 beside a new measure keeps it without charging a second time."""
        kept = self.request("air_source_heat_pump", {"id": "temperature_setpoints", "options": {}})
        stages = [StagedRenovisorPlan.request_with_measures([]), self.request("air_source_heat_pump"), kept]

        assert StagedRenovisorPlan.purchases(tmp_path, stages, "heating-HeatPump") == {
            "heating-HeatPump": [(1, pytest.approx(StagedRenovisorPlan.HEAT_PUMP_OF_8_KW_IN_EURO))],
        }

    def test_a_storage_heater_after_electric_heating_is_another_heater(self) -> None:
        """Both are simulated as electric heating, and the record keeps the request's word, so the later one is an exchange."""
        records = [
            translate(StagedRenovisorPlan.request_with_measures([{"id": "heating_system", "options": {"type_of_system": name}}])).report.devices()
            for name in ("electric_heating", "electric_storage_heater")
        ]

        assert [record["heating-Heater"]["type_of_system"] for record in records] == ["electric_heating", "electric_storage_heater"]


class TestBatteryExchange:
    """A later stage states a battery again: unchanged, grown, or another one."""

    #: 8 kWh with the 4,000 W a battery of that size has where no power is stated.
    OPTIONS: ClassVar[Dict[str, Any]] = {"capacity_in_kwh": 8, "power_in_watt": 4000}

    @classmethod
    def purchases(cls, tmp_path: Path, first: Mapping[str, Any], second: Mapping[str, Any]) -> Dict[str, List[Tuple[int, float]]]:
        """Return what a plan pays that states one battery in stage 1 (year 0) and one in stage 2 (year 5)."""
        plans = [[], [{"id": "battery_system", "options": first}], [{"id": "battery_system", "options": second}]]
        stages = [StagedRenovisorPlan.request_with_measures(plan) for plan in plans]
        return StagedRenovisorPlan.purchases(tmp_path, stages, ComposedNames.SHARED.battery)

    @pytest.mark.parametrize(
        "first, second",
        [
            pytest.param({}, {"power_in_watt": 8000}, id="the same capacity, twice the power"),
            pytest.param(
                {"capacity_in_kwh": 10, "power_in_watt": 5000, "state_of_health_in_percent": 80}, {"power_in_watt": 5000}, id="8 kWh new after 10 kWh faded to 8",
            ),
        ],
    )
    def test_another_battery_in_stage_2_is_paid_in_full(self, tmp_path: Path, first: Dict[str, Any], second: Dict[str, Any]) -> None:
        """The battery of 8 kWh of stage 2 costs 4,200 EUR, 2 % more for each of the five years, whatever stage 1 had."""
        battery = ComposedNames.SHARED.battery
        bought = self.purchases(tmp_path, {**self.OPTIONS, **first}, {**self.OPTIONS, **second})

        assert set(bought) == {battery, f"{battery}#exchange_stage2"}
        assert bought[f"{battery}#exchange_stage2"] == [
            (2, pytest.approx(StagedRenovisorPlan.BATTERY_OF_8_KWH_IN_EURO * StagedRenovisorPlan.PRICE_RISE_PER_YEAR**5)),
        ]

    @pytest.mark.parametrize(
        "second", [{"capacity_in_kwh": 16}, {"capacity_in_kwh": 16, "power_in_watt": 4000}], ids=["no stated power", "the power it had"],
    )
    def test_a_battery_that_grows_pays_for_the_added_capacity(self, tmp_path: Path, second: Dict[str, Any]) -> None:
        """8 kWh become 16 kWh: 4,200 EUR in year 0, and in year 5 the price of the 8 kWh added, 4,200 EUR and 2 % a year."""
        battery, price_in_euro = ComposedNames.SHARED.battery, StagedRenovisorPlan.BATTERY_OF_8_KWH_IN_EURO

        assert self.purchases(tmp_path, {"capacity_in_kwh": 8}, second) == {
            battery: [(1, pytest.approx(price_in_euro))],
            f"{battery}#increment_stage2": [(2, pytest.approx(price_in_euro * StagedRenovisorPlan.PRICE_RISE_PER_YEAR**5))],
        }

    @pytest.mark.parametrize("health_in_percent", [None, (56, 80)], ids=["as new", "another state of health in stage 2"])
    def test_unchanged_battery_in_stage_2_is_not_paid_again(self, tmp_path: Path, health_in_percent: Optional[Tuple[int, int]]) -> None:
        """The battery stays the one of 8 kWh, also where its capacity is calculated back from a state of health."""
        states = [{}, {}] if health_in_percent is None else [{"state_of_health_in_percent": value} for value in health_in_percent]

        assert self.purchases(tmp_path, {**self.OPTIONS, **states[0]}, {**self.OPTIONS, **states[1]}) == {
            ComposedNames.SHARED.battery: [(1, pytest.approx(StagedRenovisorPlan.BATTERY_OF_8_KWH_IN_EURO))],
        }

    def test_a_larger_battery_in_the_place_of_the_buildings_is_paid_in_full(self, tmp_path: Path) -> None:
        """The measure replaces the building's 5 kWh, so its 8 kWh cost 4,200 EUR and not the price of 3 kWh; in stage 2 they stay."""
        building = {"capacity_in_kwh": 5, "installation_year": 2020}
        planned = {"id": "battery_system", "options": self.OPTIONS}
        stages = [StagedRenovisorPlan.request_with_measures(plan, battery=building) for plan in ([], [planned], [planned])]

        assert StagedRenovisorPlan.purchases(tmp_path, stages, ComposedNames.SHARED.battery) == {
            ComposedNames.SHARED.battery: [(1, pytest.approx(StagedRenovisorPlan.BATTERY_OF_8_KWH_IN_EURO))],
        }


class TestPvArrayExchangesAndReaddition:
    """Modules exchanged on a smaller share of the roof, and an array of the building taken down and stated again."""

    BAND: ClassVar[Dict[str, Any]] = {**Roof.BAND, "min_in_euro_per_kwp": 1200, "max_in_euro_per_kwp": 1200}

    @pytest.mark.parametrize("stage2_power_in_watt, expected_base_cost_in_euro", [(3000, 3600.0), (3500, 4200.0)], ids=["3 kWp", "3.5 kWp"])
    def test_south_array_exchanged_on_smaller_roof_share_pays_full_second_array(
        self, tmp_path: Path, stage2_power_in_watt: int, expected_base_cost_in_euro: float
    ) -> None:
        """South 3 kWp (50 %) in stage 1 exchanged for 3 kWp or 3.5 kWp (25 %) in stage 2 pays full second array."""
        baseline = Roof.document([])
        stage1 = Roof.document([], [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 50, "power_in_watt": 3000}], self.BAND)
        stage2 = Roof.document([], [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": stage2_power_in_watt}], self.BAND)

        document = StagedRenovisorPlan.price(tmp_path, [(0, baseline), (2, stage1), (4, stage2)])
        rows = StagedRenovisorPlan.rows_by_subject(document)

        first = rows["pv-azimuth_180_tilt_30-PVSystem"]
        second = rows["pv-azimuth_180_tilt_30-PVSystem#exchange_stage2"]
        assert first["investment_by_stage"][0]["investment_in_euro"]["best"] == pytest.approx(3600.0 * StagedRenovisorPlan.PRICE_RISE_PER_YEAR**2)
        assert second["investment_by_stage"][0]["investment_in_euro"]["best"] == pytest.approx(
            expected_base_cost_in_euro * StagedRenovisorPlan.PRICE_RISE_PER_YEAR**4
        )

    def test_building_south_array_removed_in_stage_1_and_readded_in_stage_2_is_paid_again(self, tmp_path: Path) -> None:
        """The building's existing south PV array removed in stage 1 and stated again in stage 2 is paid again."""
        baseline = Roof.document([Roof.SOUTH])
        stage1 = Roof.document([Roof.SOUTH], [Roof.EAST], self.BAND)
        stage2 = Roof.document([Roof.SOUTH], [Roof.EAST, Roof.SOUTH], self.BAND)

        document = StagedRenovisorPlan.price(tmp_path, [(0, baseline), (2, stage1), (4, stage2)])
        rows = StagedRenovisorPlan.rows_by_subject(document)

        readded = rows["pv-azimuth_180_tilt_30-PVSystem#exchange_stage2"]
        assert [part["stage"] for part in readded["investment_by_stage"]] == [2]
        assert readded["investment_by_stage"][0]["investment_in_euro"]["best"] == pytest.approx(
            StagedRenovisorPlan.ARRAY_OF_3_KWP_IN_EURO * StagedRenovisorPlan.PRICE_RISE_PER_YEAR**4
        )


class TestStageDeviceRecords:
    """What the translator writes down of the devices of one stage."""

    BATTERY: ClassVar[str] = ComposedNames.SHARED.battery

    @staticmethod
    def request() -> Request:
        """Return the mockup without a plan: a house with a conventional gas boiler."""
        return Request.parse(StagedRenovisorPlan.request_with_measures([]))

    @classmethod
    def house(cls, battery: Optional[Battery] = None) -> House:
        """Return the house of that request, with a battery if one is given."""
        return replace(House.from_dict(dict(cls.request().house_document)), battery=battery)

    @classmethod
    def twin(cls, *names: str) -> RealizedTwin:
        """Return an energy system whose components of these names are batteries with 8 kWh usable capacity and 5,000 W."""
        config = SimpleNamespace(custom_battery_capacity_generic_in_kilowatt_hour=8.0, custom_pv_inverter_power_generic_in_watt=5000.0)
        return RealizedTwin(components=tuple((name, "Battery", config) for name in names))

    def test_the_generator_has_the_word_of_the_plan_or_of_the_building(self) -> None:
        """A planned type counts before the building's; where neither states one, the type the house is simulated with stands."""
        document, house = self.request().document, self.house()
        storage_heater = Measure("heating_system", {"type_of_system": "electric_storage_heater"})
        without_heating: Dict[str, Any] = {"home_inventory": {"already_performed_measures": {}}}

        assert StageDeviceRecords.generator_type(document, [], house) == "conventional_gas_heating"
        assert StageDeviceRecords.generator_type(document, [storage_heater], house) == "electric_storage_heater"
        assert StageDeviceRecords.generator_type(without_heating, [], house) == house.heating.type_of_system.value

    def test_a_faded_battery_has_the_capacity_it_was_sold_with(self) -> None:
        """8 kWh usable are 8 kWh rated where no state of health is stated, and the 10 kWh of the price where it is 80 %."""
        twin = self.twin(self.BATTERY)

        assert StageDeviceRecords.battery(self.house(), twin, {}) is None
        assert StageDeviceRecords.battery(self.house(Battery()), twin, {}) == BatteryDevice(capacity_in_kwh=8.0, power_in_watt=5000.0)
        assert StageDeviceRecords.battery(
            self.house(Battery(state_of_health_in_percent=80.0)), twin, {self.BATTERY: 10.0}
        ) == BatteryDevice(capacity_in_kwh=10.0, power_in_watt=5000.0)

    def test_a_battery_the_record_cannot_describe_stops_the_translation(self) -> None:
        """A battery left out of the record in silence would be paid twice or not at all."""
        with pytest.raises(TranslatorError, match="no component in the energy system"):
            StageDeviceRecords.battery(self.house(Battery()), self.twin(), {})
        with pytest.raises(TranslatorError, match="no rated capacity"):
            StageDeviceRecords.battery(self.house(Battery(state_of_health_in_percent=80.0)), self.twin(self.BATTERY), {})

    def test_every_array_after_the_plan_has_the_fields_its_record_states(self) -> None:
        """The building's south array is kept, the plan adds one in the east, and a null states nothing."""
        installation = PvInstallation.of({"faces": [Roof.SOUTH]}, {"faces": [{**Roof.EAST, "condition": None}, Roof.SOUTH]})

        assert StageDeviceRecords.arrays(installation) == {
            "pv-azimuth_180_tilt_30-PVSystem": PvArrayDevice(Roof.SOUTH), "pv-azimuth_90_tilt_30-PVSystem": PvArrayDevice(Roof.EAST),
        }

    def test_a_stage_has_its_generator_its_battery_and_its_arrays(self) -> None:
        """Each device stands under the component its costs are booked under."""
        devices = StageDeviceRecords.of_stage(
            self.request().document, [], self.house(Battery()), self.twin(self.BATTERY), generator_component="heating-Boiler",
            purchased_sizes={}, installation=PvInstallation.of({"faces": [Roof.EAST]}),
        )

        assert devices == {
            "heating-Boiler": HeatGeneratorDevice("conventional_gas_heating"),
            self.BATTERY: BatteryDevice(capacity_in_kwh=8.0, power_in_watt=5000.0),
            "pv-azimuth_90_tilt_30-PVSystem": PvArrayDevice(Roof.EAST),
        }
