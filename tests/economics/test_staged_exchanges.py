"""A plan that puts another kind of device in the place of the old one shows the two devices as two rows.

A composed energy system calls the gas boiler of today and the pellet boiler of a later stage "heating-Boiler". The plans here
have such a boiler and nothing else, are written as stage directories and are priced with the `staged` command, as a backend
does it.
"""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from hisim.config import AddressStep, ComponentID, DisplayConfig
from hisim.contracts.kpi_structure import KpiSource
from hisim.contracts.port_energies import LoopTag, PeerKind, PortEnergies, PortEnergy
from hisim.economics.__main__ import main
from hisim.economics.exports import ExportFileNames
from hisim.economics.facts import ExistingAssetRegister
from hisim.economics.parameters import EconomicParameters
from hisim.economics.serialization import write_inputs
from hisim.economics.staged import Stage
from hisim.economics.staged_exchanges import ExchangedSubjects
from hisim.economics.staged_parameters import ParameterKeys
from hisim.economics.staged_record import (
    BatteryDevice,
    EconomicsStageRecord,
    HeatGeneratorDevice,
    PvArrayDevice,
    StageCatalogue,
    StageDevice,
    StageDevices,
    StageRecordError,
)
from hisim.economics.subsidies import BenefitKind, PayoutKind, ShareBenefit, SubsidyCatalog
from hisim.loadtypes import ComponentType, EnergyBalanceCarrier, EnergyRole
from tests.economics.synthetic_stages import StageReports, SyntheticPlan, always_eligible_scheme, inventory_register, state_inputs, synthetic_catalog, write_database

pytestmark = pytest.mark.base

#: One boiler of a plan: its kind, size in kW and price in euro, and the plan year its stage starts in.
Boiler = Tuple[ComponentType, float, float, int]


class BoilerPlans:
    """Plans whose stages differ in the boiler only, all at the place "heating-Boiler"."""

    PLACE = "heating-Boiler"
    STAGE_1 = "heating-Boiler#exchange_stage1"
    STAGE_2 = "heating-Boiler#exchange_stage2"
    MEASURE = "heating_system"

    #: The gas boiler of 2010 every plan starts with. It lives ten years, so it is renewed in the first years of the plan.
    OLD_GAS: Boiler = (ComponentType.GAS_HEATER, 15.0, 6000.0, 0)
    PELLET: Boiler = (ComponentType.PELLET_HEATER, 15.0, 20000.0, 5)
    NEW_GAS: Boiler = (ComponentType.GAS_HEATER, 15.0, 7000.0, 8)

    @classmethod
    def source(cls, kind: ComponentType) -> KpiSource:
        """Return the address of the boiler: the member "Boiler" of the assembly for its kind, at the import "heating"."""
        assembly = f"heating/{kind.name.lower()}"
        return KpiSource.for_component(ComponentID("Boiler", path=(AddressStep("heating"),), assembly=assembly), DisplayConfig())

    @classmethod
    def stage(cls, boiler: Boiler) -> Stage:
        """Return the state of the house with one boiler; the house's old boiler is in its register."""
        kind, size_in_kilowatt, price_in_euro, from_year = boiler
        register = ExistingAssetRegister(assets=[replace(inventory_register().assets[0], replaced_by_asset_classes=[kind] if from_year else [])])
        inputs = state_inputs([(cls.PLACE, kind, size_in_kilowatt, price_in_euro)], 1000.0, register)
        return Stage(replace(inputs, component_sources={cls.PLACE: cls.source(kind)}), from_year, f"year {from_year}")

    @classmethod
    def priced(cls, tmp_path: Path, *boilers: Boiler, quote_in_euro: Optional[float] = None) -> Dict[str, Any]:
        """Write the plan's stage directories, price them with the `staged` command without any price rise and return the document.

        Args:
            tmp_path: Where the directories go.
            *boilers: The boiler of every stage.
            quote_in_euro: A reader's quote for the new heating of stage 1, or None.
        """
        write_database(str(tmp_path / "database"))
        stored = EconomicParameters(
            observation_period_in_years=SyntheticPlan.HORIZON, interest_rate=SyntheticPlan.INTEREST_RATE, country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR, co2_price_scenario="none", general_price_escalation_rate=0.0,
            investment_price_escalation_rate=0.0, cost_database_path=str(tmp_path / "database"),
        )
        arguments: List[str] = ["staged", "--perspective", "brownfield_net", "--out", str(tmp_path / "plan" / "economics_result.json")]
        for index, boiler in enumerate(boilers):
            directory = tmp_path / f"stage{index}"
            directory.mkdir()
            write_inputs(cls.stage(boiler).inputs, str(directory))
            from hisim.economics.results import EvaluationMatrix

            (directory / ExportFileNames.LIFECYCLE_COSTS_FILE_NAME).write_text(
                json.dumps(
                    {
                        EvaluationMatrix.SCHEMA_VERSION_KEY: EvaluationMatrix.SCHEMA_VERSION,
                        "brownfield_net": {"parameters": stored.to_dict()},
                    }
                ),
                encoding="utf-8",
            )
            StageReports.write(
                directory, subjects={cls.PLACE: cls.MEASURE if index else None}, replaces_subjects={cls.PLACE: [cls.PLACE]} if index else {},
                subject_notes={cls.PLACE: f"the boiler of stage {index}"},
                measures=[{"id": cls.MEASURE, "status": "used"}] if index else [],
            )
            arguments += ["--stage", f"{directory}:{boiler[3]}:stage {index}"]
        quotes = [] if quote_in_euro is None else [{"stage": 1, "measure_id": cls.MEASURE, "amount_in_euro": quote_in_euro, "source": "the installer"}]
        (tmp_path / "parameters.json").write_text(json.dumps({ParameterKeys.INVESTMENT_OVERRIDES: quotes, ParameterKeys.SUBSIDY_MODE: "full"}), encoding="utf-8")
        assert main([*arguments, "--parameters", str(tmp_path / "parameters.json")]) == 0
        document: Dict[str, Any] = json.loads((tmp_path / "plan" / "economics_result.json").read_text(encoding="utf-8"))
        return document

    @staticmethod
    def rows(document: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """Return the rows of the plan by subject, the electricity bill left out."""
        return {row["subject"]: row for row in document["plan"]["by_subject"] if row["subject"].startswith(BoilerPlans.PLACE)}


class TestTwoKindsOfBoiler:
    """Gas boiler of today, pellet boiler from year 5."""

    def test_each_boiler_has_its_own_row(self, tmp_path: Path) -> None:
        """The renewal of year 1 is the gas boiler's, and the row of the pellet boiler starts in year 5 and names what it replaces."""
        rows = BoilerPlans.rows(BoilerPlans.priced(tmp_path, BoilerPlans.OLD_GAS, BoilerPlans.PELLET))

        gas, pellet = rows.pop(BoilerPlans.PLACE), rows.pop(BoilerPlans.STAGE_1)
        assert not rows
        assert (gas["asset_class"], gas["measure_id"], gas["investment_by_stage"], gas["replacement_years"]) == ("GasHeater", None, [], [1])
        assert (pellet["asset_class"], pellet["measure_id"], pellet["replacement_years"]) == ("PelletHeater", BoilerPlans.MEASURE, [])
        assert [part["stage"] for part in pellet["investment_by_stage"]] == [1]
        assert gas["replaces_subjects"] == [] and pellet["replaces_subjects"] == [BoilerPlans.PLACE]
        assert pellet["installation_year"] == SyntheticPlan.YEAR + 5 and gas["installation_year"] == SyntheticPlan.INVENTORY_INSTALLATION_YEAR
        assert gas["residual_value_in_euro"]["best"] == 0.0 > pellet["residual_value_in_euro"]["best"]
        assert (gas["source"]["assembly"], pellet["source"]["assembly"]) == ("heating/gas_heater", "heating/pellet_heater")
        assert (gas["note"], pellet["note"]) == ("the boiler of stage 0", "the boiler of stage 1")

    def test_maintenance_is_split_at_the_exchange(self, tmp_path: Path) -> None:
        """The gas boiler is maintained in years 1 to 5 at 2 % of 6,000 euro, the pellet boiler from year 6 on at 2 % of 20,000."""
        rows = BoilerPlans.rows(BoilerPlans.priced(tmp_path, BoilerPlans.OLD_GAS, BoilerPlans.PELLET))

        def present_value_in_euro(first: int, last: int, amount_in_euro: float) -> float:
            return sum(amount_in_euro / (1.0 + SyntheticPlan.INTEREST_RATE) ** year for year in range(first, last + 1))

        assert rows[BoilerPlans.PLACE]["maintenance_in_euro"]["best"] == pytest.approx(present_value_in_euro(1, 5, 120.0))
        assert rows[BoilerPlans.STAGE_1]["maintenance_in_euro"]["best"] == pytest.approx(present_value_in_euro(6, SyntheticPlan.HORIZON, 400.0))

    def test_events_name_the_boiler_they_happen_to(self, tmp_path: Path) -> None:
        """Year 1 renews the gas boiler and year 5 installs the pellet boiler."""
        document = BoilerPlans.priced(tmp_path, BoilerPlans.OLD_GAS, BoilerPlans.PELLET)

        events = {(year["year"], event["kind"], event["subject"]) for year in document["plan"]["annual"] for event in year["events"] if "subject" in event}
        assert (1, "replacement", BoilerPlans.PLACE) in events
        assert {subject for year, _kind, subject in events if year == 5} == {BoilerPlans.STAGE_1}

    def test_every_size_is_named_after_its_own_boiler(self, tmp_path: Path) -> None:
        """Both boilers have a size in the list of inputs: "Gas boiler, size" and "Pellet boiler, size"."""
        document = BoilerPlans.priced(tmp_path, BoilerPlans.OLD_GAS, BoilerPlans.PELLET)

        labels = {entry["parameter"]: entry["label"] for entry in document["input_values"] if entry["parameter"].endswith(".size")}
        assert labels[f"{BoilerPlans.PLACE}.size"] == "Gas boiler, size"
        assert labels[f"{BoilerPlans.STAGE_1}.size"] == "Pellet boiler, size"

    def test_a_quote_belongs_to_the_new_boiler(self, tmp_path: Path) -> None:
        """A reader's 25,000 euro for the new heating are the price of the pellet boiler, and the gas boiler keeps its own origin."""
        rows = BoilerPlans.rows(BoilerPlans.priced(tmp_path, BoilerPlans.OLD_GAS, BoilerPlans.PELLET, quote_in_euro=25000.0))

        assert rows[BoilerPlans.STAGE_1]["investment_origin"] == "reader_quote"
        assert rows[BoilerPlans.STAGE_1]["investment_by_stage"][0]["investment_in_euro"]["best"] == 25000.0
        assert rows[BoilerPlans.PLACE]["investment_origin"] != "reader_quote"

    def test_a_grant_goes_to_the_boiler_it_is_for(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A grant of 30 % on a pellet boiler, discounted from year 5 to today, is in the row of the pellet boiler and not in that of the gas boiler."""
        scheme = replace(
            always_eligible_scheme("PELLETS", BenefitKind.SHARE_OF_ELIGIBLE_COST, ShareBenefit(rate=0.3), PayoutKind.UPFRONT_GRANT),
            asset_classes=[ComponentType.PELLET_HEATER],
        )
        monkeypatch.setattr(SubsidyCatalog, "load_configured", lambda *_arguments, **_keywords: synthetic_catalog([scheme]))
        document = BoilerPlans.priced(tmp_path, BoilerPlans.OLD_GAS, BoilerPlans.PELLET)

        rows = BoilerPlans.rows(document)
        price_in_euro = rows[BoilerPlans.STAGE_1]["investment_by_stage"][0]["investment_in_euro"]["best"]
        assert rows[BoilerPlans.STAGE_1]["subsidy_in_euro"]["best"] == pytest.approx(-0.3 * price_in_euro / (1.0 + SyntheticPlan.INTEREST_RATE) ** 5)
        assert rows[BoilerPlans.PLACE]["subsidy_in_euro"]["best"] == 0.0
        assert [grant["measure_id"] for grant in document["plan"]["subsidies"] if grant["status"] == "awarded"] == [BoilerPlans.MEASURE]


class TestOtherSequences:
    """The same kind again, a third boiler, and a boiler that stays."""

    def test_a_new_boiler_of_the_same_kind_keeps_the_row(self, tmp_path: Path) -> None:
        """Gas to gas is one row, as for every device renewed by its own kind."""
        rows = BoilerPlans.rows(BoilerPlans.priced(tmp_path, BoilerPlans.OLD_GAS, BoilerPlans.NEW_GAS))

        assert list(rows) == [BoilerPlans.PLACE]
        assert rows[BoilerPlans.PLACE]["measure_id"] == BoilerPlans.MEASURE

    def test_gas_after_pellets_is_a_third_row(self, tmp_path: Path) -> None:
        """Gas, pellets in year 5, gas in year 8: the second gas boiler is not the first one."""
        rows = BoilerPlans.rows(BoilerPlans.priced(tmp_path, BoilerPlans.OLD_GAS, BoilerPlans.PELLET, BoilerPlans.NEW_GAS))

        assert {subject: (row["asset_class"], [part["stage"] for part in row["investment_by_stage"]]) for subject, row in rows.items()} == {
            BoilerPlans.PLACE: ("GasHeater", []),
            BoilerPlans.STAGE_1: ("PelletHeater", [1]),
            BoilerPlans.STAGE_2: ("GasHeater", [2]),
        }

    def test_a_later_stage_keeps_the_name_and_enlarges_the_boiler(self, tmp_path: Path) -> None:
        """A pellet boiler that grows from 15 to 20 kW in year 8 is not bought again, and what is added is named after it."""
        larger: Boiler = (ComponentType.PELLET_HEATER, 20.0, 26000.0, 8)
        rows = BoilerPlans.rows(BoilerPlans.priced(tmp_path, BoilerPlans.OLD_GAS, BoilerPlans.PELLET, larger))

        assert set(rows) == {BoilerPlans.PLACE, BoilerPlans.STAGE_1, f"{BoilerPlans.STAGE_1}#increment_stage2"}
        assert {row["measure_id"] for subject, row in rows.items() if subject != BoilerPlans.PLACE} == {BoilerPlans.MEASURE}


class TestTheNames:
    """`ExchangedSubjects` on its own."""

    def test_a_plan_without_an_exchange_is_returned_as_it_was(self) -> None:
        """No stage has a new name, so every stage is the same object."""
        stages = [BoilerPlans.stage(BoilerPlans.OLD_GAS), BoilerPlans.stage(BoilerPlans.NEW_GAS)]

        names = ExchangedSubjects.names_by_stage(stages)

        assert names == ({}, {})
        assert all(new is old for new, old in zip(ExchangedSubjects.in_stages(stages, names), stages, strict=True))

    def test_every_field_that_names_a_subject_is_renamed(self) -> None:
        """The energy, the source, a register entry bound to the boiler and a finish priced beside it all follow the new name."""
        stage = BoilerPlans.stage(BoilerPlans.PELLET)
        [boiler] = stage.inputs.cost_facts
        [asset] = stage.inputs.existing_assets.assets if stage.inputs.existing_assets is not None else []
        beside = replace(boiler, subject="flue", facts=replace(boiler.facts, share_is_beside_subject=BoilerPlans.PLACE))
        inputs = replace(
            stage.inputs, cost_facts=[boiler, beside], existing_assets=ExistingAssetRegister(assets=[asset, replace(asset, subject=BoilerPlans.PLACE)]),
            port_energies=PortEnergies(
                ports=(
                    PortEnergy(
                        BoilerPlans.PLACE, "FuelIn", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.PELLETS,
                        None, "FuelMeter", PeerKind.METER, 3.0,
                    ),
                ),
                loop_tags=(LoopTag(BoilerPlans.PLACE, "space_heating", EnergyBalanceCarrier.SPACE_HEATING_HEAT, True),),
            ),
        )

        [renamed] = ExchangedSubjects.in_stages([replace(stage, inputs=inputs)], [{BoilerPlans.PLACE: BoilerPlans.STAGE_1}])

        assert [item.subject for item in renamed.inputs.cost_facts] == [BoilerPlans.STAGE_1, "flue"]
        assert renamed.inputs.cost_facts[1].facts.share_is_beside_subject == BoilerPlans.STAGE_1
        assert renamed.inputs.port_energies is not None
        assert renamed.inputs.port_energies.ports[0].subject == BoilerPlans.STAGE_1
        assert renamed.inputs.port_energies.loop_tags[0].subject == BoilerPlans.STAGE_1
        assert renamed.inputs.existing_assets is not None
        assert [entry.subject for entry in renamed.inputs.existing_assets.assets] == [None, BoilerPlans.STAGE_1]
        assert renamed.inputs.component_sources == {BoilerPlans.STAGE_1: BoilerPlans.source(ComponentType.PELLET_HEATER)}

    def test_every_list_of_a_stage_record_is_renamed(self) -> None:
        """A boiler without a price, or one that costs nothing, keeps that mark under its new name; the subject it replaces keeps its old one."""
        boiler, names = BoilerPlans.PLACE, {BoilerPlans.PLACE: BoilerPlans.STAGE_1}
        record = EconomicsStageRecord(
            measures=(BoilerPlans.MEASURE,), subjects={boiler: BoilerPlans.MEASURE, "windows": "windows"},
            unpriced_subjects=(boiler, "windows"), costless_subjects=(boiler,), subject_notes={boiler: "a note"},
            replaces_subjects={boiler: [boiler]}, energy_effect_not_simulated=(), catalogue=StageCatalogue((), (), {}),
            devices={boiler: HeatGeneratorDevice("pellet_heating")},
        )

        renamed = ExchangedSubjects.in_record(record, names)

        assert renamed == replace(
            record, subjects={BoilerPlans.STAGE_1: BoilerPlans.MEASURE, "windows": "windows"}, unpriced_subjects=(BoilerPlans.STAGE_1, "windows"),
            costless_subjects=(BoilerPlans.STAGE_1,), subject_notes={BoilerPlans.STAGE_1: "a note"}, replaces_subjects={BoilerPlans.STAGE_1: [boiler]},
            devices={BoilerPlans.STAGE_1: HeatGeneratorDevice("pellet_heating")},
        )


class TestStageDeviceRecords:
    """Device identities in `EconomicsStageRecord` (schema version 3) round-trip and compare accurately."""

    def test_heat_generator_continuation(self) -> None:
        """Two heat generators continue each other only when their catalogue system type matches."""
        ashp = HeatGeneratorDevice("air_source_heat_pump")
        gshp = HeatGeneratorDevice("ground_source_heat_pump")

        assert ashp.continued_by(HeatGeneratorDevice("air_source_heat_pump"))
        assert not ashp.continued_by(gshp)
        assert not ashp.continued_by(BatteryDevice(5.0, 2500.0))
        assert StageDevices.from_json(ashp.to_json(), "devices.hp") == ashp

    def test_battery_continuation(self) -> None:
        """Two batteries continue each other only when both rated capacity and power agree."""
        low_power = BatteryDevice(5.0, 2500.0)
        high_power = BatteryDevice(5.0, 5000.0)
        larger = BatteryDevice(10.0, 2500.0)

        assert low_power.continued_by(BatteryDevice(5.0, 2500.0))
        assert not low_power.continued_by(high_power)
        assert not low_power.continued_by(larger)
        assert StageDevices.from_json(high_power.to_json(), "devices.bat") == high_power

    @pytest.mark.parametrize(
        "before, now, expected",
        [
            ({"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000},
             {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000}, True),
            ({"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000},
             {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 50, "power_in_watt": 5500}, True),
            ({"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 50, "power_in_watt": 3000},
             {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000}, False),
            ({"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 50, "power_in_watt": 3000},
             {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3500}, False),
            ({"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000},
             {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3500}, False),
            ({"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000, "condition": "good"},
             {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 50, "power_in_watt": 5500, "condition": "medium"}, False),
            ({"azimuth_in_degree": 180, "tilt_in_degree": 30, "power_in_watt": 3000, "installation_year": 2017},
             {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000, "installation_year": 2017}, True),
            ({"power_in_watt": 2400}, {"power_in_watt": 5000}, False),
            ({}, {}, True),
            ({}, {"power_in_watt": 3000}, False),
        ],
    )
    def test_pv_array_continuation(self, before: Dict[str, Any], now: Dict[str, Any], expected: bool) -> None:
        """Equal records keep, larger share with more power extends, and any other difference replaces the modules."""
        first, second = PvArrayDevice(before), PvArrayDevice(now)

        assert first.continued_by(second) is expected
        assert StageDevices.from_json(first.to_json(), "devices.pv") == first

    @pytest.mark.parametrize(
        "raw, expected_path",
        [
            ("not-an-object", "economics_stage.devices.x"),
            ({"kind": "unknown"}, "economics_stage.devices.x.kind"),
            ({"kind": "heat_generator", "type_of_system": ""}, "economics_stage.devices.x.type_of_system"),
            ({"kind": "battery", "capacity_in_kwh": 0, "power_in_watt": 2500}, "economics_stage.devices.x.capacity_in_kwh"),
            ({"kind": "battery", "capacity_in_kwh": True, "power_in_watt": 2500}, "economics_stage.devices.x.capacity_in_kwh"),
            ({"kind": "battery", "capacity_in_kwh": 5.0, "power_in_watt": -100}, "economics_stage.devices.x.power_in_watt"),
            ({"kind": "pv_array", "face": []}, "economics_stage.devices.x.face"),
        ],
    )
    def test_malformed_device_record_is_refused_with_path(self, raw: Any, expected_path: str) -> None:
        """A malformed device entry fails fast naming the offending field path."""
        with pytest.raises(StageRecordError, match=expected_path):
            StageDevices.from_json(raw, "economics_stage.devices.x")

    def test_stage_record_without_devices_is_refused(self, tmp_path: Path) -> None:
        """A schema-version-3 record missing `devices` is refused naming `economics_stage.devices`."""
        StageReports.write(tmp_path)
        report = json.loads((tmp_path / "mapping_report.json").read_text(encoding="utf-8"))
        del report[EconomicsStageRecord.KEY][EconomicsStageRecord.DEVICES_KEY]

        with pytest.raises(StageRecordError, match="economics_stage.devices"):
            EconomicsStageRecord.from_report(report)


class TestSameClassExchangesAndReadditions:
    """Stage-against-stage detection of same-class device exchanges and removed-then-re-added devices."""

    @staticmethod
    def _record(devices: Dict[str, StageDevice]) -> EconomicsStageRecord:
        return EconomicsStageRecord(
            measures=(), subjects={}, unpriced_subjects=(), costless_subjects=(), subject_notes={},
            replaces_subjects={}, energy_effect_not_simulated=(), catalogue=StageCatalogue((), (), {}), devices=devices,
        )

    def test_same_class_different_device_is_exchanged(self) -> None:
        """Air-source HP in stage 1 and ground-source HP in stage 2 (same name and class) get distinct subjects."""
        hp = "heating-HeatPump"
        s0 = Stage(state_inputs([(BoilerPlans.PLACE, ComponentType.GAS_HEATER, 15.0, 6000.0)], 1000.0), 0, "baseline")
        s1 = Stage(state_inputs([(hp, ComponentType.HEAT_PUMP, 11.4, 16000.0)], 1000.0), 0, "stage 1")
        s2 = Stage(state_inputs([(hp, ComponentType.HEAT_PUMP, 11.4, 16000.0)], 1000.0), 5, "stage 2")
        records = [
            self._record({BoilerPlans.PLACE: HeatGeneratorDevice("conventional_gas_heating")}),
            self._record({hp: HeatGeneratorDevice("air_source_heat_pump")}),
            self._record({hp: HeatGeneratorDevice("ground_source_heat_pump")}),
        ]

        assert ExchangedSubjects.names_by_stage([s0, s1, s2], records) == ({}, {}, {hp: f"{hp}#exchange_stage2"})

    def test_removed_and_readded_device_gets_new_subject(self) -> None:
        """A subject present in stage 0, absent in stage 1, and back in stage 2 is renamed and paid again (Option A)."""
        pv = "pv-azimuth_180_tilt_30-PVSystem"
        face = PvArrayDevice({"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000})
        s0 = Stage(state_inputs([(pv, ComponentType.PV, 3.0, 3600.0)], 1000.0), 0, "baseline")
        s1 = Stage(state_inputs([], 1000.0), 2, "stage 1")
        s2 = Stage(state_inputs([(pv, ComponentType.PV, 3.0, 3600.0)], 1000.0), 4, "stage 2")
        s3 = Stage(state_inputs([(pv, ComponentType.PV, 3.0, 3600.0)], 1000.0), 6, "stage 3")
        records = [self._record({pv: face}), self._record({}), self._record({pv: face}), self._record({pv: face})]

        assert ExchangedSubjects.names_by_stage([s0, s1, s2, s3], records) == (
            {}, {}, {pv: f"{pv}#exchange_stage2"}, {pv: f"{pv}#exchange_stage2"},
        )

    def test_kept_existing_asset_is_not_bound_to_readded_subject(self) -> None:
        """A building asset with no `replaced_by_asset_classes` is not renamed onto a re-added subject, so stage 2 pays for it."""
        pv = "pv-azimuth_180_tilt_30-PVSystem"
        building_asset = replace(inventory_register().assets[0], asset_class=ComponentType.PV, subject=pv, replaced_by_asset_classes=[])
        s0 = Stage(state_inputs([(pv, ComponentType.PV, 3.0, 3600.0)], 1000.0, ExistingAssetRegister([building_asset])), 0, "baseline")
        s1 = Stage(state_inputs([], 1000.0, ExistingAssetRegister([building_asset])), 2, "stage 1")
        s2 = Stage(state_inputs([(pv, ComponentType.PV, 3.0, 3600.0)], 1000.0, ExistingAssetRegister([building_asset])), 4, "stage 2")

        names = ExchangedSubjects.names_by_stage([s0, s1, s2])
        renamed = ExchangedSubjects.in_stages([s0, s1, s2], names)

        assert names == ({}, {}, {pv: f"{pv}#exchange_stage2"})
        assert renamed[2].inputs.existing_assets is not None
        assert renamed[2].inputs.existing_assets.assets[0].subject == pv

    def test_records_length_mismatch_raises(self) -> None:
        """Passing fewer records than stages fails fast instead of silently truncating."""
        stages = [BoilerPlans.stage(BoilerPlans.OLD_GAS), BoilerPlans.stage(BoilerPlans.NEW_GAS)]
        with pytest.raises(ValueError, match="records has 1 entries, expected 2"):
            ExchangedSubjects.names_by_stage(stages, [self._record({})])
