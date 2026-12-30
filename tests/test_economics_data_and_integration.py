"""Cost-fact contract, shipped data files, and database resolution (roadmap/cost_spec.md §3.4-§3.5, §9).

First of the three data/integration test files (split per the PR-3 review's 500-line rule):
the cost-fact contract of the adopted components, shipped data-file sanity, resolved device
and price entries with their provenance, the uniform EUR/kWh basis (D26 — shipped values are
the as-published quotes over the PhysicsConfig heating values), and located loader errors.
Spot-series parsing, validation gaps and serialization are in
`test_economics_data_serialization.py`; the CLI is in
`test_economics_cli.py`.
"""

import dataclasses
import os
import types
from typing import ClassVar, Dict, Tuple

import pytest

from hisim.config import SizingContext
from hisim.contracts.cost_facts import ComponentCostFacts, CostRelevance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.adapter import FactsExtractors
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.catalog_entries import EnergyPriceEntry
from hisim.economics.database import CostDatabase
from hisim.economics.validation import validate_all, validate_cost_database
from hisim.loadtypes import ComponentType, InstallationLocation, LoadTypes, Units
from hisim.physics_constants import PhysicsConfig
from tests.economics.synthetic_stages import human_judgement_provenance

pytestmark = pytest.mark.base

# The earlier heat pump class is deliberately absent: main retired it into the obsolete
# staging area (#604), and its `get_cost_facts` adoption went with the module. The fleet's
# heat pump is MoreAdvancedHeatPumpHPLib, which declares PRICED and is priced through the adapter
# table rather than the hook, so it has no declaration for this test to check.
# The last two elements of each row are what the builder is called with -- a legacy factory takes
# nothing, a preset takes the instance name of the component it configures -- and the sizing facts
# the configuration is then resolved against, empty when it has no sizable field. A preset leaves
# the capacity field at AUTO on purpose, so the facts are what turn it into the number the cost
# declaration is read from.
ADOPTED_COMPONENTS = [
    ("hisim.components.generic_pv_system", "PVSystem", "PVSystemConfig", "preset_rooftop", "config", ("PVSystem",),
     {"roof_area_in_m2": 168.9, "technical_room_location": InstallationLocation.UNHEATED_SPACE}),
    ("hisim.components.advanced_battery_bslib", "Battery", "BatteryConfig", "preset_sized_to_pv", "battery_config",
     ("Battery",), {
         "household_electricity_consumption_in_kwh_per_year": 4000.0,
         "pv_peak_power_in_watt": (10000.0,),
         "technical_room_location": InstallationLocation.UNHEATED_SPACE,
     }),
    ("hisim.components.electricity_meter", "ElectricityMeter", "ElectricityMeterConfig",
     "preset_standard", "config", ("ElectricityMeter",), {}),
]


def _build_config(module, config_class_name, default_factory, builder_args, sizing_facts):
    """Builds one adopted component's default configuration, sized if it has sizable fields.

    A preset may leave its capacity field at AUTO for a law to compute, and the cost declaration
    reads that field, so the configuration has to be resolved before it says anything about size.
    The facts come from the row rather than from a building, because this test is about the
    declaration and not about where the roof area comes from.

    Args:
        module: The already-imported component module.
        config_class_name: The configuration class to build.
        default_factory: The preset or legacy factory that builds it.
        builder_args: What that builder is called with.
        sizing_facts: The sizing facts to resolve against; empty for a class with no sizable field.

    Returns:
        The configuration, resolved where it needed resolving.
    """
    config_class = getattr(module, config_class_name)
    config = getattr(config_class, default_factory)(*builder_args)
    if sizing_facts:
        config = config.resolve(SizingContext(**sizing_facts))
    return config


def _facts_from_default_config(
    module_name, class_name, config_class_name, default_factory, config_attr, builder_args, sizing_facts
):
    """Builds a component's cost facts from its own default config, without constructing it.

    `get_cost_facts` reads only the config, so a `SimpleNamespace` carrying that config under both
    the component's own attribute name and the generic `config` name is enough — instantiating the
    real component would drag in simulation parameters, file loading and connections that have
    nothing to do with the declaration under test. Importing by name keeps this file free of
    top-level component imports.

    Returns:
        The component class, the default config, and the `ComponentCostFacts` it declares.
    """
    import importlib

    module = importlib.import_module(module_name)
    component_class = getattr(module, class_name)
    config = _build_config(module, config_class_name, default_factory, builder_args, sizing_facts)
    dummy = types.SimpleNamespace(**{config_attr: config, "config": config})
    return component_class, config, component_class.get_cost_facts(dummy)


class TestCostFactsContract:
    """§9.4: adopted components' declarations are machine-checked."""

    @pytest.mark.parametrize("spec", ADOPTED_COMPONENTS, ids=lambda spec: spec[1])
    def test_relevance_declared_and_facts_build(self, spec):
        """cost_relevance is declared; PRICED/METER facts build and validate."""
        component_class, _config, facts = _facts_from_default_config(*spec)
        assert component_class.cost_relevance in (CostRelevance.PRICED, CostRelevance.METER)
        assert isinstance(facts, ComponentCostFacts)
        assert facts.size > 0

    @pytest.mark.parametrize("spec", ADOPTED_COMPONENTS, ids=lambda spec: spec[1])
    def test_facts_resolve_against_every_shipped_database(self, spec):
        """Every declared asset class has entries in every shipped country database."""
        _component_class, _config, facts = _facts_from_default_config(*spec)
        database = CostDatabase()
        for country, basis_year in (("DE", 2024), ("AT", 2025), ("IE", 2026), ("DE", 2035), ("IE", 2035)):
            entry = database.get_device_entry(facts.asset_class, basis_year, country)
            assert entry.size_unit == facts.size_unit

    @pytest.mark.parametrize(
        "spec",
        [spec for spec in ADOPTED_COMPONENTS if spec[1] != "ElectricityMeter"],
        ids=lambda spec: spec[1],
    )
    def test_facts_respond_to_the_config(self, spec):
        """Doubling the capacity config field doubles the facts' size.

        The "uses the correct configuration" property, now machine-checked.
        """
        import importlib

        module_name, class_name, config_class_name, default_factory, config_attr, builder_args, facts = spec
        module = importlib.import_module(module_name)
        component_class = getattr(module, class_name)
        config_class = getattr(module, config_class_name)
        config = _build_config(module, config_class_name, default_factory, builder_args, facts)
        capacity_fields = [
            data_field.name for data_field in dataclasses.fields(config_class) if data_field.metadata.get("capacity")
        ]
        assert capacity_fields, f"{config_class_name} declares no capacity field metadata (§9.4)."
        field_name = capacity_fields[0]
        original = getattr(config, field_name)
        scaled_value = (
            original * 2
            if not hasattr(original, "value")
            else type(original)(original.value * 2, original.unit)
        )
        scaled_config = dataclasses.replace(config, **{field_name: scaled_value})
        dummy_base = types.SimpleNamespace(**{config_attr: config, "config": config})
        dummy_scaled = types.SimpleNamespace(**{config_attr: scaled_config, "config": scaled_config})
        base_size = component_class.get_cost_facts(dummy_base).size
        scaled_size = component_class.get_cost_facts(dummy_scaled).size
        assert scaled_size == pytest.approx(2.0 * base_size)


class TestDataFiles:
    """§9.6 data-file CI."""

    def test_shipped_data_passes_validation(self):
        """Schema, source completeness, question coverage: zero errors."""
        report = validate_all()
        assert report.errors == []

    def test_coverage_matrix_for_adopted_classes(self):
        """Every adopted asset class x shipped country has a device entry."""
        declared = {ComponentType.HEAT_PUMP, ComponentType.PV, ComponentType.BATTERY, ComponentType.ELECTRICITY_METER}
        carriers = {EnergyCarrier.ELECTRICITY, EnergyCarrier.ELECTRICITY_FEED_IN, EnergyCarrier.NATURAL_GAS}
        report = validate_cost_database(declared_asset_classes=declared, used_carriers=carriers)
        assert report.errors == []

    def test_unsourced_datapoint_fails(self, tmp_path):
        """An entry without source_ids cannot enter a calculation (§3.10)."""
        import json
        import shutil

        from hisim.economics.database import CostDataError

        clone = tmp_path / "cost_database"
        shutil.copytree(CostDatabase.DEFAULT_PATH, clone)
        devices_path = clone / "devices_DE.json"
        with open(devices_path, encoding="utf-8") as file:
            data = json.load(file)
        data["entries"][0]["source_ids"] = []
        with open(devices_path, "w", encoding="utf-8") as file:
            json.dump(data, file)
        with pytest.raises(CostDataError):
            CostDatabase(str(clone))


class TestResolvedEntries:
    """W2.1: resolution and provenance recording are one step."""

    def test_resolving_a_device_entry_records_its_provenance(self):
        """The database layer records; the caller only names the fields it prices from."""
        from hisim.contracts.provenance import ParameterOrigin
        from hisim.economics.provenance import ProvenanceLedger

        database = CostDatabase()
        ledger = ProvenanceLedger()
        resolved = database.resolve_device_entry(
            ComponentType.HEAT_PUMP, 2024, "DE", ledger, ("specific_investment", "service_life_in_years")
        )
        assert len(ledger) == 2
        assert resolved.provenance_ids == (
            resolved.provenance_id("specific_investment"),
            resolved.provenance_id("service_life_in_years"),
        )
        record = ledger.get(resolved.provenance_id("specific_investment"))
        assert record.origin == ParameterOrigin.DATABASE_ENTRY
        assert record.source_ids and record.value == resolved.entry.specific_investment

    def test_unrequested_field_has_no_provenance(self):
        """Reading a field nobody declared is a coding error, not a silent gap."""
        from hisim.economics.database import CostDataError
        from hisim.economics.provenance import ProvenanceLedger

        database = CostDatabase()
        resolved = database.resolve_device_entry(
            ComponentType.HEAT_PUMP, 2024, "DE", ProvenanceLedger(), ("specific_investment",)
        )
        with pytest.raises(CostDataError, match="no provenance was recorded"):
            resolved.provenance_id("maintenance_rate_per_year")

    def test_resolving_an_energy_price_records_its_provenance(self):
        """Same contract on the energy side."""
        from hisim.economics.provenance import ProvenanceLedger

        database = CostDatabase()
        ledger = ProvenanceLedger()
        resolved = database.resolve_energy_price(
            EnergyCarrier.ELECTRICITY, 2024, "DE", ledger, ("working_price_in_euro_per_kwh",)
        )
        assert len(ledger) == 1
        assert resolved.entry.carrier == EnergyCarrier.ELECTRICITY
        assert ledger.get(resolved.provenance_id("working_price_in_euro_per_kwh")).source_ids

    def test_missing_entry_still_raises_before_anything_is_recorded(self):
        """A failed resolution leaves no half-written provenance behind."""
        from hisim.economics.database import CostDataError
        from hisim.economics.provenance import ProvenanceLedger

        database = CostDatabase()
        ledger = ProvenanceLedger()
        with pytest.raises(CostDataError):
            database.resolve_device_entry(
                ComponentType.HEAT_PUMP, 1990, "DE", ledger, ("specific_investment",)
            )
        assert len(ledger) == 0

    def test_rehydrated_ledger_still_interns(self):
        """`from_json` restores the interning index, not only the records (§3.10).

        A ledger read back from `cost_provenance.json` must behave like the ledger it was written
        from: recording a record that is already in it returns the existing id and appends
        nothing. Rehydration used to refill the record list alone, so the first `record()` call on
        a rehydrated ledger duplicated an existing datapoint under a new id — which would silently
        renumber the ids that exported cash-flow rows already point at.
        """
        from hisim.contracts.evidence_vocabulary import EvidenceAuthor, EvidenceClass
        from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
        from hisim.economics.provenance import ProvenanceLedger

        original = ProvenanceLedger()
        first = ParameterProvenance(
            parameter="devices_XX.HEAT_PUMP@2024.specific_investment",
            value=1234.0,
            origin=ParameterOrigin.DATABASE_ENTRY,
            data_file="devices_XX.json",
            source_ids=("src_test",),
            unit="EUR/kW",
            evidence_class=EvidenceClass.JUDGEMENT,
            author=EvidenceAuthor.HUMAN,
        )
        second = ParameterProvenance(
            parameter="parameters.interest_rate",
            value=0.03,
            origin=ParameterOrigin.ENGINE_DEFAULT,
            source_ids=("src_expert_engine_defaults",),
            unit="1/a",
            evidence_class=EvidenceClass.JUDGEMENT,
            author=EvidenceAuthor.HUMAN,
        )
        first_id = original.record(first)
        second_id = original.record(second)

        rehydrated = ProvenanceLedger.from_json(original.to_json())
        assert len(rehydrated) == 2
        assert rehydrated.record(second) == second_id
        assert rehydrated.record(first) == first_id
        assert len(rehydrated) == 2


class TestEuroPerKilowattHourBasis:
    """D26: EUR/kWh everywhere, and a bill that does not move.

    Review finding 11 was that `BillingDeterminants.energy_bought_in_kwh` held tons for pellets
    and liters for oil, so every "EUR/kWh" label on those carriers was wrong. The fix moved the
    heating value from the quantity to the price, which is an identity on the *product*. The
    PR-2 review then moved the conversion from resolution time into the data files themselves
    (the `*_per_kwh` key holding a per-liter number was judged too confusing), so the shipped
    rows now carry true EUR/kWh and the as-published quote lives in each row's notes; the
    resolution-time conversion machinery remains for user-supplied native quotes. These tests
    pin both: the shipped values are the documented as-published quotes over the PhysicsConfig
    heating values, and the conversion path still works and still explains itself in the audit
    trail.
    """

    #: The as-published 2026 DE pellet quote (recorded in the shipped row's notes) and the
    #: PhysicsConfig heating value it was divided by.
    PELLET_QUOTE_2026_IN_EUR_PER_TON: ClassVar = {"minimum": 376.77, "best_estimate": 419.43, "maximum": 523.80}
    PELLET_EMISSION_2026_IN_KG_PER_TON = 51.0
    PELLET_KWH_PER_TON = 5000.0

    @staticmethod
    def _shipped_entry(carrier):
        """The as-shipped 2026 DE row for a carrier, straight out of the loaded lists."""

        database = CostDatabase()
        rows = [
            entry
            for entry in database.energy_prices["DE"]
            if entry.carrier == carrier and entry.year == 2026
        ]
        assert len(rows) == 1
        return database, rows[0]

    @classmethod
    def _native_pellet_variant(cls, shipped):
        """The shipped 2026 pellet row re-expressed as its as-published per-ton quote.

        This reconstructs the row the file carried before the PR-2 conversion, so the
        resolution-time conversion path — kept for user-supplied files — can be exercised
        against real shipped numbers.
        """
        quote = cls.PELLET_QUOTE_2026_IN_EUR_PER_TON
        return dataclasses.replace(
            shipped,
            working_price_in_euro_per_kwh=UncertainValue(
                best_estimate=quote["best_estimate"], minimum=quote["minimum"], maximum=quote["maximum"]
            ),
            emission_factor_in_kg_per_kwh=cls.PELLET_EMISSION_2026_IN_KG_PER_TON,
            quantity_unit="ton",
        )

    def test_shipped_pellet_price_is_the_published_quote_over_the_heating_value(self):
        """The stored EUR/kWh value is the notes' EUR/t quote divided by 5000 kWh/t, to four decimals.

        The numerical claim of the PR-2 conversion in one line: nothing was re-estimated, the
        as-published number was divided by the same PhysicsConfig heating value the engine used
        to divide by at resolution — so no pellet bill moved.
        """
        database, shipped = self._shipped_entry(EnergyCarrier.PELLETS)
        assert shipped.quantity_unit == "kWh"
        for slot, quote in self.PELLET_QUOTE_2026_IN_EUR_PER_TON.items():
            stored = getattr(shipped.working_price_in_euro_per_kwh, slot)
            assert stored == round(quote / self.PELLET_KWH_PER_TON, 4)
        assert shipped.emission_factor_in_kg_per_kwh == pytest.approx(
            self.PELLET_EMISSION_2026_IN_KG_PER_TON / self.PELLET_KWH_PER_TON, rel=1e-9
        )
        resolved = database.get_energy_price(EnergyCarrier.PELLETS, 2026, "DE")
        assert resolved is shipped  # already kWh: handed out unconverted, the very object

    #: The as-published wood-chip quotes in EUR/t (min, best estimate, max), with the words each shipped row's
    #: notes state them in, per (country, years). The legacy rows are degenerate bands.
    #: The Irish row and the German one of 2026 are not here: their sources state a price per kWh themselves.
    WOOD_CHIP_QUOTES_IN_EUR_PER_TON = (
        ("DE", (2018, 2019, 2020, 2021, 2022, 2023, 2024, 2050), "96 EUR/t", (96.0, 96.0, 96.0)),
        ("AT", (2025, 2040), "307.02 EUR/t", (307.02, 307.02, 307.02)),
    )

    @pytest.mark.parametrize(
        "country, years, quote_words, quote",
        WOOD_CHIP_QUOTES_IN_EUR_PER_TON,
        ids=[f"{country}-{years[0]}" for country, years, _words, _quote in WOOD_CHIP_QUOTES_IN_EUR_PER_TON],
    )
    def test_shipped_wood_chip_price_is_the_published_quote_over_the_heating_value(
        self, country, years, quote_words, quote
    ):
        """Every shipped wood-chip EUR/kWh value is its notes' EUR/t quote over the PhysicsConfig kWh per tonne.

        The pellet pin's analogue for the rows hisim-cost-data-l07.15 re-quoted (96 EUR/t is 0.02215 EUR/kWh at 4333.3
        kWh/t). The divisor is read from PhysicsConfig rather than written down, so a heating value that drifts
        from the one the rows were converted with fails here.
        """
        physics = PhysicsConfig.get_properties_for_energy_carrier(LoadTypes.WOOD_CHIPS)
        kwh_per_ton = physics.lower_heating_value_in_joule_per_kg * 1000.0 / 3.6e6
        rows = [
            entry for entry in CostDatabase().energy_prices[country] if entry.carrier == EnergyCarrier.WOOD_CHIPS
        ]
        assert sorted(entry.year for entry in rows if entry.year in years) == sorted(years)
        for entry in (entry for entry in rows if entry.year in years):
            assert entry.quantity_unit == "kWh"
            assert entry.notes is not None and f"as-published quote {quote_words}" in entry.notes, (country, entry.year)
            for slot, slot_quote in zip(("minimum", "best_estimate", "maximum"), quote, strict=True):
                stored = getattr(entry.working_price_in_euro_per_kwh, slot)
                assert stored == pytest.approx(slot_quote / kwh_per_ton, rel=1e-9), (country, entry.year, slot)

    def test_the_legacy_german_wood_chip_price_is_about_two_cents_per_kwh(self):
        """96 EUR/t over 15.6 GJ/t is 0.02215 EUR/kWh, not the 0.00554 the per-m3 reading gave (hisim-cost-data-l07.15)."""
        price = CostDatabase().get_energy_price(EnergyCarrier.WOOD_CHIPS, 2024, "DE")

        assert price.working_price_in_euro_per_kwh.best_estimate == pytest.approx(0.02215, abs=5e-6)

    def test_native_quote_conversion_reproduces_the_shipped_values(self):
        """A user-supplied per-ton row converts to exactly what the shipped file stores.

        Round trip of the D26 identity: kWh x converted EUR/kWh == tons x native EUR/t, checked
        by driving the kept conversion machinery with the reconstructed as-published row.
        """
        database, shipped = self._shipped_entry(EnergyCarrier.PELLETS)
        native = self._native_pellet_variant(shipped)
        content = database.energy_content_of(native)
        assert content is not None
        assert content.kwh_per_quantity_unit == pytest.approx(self.PELLET_KWH_PER_TON)

        converted = native.in_euro_per_kwh(content)
        energy_bought_in_kwh = 18_000.0
        for slot in ("minimum", "best_estimate", "maximum"):
            new_bill = energy_bought_in_kwh * getattr(converted.working_price_in_euro_per_kwh, slot)
            tons = energy_bought_in_kwh / content.kwh_per_quantity_unit
            old_bill = tons * getattr(native.working_price_in_euro_per_kwh, slot)
            assert new_bill == pytest.approx(old_bill, rel=1e-9)
            assert getattr(converted.working_price_in_euro_per_kwh, slot) == pytest.approx(
                getattr(shipped.working_price_in_euro_per_kwh, slot), abs=5e-5  # the shipped row holds four decimals
            )
        assert converted.emission_factor_in_kg_per_kwh == pytest.approx(
            shipped.emission_factor_in_kg_per_kwh, rel=1e-9
        )

    def test_kwh_quoted_carriers_are_handed_out_unchanged(self):
        """Electricity, gas, district heating and hydrogen have nothing to convert.

        Identity rather than equality: a kWh-quoted row must come back as the very object the
        loader built, so the conversion cannot quietly copy (and one day round) rows it has no
        business touching.
        """
        for carrier in (
            EnergyCarrier.ELECTRICITY,
            EnergyCarrier.NATURAL_GAS,
            EnergyCarrier.DISTRICT_HEATING,
            EnergyCarrier.HYDROGEN,
        ):
            database, shipped = self._shipped_entry(carrier)
            assert database.energy_content_of(shipped) is None
            resolved = database.get_energy_price(carrier, 2026, "DE")
            assert resolved.converted_from is None
            assert resolved is shipped

    def test_resolved_provenance_detail_shows_the_native_quote_and_the_heating_value(self):
        """The audit trail keeps the number a native-quoting source published, not only the derived one.

        The shipped files quote kWh (their as-published numbers live in the notes), but a
        user-supplied file may still quote per ton, and for such a row the ledger must not record
        a bare 0.0839 EUR/kWh — a figure that would appear in no data file and no citation. The
        detail sentence is the bridge back: quote, divisor, result and where the divisor came
        from. Exercised by swapping the as-published per-ton pellet row back into the loaded
        list before resolving.
        """
        from hisim.economics.provenance import ProvenanceLedger

        database, shipped = self._shipped_entry(EnergyCarrier.PELLETS)
        rows = database.energy_prices["DE"]
        rows[rows.index(shipped)] = self._native_pellet_variant(shipped)
        ledger = ProvenanceLedger()
        resolved = database.resolve_energy_price(
            EnergyCarrier.PELLETS, 2026, "DE", ledger, ("working_price_in_euro_per_kwh",)
        )
        record = ledger.get(resolved.provenance_id("working_price_in_euro_per_kwh"))
        assert record.value == resolved.entry.working_price_in_euro_per_kwh
        assert record.detail is not None
        assert "419.43 EUR/t" in record.detail  # the BEST_ESTIMATE slot of the as-published band
        assert "5000 kWh/t" in record.detail
        assert "PhysicsConfig PELLETS" in record.detail
        assert "0.083886 EUR/kWh" in record.detail

    def test_a_diesel_quote_per_litre_names_the_constant_it_is_divided_by(self):
        """Catches a provenance sentence that sends its reader to a heating value that is not where it says."""
        database, shipped = self._shipped_entry(EnergyCarrier.DIESEL)
        content = database.energy_content_of(dataclasses.replace(shipped, quantity_unit="liter"))
        assert (content.quantity_unit, content.unit_symbol) == ("liter", "l")
        owner, constant = content.source_label.split(".")
        assert owner == PhysicsConfig.__name__ and getattr(PhysicsConfig, constant) == content.kwh_per_quantity_unit
        detail = database.conversion_detail(
            dataclasses.replace(shipped, converted_from=content), "working_price_in_euro_per_kwh"
        )
        assert "9.8 kWh/l" in detail and content.source_label in detail

    def test_a_kwh_quoted_carrier_records_no_conversion_detail(self):
        """Nothing was divided, so there is nothing to explain (and no misleading sentence)."""
        from hisim.economics.provenance import ProvenanceLedger

        database = CostDatabase()
        ledger = ProvenanceLedger()
        resolved = database.resolve_energy_price(
            EnergyCarrier.ELECTRICITY, 2026, "DE", ledger, ("working_price_in_euro_per_kwh",)
        )
        assert ledger.get(resolved.provenance_id("working_price_in_euro_per_kwh")).detail is None

    def test_an_unconvertible_quote_fails_instead_of_being_billed_against_kwh(self):
        """A unit with no known heating value is a data error, not a silent pass-through (D7)."""

        from hisim.economics.database import CostDataError

        database, shipped = self._shipped_entry(EnergyCarrier.PELLETS)
        native = self._native_pellet_variant(shipped)
        with pytest.raises(CostDataError, match="cannot be converted to EUR/kWh"):
            database.energy_content_of(dataclasses.replace(native, quantity_unit="cord"))
        with pytest.raises(CostDataError, match="no heating value per ton is known"):
            database.energy_content_of(
                dataclasses.replace(native, carrier=EnergyCarrier.HYDROGEN)
            )

    def test_converted_plausibility_ranges_are_the_native_bands_divided_by_the_energy_content(self):
        """Every fuel band in `plausibility_checks.json` is its old EUR/t or EUR/l band, converted.

        The bands moved units in the same commit as the prices did, and a band that did not move
        with them would flag every run of that carrier. This re-derives each shipped bound from
        the band the file used to carry (quoted in the `comment_<CARRIER>` key next to it) and the
        very energy content the pricing path divides by, allowing only the three-to-four
        significant figures the file deliberately rounds each bound to.
        """

        from hisim.economics.plausibility import PlausibilityConfig

        database = CostDatabase()
        config = PlausibilityConfig.load()
        native_bands_before_d26 = {
            EnergyCarrier.HEATING_OIL: (0.40, 2.50, "liter"),
            EnergyCarrier.DIESEL: (0.80, 3.00, "liter"),
            EnergyCarrier.PELLETS: (150.0, 700.0, "ton"),
            EnergyCarrier.WOOD_CHIPS: (50.0, 400.0, "ton"),
        }
        for carrier, (native_low, native_high, native_unit) in native_bands_before_d26.items():
            _, shipped = self._shipped_entry(carrier)
            # The shipped row is kWh-quoted now; re-stamp its historical native unit only to
            # look up the same heating value the band conversion divided by.
            content = database.energy_content_of(
                dataclasses.replace(shipped, quantity_unit=native_unit)
            )
            assert content is not None
            low, high = config.effective_price_ranges[carrier.value]
            assert low == pytest.approx(native_low / content.kwh_per_quantity_unit, rel=5e-3)
            assert high == pytest.approx(native_high / content.kwh_per_quantity_unit, rel=5e-3)

    def test_the_effective_price_check_judges_a_pellet_bill_in_euro_per_kwh(self):
        """The panel passes a realistic pellet bill and warns on one a thousand times too big.

        The half of finding 11 a reader sees: with the band still in EUR/t, an honest 0.06 EUR/kWh
        pellet price sat three orders of magnitude below `150 - 700` and the check screamed on
        every correct run. Both directions are asserted, because a band widened until nothing
        fails is not a check.
        """

        from hisim.economics.plausibility import (
            # pylint: disable=protected-access
            PlausibilityConfig,
            _effective_price_findings,
        )
        from hisim.economics.result_records import AnnualEnergyQuantities
        from hisim.economics.timeline import CashFlowEntry, CashFlowTimeline, CostCategory, SubjectKind

        database = CostDatabase()
        resolved = database.get_energy_price(EnergyCarrier.PELLETS, 2026, "DE")
        energy_bought_in_kwh = 18_000.0
        bill = energy_bought_in_kwh * resolved.working_price_in_euro_per_kwh.best_estimate

        def _reference(year_one_cost: float):
            """A stand-in result carrying only what the effective-price check reads."""
            timeline = CashFlowTimeline(
                entries=[
                    CashFlowEntry(
                        year=1,
                        amount_in_euro=UncertainValue.exact(year_one_cost),
                        category=CostCategory.ENERGY_WORKING,
                        subject=EnergyCarrier.PELLETS.value,
                        subject_kind=SubjectKind.CARRIER,
                    )
                ]
            )
            return types.SimpleNamespace(
                annual_energy_quantities_by_carrier={
                    EnergyCarrier.PELLETS.value: AnnualEnergyQuantities(
                        bought_in_kwh=energy_bought_in_kwh
                    )
                },
                scoped_timeline=lambda: timeline,
            )

        config = PlausibilityConfig.load()
        passing = _effective_price_findings(_reference(bill), config)
        assert [finding.status for finding in passing] == ["PASS"]
        assert passing[0].unit == "EUR/kWh"
        assert passing[0].value == pytest.approx(
            resolved.working_price_in_euro_per_kwh.best_estimate, rel=1e-12
        )
        warning = _effective_price_findings(_reference(bill * 1000.0), config)
        assert [finding.status for finding in warning] == ["WARN"]


class TestLoaderErrorsAreLocated:
    """Issue #24: a malformed data row names its file and its entry, whatever the field."""

    @staticmethod
    def _price_file(tmp_path, carrier: str) -> str:
        """Writes a minimal `energy_prices_XX.json` (plus the mandatory registry) in `tmp_path`.

        A whole database directory is the smallest thing `CostDatabase` will load, so the fixture
        ships a one-entry source registry next to a one-entry price file. Everything except the
        carrier name is valid, which is what isolates the failure under test.
        """
        import json
        import shutil

        shutil.copy(
            os.path.join(CostDatabase.DEFAULT_PATH, "sources.json"), os.path.join(tmp_path, "sources.json")
        )
        path = os.path.join(tmp_path, "energy_prices_XX.json")
        with open(path, "w", encoding="utf-8") as file:
            json.dump(
                {
                    "entries": [
                        {
                            "carrier": carrier,
                            "year": 2024,
                            "working_price_in_euro_per_kwh": 0.3,
                            "provenance": human_judgement_provenance(
                                {}, EnergyPriceEntry.provenance_keys_for(EnergyCarrier.ELECTRICITY), "src_expert_migration"
                            ),
                        }
                    ]
                },
                file,
            )
        return path

    def test_an_unknown_carrier_is_a_located_cost_data_error(self, tmp_path):
        """It used to be a bare ValueError with neither the file nor the row in it."""
        from hisim.economics.database import CostDataError

        self._price_file(tmp_path, "elektrizitaet")
        with pytest.raises(CostDataError) as raised:
            CostDatabase(str(tmp_path))
        message = str(raised.value)
        assert "energy_prices_XX.json" in message  # the file ...
        assert "elektrizitaet" in message  # ... and the offending value
        assert "2024" in message  # ... and the entry it belongs to

    def test_a_valid_carrier_still_loads(self, tmp_path):
        """The counterpart: the located parse accepts exactly what the enum accepts."""
        self._price_file(tmp_path, EnergyCarrier.ELECTRICITY.value)
        database = CostDatabase(str(tmp_path))
        assert database.energy_prices["XX"][0].carrier is EnergyCarrier.ELECTRICITY


#: Asset class -> `(specific investment, maintenance rate, service life, embodied CO2)` as
#: `configuration.py`'s row states them, one figure per column the migration copied. Written out
#: here rather than read from `capex_techno_economic_parameters`, so that a value edited on one
#: side of the migration shows up as a failure instead of agreeing with itself. At module level
#: because the parametrizations below sort it: a class-body comprehension cannot see the class's
#: own annotations, so the key type would be lost.
LEGACY_INDUSTRIAL_ROWS: Dict[ComponentType, Tuple[float, float, float, float]] = {
    ComponentType.ELECTROLYZER: (1500.0, 0.03, 15.0, 190.5),
    ComponentType.TRANSFORMER_AND_RECTIFIER: (150.0, 0.015, 27.0, 60.0),
}

#: The same asset classes in a stable order, so the parametrized ids do not depend on dict order.
MIGRATED_ASSET_CLASSES = sorted(LEGACY_INDUSTRIAL_ROWS, key=lambda item: item.value)


class TestTheMigratedIndustrialEntries:
    """The two rows migrated from the *proposed*, unreviewed legacy table (issue #34)."""

    @pytest.mark.parametrize("asset_class", MIGRATED_ASSET_CLASSES)
    def test_the_entry_is_a_one_to_one_copy_of_the_legacy_row(self, asset_class):
        """Catches the migration quietly re-pricing a device it was only supposed to move.

        These two rows exist so that `electrolyzer_with_renewables` can be priced at all; their
        figures are midpoints of published ranges for megawatt-scale industrial equipment and have
        not been reviewed by the cost owner, so a change of one of them has to be deliberate.
        """
        investment, maintenance, lifetime, embodied_co2 = LEGACY_INDUSTRIAL_ROWS[asset_class]
        entry = CostDatabase().get_device_entry(asset_class, 2024, "DE")

        assert entry.specific_investment.best_estimate == pytest.approx(investment)
        assert entry.specific_investment.is_exact()  # a migrated legacy value carries no band
        assert entry.maintenance_rate_per_year.best_estimate == pytest.approx(maintenance)
        assert entry.service_life_in_years == pytest.approx(lifetime)
        assert entry.embodied_co2_value == pytest.approx(embodied_co2)

    @pytest.mark.parametrize("asset_class", MIGRATED_ASSET_CLASSES)
    def test_the_entry_says_in_its_notes_that_the_values_are_unreviewed(self, asset_class):
        """Catches a proposed figure losing the warning that it is one.

        The legacy table marks both rows "PROPOSED VALUES, NOT YET REVIEWED BY THE COST OWNER".
        That caveat is the most important thing about them, and a migration that dropped it would
        turn an explicitly provisional number into an ordinary database entry.
        """
        entry = CostDatabase().get_device_entry(asset_class, 2024, "DE")

        assert entry.notes is not None
        assert "PROPOSED" in entry.notes
        assert "Review before" in entry.notes

    @pytest.mark.parametrize("asset_class", MIGRATED_ASSET_CLASSES)
    def test_the_entry_cites_resolvable_sources(self, asset_class):
        """§3.10 forbids an unsourced datapoint, so the migration had to bring its citations."""
        database = CostDatabase()
        entry = database.get_device_entry(asset_class, 2024, "DE")

        assert entry.cited_source_ids()
        for source_id in entry.cited_source_ids():
            assert database.sources.entries[source_id].citation


class TestTheAdapterEntriesAddedWithThoseRows:
    """§9.1: a device type in the database is only half of what makes a component priceable."""

    def test_the_electrolyzer_is_sized_by_its_nominal_load(self):
        """Its config states `nom_load` in kW, which is what the ELECTROLYZER row prices per."""
        from hisim.components.generic_electrolyzer_h2 import ElectrolyzerConfig

        config = ElectrolyzerConfig.preset_alkaline("Alkaline_electrolyzer")
        facts = FactsExtractors.BY_CLASS_NAME["Electrolyzer"](config)

        assert facts is not None
        assert facts.asset_class == ComponentType.ELECTROLYZER
        assert facts.size == pytest.approx(config.nom_load)
        assert facts.size_unit == Units.KILOWATT

    def test_the_transformer_is_sized_by_its_rated_power(self):
        """The one figure its own capex model scales by, so the two agree on what "size" means."""
        from hisim.components.transformer_rectifier import TransformerConfig

        config = TransformerConfig.preset_standard("GenericTransformerAndRectifier")
        facts = FactsExtractors.BY_CLASS_NAME["Transformer"](config)

        assert facts is not None
        assert facts.asset_class == ComponentType.TRANSFORMER_AND_RECTIFIER
        assert facts.size == pytest.approx(config.rated_power_in_kilowatt)
        assert facts.size_unit == Units.KILOWATT

    def test_the_generic_heat_pump_answers_through_the_hook_not_the_table(self):
        """Its config carries no size at all, so only the component can say how big it is.

        `GenericHeatPumpConfig` names a manufacturer and a model; the rating is looked up out of
        the heat-pump database into `max_heating_power_in_watt` while the component is built. An
        adapter extractor is handed the config alone and could therefore never size it, which is
        why this one component uses the §9.1 hook instead of a table entry.
        """
        from hisim.component import Component
        from hisim.components.generic_heat_pump import GenericHeatPump

        assert "GenericHeatPump" not in FactsExtractors.BY_CLASS_NAME
        assert GenericHeatPump.get_cost_facts is not Component.get_cost_facts

        heat_pump = GenericHeatPump.__new__(GenericHeatPump)
        heat_pump.max_heating_power_in_watt = 9000.0
        facts = heat_pump.get_cost_facts()

        assert facts.asset_class == ComponentType.HEAT_PUMP
        assert facts.size == pytest.approx(9.0)
        assert facts.size_unit == Units.KILOWATT
