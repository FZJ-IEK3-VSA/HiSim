"""Solar arrays, one per roof face: which a plan keeps, extends, replaces, adds and takes down, and what each costs."""

from __future__ import annotations

import copy
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import pytest
import yaml

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.provenance import ParameterOrigin, StatedProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.bridge import EconomicContext, SubjectCostOverride, _merge_context
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import ExistingAsset, ExistingAssetRegister
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import Accounting, ActorScope, InstallationContext, Perspective, SubsidyMode
from hisim.economics.staged import Stage, StagedEvaluationError, StagedEvaluator
from hisim.economics.staged_cli import StagedCli, StageMapping
from hisim.economics.staged_document import StagedDocument
from hisim.economics.staged_exchanges import ExchangedSubjects
from hisim.economics.staged_parameters import StagedParameters, StatedQuote
from hisim.economics.staged_record import EconomicsStageRecord, MainSubjectError, MainSubjectRule, MainSubjectRuleKind, StageCatalogue
from hisim.economics.subsidies import ApplicantActor, ApplicantProfile, DwellingType, SubsidyBuildingContext, SubsidyCatalog, SubsidyContext
from hisim.economics.timeline import CostCategory
from hisim.energy_system.executor import run_energy_system
from hisim.energy_system.loader import dump_energy_system
from hisim.loadtypes import ComponentType, Units
from hisim.renovisor.cost_origins import PvCostBand
from hisim.renovisor.economics import EconomicContextBuilder, EconomicsStageRecords, MainSubjects, RealizedTwin
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.kpis import KpiDocument, KpiSources
from hisim.renovisor.pv_array_costs import SolarArrayCosts
from hisim.renovisor.pv_arrays import ArrayWork, PvInstallation
from hisim.renovisor.request import Problem, ProblemCode, Request, RequestError
from hisim.renovisor.roles import WriteOrigin
from hisim.renovisor.translate import TranslatedSystem
from hisim.renovisor.vocabulary import ReportStatus
from tests.economics.synthetic_stages import brownfield_perspective
from tests.renovisor.test_translate import baseline, translate


class Roof:
    """A roof with four faces, and the face records the tests put on it."""

    FACES: ClassVar[Tuple[Dict[str, Any], ...]] = (
        {"azimuth_in_degree": 180, "tilt_in_degree": 30, "area_in_m2": 60},
        {"azimuth_in_degree": 90, "tilt_in_degree": 30, "area_in_m2": 50},
        {"azimuth_in_degree": 270, "tilt_in_degree": 30, "area_in_m2": 50},
        {"azimuth_in_degree": 0, "tilt_in_degree": 32.5, "area_in_m2": 40},
    )
    SOUTH: ClassVar[Dict[str, Any]] = {
        "azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000, "installation_year": 2017,
    }
    EAST: ClassVar[Dict[str, Any]] = {"azimuth_in_degree": 90, "tilt_in_degree": 30, "used_area_in_percent": 20, "power_in_watt": 2000}
    WEST: ClassVar[Dict[str, Any]] = {"azimuth_in_degree": 270, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 2500}
    NORTH: ClassVar[Dict[str, Any]] = {"azimuth_in_degree": 0, "tilt_in_degree": 32.5, "used_area_in_percent": 20, "power_in_watt": 1500}
    UNKNOWN: ClassVar[Dict[str, Any]] = {"power_in_watt": 2400}

    BAND: ClassVar[Dict[str, Any]] = {
        "min_in_euro_per_kwp": 1000, "max_in_euro_per_kwp": 1400, "source": "materials.yaml measure_costs IE, Solar PV / modules",
    }

    @classmethod
    def document(cls, building: Sequence[Mapping[str, Any]] = (), plan: Optional[Sequence[Mapping[str, Any]]] = None, cost: Any = None) -> Dict[str, Any]:
        """Return a request with the records of the building and of the plan."""
        inventory: Dict[str, Any] = {"building_config.envelope_details.roof.faces": [dict(face) for face in cls.FACES]}
        if building:
            inventory["already_performed_measures.photovoltaic_system"] = {"faces": [dict(record) for record in building]}
        document = baseline(inventory)
        if plan is not None:
            measure: Dict[str, Any] = {"id": "photovoltaic_system", "options": {"faces": [dict(record) for record in plan]}}
            document["package"]["measures"] = [measure if cost is None else {**measure, "cost": copy.deepcopy(cost)}]
        return document

    @classmethod
    def translated(cls, building: Sequence[Mapping[str, Any]] = (), plan: Optional[Sequence[Mapping[str, Any]]] = None, cost: Any = None) -> TranslatedSystem:
        """Translate that request."""
        return translate(cls.document(building, plan, cost))

    @staticmethod
    def installation(building: Any, plan: Optional[Sequence[Mapping[str, Any]]] = None) -> PvInstallation:
        """Return the arrays of a building and a plan, each given as its records."""
        return PvInstallation.of({"faces": building} if building else None, None if plan is None else {"faces": plan})


@pytest.mark.base
class TestWhatAPlanDoesWithTheArrays:
    """The contract's comparison, face by face."""

    @pytest.mark.parametrize(
        "change, arrays",
        [
            ({}, [("azimuth_180_tilt_30", 3000.0, ArrayWork.KEPT)]),
            (
                {"used_area_in_percent": 50, "power_in_watt": 5500},
                [("azimuth_180_tilt_30", 3000.0, ArrayWork.KEPT), ("azimuth_180_tilt_30_extension", 2500.0, ArrayWork.EXTENSION)],
            ),
            ({"power_in_watt": 5500}, [("azimuth_180_tilt_30_renewed", 5500.0, ArrayWork.REPLACEMENT)]),
            ({"used_area_in_percent": 50}, [("azimuth_180_tilt_30_renewed", 3000.0, ArrayWork.REPLACEMENT)]),
            ({"used_area_in_percent": 50, "power_in_watt": 2500}, [("azimuth_180_tilt_30_renewed", 2500.0, ArrayWork.REPLACEMENT)]),
            ({"installation_year": 2026}, [("azimuth_180_tilt_30_renewed", 3000.0, ArrayWork.REPLACEMENT)]),
            ({"installation_year": None}, [("azimuth_180_tilt_30_renewed", 3000.0, ArrayWork.REPLACEMENT)]),
            ({"condition": "good"}, [("azimuth_180_tilt_30_renewed", 3000.0, ArrayWork.REPLACEMENT)]),
            (
                {"used_area_in_percent": 50, "power_in_watt": 5500, "condition": "medium"},
                [("azimuth_180_tilt_30_renewed", 5500.0, ArrayWork.REPLACEMENT)],
            ),
        ],
    )
    def test_a_record_on_the_same_face(self, change: Dict[str, Any], arrays: List[Tuple[str, float, ArrayWork]]) -> None:
        """An equal record keeps, a larger share with more power extends, and anything else replaces the modules."""
        installation = Roof.installation([Roof.SOUTH], [{**Roof.SOUTH, **change}])

        assert [(array.name, array.power_in_watt, array.work) for array in installation.after] == arrays
        assert not installation.taken_down

    def test_an_installed_record_without_its_share_is_compared_without_it(self) -> None:
        """A plan has to state the share the building's record could leave out, which alone is no difference."""
        old = {name: value for name, value in Roof.SOUTH.items() if name != "used_area_in_percent"}

        kept = Roof.installation([old], [Roof.SOUTH])
        extended = Roof.installation([old], [{**Roof.SOUTH, "power_in_watt": 4000}])

        assert [array.work for array in kept.after] == [ArrayWork.KEPT]
        assert [(array.work, array.power_in_watt) for array in extended.after] == [(ArrayWork.KEPT, 3000.0), (ArrayWork.EXTENSION, 1000.0)]

    def test_modules_of_an_unknown_face_are_kept_or_replaced(self) -> None:
        """They have no share that could grow, so more power on them is a replacement."""
        assert [array.name for array in Roof.installation([Roof.UNKNOWN], [Roof.UNKNOWN]).after] == ["pv_system"]
        assert [array.name for array in Roof.installation([Roof.UNKNOWN], [{"power_in_watt": 5000}]).after] == ["pv_system_renewed"]

    def test_faces_and_not_positions_decide_which_array_is_which(self) -> None:
        """A new array never takes the place of one taken down, and the order of the records changes nothing."""
        building, plan = [Roof.SOUTH, Roof.EAST], [Roof.WEST, Roof.EAST, Roof.NORTH]
        installation = Roof.installation(building, plan)

        assert [(array.name, array.work) for array in installation.after] == [
            ("azimuth_0_tilt_32_5", ArrayWork.NEW), ("azimuth_90_tilt_30", ArrayWork.KEPT), ("azimuth_270_tilt_30", ArrayWork.NEW),
        ]
        assert [array.name for array in installation.taken_down] == ["azimuth_180_tilt_30"]
        reversed_order = Roof.installation(building[::-1], plan[::-1])
        assert [array.name for array in reversed_order.after] == [array.name for array in installation.after]

    def test_an_installation_without_records_is_one_array(self) -> None:
        """The building's installation is there and nothing more is known; a plan of known faces takes it down."""
        assert [(array.name, array.power_in_watt) for array in PvInstallation.of({}).after] == [("pv_system", None)]
        assert not PvInstallation.of("none").after and not PvInstallation.of(None).before
        assert [array.name for array in PvInstallation.of({}, {"faces": [Roof.SOUTH]}).taken_down] == ["pv_system"]


@pytest.mark.base
class TestTheRecordsOfARequest:
    """Face records that would lose an array, or that no array could be named by, are refused."""

    PATHS: ClassVar[Tuple[str, str]] = ("home_inventory.already_performed_measures.photovoltaic_system.faces", "package.measures[0].options.faces")

    @staticmethod
    def problems_of(document: Dict[str, Any]) -> Tuple[Problem, ...]:
        """Return why the request is refused; nothing when it is accepted."""
        try:
            Request.parse(document)
        except RequestError as error:
            return error.problems
        return ()

    @pytest.mark.parametrize("record, named", [
        (Roof.SOUTH, "two records name the face azimuth 180°, tilt 30°"),
        (Roof.UNKNOWN, "two records name no face"),
    ])
    def test_a_second_record_of_one_array_contradicts_the_first(self, record: Dict[str, Any], named: str) -> None:
        """A face is one array: of 2,000 W and 3,000 W on it one would be lost, on the building and in the plan."""
        records = [{**record, "power_in_watt": 2000}, Roof.EAST, {**record, "power_in_watt": 3000}]

        problems = self.problems_of(Roof.document(records, records))

        assert [(problem.path, problem.code) for problem in problems] == [(f"{path}[2]", ProblemCode.INVENTORY_CONTRADICTION) for path in self.PATHS]
        assert [problem.message for problem in problems] == [f"{named}, and one record states all modules of a face (beside {path}[0])" for path in self.PATHS]

    def test_modules_of_an_unknown_face_stand_beside_the_ones_of_a_known_face(self) -> None:
        """They are an array of their own, on the building and in the plan."""
        assert not self.problems_of(Roof.document([Roof.SOUTH, Roof.UNKNOWN], [Roof.UNKNOWN, Roof.SOUTH]))

    @pytest.mark.parametrize("field", ["azimuth_in_degree", "tilt_in_degree"])
    @pytest.mark.parametrize("angle_in_degree, is_refused", [(0.00001, True), (0.0001, False), (0, False)])
    def test_an_angle_the_name_of_an_array_cannot_hold_is_refused(self, field: str, angle_in_degree: float, is_refused: bool) -> None:
        """Python writes 0.00001 as 1e-05, which no name can hold: the request is refused at the angle."""
        document = Roof.document([], [{**Roof.NORTH, field: angle_in_degree}])
        document["home_inventory"]["building_config"]["envelope_details"]["roof"]["faces"][3][field] = angle_in_degree

        problems = self.problems_of(document)

        assert [(problem.path, problem.code) for problem in problems] == (
            [(f"{self.PATHS[1]}[0].{field}", ProblemCode.RANGE_EXCEEDED)] if is_refused else []
        )
        if not is_refused:
            assert translate(document)

    @pytest.mark.parametrize("building", [[], [Roof.SOUTH]], ids=["no modules yet", "modules on the face"])
    @pytest.mark.parametrize("field, codes", [
        ("azimuth_in_degree", {ProblemCode.RANGE_EXCEEDED, ProblemCode.INVENTORY_CONTRADICTION}),
        ("used_area_in_percent", {ProblemCode.RANGE_EXCEEDED}),
        ("power_in_watt", {ProblemCode.RANGE_EXCEEDED}),
    ])
    def test_a_number_too_large_to_calculate_with_is_refused(self, building: List[Dict[str, Any]], field: str, codes: Set[ProblemCode]) -> None:
        """JSON holds an integer of 400 digits, which no float does: the request is refused at the record, and the check does not break off."""
        problems = self.problems_of(Roof.document(building, [{**Roof.SOUTH, field: 10**400}]))

        assert {problem.code for problem in problems} == codes
        assert all(problem.path.startswith(f"{self.PATHS[1]}[0]") for problem in problems)


@pytest.mark.base
class TestTheTranslation:
    """One `pv/array` instance per array, reported at its own place."""

    def test_every_array_is_an_instance_with_its_own_values(self) -> None:
        """A kept array has its year; an extension has the added power and the face of its record."""
        translated = Roof.translated([Roof.SOUTH, Roof.EAST], [{**Roof.SOUTH, "used_area_in_percent": 50, "power_in_watt": 5500}, Roof.WEST])
        instances = translated.model.imports["pv"].instances

        assert instances is not None
        assert {name: (instance.parameters, instance.installation_year) for name, instance in instances.items()} == {
            "azimuth_180_tilt_30": ({"power_in_watt": 3000.0, "azimuth_in_degree": 180.0, "tilt_in_degree": 30.0}, 2017),
            "azimuth_180_tilt_30_extension": ({"power_in_watt": 2500.0, "azimuth_in_degree": 180.0, "tilt_in_degree": 30.0}, None),
            "azimuth_270_tilt_30": ({"power_in_watt": 2500.0, "azimuth_in_degree": 270.0, "tilt_in_degree": 30.0}, None),
        }

    def test_the_report_says_what_happens_to_every_record(self) -> None:
        """A kept record is used at its array; one that is replaced or taken down is not simulated, and says which."""
        report = Roof.translated([Roof.SOUTH, Roof.EAST, Roof.WEST], [{**Roof.SOUTH, "power_in_watt": 4000}, Roof.EAST]).report
        lines = [report.line(f"home_inventory.already_performed_measures.photovoltaic_system.faces[{index}].power_in_watt") for index in range(3)]

        assert [(line.status, line.target) for line in lines if line is not None][1] == (
            ReportStatus.USED, "imports.pv.instances.azimuth_90_tilt_30.power_in_watt",
        )
        assert [line.status for line in lines if line is not None] == [ReportStatus.APPROXIMATED, ReportStatus.USED, ReportStatus.APPROXIMATED]
        assert "which replaces them" in str(lines[0]) and "which takes them down" in str(lines[2])
        written = report.write_entry("imports.pv.instances.azimuth_180_tilt_30_renewed.power_in_watt")
        assert written is not None and written.value == 4000.0

    def test_the_power_of_an_extension_names_the_plans_record_and_the_kept_ones(self) -> None:
        """2,500 W are the planned 5,500 W less the 3,000 W on the face, so both records are its sources."""
        report = Roof.translated([Roof.SOUTH], [{**Roof.SOUTH, "used_area_in_percent": 50, "power_in_watt": 5500}]).report
        written = report.write_entry("imports.pv.instances.azimuth_180_tilt_30_extension.power_in_watt")

        assert written is not None and (written.value, written.origin) == (2500.0, WriteOrigin.REQUEST_CONVERTED)
        assert written.sources == {
            "package.measures[id=photovoltaic_system].options.faces[0].power_in_watt": 5500,
            "home_inventory.already_performed_measures.photovoltaic_system.faces[0].power_in_watt": 3000,
        }

    @pytest.mark.parametrize("plan", [[{**Roof.WEST, "installation_year": 2026}], [{**Roof.SOUTH, "installation_year": 2026}]], ids=["new", "replaced"])
    def test_the_year_of_a_bought_array_is_the_plans(self, plan: List[Dict[str, Any]]) -> None:
        """The year a plan's record states is not written: an array is bought in the year of its stage."""
        instances = Roof.translated([Roof.SOUTH], plan).model.imports["pv"].instances

        assert instances is not None and [instance.installation_year for instance in instances.values()] == [None]

    @pytest.mark.parametrize("arrays, collector, target", [
        ([Roof.UNKNOWN], None, "imports.pv.instances.pv_system.tilt_in_degree"),
        ([Roof.UNKNOWN, Roof.SOUTH], None, "imports.pv.instances.pv_system.tilt_in_degree"),
        ([Roof.SOUTH], None, None),
        ([Roof.SOUTH], {}, "imports.solar.parameters.tilt_in_degree"),
        ([], {"faces": [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 10}]}, None),
        ([], None, None),
    ])
    def test_the_roofs_shape_names_the_tilt_it_sets(self, arrays: List[Dict[str, Any]], collector: Any, target: Optional[str]) -> None:
        """Only an array or a collector whose face is unknown takes the shape's tilt; with none of them the line names no target."""
        document = Roof.document(arrays)
        if collector is not None:
            document["home_inventory"]["already_performed_measures"]["solar_thermal_system"] = collector
        report = translate(document).report
        line, written = report.line(InventoryPaths.ROOF_SHAPE), None if target is None else report.write_entry(target)

        assert line is not None and (line.status, line.target) == (ReportStatus.USED, target)
        assert ("nothing on this roof does" in str(line.note)) == (target is None)
        assert target is None or (written is not None and InventoryPaths.ROOF_SHAPE in written.sources)

    def test_the_roofs_shape_names_the_tilt_of_an_array_only_the_plan_has(self) -> None:
        """The building has no solar panels and the plan's record names no face, so its array takes the shape's tilt."""
        line = Roof.translated([], [Roof.UNKNOWN]).report.line(InventoryPaths.ROOF_SHAPE)

        assert line is not None and line.target == "imports.pv.instances.pv_system.tilt_in_degree"

    def test_an_extension_too_small_for_an_array_is_refused(self) -> None:
        """100 W more is half a module: the request is wrong, and no price or simulation of it would be right."""
        with pytest.raises(RequestError) as refused:
            Request.parse(Roof.document([Roof.SOUTH], [{**Roof.SOUTH, "used_area_in_percent": 26, "power_in_watt": 3100}]))

        assert [(problem.path, problem.code) for problem in refused.value.problems] == [
            ("package.measures[0].options.faces[0].power_in_watt", ProblemCode.RANGE_EXCEEDED)
        ]
        Request.parse(Roof.document([Roof.SOUTH], [{**Roof.SOUTH, "used_area_in_percent": 27, "power_in_watt": 3200}]))


@pytest.mark.base
class TestTheEconomicContext:
    """The register, the prices and the subjects of the arrays."""

    @staticmethod
    def context(translated: TranslatedSystem) -> EconomicContext:
        """Return the translation's economic context."""
        context: Optional[EconomicContext] = translated.economic_context
        assert context is not None
        return context

    @classmethod
    def register(cls, translated: TranslatedSystem) -> List[ExistingAsset]:
        """Return the arrays of the building's register."""
        register = cls.context(translated).existing_assets
        assert register is not None
        return [asset for asset in register.assets if asset.asset_class is ComponentType.PV]

    def test_each_array_of_the_building_is_registered_for_the_array_that_follows_it(self) -> None:
        """The kept one answers for itself, the replaced one for the new modules, and the one taken down for nothing simulated."""
        translated = Roof.translated([Roof.SOUTH, Roof.EAST, Roof.WEST], [{**Roof.SOUTH, "power_in_watt": 4000}, Roof.EAST])

        assert [(asset.subject, asset.size, asset.replaced_by_asset_classes) for asset in self.register(translated)] == [
            ("pv-azimuth_90_tilt_30-PVSystem", 2.0, []),
            ("pv-azimuth_180_tilt_30_renewed-PVSystem", 3.0, [ComponentType.PV]),
            ("pv-azimuth_270_tilt_30-PVSystem", 2.5, []),
        ]
        line = translated.report.line("economic_context.existing_assets.pv-azimuth_270_tilt_30-PVSystem")
        assert line is not None and line.note == SolarArrayCosts.TAKEN_DOWN_NOTE

    def test_an_installation_of_unstated_size_that_is_taken_down_says_both(self) -> None:
        """Its line tells how the size was found and that the plan takes the array down."""
        document = Roof.document([], [Roof.SOUTH])
        document["home_inventory"]["already_performed_measures"]["photovoltaic_system"] = {}

        line = translate(document).report.line("economic_context.existing_assets.pv-pv_system-PVSystem")

        assert line is not None and line.note == f"{EconomicContextBuilder.DEVICE_SIZE_NOTE}; {SolarArrayCosts.TAKEN_DOWN_NOTE}"

    def test_a_register_entry_names_the_record_its_year_comes_from(self) -> None:
        """Two dated records of the building give two entries, each with the request pointer of its own record's year."""
        register = self.register(Roof.translated([Roof.SOUTH, {**Roof.EAST, "installation_year": 2012}]))

        years = "/home_inventory/already_performed_measures/photovoltaic_system/faces/{index}/installation_year"
        assert [(asset.installation_year, asset.installation_year_request_pointer) for asset in register] == [
            (2012, years.format(index=1)), (2017, years.format(index=0)),
        ]

    def test_the_array_a_plan_extends_stays_registered_as_itself(self) -> None:
        """The extension stands beside it and replaces nothing, so the kept modules are not written off."""
        translated = Roof.translated([Roof.SOUTH], [{**Roof.SOUTH, "used_area_in_percent": 50, "power_in_watt": 5500}])

        assert [(asset.subject, asset.size, asset.replaced_by_asset_classes) for asset in self.register(translated)] == [
            ("pv-azimuth_180_tilt_30-PVSystem", 3.0, []),
        ]
        assert translated.report.to_json()["replaces_subjects"]["pv-azimuth_180_tilt_30_extension-PVSystem"] == []

    def test_the_price_block_prices_every_bought_array_by_its_power_and_no_kept_one(self) -> None:
        """1,000 to 1,400 EUR per kWp on 2.5 kW is 2,500 to 3,500 EUR; an extension belongs to the array it enlarges."""
        translated = Roof.translated(
            [Roof.SOUTH, Roof.EAST], [{**Roof.SOUTH, "used_area_in_percent": 50, "power_in_watt": 5500}, Roof.EAST, Roof.NORTH], Roof.BAND
        )
        overrides = self.context(translated).subject_cost_overrides

        prices = {
            subject: (override.installed_price_in_euro.minimum, override.installed_price_in_euro.best_estimate, override.installed_price_in_euro.maximum)
            for subject, override in overrides.items() if override.installed_price_in_euro is not None
        }
        assert prices == {
            "pv-azimuth_180_tilt_30_extension-PVSystem": (2500.0, 3000.0, 3500.0), "pv-azimuth_0_tilt_32_5-PVSystem": (1500.0, 1800.0, 2100.0),
        }
        assert {subject for subject, override in overrides.items() if override.own_register_entry} == {"pv-azimuth_180_tilt_30_extension-PVSystem"}
        origin = StatedProvenance(ParameterOrigin.REQUEST, source_text=Roof.BAND["source"], request_pointer="/package/measures/0/cost")
        assert {(override.price_origin, override.price_source) for override in overrides.values()} == {
            (origin, f"the request's measures[photovoltaic_system].cost block, over {power_in_kilowatt} kWp") for power_in_kilowatt in ("2.5", "1.5")
        }
        line = translated.report.line("package.measures[0].cost")
        assert line is not None and line.status is ReportStatus.USED

    def test_a_price_block_of_a_plan_that_buys_nothing_is_reported_unread(self) -> None:
        """Every array is kept, so the price prices nothing and the report does not call it used."""
        translated = Roof.translated([Roof.SOUTH], [Roof.SOUTH], Roof.BAND)

        assert not self.context(translated).subject_cost_overrides
        line = translated.report.line("package.measures[0].cost")
        assert line is not None and (line.status, line.note) == (ReportStatus.APPROXIMATED, SolarArrayCosts.NOTHING_BOUGHT_NOTE)

    def test_the_measure_stands_for_the_arrays_it_buys(self) -> None:
        """Only a replaced array is named as replaced; a kept one belongs to no measure."""
        report = Roof.translated([Roof.SOUTH, Roof.EAST], [{**Roof.SOUTH, "power_in_watt": 4000}, Roof.EAST, Roof.WEST]).report.to_json()

        assert {subject for subject, measure in report["subjects"].items() if measure == "photovoltaic_system"} == {
            "pv-azimuth_180_tilt_30_renewed-PVSystem", "pv-azimuth_270_tilt_30-PVSystem",
        }
        assert {subject: names for subject, names in report["replaces_subjects"].items() if subject.startswith("pv-")} == {
            "pv-azimuth_180_tilt_30_renewed-PVSystem": ["pv-azimuth_180_tilt_30-PVSystem"], "pv-azimuth_270_tilt_30-PVSystem": [],
        }

    def test_an_extension_is_bought_beside_the_array_it_enlarges_without_a_stated_price_too(self) -> None:
        """The database prices it, and the register entry of the kept array is still not its own."""
        overrides = self.context(
            Roof.translated([Roof.SOUTH], [{**Roof.SOUTH, "used_area_in_percent": 50, "power_in_watt": 5500}])
        ).subject_cost_overrides

        assert overrides == {"pv-azimuth_180_tilt_30_extension-PVSystem": SubjectCostOverride(own_register_entry=True)}

    def test_a_band_without_a_source_is_refused(self) -> None:
        """A price nobody can trace is no price."""
        with pytest.raises(ValueError):
            PvCostBand.of_block({"min_in_euro_per_kwp": 1000, "max_in_euro_per_kwp": 1500})
        assert PvCostBand.of_block({"min_in_euro_per_m2": 1, "max_in_euro_per_m2": 2, "source": "x"}) is None

    def test_an_override_for_no_subject_is_an_error(self) -> None:
        """A stated price that no component takes would be lost without a word."""
        inputs = EvaluationInputs(simulation_year=2026, simulated_period_fraction=1.0, cost_facts=[])
        with pytest.raises(ValueError, match="pv-gone-PVSystem"):
            _merge_context(inputs, EconomicContext(subject_cost_overrides={"pv-gone-PVSystem": SubjectCostOverride(own_register_entry=True)}))


class StagedArrays:
    """Prices a plan of several stages, each a request with other face records."""

    #: What the engine lets a price rise by in one year; every stage begins two years after the one before.
    PRICE_RISE_PER_YEAR: ClassVar[float] = 1.02

    #: What 3 kWp cost without a stated price: 1,750 EUR per kWp at 4 kWp, scaled by the size to the power of 0.583
    #: (hisim/cost_database/devices_IE.json).
    DATABASE_PRICE_OF_3_KWP_IN_EURO: ClassVar[float] = 1750.0 * 4 * (3 / 4) ** 0.583

    PARAMETERS: ClassVar[EconomicParameters] = EconomicParameters(country="IE", price_basis_year=2026, co2_price_scenario="none", apply_subsidies=False)

    @staticmethod
    def stage(translated: TranslatedSystem, index: int) -> Stage:
        """Return one stage holding only the arrays, extracted and merged as a run does it."""
        twin = RealizedTwin.of(translated.model)
        facts = {name: twin.facts_of_component(name) for name, _, _ in twin.components if name.startswith("pv-")}
        context = translated.economic_context
        assert context is not None and context.existing_assets is not None
        inputs = EvaluationInputs(
            simulation_year=2026, simulated_period_fraction=1.0, cost_facts=[SubjectCostFacts(name, fact) for name, fact in facts.items() if fact is not None]
        )
        arrays = [asset for asset in context.existing_assets.assets if asset.asset_class is ComponentType.PV]
        _merge_context(inputs, EconomicContext(existing_assets=ExistingAssetRegister(arrays), subject_cost_overrides=context.subject_cost_overrides))
        return Stage(inputs=inputs, from_year=2 * index, label=f"stage {index}", measures=("photovoltaic_system",) if index else ())

    @staticmethod
    def mapping(stages: Sequence[Stage]) -> StageMapping:
        """Return what the stages' records say about the arrays: every array of a stage belongs to the measure."""
        measure = "photovoltaic_system"
        catalogue = StageCatalogue((measure,), (), {measure: MainSubjects.rules()[measure]})
        records = [
            EconomicsStageRecord(stage.measures, {facts.subject: measure for facts in stage.inputs.cost_facts}, (), (), {}, {}, (), catalogue, devices={})
            for stage in stages
        ]
        subjects: Dict[str, Optional[str]] = {subject: measure for record in records for subject in record.subjects}
        return StageMapping(subjects, [], [], {}, {}, catalogue, records)

    @classmethod
    def purchases_by_subject_in_euro(
        cls, building: Sequence[Mapping[str, Any]], plans: Sequence[Sequence[Mapping[str, Any]]]
    ) -> Dict[str, float]:
        """Return what each array subject costs over the plan's stages, with stage-to-stage exchange detection applied."""
        band = {**Roof.BAND, "min_in_euro_per_kwp": 1200, "max_in_euro_per_kwp": 1200}
        translated = [Roof.translated(building, plan, None if plan is None else band) for plan in [None, *plans]]
        stages = [cls.stage(system, index) for index, system in enumerate(translated)]
        records = [EconomicsStageRecords.of_report(system.report.to_json()) for system in translated]
        names_by_stage = ExchangedSubjects.names_by_stage(stages, records)
        stages = ExchangedSubjects.in_stages(stages, names_by_stage)
        perspective = brownfield_perspective()
        result = StagedEvaluator(CostDatabase(None)).evaluate(stages, cls.PARAMETERS, perspective)
        rows = StagedDocument(result, cls.PARAMETERS, perspective, measure_ids={}).to_json()["plan"]["by_subject"]
        bought = {row["subject"]: sum(part["investment_in_euro"]["best"] for part in row["investment_by_stage"]) for row in rows}
        return {subject: price_in_euro for subject, price_in_euro in bought.items() if price_in_euro}

    @classmethod
    def purchases_in_euro(cls, building: Sequence[Mapping[str, Any]], plans: Sequence[Sequence[Mapping[str, Any]]]) -> Dict[str, float]:
        """Return what each array costs over the plan's stages, at 1,200 EUR per kWp, by the array's name.

        The array of a later purchase keeps the end of its subject: ``azimuth_180_tilt_30#exchange_stage2``.
        """
        bought = cls.purchases_by_subject_in_euro(building, plans)
        return {subject.removeprefix("pv-").replace("-PVSystem", ""): price_in_euro for subject, price_in_euro in bought.items()}


@pytest.mark.base
class TestAPlanOfSeveralStages:
    """An array is bought once, whatever the other stages put beside it."""

    def test_an_array_on_a_third_face_is_bought_while_another_is_taken_down(self) -> None:
        """The building's south array makes place for one on the west face, which is new and has to be paid."""
        bought = StagedArrays.purchases_in_euro([Roof.SOUTH, Roof.EAST], [[Roof.EAST, Roof.WEST]])

        assert bought == {"azimuth_270_tilt_30": pytest.approx(3000.0 * StagedArrays.PRICE_RISE_PER_YEAR**2)}

    def test_the_first_array_is_not_bought_again_when_a_stronger_one_joins(self) -> None:
        """East in the first stage and the stronger south face in the second: 2 kW and 3 kW at 1,200 EUR, each once."""
        south = {name: value for name, value in Roof.SOUTH.items() if name != "installation_year"}
        bought = StagedArrays.purchases_in_euro([], [[Roof.EAST], [Roof.EAST, south]])

        assert bought == {
            "azimuth_90_tilt_30": pytest.approx(2400.0 * StagedArrays.PRICE_RISE_PER_YEAR**2),
            "azimuth_180_tilt_30": pytest.approx(3600.0 * StagedArrays.PRICE_RISE_PER_YEAR**4),
        }

    def test_a_replacement_is_paid_and_a_kept_array_is_not(self) -> None:
        """The south modules are exchanged for ones of the same power, which the plan pays; the east ones are kept and cost nothing."""
        renewed = {**Roof.SOUTH, "installation_year": 2026}
        bought = StagedArrays.purchases_in_euro([Roof.SOUTH, {**Roof.EAST, "installation_year": 2024}], [[renewed, {**Roof.EAST, "installation_year": 2024}]])

        assert bought == {"azimuth_180_tilt_30_renewed": pytest.approx(3600.0 * StagedArrays.PRICE_RISE_PER_YEAR**2)}

    @pytest.mark.parametrize("field, installed, planned", [
        ("condition", "bad", "good"),
        ("condition", "bad", None),
        ("remaining_performance_in_percent", 70, 100),
        ("remaining_performance_in_percent", 70, None),
    ])
    def test_modules_restated_in_another_state_are_new_ones_and_paid(self, field: str, installed: Any, planned: Any) -> None:
        """3 kW in bad condition become 3 kW in good condition, or in a condition the plan leaves out: new modules, which cost 3,600 EUR."""
        building = {**Roof.SOUTH, field: installed}
        plan = {name: value for name, value in {**building, field: planned}.items() if value is not None}

        bought = StagedArrays.purchases_in_euro([building], [[plan]])

        assert bought == {"azimuth_180_tilt_30_renewed": pytest.approx(3600.0 * StagedArrays.PRICE_RISE_PER_YEAR**2)}
        assert not StagedArrays.purchases_in_euro([building], [[building]])

    def test_south_array_exchanged_for_other_modules_on_smaller_roof_share_is_paid_whole(self) -> None:
        """South 3 kWp on 50 % in stage 1 exchanged for 3 kWp on 25 % in stage 2: both arrays are paid in full."""
        stage1 = {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 50, "power_in_watt": 3000}
        stage2 = {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000}

        bought = StagedArrays.purchases_by_subject_in_euro([], [[stage1], [stage2]])

        assert bought == {
            "pv-azimuth_180_tilt_30-PVSystem": pytest.approx(3600.0 * StagedArrays.PRICE_RISE_PER_YEAR**2),
            "pv-azimuth_180_tilt_30-PVSystem#exchange_stage2": pytest.approx(3600.0 * StagedArrays.PRICE_RISE_PER_YEAR**4),
        }

    def test_south_array_exchanged_for_larger_power_on_smaller_roof_share_pays_full_new_array(self) -> None:
        """South 3 kWp on 50 % in stage 1 exchanged for 3.5 kWp on 25 % in stage 2: full 3.5 kWp paid, not 0.5 kWp."""
        stage1 = {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 50, "power_in_watt": 3000}
        stage2 = {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3500}

        bought = StagedArrays.purchases_by_subject_in_euro([], [[stage1], [stage2]])

        assert bought == {
            "pv-azimuth_180_tilt_30-PVSystem": pytest.approx(3600.0 * StagedArrays.PRICE_RISE_PER_YEAR**2),
            "pv-azimuth_180_tilt_30-PVSystem#exchange_stage2": pytest.approx(4200.0 * StagedArrays.PRICE_RISE_PER_YEAR**4),
        }

    def test_south_array_extended_onto_larger_roof_share_pays_only_the_added_power(self) -> None:
        """South 3 kWp on 25 % in stage 1 extended to 5.5 kWp on 50 % in stage 2: only the 2.5 kWp increment is paid."""
        stage1 = {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000}
        stage2 = {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 50, "power_in_watt": 5500}

        bought = StagedArrays.purchases_by_subject_in_euro([], [[stage1], [stage2]])

        assert bought == {
            "pv-azimuth_180_tilt_30-PVSystem": pytest.approx(3600.0 * StagedArrays.PRICE_RISE_PER_YEAR**2),
            "pv-azimuth_180_tilt_30-PVSystem#increment_stage2": pytest.approx(3000.0 * StagedArrays.PRICE_RISE_PER_YEAR**4),
        }

    def test_existing_south_array_taken_down_in_stage_1_and_readded_in_stage_2_is_paid_again(self) -> None:
        """The building's south array removed in stage 1 and stated again in stage 2 is booked as a new purchase (Option A)."""
        bought = StagedArrays.purchases_by_subject_in_euro([Roof.SOUTH], [[Roof.EAST], [Roof.EAST, Roof.SOUTH]])

        assert bought == {
            "pv-azimuth_90_tilt_30-PVSystem": pytest.approx(2400.0 * StagedArrays.PRICE_RISE_PER_YEAR**2),
            "pv-azimuth_180_tilt_30-PVSystem#exchange_stage2": pytest.approx(
                StagedArrays.DATABASE_PRICE_OF_3_KWP_IN_EURO * StagedArrays.PRICE_RISE_PER_YEAR**4
            ),
        }

    def test_an_array_exchanged_removed_and_bought_again_is_paid_both_times(self) -> None:
        """New modules on the south face in stage 1, none in stage 2, new ones again in stage 3: 3,600 EUR in year 2 and in year 6."""
        renewed = {**Roof.SOUTH, "installation_year": 2026}
        bought = StagedArrays.purchases_in_euro([Roof.SOUTH], [[renewed], [Roof.EAST], [Roof.EAST, renewed]])

        assert bought == {
            "azimuth_180_tilt_30_renewed": pytest.approx(3600.0 * StagedArrays.PRICE_RISE_PER_YEAR**2),
            "azimuth_90_tilt_30": pytest.approx(2400.0 * StagedArrays.PRICE_RISE_PER_YEAR**4),
            "azimuth_180_tilt_30_renewed#exchange_stage3": pytest.approx(3600.0 * StagedArrays.PRICE_RISE_PER_YEAR**6),
        }

    def test_new_modules_take_the_place_of_the_buildings_while_an_array_of_the_plan_goes(self) -> None:
        """Stage 1 adds 2 kWp in the east; stage 2 drops them and renews the 3 kWp in the south, one purchase with one old array."""
        bought = StagedArrays.purchases_in_euro([Roof.SOUTH], [[Roof.SOUTH, Roof.EAST], [{**Roof.SOUTH, "installation_year": 2026}]])

        assert bought == {
            "azimuth_90_tilt_30": pytest.approx(2400.0 * StagedArrays.PRICE_RISE_PER_YEAR**2),
            "azimuth_180_tilt_30_renewed": pytest.approx(3600.0 * StagedArrays.PRICE_RISE_PER_YEAR**4),
        }

    def test_the_same_modules_on_a_larger_share_are_other_modules(self) -> None:
        """3 kWp on 25 % and then 3 kWp on 50 % of the south face: nothing is added, so both arrays are paid, under two names."""
        first = {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000}
        bought = StagedArrays.purchases_in_euro([], [[first], [{**first, "used_area_in_percent": 50}]])

        assert bought == {
            "azimuth_180_tilt_30": pytest.approx(3600.0 * StagedArrays.PRICE_RISE_PER_YEAR**2),
            "azimuth_180_tilt_30#exchange_stage2": pytest.approx(3600.0 * StagedArrays.PRICE_RISE_PER_YEAR**4),
        }


@pytest.mark.base
class TestAReadersQuote:
    """A quote is for the whole measure, however many arrays it buys."""

    SUBJECTS: ClassVar[Dict[str, Optional[ComponentType]]] = dict.fromkeys(("pv-a-PVSystem", "pv-b-PVSystem", "pv-c-PVSystem"), ComponentType.PV)

    def test_the_first_array_the_stage_buys_carries_the_quote(self) -> None:
        """An array of an earlier stage is passed over; the others of the stage cost nothing beside it."""
        rule = MainSubjects.rules()["photovoltaic_system"]

        assert rule.resolve("photovoltaic_system", 2, self.SUBJECTS, {"pv-b-PVSystem", "pv-c-PVSystem"}) == (
            "pv-b-PVSystem", ("pv-a-PVSystem", "pv-c-PVSystem"),
        )
        assert MainSubjectRule.from_json(rule.to_json(), "rule") == rule

    def test_a_quote_for_a_later_stage_prices_the_array_of_that_stage(self) -> None:
        """The south array of stage 1 is still on the roof in stage 2, and the quote for stage 2 passes over it to the east one."""
        stages = [StagedArrays.stage(Roof.translated([], plan), index) for index, plan in enumerate((None, [Roof.SOUTH], [Roof.SOUTH, Roof.EAST]))]
        east, south = "pv-azimuth_90_tilt_30-PVSystem", "pv-azimuth_180_tilt_30-PVSystem"
        parsed = StagedParameters(None, investment_overrides=(StatedQuote(2, "photovoltaic_system", 5000.0, "a quote"),))
        stages[1] = replace(stages[1], measures=())  # a quote is taken for the stage that begins the measure, here stage 2

        (quote,) = StagedCli.investment_overrides(parsed, stages, StagedArrays.mapping(stages))

        assert (quote.main_subject, quote.other_subjects) == (east, (south,))

    def test_a_quote_for_a_stage_that_keeps_every_array_is_refused_as_a_wrong_parameter(self) -> None:
        """The plan restates the building's array and buys none: the reader is told so, and it is no fault of the translator."""
        stages = [StagedArrays.stage(Roof.translated([Roof.SOUTH], plan), index) for index, plan in enumerate((None, [Roof.SOUTH]))]
        parsed = StagedParameters(None, investment_overrides=(StatedQuote(1, "photovoltaic_system", 5000.0, "a quote"),))

        with pytest.raises(StagedEvaluationError) as refused:
            StagedCli.investment_overrides(parsed, stages, StagedArrays.mapping(stages))

        assert ["buys nothing for 'photovoltaic_system'" in problem["message"] for problem in refused.value.problems] == [True]

    def test_a_measure_that_buys_one_unit_still_refuses_two(self) -> None:
        """Two heat pumps in one stage are a mistake of the translator, not a choice."""
        rule = MainSubjectRule(MainSubjectRuleKind.ASSET_CLASS, frozenset({ComponentType.PV}))

        with pytest.raises(MainSubjectError):
            rule.resolve("photovoltaic_system", 1, self.SUBJECTS, {"pv-a-PVSystem"})


@pytest.mark.base
class TestTheIrishSolarGrant:
    """The arrays bought together share one grant, because it is for the dwelling."""

    @staticmethod
    def grants_in_euro(
        new_sizes_in_kwp: Sequence[float], kept_size_in_kwp: Optional[float] = None, quoted_prices_in_euro: Sequence[Optional[float]] = ()
    ) -> Dict[str, float]:
        """Return the grant of every array, for a house that buys the given sizes, some at a quoted price, beside an array it keeps."""
        sizes = {f"new_{index}": size for index, size in enumerate(new_sizes_in_kwp)}
        register = ExistingAssetRegister()
        if kept_size_in_kwp is not None:
            sizes["kept"] = kept_size_in_kwp
            register = ExistingAssetRegister([
                ExistingAsset(
                    asset_class=ComponentType.PV, size=kept_size_in_kwp, size_unit=Units.KILOWATT, installation_year=2018, is_functional=True,
                    replaced_by_asset_classes=[], subject="kept",
                )
            ])
        facts = {name: ComponentCostFacts(asset_class=ComponentType.PV, size=size, size_unit=Units.KILOWATT) for name, size in sizes.items()}
        for name, price_in_euro in zip(list(facts), quoted_prices_in_euro, strict=False):
            if price_in_euro is not None:
                facts[name].purchase_cost_override_in_euro = UncertainValue.exact(price_in_euro)
                facts[name].override_source = "a quote"
        inputs = EvaluationInputs(
            simulation_year=2026, simulated_period_fraction=1.0, existing_assets=register,
            cost_facts=[SubjectCostFacts(name, fact) for name, fact in facts.items()],
            subsidy_context=SubsidyContext(
                applicant=ApplicantProfile(actor=ApplicantActor.OWNER_OCCUPIER),
                building=SubsidyBuildingContext(construction_year=1990, dwelling_type=DwellingType.DETACHED, heated_floor_area_in_m2=120.0),
            ),
        )
        perspective = Perspective(
            id="with_subsidies", installation_context=InstallationContext.BROWNFIELD, subsidy_mode=SubsidyMode.full(),
            accounting=Accounting.FINANCIAL, actor_scope=ActorScope.OWNER_OCCUPIER,
        )
        evaluator = EconomicEvaluator(CostDatabase(), EconomicParameters(country="IE", price_basis_year=2026), subsidy_catalog=SubsidyCatalog.load("IE"))
        return {
            entry.subject: -entry.amount_in_euro.best_estimate
            for entry in evaluator.evaluate(inputs, perspective).timeline.entries
            if entry.category is CostCategory.SUBSIDY and entry.subsidy_scheme_id == "IE_SEAI_SOLAR_PV"
        }

    @pytest.mark.parametrize(
        "sizes_in_kwp, grants_in_euro",
        [([4.0], [1800.0]), ([2.0, 2.0], [900.0, 900.0]), ([1.0, 2.0], [1600.0 / 3.0, 3200.0 / 3.0]), ([3.0, 3.0], [900.0, 900.0])],
    )
    def test_the_arrays_of_a_stage_share_one_grant_by_their_size(self, sizes_in_kwp: List[float], grants_in_euro: List[float]) -> None:
        """700 EUR per kWp for the first two and 200 EUR for the next two, at most 1,800 EUR, split by size."""
        assert list(self.grants_in_euro(sizes_in_kwp).values()) == pytest.approx(grants_in_euro)

    def test_an_array_the_house_keeps_takes_no_part_of_the_grant(self) -> None:
        """Beside a kept array of 3 kWp, a new one of 2 kWp gets its full 1,400 EUR."""
        assert self.grants_in_euro([2.0], kept_size_in_kwp=3.0) == {"new_0": pytest.approx(1400.0)}

    def test_an_array_of_size_zero_gets_nothing(self) -> None:
        """The engine takes an array of 0 kWp as not installed, so it has no part of a grant to divide."""
        assert not any(self.grants_in_euro([0.0]).values())

    def test_a_quote_for_both_arrays_keeps_the_whole_grant(self) -> None:
        """The first array carries the quote of 9,000 EUR and the second costs nothing, so the first gets all 1,800 EUR."""
        grants = self.grants_in_euro([3.0, 2.0], quoted_prices_in_euro=[9000.0, 0.0])

        assert sum(grants.values()) == pytest.approx(1800.0) and grants["new_0"] == pytest.approx(1800.0)


@pytest.mark.extendedbase
def test_a_house_with_two_arrays_is_simulated_and_has_one_figure_of_each_kpi(tmp_path: Path) -> None:
    """Both arrays feed the house for one day, and the KPIs the result document reads name one value each."""
    system_path, parameters_path = tmp_path / "two_arrays.energy_system.yaml", tmp_path / "one_day.simulation.yaml"
    system_path.write_text(dump_energy_system(Roof.translated([], [Roof.SOUTH, Roof.EAST]).model), encoding="utf-8")
    parameters = {
        "start_date": "2019-06-15T00:00:00", "end_date": "2019-06-16T00:00:00", "seconds_per_timestep": 900, "country": "IE", "logging_level": 3,
        "post_processing_options": ["COMPUTE_KPIS", "WRITE_KPIS_TO_JSON"],
    }
    parameters_path.write_text(yaml.safe_dump(parameters), encoding="utf-8")

    run_energy_system(system_path, parameters_path, result_directory=str(tmp_path / "results"))

    document = KpiDocument.load(tmp_path / "results")
    assert document is not None
    assert document.number(KpiSources.ENERGY_DEMAND_NAME) is not None and document.number(KpiSources.SELF_SUFFICIENCY_NAME) is not None
