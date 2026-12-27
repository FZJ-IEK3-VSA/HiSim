"""The corrections of the published TABULA table: how the file is read and applied, and what it does to the Spanish rows."""

import copy
from typing import Any, Dict, Tuple

import pandas as pd
import pytest

from hisim import utils
from hisim.components.building import BuildingConfig, BuildingModelParameters
from hisim.components.building.tabula_corrections import TabulaCorrectionError, TabulaCorrections
from hisim.components.building.tabula_derivation import TabulaBuildingDerivation


def published_table() -> pd.DataFrame:
    """Return the TABULA table as published, read as the building model reads it."""
    return pd.read_csv(utils.HISIMPATH["housing"], decimal=",", sep=";", encoding="cp1252", low_memory=False)


def building_of(building_code: str) -> BuildingModelParameters:
    """Return what the building model derives for one row in its reference size, on a design day of 1.2 °C."""
    config = BuildingConfig.for_tabula_code(
        name="Building", building_code=building_code, number_of_apartments=1, absolute_conditioned_floor_area_in_m2=120.0
    )
    config.heating_reference_temperature_in_celsius = 1.2
    return config.model_parameters()


def spanish_code(band: str, variant: str) -> str:
    """Return the code of one Spanish row, e.g. ``ES.ME.SFH.04.Gen.ReEx.001.003`` for ``SFH.04`` and ``003``."""
    return f"ES.ME.{band}.Gen.ReEx.001.{variant}"


#: The 24 Spanish house types.
SPANISH_BANDS: Tuple[str, ...] = tuple(f"{typology}.0{band}" for typology in ("SFH", "TH", "MFH", "AB") for band in range(1, 7))

#: A corrections file with one correction and one remark.
DOCUMENT: Dict[str, Any] = {
    "corrections": [
        {
            "id": "roof",
            "note": "The roof\nis insulated.",
            "reason": "The table forgets it.",
            "source": "The same row.",
            "columns": {"U_Actual_Roof_1": {"XX.01": {"table": 4.17, "corrected": 0.46}}},
        }
    ],
    "remarks": [{"id": "wall", "note": "An unusual wall.", "source": "A brochure.", "rows": ["XX.01", "XX.02"]}],
}


def table_of(roof_u_value: float) -> pd.DataFrame:
    """Return a table of two rows whose first has the given roof U-value, in W/(m2 K)."""
    return pd.DataFrame({"Code_BuildingVariant": ["XX.01", "XX.02"], "U_Actual_Roof_1": [roof_u_value, 1.0]})


@pytest.mark.base
class TestTheFileFormat:
    """What :meth:`TabulaCorrections.from_document` reads and refuses."""

    def test_a_correction_and_a_remark_are_read(self) -> None:
        """The cell carries both values, and each note names its rows on one line."""
        corrections = TabulaCorrections.from_document(DOCUMENT)

        (cell,) = corrections.cells
        assert (cell.building_code, cell.column, cell.table_value, cell.corrected_value) == ("XX.01", "U_Actual_Roof_1", 4.17, 0.46)
        assert corrections.notes_of("XX.01") == ("The roof is insulated.", "An unusual wall.")
        assert corrections.notes_of("XX.02") == ("An unusual wall.",)
        assert not corrections.notes_of("XX.03")

    @pytest.mark.parametrize("key", ["note", "reason", "source", "columns"])
    def test_a_correction_without_one_of_its_parts_is_refused(self, key: str) -> None:
        """A correction nobody can check is no correction."""
        document = copy.deepcopy(DOCUMENT)
        del document["corrections"][0][key]

        with pytest.raises(TabulaCorrectionError, match=f"'roof' of corrections states no {key}"):
            TabulaCorrections.from_document(document)

    def test_a_remark_without_a_source_is_refused(self) -> None:
        """A remark is held to the same rule."""
        document = copy.deepcopy(DOCUMENT)
        document["remarks"][0]["source"] = ""

        with pytest.raises(TabulaCorrectionError, match="'wall' of remarks states no source"):
            TabulaCorrections.from_document(document)

    def test_two_corrections_of_one_cell_are_refused(self) -> None:
        """The file's order must not decide which one counts."""
        document = copy.deepcopy(DOCUMENT)
        document["corrections"].append({**document["corrections"][0], "id": "roof again"})

        with pytest.raises(TabulaCorrectionError, match="two corrections name U_Actual_Roof_1 of XX.01"):
            TabulaCorrections.from_document(document)


@pytest.mark.base
class TestApplyingThem:
    """What :meth:`TabulaCorrections.applied_to` does to a table."""

    def test_only_the_named_cell_changes_and_the_argument_does_not(self) -> None:
        """4.17 becomes 0.46 in the copy; the other row and the table itself stay."""
        table = table_of(4.17)

        corrected = TabulaCorrections.from_document(DOCUMENT).applied_to(table)

        assert corrected["U_Actual_Roof_1"].tolist() == [0.46, 1.0]
        assert table["U_Actual_Roof_1"].tolist() == [4.17, 1.0]

    def test_a_table_with_another_value_is_refused(self) -> None:
        """A new export that fixed the roof itself must not be corrected a second time."""
        with pytest.raises(TabulaCorrectionError, match="states 0.5 in U_Actual_Roof_1 of XX.01, the corrections file expects 4.17"):
            TabulaCorrections.from_document(DOCUMENT).applied_to(table_of(0.5))

    def test_an_unknown_row_or_column_is_refused(self) -> None:
        """A typing error in the file is an error, not a correction without effect."""
        corrections = TabulaCorrections.from_document(DOCUMENT)

        with pytest.raises(TabulaCorrectionError, match="has no U_Actual_Roof_1 of XX.01"):
            corrections.applied_to(table_of(4.17).iloc[1:])
        with pytest.raises(TabulaCorrectionError, match="has no U_Actual_Roof_1 of XX.01"):
            corrections.applied_to(table_of(4.17).rename(columns={"U_Actual_Roof_1": "Roof"}))

    def test_a_row_that_stands_in_the_table_twice_is_refused(self) -> None:
        """Only one of the two would be corrected, and the building model may read the other."""
        with pytest.raises(TabulaCorrectionError, match="has several rows XX.01, so U_Actual_Roof_1 of XX.01 is ambiguous"):
            TabulaCorrections.from_document(DOCUMENT).applied_to(pd.concat([table_of(4.17), table_of(4.17)], ignore_index=True))

    def test_a_text_row_is_corrected_with_a_decimal_comma(self) -> None:
        """The row of the CSV file has ``4,170`` and gets ``0,46``; other rows are copied as they are."""
        corrections = TabulaCorrections.from_document(DOCUMENT)
        row = {"Code_BuildingVariant": "XX.01", "U_Actual_Roof_1": "4,170"}
        other = {"Code_BuildingVariant": "XX.02", "U_Actual_Roof_1": "4,170"}

        assert corrections.applied_to_text_row(row)["U_Actual_Roof_1"] == "0,46"
        assert row["U_Actual_Roof_1"] == "4,170"
        assert corrections.applied_to_text_row(other) == other

    def test_a_text_row_with_another_value_or_without_the_column_is_refused(self) -> None:
        """The same rule as for the whole table."""
        corrections = TabulaCorrections.from_document(DOCUMENT)

        with pytest.raises(TabulaCorrectionError, match="states 0.5 in U_Actual_Roof_1 of XX.01"):
            corrections.applied_to_text_row({"Code_BuildingVariant": "XX.01", "U_Actual_Roof_1": "0,5"})
        with pytest.raises(TabulaCorrectionError, match="has no U_Actual_Roof_1"):
            corrections.applied_to_text_row({"Code_BuildingVariant": "XX.01"})

    @pytest.mark.parametrize("raw, value", [(4, 4.0), (0.46, 0.46), ("0", "0"), ("ES.Window.WindowReplacement.01", "ES.Window.WindowReplacement.01")])
    def test_a_measure_code_stays_text_and_a_number_becomes_a_float(self, raw: Any, value: Any) -> None:
        """``"0"`` is the table's word for no measure, not the number."""
        assert TabulaCorrections.value_of(raw) == value
        assert isinstance(TabulaCorrections.value_of(raw), type(value))

    def test_a_measure_code_is_corrected_in_both_readings(self) -> None:
        """A code is compared and replaced as text, and a table with another code is refused."""
        document = copy.deepcopy(DOCUMENT)
        document["corrections"][0]["columns"] = {"Code_Measure_Floor_1": {"XX.01": {"table": "XX.Window.01", "corrected": "0"}}}
        corrections = TabulaCorrections.from_document(document)
        row = {"Code_BuildingVariant": "XX.01", "Code_Measure_Floor_1": "XX.Window.01"}

        assert corrections.applied_to(pd.DataFrame([row]))["Code_Measure_Floor_1"].tolist() == ["0"]
        assert corrections.applied_to_text_row(row)["Code_Measure_Floor_1"] == "0"
        other = {**row, "Code_Measure_Floor_1": "XX.Window.02"}
        with pytest.raises(TabulaCorrectionError, match="states XX.Window.02 in Code_Measure_Floor_1 of XX.01"):
            corrections.applied_to(pd.DataFrame([other]))
        with pytest.raises(TabulaCorrectionError, match="states XX.Window.02 in Code_Measure_Floor_1 of XX.01"):
            corrections.applied_to_text_row(other)


@pytest.mark.base
class TestTheShippedCorrections:
    """What the shipped file does to the table HiSim ships."""

    def test_no_row_outside_the_spanish_typology_changes(self) -> None:
        """Every cell of every other row reads as published, blank cells included."""
        published = published_table()
        others = ~published["Code_BuildingVariant"].astype(str).str.startswith("ES.ME.")

        pd.testing.assert_frame_equal(
            TabulaBuildingDerivation.read_housing_reference_dataframe()[others], published[others], check_exact=True
        )

    def test_a_spanish_row_differs_in_the_corrected_cells_only(self) -> None:
        """The cells that differ are the file's cells whose two values differ."""
        published = published_table().set_index("Code_BuildingVariant")
        corrected = TabulaBuildingDerivation.read_housing_reference_dataframe().set_index("Code_BuildingVariant")
        differs = (published != corrected) & ~(published.isna() & corrected.isna())

        found = {(code, column) for column in differs.columns for code in differs.index[differs[column]]}
        assert found == {
            (cell.building_code, cell.column) for cell in TabulaCorrections.shipped().cells if cell.corrected_value != cell.table_value
        }

    def test_the_named_insulation_covers_the_whole_roof(self) -> None:
        """Every row that names insulation for the main roof has the roof with that insulation, U_Measure_Roof_1."""
        frame = TabulaBuildingDerivation.read_housing_reference_dataframe()
        insulated = frame[frame["Code_BuildingVariant"].astype(str).str.startswith("ES.ME.") & (frame["Code_Measure_Roof_1"].astype(str) != "0")]

        assert len(insulated) == 40
        assert insulated["U_Actual_Roof_1"].tolist() == insulated["U_Measure_Roof_1"].tolist()

    def test_no_floor_is_insulated_with_a_window(self) -> None:
        """A row whose floor measure is a window measure in the table has none, and the floor of the existing state."""
        frame = TabulaBuildingDerivation.read_housing_reference_dataframe().set_index("Code_BuildingVariant")
        published = published_table().set_index("Code_BuildingVariant")
        rows = published[published["Code_Measure_Floor_1"].astype(str).str.contains("Window")]

        assert len(rows) == 30
        for code in rows.index:
            assert frame.at[code, "Code_Measure_Floor_1"] == "0"
            assert frame.at[code, "U_Actual_Floor_1"] == frame.at[f"{code[:-3]}001", "U_Actual_Floor_1"]

    def test_every_corrected_window_is_that_of_the_state_the_file_names(self) -> None:
        """An advanced row takes the window of the usual state, and ``MFH.05``'s usual row that of the existing state.

        ``MFH.05`` states its solar transmittance only for the window itself, as built and as replaced.
        """
        published = published_table().set_index("Code_BuildingVariant")
        windows = [cell for cell in TabulaCorrections.shipped().cells if cell.column in ("U_Actual_Window_1", "g_gl_n")]
        own_transmittance = {"001": "g_gl_n_Window_1", "002": "g_gl_n_Window_1", "003": "g_gl_n_Measure_Window_1"}

        assert len(windows) == 31
        for cell in windows:
            row, variant = cell.building_code[:-3], cell.building_code[-3:]
            if cell.column == "g_gl_n" and row == spanish_code("MFH.05", ""):
                expected = published.at[cell.building_code, own_transmittance[variant]]
            else:
                expected = published.at[row + {"002": "001", "003": "002"}[variant], cell.column]
            assert cell.corrected_value == expected, cell

    @pytest.mark.parametrize("band", SPANISH_BANDS)
    def test_each_refurbishment_needs_less_heat_than_the_state_before(self, band: str) -> None:
        """All 72 rows load, and the design heating load falls from built to usual to advanced."""
        built, usual, advanced = (building_of(spanish_code(band, variant)).max_thermal_building_demand_in_watt for variant in ("001", "002", "003"))

        assert built > usual > advanced

    def test_the_advanced_window_is_the_usual_one_with_its_measure(self) -> None:
        """Measure code, added resistance and solar transmittance of the window follow its U-value, in all 19 rows."""
        frame = TabulaBuildingDerivation.read_housing_reference_dataframe().set_index("Code_BuildingVariant")
        (rows,) = [entry.building_codes for entry in TabulaCorrections.shipped().notes if entry.identifier == "advanced_window_not_worse_than_the_usual_one"]

        assert len(rows) == 19
        for code in rows:
            for column in ("Code_Measure_Window_1", "R_Measure_Window_1", "g_gl_n_Measure_Window_1", "U_Actual_Window_1"):
                assert frame.at[code, column] == frame.at[f"{code[:-3]}002", column], (code, column)

    def test_the_thickest_outside_insulation_has_the_conductivity_of_the_others(self) -> None:
        """100 mm get 3.23 m2 K/W at the 0.031 W/(m K) of codes ``.01`` and ``.03``, and the wall's U-value follows."""
        frame = TabulaBuildingDerivation.read_housing_reference_dataframe()
        by_code = {number: frame[frame["Code_Measure_Wall_1"] == f"ES.Wall.ExteriorInsulation.{number}"] for number in ("01", "03", "06")}
        thickest = by_code["06"]

        for rows in by_code.values():
            assert (rows["d_Insulation_Measure_Wall_1"] / rows["R_Measure_Wall_1"]).tolist() == pytest.approx([0.031] * len(rows), abs=0.0001)
        assert thickest["R_Measure_Wall_1"].tolist() == [3.23] * 3
        assert thickest["U_Actual_Wall_1"].tolist() == (1 / (1 / thickest["U_Wall_1"] + thickest["R_Measure_Wall_1"])).round(3).tolist()

    def test_a_party_wall_is_no_facade(self) -> None:
        """``AB.01`` as built has the 2.56 W/(m2 K) of its outer wall, not the average with 918 m2 of party wall."""
        facade = building_of(spanish_code("AB.01", "001")).element_values()["wall"]

        assert facade.u_value_in_watt_per_m2_per_kelvin == pytest.approx(2.56)
        assert facade.adjustment_factor == 1.0

    def test_the_windows_stated_by_direction_are_the_total(self) -> None:
        """``MFH.05`` has 153.69 m2 of windows on 747.7 m2 of floor, and its solar transmittance with them."""
        information = building_of(spanish_code("MFH.05", "001"))

        assert information.tabula_facts is not None
        assert information.window_area_in_m2 == pytest.approx(153.69 * 120.0 / 747.7)
        assert sum(information.tabula_facts.scaled_window_areas_in_m2) == pytest.approx(information.window_area_in_m2)
        assert information.window_geometries()[0].glass_solar_transmittance == 0.85

    def test_a_confirmed_zero_thermal_bridge_surcharge_stays_zero(self) -> None:
        """``SFH.06`` keeps the table's 0; a German row whose 0 nobody confirmed still gets HiSim's 0.1 W/(m2 K)."""
        frame = published_table()
        unconfirmed = frame.loc[
            frame["Code_BuildingVariant"].astype(str).str.startswith("DE.N.") & (frame["delta_U_ThermalBridging"] == 0), "Code_BuildingVariant"
        ].iloc[0]

        assert building_of(spanish_code("SFH.06", "001")).thermal_bridging_surcharge_in_watt_per_m2_per_kelvin == 0.0
        assert building_of(unconfirmed).thermal_bridging_surcharge_in_watt_per_m2_per_kelvin == 0.1

    def test_the_report_names_the_corrections_of_the_row(self) -> None:
        """The report's lines after the two of the door are the row's notes; an uncorrected row has none."""
        lines = building_of(spanish_code("SFH.04", "003")).tabula_report_lines

        assert len(lines) == 4
        assert lines[2].startswith("TABULA row: The roof insulation the TABULA row names is applied to the whole main roof")
        assert lines[3].startswith("TABULA row: The advanced refurbishment gets the window of the usual one")
        assert len(building_of("DE.N.SFH.05.Gen.ReEx.001.001").tabula_report_lines) == 2
