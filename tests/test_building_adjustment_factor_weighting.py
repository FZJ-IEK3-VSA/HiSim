"""The envelope adjustment factor is weighted over each element's sub-elements (hisim-6id7).

A TABULA wall, floor or roof consists of up to three sub-elements, each with its own
reference area ``A_i``, actual U-value ``U_i`` and transmission adjustment factor ``b_i``.
The element's adjustment factor used to be the largest ``b_i`` over all columns -- including
zero-area columns -- so a wall to an unheated space with ``b < 1`` was counted as an outside
wall and overstated its heat loss. The factor is now
``sum_i(U_i * A_i * b_i) / sum_i(U_i * A_i)`` over the sub-elements with ``A_i > 0``, so the
element's conductance equals the sum of its sub-elements' conductances. Rows whose
positive-area sub-elements share one ``b`` stay bit-identical.
"""

import dataclasses
from types import SimpleNamespace
from typing import Optional, Sequence, Tuple, cast

import pandas as pd
import pytest

from hisim.components.building import BuildingConfig, BuildingModelParameters
from hisim.components.building.tabula_derivation import TabulaBuildingDerivation
from hisim.config import ComponentID
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.report import MappingReport
from hisim.renovisor.roles import ComposedRoleTable
from hisim.renovisor.tabula import ArchetypeEnvelope
from hisim.renovisor.translate import _element, _TranslationState
from hisim.renovisor.vocabulary import ReportStatus, ThermalElement

#: The default German single-family home: its wall has an 8.7 m2 sub-element to an unheated
#: space (b = 0) beside the 141.2 m2 outside wall (b = 1).
GERMAN_HOME_CODE = "DE.N.SFH.05.Gen.ReEx.001.002"

#: An Austrian single-family home whose floor mixes a 1.0-factor sub-area with a 0.5-factor one.
AUSTRIAN_HOME_CODE = "AT.N.SFH.01.Gen.ReEx.001.001"

#: An Irish single-family home whose floor's only positive-area sub-element has b = 0.5.
IRISH_HOME_CODE = "IE.N.SFH.05.Gen.ReEx.001.001"


def _minimal_config(
    building_code: str, absolute_conditioned_floor_area_in_m2: Optional[float] = None
) -> BuildingConfig:
    """The characterization harness's minimal config: every optional field left to TABULA."""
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


def _row_for_code(building_code: str) -> pd.DataFrame:
    """Return the TABULA row of one building code as a one-row frame."""
    frame = TabulaBuildingDerivation.read_housing_reference_dataframe()
    row: pd.DataFrame = frame.loc[frame["Code_BuildingVariant"] == building_code].copy()
    assert len(row) == 1, building_code
    return row


def _sub_elements(row: pd.DataFrame, element: str) -> Sequence[Tuple[float, float, float]]:
    """Return ``(U_i, A_i, b_i)`` for the element's sub-elements, in TABULA column order."""
    sub_element_count = 3 if element == "Wall" else 2
    return [
        (
            float(row[f"U_Actual_{element}_{index}"].values[0]),
            float(row[f"A_{element}_{index}"].values[0]),
            float(row[f"b_Transmission_{element}_{index}"].values[0]),
        )
        for index in range(1, sub_element_count + 1)
    ]


def _weighted_factor(sub_elements: Sequence[Tuple[float, float, float]]) -> float:
    """Return ``sum(U_i * A_i * b_i) / sum(U_i * A_i)`` over the positive-area sub-elements."""
    positive = [(u, a, b) for u, a, b in sub_elements if a > 0]
    assert positive, sub_elements
    numerator = 0.0
    denominator = 0.0
    for u_value, area, adjustment_factor in positive:
        numerator += u_value * area * adjustment_factor
        denominator += u_value * area
    return numerator / denominator


def _information_for_synthetic_row(row: pd.DataFrame, building_code: str) -> BuildingModelParameters:
    """Derive a synthetic row and compute its envelope conductances without monkeypatching TABULA."""
    derivation = TabulaBuildingDerivation.__new__(TabulaBuildingDerivation)
    derivation.buildingconfig = _minimal_config(building_code)
    derivation.buildingdata_ref = row
    derivation.buildingcode = building_code
    derivation.get_building_area_parameters()
    derivation.get_building_heat_transfer_parameters()
    derivation.get_constants()
    derivation.description = derivation.building_description()
    information = BuildingModelParameters.__new__(BuildingModelParameters)
    information.description = derivation.description
    information._take_the_tabula_facts(derivation)  # pylint: disable=protected-access
    information.set_envelope_conductances()
    return information


@pytest.mark.base
def test_wall_adjustment_factor_is_u_area_weighted_and_conductance_matches_sub_elements() -> None:
    """DE.N.SFH.05's wall mixes b=1 and b=0; its factor is weighted and its conductance equals the sub-element sum."""
    information = BuildingModelParameters(_minimal_config(GERMAN_HOME_CODE))
    row = _row_for_code(GERMAN_HOME_CODE)
    wall_sub_elements = _sub_elements(row, "Wall")
    positive_wall_sub_elements = [(u, a, b) for u, a, b in wall_sub_elements if a > 0]
    assert len(positive_wall_sub_elements) == 2
    assert {b for _, _, b in positive_wall_sub_elements} == {1.0, 0.0}

    expected_factor = _weighted_factor(wall_sub_elements)
    assert expected_factor == pytest.approx(0.9468932965360708)
    assert information.facade_adjustment_factor_from_tabula == pytest.approx(expected_factor)
    assert information.element_values()["wall"].adjustment_factor == pytest.approx(expected_factor)
    assert information.facade_adjustment_factor_from_tabula != 1.0

    scaling_factor = information.scaling_factor_according_to_conditioned_living_area
    expected_conductance = sum(
        u_value * (area * scaling_factor) * adjustment_factor
        for u_value, area, adjustment_factor in positive_wall_sub_elements
    )
    assert information.heat_conductance_facade_in_watt_per_kelvin == pytest.approx(expected_conductance)
    assert (
        information.facade_u_value_in_watt_per_m2_per_kelvin
        * information.facade_area_in_m2
        * information.facade_adjustment_factor_from_tabula
        == pytest.approx(expected_conductance)
    )


@pytest.mark.base
def test_floor_adjustment_factor_is_u_area_weighted_at_nsfh01() -> None:
    """AT.N.SFH.01's floor has b=1 and b=0.5 sub-areas; the weighted factor is about 0.585, not 1.0."""
    information = BuildingModelParameters(_minimal_config(AUSTRIAN_HOME_CODE))
    floor_sub_elements = _sub_elements(_row_for_code(AUSTRIAN_HOME_CODE), "Floor")
    assert len([sub_element for sub_element in floor_sub_elements if sub_element[1] > 0]) == 2

    expected_factor = _weighted_factor(floor_sub_elements)
    assert expected_factor == pytest.approx(0.5850545802677629)
    assert information.floor_adjustment_factor_from_tabula == pytest.approx(expected_factor)
    assert information.element_values()["floor"].adjustment_factor == pytest.approx(expected_factor)
    assert information.floor_adjustment_factor_from_tabula != 1.0

    expected_conductance = sum(
        u_value * (area * information.scaling_factor_according_to_conditioned_living_area) * adjustment_factor
        for u_value, area, adjustment_factor in floor_sub_elements
        if area > 0
    )
    assert information.heat_conductance_floor_in_watt_per_kelvin == pytest.approx(expected_conductance)


@pytest.mark.base
@pytest.mark.parametrize(
    "building_code, element, expected_factor, expected_conductance_in_watt_per_kelvin",
    [
        (GERMAN_HOME_CODE, "floor", 0.5, 18.006899999999998),
        (GERMAN_HOME_CODE, "roof", 1.0, 69.249),
        (IRISH_HOME_CODE, "floor", 0.5, 86.25),
    ],
)
def test_single_b_among_positive_area_sub_elements_is_bit_identical(
    building_code: str,
    element: str,
    expected_factor: float,
    expected_conductance_in_watt_per_kelvin: float,
) -> None:
    """A row whose positive-area sub-elements share one b keeps main's factor and conductance exactly."""
    information = BuildingModelParameters(_minimal_config(building_code))
    if element == "floor":
        actual_factor = information.floor_adjustment_factor_from_tabula
        actual_conductance = information.heat_conductance_floor_in_watt_per_kelvin
    else:
        actual_factor = information.roof_adjustment_factor_from_tabula
        actual_conductance = information.heat_conductance_roof_in_watt_per_kelvin

    assert 0.0 <= actual_factor <= 1.0
    assert actual_factor == expected_factor
    assert actual_conductance == expected_conductance_in_watt_per_kelvin


@pytest.mark.base
def test_single_nonbinary_b_among_positive_area_sub_elements_is_bit_identical() -> None:
    """A synthetic wall sharing b=0.8 among its positive-area sub-elements keeps 0.8 and conductance 88.0 exactly."""
    row = _row_for_code(GERMAN_HOME_CODE)
    row["A_Wall_1"] = 100.0
    row["U_Actual_Wall_1"] = 1.0
    row["b_Transmission_Wall_1"] = 0.8
    row["A_Wall_2"] = 20.0
    row["U_Actual_Wall_2"] = 0.5
    row["b_Transmission_Wall_2"] = 0.8
    row["A_Wall_3"] = 0.0
    row["U_Actual_Wall_3"] = 1.0
    row["b_Transmission_Wall_3"] = 0.8

    information = _information_for_synthetic_row(row, GERMAN_HOME_CODE)

    assert information.facade_adjustment_factor_from_tabula == 0.8
    assert 0.0 <= information.facade_adjustment_factor_from_tabula <= 1.0
    assert information.facade_u_value_in_watt_per_m2_per_kelvin == 110.0 / 120.0
    assert information.facade_area_in_m2 == 120.0
    assert information.heat_conductance_facade_in_watt_per_kelvin == 88.0


@pytest.mark.base
def test_zero_area_sub_element_does_not_enter_the_factor() -> None:
    """A zero-area wall sub-element with b=1 must not set the factor of the 100 m2 b=0.5 sub-element."""
    row = _row_for_code(GERMAN_HOME_CODE)
    row["A_Wall_1"] = 100.0
    row["U_Actual_Wall_1"] = 1.0
    row["b_Transmission_Wall_1"] = 0.5
    row["A_Wall_2"] = 0.0
    row["U_Actual_Wall_2"] = 1.0
    row["b_Transmission_Wall_2"] = 1.0
    row["A_Wall_3"] = 0.0
    row["U_Actual_Wall_3"] = 1.0
    row["b_Transmission_Wall_3"] = 1.0

    information = _information_for_synthetic_row(row, GERMAN_HOME_CODE)

    assert information.facade_adjustment_factor_from_tabula == 0.5
    assert information.facade_area_in_m2 == 100.0
    assert information.heat_conductance_facade_in_watt_per_kelvin == 50.0


@pytest.mark.base
def test_configured_u_value_keeps_the_fixed_adjustment_factor() -> None:
    """A configured U-value keeps the fixed factor (wall 1.0, floor 0.5) whatever the row's factors are."""
    german_config = _minimal_config(GERMAN_HOME_CODE)
    german_config.facade_u_value_in_watt_per_m2_per_kelvin = 0.2
    german = BuildingModelParameters(german_config)
    assert german.facade_adjustment_factor_from_tabula == 1.0
    assert german.element_values()["wall"].adjustment_factor == 1.0
    assert not german.element_values()["wall"].adjustment_factor_from_tabula_row

    austrian_config = _minimal_config(AUSTRIAN_HOME_CODE)
    austrian_config.floor_u_value_in_watt_per_m2_per_kelvin = 0.3
    austrian = BuildingModelParameters(austrian_config)
    assert austrian.floor_adjustment_factor_from_tabula == 0.5
    assert austrian.element_values()["floor"].adjustment_factor == 0.5
    assert not austrian.element_values()["floor"].adjustment_factor_from_tabula_row


@pytest.mark.base
def test_zero_u_weight_with_shared_factor_returns_the_shared_factor() -> None:
    """Positive-area sub-elements with zero total U*A and one shared b keep that b without dividing."""
    row = _row_for_code(GERMAN_HOME_CODE)
    row["A_Wall_1"] = 100.0
    row["U_Actual_Wall_1"] = 0.0
    row["b_Transmission_Wall_1"] = 0.5
    row["A_Wall_2"] = 10.0
    row["U_Actual_Wall_2"] = 0.0
    row["b_Transmission_Wall_2"] = 0.5
    row["A_Wall_3"] = 0.0
    row["U_Actual_Wall_3"] = 0.0
    row["b_Transmission_Wall_3"] = 1.0

    information = _information_for_synthetic_row(row, GERMAN_HOME_CODE)

    assert information.facade_adjustment_factor_from_tabula == 0.5
    assert information.heat_conductance_facade_in_watt_per_kelvin == 0.0


@pytest.mark.base
def test_zero_u_weight_with_differing_factors_raises_named_value_error() -> None:
    """Positive-area sub-elements with zero total U*A and differing b are refused by name rather than dividing 0 by 0."""
    row = _row_for_code(GERMAN_HOME_CODE)
    row["A_Wall_1"] = 100.0
    row["U_Actual_Wall_1"] = 0.0
    row["b_Transmission_Wall_1"] = 1.0
    row["A_Wall_2"] = 10.0
    row["U_Actual_Wall_2"] = 0.0
    row["b_Transmission_Wall_2"] = 0.5
    row["A_Wall_3"] = 0.0
    row["U_Actual_Wall_3"] = 0.0
    row["b_Transmission_Wall_3"] = 1.0

    with pytest.raises(ValueError) as refusal:
        _information_for_synthetic_row(row, GERMAN_HOME_CODE)

    message = str(refusal.value)
    assert GERMAN_HOME_CODE in message
    assert "wall" in message
    assert "b_Transmission_Wall_1" in message


@pytest.mark.base
@pytest.mark.parametrize(
    "building_code, element, expected_factor",
    [
        ("AT.MT.AB.07.Gen.ReEx.001.001", "wall", 1.0),
        ("AT.MT.AB.07.Gen.ReEx.001.002", "wall", 1.0),
        ("AT.MT.MFH.07.Gen.ReEx.001.001", "floor", 0.5),
        ("AT.MT.MFH.07.Gen.ReEx.001.002", "floor", 0.5),
        ("AT.MT.SFH.07.Gen.ReEx.001.001", "wall", 1.0),
        ("AT.MT.TH.07.Gen.ReEx.001.001", "roof", 1.0),
        ("FR.N.TH.10.Gen.ReEx.001.002", "roof", 1.0),
    ],
)
def test_zero_u_rows_with_a_shared_factor_keep_working(building_code: str, element: str, expected_factor: float) -> None:
    """TABULA rows with positive area, zero U and one shared b build and keep that factor."""
    information = BuildingModelParameters(_minimal_config(building_code))

    assert information.element_values()[element].adjustment_factor == expected_factor


@pytest.mark.base
def test_zero_area_element_returns_the_largest_adjustment_factor() -> None:
    """With no positive-area sub-element, the method keeps today's largest column factor without dividing."""
    row = _row_for_code(GERMAN_HOME_CODE)
    row["A_Floor_1"] = 0.0
    row["A_Floor_2"] = 0.0
    row["U_Actual_Floor_1"] = 1.0
    row["U_Actual_Floor_2"] = 2.0
    row["b_Transmission_Floor_1"] = 0.7
    row["b_Transmission_Floor_2"] = 0.3
    derivation = TabulaBuildingDerivation.__new__(TabulaBuildingDerivation)
    derivation.buildingconfig = _minimal_config(GERMAN_HOME_CODE)
    derivation.buildingdata_ref = row
    floor_with_zero_area_guard = dataclasses.replace(
        TabulaBuildingDerivation.FLOOR_ELEMENT, keep_u_value_when_reference_area_is_zero=True
    )

    u_value, adjustment_factor = derivation._element_u_value_and_adjustment_factor(  # pylint: disable=protected-access
        floor_with_zero_area_guard
    )

    assert u_value == 1.0
    assert adjustment_factor == 0.7


@pytest.mark.base
def test_generic_example_rows_keep_the_factor_between_the_positive_area_extremes() -> None:
    """Every generic SFH/TH row's factor lies in the min/max b of its positive-area sub-elements."""
    frame = TabulaBuildingDerivation.read_housing_reference_dataframe()
    pattern = r"^[A-Z]{2}\.N\.(SFH|TH)\.\d\d\.Gen\.ReEx\.001\.\d{3}$"
    generic_rows = (
        frame.loc[frame["Code_BuildingVariant"].astype(str).str.match(pattern)]
        .drop_duplicates("Code_BuildingVariant")
        .set_index("Code_BuildingVariant", drop=False)
    )
    assert len(generic_rows) > 0
    elements = (
        ("floor", TabulaBuildingDerivation.FLOOR_ELEMENT, "Floor", 2),
        ("wall", TabulaBuildingDerivation.WALL_ELEMENT, "Wall", 3),
        ("roof", TabulaBuildingDerivation.ROOF_ELEMENT, "Roof", 2),
    )
    checked = 0
    for building_code, row in generic_rows.iterrows():
        row_view = {column: SimpleNamespace(values=[value]) for column, value in row.items()}
        derivation = TabulaBuildingDerivation.__new__(TabulaBuildingDerivation)
        derivation.buildingconfig = _minimal_config(building_code)
        derivation.buildingdata_ref = row_view
        for element_name, descriptor, column_element, sub_element_count in elements:
            positive_area_factors = [
                float(row[f"b_Transmission_{column_element}_{index}"])
                for index in range(1, sub_element_count + 1)
                if float(row[f"A_{column_element}_{index}"]) > 0
            ]
            assert positive_area_factors, (building_code, element_name)
            _, adjustment_factor = derivation._element_u_value_and_adjustment_factor(  # pylint: disable=protected-access
                descriptor
            )
            assert min(positive_area_factors) <= adjustment_factor <= max(positive_area_factors), (
                building_code,
                element_name,
                adjustment_factor,
                positive_area_factors,
            )
            assert 0.0 <= adjustment_factor <= 1.0
            checked += 1
    assert checked == 3 * len(generic_rows)


@pytest.mark.base
def test_a_defaulted_mixed_b_element_reports_the_weighted_factor() -> None:
    """DE.N.SFH.05's facade mixes b=1 and b=0; the report quotes the weighted 0.946893, not the max 1.

    The request surface accepts IE and NL only, so this drives the translator's element renderer
    with a German row directly to assert the weighted factor a mixed-b element carries.
    """
    block = SimpleNamespace(
        u_value_in_watt_per_m2_per_kelvin=None,
        area_in_m2=None,
        shape=None,
    )
    state = cast(
        _TranslationState,
        SimpleNamespace(
            house=SimpleNamespace(element=lambda name: block),
            applied=SimpleNamespace(element_note=lambda element: None),
            report=MappingReport(2, "IE"),
            writer=SimpleNamespace(target_of=ComposedRoleTable.composed_report_target),
        ),
    )

    _element(state, ThermalElement.FACADE, ArchetypeEnvelope.of(GERMAN_HOME_CODE, 140))

    line = state.report.line(
        InventoryPaths.element_field(ThermalElement.FACADE, "u_value_in_watt_per_m2_per_kelvin")
    )
    assert line is not None and line.status == ReportStatus.DEFAULTED
    assert "with the row's transmission adjustment factor 0.946893" in str(line.note)
    assert "transmission adjustment factor 1" not in str(line.note)
