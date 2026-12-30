"""A plan that puts another device in the place of the old one shows the two devices as two rows.

A composed energy system calls the gas boiler of today and the pellet boiler of a later stage "heating-Boiler". The plans here
have such a boiler and nothing else, are written as stage directories and are priced with the `staged` command, as a backend
does it.
"""

import json
import math
import re
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

import pytest

from hisim.config import AddressStep, ComponentID, DisplayConfig
from hisim.contracts.kpi_structure import KpiSource
from hisim.contracts.port_energies import LoopTag, MeterEnergy, PeerKind, PortEnergies, PortEnergy
from hisim.economics.__main__ import main
from hisim.economics.exports import ExportFileNames
from hisim.economics.facts import ExistingAssetRegister
from hisim.economics.parameters import EconomicParameters
from hisim.economics.results import EvaluationMatrix
from hisim.economics.serialization import write_inputs
from hisim.economics.staged import Stage, StagedEvaluationError
from hisim.economics.staged_exchanges import ExchangedSubjects
from hisim.economics.staged_parameters import ParameterKeys
from hisim.economics.staged_record import (
    BatteryDevice,
    DeviceKind,
    EconomicsStageRecord,
    HeatGeneratorDevice,
    PvArrayDevice,
    StageCatalogue,
    StageDevice,
    StageDevices,
    StageRecordError,
    StageRecordFields,
)
from hisim.economics.subsidies import BenefitKind, PayoutKind, ShareBenefit, SubsidyCatalog
from hisim.loadtypes import ComponentType, EnergyBalanceCarrier, EnergyRole
from hisim.renovisor.economics import EconomicsStageRecords
from hisim.renovisor.report import MappingReport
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
            stored_evaluation = {EvaluationMatrix.SCHEMA_VERSION_KEY: EvaluationMatrix.SCHEMA_VERSION, "brownfield_net": {"parameters": stored.to_dict()}}
            (directory / ExportFileNames.LIFECYCLE_COSTS_FILE_NAME).write_text(json.dumps(stored_evaluation), encoding="utf-8")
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


class DevicePlans:
    """Builds plans whose stages have one device or none, with the record that says which device it is."""

    HEAT_PUMP: ClassVar[str] = "heating-HeatPump"
    BATTERY: ClassVar[str] = "battery-battery-Battery"
    ARRAY: ClassVar[str] = "pv-azimuth_180_tilt_30-PVSystem"
    #: 3 kW on a quarter of the south face.
    FACE: ClassVar[PvArrayDevice] = PvArrayDevice({"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000})

    @staticmethod
    def record(devices: Mapping[str, StageDevice]) -> EconomicsStageRecord:
        """Return a stage's record that says nothing but which devices the stage has."""
        return EconomicsStageRecord(
            measures=(), subjects={}, unpriced_subjects=(), costless_subjects=(), subject_notes={},
            replaces_subjects={}, energy_effect_not_simulated=(), catalogue=StageCatalogue((), (), {}), devices=devices,
        )

    @staticmethod
    def names(subject: str, asset_class: ComponentType, sizes: Sequence[Optional[float]], devices: Sequence[Optional[StageDevice]]) -> List[Dict[str, str]]:
        """Return the new names of every stage of a plan with one device.

        Args:
            subject: The device's place in the house.
            asset_class: Its asset class.
            sizes: Its size in every stage, None in a stage without it.
            devices: What the record of every stage says about it, None where it says nothing.
        """
        stages = [
            Stage(state_inputs([] if size is None else [(subject, asset_class, size, 1000.0)], 1000.0), 2 * index, f"stage {index}")
            for index, size in enumerate(sizes)
        ]
        records = [DevicePlans.record({} if device is None else {subject: device}) for device in devices]
        return list(ExchangedSubjects.names_by_stage(stages, records))


class TestTheNames:
    """`ExchangedSubjects` on its own."""

    def test_a_plan_without_an_exchange_is_returned_as_it_was(self) -> None:
        """No stage has a new name, so every stage is the same object."""
        stages = [BoilerPlans.stage(BoilerPlans.OLD_GAS), BoilerPlans.stage(BoilerPlans.NEW_GAS)]

        names = ExchangedSubjects.names_by_stage(stages, [DevicePlans.record({}), DevicePlans.record({})])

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
                    PortEnergy(
                        "Tank", "HeatIn", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT,
                        None, BoilerPlans.PLACE, PeerKind.COMPONENT, 2.5,
                    ),
                ),
                loop_tags=(LoopTag(BoilerPlans.PLACE, "space_heating", EnergyBalanceCarrier.SPACE_HEATING_HEAT, True),),
                meters=(MeterEnergy("FuelMeter", EnergyBalanceCarrier.PELLETS, "Fuel", None, 3.0, 0.0, agrees=True),),
            ),
        )

        [renamed] = ExchangedSubjects.in_stages([replace(stage, inputs=inputs)], [{BoilerPlans.PLACE: BoilerPlans.STAGE_1}])

        assert [item.subject for item in renamed.inputs.cost_facts] == [BoilerPlans.STAGE_1, "flue"]
        assert renamed.inputs.cost_facts[1].facts.share_is_beside_subject == BoilerPlans.STAGE_1
        assert inputs.port_energies is not None
        fuel_in, heat_in = inputs.port_energies.ports
        [loop] = inputs.port_energies.loop_tags
        assert renamed.inputs.port_energies == PortEnergies(
            ports=(replace(fuel_in, subject=BoilerPlans.STAGE_1), replace(heat_in, peer=BoilerPlans.STAGE_1)),
            loop_tags=(replace(loop, subject=BoilerPlans.STAGE_1),),
            meters=inputs.port_energies.meters,
        )
        assert renamed.inputs.existing_assets is not None
        assert [entry.subject for entry in renamed.inputs.existing_assets.assets] == [None, BoilerPlans.STAGE_1]
        assert renamed.inputs.component_sources == {BoilerPlans.STAGE_1: BoilerPlans.source(ComponentType.PELLET_HEATER)}

    def test_the_port_record_follows_the_new_name(self) -> None:
        """The boiler's ports, the port of the tank it heats and its loop are renamed; a meter that has its name is not."""
        boiler, tank = BoilerPlans.PLACE, "Tank"
        ports = [
            PortEnergy(boiler, "HeatOut", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, None, tank, PeerKind.COMPONENT, 9.0),
            PortEnergy(tank, "HeatIn", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, None, boiler, PeerKind.COMPONENT, 9.0),
            PortEnergy(tank, "Pump", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, None, boiler, PeerKind.METER, 1.0),
        ]
        tags = [LoopTag(name, "loop", EnergyBalanceCarrier.SPACE_HEATING_HEAT, supplies=name == boiler) for name in (boiler, tank)]
        stage = BoilerPlans.stage(BoilerPlans.PELLET)
        inputs = replace(stage.inputs, port_energies=PortEnergies(ports=tuple(ports), loop_tags=tuple(tags)))

        [renamed] = ExchangedSubjects.in_stages([replace(stage, inputs=inputs)], [{boiler: BoilerPlans.STAGE_1}])

        record = renamed.inputs.port_energies
        assert record is not None
        assert [(port.subject, port.peer) for port in record.ports] == [(BoilerPlans.STAGE_1, tank), (tank, BoilerPlans.STAGE_1), (tank, boiler)]
        assert [tag.subject for tag in record.loop_tags] == [BoilerPlans.STAGE_1, tank]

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


class TestStageDevices:
    """Which device a stage has: the values it takes, the way into the record and out of it, and when it is still the same one."""

    def test_heat_generator_continuation(self) -> None:
        """Two heat generators continue each other only when their type matches."""
        air_source = HeatGeneratorDevice("air_source_heat_pump")

        assert air_source.continued_by(HeatGeneratorDevice("air_source_heat_pump"))
        assert not air_source.continued_by(HeatGeneratorDevice("ground_source_heat_pump"))
        assert not air_source.continued_by(BatteryDevice(capacity_in_kwh=5.0, power_in_watt=2500.0))
        assert not BatteryDevice(capacity_in_kwh=5.0, power_in_watt=2500.0).continued_by(air_source)

    @pytest.mark.parametrize(
        "capacity_in_kwh, power_in_watt, is_continued",
        [
            pytest.param(5.0, 2500.0, True, id="the same battery"),
            pytest.param(4.999999999999999, 2500.0000000000005, True, id="the same battery after rounding"),
            pytest.param(10.0, 5000.0, True, id="more capacity, more power"),
            pytest.param(10.0, 2500.0, True, id="more capacity, the same power"),
            pytest.param(10.0, 2499.9999999999995, True, id="more capacity, the same power after rounding"),
            pytest.param(10.0, 2000.0, False, id="more capacity, less power"),
            pytest.param(5.0, 5000.0, False, id="the same capacity, more power"),
            pytest.param(5.0, 2000.0, False, id="the same capacity, less power"),
            pytest.param(4.0, 2500.0, False, id="less capacity, the same power"),
            pytest.param(4.0, 5000.0, False, id="less capacity, more power"),
        ],
    )
    def test_battery_continuation(self, capacity_in_kwh: float, power_in_watt: float, is_continued: bool) -> None:
        """After 5 kWh with 2,500 W, more capacity is added to the battery unless its power falls; anything else is another one."""
        now = BatteryDevice(capacity_in_kwh=capacity_in_kwh, power_in_watt=power_in_watt)

        assert BatteryDevice(capacity_in_kwh=5.0, power_in_watt=2500.0).continued_by(now) is is_continued

    @pytest.mark.parametrize(
        "changed, is_continued",
        [
            pytest.param({}, True, id="kept"),
            pytest.param({"used_area_in_percent": 50, "power_in_watt": 5500}, True, id="extended"),
            pytest.param({"used_area_in_percent": 50}, False, id="exchanged"),
        ],
    )
    def test_pv_array_continuation(self, changed: Dict[str, Any], is_continued: bool) -> None:
        """Modules that are kept or extended are the same array, exchanged ones are not (`SolarFaceRecords.change`)."""
        assert DevicePlans.FACE.continued_by(PvArrayDevice({**DevicePlans.FACE.face, **changed})) is is_continued
        assert not DevicePlans.FACE.continued_by(HeatGeneratorDevice("air_source_heat_pump"))

    @pytest.mark.parametrize(
        "device, document",
        [
            (HeatGeneratorDevice("oil_heating"), {"kind": "heat_generator", "type_of_system": "oil_heating"}),
            (BatteryDevice(capacity_in_kwh=5, power_in_watt=2500), {"kind": "battery", "capacity_in_kwh": 5.0, "power_in_watt": 2500.0}),
            (
                PvArrayDevice({"power_in_watt": 3000, "condition": "good", "installation_year": 2017}),
                {"kind": "pv_array", "face": {"condition": "good", "installation_year": 2017, "power_in_watt": 3000}},
            ),
            (PvArrayDevice({}), {"kind": "pv_array", "face": {}}),
        ],
        ids=["heat generator", "battery", "array", "array nobody described"],
    )
    def test_a_device_is_written_and_read_back(self, device: StageDevice, document: Dict[str, Any]) -> None:
        """What a device writes is plain JSON, and reading it gives an equal device."""
        assert device.to_json() == document
        assert StageDevices.from_json(json.loads(json.dumps(document)), "devices.x") == device
        assert StageDevices.map_from_json(StageDevices.map_to_json({"b": device, "a": device}), "devices") == {"a": device, "b": device}

    def test_every_kind_can_be_read(self) -> None:
        """A kind added to the list without a class that reads it would stop the reader with a KeyError."""
        assert set(StageDevices.BY_KIND) == set(DeviceKind)

    def test_an_array_keeps_its_own_read_only_copy_of_the_record(self) -> None:
        """Neither the dict it was made from nor its own field can change which array it is, and it can stand in a set."""
        record = {"power_in_watt": 3000}
        array = PvArrayDevice(record)
        record["power_in_watt"] = 5500

        assert array.face == {"power_in_watt": 3000}
        with pytest.raises(TypeError):
            array.face["power_in_watt"] = 5500  # type: ignore[index]  # a mapping has no item assignment, which this shows at run time
        assert {array, PvArrayDevice({"power_in_watt": 3000})} == {array}

    @pytest.mark.parametrize(
        "raw, refusal",
        [
            pytest.param("not-an-object", " is not an object", id="no object"),
            pytest.param({"kind": "unknown"}, ".kind is 'unknown'", id="unknown kind"),
            pytest.param({"kind": "heat_generator", "type_of_system": ""}, ".type_of_system is ''", id="empty type"),
            pytest.param({"kind": "heat_generator"}, ".type_of_system is None", id="no type"),
            pytest.param({"kind": "battery", "power_in_watt": 2500}, ".capacity_in_kwh is None", id="no capacity"),
            pytest.param({"kind": "battery", "capacity_in_kwh": 0, "power_in_watt": 2500}, ".capacity_in_kwh is 0, not a positive", id="capacity 0"),
            pytest.param({"kind": "battery", "capacity_in_kwh": True, "power_in_watt": 2500}, ".capacity_in_kwh is True", id="boolean capacity"),
            pytest.param({"kind": "battery", "capacity_in_kwh": "5", "power_in_watt": 2500}, ".capacity_in_kwh is '5'", id="capacity as text"),
            pytest.param({"kind": "battery", "capacity_in_kwh": math.nan, "power_in_watt": 2500}, ".capacity_in_kwh is nan", id="capacity NaN"),
            pytest.param({"kind": "battery", "capacity_in_kwh": 5.0, "power_in_watt": math.inf}, ".power_in_watt is inf", id="infinite power"),
            pytest.param({"kind": "battery", "capacity_in_kwh": 5.0, "power_in_watt": 10**400}, ".power_in_watt is 1000", id="power of 401 digits"),
            pytest.param({"kind": "battery", "capacity_in_kwh": 5.0, "power_in_watt": -100}, ".power_in_watt is -100, not a positive", id="negative power"),
            pytest.param({"kind": "pv_array", "face": []}, ".face is [], not an object", id="face as a list"),
            pytest.param({"kind": "pv_array"}, ".face is None, not an object", id="no face"),
            pytest.param({"kind": "pv_array", "face": {"used_area_in_percent": 25}}, ".face.power_in_watt is missing", id="face without power"),
            pytest.param({"kind": "pv_array", "face": {"power_in_watt": "3000"}}, ".face.power_in_watt is '3000'", id="face power as text"),
            pytest.param({"kind": "pv_array", "face": {"power_in_watt": 10**400}}, ".face.power_in_watt is 1000", id="face power of 401 digits"),
            pytest.param({"kind": "pv_array", "face": {"power_in_watt": -5}}, ".face.power_in_watt is -5, not a positive", id="negative face power"),
            pytest.param(
                {"kind": "pv_array", "face": {"power_in_watt": 3000, "used_area_in_percent": -20}}, ".face.used_area_in_percent is -20", id="negative share",
            ),
            pytest.param({"kind": "pv_array", "face": {"power_in_watt": 3000, "azimuth_in_degree": "south"}}, ".face.azimuth_in_degree is 'south'", id="azimuth as text"),
            pytest.param({"kind": "pv_array", "face": {"power_in_watt": 3000, "condition": None}}, ".face.condition is None", id="face with a null"),
            pytest.param({"kind": "pv_array", "face": {"power_in_watt": 3000, "condition": ["good"]}}, ".face.condition is ['good']", id="face with a list"),
            pytest.param({"kind": "pv_array", "face": {"power_in_watt": 3000, "condition": ""}}, ".face.condition is ''", id="face with an empty word"),
        ],
    )
    def test_malformed_device_record_is_refused_with_path(self, raw: Any, refusal: str) -> None:
        """A malformed device entry fails fast naming the offending field path."""
        with pytest.raises(StageRecordError, match=re.escape(f"economics_stage.devices.x{refusal}")):
            StageDevices.from_json(raw, "economics_stage.devices.x")

    def test_a_device_made_in_code_is_checked_like_one_that_is_read(self) -> None:
        """No writer can put a device into a record that the reader would refuse."""
        with pytest.raises(StageRecordError, match="type_of_system"):
            HeatGeneratorDevice("")
        with pytest.raises(StageRecordError, match="capacity_in_kwh"):
            BatteryDevice(capacity_in_kwh=-5.0, power_in_watt=2500.0)
        with pytest.raises(StageRecordError, match="power_in_watt"):
            replace(BatteryDevice(capacity_in_kwh=5.0, power_in_watt=2500.0), power_in_watt=0.0)
        with pytest.raises(StageRecordError, match="face.power_in_watt"):
            PvArrayDevice({"power_in_watt": math.nan})

    def test_the_numbers_of_a_record(self) -> None:
        """A whole number becomes a float; zero is finite and not positive."""
        assert StageRecordFields.positive_number(5, "x") == 5.0
        assert StageRecordFields.finite_number(0, "x") == 0.0
        with pytest.raises(StageRecordError, match="x is 0, not a positive number"):
            StageRecordFields.positive_number(0, "x")
        with pytest.raises(StageRecordError, match="x is nan, not a finite number"):
            StageRecordFields.finite_number(math.nan, "x")

    def test_stage_record_without_devices_is_refused(self, tmp_path: Path) -> None:
        """A record missing `devices` is refused naming `economics_stage.devices`, and so is a mapping report missing them."""
        StageReports.write(tmp_path)
        report = json.loads((tmp_path / "mapping_report.json").read_text(encoding="utf-8"))
        without_devices = {key: value for key, value in report.items() if key != MappingReport.DEVICES_FIELD}
        del report[EconomicsStageRecord.KEY][EconomicsStageRecord.DEVICES_KEY]

        with pytest.raises(StageRecordError, match="economics_stage.devices"):
            EconomicsStageRecord.from_report(report)
        with pytest.raises(KeyError, match="devices"):
            EconomicsStageRecords.completed(without_devices)


class TestSameClassExchangesAndReadditions:
    """Stage-against-stage detection of same-class device exchanges and removed-then-re-added devices."""

    def test_same_class_different_device_is_exchanged(self) -> None:
        """An air-source heat pump, then a ground-source one of the same size, which then stays: the second one has a subject of its own."""
        air, ground = HeatGeneratorDevice("air_source_heat_pump"), HeatGeneratorDevice("ground_source_heat_pump")
        exchanged = {DevicePlans.HEAT_PUMP: "heating-HeatPump#exchange_stage2"}

        assert DevicePlans.names(DevicePlans.HEAT_PUMP, ComponentType.HEAT_PUMP, [None, 11.4, 11.4, 11.4], [None, air, ground, ground]) == [
            {}, {}, exchanged, exchanged,
        ]

    def test_a_battery_that_grows_keeps_its_subject(self) -> None:
        """5 kWh, then 10 kWh with twice the power: the staged evaluation splits off what is added (`IncrementSubjects`)."""
        small, large = BatteryDevice(capacity_in_kwh=5.0, power_in_watt=2500.0), BatteryDevice(capacity_in_kwh=10.0, power_in_watt=5000.0)

        assert DevicePlans.names(DevicePlans.BATTERY, ComponentType.BATTERY, [None, 5.0, 10.0], [None, small, large]) == [{}, {}, {}]
        assert DevicePlans.names(DevicePlans.BATTERY, ComponentType.BATTERY, [None, 10.0, 5.0], [None, large, small]) == [
            {}, {}, {DevicePlans.BATTERY: "battery-battery-Battery#exchange_stage2"},
        ]

    @pytest.mark.parametrize("size_while_away", [None, 0.0], ids=["not in the stage", "declared with 0 kWp"])
    def test_removed_and_readded_device_gets_new_subject(self, size_while_away: Optional[float]) -> None:
        """An array present in stage 0, not installed in stage 1 and back in stage 2 is renamed there, and keeps that name."""
        renamed = {DevicePlans.ARRAY: "pv-azimuth_180_tilt_30-PVSystem#exchange_stage2"}
        face = DevicePlans.FACE

        assert DevicePlans.names(DevicePlans.ARRAY, ComponentType.PV, [3.0, size_while_away, 3.0, 3.0], [face, None, face, face]) == [{}, {}, renamed, renamed]

    @pytest.mark.parametrize("replaced_by", [[], [ComponentType.PV]], ids=["kept beside the plan", "replaced by the plan"])
    def test_the_buildings_entry_does_not_answer_an_array_that_comes_back(self, replaced_by: List[ComponentType]) -> None:
        """The building's old array went in stage 1, so its entry keeps its own name in stage 2 and the array of stage 2 is bought."""
        pv = DevicePlans.ARRAY
        entry = replace(inventory_register().assets[0], asset_class=ComponentType.PV, subject=pv, replaced_by_asset_classes=replaced_by)
        register, part = ExistingAssetRegister([entry]), (pv, ComponentType.PV, 3.0, 3600.0)
        stages = [Stage(state_inputs(parts, 1000.0, register), 2 * index, f"stage {index}") for index, parts in enumerate([[part], [], [part], [part]])]
        records = [DevicePlans.record({pv: DevicePlans.FACE} if stage.inputs.cost_facts else {}) for stage in stages]
        names = ExchangedSubjects.names_by_stage(stages, records)

        registers = [stage.inputs.existing_assets for stage in ExchangedSubjects.in_stages(stages, names)]

        assert names == ({}, {}, {pv: f"{pv}#exchange_stage2"}, {pv: f"{pv}#exchange_stage2"})
        assert registers[2] == register
        if not replaced_by:
            assert registers[3] == register

    @pytest.mark.parametrize(
        "subject, asset_class, devices, stage",
        [
            pytest.param(DevicePlans.HEAT_PUMP, ComponentType.HEAT_PUMP, [HeatGeneratorDevice("air_source_heat_pump"), None], 1, id="only the first heat pump"),
            pytest.param(DevicePlans.HEAT_PUMP, ComponentType.HEAT_PUMP, [None, HeatGeneratorDevice("air_source_heat_pump")], 1, id="only the second heat pump"),
            pytest.param(DevicePlans.BATTERY, ComponentType.BATTERY, [None, None], 0, id="no battery is described"),
            pytest.param(DevicePlans.ARRAY, ComponentType.PV, [DevicePlans.FACE, None], 1, id="an array is not described"),
            pytest.param(DevicePlans.ARRAY, ComponentType.PV, [HeatGeneratorDevice("oil_heating")] * 2, 0, id="an array is described as a boiler"),
        ],
    )
    def test_a_stage_that_does_not_say_which_device_it_has_is_refused(
        self, subject: str, asset_class: ComponentType, devices: List[Optional[StageDevice]], stage: int
    ) -> None:
        """Taken for the same device it would cost nothing, taken for another one it would be paid twice; so the plan is refused."""
        with pytest.raises(StagedEvaluationError, match=re.escape(f"stage #{stage} ('stage {stage}') has the part {subject!r}")):
            DevicePlans.names(subject, asset_class, [5.0, 5.0], devices)

    def test_a_part_no_record_describes_keeps_its_subject(self) -> None:
        """A hot-water cylinder has no device record in any stage and is the same one while its asset class is."""
        assert DevicePlans.names("dhw-DHWStorage", ComponentType.THERMAL_ENERGY_STORAGE, [200.0, 200.0], [None, None]) == [{}, {}]
