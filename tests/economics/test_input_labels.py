"""Every input the cost engine records gets a readable English label from the committed name tables.

`hisim/economics/input_labels.py` builds the label of a ledger record from its parameter and ``input_names.json``:
"devices_IE.PV@2026.specific_investment" becomes "Photovoltaics, price per kW". The tests below pin one label per
kind of parameter, refuse what the tables cannot name, and fail on a row, field, scheme or path of the shipped data
that has no name, so that no input is ever published under a bare identifier.
"""

import dataclasses
import glob
import json
import os
import typing
from dataclasses import replace
from pathlib import Path
from typing import List, Optional, Set, Union

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.actors import DE2024Ruleset, TenancyFact
from hisim.economics.calculators.aggregation import DeliveredHeatRecords
from hisim.economics.calculators.context_resolution import RegisterCostField, RegisterStatement
from hisim.economics.calculators.contract_terms import ContractTermRecords
from hisim.economics.calculators.financing_application import LoanTerm, LoanTermRecords
from hisim.economics.calculators.subsidy_inputs import SubsidyInputRecords
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.catalog_entries import DeviceEntry, EnergyPriceEntry
from hisim.economics.database import CostDatabase
from hisim.economics.engine_defaults import EngineParameter
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs
from hisim.economics.facts import ExistingAsset
from hisim.economics.financing import FinancingPlan
from hisim.economics.input_labels import InputLabelError, InputLabels, InputNames, LabelTemplate, NameTable, SubjectNaming
from hisim.economics.perspectives import Accounting, InstallationContext, Perspective, SubsidyMode
from hisim.economics.subsidies import SubsidyCatalog
from hisim.economics.subsidies.assessment import SubsidyContext
from hisim.economics.tariffs import load_tariff_contract
from hisim.loadtypes import ComponentType, Units
from tests.test_economics_report_goldens import PARAMETERS, PERSPECTIVES
from tests.test_economics_stated_provenance import _flat_contract
from tests.test_economics_unrecorded_reads import _gas_inputs

pytestmark = pytest.mark.base


class ShippedData:
    """Where the shipped data lives, and the countries with a subsidy catalogue."""

    COST_DATABASE = Path(CostDatabase.DEFAULT_PATH)
    COUNTRIES = ("DE", "IE", "AT")


@pytest.fixture(name="names", scope="module")
def fixture_names() -> InputNames:
    """The committed name tables."""
    return InputNames.load()


def _record(parameter: str, value: Union[UncertainValue, float, str] = 1.0, unit: Optional[str] = "1") -> ParameterProvenance:
    """A record of one input; only the parameter, the value and the unit matter to its label."""
    return ParameterProvenance(parameter=parameter, value=value, origin=ParameterOrigin.SIMULATION_OUTPUT, detail="test", unit=unit)


def _labels(names: InputNames, subjects: Optional[SubjectNaming] = None, scheme_names: Optional[dict] = None) -> InputLabels:
    """A label builder over the committed tables, with a few subjects and schemes of the Irish mockup."""
    naming = subjects or SubjectNaming(
        asset_classes={
            "PVSystem": ComponentType.PV,
            "PVSystem#increment_stage2": ComponentType.PV,
            "Envelope": ComponentType.WALL_EXTERNAL_INSULATION,
            "Envelope.Windows": ComponentType.WINDOWS_TRIPLE_GLAZED,
        },
        measure_ids={"hot_water_tank_and_pipe_insulation": "hot_water_tank_and_pipe_insulation", "PVSystem": "photovoltaic_system"},
    )
    return InputLabels(
        names, naming, scheme_names or {"IE_SEAI_SOLAR_PV": "SEAI solar PV grant", "SOFT_LOAN": "Soft loan"}, {"eps_rigid_board": "EPS Rigid board"}
    )


class TestOneLabelPerKindOfParameter:
    """Each kind of parameter is named by its own rule; a wrong rule or table entry changes the pinned label."""

    @pytest.mark.parametrize(
        "parameter, value, unit, label",
        [
            ("devices_IE.PV@2026.specific_investment", UncertainValue(900.0, 750.0, 1150.0), "EUR/kW", "Photovoltaics, price per kW"),
            ("devices_IE.ELECTRICITY_METER@2026.specific_investment", 300.0, "EUR", "Electricity meter, price per device"),
            ("devices_IE.SPACE_HEATING_STORAGE@2026.embodied_co2", 0.6, "kg/liter", "Heating buffer tank, embodied CO2 per litre"),
            ("devices_IE.GAS_HEATER@2026.service_life_in_years", 18.0, "a", "Gas boiler, service life"),
            ("devices_DE.HEAT_PUMP@2024.specific_investment", 1600.0, "EUR/kW", "Heat pump, price per kW"),
            ("energy_prices_IE.ELECTRICITY@2026.emission_factor_in_kg_per_kwh", 0.28, "kg/kWh", "Electricity, CO2 emission factor"),
            ("energy_prices_IE.ELECTRICITY_FEED_IN@2026.feed_in_kind", "MARKET_LINKED", None, "Electricity fed into the grid, kind of feed-in payment"),
            ("escalation_defaults_IE.carriers.ELECTRICITY", 0.02, "1/a", "Electricity, price escalation per year"),
            ("escalation_defaults_DE.asset_classes.HEAT_PUMP", 0.02, "1/a", "Heat pump, price escalation per year"),
            ("co2_price_paths.IE.central@2030", 71.0, "EUR/t", "CO2 price in 2030, central path"),
            ("co2_price_paths.eu_shared.ets2_central@2030", 120.0, "EUR/t", "CO2 price in 2030, ETS2 central path"),
            ("allocation_DE_2024.modernization_levy.levy_rate_per_year", 0.08, "1/a", "Modernisation levy, share of the cost per year"),
            ("subsidy.IE_SEAI_SOLAR_PV", UncertainValue.exact(1800.0), "EUR", "SEAI solar PV grant, amount"),
            ("subsidy.IE_SEAI_SOLAR_PV", "TIERED_PER_UNIT", None, "SEAI solar PV grant, kind of benefit"),
            ("subsidy.SOFT_LOAN.benefit.interest_rate", 0.01, "1/a", "Soft loan, loan interest rate"),
            ("subsidy_context.building.construction_year", 1975.0, "calendar year", "Grant eligibility, construction year of the building"),
            ("parameters.interest_rate", 0.03, "1/a", "Interest rate"),
            ("parameters.energy_prices.NATURAL_GAS.working_price_in_euro_per_kwh", 0.12, "EUR/kWh", "Natural gas, price per kWh"),
            ("parameters.energy_price_escalation_rates.HEATING_OIL", 0.03, "1/a", "Heating oil, price escalation per year"),
            ("financing.nominal_interest_rate", 0.04, "1/a", "Loan, interest rate"),
            ("economic_context.living_area_in_m2", 150.0, "m2", "Living area"),
            ("existing_assets.GAS_HEATER.installation_year", 2008.0, "calendar year", "Existing gas boiler, installation year"),
            ("simulation.ELECTRICITY.energy_bought", 6850.0, "kWh/a", "Electricity bought per year"),
            ("simulation.ELECTRICITY.billed_peak", 9.5, "kW", "Electricity, peak power billed"),
            ("simulation.useful_heat_delivered", 43829.0, "kWh/a", "Useful heat delivered per year"),
            ("tariffs.TEST_FLAT.standing_charge_in_euro_per_year", 100.0, "EUR/a", "Tariff, standing charge per year"),
            ("tariffs.TEST_TOU.supply.bands.HT.price_in_euro_per_kwh", 0.35, "EUR/kWh", "Tariff, price per kWh in the time band HT"),
            ("PVSystem.size", 12.03, "kW", "Photovoltaics, size"),
            ("PVSystem#increment_stage2.count", 1.0, "1", "Photovoltaics, number of units"),
            ("Envelope.Windows.technical_attributes.u_value", 0.8, "W/(m2*K)", "Triple-glazed windows, U-value"),
            ("hot_water_tank_and_pipe_insulation.quoted_purchase_in_euro", 450.0, "EUR", "Hot water tank and pipe insulation, quoted price"),
            ("materials.eps_rigid_board.co2_footprint_a1_a3_c3_c4_kg_m2", 21.2, "kg/m2", "EPS Rigid board, CO2 footprint per m2"),
            ("envelope.facade.area_in_m2", 140.0, "m2", "Facade, area"),
            ("envelope.window.area_in_m2", 20.0, "m2", "Windows, area"),
        ],
    )
    def test_the_label(self, names, parameter, value, unit, label):
        """The parameter's kind decides the rule, and the tables give every part."""
        assert _labels(names).label(_record(parameter, value, unit)) == label

    def test_a_subject_is_named_after_its_asset_class_before_its_measure(self, names):
        """A subject a measure created and priced as an asset class reads as the asset class, as its cost row does."""
        assert _labels(names).label(_record("PVSystem.size", 12.0, "kW")) == "Photovoltaics, size"


class TestWhatCannotBeNamedIsRefused:
    """A parameter the tables cannot name raises, so a document is never written with an identifier as a label."""

    @pytest.mark.parametrize(
        "parameter, value, unit",
        [
            ("devices_IE.NO_SUCH_CLASS@2026.service_life_in_years", 18.0, "a"),
            ("devices_IE.PV@2026.no_such_field", 1.0, "1"),
            ("devices_IE.PV@2026.specific_investment", 900.0, "EUR/furlong"),
            ("devices_IE", 1.0, "1"),
            ("devices_DE.HEAT_PUMP.specific_investment", 1600.0, "EUR/kW"),
            ("subsidy.UNKNOWN_SCHEME", UncertainValue.exact(100.0), "EUR"),
            ("subsidy.IE_SEAI_SOLAR_PV", 0.3, "1"),
            ("subsidy_context.applicant.shoe_size", 42.0, "1"),
            ("parameters.no_such_parameter", 1.0, "1"),
            ("simulation.useful_heat_delivered.extra", 1.0, "kWh/a"),
            ("simulation.ELECTRICITY.useful_heat_delivered", 1.0, "kWh/a"),
            ("simulation.energy_bought", 1.0, "kWh/a"),
            ("UnknownSubject.size", 1.0, "kW"),
            ("PVSystem.no_such_field", 1.0, "1"),
            ("materials.unnamed_board.co2_footprint_a1_a3_c3_c4_kg_m2", 1.0, "kg/m2"),
            ("materials.eps_rigid_board.no_such_property", 1.0, "1"),
            ("envelope.chimney.area_in_m2", 1.0, "m2"),
            ("envelope.facade.u_value", 1.0, "W/(m2*K)"),
        ],
    )
    def test_it_raises(self, names, parameter, value, unit):
        """An unknown row, field, scheme, shape or subject raises `InputLabelError`, never a label made of the id."""
        with pytest.raises(InputLabelError):
            _labels(names).label(_record(parameter, value, unit))

    def test_a_subject_without_asset_class_or_measure_is_refused(self, names):
        """A subject no table can name raises instead of falling back to its identifier."""
        labels = _labels(names, SubjectNaming(asset_classes={}, measure_ids={}))
        with pytest.raises(InputLabelError, match="no asset class and no catalogue measure"):
            SubjectNaming(asset_classes={}, measure_ids={"x": "x"}).name(names, "y")
        with pytest.raises(InputLabelError):
            labels.label(_record("Battery.size", 5.0, "kWh"))


class TestTheStaticHelpers:
    """The three static functions of the label builder, called directly."""

    @pytest.mark.parametrize("unit, key", [("EUR/kW", "kW"), ("kg/liter", "liter"), ("EUR/m2", "m2"), ("EUR", "device"), ("kg", "device")])
    def test_per_unit_key(self, unit, key):
        """A price per unit of size is per the unit's denominator; one without a denominator is per whole device."""
        assert InputLabels.per_unit_key(unit) == key

    def test_per_unit_key_refuses_no_unit(self):
        """A value without a unit is no price per anything."""
        with pytest.raises(InputLabelError):
            InputLabels.per_unit_key(None)

    def test_subject_of_takes_the_longest_subject(self):
        """A subject's name may contain dots, so the longest subject the parameter starts with wins."""
        assert InputLabels.subject_of("Envelope.Windows.size", ["Envelope", "Envelope.Windows"]) == "Envelope.Windows"
        assert InputLabels.subject_of("Envelope.size", ["Envelope", "Envelope.Windows"]) == "Envelope"

    def test_subject_of_needs_a_dot_after_the_subject(self):
        """The parameter "PVSystem2.size" is no field of the subject "PVSystem", and no parameter of an unknown subject matches."""
        assert InputLabels.subject_of("PVSystem2.size", ["PVSystem"]) is None
        assert InputLabels.subject_of("size", ["PVSystem"]) is None

    def test_matched_returns_the_groups(self):
        """A parameter of the promised shape gives its parts."""
        match = InputLabels.matched(InputLabels.EXISTING_ASSET, "existing_assets.GAS_HEATER.size")
        assert (match["row"], match["field"]) == ("GAS_HEATER", "size")

    def test_matched_refuses_another_shape(self):
        """A parameter of the prefix but not the shape raises instead of being named in part."""
        with pytest.raises(InputLabelError):
            InputLabels.matched(InputLabels.EXISTING_ASSET, "existing_assets.size")


class TestTheTablesFile:
    """`InputNames.load` reads only a complete file of the version it knows."""

    def _write(self, tmp_path: Path, **changes) -> Path:
        """Write the committed file with some top-level keys changed (None removes a key)."""
        raw = json.loads(InputNames.FILE_PATH.read_text(encoding="utf-8"))
        for key, value in changes.items():
            if value is None:
                raw.pop(key)
            else:
                raw[key] = value
        path = tmp_path / "input_names.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        return path

    def test_the_committed_file_loads(self):
        """The shipped tables are complete and well-formed."""
        assert set(InputNames.load().tables) == set(NameTable)

    @pytest.mark.parametrize(
        "changes, message",
        [
            ({"schema_version": 2}, "schema_version"),
            ({"measures": None}, "missing tables"),
            ({"colours": {"red": "red"}}, "unknown tables"),
            ({"carriers": {"ELECTRICITY": " "}}, "non-empty text"),
            ({"asset_classes": {"HEAT_PUMP": "heat pump"}}, "HEAT_PUMP.*result_value"),
            ({"asset_classes": {"HEAT_PUMP": {"name": "heat pump"}}}, "HEAT_PUMP.*result_value"),
        ],
    )
    def test_it_refuses_a_defective_file(self, tmp_path, changes, message):
        """Another version, a missing or unknown table, an empty text and an asset class without its value in results each fail the load."""
        with pytest.raises(ValueError, match=message):
            InputNames.load(self._write(tmp_path, **changes))

    def test_a_template_naming_a_part_its_rule_does_not_give_is_refused(self, tmp_path):
        """A template edited to name a part its parameter does not have fails, instead of leaving a brace in a label."""
        templates = dict(json.loads(InputNames.FILE_PATH.read_text(encoding="utf-8"))["templates"])
        templates["loan_term"] = "loan of {scheme}, {loan_term}"
        names = InputNames.load(self._write(tmp_path, templates=templates))
        with pytest.raises(InputLabelError, match="scheme"):
            _labels(names).label(_record("financing.nominal_interest_rate", 0.04, "1/a"))


class TestEveryNameTheShippedDataNeedsExists:
    """The missing-name test: every row, field, scheme and path the shipped data and the engine can record has a text.

    Each test enumerates one vocabulary from its source of truth (an enum, a data file, a catalogue), so a new member
    without a name fails here, before a document is written.
    """

    @staticmethod
    def _missing(names: InputNames, table: NameTable, keys) -> List[str]:
        """Return the keys a table has no text for."""
        return sorted(key for key in keys if key not in names.tables[table])

    def test_every_template_exists(self, names):
        """Every way a label is joined has its pattern."""
        assert self._missing(names, NameTable.TEMPLATES, [template.value for template in LabelTemplate]) == []

    def test_every_asset_class_and_carrier_has_a_name(self, names):
        """Every asset class a subject or row may name, and every carrier, has a name; no name is of a member that does not exist."""
        assert set(names.tables[NameTable.ASSET_CLASSES]) == {member.name for member in ComponentType}
        assert set(names.tables[NameTable.CARRIERS]) == {member.value for member in EnergyCarrier}

    def test_every_field_of_a_device_and_a_price_row_has_a_text(self, names):
        """Every field a provenance block covers, under the name the ledger records it by, has a text."""
        device_fields = {DeviceEntry.FILE_KEY_OF_FIELD.get(name, name) for name in DeviceEntry.provenance_fields()}
        assert self._missing(names, NameTable.DEVICE_FIELDS, device_fields) == []
        assert self._missing(names, NameTable.ENERGY_PRICE_FIELDS, EnergyPriceEntry.provenance_fields()) == []

    def test_every_size_unit_of_the_shipped_devices_is_named(self, names):
        """A price per size unit reads "per kW", "per litre", ...; a row of a new size unit needs that word first."""
        size_units: Set[str] = set()
        for path in glob.glob(os.path.join(ShippedData.COST_DATABASE, "devices_*.json")):
            size_units |= self._size_units(json.loads(Path(path).read_text(encoding="utf-8")))
        assert size_units, "no size unit found in the shipped device files"
        assert self._missing(names, NameTable.PER_UNITS, size_units | {InputLabels.WHOLE_DEVICE_KEY}) == []

    @classmethod
    def _size_units(cls, node) -> Set[str]:
        """Return every `per_unit` a device file states, of its prices and of its embodied CO2."""
        found: Set[str] = set()
        if isinstance(node, dict):
            if isinstance(node.get("per_unit"), str):
                found.add(node["per_unit"])
            for value in node.values():
                found |= cls._size_units(value)
        elif isinstance(node, list):
            for value in node:
                found |= cls._size_units(value)
        return found

    def test_every_co2_price_path_is_named(self, names):
        """Every path of the shipped CO2 price file, the shared EU ones included, has a name."""
        raw = json.loads((ShippedData.COST_DATABASE / "co2_price_paths.json").read_text(encoding="utf-8"))
        paths = set(raw["eu_shared"]) | {path for country in raw["countries"].values() for path in country}
        assert self._missing(names, NameTable.CO2_PRICE_PATHS, paths) == []

    def test_every_value_of_the_shipped_allocation_rules_is_named(self, names):
        """Every value the German allocation file records for the levy and the maintenance split has a text."""
        ruleset = DE2024Ruleset.load()
        labels = _labels(names)
        for record in ruleset.levy_rule_records() + [ruleset.maintenance_share_record()]:
            assert labels.label(record)

    def test_every_shipped_subsidy_scheme_has_a_display_name(self):
        """A scheme is named by its catalogue's display name, so every scheme must state one."""
        unnamed = [scheme.id for country in ShippedData.COUNTRIES for scheme in SubsidyCatalog.load(country).schemes if not scheme.display_name]
        assert unnamed == []

    def test_every_answer_a_scheme_can_read_is_named(self, names):
        """Every field of the applicant and the building, every field a shipped scheme or question reads, has a text."""
        fields = set(self._context_fields(SubsidyContext().applicant, "applicant")) | set(self._context_fields(SubsidyContext().building, "building"))
        measure_fields: Set[str] = set()
        for country in ShippedData.COUNTRIES:
            for scheme in SubsidyCatalog.load(country).schemes:
                for field_name in SubsidyInputRecords.fields_read(scheme):
                    root, rest = field_name.split(".", 1)
                    if root == SubsidyInputRecords.MEASURE_ROOT:
                        measure_fields.add(rest)
                    elif root != SubsidyInputRecords.PACKAGE_ROOT:
                        fields.add(field_name)
            questions = json.loads((Path(SubsidyCatalog.DEFAULT_PATH) / f"questions_{country}.json").read_text(encoding="utf-8"))
            fields |= {question["field"] for question in questions["questions"]}
        fields |= set(SubsidyInputRecords.UNITS)
        assert self._missing(names, NameTable.SUBSIDY_CONTEXT_FIELDS, fields) == []
        assert self._missing(names, NameTable.SUBJECT_FIELDS, measure_fields | set(SubsidyInputRecords.FACT_UNITS)) == []

    @classmethod
    def _context_fields(cls, facts, prefix: str) -> List[str]:
        """Return the dotted path of every field of a context dataclass and of the dataclasses its fields hold."""
        paths = []
        hints = typing.get_type_hints(type(facts))
        for field in dataclasses.fields(facts):
            paths.append(f"{prefix}.{field.name}")
            nested = [candidate for candidate in typing.get_args(hints[field.name]) if dataclasses.is_dataclass(candidate)]
            paths += [f"{prefix}.{field.name}.{inner.name}" for kind in nested for inner in dataclasses.fields(kind)]
        return paths

    def test_every_parameter_of_the_evaluation_is_named(self, names):
        """Every engine default, every loan term, every escalation rate the parameters may state and every context fact has a text."""
        assert self._missing(names, NameTable.PARAMETERS, [parameter.value for parameter in EngineParameter]) == []
        assert self._missing(names, NameTable.PARAMETERS, ["spread_escalation_rate", "grid_fee_escalation_rate"]) == []
        assert self._missing(names, NameTable.LOAN_TERMS, [term.value for term in LoanTerm]) == []
        assert self._missing(names, NameTable.SUBSIDY_BENEFIT_TERMS, LoanTermRecords.SCHEME_BENEFIT_KEYS.values()) == []
        context = [fact.value for fact in TenancyFact] + [DeliveredHeatRecords.DECLARED_PARAMETER.split(".", 1)[1]]
        assert self._missing(names, NameTable.ECONOMIC_CONTEXT, context) == []

    def test_every_field_of_an_existing_asset_is_named(self, names):
        """The register's stated prices, its age, installation year, service life and size all have a text."""
        asset = ExistingAsset(
            asset_class=ComponentType.GAS_HEATER, size=18.0, size_unit=Units.KILOWATT, installation_year=2009, stated_age_in_years=15
        )
        records = [RegisterStatement.age_record(asset), RegisterStatement.size_record(asset), RegisterStatement.service_life_record(asset, 25.0)]
        records += [field.record(asset, UncertainValue.exact(100.0)) for field in RegisterCostField]
        labels = _labels(names)
        assert all(labels.label(record) for record in records)
        dated = replace(asset, stated_age_in_years=None)
        assert labels.label(RegisterStatement.age_record(dated)) == "Existing gas boiler, installation year"

    def test_every_field_a_subject_states_is_named(self, names):
        """Size, count and every override field of the cost facts have a text."""
        fields = ["size", "count", "quoted_purchase_in_euro", "anyway_share", "share_of_energy_sold", *ComponentCostFacts.OVERRIDE_UNITS]
        assert self._missing(names, NameTable.SUBJECT_FIELDS, fields) == []

    def test_every_term_of_a_tariff_contract_is_named(self, names):
        """Every term of the shipped contracts and of a flat in-memory contract has a text."""
        labels = _labels(names)
        contracts = [load_tariff_contract(Path(path).stem) for path in glob.glob(os.path.join(ShippedData.COST_DATABASE, "tariffs", "*.json"))]
        for contract in contracts + [_flat_contract()]:
            for record_ids in ContractTermRecords.terms_by_category(contract).values():
                for term in record_ids:
                    assert labels.label(ContractTermRecords.record(contract, term))


class TestEveryRecordOfRealEvaluationsIsNamed:
    """Every record of the report fixture's evaluations, DE and IE, every perspective, gets a label.

    The fixture books investments, replacements, a register of old assets, subsidies with their answers, a loan, the
    rent split, a gas and an electricity bill, feed-in and the CO2 damage, so its ledgers hold nearly every kind of
    parameter the engine records.
    """

    @pytest.mark.parametrize("country", ["DE", "IE"])
    def test_every_record_is_named(self, names, country):
        """No record of a real ledger raises, and no label is its own parameter."""
        parameters = replace(PARAMETERS, country=country)
        catalog = SubsidyCatalog.load(country)
        evaluator = EconomicEvaluator(CostDatabase(), parameters, subsidy_catalog=catalog)
        inputs: EvaluationInputs = _gas_inputs()
        subjects = SubjectNaming({facts.subject: facts.facts.asset_class for facts in inputs.cost_facts}, {})
        labels = InputLabels(names, subjects, {scheme.id: scheme.short_label for scheme in catalog.schemes if scheme.display_name})
        perspectives = list(PERSPECTIVES) + [
            Perspective(id="macro", installation_context=InstallationContext.BROWNFIELD, accounting=Accounting.MACROECONOMIC),
            Perspective(id="loan", installation_context=InstallationContext.BROWNFIELD, subsidy_mode=SubsidyMode.full(), financing=FinancingPlan()),
        ]
        named = 0
        for perspective in perspectives:
            result = evaluator.evaluate(inputs, perspective)
            assert result.ledger is not None
            for record in result.ledger.records:
                label = labels.label(record)
                assert label and label != record.parameter and label[0] == label[0].upper()
                named += 1
        assert named > 100
