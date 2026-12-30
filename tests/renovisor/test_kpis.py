"""The KPI block: which HiSim figures it reads, how it scales them, and what it mocks.

The test that matters most here is the drift check. The names :class:`KpiSources` reads are
HiSim internals, not contract fields, and a rename in ``kpi_preparation.py`` would otherwise turn
into a result payload that quietly lost its energy demand. So the names, or the shared constant that
holds one, are looked for in the source file itself, exactly as the bindings table's resolution check
does for component fields (challenge C22).

The rest is the behaviour a reader of ``result.json`` depends on: an annual figure from a
part-year run is scaled and labelled ``PARTIAL``, a rate is not scaled at all, the mocked
constants are the contract's own examples rather than numbers typed into HiSim, and a field with
no source is absent with its reason rather than present with a zero.
"""

import datetime
import json
import math
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

import pytest

from hisim.components.building.building import Building
from hisim.config import ComponentID, DisplayConfig
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.evidence_vocabulary import EvidenceAuthor, EvidenceClass, HumanCheck
from hisim.contracts.kpi_address import KpiAddress
from hisim.contracts.kpi_names import ElectricityRateKpiNames
from hisim.contracts.kpi_structure import KpiEntry, KpiSource, KpiTagEnumClass
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance, StatedProvenance
from hisim.economics.provenance import ProvenanceLedger
from hisim.renovisor.apply import AddedLayer
from hisim.renovisor.capabilities import ProbeSet
from hisim.renovisor.constants import ComfortGrades, GradeScale
from hisim.renovisor.emitters import DesignDaySupply
from hisim.renovisor.kpis import ComfortSources, HeatingAdequacySources, KpiBuilder, KpiDocument, KpiField, KpiSchema, KpiSources, LifecycleCo2, MockedKpis
from hisim.renovisor.layers import ElementAreas, EnvelopeLayers
from hisim.renovisor.provenance import Period
from hisim.renovisor.request import Material
from hisim.renovisor.result import RealizedRecord
from hisim.renovisor.vocabulary import Provenance, ThermalElement

pytestmark = pytest.mark.base

KPI_PREPARATION = (
    Path(__file__).resolve().parent.parent.parent
    / "hisim"
    / "postprocessing"
    / "kpi_computation"
    / "kpi_preparation.py"
)


def document_of(values: Mapping[str, Optional[float]]) -> KpiDocument:
    """Return a KPI document carrying *values*, in the three-level shape HiSim writes.

    Args:
        values: KPI name -> value.

    Returns:
        The document, with every entry under one building object and one group.
    """
    return KpiDocument(
        {
            "BUI1": {
                "General": {
                    name: {"name": name, "unit": "kWh", "value": value, "tag": "General"}
                    for name, value in values.items()
                }
            }
        }
    )


def component_entries(component: str, tag: KpiTagEnumClass, units_and_values: Dict[str, Any]) -> Dict[str, Any]:
    """Return the entries one component reports, keyed and shaped as ``WRITE_KPIS_TO_JSON`` writes them.

    Args:
        component: The runtime name of the reporting component.
        tag: The tag the component files its KPIs under.
        units_and_values: KPI name -> ``(unit, value)``.

    Returns:
        KPI key -> entry dict, every key qualified with the component's name.
    """
    source = KpiSource.for_component(ComponentID(component), DisplayConfig())
    return {
        KpiAddress.key_for(name, source): KpiEntry(
            name=name, unit=unit, value=value, tag=tag, source=source, name_of_source_component=source.name
        ).to_dict()
        for name, (unit, value) in units_and_values.items()
    }


def one_day() -> Period:
    """Return the period of the committed one-day example."""
    return Period.from_dates(datetime.datetime(2021, 1, 1), datetime.datetime(2021, 1, 2))


def a_full_year() -> Period:
    """Return a full calendar year."""
    return Period.from_dates(datetime.datetime(2021, 1, 1), datetime.datetime(2022, 1, 1))


def layers_of(*additions: AddedLayer) -> EnvelopeLayers:
    """Return the layers of a package, with one fixed area per element.

    Args:
        *additions: The insulation effects.

    Returns:
        The resolved layers; every element is 100 m2, which keeps the arithmetic checkable by eye.
    """
    areas = ElementAreas(
        areas=dict.fromkeys(ThermalElement, 100.0),
        statements={element: StatedProvenance(ParameterOrigin.REQUEST, source_text="a test", detail="a test") for element in ThermalElement},
    )
    return EnvelopeLayers.of(additions, areas, measure_paths_of(*additions))


def measure_paths_of(*additions: AddedLayer) -> Dict[str, str]:
    """Return a request path per measure of the additions, as if the package listed them in this order."""
    return {addition.measure_id: f"package.measures[{index}]" for index, addition in enumerate(additions)}


def a_material() -> Material:
    """Return the mockup's own material, built from its materials.yaml row as the request validation builds it."""
    return Material.of(ProbeSet.material())


def build(document: Any, period: Period, layers: EnvelopeLayers, co2: Any = None) -> Any:
    """Return the KPI block for one set of inputs."""
    return KpiBuilder(
        document=document,
        period=period,
        layers=layers,
        lifecycle_co2=co2,
        country="IE",
    ).build()


def test_every_kpi_name_the_table_reads_exists_in_kpi_preparation() -> None:
    """Challenge C22: a renamed HiSim KPI is a failing build, not a silently absent field."""
    source = KPI_PREPARATION.read_text(encoding="utf-8")
    constants = {ElectricityRateKpiNames.SELF_SUFFICIENCY_RATE: "ElectricityRateKpiNames.SELF_SUFFICIENCY_RATE"}
    assert set(constants) <= set(KpiSources.all_names())
    for name in KpiSources.all_names():
        assert constants.get(name, f'"{name}"') in source, f"{name} is no longer a KPI name in kpi_preparation.py"


def test_an_annual_figure_from_a_short_run_is_scaled_and_partial() -> None:
    """A day's purchased energy times 365-ish is an extrapolation and says so (requirement A14)."""
    document = document_of({KpiSources.ENERGY_DEMAND_NAME: 10.0})

    block = build(document, one_day(), layers_of())

    value = block.values[KpiField.ENERGY_DEMAND.value]
    assert value["provenance"] == Provenance.PARTIAL.value
    assert value["value"] == pytest.approx(10.0 * 365.25)
    assert value["period"]["fraction_of_year"] == pytest.approx(1 / 365, rel=1e-2)


def test_an_annual_figure_from_a_full_year_is_simulated_and_unscaled() -> None:
    """Nothing is extrapolated when a whole year was simulated, so nothing is labelled PARTIAL."""
    document = document_of({KpiSources.ENERGY_DEMAND_NAME: 3000.0})

    block = build(document, a_full_year(), layers_of())

    value = block.values[KpiField.ENERGY_DEMAND.value]
    assert value["provenance"] == Provenance.SIMULATED.value
    assert value["value"] == pytest.approx(3000.0, rel=1e-2)


def test_a_rate_is_never_scaled_to_a_year() -> None:
    """Forty per cent over a day is forty per cent; dividing it would produce a nonsense."""
    document = document_of({KpiSources.SELF_SUFFICIENCY_NAME: 40.0})

    block = build(document, one_day(), layers_of())

    value = block.values[KpiField.SELF_SUFFICIENCY.value]
    assert value["value"] == 40.0
    assert value["provenance"] == Provenance.SIMULATED.value


def test_an_absent_single_source_kpi_makes_the_field_missing() -> None:
    """Decision R8: no source, no field -- and a reason naming the KPI that was not there."""
    block = build(document_of({}), one_day(), layers_of())

    assert KpiField.ENERGY_DEMAND.value not in block.values
    reasons = {entry.field: entry.reason for entry in block.missing}
    assert KpiSources.ENERGY_DEMAND_NAME in reasons[f"kpis.{KpiField.ENERGY_DEMAND.value}"]


@pytest.mark.parametrize(
    ("kpis", "reason"),
    [
        (
            {KpiSources.SELF_SUFFICIENCY_NAME: None},
            "the self-sufficiency is undefined: the run consumed no electricity or has no electricity meter",
        ),
        ({}, "the run's all_kpis.json has no KPI 'Self-sufficiency rate according to solar htw berlin'"),
    ],
)
def test_a_missing_self_sufficiency_says_whether_it_is_undefined_or_not_in_the_file(kpis: Dict[str, Any], reason: str) -> None:
    """Catches a run that consumed no electricity being told that the KPI is not in its file, and the other way round."""
    block = build(document_of(kpis), one_day(), layers_of())

    assert KpiField.SELF_SUFFICIENCY.value not in block.values
    reasons = {entry.field: entry.reason for entry in block.missing}
    assert reasons[f"kpis.{KpiField.SELF_SUFFICIENCY.value}"] == reason


@pytest.mark.parametrize("value", ["n/a", True])
def test_a_kpi_that_is_not_a_number_is_refused(value: Any) -> None:
    """Catches a damaged KPI file passing for a run without electricity consumption."""
    with pytest.raises(ValueError, match=f"has the value {value!r}, which is not a number"):
        document_of({KpiSources.SELF_SUFFICIENCY_NAME: value}).number(KpiSources.SELF_SUFFICIENCY_NAME)


def test_a_run_without_a_kpi_file_leaves_every_computed_field_missing() -> None:
    """A run whose options produced no ``all_kpis.json`` publishes no KPI, not a set of zeros."""
    block = build(None, one_day(), layers_of())

    missing = {entry.field for entry in block.missing}
    assert f"kpis.{KpiField.ENERGY_DEMAND.value}" in missing
    assert f"kpis.{KpiField.SELF_SUFFICIENCY.value}" in missing


def test_the_mocked_values_are_hisims_placeholders_on_the_contracts_scales() -> None:
    """Decision A12 allows a mocked value; the three are the contract's examples, held by HiSim.

    The disruption days are the contract's example of the field; the two qualitative ones are the
    middle of its shared Rating 1..5, an integer, like every other grade of the block.
    """
    block = build(document_of({}), one_day(), layers_of())

    assert block.values[KpiField.DISRUPTION_DAYS.value]["value"] == {"none": 6, "minor": 12, "moderate": 5, "major": 0}
    for field in (KpiField.INDOOR_AIR_QUALITY, KpiField.THERMAL_INSULATION_EFFECT):
        value = block.values[field.value]["value"]
        assert isinstance(value, int) and not isinstance(value, bool)
        assert value == 3
    for field in (KpiField.DISRUPTION_DAYS, KpiField.INDOOR_AIR_QUALITY, KpiField.THERMAL_INSULATION_EFFECT):
        assert block.values[field.value]["provenance"] == Provenance.MOCKED.value


def test_the_mocked_source_says_it_is_hisims_placeholder_and_names_the_bead() -> None:
    """A reader learns from the source alone that the value is not computed and what replaces it."""
    block = build(document_of({}), one_day(), layers_of())

    for field in (KpiField.DISRUPTION_DAYS, KpiField.INDOOR_AIR_QUALITY, KpiField.THERMAL_INSULATION_EFFECT):
        source = block.values[field.value]["source"]
        assert source == MockedKpis.source(field.value)
        assert "HiSim's placeholder" in source
        assert MockedKpis.TRACKED in source and MockedKpis.DECISION in source


def test_a_mocked_value_is_a_fresh_copy_every_time() -> None:
    """Two payloads never share the disruption dictionary, so editing one cannot change the other."""
    first, _ = MockedKpis.of(KpiField.DISRUPTION_DAYS.value)
    first["none"] = 99
    second, _ = MockedKpis.of(KpiField.DISRUPTION_DAYS.value)
    assert second["none"] == 6


def test_the_energy_label_is_a_labelled_null() -> None:
    """No BER or DEAP procedure exists in HiSim, so no letter is invented (A12)."""
    block = build(document_of({}), one_day(), layers_of())

    value = block.values[KpiField.ENERGY_LABEL.value]
    assert value["value"] is None
    assert value["provenance"] == Provenance.MOCKED.value


def test_embodied_carbon_is_the_request_materials_footprint_times_the_element_area() -> None:
    """The material's kg CO2 per m2, scaled from the thickness it holds for to the installed 100 mm, times the element's area."""
    material = a_material()
    layers = layers_of(
        AddedLayer(
            element=ThermalElement.FACADE,
            placement="external_wall_external",
            thickness_in_mm=100,
            material=material,
            measure_id="external_insulation",
        )
    )

    block = build(document_of({}), one_day(), layers)

    value = block.values[KpiField.EMBODIED_CO2.value]
    assert material.co2_footprint_a1_a3_c3_c4_kg_m2 is not None and material.thickness_for_u_0_3_cm is not None
    assert value["value"] == pytest.approx(material.co2_footprint_a1_a3_c3_c4_kg_m2 * 10.0 / material.thickness_for_u_0_3_cm * 100.0)
    assert value["provenance"] == Provenance.SIMULATED.value


@pytest.mark.parametrize("footprint_in_kg_per_m2, thickness_in_cm", [(None, None), (None, 11.8), (21.2, None)])
def test_embodied_carbon_is_absent_without_a_footprint_or_its_thickness(footprint_in_kg_per_m2: Optional[float], thickness_in_cm: Optional[float]) -> None:
    """A row without a CO2 footprint, or without the thickness it holds for, makes the figure absent, not zero; the reason names both fields."""
    layers = layers_of(
        AddedLayer(
            element=ThermalElement.FACADE,
            placement="external_wall_external",
            thickness_in_mm=100,
            material=Material(
                asp_id="pir", thermal_conductivity_w_mk=0.022, co2_footprint_a1_a3_c3_c4_kg_m2=footprint_in_kg_per_m2, thickness_for_u_0_3_cm=thickness_in_cm
            ),
            measure_id="external_insulation",
        )
    )

    block = build(document_of({}), one_day(), layers)

    assert KpiField.EMBODIED_CO2.value not in block.values
    reason = next(entry.reason for entry in block.missing if entry.field == f"kpis.{KpiField.EMBODIED_CO2.value}")
    assert "states no co2_footprint_a1_a3_c3_c4_kg_m2, or not the thickness_for_u_0_3_cm it holds for" in reason


def test_a_package_without_an_envelope_measure_has_no_embodied_carbon_field() -> None:
    """Decision R8 again: a heating-only package has no insulation, not zero insulation."""
    block = build(document_of({}), one_day(), layers_of())

    assert KpiField.EMBODIED_CO2.value not in block.values
    assert f"kpis.{KpiField.EMBODIED_CO2.value}" in {entry.field for entry in block.missing}


def test_a_layer_with_no_element_area_makes_the_whole_figure_missing() -> None:
    """A partial sum over some of a building's insulation would read as the whole building's."""
    areas = ElementAreas(areas={}, statements={})
    layers = EnvelopeLayers.of(
        (
            AddedLayer(
                element=ThermalElement.ROOF,
                placement="top_floor_ceiling",
                thickness_in_mm=160,
                material=a_material(),
                measure_id="rolled_out_attic_insulation",
            ),
        ),
        areas,
        {"rolled_out_attic_insulation": "package.measures[0]"},
    )

    block = build(document_of({}), one_day(), layers)

    assert KpiField.EMBODIED_CO2.value not in block.values
    reasons = {entry.field: entry.reason for entry in block.missing}
    assert "no element area" in reasons[f"kpis.{KpiField.EMBODIED_CO2.value}"]


def test_the_kpi_document_finds_an_entry_by_its_plain_name() -> None:
    """The innermost key of a component KPI is qualified with its source; the entry's ``name`` is not."""
    document = KpiDocument(
        {
            "BUI1": {
                "Electricity Meter": component_entries(
                    "ElectricityMeter", KpiTagEnumClass.ELECTRICITY_METER, {"Total energy from grid": ("kWh", 18.0)}
                )
            }
        }
    )

    assert document.number("Total energy from grid") == 18.0
    assert document.number("something else") is None


def test_the_kpi_document_refuses_a_name_two_components_report() -> None:
    """Catches the first of two same-named entries being published as the dwelling's figure."""
    document = KpiDocument(
        {
            "BUI1": {
                "Electricity Meter": {
                    **component_entries(
                        "MeterA", KpiTagEnumClass.ELECTRICITY_METER, {"Total energy from grid": ("kWh", 18.0)}
                    ),
                    **component_entries(
                        "MeterB", KpiTagEnumClass.ELECTRICITY_METER, {"Total energy from grid": ("kWh", 2.0)}
                    ),
                }
            }
        }
    )

    with pytest.raises(ValueError, match=r"2 KPIs named 'Total energy from grid'.*\(MeterA\).*\(MeterB\)"):
        document.number("Total energy from grid")
    with pytest.raises(ValueError, match="2 KPIs named"):
        document.unit("Total energy from grid")
    with pytest.raises(ValueError, match="2 KPIs named"):
        document.has("Total energy from grid")


def test_the_kpi_document_reads_the_dwellings_own_figure_beside_those_of_its_components() -> None:
    """Catches the figure of one array or battery published as the dwelling's, whatever the order of the entries.

    A run writes the entries of the components before the totals; the arrays stand in another group than their total.
    """
    def total(name: str, value: float, tag: KpiTagEnumClass) -> Dict[str, Any]:
        return {name: {"name": name, "unit": "kWh", "value": value, "tag": tag.value, "source": None}}

    batteries = {
        **component_entries("BatteryA", KpiTagEnumClass.BATTERY, {"Battery losses": ("kWh", 0.4)}),
        **component_entries("BatteryB", KpiTagEnumClass.BATTERY, {"Battery losses": ("kWh", 0.3)}),
    }
    one_array = {"Rooftop PV": component_entries("PVSouth", KpiTagEnumClass.ROOFTOP_PV, {"PV production": ("kWh", 6.0)})}
    general = {"General": total("PV production", 10.0, KpiTagEnumClass.GENERAL)}
    all_losses = total("Battery losses", 0.7, KpiTagEnumClass.BATTERY)

    for battery_group in ({**batteries, **all_losses}, {**all_losses, **batteries}):
        document = KpiDocument({"BUI1": {**one_array, "Battery": battery_group, **general}})
        assert document.number("PV production", derived=True) == 10.0
        assert document.unit("PV production", derived=True) == "kWh"
        assert document.has("PV production", derived=True)
        assert document.number("Battery losses", derived=True) == 0.7
        assert document.number("something else", derived=True) is None
        with pytest.raises(ValueError, match=r"3 KPIs named 'Battery losses'"):
            document.number("Battery losses")

    for refused in ({"BUI1": one_array}, {"BUI1": general, "BUI2": one_array}, {"BUI1": general, "BUI2": general}):
        with pytest.raises(ValueError, match="KPIs named 'PV production'"):
            KpiDocument(refused).number("PV production", derived=True)


def test_the_kpi_document_reads_a_file_written_by_the_run(tmp_path: Path) -> None:
    """The loader takes a result directory, and an absent file is an absent document."""
    assert KpiDocument.load(tmp_path) is None
    (tmp_path / KpiDocument.FILE_NAME).write_text(
        json.dumps({"BUI1": {"General": {"x": {"name": "x", "unit": "-", "value": 1.0, "tag": "General"}}}}),
        encoding="utf-8",
    )

    document = KpiDocument.load(tmp_path)

    assert document is not None
    assert document.number("x") == 1.0


def test_the_map_pane_describes_every_kpi_field() -> None:
    """A field added to the payload without a row on the translation map is a failing build."""
    described = {row.field for row in KpiSchema.rows()}
    assert described == {field.value for field in KpiField}


class Checks:
    """The check an emission factor an AI set carries once a person checked it."""

    CHECK = HumanCheck(checked_by="A. Person", checked_on=datetime.date(2027, 1, 15), what_was_checked="the factor against its source")


def emission_inputs(author: EvidenceAuthor) -> LifecycleCo2:
    """Return the engine's CO2 accounting of one electricity bill, its emission factor set by `author`."""
    ledger = ProvenanceLedger()
    factor = ledger.record(
        ParameterProvenance(
            parameter="energy_prices_IE.ELECTRICITY@2026.emission_factor_in_kg_per_kwh", value=0.28, origin=ParameterOrigin.DATABASE_ENTRY,
            unit="kg/kWh", source_ids=("src_ai_estimates",), evidence_class=EvidenceClass.JUDGEMENT, author=author,
            checked=Checks.CHECK if author is EvidenceAuthor.AI_CHECKED_BY_HUMAN else None,
        )
    )
    bought = ledger.record(
        ParameterProvenance(parameter="simulation.ELECTRICITY.energy_bought", value=8928.6, origin=ParameterOrigin.SIMULATION_OUTPUT, unit="kWh/a", detail="a test")
    )
    return LifecycleCo2(
        {
            "operational_co2_by_year_in_kg": [0.0, 2500.0, 2500.0],
            "operational_co2_by_carrier_in_kg": {"ELECTRICITY": 50000.0},
            "emission_factor_by_carrier_in_kg_per_kwh": {"ELECTRICITY": 0.28},
            "operational_provenance_ids_by_carrier": {"ELECTRICITY": [bought, factor]},
        },
        ledger,
    )


def test_emissions_come_from_the_cost_engine_with_the_dwellings_own_factors() -> None:
    """The legacy CO2 KPI is not read: its factor table has rows for DE and AT only.

    The cost engine prices and weighs the run against ``energy_prices_<country>.json`` for the
    country the economic parameters name, so an Irish dwelling's operational carbon is Ireland's
    grid. Over a whole year, with a reviewed emission factor, the figure is a measurement of the run and
    therefore ``SIMULATED``; its inputs are the factor and the energy bought.
    """
    block = build(document_of({}), a_full_year(), layers_of(), emission_inputs(EvidenceAuthor.HUMAN))

    value = block.values[KpiField.EMISSIONS.value]
    assert value["value"] == pytest.approx(2500.0)
    assert (value["provenance"], value["partial_reasons"]) == (Provenance.SIMULATED.value, [])
    assert "IE" in value["source"]
    assert "ELECTRICITY at 0.28 kg/kWh" in value["source"]
    assert [record.parameter for record in block.inputs[KpiField.EMISSIONS.value]] == [
        "energy_prices_IE.ELECTRICITY@2026.emission_factor_in_kg_per_kwh", "simulation.ELECTRICITY.energy_bought"
    ]


@pytest.mark.parametrize(
    "author, full_year, reasons",
    [
        (EvidenceAuthor.AI, True, ["unreviewed_input"]),
        (EvidenceAuthor.AI_CHECKED_BY_HUMAN, True, []),
        (EvidenceAuthor.HUMAN, False, ["short_run"]),
        (EvidenceAuthor.AI, False, ["short_run", "unreviewed_input"]),
    ],
)
def test_emissions_are_partial_over_a_part_year_or_on_an_unreviewed_factor(author, full_year, reasons) -> None:
    """A part-year figure is the engine's extrapolation; an emission factor an AI set and nobody checked is unreviewed."""
    block = build(document_of({}), a_full_year() if full_year else one_day(), layers_of(), emission_inputs(author))
    value = block.values[KpiField.EMISSIONS.value]
    assert value["partial_reasons"] == reasons
    assert value["provenance"] == (Provenance.PARTIAL.value if reasons else Provenance.SIMULATED.value)


class NotSimulated:
    """The figures a measure HiSim does not simulate could change, and a full-year run that states them all."""

    ENERGY = ("energy_demand_in_kilowatt_hour_per_year", "emissions_in_kg_co2_per_year", "self_sufficiency_in_percent")
    ROOMS = (
        "summer_heat_protection", "comfort/heating", "comfort/cooling", "underheating/degree_hours_below_threshold_in_kelvin_hours",
        "generator_reach/design_day_supply_temperature_in_celsius", "generator_reach/cannot_reach_design_day_supply",
        "generator_reach/emitter_shortfall_in_hours",
    )
    COMPLETE = ("generator_reach/maximal_supply_temperature_in_celsius", "indoor_air_quality", "disruption_days_by_level")

    @staticmethod
    def leaves(measures) -> dict:
        """The KPI leaves of a run of a package with the given measures, nested ones as ``field/leaf``."""
        names = [KpiSources.ENERGY_DEMAND_NAME, KpiSources.SELF_SUFFICIENCY_NAME, ComfortSources.UNDERHEATING_NAME, ComfortSources.OVERHEATING_NAME]
        names += [*HeatingAdequacySources.UNDERHEATING.values(), *HeatingAdequacySources.GENERATOR_REACH_KPIS.values()]
        values = KpiBuilder(
            document=document_of(dict.fromkeys(names, 40.0)),
            period=a_full_year(),
            layers=layers_of(),
            lifecycle_co2=emission_inputs(EvidenceAuthor.HUMAN),
            country="IE",
            design_day_supply=DesignDaySupply(
                required_supply_temperature_in_celsius=55.0, maximal_supply_temperature_in_celsius=60.0, generator="heat pump", source="the record"
            ),
            energy_effect_not_simulated=measures,
        ).build().values
        return {
            f"{field}/{leaf}" if "provenance" not in block else field: entry
            for field, block in values.items()
            for leaf, entry in (block.items() if "provenance" not in block else [("", block)])
        }


def test_an_unsimulated_measure_makes_every_figure_it_could_change_partial() -> None:
    """Hydraulic balancing acts on the energy use and on the heating: every simulated figure names it, a constant does not."""
    leaves = NotSimulated.leaves(("hydraulic_balancing",))

    for name in NotSimulated.ENERGY + NotSimulated.ROOMS:
        assert (leaves[name]["provenance"], leaves[name]["partial_reasons"]) == (Provenance.PARTIAL.value, ["energy_effect_not_simulated"]), name
        what = "energy use" if name in NotSimulated.ENERGY else "the rooms and their heating"
        assert leaves[name]["source"].endswith(f"; leaves out the effect on {what} of hydraulic_balancing, which HiSim does not simulate"), name
    for name in NotSimulated.COMPLETE:
        assert leaves[name]["partial_reasons"] == [], name


def test_a_measure_that_changes_only_electricity_leaves_the_room_figures_complete() -> None:
    """A car charged at home changes the electricity bought, not the temperature of the rooms; beside it only the other measure is named."""
    leaves = NotSimulated.leaves(("vehicles",))
    assert all(leaves[name]["provenance"] == Provenance.PARTIAL.value for name in NotSimulated.ENERGY)
    assert all(leaves[name]["provenance"] == Provenance.SIMULATED.value for name in NotSimulated.ROOMS)

    both = NotSimulated.leaves(("vehicles", "window_shading"))
    assert "of vehicles, window_shading," in both["self_sufficiency_in_percent"]["source"]
    assert "of window_shading," in both["comfort/cooling"]["source"]


def test_the_missing_energy_effect_comes_after_the_other_reasons() -> None:
    """A one-day run with an unreviewed factor and a measure HiSim does not simulate states all three, in order."""
    block = KpiBuilder(
        document=document_of({}),
        period=one_day(),
        layers=layers_of(),
        lifecycle_co2=emission_inputs(EvidenceAuthor.AI),
        country="IE",
        energy_effect_not_simulated=("hydraulic_balancing",),
    ).build()

    assert block.values[KpiField.EMISSIONS.value]["partial_reasons"] == ["short_run", "unreviewed_input", "energy_effect_not_simulated"]


def test_without_such_a_measure_every_figure_stays_simulated() -> None:
    """The default package: every figure of a full year stays SIMULATED, its source unchanged."""
    leaves = NotSimulated.leaves(())
    assert all(leaves[name]["provenance"] == Provenance.SIMULATED.value for name in NotSimulated.ENERGY + NotSimulated.ROOMS)
    assert not [name for name, leaf in leaves.items() if "leaves out" in leaf["source"]]
    block = build(document_of({KpiSources.ENERGY_DEMAND_NAME: 3000.0}), a_full_year(), layers_of(), emission_inputs(EvidenceAuthor.HUMAN))

    value = block.values[KpiField.ENERGY_DEMAND.value]
    assert (value["provenance"], value["partial_reasons"]) == (Provenance.SIMULATED.value, [])


def test_emissions_are_absent_without_the_engine() -> None:
    """No engine export means no figure."""
    absent = build(document_of({}), a_full_year(), layers_of(), None)
    assert KpiField.EMISSIONS.value not in absent.values
    reasons = {entry.field: entry.reason for entry in absent.missing}
    assert "lifecycle_costs.json" in reasons[f"kpis.{KpiField.EMISSIONS.value}"]


@pytest.mark.parametrize("version, refused", [({"schema_version": 1}, False), ({}, True), ({"schema_version": 2}, True), ({"schema_version": 1.0}, True)])
def test_the_emissions_are_read_from_a_file_of_the_present_version_only(tmp_path: Path, version: Dict[str, Any], refused: bool) -> None:
    """The CO2 of another version is refused with the words of the engine's own reader."""
    perspective = {"lifecycle_co2": {"operational_co2_by_year_in_kg": [0.0, 1400.0]}}
    (tmp_path / LifecycleCo2.FILE_NAME).write_text(json.dumps({**version, "brownfield_net": perspective}), encoding="utf-8")
    (tmp_path / LifecycleCo2.PROVENANCE_FILE_NAME).write_text(json.dumps({"brownfield_net": ProvenanceLedger().to_json()}), encoding="utf-8")
    if refused:
        with pytest.raises(CostDataError, match="lifecycle_costs.json: schema_version is .*, this HiSim reads 1"):
            LifecycleCo2.load(tmp_path)
    else:
        accounting = LifecycleCo2.load(tmp_path)
        assert accounting is not None and accounting.annual_operational_in_kg() == 1400.0


def test_malformed_lifecycle_costs_json_is_refused_by_lifecycle_co2(tmp_path: Path) -> None:
    """Syntactically damaged lifecycle_costs.json raises CostDataError instead of returning None."""
    (tmp_path / LifecycleCo2.FILE_NAME).write_text('{"schema_version": 1, ', encoding="utf-8")
    with pytest.raises(CostDataError, match="lifecycle_costs.json is damaged"):
        LifecycleCo2.load(tmp_path)


def comfort_document(below: float, above: float, unit: str = Building.DEGREE_HOURS_UNIT) -> KpiDocument:
    """Return a KPI document with the two degree-hour sums the comfort grades read.

    Args:
        below: The heating degree-hours of the simulated period, which the builder does not scale.
        above: The summer degree-hours of the simulated period, likewise.
        unit: The unit the entries carry; empty for an entry that names none.

    Returns:
        The document, in the three-level shape HiSim writes.
    """
    values = {ComfortSources.UNDERHEATING_NAME: (unit, below), ComfortSources.OVERHEATING_NAME: (unit, above)}
    return KpiDocument({"BUI1": {"Building": component_entries("Building", KpiTagEnumClass.BUILDING, values)}})


def nearly_a_year() -> Period:
    """Return 363 days, which :meth:`Period.is_full_year` admits as a year (0.6 % short)."""
    return Period.from_dates(datetime.datetime(2021, 1, 1), datetime.datetime(2021, 12, 30))


class TestComfortGrades:
    """hisim-sska (renovisorissues #29): the grades are computed from the simulated year.

    Scope: every test feeds a hand-made ``all_kpis.json``. The chain from a real full-year run to
    the graded ``result.json`` is left to a slow job (bead hisim-evw9).
    """

    @pytest.mark.parametrize(
        "below, heating",
        [(0.0, 5), (50.0, 5), (50.1, 4), (100.0, 4), (100.1, 3), (250.0, 3), (250.1, 2), (500.0, 2), (501.0, 1)],
    )
    def test_the_heating_grade_cuts_at_50_100_250_and_500(self, below: float, heating: int) -> None:
        """Degree-hours below the house's own setpoint; a value on a limit takes the better grade."""
        block = build(comfort_document(below, 0.0), a_full_year(), layers_of())

        leaf = block.values[KpiField.COMFORT.value]["heating"]
        assert leaf["value"] == heating
        assert leaf["provenance"] == Provenance.SIMULATED.value
        assert ComfortSources.UNDERHEATING_NAME in leaf["source"]

    @pytest.mark.parametrize(
        "above, grade",
        [(0.0, 5), (250.0, 5), (250.1, 4), (400.0, 4), (700.0, 3), (900.0, 3), (1200.0, 2), (1200.1, 1), (1500.0, 1)],
    )
    def test_the_summer_grades_agree(self, above: float, grade: int) -> None:
        """comfort.cooling and summer_heat_protection grade the same degree-hours on the same scale."""
        block = build(comfort_document(0.0, above), a_full_year(), layers_of())

        assert block.values[KpiField.COMFORT.value]["cooling"]["value"] == grade
        summer = block.values[KpiField.SUMMER_HEAT_PROTECTION.value]
        assert summer["value"] == grade
        assert summer["provenance"] == Provenance.SIMULATED.value

    @pytest.mark.parametrize("below, shown, heating", [(100.04, "100.0", 4), (100.06, "100.1", 3)])
    def test_the_grade_is_taken_from_the_value_the_source_shows(self, below: float, shown: str, heating: int) -> None:
        """Just above a limit: rounded to one decimal, shown with one and graded as shown."""
        block = build(comfort_document(below, 0.0), a_full_year(), layers_of())

        leaf = block.values[KpiField.COMFORT.value]["heating"]
        assert leaf["value"] == heating
        assert f" = {shown} {Building.DEGREE_HOURS_UNIT} over the simulated year;" in leaf["source"]

    @pytest.mark.parametrize("period", [nearly_a_year(), a_full_year()], ids=["363 days", "365 days"])
    def test_a_full_year_period_is_graded_unscaled(self, period: Period) -> None:
        """A period that counts as a year is that year: 100.0 on the limit stays 4, 99.5 is 99.5."""
        assert period.is_full_year()
        for below, shown in ((99.5, "99.5"), (100.0, "100.0")):
            leaf = build(comfort_document(below, 0.0), period, layers_of()).values[KpiField.COMFORT.value]["heating"]
            assert leaf["value"] == 4
            assert f" = {shown} {Building.DEGREE_HOURS_UNIT} over the simulated year;" in leaf["source"]

    @pytest.mark.parametrize("unit", [Building.DEGREE_HOURS_UNIT, ""])
    def test_the_source_quotes_the_building_s_unit(self, unit: str) -> None:
        """The unit the KPI was published in, or the Building's own when the entry names none."""
        block = build(comfort_document(10.0, 0.0, unit=unit), a_full_year(), layers_of())

        source = block.values[KpiField.COMFORT.value]["heating"]["source"]
        assert f"{Building.DEGREE_HOURS_UNIT} over the simulated year" in source
        assert "K*h" not in source

    @pytest.mark.parametrize("value", [float("nan"), float("inf")])
    def test_a_non_finite_sum_is_absent_with_the_value(self, value: float) -> None:
        """A NaN temperature propagates to the sum; it is named, not graded as the worst or best."""
        entries = component_entries(
            "Building", KpiTagEnumClass.BUILDING, {ComfortSources.OVERHEATING_NAME: ("°C*h", value)}
        )
        document = KpiDocument({"BUI1": {"Building": entries}})
        block = build(document, a_full_year(), layers_of())

        assert KpiField.SUMMER_HEAT_PROTECTION.value not in block.values
        reasons = {entry.field: entry.reason for entry in block.missing}
        for path in ("comfort.cooling", KpiField.SUMMER_HEAT_PROTECTION.value):
            assert ComfortSources.OVERHEATING_NAME in reasons[f"kpis.{path}"]
            assert repr(value) in reasons[f"kpis.{path}"]

    def test_the_two_summer_scales_are_one(self) -> None:
        """One scale object, so the two cannot drift; 1 starts above DIN 4108-2's 1200 K·h/a for homes."""
        summer, protection = ComfortGrades.SUMMER, ComfortGrades.SUMMER_HEAT_PROTECTION

        assert summer is protection
        assert protection.limits[-1] == 1200.0
        assert protection.grade(1200.0) == 2 and protection.grade(1200.1) == 1

    @pytest.mark.parametrize("scale", [ComfortGrades.HEATING, ComfortGrades.SUMMER_HEAT_PROTECTION])
    def test_every_grade_is_on_the_contracts_rating(self, scale: GradeScale[int]) -> None:
        """Owner decision 2026-09-25: every grade an integer from 1 to 5, 5 the best, each one reachable."""
        assert tuple(scale.grades) + (scale.worst,) == (5, 4, 3, 2, 1)

    def test_a_short_run_publishes_no_grade(self) -> None:
        """A winter day has no summer: the three grades are missing with the reason."""
        block = build(comfort_document(10.0, 0.0), one_day(), layers_of())

        assert KpiField.COMFORT.value not in block.values
        assert KpiField.SUMMER_HEAT_PROTECTION.value not in block.values
        missing = {entry.field: entry.reason for entry in block.missing}
        for path in ("comfort.heating", "comfort.cooling", KpiField.SUMMER_HEAT_PROTECTION.value):
            assert missing[f"kpis.{path}"] == ComfortSources.SHORT_RUN_REASON

    def test_a_year_without_the_kpis_names_what_is_missing(self) -> None:
        """No invented grade when the Building did not report its degree-hours."""
        block = build(document_of({}), a_full_year(), layers_of())

        assert KpiField.COMFORT.value not in block.values
        reasons = [entry.reason for entry in block.missing if entry.field == "kpis.comfort.heating"]
        assert reasons and ComfortSources.UNDERHEATING_NAME in reasons[0]


class TestGradeScale:
    """The scale refuses what no sum of clipped temperature differences produces."""

    def test_a_negative_value_is_refused_with_the_value(self) -> None:
        """A negative sum is a bug upstream, not the best grade."""
        with pytest.raises(ValueError, match="-0.5"):
            ComfortGrades.HEATING.grade(-0.5)

    def test_a_non_finite_value_is_refused(self) -> None:
        """A value that compares false with every limit, like NaN, would otherwise take the worst grade."""
        with pytest.raises(ValueError, match="nan"):
            ComfortGrades.HEATING.grade(math.nan)

    @pytest.mark.parametrize(
        "limits, grades",
        [((500.0, 100.0), (5, 4)), ((100.0, 100.0), (5, 4)),
         ((-1.0, 100.0), (5, 4)), ((100.0,), (5, 4)), ((), ())],
    )
    def test_a_malformed_scale_is_refused_on_construction(self, limits: Any, grades: Any) -> None:
        """Descending, repeated or negative limits, a grade without a limit, or no limit at all."""
        with pytest.raises(ValueError):
            GradeScale(limits=limits, grades=grades, worst=1)


def _generator_reach_document() -> KpiDocument:
    """Return a document with every KPI ``underheating`` and ``generator_reach`` read, as a heat-pump run writes them."""
    names = list(HeatingAdequacySources.UNDERHEATING.values()) + list(
        HeatingAdequacySources.GENERATOR_REACH_KPIS.values()
    )
    return document_of({name: float(index + 1) for index, name in enumerate(names)})


def _flagged() -> DesignDaySupply:
    """Return flag (a) of a heat pump on the mockup's unrenovated radiators at -3 °C."""
    return DesignDaySupply(
        required_supply_temperature_in_celsius=75.03,
        maximal_supply_temperature_in_celsius=63.76,
        generator="MoreAdvancedHeatPumpHPLib",
        source="realized.energy_system.yaml: a test",
    )


def test_the_underheating_leaves_are_the_buildings_heating_season_kpis_over_the_period() -> None:
    """Four leaves, each its KPI's value as the run computed it, never scaled to a year."""
    block = KpiBuilder(
        document=_generator_reach_document(), period=one_day(), layers=layers_of(), lifecycle_co2=None, country="IE"
    ).build()

    underheating = block.values[KpiField.UNDERHEATING.value]
    assert list(underheating) == list(HeatingAdequacySources.UNDERHEATING)
    assert underheating["hours_below_threshold_in_hours"]["value"] == 1.0
    assert underheating["hours_below_threshold_in_hours"]["provenance"] == Provenance.SIMULATED.value
    assert underheating["hours_below_threshold_in_hours"]["period"]["fraction_of_year"] < 0.01


def test_a_flagged_heat_pump_publishes_its_supply_its_reach_and_the_flag() -> None:
    """Flag (a) of the emitter spec, beside the KPIs (b), (c) and (d)."""
    block = KpiBuilder(
        document=_generator_reach_document(), period=a_full_year(), layers=layers_of(), lifecycle_co2=None,
        country="IE", design_day_supply=_flagged(),
    ).build()

    reach = block.values[KpiField.GENERATOR_REACH.value]
    assert reach[HeatingAdequacySources.REQUIRED_SUPPLY]["value"] == 75.03
    assert reach[HeatingAdequacySources.MAXIMAL_SUPPLY]["value"] == 63.76
    assert reach[HeatingAdequacySources.CANNOT_REACH]["value"] is True
    assert set(HeatingAdequacySources.GENERATOR_REACH_KPIS) <= set(reach)
    assert not [entry for entry in block.missing if entry.field.startswith("kpis.generator_reach")]


def test_a_house_without_a_water_circuit_lists_the_flag_as_missing() -> None:
    """Direct electric heating: the three leaves of flag (a) are absent with the reason."""
    block = KpiBuilder(
        document=_generator_reach_document(), period=a_full_year(), layers=layers_of(), lifecycle_co2=None,
        country="IE", design_day_supply=None,
    ).build()

    reasons = {entry.field: entry.reason for entry in block.missing}
    for leaf in (HeatingAdequacySources.REQUIRED_SUPPLY, HeatingAdequacySources.MAXIMAL_SUPPLY,
                 HeatingAdequacySources.CANNOT_REACH):
        assert reasons[f"kpis.generator_reach.{leaf}"] == HeatingAdequacySources.NO_WATER_CIRCUIT_REASON


def test_a_run_without_a_realized_record_says_so() -> None:
    """The reason is why the record was not read, not a missing water circuit."""
    block = KpiBuilder(
        document=_generator_reach_document(), period=a_full_year(), layers=layers_of(), lifecycle_co2=None,
        country="IE", unread_record_reason=RealizedRecord.MISSING_REASON,
    ).build()

    reasons = {entry.field: entry.reason for entry in block.missing}
    for leaf in (HeatingAdequacySources.REQUIRED_SUPPLY, HeatingAdequacySources.MAXIMAL_SUPPLY,
                 HeatingAdequacySources.CANNOT_REACH):
        assert reasons[f"kpis.generator_reach.{leaf}"] == RealizedRecord.MISSING_REASON


def test_a_missing_realized_record_is_read_as_its_reason(tmp_path: Path) -> None:
    """An output directory without the record gives no model and the reason that names the missing file."""
    reading = RealizedRecord.load(tmp_path)

    assert reading.model is None
    assert reading.unread_reason == RealizedRecord.MISSING_REASON


def test_a_realized_record_that_does_not_load_is_read_as_the_loaders_error(tmp_path: Path) -> None:
    """A record the loader refuses is not dropped silently: the reason carries the loader's message (here EF-12)."""
    (tmp_path / RealizedRecord.FILE_NAME).write_text(
        "schema_version: 6\nname: broken\nsetup_kind: demo\ncomponents:\n"
        "  controller:\n    class: hisim.components.solar_thermal_system.SolarThermalSystemController\n",
        encoding="utf-8",
    )

    reading = RealizedRecord.load(tmp_path)

    assert reading.model is None
    assert reading.unread_reason is not None
    assert reading.unread_reason.startswith(RealizedRecord.UNREADABLE_REASON.format(error=""))
    assert "EF-12" in reading.unread_reason


def test_a_realized_record_refused_by_a_rule_violation_is_read_as_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plain SetupRuleViolation wrapped as EnergySystemRuleError is caught without importing setup_rules."""
    from hisim.contracts.setup_kind import SetupKind
    from hisim.setup_rules.registry import SetupRuleRegistry
    from hisim.setup_rules.rule import Fault, RuleStage, SetupRuleViolation

    (tmp_path / RealizedRecord.FILE_NAME).write_text(
        "schema_version: 6\nname: broken\nsetup_kind: demo\ncomponents:\n"
        "  weather:\n    class: hisim.components.weather.Weather\n    preset: default\n",
        encoding="utf-8",
    )
    fault = Fault(code="XX-01", name="custom-load-rule", stage=RuleStage.LOAD, message="wrapped load refusal")

    def raise_plain(_self: SetupRuleRegistry, _stage: RuleStage, _subject: object, _kind: object) -> None:
        raise SetupRuleViolation(RuleStage.LOAD, SetupKind.DEMO, [fault], [])

    monkeypatch.setattr(SetupRuleRegistry, "run", raise_plain)

    reading = RealizedRecord.load(tmp_path)

    assert reading.model is None
    assert reading.unread_reason is not None
    assert reading.unread_reason.startswith(RealizedRecord.UNREADABLE_REASON.format(error=""))
    assert "wrapped load refusal" in reading.unread_reason


def test_a_generator_without_a_maximal_supply_publishes_the_required_supply_only() -> None:
    """District heating: T_dd stands, the reach and the flag are missing with the substation's name."""
    supply = DesignDaySupply(
        required_supply_temperature_in_celsius=75.03, maximal_supply_temperature_in_celsius=None,
        generator="DistrictHeating", source="a test",
    )
    block = KpiBuilder(
        document=_generator_reach_document(), period=a_full_year(), layers=layers_of(), lifecycle_co2=None,
        country="IE", design_day_supply=supply,
    ).build()

    reach = block.values[KpiField.GENERATOR_REACH.value]
    assert HeatingAdequacySources.REQUIRED_SUPPLY in reach
    assert HeatingAdequacySources.CANNOT_REACH not in reach
    reasons = {entry.field: entry.reason for entry in block.missing}
    assert "DistrictHeating" in reasons[f"kpis.generator_reach.{HeatingAdequacySources.CANNOT_REACH}"]


def test_a_boiler_run_lists_the_rod_leaves_as_missing() -> None:
    """A leaf whose KPI the run does not carry is absent and named, not a zero."""
    block = KpiBuilder(
        document=document_of({}), period=a_full_year(), layers=layers_of(), lifecycle_co2=None, country="IE",
        design_day_supply=_flagged(),
    ).build()

    missing = {entry.field for entry in block.missing}
    assert "kpis.generator_reach.backup_heating_rod_share_of_heat_in_percent" in missing
    assert "kpis.underheating.hours_below_threshold_in_hours" in missing
    assert KpiField.UNDERHEATING.value not in block.values
