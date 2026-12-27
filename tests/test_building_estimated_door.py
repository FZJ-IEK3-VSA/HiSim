"""TABULA's estimated door for a row without a reference door area (hisim-component-physics-4g9.1 review).

Many TABULA rows state no door: ``A_Door_1`` is 0 on 241 national generic-example rows (every
Danish and Norwegian one, several Irish, Belgian, French and Slovenian bands) and on many
regional rows. The zero-area guard kept such a building from dividing by zero, but left it
without a door. Every one of those rows carries TABULA's own estimate, ``A_Estim_Door``, and
``BuildingModelParameters`` uses it as the reference door area now, scaled like every other element
area. Its U-value is the row's ``U_Actual_Door_1`` when that is positive, else the mean door
U-value of the country's national rows of the same refurbishment variant that state a door (an
unrefurbished house must not get a partly refurbished door), else that mean over all their
variants, else a named default of 3.0 W/(m2 K) (TABULA's Irish door construction
``IE.Door.ReEx.01.01``; to be reviewed). The Building's report
says which of these the door came from.

A row that states a door area and a positive ``U_Actual_Door_1`` is untouched: its area and its
pinned ``(u * area) / area`` U-value are bit-identical to before, which the characterization
golden holds for every such code. The 55 selectable generic-example rows that state a door area
but leave ``U_Actual_Door_1`` at 0 (every Dutch usual-refurbishment row, among others) take the
row's own ``U_Door_1`` when that is positive, and the same estimate as a doorless row otherwise,
so every door with an area conducts heat (hisim-component-physics-4g9.133).
"""

from typing import Optional, Tuple

import pandas as pd
import pytest

from hisim.components.building import BuildingConfig, BuildingModelParameters
from hisim.components.building.tabula_derivation import TabulaBuildingDerivation
from hisim.config import ComponentID
from hisim.renovisor.tabula import TabulaIndex

#: An Irish terraced house with no door area and no door U-value in its row.
IRISH_ROW_WITHOUT_A_DOOR = "IE.N.TH.04.Gen.ReEx.001.001"
#: Its ``A_Estim_Door`` [m2] and ``A_C_Ref`` [m2].
IRISH_ESTIMATED_DOOR_AREA_IN_M2 = 2.7
IRISH_REFERENCE_FLOOR_AREA_IN_M2 = 120.0

#: A Danish house: Denmark states no door on any national row, so the default applies.
DANISH_ROW_WITHOUT_A_DOOR = "DK.N.SFH.01.Gen.ReEx.001.001"
DANISH_ESTIMATED_DOOR_AREA_IN_M2 = 2.8

#: A Belgian block with no door area but a door U-value of its own (4.0 W/(m2 K)).
BELGIAN_ROW_WITHOUT_A_DOOR_AREA = "BE.N.AB.02.Gen.ReEx.001.001"
BELGIAN_ESTIMATED_DOOR_AREA_IN_M2 = 10.3
BELGIAN_ROW_DOOR_U_VALUE = 4.0

#: An ordinary German single-family home with a door of its own: 2.1 m2 at 3.0 W/(m2 K).
GERMAN_ROW_WITH_A_DOOR = "DE.N.SFH.05.Gen.ReEx.001.001"

#: A Dutch usual-refurbishment row with a door area of 1.9 m2, an unrefurbished door U-value
#: of 3.5 W/(m2 K) and no refurbished one (``U_Actual_Door_1`` is 0).
DUTCH_ROW_WITHOUT_A_REFURBISHED_DOOR_U_VALUE = "NL.N.SFH.03.Gen.ReEx.001.002"
DUTCH_UNREFURBISHED_DOOR_U_VALUE = 3.5
DUTCH_DOOR_U_VALUE_ORIGIN = "TABULA row, U_Door_1, because U_Actual_Door_1 is 0 and the row states no door measure"
#: Its existing-state row, whose refurbished door U-value is stated as 3.5 W/(m2 K).
DUTCH_ROW_WITH_A_REFURBISHED_DOOR_U_VALUE = "NL.N.SFH.03.Gen.ReEx.001.001"

#: Rows with a door area but neither a refurbished nor an unrefurbished door U-value of their own.
FRENCH_ROW_WITHOUT_ANY_DOOR_U_VALUE = "FR.N.AB.08.Gen.ReEx.001.001"
AUSTRIAN_ROW_WITHOUT_ANY_DOOR_U_VALUE = "AT.N.SFH.03.Gen.ReEx.001.001"

#: The number of selectable generic-example rows that state a door area but no refurbished U-value.
ROWS_WITHOUT_A_REFURBISHED_DOOR_U_VALUE_COUNT = 55


def _minimal_config(
    building_code: str, absolute_conditioned_floor_area_in_m2: Optional[float] = None
) -> BuildingConfig:
    """The minimal config of the characterization harness, for one building code."""
    return BuildingConfig(
        component_id=ComponentID(name="Building"),
        building_code=building_code,
        building_heat_capacity_class="medium",
        initial_internal_temperature_in_celsius=22.0,
        heating_reference_temperature_in_celsius=-7.0,
        absolute_conditioned_floor_area_in_m2=absolute_conditioned_floor_area_in_m2,
        total_base_area_in_m2=None,
        number_of_apartments=None,
        max_thermal_building_demand_in_watt=None,
        floor_u_value_in_watt_per_m2_per_kelvin=None,
        floor_area_in_m2=None,
        facade_u_value_in_watt_per_m2_per_kelvin=None,
        facade_area_in_m2=None,
        roof_u_value_in_watt_per_m2_per_kelvin=None,
        roof_area_in_m2=None,
        window_u_value_in_watt_per_m2_per_kelvin=None,
        window_area_in_m2=None,
        door_u_value_in_watt_per_m2_per_kelvin=None,
        door_area_in_m2=None,
        enable_opening_windows=False,
    )


def _generic_example_rows_without_a_refurbished_door_u_value() -> pd.DataFrame:
    """Return the selectable generic-example rows that state a door area but a refurbished door U-value of 0."""
    frame = TabulaBuildingDerivation.read_housing_reference_dataframe()
    generic_examples = frame.loc[frame["Code_BuildingVariant"].isin(TabulaIndex.codes())]
    door_area_column = TabulaBuildingDerivation.DOOR_ELEMENT.area_columns[0]
    door_u_value_column = TabulaBuildingDerivation.DOOR_ELEMENT.u_value_columns[0]
    return generic_examples.loc[(generic_examples[door_area_column] > 0) & (generic_examples[door_u_value_column] == 0)]


def _estimated_door_u_value_and_origin(building_code: str) -> Tuple[float, str]:
    """Return the TABULA building derivation's estimated door U-value [W/(m2 K)] for a row that states none, and its origin."""
    derivation = TabulaBuildingDerivation(_minimal_config(building_code))
    return derivation._door_u_value_and_origin_the_row_does_not_state(  # pylint: disable=protected-access  # the private estimate is the value under test
        "U_Actual_Door_1"
    )


@pytest.mark.base
class TestTheEstimatedDoorArea:
    """A row without ``A_Door_1`` gets ``A_Estim_Door``, scaled like every other element area."""

    def test_the_irish_row_gets_tabulas_estimated_door(self) -> None:
        """The row's own estimate, unscaled at the reference floor area."""
        information = BuildingModelParameters(config=_minimal_config(IRISH_ROW_WITHOUT_A_DOOR))

        assert float(information.buildingdata_ref["A_Door_1"].values[0]) == 0.0, "the row states no door"
        assert information.door_area_in_m2 == IRISH_ESTIMATED_DOOR_AREA_IN_M2
        assert information.heat_conductance_door_in_watt_per_kelvin > 0.0

    def test_the_estimate_scales_with_the_conditioned_floor_area(self) -> None:
        """Twice the reference floor area, twice the estimated door."""
        information = BuildingModelParameters(
            config=_minimal_config(
                IRISH_ROW_WITHOUT_A_DOOR, absolute_conditioned_floor_area_in_m2=2 * IRISH_REFERENCE_FLOOR_AREA_IN_M2
            )
        )

        assert information.door_area_in_m2 == pytest.approx(2 * IRISH_ESTIMATED_DOOR_AREA_IN_M2)

    def test_a_configured_door_area_still_wins(self) -> None:
        """The estimate stands in for the row's reference area, never for the config's."""
        config = _minimal_config(IRISH_ROW_WITHOUT_A_DOOR)
        config.door_area_in_m2 = 4.0
        information = BuildingModelParameters(config=config)

        assert information.door_area_in_m2 == 4.0
        assert information.door_u_value_in_watt_per_m2_per_kelvin == pytest.approx(2.87, abs=0.005)


@pytest.mark.base
class TestTheEstimatedDoorsUValue:
    """The row's U-value, else the national mean of its country, else the reviewed-later default."""

    def test_the_rows_own_u_value_is_used_when_it_states_one(self) -> None:
        """The Belgian row lists 4.0 W/(m2 K) for a door it gives no area to."""
        information = BuildingModelParameters(config=_minimal_config(BELGIAN_ROW_WITHOUT_A_DOOR_AREA))

        assert information.door_area_in_m2 == BELGIAN_ESTIMATED_DOOR_AREA_IN_M2
        assert information.door_u_value_in_watt_per_m2_per_kelvin == BELGIAN_ROW_DOOR_U_VALUE

    def test_an_irish_row_without_one_gets_the_irish_mean_of_its_variant(self) -> None:
        """No door U-value in the row: the mean over the Irish ``001`` rows that state a door.

        The existing state's doors average 2.87 W/(m2 K); every variant together, refurbished ones
        included, would give the unrefurbished house a better door of 2.28 W/(m2 K).
        """
        information = BuildingModelParameters(config=_minimal_config(IRISH_ROW_WITHOUT_A_DOOR))

        irish_existing_state_mean = TabulaBuildingDerivation.national_mean_door_u_values()[("IE", "001")]
        assert irish_existing_state_mean == pytest.approx(2.87, abs=0.005)
        assert information.door_u_value_in_watt_per_m2_per_kelvin == irish_existing_state_mean

    def test_a_variant_without_a_door_in_its_country_falls_back_to_all_variants(self) -> None:
        """Variant ``099`` states no Irish door, so the mean over every Irish variant is used.

        No real doorless row needs this fallback today, so the Irish row runs through the
        derivation's pipeline steps under a code of that variant, on an instance built without
        ``__init__`` -- no monkeypatching of the shared TABULA cache.
        """
        frame = TabulaBuildingDerivation.read_housing_reference_dataframe()
        row: pd.DataFrame = frame.loc[frame["Code_BuildingVariant"] == IRISH_ROW_WITHOUT_A_DOOR].copy()
        derivation = TabulaBuildingDerivation.__new__(TabulaBuildingDerivation)
        derivation.buildingconfig = _minimal_config("IE.N.TH.04.Gen.ReEx.001.099")
        derivation.buildingcode = "IE.N.TH.04.Gen.ReEx.001.099"
        derivation.buildingdata_ref = row
        derivation.get_building_area_parameters()
        derivation.get_building_heat_transfer_parameters()

        means = TabulaBuildingDerivation.national_mean_door_u_values()
        assert ("IE", "099") not in means
        assert derivation.door_u_value_in_watt_per_m2_per_kelvin == means[("IE", None)]
        assert means[("IE", None)] == pytest.approx(2.28, abs=0.005)
        assert "of all variants" in derivation.door_u_value_origin
        assert "none of variant 099 states one" in derivation.door_u_value_origin

    def test_a_danish_row_gets_the_default(self) -> None:
        """Denmark states no door anywhere, so the named default of 3.0 W/(m2 K) applies."""
        information = BuildingModelParameters(config=_minimal_config(DANISH_ROW_WITHOUT_A_DOOR))

        assert information.door_area_in_m2 == DANISH_ESTIMATED_DOOR_AREA_IN_M2
        assert information.door_u_value_in_watt_per_m2_per_kelvin == 3.0
        assert TabulaBuildingDerivation.DEFAULT_ESTIMATED_DOOR_U_VALUE_IN_WATT_PER_M2_PER_KELVIN == 3.0

    def test_a_configured_door_u_value_still_wins(self) -> None:
        """A U-value from the config is used as it stands, over the estimated door's area."""
        config = _minimal_config(DANISH_ROW_WITHOUT_A_DOOR)
        config.door_u_value_in_watt_per_m2_per_kelvin = 1.4
        information = BuildingModelParameters(config=config)

        assert information.door_area_in_m2 == DANISH_ESTIMATED_DOOR_AREA_IN_M2
        assert information.door_u_value_in_watt_per_m2_per_kelvin == 1.4

    @pytest.mark.parametrize(
        "country, variant, mean_u_value",
        [
            ("IE", "001", 2.87),
            ("FR", "001", 3.05),
            ("SI", "001", 2.08),
            ("BE", None, 3.34),
            ("FR", None, 2.2),
            ("IE", None, 2.28),
            ("NO", None, 3.5),
            ("SI", None, 1.57),
        ],
    )
    def test_the_national_means_of_the_countries_with_doorless_rows(
        self, country: str, variant: Optional[str], mean_u_value: float
    ) -> None:
        """Per variant, and over every variant (``None``), of the national rows that state a door."""
        means = TabulaBuildingDerivation.national_mean_door_u_values()
        assert means[(country, variant)] == pytest.approx(mean_u_value, abs=0.01)

    def test_denmark_has_no_national_mean(self) -> None:
        """No Danish national row states a door, so Denmark falls through to the default."""
        means = TabulaBuildingDerivation.national_mean_door_u_values()
        assert not [key for key in means if key[0] == "DK"]


@pytest.mark.base
class TestTheReportSaysWhereTheDoorCameFrom:
    """The Building's report lines name the estimate and the U-value's origin."""

    def test_an_estimated_door_with_a_national_mean(self) -> None:
        """Area from ``A_Estim_Door``, U-value from the Irish national rows."""
        information = BuildingModelParameters(config=_minimal_config(IRISH_ROW_WITHOUT_A_DOOR))
        area_line, u_value_line = information.door_report_lines

        assert area_line.startswith("Door Area [m2]: 2.70 ")
        assert "A_Estim_Door" in area_line
        assert u_value_line.startswith("Door U-Value [W/m2K]: 2.87 ")
        assert "IE national TABULA rows of variant 001" in u_value_line

    def test_an_estimated_door_with_the_default(self) -> None:
        """The default says it is one, and that it is to be reviewed."""
        _, u_value_line = BuildingModelParameters(config=_minimal_config(DANISH_ROW_WITHOUT_A_DOOR)).door_report_lines

        assert "default, to be reviewed" in u_value_line
        assert "IE.Door.ReEx.01.01" in u_value_line

    def test_an_estimated_door_with_the_rows_u_value(self) -> None:
        """The row's own U-value is named as the row's."""
        information = BuildingModelParameters(config=_minimal_config(BELGIAN_ROW_WITHOUT_A_DOOR_AREA))
        _, u_value_line = information.door_report_lines

        assert "TABULA row, U_Actual_Door_1, although the row states no door area" in u_value_line

    def test_a_row_with_a_door(self) -> None:
        """The ordinary case says nothing about estimates."""
        area_line, u_value_line = BuildingModelParameters(config=_minimal_config(GERMAN_ROW_WITH_A_DOOR)).door_report_lines

        assert area_line == "Door Area [m2]: 2.10 (TABULA reference door area A_Door_1)"
        assert u_value_line == "Door U-Value [W/m2K]: 3.00 (TABULA row, U_Actual_Door_1)"


@pytest.mark.base
class TestARowWithADoorIsUnchanged:
    """``A_Door_1 > 0``: the reference door and the pinned round trip, exactly as before."""

    def test_the_german_rows_door_is_its_own(self) -> None:
        """Area ``A_Door_1`` and U-value ``(u * area) / area``, bit for bit."""
        information = BuildingModelParameters(config=_minimal_config(GERMAN_ROW_WITH_A_DOOR))

        row = information.buildingdata_ref
        door_area = float(row["A_Door_1"].values[0])
        door_u_value = float(row["U_Actual_Door_1"].values[0])
        assert (door_area, door_u_value) == (2.1, 3.0), "the test row is an ordinary one"
        assert information.door_area_in_m2 == door_area
        assert information.door_u_value_in_watt_per_m2_per_kelvin == (door_u_value * door_area) / door_area


@pytest.mark.base
class TestADoorAreaWithoutARefurbishedUValue:
    """A row that leaves ``U_Actual_Door_1`` at 0 gets ``U_Door_1`` or the estimated U-value."""

    def test_the_dutch_usual_refurbishment_takes_its_own_u_door_1(self) -> None:
        """The Dutch row used to run with a door of 0 W/(m2 K); its own 3.5 W/(m2 K) is named as the origin."""
        information = BuildingModelParameters(config=_minimal_config(DUTCH_ROW_WITHOUT_A_REFURBISHED_DOOR_U_VALUE))

        assert information.door_area_in_m2 == 1.9
        assert information.door_u_value_in_watt_per_m2_per_kelvin == DUTCH_UNREFURBISHED_DOOR_U_VALUE
        assert information.heat_conductance_door_in_watt_per_kelvin == 1.9 * DUTCH_UNREFURBISHED_DOOR_U_VALUE
        assert information.door_report_lines[1] == f"Door U-Value [W/m2K]: 3.50 ({DUTCH_DOOR_U_VALUE_ORIGIN})"

    @pytest.mark.parametrize("building_code", [FRENCH_ROW_WITHOUT_ANY_DOOR_U_VALUE, AUSTRIAN_ROW_WITHOUT_ANY_DOOR_U_VALUE])
    def test_a_row_without_any_door_u_value_of_its_own_takes_the_estimate(self, building_code: str) -> None:
        """The French and Austrian rows have no U_Door_1 either, so the national mean stands in."""
        information = BuildingModelParameters(config=_minimal_config(building_code))
        expected_u_value, expected_origin = _estimated_door_u_value_and_origin(building_code)

        assert float(information.buildingdata_ref["U_Door_1"].values[0]) == 0.0, "the row states no U_Door_1"
        assert expected_u_value > 0
        assert information.door_u_value_in_watt_per_m2_per_kelvin == expected_u_value
        assert information.door_report_lines[1].endswith(f"({expected_origin})")

    def test_every_generic_example_row_with_the_defect_has_a_conducting_door(self) -> None:
        """None of the 55 selectable rows with a door area may keep a door U-value of 0.

        The TABULA building derivation decides the door, so it is asked here: one of the rows,
        ``AT.N.AB.05.Gen.ReEx.001.001``, has H_tr,op = 0 and is refused by the model parameters (R7).
        """
        rows = _generic_example_rows_without_a_refurbished_door_u_value()

        assert len(rows) == ROWS_WITHOUT_A_REFURBISHED_DOOR_U_VALUE_COUNT
        for building_code in rows["Code_BuildingVariant"]:
            derivation = TabulaBuildingDerivation(_minimal_config(building_code))

            assert derivation.door_area_in_m2 > 0, building_code
            assert derivation.door_u_value_in_watt_per_m2_per_kelvin > 0, building_code

    @pytest.mark.parametrize("building_code", [DUTCH_ROW_WITH_A_REFURBISHED_DOOR_U_VALUE, GERMAN_ROW_WITH_A_DOOR])
    def test_a_row_with_a_positive_u_actual_door_1_is_unchanged(self, building_code: str) -> None:
        """The pinned ``(u * area) / area`` round trip and its origin survive the new fallback."""
        information = BuildingModelParameters(config=_minimal_config(building_code))

        row = information.buildingdata_ref
        door_area_in_m2 = float(row["A_Door_1"].values[0])
        door_u_value = float(row["U_Actual_Door_1"].values[0])
        assert door_area_in_m2 > 0 and door_u_value > 0, "the test row is an ordinary one"
        assert information.door_u_value_in_watt_per_m2_per_kelvin == (door_u_value * door_area_in_m2) / door_area_in_m2
        assert information.door_report_lines[1].endswith("(TABULA row, U_Actual_Door_1)")

    @pytest.mark.parametrize("configured_u_value", [0.0, 1.4])
    def test_a_configured_door_u_value_is_returned_unchanged(self, configured_u_value: float) -> None:
        """A configured U-value, including a configured 0, wins over both new fallbacks."""
        config = _minimal_config(DUTCH_ROW_WITHOUT_A_REFURBISHED_DOOR_U_VALUE)
        config.door_u_value_in_watt_per_m2_per_kelvin = configured_u_value

        information = BuildingModelParameters(config=config)

        assert information.door_u_value_in_watt_per_m2_per_kelvin == configured_u_value
        assert information.door_report_lines[1].endswith("(configured)")
