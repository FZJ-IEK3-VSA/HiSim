"""HiSim's envelope cost overlay: its file, its checks, its lookup and its use by the translator.

A measure without a cost block in the request is priced from an overlay row of its country, measure and material; the
request's block wins wherever it is there, and a row the materials team's `measure_costs` covers fails the load.
"""

import copy
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest
import yaml

import hisim.renovisor.envelope_cost_overlay as overlay_module
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.evidence_vocabulary import BandBasis, EvidenceAuthor, EvidenceClass, PriceScope
from hisim.contracts.provenance import ParameterOrigin
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.database import CostDatabase
from hisim.economics.estimate_batches import BatchEstimate, EstimateBatch
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.sources import SourceRegistry
from hisim.economics.validation import validate_all
from hisim.renovisor.apply import apply
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.cost_origins import RequestCostBand
from hisim.renovisor.economics import EconomicContextBuilder
from hisim.renovisor.envelope_cost_overlay import EnvelopeCostOverlay, EnvelopePrice, OverlayRow, PricedLayer
from hisim.renovisor.request import Request
from hisim.renovisor.vocabulary import Country
from hisim.renovisor.whitelist import Whitelist
from tests.renovisor.test_economics_context import MOCKUP_DESIGN_TEMPERATURE_IN_CELSIUS, _building, _mockup

pytestmark = pytest.mark.base


class Rows:
    """Rows as the file states them, and the registry their sources resolve against."""

    REGISTRY = SourceRegistry.load(os.path.join(CostDatabase.DEFAULT_PATH, "sources.json"))

    @staticmethod
    def raw(**overrides: Any) -> Dict[str, Any]:
        """A valid Dutch row for the basement ceiling in wood fibre, 40 / 55 / 80 EUR/m2 for 40 mm, with the given keys replaced."""
        row: Dict[str, Any] = {
            "country": "NL",
            "measure": "basement_ceiling_insulation",
            "materials": ["wood_fiber_rigid_board"],
            "price_in_euro_per_m2": {"min": 40, "best_estimate": 55, "max": 80},
            "reference_thickness_in_mm": 40,
            "price_scope": "installed",
            "provenance": {"evidence_class": "judgement", "author": "ai", "band_basis": "judgement", "source_ids": ["src_ai_estimates"]},
        }
        row.update(overrides)
        return row

    @classmethod
    def row(cls, **overrides: Any) -> OverlayRow:
        """The checked row of :meth:`raw`."""
        return EnvelopeCostOverlay.row_of(cls.raw(**overrides), "test", cls.REGISTRY)

    @staticmethod
    def written(tmp_path: Path, rows: List[Any]) -> Path:
        """An overlay file holding the rows."""
        path = tmp_path / EnvelopeCostOverlay.FILENAME
        path.write_text(yaml.safe_dump(rows), encoding="utf-8")
        return path


class TestTheShippedFile:
    """`envelope_cost_overlay.yaml` as the image ships it."""

    def test_it_loads_and_the_materials_team_covers_none_of_its_rows(self) -> None:
        """The retirement check runs on every load, so a contract refresh that brings a team price fails this test."""
        overlay = EnvelopeCostOverlay.load(Path(overlay_module.__file__).with_name(EnvelopeCostOverlay.FILENAME))
        measure_costs = ContractFiles.materials()["measure_costs"]
        assert not [row.key for row in overlay.rows if EnvelopeCostOverlay.team_rows_covering(row, measure_costs)]

    def test_its_measures_are_the_envelope_measures_the_request_block_prices(self) -> None:
        """The 14 insulation measures, windows and doors; the block's other measures have rows in the cost database."""
        assert EconomicContextBuilder.PRICED_FROM_REQUEST - EnvelopeCostOverlay.MEASURES == {
            "external_foundation_insulation",
            "facade_surface",
            "photovoltaic_system",
            "roof_covering",
            "shallow_air_tightness_measures",
            "window_shading",
            "window_thermal_covers",
        }
        assert len(EnvelopeCostOverlay.MEASURES) == 16


class TestTheLoader:
    """`EnvelopeCostOverlay.load`: the file is a list of rows, checked one by one and against each other."""

    def test_a_valid_file_loads(self, tmp_path: Path) -> None:
        """Two rows of one measure, one for wood fibre and one for any material, load and keep their order."""
        overlay = EnvelopeCostOverlay.load(Rows.written(tmp_path, [Rows.raw(), Rows.raw(materials=None)]))
        assert [row.key for row in overlay.rows] == ["NL.basement_ceiling_insulation[wood_fiber_rigid_board]", "NL.basement_ceiling_insulation[any]"]

    def test_a_file_that_is_no_list_is_refused(self, tmp_path: Path) -> None:
        """A mapping at the top would hide that the file is read row by row."""
        path = tmp_path / "overlay.yaml"
        path.write_text("country: NL\n", encoding="utf-8")
        with pytest.raises(CostDataError, match="list of rows"):
            EnvelopeCostOverlay.load(path)

    def test_a_row_the_materials_team_covers_is_refused(self, tmp_path: Path) -> None:
        """The team's Irish "Mineral wool" row prices external insulation of any material, so no Irish overlay row may."""
        row = Rows.raw(country="IE", measure="external_insulation", materials=["hemp_semi_flexible_mats"])
        with pytest.raises(CostDataError, match="External Wall Insulation / Mineral wool"):
            EnvelopeCostOverlay.load(Rows.written(tmp_path, [row]))

    def test_a_row_for_any_material_beside_a_team_price_is_refused(self, tmp_path: Path) -> None:
        """The team prices PIR on Irish warm roofs; a row for any material would price a PIR roof without a block at HiSim's estimate."""
        row = Rows.raw(country="IE", measure="warm_roof_insulation", materials=None)
        with pytest.raises(CostDataError, match="Warm roof insulation / PIR boards"):
            EnvelopeCostOverlay.load(Rows.written(tmp_path, [row]))

    def test_overlapping_rows_are_refused(self, tmp_path: Path) -> None:
        """Two rows naming wood fibre would give the measure two prices."""
        rows = [Rows.raw(), Rows.raw(materials=["wood_fiber_rigid_board", "eps_rigid_board"])]
        with pytest.raises(CostDataError, match="rows overlap"):
            EnvelopeCostOverlay.load(Rows.written(tmp_path, rows))

    def test_a_source_of_another_registry_is_refused(self, tmp_path: Path) -> None:
        """The source ids resolve against the registry the loader is given."""
        with pytest.raises(CostDataError, match="unknown source id"):
            EnvelopeCostOverlay.load(Rows.written(tmp_path, [Rows.raw()]), sources=SourceRegistry({}, "empty.json"))


class TestTheShippedRows:
    """The rows the file ships with, held to the batches of estimates they cite."""

    #: A thickness in the text of an estimate, one number or two: ``Thickness 150 to 175 mm``, ``foam of 8 cm``.
    THICKNESS = re.compile(r"(\d+(?:\.\d+)?)(?: (?:to|or|and) (\d+(?:\.\d+)?))? ?(mm|cm)\b")

    @staticmethod
    def rows_and_estimates() -> Tuple[Dict[str, OverlayRow], Dict[str, BatchEstimate]]:
        """The shipped rows and the estimates of the batches they cite, both by the parameter's name."""
        rows = {f"{EstimateBatch.OVERLAY_PARAMETER_PREFIX}{row.key}": row for row in EnvelopeCostOverlay.shipped().rows}
        names = {Rows.REGISTRY.entries[source_id].estimate_batch for row in rows.values() for source_id in row.statement.source_ids}
        estimates = {
            parameter: estimate
            for name in names
            for parameter, estimate in EstimateBatch.load(EstimateBatch.path_of(CostDatabase.DEFAULT_PATH, str(name))).estimates.items()
        }
        return rows, estimates

    @classmethod
    def thicknesses_in_mm(cls, text: str) -> List[float]:
        """The thicknesses a text names, a range by its middle: ``150 to 175 mm`` gives 162.5, ``foam of 8 cm`` gives 80."""
        found: List[float] = []
        for low, high, unit in cls.THICKNESS.findall(text):
            ends = [float(end) * (10.0 if unit == "cm" else 1.0) for end in (low, high) if end]
            found.append(sum(ends) / len(ends))
        return found

    def test_a_reference_thickness_is_one_its_estimate_names(self) -> None:
        """A mistyped thickness, or one end of the range a price holds for, moves every price of its row.

        The Dutch rows, whose fixed parts depend on it, are held in `test_insulation_price.py`.
        """
        rows, estimates = self.rows_and_estimates()
        for parameter, row in rows.items():
            if row.reference_thickness_in_mm is not None and row.country is not Country.NL:
                named = self.thicknesses_in_mm(estimates[parameter].first.reasoning)
                assert any(abs(row.reference_thickness_in_mm - thickness) <= 0.5 for thickness in named), (parameter, named)

    def test_every_row_is_the_value_its_batch_states_and_every_estimate_has_its_row(self) -> None:
        """A row edited by hand, or an estimate without its row, would part the overlay from its evidence."""
        rows, estimates = self.rows_and_estimates()
        assert rows and set(rows) == set(estimates)
        for parameter, row in rows.items():
            assert estimates[parameter].unit == "EUR/m2", parameter
            assert row.price_in_euro_per_m2 == estimates[parameter].committed, parameter

    def test_the_cost_database_check_does_not_call_the_batches_unused(self) -> None:
        """The check of the cost database cannot see the overlay, so it must not warn about its batches."""
        assert not [warning for warning in validate_all().warnings if "envelope_overlay" in warning]


class TestTheRowChecks:
    """`EnvelopeCostOverlay.row_of`: one refusing case per rule."""

    def test_a_valid_row_is_read(self) -> None:
        """The row's band, rating and sources are read as stated."""
        row = Rows.row()
        assert (row.country, row.measure_id, row.material_ids) == (Country.NL, "basement_ceiling_insulation", ("wood_fiber_rigid_board",))
        assert row.price_in_euro_per_m2 == UncertainValue(best_estimate=55.0, minimum=40.0, maximum=80.0)
        statement = row.statement
        assert (statement.evidence_class, statement.authorship.author, statement.band_basis) == (EvidenceClass.JUDGEMENT, EvidenceAuthor.AI, BandBasis.JUDGEMENT)
        assert row.statement.source_ids == ("src_ai_estimates",)

    @pytest.mark.parametrize(
        "overrides, message",
        [
            ({"country": "DE"}, "country 'DE' is none a request may name"),
            ({"measure": "photovoltaic_system"}, "no envelope measure priced per m2"),
            ({"materials": []}, "non-empty list"),
            ({"materials": "wood_fiber_rigid_board"}, "non-empty list"),
            ({"materials": ["wood_fiber_rigid_board", "wood_fiber_rigid_board"]}, "names a material twice"),
            ({"materials": ["lime_cork_clay_based_insulating_plaster"]}, "no materials materials.yaml lets basement_ceiling_insulation take"),
            ({"measure": "windows"}, "no materials materials.yaml lets windows take"),
            ({"price_in_euro_per_m2": 55}, "must be a band"),
            ({"price_in_euro_per_m2": {"min": 40, "max": 80}}, "must be a band"),
            ({"price_in_euro_per_m2": {"min": 40, "best_estimate": True, "max": 80}}, "no finite number"),
            ({"price_in_euro_per_m2": {"min": 40, "best_estimate": float("inf"), "max": 80}}, "no finite number"),
            ({"price_in_euro_per_m2": {"min": 60, "best_estimate": 55, "max": 80}}, "test.price_in_euro_per_m2"),
            ({"price_in_euro_per_m2": {"min": 0, "best_estimate": 55, "max": 80}}, "is positive"),
            ({"reference_thickness_in_mm": None}, "must be the thickness in mm"),
            ({"reference_thickness_in_mm": 0}, "must be the thickness in mm"),
            ({"reference_thickness_in_mm": True}, "must be the thickness in mm"),
            ({"reference_thickness_in_mm": 400}, "no fixed part"),
            ({"measure": "windows", "materials": None}, "must be null: windows installs no layer"),
            ({"price_scope": "device_only"}, "price_scope must be 'installed'"),
            ({"provenance": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]}}, "must state band_basis"),
            ({"provenance": {"evidence_class": "judgement", "author": "ai", "band_basis": "judgement"}}, "no source_ids"),
            ({"provenance": {"evidence_class": "judgement", "author": "ai", "band_basis": "judgement", "source_ids": ["src_ai_estimates"], "note": "x"}}, "unknown keys"),
            ({"provenance": {"evidence_class": "judgement", "author": "ai", "band_basis": "judgement", "source_ids": ["src_none"]}}, "unknown source id"),
            (
                {
                    "provenance": {
                        "evidence_class": "derived", "author": "ai", "band_basis": "judgement", "source_ids": ["src_ai_estimates"], "derivation": {"expression": "1"},
                    }
                },
                "states a derivation",
            ),
            ({"country": ["NL"]}, "is none a request may name"),
            ({"country": {"code": "NL"}}, "is none a request may name"),
            ({"measure": ["windows"]}, "no envelope measure priced per m2"),
            ({"measure": {"id": "windows"}}, "no envelope measure priced per m2"),
            ({"materials": [{"id": "eps_rigid_board"}]}, "no material id"),
            ({"materials": [["eps_rigid_board"]]}, "no material id"),
            ({"price_in_euro_per_m2": {"min": 40, "best_estimate": 55, "max": 10**400}}, "max is no finite number"),
            ({"price_in_euro_per_m2": {"min": "40", "best_estimate": 55, "max": 80}}, "min is no finite number"),
            ({"price_in_euro_per_m2": {"min": 40, "best_estimate": float("nan"), "max": 80}}, "best_estimate is no finite number"),
        ],
    )
    def test_an_invalid_row_is_refused(self, overrides: Dict[str, Any], message: str) -> None:
        """A wrong row never prices a run, and is refused as `CostDataError`: a list for a country raised TypeError, 10**400 OverflowError."""
        with pytest.raises(CostDataError, match=message):
            Rows.row(**overrides)

    @pytest.mark.parametrize("change", ["missing", "extra", "number_as_key", "not_a_mapping"])
    def test_a_row_with_other_keys_is_refused(self, change: str) -> None:
        """A misspelt key would leave its value unread."""
        raw: Any = Rows.raw()
        if change == "missing":
            del raw["price_scope"]
        elif change == "extra":
            raw["material"] = None
        elif change == "number_as_key":
            raw[1] = None
        else:
            raw = [raw]
        with pytest.raises(CostDataError, match="must be a mapping of exactly"):
            EnvelopeCostOverlay.row_of(raw, "test", Rows.REGISTRY)

    def test_a_row_for_any_material_of_a_measure_without_materials_is_accepted(self) -> None:
        """Windows take no material, so their row names none."""
        assert Rows.row(measure="windows", materials=None, reference_thickness_in_mm=None).material_ids is None


class TestStaticChecks:
    """The static functions the loader is built from, called directly."""

    def test_price_band_reads_a_band(self) -> None:
        """The three keys in any order make an ordered band."""
        assert EnvelopeCostOverlay.price_band({"max": 80, "min": 40, "best_estimate": 55}, "x") == UncertainValue(best_estimate=55.0, minimum=40.0, maximum=80.0)

    def test_material_ids_reads_null_as_any_material(self) -> None:
        """Null is the row for any material, a list the materials it names."""
        assert EnvelopeCostOverlay.material_ids(None, "windows", "x") is None
        assert EnvelopeCostOverlay.material_ids(["eps_rigid_board"], "external_insulation", "x") == ("eps_rigid_board",)

    def test_reference_thickness_reads_a_layer_and_a_unit(self) -> None:
        """An insulation price holds for a thickness; a window has none."""
        assert EnvelopeCostOverlay.reference_thickness(120, "external_insulation", "x") == 120.0
        assert EnvelopeCostOverlay.reference_thickness(None, "windows", "x") is None

    def test_overlaps_names_the_pairs(self) -> None:
        """Two rows for any material overlap; a named row and one for any material do not; other measures never do."""
        named, other = Rows.row(), Rows.row(materials=["eps_rigid_board"])
        anything = Rows.row(materials=None)
        assert not EnvelopeCostOverlay.overlaps([named, other, anything])
        assert EnvelopeCostOverlay.overlaps([anything, anything]) == ["NL.basement_ceiling_insulation[any] and NL.basement_ceiling_insulation[any]"]
        assert not EnvelopeCostOverlay.overlaps([named, Rows.row(measure="windows", materials=None, reference_thickness_in_mm=None), anything])

    def test_team_rows_covering_follows_the_material(self) -> None:
        """Rows that price a common material clash; one without materials, of the team or the overlay, prices every material."""
        measure_costs = {
            "NL": [
                {"category": "Ceiling", "costs": [{"label": "Wood fibre", "measures": ["basement_ceiling_insulation"], "materials": ["wood_fiber_rigid_board"]}]},
                {"category": "Windows", "costs": [{"label": "Any", "measures": ["windows"]}]},
            ]
        }
        assert EnvelopeCostOverlay.team_rows_covering(Rows.row(), measure_costs) == ["Ceiling / Wood fibre"]
        assert not EnvelopeCostOverlay.team_rows_covering(Rows.row(materials=["eps_rigid_board"]), measure_costs)
        assert EnvelopeCostOverlay.team_rows_covering(Rows.row(materials=None), measure_costs) == ["Ceiling / Wood fibre"]
        assert EnvelopeCostOverlay.team_rows_covering(Rows.row(measure="windows", materials=None, reference_thickness_in_mm=None), measure_costs) == ["Windows / Any"]
        assert not EnvelopeCostOverlay.team_rows_covering(Rows.row(), {"IE": measure_costs["NL"]})


class TestTheLookup:
    """`EnvelopeCostOverlay.row_for`: the row naming the material, else the row for any material, else none."""

    OVERLAY = EnvelopeCostOverlay([Rows.row(), Rows.row(materials=None, price_in_euro_per_m2={"min": 30, "best_estimate": 45, "max": 60})])

    def test_the_row_naming_the_material_wins(self) -> None:
        """Wood fibre is priced from its own row."""
        row = self.OVERLAY.row_for(Country.NL, "basement_ceiling_insulation", "wood_fiber_rigid_board")
        assert row is not None and row.material_ids == ("wood_fiber_rigid_board",)

    def test_another_material_falls_back_to_the_row_for_any(self) -> None:
        """EPS has no row of its own, so the row for any material prices it."""
        row = self.OVERLAY.row_for(Country.NL, "basement_ceiling_insulation", "eps_rigid_board")
        assert row is not None and row.material_ids is None

    def test_another_country_or_measure_has_no_row(self) -> None:
        """The country is part of the key."""
        assert self.OVERLAY.row_for(Country.IE, "basement_ceiling_insulation", "wood_fiber_rigid_board") is None
        assert self.OVERLAY.row_for(Country.NL, "windows", None) is None


class TestThePrice:
    """`EnvelopePrice`: the band per square metre, its origin and the investment over an area."""

    BAND = RequestCostBand(50.0, 70.0, "materials.yaml measure_costs IE, External Wall Insulation / EPS boards")

    def test_the_request_band_wins_over_the_row(self) -> None:
        """The materials team's data wins: the band prices the measure, with the midpoint as its best estimate."""
        price = EnvelopePrice.chosen(self.BAND, "external_insulation", "package.measures[2]", Rows.row(), PricedLayer("eps_rigid_board", 100))
        assert price is not None
        assert price.band_in_euro_per_m2 == UncertainValue(best_estimate=60.0, minimum=50.0, maximum=70.0)
        assert (price.statement.origin, price.statement.request_pointer) == (ParameterOrigin.REQUEST, "/package/measures/2/cost")
        assert price.override_source("the request's facade area") == "the request's measures[external_insulation].cost block, over the request's facade area"

    def test_without_a_band_the_row_prices_the_measure(self) -> None:
        """The row's band and its rating price the measure."""
        price = EnvelopePrice.chosen(None, "basement_ceiling_insulation", "package.measures[2]", Rows.row(), PricedLayer("wood_fiber_rigid_board", 40))
        assert price is not None and price.band_in_euro_per_m2 == UncertainValue(best_estimate=55.0, minimum=40.0, maximum=80.0)
        assert price.statement.origin is ParameterOrigin.DATABASE_ENTRY
        assert price.override_source("152 m2").startswith("HiSim's envelope cost overlay, NL.basement_ceiling_insulation[wood_fiber_rigid_board]: 40 to 80 EUR/m2")

    def test_without_either_the_measure_has_no_price(self) -> None:
        """The measure stays unpriced."""
        assert EnvelopePrice.chosen(None, "windows", "package.measures[0]", None, None) is None

    def test_the_request_price_holds_for_the_usual_thickness(self) -> None:
        """The request's price names no thickness: 60 EUR/m2 are taken for the usual 100 mm and become 61.4 at 120 mm, and the note says so."""
        price = EnvelopePrice.chosen(self.BAND, "external_insulation", "package.measures[2]", None, PricedLayer("eps_rigid_board", 120))
        assert price is not None and price.band_in_euro_per_m2.best_estimate == pytest.approx(61.45, abs=0.01)
        assert price.thickness_note == (
            "the price holds for 100 mm (assumed, because the price names no thickness: the measure's usual one), at 120 mm it is 61.4 instead of "
            "60.0 EUR/m2, by the share of the job that HiSim's amount per centimetre makes up (from Dutch prices at several thicknesses)"
        )
        assert price.thickness_note in price.override_source("140 m2")

    def test_the_thickness_joins_the_note_and_the_report(self) -> None:
        """A moved price adds its sentence behind the note the measure has; a price at its own thickness adds nothing."""
        moved = EnvelopePrice.chosen(self.BAND, "external_insulation", "package.measures[2]", None, PricedLayer("eps_rigid_board", 120))
        still = EnvelopePrice.chosen(self.BAND, "external_insulation", "package.measures[2]", None, PricedLayer("eps_rigid_board", 100))
        assert moved is not None and still is not None
        assert moved.thickness_subject_note("m", "the area is assumed") == {"m": f"the area is assumed; {moved.thickness_note}"}
        assert moved.thickness_subject_note("m", None) == {"m": moved.thickness_note}
        assert moved.thickness_lines("m") == [("house.building.insulation.m_price_in_euro_per_m2", 61.45, moved.thickness_note)]
        assert not still.thickness_subject_note("m", None) and not still.thickness_lines("m")

    def test_work_the_request_states_as_free_stays_free(self) -> None:
        """A price of 0 has no fixed part to keep and nothing to grow."""
        price = EnvelopePrice.chosen(RequestCostBand(0.0, 0.0, "x"), "external_insulation", "package.measures[2]", None, PricedLayer("eps_rigid_board", 120))
        assert price is not None and price.band_in_euro_per_m2 == UncertainValue.exact(0.0) and price.thickness_note is None

    def test_a_row_price_holds_for_its_reference_thickness(self) -> None:
        """55 EUR/m2 at 40 mm grow with the thickness, by an amount one agent estimated; at 40 mm the band stays as the row states it."""
        layer = PricedLayer("wood_fiber_rigid_board", 160)
        price = EnvelopePrice.chosen(None, "basement_ceiling_insulation", "package.measures[2]", Rows.row(), layer)
        assert price is not None and price.band_in_euro_per_m2 == Rows.row().growth(layer.material_id).price_at(Rows.row().price_in_euro_per_m2, 160)
        assert price.band_in_euro_per_m2.best_estimate > 55.0
        assert price.thickness_note is not None and price.thickness_note.endswith("by HiSim's amount per centimetre (one AI agent's estimate)")
        still = EnvelopePrice.chosen(None, "basement_ceiling_insulation", "package.measures[2]", Rows.row(), PricedLayer("wood_fiber_rigid_board", 40))
        assert still is not None and (still.band_in_euro_per_m2, still.thickness_note) == (Rows.row().price_in_euro_per_m2, None)

    def test_a_window_price_has_no_thickness(self) -> None:
        """A unit replacement installs no layer, so its price is the row's and its growth is refused."""
        row = Rows.row(measure="windows", materials=None, reference_thickness_in_mm=None)
        price = EnvelopePrice.chosen(None, "windows", "package.measures[0]", row, None)
        assert price is not None and (price.band_in_euro_per_m2, price.thickness_note) == (row.price_in_euro_per_m2, None)
        with pytest.raises(CostDataError, match="prices no insulation layer"):
            row.growth("eps_rigid_board")

    def test_the_investment_is_the_band_times_the_area(self) -> None:
        """50 / 60 / 70 EUR/m2 over 140 m2 is 7000 / 8400 / 9800 EUR."""
        price = EnvelopePrice.chosen(self.BAND, "external_insulation", "package.measures[2]", None, PricedLayer("eps_rigid_board", 100))
        assert price is not None and price.investment_in_euro(140.0) == UncertainValue(best_estimate=8400.0, minimum=7000.0, maximum=9800.0)

    def test_a_row_is_recorded_as_a_rated_database_entry(self) -> None:
        """The ledger gets the row's location, sources, class, author, band basis and price scope, and accepts the record."""
        record = Rows.row().investment_provenance().record("basement_ceiling_insulation.investment_cost_override_in_euro", UncertainValue(5500.0, 4000.0, 8000.0), "EUR")
        assert record.origin is ParameterOrigin.DATABASE_ENTRY
        assert record.data_file == "envelope_cost_overlay.yaml#NL.basement_ceiling_insulation[wood_fiber_rigid_board]"
        assert record.source_ids == ("src_ai_estimates",)
        assert (record.evidence_class, record.author, record.band_basis) == (EvidenceClass.JUDGEMENT, EvidenceAuthor.AI, BandBasis.JUDGEMENT)
        assert record.price_scope is PriceScope.INSTALLED
        assert ProvenanceLedger().record(record) == 0


class TestTheTranslator:
    """The builder prices an envelope measure without a cost block from the overlay, and one with a block from the block."""

    #: An Irish row for the mockup's EPS facade, built in memory: the materials team prices that measure in Ireland, so
    #: a file holding it would fail to load (`TestTheLoader.test_a_row_the_materials_team_covers_is_refused`).
    ROW = Rows.row(country="IE", measure="external_insulation", materials=["eps_rigid_board"],
                   price_in_euro_per_m2={"min": 100, "best_estimate": 120, "max": 150}, reference_thickness_in_mm=120)

    @staticmethod
    def _facts(with_cost_block: bool) -> Any:
        """The facade measure's cost facts and the built result, over the mockup with or without its cost block."""
        document = copy.deepcopy(_mockup())
        if not with_cost_block:
            for measure in document["package"]["measures"]:
                measure.pop("cost", None)
        request = Request.parse(document)
        applied = apply(request, request.measures, Whitelist.load())
        result = EconomicContextBuilder(
            request,
            applied,
            _building(facade_area_in_m2=173.0),
            heating_reference_temperature_in_celsius=MOCKUP_DESIGN_TEMPERATURE_IN_CELSIUS,
            overlay=EnvelopeCostOverlay([TestTheTranslator.ROW]),
        ).build()
        facts = next(item.facts for item in result.context.extra_cost_facts if item.subject == "external_insulation")
        return facts, result

    def test_a_measure_without_a_block_is_priced_from_the_overlay(self) -> None:
        """120 EUR/m2 over 173 m2 of facade, recorded as the overlay's rated row, and no longer unpriced."""
        facts, result = self._facts(with_cost_block=False)
        assert "external_insulation" not in result.unpriced_subjects and not facts.price_is_unknown
        assert facts.investment_cost_override_in_euro == UncertainValue(best_estimate=120.0 * 173.0, minimum=100.0 * 173.0, maximum=150.0 * 173.0)
        statement = facts.stated_provenance["investment_cost_override_in_euro"]
        assert statement.origin is ParameterOrigin.DATABASE_ENTRY and statement.data_entry is not None
        assert statement.data_entry.data_file == "envelope_cost_overlay.yaml#IE.external_insulation[eps_rigid_board]"
        assert facts.override_source.startswith("HiSim's envelope cost overlay, IE.external_insulation[eps_rigid_board]")
        assert facts.embodied_co2_override_in_kg == pytest.approx(21.207108 * 12.0 / 11.833333 * 173.0), "the EPS of the plan, not the cost class"

    def test_a_measure_with_a_block_ignores_the_overlay(self) -> None:
        """The mockup's band of 50 to 70 EUR/m2, moved from 100 to its 120 mm, prices the facade; the overlay row is not read."""
        facts, result = self._facts(with_cost_block=True)
        assert "holds for 100 mm (assumed, because the price names no thickness" in result.subject_notes["external_insulation"]
        assert [value for path, value, _note in result.approximations if path.endswith("external_insulation_price_in_euro_per_m2")] == [61.45]
        price = EnvelopePrice.chosen(RequestCostBand(50.0, 70.0, "x"), "external_insulation", "package.measures[2]", None, PricedLayer("eps_rigid_board", 120))
        assert price is not None and facts.investment_cost_override_in_euro == price.investment_in_euro(173.0)
        assert facts.stated_provenance["investment_cost_override_in_euro"].origin is ParameterOrigin.REQUEST

    def test_without_a_block_and_without_a_row_the_measure_stays_unpriced(self) -> None:
        """The shipped overlay holds no rows, so the facade without a block is unpriced as before."""
        document = copy.deepcopy(_mockup())
        for measure in document["package"]["measures"]:
            measure.pop("cost", None)
        request = Request.parse(document)
        applied = apply(request, request.measures, Whitelist.load())
        result = EconomicContextBuilder(
            request, applied, _building(facade_area_in_m2=173.0), heating_reference_temperature_in_celsius=MOCKUP_DESIGN_TEMPERATURE_IN_CELSIUS
        ).build()
        assert "external_insulation" in result.unpriced_subjects
