"""How the price of an insulation layer grows with its thickness (`hisim/renovisor/insulation_price.py`)."""

from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from hisim.economics.catalog_entries import CostDataError
from hisim.economics.uncertainty import UncertainValue
from hisim.renovisor import insulation_price
from hisim.renovisor.apply import MeasureRegistry
from hisim.renovisor.constants import LayerDefaults
from hisim.renovisor.envelope_cost_overlay import EnvelopeCostOverlay
from hisim.renovisor.insulation_price import InsulationPriceGrowth, PriceGrowth
from hisim.renovisor.request import MaterialTable
from hisim.renovisor.vocabulary import Country

pytestmark = pytest.mark.base


class TestTheGrowth:
    """`PriceGrowth`: a fixed part that stays and an amount per centimetre that grows."""

    GROWTH = PriceGrowth(100.0, 200.0, UncertainValue(best_estimate=4.0, minimum=2.0, maximum=6.0), from_a_price_series=True)

    def test_the_price_at_its_own_thickness_is_the_price(self) -> None:
        """No band is widened where nothing is moved."""
        band = UncertainValue(best_estimate=200.0, minimum=150.0, maximum=260.0)
        assert self.GROWTH.price_at(band, 100.0) == band

    def test_a_thicker_layer_costs_the_extra_centimetres(self) -> None:
        """5 cm more at 4 EUR are 20 EUR on 200; the ends use the lower and the upper amount."""
        factor = self.GROWTH.factor(150.0)
        assert (factor.minimum, factor.best_estimate, factor.maximum) == pytest.approx((1.05, 1.10, 1.15))

    def test_a_thinner_layer_costs_less_and_never_nothing(self) -> None:
        """At 1 cm the fixed part of 160 EUR and one centimetre remain; the band keeps its order."""
        price = self.GROWTH.price_at(UncertainValue(best_estimate=200.0, minimum=150.0, maximum=260.0), 10.0)
        assert price.best_estimate == pytest.approx(164.0)
        assert 0 < price.minimum < price.best_estimate < price.maximum

    def test_an_amount_that_eats_the_whole_price_is_refused(self) -> None:
        """20 EUR per centimetre over 10 cm would leave nothing of 200 EUR for scaffolding and finish."""
        with pytest.raises(CostDataError, match="no fixed part"):
            PriceGrowth(100.0, 200.0, UncertainValue.exact(20.0), from_a_price_series=True)


class TestTheShippedTable:
    """`insulation_price_growth.yaml` as the image ships it."""

    TABLE = InsulationPriceGrowth.shipped()

    def test_every_material_of_every_insulation_measure_has_one_row(self) -> None:
        """The constructor refuses a gap, so no layer is priced without its thickness; a new material fails here."""
        for measure_id in MeasureRegistry.INSULATION:
            for material_id in MaterialTable.ids_for(measure_id):
                assert material_id in self.TABLE.row_for(measure_id, material_id).material_ids

    def test_an_estimated_amount_says_so(self) -> None:
        """A row without a price series is one agent's judgement, and its basis says that no second estimate exists."""
        for row in self.TABLE.rows:
            assert row.from_a_price_series != row.basis.startswith("One agent's estimate, no second one yet."), row
            assert (row.statement.evidence_class.value == "derived") == row.from_a_price_series, row

    def test_a_thicker_layer_costs_more_in_every_row_of_the_overlay(self) -> None:
        """The bug this module fixes: doubling the thickness was free for every measure in every country."""
        layers = [row for row in EnvelopeCostOverlay.shipped().rows if row.reference_thickness_in_mm is not None]
        assert len(layers) == 138
        for row in layers:
            for material_id in row.material_ids or ():
                assert row.growth(material_id).factor(2.0 * float(row.reference_thickness_in_mm or 0.0)).minimum > 1.0, row.key

    def test_a_fixed_part_is_the_dutch_price_less_the_insulation(self) -> None:
        """The fixed parts are computed from the Dutch rows of the overlay, so a price or a thickness changed in one file alone fails here."""
        gross = 1.0 + self.TABLE.vat_rate_by_country[Country.NL]
        rows = [row for row in EnvelopeCostOverlay.shipped().rows if row.country is Country.NL and row.reference_thickness_in_mm is not None]
        assert {(row.measure_id, material_id) for row in rows for material_id in row.material_ids or ()} == {
            (row.measure_id, material_id) for row in self.TABLE.rows for material_id in row.material_ids
        }
        for row in rows:
            for material_id in row.material_ids or ():
                growth = self.TABLE.row_for(row.measure_id, material_id)
                insulation = growth.amount_per_cm_in_euro_per_m2.best_estimate * float(row.reference_thickness_in_mm or 0.0) / 10.0
                expected = row.price_in_euro_per_m2.best_estimate / gross - insulation
                assert growth.fixed_in_euro_per_m2 == pytest.approx(expected, abs=0.06), (row.key, material_id)

    def test_the_growth_says_whether_a_price_series_gives_its_amount(self) -> None:
        """EPS on a facade has a series, hemp there is an estimate; a price of the overlay and one of the request both say so."""
        for material_id, from_a_series in (("eps_rigid_board", True), ("hemp_semi_flexible_mats", False)):
            of_row = self.TABLE.of_row_price(Country.NL, "external_insulation", material_id, 262.0, 120.0)
            of_request = self.TABLE.of_stated_price("external_insulation", material_id, 60.0, 100.0)
            assert (of_row.from_a_price_series, of_request.from_a_price_series) == (from_a_series, from_a_series)

    def test_a_price_of_the_overlay_grows_by_an_amount_with_vat(self) -> None:
        """EPS on a Dutch facade: 2.55 EUR/m2 per cm and 21 % VAT, so 12 cm more add 37 EUR."""
        growth = self.TABLE.of_row_price(Country.NL, "external_insulation", "eps_rigid_board", 262.0, 120.0)
        assert growth.price_at(UncertainValue.exact(262.0), 240.0).best_estimate == pytest.approx(262.0 + 12 * 2.55 * 1.21)

    def test_an_irish_price_grows_with_thirteen_and_a_half_percent_vat(self) -> None:
        """EPS on an Irish facade: 2.55 EUR/m2 per cm and 13.5 % VAT, so 4 cm more add 12 EUR."""
        growth = self.TABLE.of_row_price(Country.IE, "external_insulation", "eps_rigid_board", 200.0, 100.0)
        assert growth.price_at(UncertainValue.exact(200.0), 140.0).best_estimate == pytest.approx(200.0 + 4 * 2.55 * 1.135)

    def test_a_spanish_price_grows_with_ten_percent_vat(self) -> None:
        """EPS on a Spanish facade: 2.55 EUR/m2 per cm and 10 % VAT, so 4 cm more add 11 EUR."""
        growth = self.TABLE.of_row_price(Country.ES, "external_insulation", "eps_rigid_board", 152.0, 80.0)
        assert growth.price_at(UncertainValue.exact(152.0), 120.0).best_estimate == pytest.approx(152.0 + 4 * 2.55 * 1.10)

    def test_a_country_without_a_vat_rate_is_refused(self) -> None:
        """Every country has a rate today, so one is taken away."""
        table = InsulationPriceGrowth({Country.NL: 0.21}, self.TABLE.rows)
        with pytest.raises(CostDataError, match="no VAT rate for ES"):
            table.of_row_price(Country.ES, "external_insulation", "eps_rigid_board", 262.0, 120.0)

    def test_a_stated_price_grows_by_the_share_of_the_job_that_grows(self) -> None:
        """A price far below a whole job keeps a positive fixed part: 11.5 EUR/m2 for a cavity of 10 cm is 6.9 at 5 cm."""
        growth = self.TABLE.of_stated_price("cavity_wall_insulation", "stone_wool", 11.5, 100.0)
        row = self.TABLE.row_for("cavity_wall_insulation", "stone_wool")
        expected = 11.5 * (row.fixed_in_euro_per_m2 + 1.8 * 5) / (row.fixed_in_euro_per_m2 + 1.8 * 10)
        assert growth.price_at(UncertainValue.exact(11.5), 50.0).best_estimate == pytest.approx(expected)

    def test_a_stated_price_grows_for_every_measure_from_its_usual_thickness(self) -> None:
        """The split of each amount leaves a fixed part, whatever the measure's usual thickness is."""
        for row in self.TABLE.rows:
            for material_id in row.material_ids:
                growth = self.TABLE.of_stated_price(row.measure_id, material_id, 50.0, LayerDefaults.thickness_of(row.measure_id))
                assert growth.factor(10.0).minimum > 0.0 and growth.factor(400.0).minimum > 1.0, (row.measure_id, material_id)


class TestTheLoader:
    """`InsulationPriceGrowth.load` refuses a file that would leave a layer without its growth."""

    @staticmethod
    def raw() -> Dict[str, Any]:
        """The shipped file's content."""
        with open(Path(insulation_price.__file__).with_name(InsulationPriceGrowth.FILENAME), encoding="utf-8") as handle:
            content: Dict[str, Any] = yaml.safe_load(handle)
        return content

    def refused(self, tmp_path: Path, content: Any, message: str) -> None:
        """Write the content and expect the loader's refusal."""
        path = tmp_path / InsulationPriceGrowth.FILENAME
        path.write_text(yaml.safe_dump(content), encoding="utf-8")
        with pytest.raises(CostDataError, match=message):
            InsulationPriceGrowth.load(path)

    def test_a_missing_and_a_doubled_material_are_refused(self, tmp_path: Path) -> None:
        """Every material needs exactly one row."""
        content = self.raw()
        self.refused(tmp_path, {**content, "rows": content["rows"][1:]}, "exactly once")
        self.refused(tmp_path, {**content, "rows": content["rows"] + content["rows"][:1]}, "exactly once")

    @pytest.mark.parametrize(
        "change, message",
        [
            ({"basis": " "}, "which figures"),
            ({"fixed_in_euro_per_m2": 0}, "must be positive"),
            ({"amount_per_cm_in_euro_per_m2": {"min": 0, "best_estimate": 1, "max": 2}}, "must be positive"),
            ({"amount_per_cm_in_euro_per_m2": {"min": 3, "best_estimate": 1, "max": 2}}, "insulation_price_growth"),
            ({"unknown": 1}, "exactly"),
        ],
    )
    def test_an_invalid_row_is_refused(self, tmp_path: Path, change: Dict[str, Any], message: str) -> None:
        """Each check of a row names what is wrong."""
        content = self.raw()
        content["rows"][0].update(change)
        self.refused(tmp_path, content, message)

    def test_a_file_with_other_keys_is_refused(self, tmp_path: Path) -> None:
        """The VAT rates and the rows stand side by side."""
        self.refused(tmp_path, [1], "mapping of exactly")
