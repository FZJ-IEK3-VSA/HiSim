"""The energy manager of a RenoVisor house without a battery: which houses have one, what it costs and what it does on a sunny day."""

import copy
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Tuple

import pytest

from hisim.economics.bridge import CostlessPart
from hisim.loadtypes import ComponentType, Units
from hisim.renovisor.apply import apply
from hisim.renovisor.capabilities import Probe, ProbeSet
from hisim.renovisor.economics import MainSubjects, RealizedTwin
from hisim.renovisor.economics_only import EconomicsOnly
from hisim.renovisor.energy_management import EnergyManagement
from hisim.renovisor.request import Request
from hisim.renovisor.translate import TranslatedSystem
from hisim.renovisor.vocabulary import HeatGenerator, ReportStatus
from hisim.renovisor.whitelist import Whitelist
from tests.renovisor.test_air_conditioning import OneDay
from tests.renovisor.test_translate import baseline, translate


class Houses:
    """Houses with the measure, by their heat generator and their devices."""

    #: The name of the energy manager in the translated file.
    MANAGER: ClassVar[str] = "control-EMS"
    OCCURRENCES: ClassVar[str] = "already_performed_measures"
    #: The faces of the arrays: one of 8 kW, an array that states nothing, and no array.
    EIGHT_KILOWATT: ClassVar[Tuple[Mapping[str, Any], ...]] = ({"power_in_watt": 8000},)
    UNSTATED: ClassVar[Tuple[Mapping[str, Any], ...]] = ()
    NO_ARRAY: ClassVar[None] = None
    BATTERY: ClassVar[Mapping[str, Any]] = {"capacity_in_kwh": 8}

    @classmethod
    def house(
        cls, generator: HeatGenerator, *, faces: Optional[Tuple[Mapping[str, Any], ...]] = UNSTATED,
        battery: Optional[Mapping[str, Any]] = None, own: Any = None,
    ) -> Dict[str, Any]:
        """Return the mockup's house with the generator and the devices; `own` is what the inventory says of the measure."""
        photovoltaics = None if faces is None else {"faces": [dict(face) for face in faces]} if faces else {}
        return baseline(
            {
                f"{cls.OCCURRENCES}.heating_system.type_of_system": generator.value,
                f"{cls.OCCURRENCES}.photovoltaic_system": photovoltaics,
                f"{cls.OCCURRENCES}.battery_system": battery,
                f"{cls.OCCURRENCES}.{EnergyManagement.MEASURE}": own,
            }
        )

    @staticmethod
    def planned(document: Mapping[str, Any], *others: Mapping[str, Any]) -> Dict[str, Any]:
        """Return a document whose package holds the measure and others beside it."""
        with_plan = copy.deepcopy(dict(document))
        with_plan["package"]["measures"] = [{"id": EnergyManagement.MEASURE, "options": {}}, *copy.deepcopy(list(others))]
        return with_plan

    @classmethod
    def with_control(cls, house: Mapping[str, Any], *, own: Optional[str] = None, plan: Optional[str] = None) -> Dict[str, Any]:
        """Return the house with a heating control of the type `own` in place, and one of the type `plan` as the only planned measure."""
        document = copy.deepcopy(dict(house))
        if own is not None:
            document["home_inventory"][cls.OCCURRENCES][EnergyManagement.CONTROLS_MEASURE] = {"type_of_system": own}
        document["package"]["measures"] = [] if plan is None else [{"id": EnergyManagement.CONTROLS_MEASURE, "options": {"type_of_system": plan}}]
        return document

    @classmethod
    def control_line(cls, system: TranslatedSystem) -> Tuple[ReportStatus, Optional[str], Optional[str], Any]:
        """Return status, note, target and value of the report's line on the heating control in place."""
        line = system.report.line(f"home_inventory.{cls.OCCURRENCES}.{EnergyManagement.CONTROLS_MEASURE}.type_of_system")
        assert line is not None
        return line.status, line.note, line.target, line.value

    @staticmethod
    def imports(system: TranslatedSystem) -> List[str]:
        """Return which of the array, the battery and the energy manager the file has."""
        return [name for name in ("pv", "battery", "control") if name in system.model.imports]


@pytest.mark.base
class TestWhichHousesHaveOne:
    """A house with a heat pump and photovoltaics; a battery brings an energy manager anyway."""

    @pytest.mark.parametrize("generator", HeatGenerator.heat_pumps(), ids=lambda generator: generator.value)
    def test_a_heat_pump_beside_photovoltaics_gets_one(self, generator: HeatGenerator) -> None:
        """The measure adds the energy manager, whether the building has it already or a plan carries it out."""
        without = translate(Houses.house(generator))
        own = translate(Houses.house(generator, own={}))
        planned = translate(Houses.planned(Houses.house(generator)))

        assert Houses.imports(without) == ["pv"]
        assert Houses.imports(own) == Houses.imports(planned) == ["pv", "control"]
        assert own.model.components == planned.model.components
        line = own.report.line(f"home_inventory.{Houses.OCCURRENCES}.{EnergyManagement.MEASURE}")
        assert line is not None and (line.status, line.note) == (ReportStatus.APPROXIMATED, EnergyManagement.NOTE)
        assert planned.report.measures()[0]["status"] == ReportStatus.APPROXIMATED.value

    @pytest.mark.parametrize("battery", [None, Houses.BATTERY], ids=["no battery", "battery"])
    @pytest.mark.parametrize(
        "generator, faces",
        [
            (HeatGenerator.CONDENSING_GAS_HEATING, Houses.UNSTATED),
            (HeatGenerator.DISTRICT_HEATING, Houses.UNSTATED),
            (HeatGenerator.ELECTRIC_HEATING, Houses.UNSTATED),
            (HeatGenerator.CONDENSING_GAS_HEATING, Houses.NO_ARRAY),
        ],
        ids=["gas", "district heating", "electric heating", "gas without photovoltaics"],
    )
    def test_the_measure_changes_nothing_in_other_houses_and_says_so(
        self, generator: HeatGenerator, faces: Optional[Tuple[Mapping[str, Any], ...]], battery: Optional[Mapping[str, Any]]
    ) -> None:
        """The energy system is the one without the measure, nothing is bought, and the line is ``not_implemented_yet``."""
        house = Houses.house(generator, faces=faces, battery=battery)
        without, planned = translate(house), translate(Houses.planned(house))
        own = translate(Houses.house(generator, faces=faces, battery=battery, own={}))

        for system in (planned, own):
            assert (system.model.components, system.model.imports) == (without.model.components, without.model.imports)
        assert planned.report.measures()[0]["status"] == ReportStatus.NOT_IMPLEMENTED_YET.value
        assert EnergyManagement.MEASURE not in planned.report.to_json()["subjects"].values()
        line = own.report.line(f"home_inventory.{Houses.OCCURRENCES}.{EnergyManagement.MEASURE}")
        assert line is not None and line.status is ReportStatus.NOT_IMPLEMENTED_YET

    @pytest.mark.parametrize("in_plan", [True, False], ids=["planned", "in place"])
    def test_an_energy_management_system_as_heating_control_is_simulated(self, in_plan: bool) -> None:
        """The house is simulated as with the measure, the control pays for the energy manager, and its effect is not missing."""
        house = Houses.house(HeatGenerator.AIR_SOURCE_HEAT_PUMP)
        kind = EnergyManagement.MANAGING_CONTROLS
        system = translate(Houses.with_control(house, plan=kind) if in_plan else Houses.with_control(house, own=kind))
        report = system.report.to_json()

        assert Houses.imports(system) == ["pv", "control"]
        assert system.model.components == translate(Houses.planned(house)).model.components
        assert Houses.MANAGER in report["costless_subjects"]
        if in_plan:
            assert not report["energy_effect_not_simulated"] and len(report["measures"]) == 1
            line = report["measures"][0]
            assert (line["status"], line["note"]) == (ReportStatus.APPROXIMATED.value, EnergyManagement.CONTROLS_NOTE)
            assert "imports.control" in line["targets"]
            assert report["subjects"][Houses.MANAGER] == EnergyManagement.CONTROLS_MEASURE
        else:
            assert Houses.control_line(system) == (ReportStatus.APPROXIMATED, EnergyManagement.CONTROLS_NOTE, "imports.control", kind)

    @pytest.mark.parametrize("plan", ["energy_management_system", "smart_heating_control_system"])
    def test_a_control_in_place_that_is_replaced_ran_the_house_before_the_plan(self, plan: str) -> None:
        """Its line says that the plan takes its place, and not that an energy management system beside a heat pump is not simulated."""
        house = Houses.with_control(Houses.house(HeatGenerator.AIR_SOURCE_HEAT_PUMP), own=EnergyManagement.MANAGING_CONTROLS, plan=plan)
        assert Houses.control_line(translate(house))[:2] == (ReportStatus.APPROXIMATED, EnergyManagement.REPLACED_CONTROLS_NOTE)

    def test_a_control_in_place_of_no_stated_type_is_not_in_the_house_model(self) -> None:
        """`{}` says that the building has a heating control, and nothing of its type."""
        house = Houses.house(HeatGenerator.AIR_SOURCE_HEAT_PUMP)
        house["home_inventory"][Houses.OCCURRENCES][EnergyManagement.CONTROLS_MEASURE] = {}
        assert not apply(Request.parse(house), [], Whitelist.load()).house.get("temperature_control")

    @pytest.mark.parametrize(
        "generator, faces, kind",
        [
            (HeatGenerator.CONDENSING_GAS_HEATING, Houses.UNSTATED, "energy_management_system"),
            (HeatGenerator.AIR_SOURCE_HEAT_PUMP, Houses.NO_ARRAY, "energy_management_system"),
            (HeatGenerator.AIR_SOURCE_HEAT_PUMP, Houses.UNSTATED, "smart_heating_control_system"),
        ],
        ids=["gas", "without photovoltaics", "smart thermostat"],
    )
    def test_a_heating_control_with_nothing_to_shift_only_costs(
        self, generator: HeatGenerator, faces: Optional[Tuple[Mapping[str, Any], ...]], kind: str
    ) -> None:
        """The energy system is the one without the control, and the report says that its effect is missing, in a plan and in place."""
        house = Houses.house(generator, faces=faces)
        without, planned, own = (translate(Houses.with_control(house, **control)) for control in ({}, {"plan": kind}, {"own": kind}))
        for system in (planned, own):
            assert (system.model.components, system.model.imports) == (without.model.components, without.model.imports)
        assert planned.report.to_json()["energy_effect_not_simulated"] == [EnergyManagement.CONTROLS_MEASURE]
        assert Houses.control_line(own)[0] is ReportStatus.NOT_IMPLEMENTED_YET

    @pytest.mark.parametrize("generator", [HeatGenerator.AIR_SOURCE_HEAT_PUMP, HeatGenerator.CONDENSING_GAS_HEATING], ids=["heat pump", "gas"])
    @pytest.mark.parametrize("kind", ["energy_management_system", "smart_heating_control_system"])
    def test_the_type_of_a_planned_control_says_in_which_houses_it_is_simulated(self, kind: str, generator: HeatGenerator) -> None:
        """The capability document publishes the note of an energy management system, so it is the same in every house."""
        measures = translate(Houses.with_control(Houses.house(generator), plan=kind)).report.to_json()["measures"]
        note = EnergyManagement.CONTROLS_TYPE_NOTE if kind == EnergyManagement.MANAGING_CONTROLS else EconomicsOnly.PRICED_BY_NOTE
        assert [option["note"] for option in measures[0]["options"]] == [note]

    def test_a_smart_thermostat_beside_the_measure_is_not_the_energy_manager(self) -> None:
        """The measure brings the energy manager, so the thermostat's own effect is still missing."""
        house = Houses.house(HeatGenerator.AIR_SOURCE_HEAT_PUMP)
        control = {"id": EnergyManagement.CONTROLS_MEASURE, "options": {"type_of_system": "smart_heating_control_system"}}
        report = translate(Houses.planned(house, control)).report.to_json()
        assert report["energy_effect_not_simulated"] == [EnergyManagement.CONTROLS_MEASURE]

    def test_a_planned_thermostat_takes_the_energy_manager_away(self) -> None:
        """A smart thermostat in the place of the energy management system leaves nothing that runs the heat pump on solar power."""
        house = Houses.house(HeatGenerator.AIR_SOURCE_HEAT_PUMP)
        changed = Houses.with_control(house, own=EnergyManagement.MANAGING_CONTROLS, plan="smart_heating_control_system")
        assert Houses.imports(translate(changed)) == ["pv"]

    def test_a_house_that_says_it_has_none_is_understood(self) -> None:
        """``none`` in the inventory leaves the energy manager out and is ``used``."""
        system = translate(Houses.house(HeatGenerator.AIR_SOURCE_HEAT_PUMP, own="none"))
        line = system.report.line(f"home_inventory.{Houses.OCCURRENCES}.{EnergyManagement.MEASURE}")
        assert Houses.imports(system) == ["pv"]
        assert line is not None and line.status is ReportStatus.USED

    def test_the_package_as_a_whole_decides(self) -> None:
        """A gas house that gets a heat pump and photovoltaics in the same package gets the energy manager, in whatever order."""
        gas = Houses.house(HeatGenerator.CONDENSING_GAS_HEATING, faces=Houses.NO_ARRAY)
        others = (
            {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}},
            {"id": "photovoltaic_system", "options": {"faces": [dict(Houses.EIGHT_KILOWATT[0])]}},
        )
        document = Houses.planned(gas, *others)
        assert Houses.imports(translate(document)) == ["pv", "control"]
        document["package"]["measures"].reverse()
        assert Houses.imports(translate(document)) == ["pv", "control"]
        assert Houses.imports(translate(Houses.planned(gas, others[1]))) == ["pv"]

    @pytest.mark.parametrize("battery", [None, Houses.BATTERY], ids=["no battery", "battery"])
    def test_without_photovoltaics_nothing_changes_and_nothing_is_bought(self, battery: Optional[Mapping[str, Any]]) -> None:
        """There is no surplus to use: the file is the one without the measure, whose row says why it carries no money."""
        house = Houses.house(HeatGenerator.AIR_SOURCE_HEAT_PUMP, faces=Houses.NO_ARRAY, battery=battery)
        without, planned = translate(house), translate(Houses.planned(house))
        report = planned.report.to_json()

        assert (planned.model.components, planned.model.imports) == (without.model.components, without.model.imports)
        assert [line["status"] for line in report["measures"]] == [ReportStatus.APPROXIMATED.value]
        assert EnergyManagement.MEASURE in report["costless_subjects"]
        note = EnergyManagement.NO_SURPLUS_NOTE if battery is None else EnergyManagement.NOTHING_BOUGHT_NOTE.format(system="battery_system")
        assert report["subject_notes"][EnergyManagement.MEASURE] == note

    @pytest.mark.parametrize(
        "probe", [probe for probe in ProbeSet.build() if probe.name.startswith("pair:self_consumption_measure_on_")], ids=lambda probe: probe.name
    )
    def test_the_capability_probes_have_a_surplus_to_use(self, probe: Probe) -> None:
        """Without an array the probe would announce the measure from a house in which it does nothing."""
        assert Houses.imports(translate(probe.document(ProbeSet.anchor()))) == ["pv", "control"]


@pytest.mark.base
class TestTheReport:
    """The mapping report says from which statements of the request the energy manager follows, and why it is there or not."""

    @staticmethod
    def write(document: Mapping[str, Any]) -> Dict[str, Any]:
        """Return the report's entry for the import of the energy manager."""
        (entry,) = [entry for entry in translate(document).report.to_json()["writes"] if entry["field"] == "imports.control"]
        return dict(entry)

    def test_the_sources_are_the_statements_of_the_request(self) -> None:
        """Each path leads to the request, with the value as sent: a planned battery, and a heat pump the building has."""
        house = Houses.house(HeatGenerator.AIR_SOURCE_HEAT_PUMP, faces=Houses.EIGHT_KILOWATT)
        sources = self.write(Houses.planned(house, {"id": "battery_system", "options": Houses.BATTERY}))["sources"]
        stated = house["home_inventory"][Houses.OCCURRENCES]

        assert sources == {
            f"home_inventory.{Houses.OCCURRENCES}.battery_system": None,
            "package.measures[id=battery_system].options": Houses.BATTERY,
            f"home_inventory.{Houses.OCCURRENCES}.{EnergyManagement.MEASURE}": None,
            f"package.measures[id={EnergyManagement.MEASURE}].options": {},
            f"home_inventory.{Houses.OCCURRENCES}.heating_system": stated["heating_system"],
            f"home_inventory.{Houses.OCCURRENCES}.photovoltaic_system": stated["photovoltaic_system"],
            f"home_inventory.{Houses.OCCURRENCES}.{EnergyManagement.CONTROLS_MEASURE}": stated.get(EnergyManagement.CONTROLS_MEASURE),
        }

    @pytest.mark.parametrize("faces", [Houses.EIGHT_KILOWATT, Houses.NO_ARRAY], ids=["photovoltaics", "no photovoltaics"])
    def test_a_missing_energy_manager_is_explained_without_a_claim_about_the_house(self, faces: Optional[Tuple[Mapping[str, Any], ...]]) -> None:
        """Catches a rule that says a house with 8 kW of photovoltaics has no surplus, where only the measure is missing."""
        entry = self.write(Houses.house(HeatGenerator.AIR_SOURCE_HEAT_PUMP, faces=faces))
        assert entry["value"] == "absent" and EnergyManagement.ABSENT_NOTE in entry["rule"]
        assert "no surplus" not in entry["rule"]

    @pytest.mark.parametrize(
        "battery, reason",
        [(None, EnergyManagement.WITHOUT_BATTERY_NOTE), (Houses.BATTERY, EnergyManagement.WITH_BATTERY_NOTE)],
        ids=["no battery", "battery"],
    )
    def test_a_present_energy_manager_is_explained_by_what_brings_it(self, battery: Optional[Mapping[str, Any]], reason: str) -> None:
        """The rule names the battery where the house has one, and else the measure."""
        entry = self.write(Houses.house(HeatGenerator.AIR_SOURCE_HEAT_PUMP, battery=battery, own={}))
        assert entry["value"] == "present" and reason in entry["rule"]

    @pytest.mark.parametrize("planned", [True, False], ids=["planned battery", "building's battery"])
    def test_a_battery_is_not_said_to_stay_when_the_package_installs_it(self, planned: bool) -> None:
        """The rule of the battery's import holds for a new battery and for one the house has."""
        house = Houses.house(HeatGenerator.AIR_SOURCE_HEAT_PUMP, battery=None if planned else Houses.BATTERY)
        if planned:
            house["package"]["measures"] = [{"id": "battery_system", "options": Houses.BATTERY}]
        (entry,) = [entry for entry in translate(house).report.to_json()["writes"] if entry["field"] == "imports.battery"]
        assert entry["rule"] == "The energy system has a battery because the house has one already or the package installs one."


@pytest.mark.base
class TestTheCosts:
    """The energy manager is paid for once."""

    HEAT_PUMP: ClassVar[HeatGenerator] = HeatGenerator.AIR_SOURCE_HEAT_PUMP

    def test_without_a_battery_the_measure_buys_a_device(self) -> None:
        """The simulated energy manager is the subject of the measure, priced as one ``ENERGY_MANAGEMENT_SYSTEM``."""
        system = translate(Houses.planned(Houses.house(self.HEAT_PUMP)))
        report = system.report.to_json()

        assert report["subjects"][Houses.MANAGER] == EnergyManagement.MEASURE
        assert Houses.MANAGER not in report["costless_subjects"] and EnergyManagement.MEASURE not in report["subjects"]
        facts = RealizedTwin.of(system.model).facts_of_component(Houses.MANAGER)
        assert facts is not None and facts.asset_class is ComponentType.ENERGY_MANAGEMENT_SYSTEM
        assert (facts.size, facts.size_unit, facts.count, facts.one_off) == (1.0, Units.ANY, 1, False)
        assert system.economic_context is not None
        assert Houses.MANAGER not in system.economic_context.costless_subjects

    def test_a_reader_s_quote_for_the_measure_prices_the_energy_manager(self) -> None:
        """The rule of the measure finds the device it buys."""
        rule = MainSubjects.rules()[EnergyManagement.MEASURE]
        subjects = {Houses.MANAGER: ComponentType.ENERGY_MANAGEMENT_SYSTEM}
        assert rule.resolve(EnergyManagement.MEASURE, 1, subjects, frozenset(subjects)) == (Houses.MANAGER, ())

    def test_a_battery_brings_the_energy_manager_before_the_heating_control_does(self) -> None:
        """A house with both follows the battery, whose installation year the request knows."""
        controls = {"type_of_system": EnergyManagement.MANAGING_CONTROLS}
        assert EnergyManagement.owner({"battery": Houses.BATTERY}, controls) is EnergyManagement.BATTERY
        assert EnergyManagement.owner({}, controls) is EnergyManagement.CONTROLS
        assert EnergyManagement.owner({}, None) is None

    def test_the_building_s_own_is_registered_and_not_bought(self) -> None:
        """A house that has it already pays only for its renewal."""
        system = translate(Houses.house(self.HEAT_PUMP, own={}))
        assert system.economic_context is not None and system.economic_context.existing_assets is not None
        entry = system.economic_context.existing_assets.find(ComponentType.ENERGY_MANAGEMENT_SYSTEM)
        assert entry is not None and entry.replacement_cost_override_in_euro is None
        assert system.report.to_json()["subjects"].get(Houses.MANAGER) is None

    @pytest.mark.parametrize("in_plan", [True, False], ids=["planned battery", "building's battery"])
    def test_with_a_battery_nothing_is_bought(self, in_plan: bool) -> None:
        """The battery brings the energy manager, so the measure has a row of its own without money."""
        house = Houses.house(self.HEAT_PUMP, battery=None if in_plan else Houses.BATTERY)
        others = [{"id": "battery_system", "options": Houses.BATTERY}] if in_plan else []
        report = translate(Houses.planned(house, *others)).report.to_json()

        assert set(report["costless_subjects"]) == {Houses.MANAGER, EnergyManagement.MEASURE}
        assert report["subjects"][EnergyManagement.MEASURE] == EnergyManagement.MEASURE
        assert report["subjects"].get(Houses.MANAGER) == ("battery_system" if in_plan else None)
        assert "battery_system" in report["subject_notes"][EnergyManagement.MEASURE]

    @pytest.mark.parametrize(
        "kind, is_bought_by_the_measure", [("energy_management_system", False), ("smart_heating_control_system", True)]
    )
    def test_a_planned_energy_management_system_is_not_bought_twice(self, kind: str, is_bought_by_the_measure: bool) -> None:
        """The heating control of the same package may be the energy manager already; a smart thermostat is not."""
        control = {"id": "temperature_control_system", "options": {"type_of_system": kind}}
        report = translate(Houses.planned(Houses.house(self.HEAT_PUMP), control)).report.to_json()
        assert (Houses.MANAGER not in report["costless_subjects"]) is is_bought_by_the_measure
        assert (EnergyManagement.MEASURE in report["costless_subjects"]) is not is_bought_by_the_measure
        # The heating control itself is paid for, although a component of the house is its energy manager.
        assert report["subjects"][EnergyManagement.CONTROLS_MEASURE] == EnergyManagement.CONTROLS_MEASURE

    def test_an_energy_management_system_the_building_has_is_the_energy_manager(self) -> None:
        """The measure buys nothing in a house whose heating control already is an energy management system."""
        house = Houses.house(self.HEAT_PUMP)
        house["home_inventory"][Houses.OCCURRENCES][EnergyManagement.CONTROLS_MEASURE] = {"type_of_system": EnergyManagement.MANAGING_CONTROLS}
        system = translate(Houses.planned(house))
        report = system.report.to_json()

        assert set(report["costless_subjects"]) == {Houses.MANAGER, EnergyManagement.MEASURE}
        assert system.economic_context is not None and system.economic_context.costless_subjects == {
            Houses.MANAGER: CostlessPart(reason=EnergyManagement.CONTROLS.note, lifetime_of_asset_class=ComponentType.ENERGY_MANAGEMENT_SYSTEM)
        }
        assert report["subject_notes"][EnergyManagement.MEASURE] == EnergyManagement.NOTHING_BOUGHT_NOTE.format(system=EnergyManagement.CONTROLS_MEASURE)

    @pytest.mark.parametrize(
        "own, plan, is_bought_by_the_measure",
        [("energy_management_system", "smart_heating_control_system", True), ("smart_heating_control_system", "energy_management_system", False)],
    )
    def test_a_planned_heating_control_counts_and_not_the_one_it_replaces(self, own: str, plan: str, is_bought_by_the_measure: bool) -> None:
        """A smart thermostat in the place of an energy management system leaves the house without one, so the measure buys it."""
        house = Houses.house(self.HEAT_PUMP)
        house["home_inventory"][Houses.OCCURRENCES][EnergyManagement.CONTROLS_MEASURE] = {"type_of_system": own}
        control = {"id": EnergyManagement.CONTROLS_MEASURE, "options": {"type_of_system": plan}}
        report = translate(Houses.planned(house, control)).report.to_json()
        assert (Houses.MANAGER not in report["costless_subjects"]) is is_bought_by_the_measure

    def test_an_energy_manager_of_the_heating_control_is_dated_at_mid_life(self) -> None:
        """The request has no installation year for a heating control, so the report claims none."""
        house = Houses.house(self.HEAT_PUMP, own={})
        house["home_inventory"][Houses.OCCURRENCES][EnergyManagement.CONTROLS_MEASURE] = {"type_of_system": EnergyManagement.MANAGING_CONTROLS}
        line = translate(house).report.line(f"economic_context.existing_assets.{Houses.MANAGER}")
        assert line is not None and line.note is not None
        assert "states no installation year" in line.note and "temperature_control" not in line.note

    def test_a_planned_battery_does_not_make_the_building_s_energy_manager_free(self) -> None:
        """The house without the plan has an energy manager and no battery, so it pays for the renewal of the manager.

        In the renovated house the manager is the battery's: it is renewed with the battery and costs nothing of its own.
        """
        document = Houses.planned(Houses.house(self.HEAT_PUMP, own={}), {"id": "battery_system", "options": Houses.BATTERY})
        del document["package"]["measures"][0]
        system = translate(document)

        assert system.economic_context is not None and system.economic_context.existing_assets is not None
        entry = system.economic_context.existing_assets.find(ComponentType.ENERGY_MANAGEMENT_SYSTEM)
        assert entry is not None and entry.replacement_cost_override_in_euro is None
        assert set(system.economic_context.costless_subjects) == {Houses.MANAGER}


@pytest.mark.system_setups
class TestASunnyDay:
    """A heat pump and 8 kW of photovoltaics, without a battery, on a sunny day in April."""

    DAY: ClassVar[str] = "2019-04-20"

    def test_the_heat_pump_runs_on_the_surplus(self, tmp_path: Path) -> None:
        """With the measure the heat pump's set points rise with the surplus, and the house sells less electricity."""
        house = Houses.house(HeatGenerator.AIR_SOURCE_HEAT_PUMP, faces=Houses.EIGHT_KILOWATT)
        days = {}
        for name, document in (("without", house), ("with", Houses.planned(house))):
            (tmp_path / name).mkdir()
            days[name] = OneDay(document, self.DAY, tmp_path / name)

        sold = {name: day.energy_in_kilowatt_hour("grid-ElectricityMeter", "ElectricityToGridInWatt") for name, day in days.items()}
        assert sold["with"] < sold["without"] - 3.0
        manager, meter = days["with"], "grid-ElectricityMeter"
        assert manager.series(Houses.MANAGER, "BuildingTemperatureModifierInKelvin").max() > 0.0
        exchange = manager.series(meter, "ElectricityToGridInWatt") - manager.series(meter, "ElectricityFromGridInWatt")
        assert manager.series(Houses.MANAGER, "TotalElectricityToOrFromGrid").to_numpy() == pytest.approx(exchange.to_numpy(), abs=1.0)
