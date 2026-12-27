"""The TABULA building derivation, the model parameters computed from its description, and refusal R7.

The derivation turns a configuration naming a TABULA code into a building description whose source names the code, the
heat capacity class and every override that acted. ``BuildingModelParameters`` computes the model parameters from that
description alone, its window geometries among them, and a building whose opaque conductance does
not lie strictly between 0 and the mass conductance h_ms · A_m is refused (R7).
"""

import ast
import dataclasses
import inspect
from pathlib import Path
from typing import Any, Dict

import pytest

from hisim.components.building import (
    Building,
    BuildingConfig,
    BuildingModelParameters,
    TabulaBuildingFacts,
    WindowDescription,
    model_parameters as model_parameters_module,
    tabula_facts as tabula_facts_module,
)
from hisim.components.building.solar_gains import WindowGeometry
from hisim.components.building.tabula_corrections import TabulaCorrections
from hisim.components.building.tabula_derivation import TabulaBuildingDerivation
from tests.test_building_one_day_snapshot import OneDaySnapshot

#: The default German single-family home, 121.2 m² in its TABULA row.
GERMAN_SINGLE_FAMILY_HOME = "DE.N.SFH.05.Gen.ReEx.001.002"
#: An Austrian apartment block whose row states no opaque element, so its opaque conductance is 0 W/K.
ROW_WITHOUT_OPAQUE_ELEMENTS = "AT.N.AB.05.Gen.ReEx.001.001"
#: The default home's windows as ``Building.get_windows`` assembled them before it took them from the description:
#: south, east, north, west at 90°, horizontal at 0° without azimuth, the row's areas and the row's optics
#: ``F_f``, ``g_gl_n``, ``F_w`` and ``F_sh_vert``. These seven numbers per window are the solar-gains cache key.
DEFAULT_HOME_WINDOW_GEOMETRIES = (
    WindowGeometry(
        tilt_angle_in_degrees=90.0,
        azimuth_angle_in_degrees=180.0,
        area_in_m2=6.3,
        frame_area_fraction_reduction_factor=0.3,
        glass_solar_transmittance=0.6,
        nonperpendicular_reduction_factor=0.9,
        external_shading_vertical_reduction_factor=0.6,
    ),
    WindowGeometry(
        tilt_angle_in_degrees=90.0,
        azimuth_angle_in_degrees=90.0,
        area_in_m2=5.7,
        frame_area_fraction_reduction_factor=0.3,
        glass_solar_transmittance=0.6,
        nonperpendicular_reduction_factor=0.9,
        external_shading_vertical_reduction_factor=0.6,
    ),
    WindowGeometry(
        tilt_angle_in_degrees=90.0,
        azimuth_angle_in_degrees=0.0,
        area_in_m2=4.1,
        frame_area_fraction_reduction_factor=0.3,
        glass_solar_transmittance=0.6,
        nonperpendicular_reduction_factor=0.9,
        external_shading_vertical_reduction_factor=0.6,
    ),
    WindowGeometry(
        tilt_angle_in_degrees=90.0,
        azimuth_angle_in_degrees=270.0,
        area_in_m2=8.9,
        frame_area_fraction_reduction_factor=0.3,
        glass_solar_transmittance=0.6,
        nonperpendicular_reduction_factor=0.9,
        external_shading_vertical_reduction_factor=0.6,
    ),
    WindowGeometry(
        tilt_angle_in_degrees=0.0,
        azimuth_angle_in_degrees=None,
        area_in_m2=0.0,
        frame_area_fraction_reduction_factor=0.3,
        glass_solar_transmittance=0.6,
        nonperpendicular_reduction_factor=0.9,
        external_shading_vertical_reduction_factor=0.6,
    ),
)


def _config(building_code: str = GERMAN_SINGLE_FAMILY_HOME, **overrides: Any) -> BuildingConfig:
    """Return the configuration of a TABULA building with the design outside temperature set, plus overrides."""
    config = BuildingConfig.for_tabula_code("Building", building_code=building_code)
    config.heating_reference_temperature_in_celsius = -7.0
    return dataclasses.replace(config, **overrides)


@pytest.mark.base
def test_the_derivation_gives_the_description_the_model_parameters_use() -> None:
    """Fails if ``TabulaBuildingDerivation`` and ``BuildingModelParameters`` derive different descriptions."""
    config = _config()
    assert TabulaBuildingDerivation(config).description == config.model_parameters().description


@pytest.mark.base
def test_the_source_names_code_and_class_and_nothing_else_without_overrides() -> None:
    """Fails if the source of a plain TABULA building names an override that did not act."""
    assert TabulaBuildingDerivation(_config()).description.source == f"TABULA {GERMAN_SINGLE_FAMILY_HOME}, heat capacity class medium"


@pytest.mark.base
def test_the_source_names_every_override_that_acted_in_the_fixed_order() -> None:
    """Fails if an override is missing from the source, or the order depends on how the configuration was written."""
    config = _config(facade_u_value_in_watt_per_m2_per_kelvin=0.2, number_of_apartments=2, building_heat_capacity_class="heavy")
    assert TabulaBuildingDerivation(config).description.source == (
        f"TABULA {GERMAN_SINGLE_FAMILY_HOME}, heat capacity class heavy, number_of_apartments = 2, "
        "facade_u_value_in_watt_per_m2_per_kelvin = 0.2"
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("heat_capacity_class", "capacity_in_joule_per_m2_per_kelvin", "mass_area_per_floor_area"),
    [("very light", 80e3, 2.5), ("light", 110e3, 2.5), ("medium", 165e3, 2.5), ("heavy", 260e3, 3.0), ("very heavy", 370e3, 3.5)],
)
def test_the_heat_capacity_class_decides_the_thermal_mass(
    heat_capacity_class: str, capacity_in_joule_per_m2_per_kelvin: float, mass_area_per_floor_area: float
) -> None:
    """Fails if a class of the configuration is unknown to the derivation or gets another class's numbers of ISO 13790, table 12."""
    description = TabulaBuildingDerivation(_config(building_heat_capacity_class=heat_capacity_class)).description

    floor_area_in_m2 = description.conditioned_floor_area_in_m2
    assert description.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin == capacity_in_joule_per_m2_per_kelvin * floor_area_in_m2
    assert description.effective_mass_area_in_m2 == floor_area_in_m2 * mass_area_per_floor_area


@pytest.mark.base
def test_an_unknown_heat_capacity_class_is_refused_by_name() -> None:
    """Fails if a typing error in the class passes or is refused without naming it."""
    with pytest.raises(ValueError, match="building_heat_capacity_class 'havy', but a TABULA building needs one of"):
        TabulaBuildingDerivation(_config(building_heat_capacity_class="havy"))


@pytest.mark.base
def test_a_derived_value_out_of_range_is_refused_with_the_code() -> None:
    """Fails if a negative area override reaches the model parameters, or its refusal does not name the TABULA code."""
    with pytest.raises(ValueError, match=rf"^TABULA building {GERMAN_SINGLE_FAMILY_HOME}: OpaqueElementDescription\.area_in_m2 must be >= 0"):
        TabulaBuildingDerivation(_config(facade_area_in_m2=-1.0))


@pytest.mark.base
def test_the_default_home_has_five_solar_windows_from_its_row() -> None:
    """Fails if the solar windows of the default home differ from its TABULA row's directions, areas and optics."""
    optics = {
        "frame_area_fraction_reduction_factor": 0.3,
        "glass_solar_transmittance": 0.6,
        "nonperpendicular_reduction_factor": 0.9,
        "external_shading_vertical_reduction_factor": 0.6,
    }
    assert TabulaBuildingDerivation(_config()).description.solar_windows == (
        WindowDescription(area_in_m2=6.3, tilt_angle_in_degrees=90.0, azimuth_angle_in_degrees=180.0, **optics),
        WindowDescription(area_in_m2=5.7, tilt_angle_in_degrees=90.0, azimuth_angle_in_degrees=90.0, **optics),
        WindowDescription(area_in_m2=4.1, tilt_angle_in_degrees=90.0, azimuth_angle_in_degrees=0.0, **optics),
        WindowDescription(area_in_m2=8.9, tilt_angle_in_degrees=90.0, azimuth_angle_in_degrees=270.0, **optics),
        WindowDescription(area_in_m2=0.0, tilt_angle_in_degrees=0.0, azimuth_angle_in_degrees=None, **optics),
    )


@pytest.mark.base
def test_the_window_geometries_are_the_former_ones() -> None:
    """Fails if a geometry, and with it the solar-gains cache key, differs from what the Building assembled before."""
    assert _config().model_parameters().window_geometries() == DEFAULT_HOME_WINDOW_GEOMETRIES


@pytest.mark.base
def test_the_geometries_of_a_description_are_its_solar_windows_in_order() -> None:
    """Fails if a number of a window is lost or swapped, or a building of two windows does not give two geometries."""
    default_windows = TabulaBuildingDerivation(_config()).description.solar_windows
    south_window = dataclasses.replace(default_windows[0], area_in_m2=2.0, tilt_angle_in_degrees=45.0, frame_area_fraction_reduction_factor=0.25)
    description = dataclasses.replace(TabulaBuildingDerivation(_config()).description, solar_windows=(default_windows[4], south_window))

    assert BuildingModelParameters.window_geometries_of_description(description) == (
        DEFAULT_HOME_WINDOW_GEOMETRIES[4],
        dataclasses.replace(DEFAULT_HOME_WINDOW_GEOMETRIES[0], area_in_m2=2.0, tilt_angle_in_degrees=45.0, frame_area_fraction_reduction_factor=0.25),
    )


@pytest.mark.base
def test_the_building_reports_the_window_area_of_the_model_parameters() -> None:
    """Fails if the ``Building`` adds up its windows from anywhere else than the description."""
    building = Building(
        config=OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME),
        my_simulation_parameters=OneDaySnapshot.simulation_parameters(),
    )
    assert building.model_parameters.window_geometries() == DEFAULT_HOME_WINDOW_GEOMETRIES
    assert building.total_scaled_windows_area == 25.0


@pytest.mark.base
def test_a_surcharge_of_zero_stays_zero_only_where_the_corrections_file_confirms_it() -> None:
    """Fails if a confirmed 0 becomes 0.1 W/(m2 K), or if any other row with a 0 keeps it."""
    column = "delta_U_ThermalBridging"
    frame = TabulaBuildingDerivation.read_housing_reference_dataframe()
    codes_with_zero = set(frame.loc[frame[column] == 0, "Code_BuildingVariant"])
    confirmed_codes = {cell.building_code for cell in TabulaCorrections.shipped().cells if cell.column == column and cell.corrected_value == 0}
    assert len(confirmed_codes) >= 8 and confirmed_codes <= codes_with_zero
    unconfirmed_codes = sorted(code for code in codes_with_zero - confirmed_codes if code.startswith("DE.N."))[:3]
    assert len(unconfirmed_codes) == 3

    for building_code in confirmed_codes:
        parameters = _config(building_code).model_parameters()
        assert parameters.description.thermal_bridging_surcharge_in_watt_per_m2_per_kelvin == 0.0
        assert parameters.heat_conductance_thermal_bridging_in_watt_per_kelvin == 0.0
    for building_code in unconfirmed_codes:
        assert TabulaBuildingDerivation(_config(building_code)).description.thermal_bridging_surcharge_in_watt_per_m2_per_kelvin == 0.1


@pytest.mark.base
@pytest.mark.parametrize("floor_area_in_m2", [None, 250.0])
def test_the_ventilation_conductance_is_air_heat_capacity_times_air_changes_times_volume(floor_area_in_m2: object) -> None:
    """Fails if V is not the room height times the floor area, or H_ve = 0.34 Wh/(m³K) · (n_use + n_inf) · V changes order."""
    information = _config(absolute_conditioned_floor_area_in_m2=floor_area_in_m2).model_parameters()
    assert information.tabula_facts is not None
    row = information.tabula_facts.buildingdata_ref
    description = information.description
    assert description.conditioned_air_volume_in_m3 == float(row["h_room"].values[0]) * description.conditioned_floor_area_in_m2
    assert information.heat_conductance_ventilation_in_watt_per_kelvin == 0.34 * (
        float(row["n_air_use"].values[0]) + float(row["n_air_infiltration"].values[0])
    ) * description.conditioned_air_volume_in_m3


@pytest.mark.base
@pytest.mark.parametrize("opaque_conductance_in_watt_per_kelvin", [0.0, -1.0, 100.0, 100.5])
def test_r7_refuses_an_opaque_conductance_outside_the_open_interval(opaque_conductance_in_watt_per_kelvin: float) -> None:
    """Fails if H_tr,op of 0, below 0, equal to or above H_tr,ms passes, or the refusal does not name both and the building."""
    with pytest.raises(ValueError, match=rf"H_tr,op = {opaque_conductance_in_watt_per_kelvin!r} W/K .* H_tr,ms = h_ms \* A_m = 100\.0 W/K.*building: house"):
        BuildingModelParameters.refuse_an_opaque_conductance_outside_the_network(
            opaque_conductance_in_watt_per_kelvin=opaque_conductance_in_watt_per_kelvin,
            mass_conductance_in_watt_per_kelvin=100.0,
            source="house",
        )


@pytest.mark.base
def test_r7_passes_an_opaque_conductance_inside_the_open_interval() -> None:
    """Fails if an H_tr,op strictly between 0 and H_tr,ms is refused."""
    BuildingModelParameters.refuse_an_opaque_conductance_outside_the_network(
        opaque_conductance_in_watt_per_kelvin=99.9, mass_conductance_in_watt_per_kelvin=100.0, source="house"
    )


@pytest.mark.base
def test_r7_refuses_a_tabula_row_without_opaque_elements() -> None:
    """Fails if a TABULA code whose opaque conductance is 0 W/K builds a network with an infinite H_tr,em."""
    with pytest.raises(ValueError, match=rf"H_tr,op = 0\.0 W/K .*building: TABULA {ROW_WITHOUT_OPAQUE_ELEMENTS}"):
        _config(ROW_WITHOUT_OPAQUE_ELEMENTS).model_parameters()


@pytest.mark.base
@pytest.mark.parametrize("u_value", [0.0, 1000.0])
def test_r7_refuses_opaque_u_value_overrides_that_leave_the_interval(u_value: float) -> None:
    """Fails if opaque U-values of 0 or of 1000 W/(m²K) on floor, wall and roof reach the 5R1C network."""
    overrides: Dict[str, Any] = {f"{element}_u_value_in_watt_per_m2_per_kelvin": u_value for element in ("floor", "facade", "roof")}
    with pytest.raises(ValueError, match=r"must lie strictly between 0 and H_tr,ms"):
        _config(**overrides).model_parameters()


@pytest.mark.base
def test_the_internal_surface_never_gets_a_negative_share_of_the_gains() -> None:
    """Fails if sunshine could cool the internal surface, or if a share of exactly nothing is refused."""
    refuse = BuildingModelParameters.refuse_gains_that_leave_nothing_for_the_internal_surface
    refuse(mass_share_of_the_internal_surface=0.75, share_lost_through_windows=0.25, source="a house")
    with pytest.raises(ValueError, match=r"negative share; .*; building: a house$"):
        refuse(mass_share_of_the_internal_surface=0.998, share_lost_through_windows=0.007, source="a house")


@pytest.mark.base
def test_the_azimuths_of_the_window_directions_cannot_be_changed() -> None:
    """Fails if a direction's azimuth can be replaced at run time, which would turn the windows of every TABULA building."""
    with pytest.raises(TypeError):
        TabulaBuildingDerivation.WINDOW_DIRECTION_AZIMUTHS_IN_DEGREES["South"] = 0.0  # type: ignore[index]  # the refused assignment is the case under test


@pytest.mark.base
@pytest.mark.parametrize(
    ("module", "forbidden_prefixes"),
    [
        (
            model_parameters_module,
            ("pandas", "hisim.components.building.tabula_derivation", "hisim.components.building.tabula_corrections", "hisim.components.building.config"),
        ),
        (
            tabula_facts_module,
            ("pandas", "hisim.components.building.tabula_derivation", "hisim.components.building.tabula_corrections", "hisim.components.building.config"),
        ),
    ],
    ids=["model_parameters", "tabula_facts"],
)
def test_model_parameters_and_tabula_facts_import_neither_pandas_nor_tabula_derivation(
    module: Any, forbidden_prefixes: tuple
) -> None:
    """Fails if ``model_parameters.py`` or ``tabula_facts.py`` pulls in ``pandas``, ``tabula_derivation``, ``tabula_corrections`` or ``config``."""
    tree = ast.parse(inspect.getsource(module))
    imported = [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names]
    imported += [node.module or "." for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    offending = [name for name in imported if any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden_prefixes)]
    assert not offending, f"{module.__name__} imports forbidden module(s): {offending}"


@pytest.mark.base
def test_building_model_parameters_computes_directly_from_description_alone() -> None:
    """Fails if ``BuildingModelParameters`` needs TABULA facts or a ``BuildingConfig`` to compute every model parameter."""
    config = _config()
    description, tabula_facts = TabulaBuildingDerivation.derive(config)
    from_description_only = BuildingModelParameters(description, heating_reference_temperature_in_celsius=-7.0)
    from_config = config.model_parameters()

    assert from_description_only.tabula_facts is None
    assert isinstance(from_config.tabula_facts, TabulaBuildingFacts)
    assert from_config.tabula_facts == tabula_facts
    assert from_description_only.total_heat_conductance_transmission == from_config.total_heat_conductance_transmission
    assert from_description_only.total_heat_conductance_ventilation == from_config.total_heat_conductance_ventilation
    assert from_description_only.max_thermal_building_demand_in_watt == from_config.max_thermal_building_demand_in_watt
    assert from_description_only.sky_radiation_loss_in_watt == from_config.sky_radiation_loss_in_watt
    assert from_description_only.window_geometries() == from_config.window_geometries()
    assert from_description_only.opaque_surface_geometries() == from_config.opaque_surface_geometries()
    for tabula_only_attr in (
        "buildingdata_ref",
        "buildingcode",
        "building_heat_capacity_class",
        "window_scaling_factor",
        "scaled_window_areas_in_m2",
        "tabula_ref_energy_need_for_heating_reference_in_kilowatthour_per_m2_per_year",
    ):
        assert not hasattr(from_description_only, tabula_only_attr)
        assert not hasattr(from_config, tabula_only_attr)


@pytest.mark.base
def test_no_test_builds_model_parameters_or_tabula_derivation_through_dunder_new() -> None:
    """Fails if a test bypasses ``__init__`` on ``BuildingModelParameters`` or ``TabulaBuildingDerivation`` via ``__new__``."""
    tests_root = Path(__file__).resolve().parent
    forbidden = {"BuildingModelParameters", "TabulaBuildingDerivation"}
    offenders = []
    for path in sorted(tests_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and node.attr == "__new__"
                and isinstance(node.value, ast.Name)
                and node.value.id in forbidden
            ):
                offenders.append(f"{path.relative_to(tests_root)}:{node.lineno}")
    assert not offenders, f"Tests still use __new__ on BuildingModelParameters/TabulaBuildingDerivation: {offenders}"
