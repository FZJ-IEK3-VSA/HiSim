"""The explicit building specification: a building stated in full by its description .

The tests build a description by hand and from a TABULA row, and check what the model parameters compute from it, what
the configuration refuses, what the energy-system reader accepts and refuses inside ``description``, what the
realized record states for a TABULA building, and which KPIs an explicit building writes.
"""

import hashlib
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest
import yaml

from hisim import loadtypes as lt
from hisim.components.building import Building, BuildingConfig, BuildingModelParameters
from hisim.components.building.description import BuildingDescription, ElementDescription, OpaqueElementDescription, SkyFacingSurfaceDescription, WindowDescription
from hisim.components.building.tabula_derivation import TabulaBuildingDerivation, UnclearRoofError
from hisim.components.building.thermal_mass import ZoneSurfaceHeatCapacity, derive_iso_13790_thermal_mass
from hisim.config import ComponentID, ConfigBase
from hisim.energy_system.errors import EnergySystemError
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system, run_energy_system
from hisim.energy_system.record import ConfigBlockWriter
from hisim.simulationparameters import SimulationParameters

REPOSITORY = Path(__file__).resolve().parent.parent
#: The minimal mockup, whose building the reader tests replace by an explicit one.
MOCKUP = REPOSITORY / "roadmap" / "declarative_energy_systems" / "energy_system_mockup_minimal.yaml"
#: One January day, the parameters the record tests use.
PARAMETERS = REPOSITORY / "simulation_parameters" / "one_day_15min_export.simulation.yaml"
#: The TABULA row of the minimal mockup's building.
CODE = "DE.N.SFH.05.Gen.ReEx.001.002"
#: The outside design temperature every configuration here is computed against, in °C.
HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS = -7.0
#: The KPI only a TABULA building writes.
TABULA_REFERENCE_KPI = "Tabula reference energy need for heating"


def _tabula(**overrides: Any) -> BuildingConfig:
    """A TABULA building of :data:`CODE` with the given overrides, its design temperature set."""
    config = BuildingConfig.for_tabula_code(name="Building", building_code=CODE, **overrides)
    config.heating_reference_temperature_in_celsius = HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS
    return config


def _explicit(description: BuildingDescription) -> BuildingConfig:
    """An explicit building of the given description, its technical room in the heated zone and its design temperature set."""
    config = BuildingConfig.for_description(
        name="Building", description=description, technical_room_location=lt.InstallationLocation.HEATED_ZONE
    )
    config.heating_reference_temperature_in_celsius = HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS
    return config


def _flat_roof(**changes: float) -> SkyFacingSurfaceDescription:
    """Return the roof of the hand-written house, 100 m² with U = 0.25 W/(m²K), with values changed."""
    roof = SkyFacingSurfaceDescription(
        area_in_m2=100.0,
        u_value_in_watt_per_m2_per_kelvin=0.25,
        tilt_angle_in_degrees=0.0,
        azimuth_angle_in_degrees=None,
        external_shading_reduction_factor=1.0,
        sky_view_reduction_factor=1.0,
        solar_absorptance=None,
    )
    changed: Dict[str, Any] = changes
    return replace(roof, **changed)


def _walls(**changes: float) -> Tuple[SkyFacingSurfaceDescription, SkyFacingSurfaceDescription]:
    """Return the walls of the hand-written house: 90 m² to the south and 60 m² against a neighbour, without sun and sky.

    Args:
        **changes: Values to change in the south wall.
    """
    south = _flat_roof(area_in_m2=90.0, u_value_in_watt_per_m2_per_kelvin=0.2, tilt_angle_in_degrees=90.0, azimuth_angle_in_degrees=180.0)
    neighbour = replace(south, area_in_m2=60.0, azimuth_angle_in_degrees=270.0, external_shading_reduction_factor=0.0, sky_view_reduction_factor=0.0)
    changed: Dict[str, Any] = changes
    return replace(south, **changed), neighbour


def _hand_written() -> BuildingDescription:
    """A description with round numbers, whose model parameters :class:`TestAHandWrittenDescription` computes by hand."""
    return BuildingDescription(
        source="hand-written test building",
        conditioned_floor_area_in_m2=100.0,
        floor=OpaqueElementDescription(area_in_m2=100.0, u_value_in_watt_per_m2_per_kelvin=0.3, adjustment_factor=0.5),
        wall=OpaqueElementDescription(area_in_m2=150.0, u_value_in_watt_per_m2_per_kelvin=0.2, adjustment_factor=1.0),
        roof=OpaqueElementDescription(area_in_m2=100.0, u_value_in_watt_per_m2_per_kelvin=0.25, adjustment_factor=1.0),
        window=ElementDescription(area_in_m2=20.0, u_value_in_watt_per_m2_per_kelvin=1.0),
        door=ElementDescription(area_in_m2=2.0, u_value_in_watt_per_m2_per_kelvin=1.5),
        solar_windows=(
            WindowDescription(
                area_in_m2=10.0,
                tilt_angle_in_degrees=90.0,
                azimuth_angle_in_degrees=180.0,
                frame_area_fraction_reduction_factor=0.3,
                glass_solar_transmittance=0.6,
                nonperpendicular_reduction_factor=0.9,
                external_shading_vertical_reduction_factor=1.0,
            ),
        ),
        sky_facing_surfaces=(_flat_roof(), *_walls()),
        use_air_change_rate_per_hour=0.4,
        infiltration_air_change_rate_per_hour=0.1,
        conditioned_air_volume_in_m3=300.0,
        thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin=2.0e7,
        effective_mass_area_in_m2=250.0,
        total_internal_surface_area_in_m2=450.0,
        number_of_apartments=1,
        thermal_bridging_surcharge_in_watt_per_m2_per_kelvin=0.05,
    )


def _mockup_with_building(tmp_path: Path, building_entry: Dict[str, Any]) -> Path:
    """Write a copy of the minimal mockup with its building entry replaced.

    Args:
        tmp_path: The directory that takes the copy.
        building_entry: Keys that replace ``preset`` in the building's entry, e.g. ``config`` or ``constructor``.

    Returns:
        The path of the copy.
    """
    document = yaml.safe_load(MOCKUP.read_text(encoding="utf-8"))
    entry = document["components"]["building"]
    del entry["preset"]
    entry.update(building_entry)
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "explicit.energy_system.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path


def _build_with_building(tmp_path: Path, building_entry: Dict[str, Any]) -> Any:
    """Build the minimal mockup with its building entry replaced (:func:`_mockup_with_building`), its results below ``tmp_path``."""
    path = _mockup_with_building(tmp_path, building_entry)
    parameters = SimulationParametersReader.read(PARAMETERS)
    parameters.result_directory = str(tmp_path / "results")
    return build_energy_system(path, parameters, simulation_parameters_path=PARAMETERS)


def _building_of(built: Any) -> Any:
    """Return the Building component of a built energy system."""
    for wrapper in built.simulator.wrapped_components:
        component = wrapper.my_component
        if isinstance(component, Building):
            return component
    raise AssertionError("the energy system has no Building")


def _wire_description() -> Dict[str, Any]:
    """The description of the minimal mockup's TABULA building as a record writes it."""
    written: Dict[str, Any] = ConfigBlockWriter.plain(_tabula().record_view().description, "building", "description")
    return written


@pytest.mark.base
class TestAHandWrittenDescription:
    """A hand-written description reaches the conductances, the capacities, the windows and the maximum demand."""

    def test_the_model_parameters_are_the_hand_computed_ones(self) -> None:
        """Conductances U · A · b, bridging 0.05 · 372 m², H_ve 0.34 · 0.5 · 300, demand (H_tr + H_ve) · 29 K.

        Sky term R_se · h_r · Δθ_er · Σ F_r · U · A = 0.04 · 4.5 · 11 · (1 · 25 + 0.5 · 18 + 0.5 · 10 + 0.5 · 3) W: the flat roof,
        the south wall, the south window with the window element's U-value and the door. The wall against the neighbour adds nothing.
        """
        parameters = BuildingModelParameters(_explicit(_hand_written()))

        assert parameters.heat_conductance_floor_in_watt_per_kelvin == pytest.approx(15.0)
        assert parameters.heat_conductance_facade_in_watt_per_kelvin == pytest.approx(30.0)
        assert parameters.heat_conductance_roof_in_watt_per_kelvin == pytest.approx(25.0)
        assert parameters.heat_conductance_window_in_watt_per_kelvin == pytest.approx(20.0)
        assert parameters.heat_conductance_door_in_watt_per_kelvin == pytest.approx(3.0)
        assert parameters.heat_conductance_thermal_bridging_in_watt_per_kelvin == pytest.approx(18.6)
        assert parameters.total_heat_conductance_transmission == pytest.approx(111.6)
        assert parameters.total_heat_conductance_ventilation == pytest.approx(51.0)
        assert parameters.max_thermal_building_demand_in_watt == pytest.approx(162.6 * 29.0)
        assert parameters.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin == 2.0e7
        assert parameters.thermal_capacity_of_building_thermal_mass_in_watthour_per_m2_per_kelvin == pytest.approx(2.0e7 / 3.6e5)
        assert (parameters.effective_mass_area_in_m2, parameters.total_internal_surface_area_in_m2) == (250.0, 450.0)
        assert parameters.number_of_apartments == 1
        (window,) = parameters.window_geometries()
        assert (window.area_in_m2, window.azimuth_angle_in_degrees, window.glass_solar_transmittance) == (10.0, 180.0, 0.6)
        assert parameters.sky_radiation_loss_in_watt == pytest.approx(1.98 * 40.5)

    def test_the_radiation_values_act_on_an_explicit_building_too(self) -> None:
        """A configured Δθ_er of 22 K doubles the hand-computed sky term."""
        config = _explicit(_hand_written())
        config.sky_temperature_difference_in_kelvin = 22.0

        assert BuildingModelParameters(config).sky_radiation_loss_in_watt == pytest.approx(2 * 1.98 * 40.5)

    def test_the_building_cools_down_with_a_thermal_mass_derived_from_its_surfaces(self) -> None:
        """100 m² with 50000 J/(m²K), 100 m² with 100000 J/(m²K) and 50 m² of windows are C_m = 15 MJ/K, A_m = 180 m², A_tot = 250 m².

        H_op = 15 + 30 + 25 = 70, H_w = 20 + 3 = 23, H_ve = 51, H_ms = 9.1 · 180 = 1638, H_is = 3.45 · 250 = 862.5 and
        H_em = 1 / (1/70 - 1/1638) = 73.125 W/K. Without gains and heating the mass loses heat to 0 °C outside through
        1 / (1/(1 / (1/51 + 1/862.5) + 23) + 1/1638) + 73.125 = 141.316 W/K, half of which is 70.658 W/K. C_m / 3600 s is
        4166.667 W/K, so 20 °C become 20 · (4166.667 - 70.658) / (4166.667 + 70.658) = 19.33300 °C in one hour.
        """
        surfaces = (ZoneSurfaceHeatCapacity(100.0, 50_000.0), ZoneSurfaceHeatCapacity(100.0, 100_000.0), ZoneSurfaceHeatCapacity(50.0, 0.0))
        description = replace(_hand_written(), **asdict(derive_iso_13790_thermal_mass(surfaces)))
        config = _explicit(description)
        config.sky_temperature_difference_in_kelvin = 0.0
        building = Building(my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600), config=config)

        assert building.get_conductances() == pytest.approx((23.0, 1638.0, 70.0, 73.125, 862.5, 51.0))
        mass_temperature_after_the_hour_in_celsius = building.calc_crank_nicolson(
            internal_heat_gains_in_watt=0.0,
            solar_heat_gains_in_watt=0.0,
            outside_temperature_in_celsius=0.0,
            thermal_mass_temperature_prev_in_celsius=20.0,
            thermal_power_delivered_in_watt=0.0,
            ventilation_conductance_in_watt_per_kelvin=51.0,
        )[5]
        assert mass_temperature_after_the_hour_in_celsius == pytest.approx(19.33300, abs=1e-5)

    def test_every_value_names_the_description_as_its_origin(self) -> None:
        """Origin ``description``, the description's b, not from a row; the door's and the surfaces' report lines say the same."""
        parameters = BuildingModelParameters(_explicit(_hand_written()))
        values = parameters.element_values()

        assert {name: value.adjustment_factor for name, value in values.items()} == {"floor": 0.5, "wall": 1.0, "roof": 1.0, "window": 1.0, "door": 1.0}
        assert {(value.u_value_origin, value.adjustment_factor_from_tabula_row) for value in values.values()} == {("description", False)}
        assert parameters.tabula_report_lines and all(line.endswith("(description)") for line in parameters.tabula_report_lines)
        assert parameters.sky_radiation_report_lines[0] == "Sky-Facing Surfaces: 3 (description)"
        assert not hasattr(parameters, "buildingdata_ref")


@pytest.mark.base
@pytest.mark.parametrize(
    "overrides",
    [{}, {"absolute_conditioned_floor_area_in_m2": 150.0, "number_of_apartments": 2}],
    ids=["row", "overrides"],
)
def test_a_tabula_building_stated_as_its_description_has_the_same_model_parameters(overrides: Dict[str, Any]) -> None:
    """The description of the TABULA building derivation, stated explicitly, gives every model parameter unchanged."""
    tabula = BuildingModelParameters(_tabula(**overrides))
    explicit = BuildingModelParameters(_explicit(tabula.description))
    only_one_side = {"buildingconfig", "building_heat_capacity_class", "_element_origins", "_element_values", "_sky_facing_surfaces_origin"}

    for name, value in vars(explicit).items():
        if name not in only_one_side and not name.startswith("_door_"):
            assert getattr(tabula, name) == value, name
    for element, values in explicit.element_values().items():
        assert values.u_value_in_watt_per_m2_per_kelvin == tabula.element_values()[element].u_value_in_watt_per_m2_per_kelvin
        assert values.adjustment_factor == tabula.element_values()[element].adjustment_factor


@pytest.mark.base
class TestTheConfigurationRefuses:
    """What is refused when the configuration is built."""

    def test_both_a_code_and_a_description(self) -> None:
        """A building is TABULA or explicit, not both."""
        with pytest.raises(ValueError, match="not both"):
            BuildingConfig(
                component_id=ComponentID("Building"), building_code=CODE, building_heat_capacity_class="medium", description=_hand_written()
            )

    def test_neither_a_code_nor_a_description(self) -> None:
        """A building without either has nothing to compute from."""
        with pytest.raises(ValueError, match="not neither"):
            BuildingConfig(component_id=ComponentID("Building"))

    @pytest.mark.parametrize("field_name", ["building_heat_capacity_class", *BuildingConfig.TABULA_OVERRIDE_FIELDS])
    def test_a_field_of_the_tabula_specification_beside_a_description(self, field_name: str) -> None:
        """The class and every override adjust a row, which an explicit building has not."""
        stated: Dict[str, Any] = {field_name: "medium" if field_name == "building_heat_capacity_class" else 2}
        with pytest.raises(ValueError, match=field_name):
            BuildingConfig(component_id=ComponentID("Building"), description=_hand_written(), **stated)

    @pytest.mark.parametrize("heat_capacity_class", [None, "concrete"])
    def test_a_code_without_one_of_the_five_heat_capacity_classes(self, heat_capacity_class: Any) -> None:
        """The class is mandatory beside a code, and the message lists the five."""
        with pytest.raises(ValueError, match="'very light', 'light', 'medium', 'heavy', 'very heavy'"):
            BuildingConfig(component_id=ComponentID("Building"), building_code=CODE, building_heat_capacity_class=heat_capacity_class)

    @pytest.mark.parametrize("description", [_hand_written().to_dict(), "a house"], ids=["dict", "text"])  # type: ignore[attr-defined]
    def test_a_description_that_is_no_building_description(self, description: Any) -> None:
        """A dictionary would only fail later, inside the model parameters, so it is refused here with its type."""
        with pytest.raises(TypeError, match=rf"description of type {type(description).__name__}, which must be a BuildingDescription"):
            BuildingConfig(component_id=ComponentID("Building"), description=description)

    def test_a_code_the_tabula_table_does_not_have(self) -> None:
        """A misspelt code is refused by its name, by the derivation itself as by the model parameters."""
        config = BuildingConfig.for_tabula_code(name="House", building_code="DE.N.SFH.99")
        with pytest.raises(ValueError, match=r"building 'House' names the TABULA code 'DE\.N\.SFH\.99', which no row"):
            TabulaBuildingDerivation(config)

    def test_a_tabula_derivation_of_an_explicit_building(self) -> None:
        """An explicit building has no row, so the TABULA building derivation refuses it instead of failing inside."""
        with pytest.raises(ValueError, match="names no TABULA code"):
            TabulaBuildingDerivation(_explicit(_hand_written()))

    def test_an_apartment_override_that_is_not_a_whole_number(self) -> None:
        """1.5 apartments are refused; 2.0 is a whole number and passes."""
        with pytest.raises(ValueError, match="1.5, which must be a whole number"):
            _tabula(number_of_apartments=1.5)
        assert _tabula(number_of_apartments=2.0).number_of_apartments == 2.0

    @pytest.mark.parametrize("apartments", [True, "2"])
    def test_a_number_of_apartments_that_is_no_number_is_refused_by_name(self, apartments: Any) -> None:
        """``True`` would be read as one apartment, and a text would fail later without naming the field."""
        with pytest.raises(TypeError, match="BuildingConfig.number_of_apartments"):
            _tabula(number_of_apartments=apartments)

    @pytest.mark.parametrize("field_name, written", [("number_of_apartments", 1.5), ("conditioned_floor_area_in_m2", True), ("source", 123)])
    def test_a_configuration_read_whole_checks_the_values_written_in_its_description(self, field_name: str, written: Any) -> None:
        """Fails if ``BuildingConfig.from_dict`` converts a wrong value of the nested description, 1.5 apartments to 1."""
        block = _explicit(_hand_written()).to_dict()
        assert BuildingConfig.from_dict(block) == _explicit(_hand_written())
        block["description"][field_name] = written
        with pytest.raises(TypeError, match=field_name):
            BuildingConfig.from_dict(block)


@pytest.mark.base
class TestADescriptionThatContradictsItself:
    """Two values that cannot both be true of one building are refused, and what a real building has is not."""

    @pytest.mark.parametrize(
        "changes, both_values",
        [
            ({"window": ElementDescription(area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=1.0)}, r"add up to 10 m2, but window\.area_in_m2 is 0\."),
            ({"solar_windows": ()}, r"window\.area_in_m2 is 20, but solar_windows is empty"),
            (
                {"window": ElementDescription(area_in_m2=3.9, u_value_in_watt_per_m2_per_kelvin=1.0)},
                r"add up to 10 m2, but window\.area_in_m2 is 3\.9\..* at most 2\.5 times",
            ),
            (
                {"sky_facing_surfaces": (_flat_roof(),)},
                r"areas of sky_facing_surfaces add up to 100 m2, but those of wall and roof to 250 m2\..* 0\.95 to 1\.05 times as large\. "
                r"A part without sun and sky, .* external_shading_reduction_factor 0 and sky_view_reduction_factor 0",
            ),
            ({"sky_facing_surfaces": ()}, r"areas of sky_facing_surfaces add up to 0 m2, but those of wall and roof to 250 m2"),
            (
                {"sky_facing_surfaces": (_flat_roof(), _walls()[0])},
                r"areas of sky_facing_surfaces add up to 190 m2, but those of wall and roof to 250 m2",
            ),
            (
                {"sky_facing_surfaces": (_flat_roof(area_in_m2=113.0), *_walls())},
                r"areas of sky_facing_surfaces add up to 263 m2, but those of wall and roof to 250 m2",
            ),
            (
                {"sky_facing_surfaces": (_flat_roof(u_value_in_watt_per_m2_per_kelvin=2.5), *_walls())},
                r"conductances \(area times U-value\) of sky_facing_surfaces add up to 280 W/K, but those of wall and roof to 55 W/K\.",
            ),
            (
                {"sky_facing_surfaces": (_flat_roof(u_value_in_watt_per_m2_per_kelvin=0.025), *_walls())},
                r"conductances \(area times U-value\) of sky_facing_surfaces add up to 32\.5 W/K, but those of wall and roof to 55 W/K\..* 0\.9 to 1\.1 times",
            ),
            ({"conditioned_air_volume_in_m3": 179.0}, r"volume_in_m3 is 179 and conditioned_floor_area_in_m2 is 100, .* 1\.79 m high"),
            ({"conditioned_air_volume_in_m3": 3000.0}, r"volume_in_m3 is 3000 and conditioned_floor_area_in_m2 is 100, .* 30 m high"),
        ],
        ids=[
            "sun_without_windows", "windows_without_sun", "much_more_sun_than_windows", "only_the_roof",
            "no_surface", "a_missing_wall", "more_surface_than_envelope", "leakier_surface_than_envelope", "tighter_surface_than_envelope", "low_rooms", "high_rooms",
        ],
    )
    def test_the_refusal_names_the_building_and_both_values(self, changes: Dict[str, Any], both_values: str) -> None:
        """The hand-written house with one value changed is refused when its configuration is built."""
        with pytest.raises(ValueError, match=rf"building 'Building' contradicts itself: .*{both_values}"):
            _explicit(replace(_hand_written(), **changes))

    @pytest.mark.parametrize(
        "changes",
        [
            {"window": ElementDescription(area_in_m2=4.0, u_value_in_watt_per_m2_per_kelvin=1.0)},
            {"window": ElementDescription(area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=1.0), "solar_windows": ()},
            {"solar_windows": (replace(_hand_written().solar_windows[0], area_in_m2=0.0),)},
            {"sky_facing_surfaces": (_flat_roof(area_in_m2=112.5), *_walls())},
            {"sky_facing_surfaces": (_flat_roof(area_in_m2=87.5), *_walls())},
            {"sky_facing_surfaces": (_flat_roof(external_shading_reduction_factor=0.0, sky_view_reduction_factor=0.0), *_walls())},
            {"conditioned_air_volume_in_m3": 180.0},
            {"conditioned_air_volume_in_m3": 600.0},
        ],
        ids=[
            "at_the_window_margin", "no_window_at_all", "windows_stated_without_sun", "most_surface", "least_surface",
            "ceiling_under_an_attic", "lowest_rooms", "highest_rooms",
        ],
    )
    def test_what_a_real_building_can_have_is_accepted(self, changes: Dict[str, Any]) -> None:
        """The ends of the margins pass, and so does a house whose windows get no sun because the file says so."""
        changed = replace(_hand_written(), **changes)
        assert _explicit(changed).description == changed

    def test_a_file_with_a_contradiction_is_refused_before_the_run(self, tmp_path: Path) -> None:
        """The reader of the energy-system file reports the same sentence."""
        description = {**_wire_description(), "solar_windows": []}
        with pytest.raises(EnergySystemError, match=r"window\.area_in_m2 is 27\.1, but solar_windows is empty"):
            _build_with_building(tmp_path, {"config": {"description": description, "technical_room_location": "HEATED_ZONE"}})

    def test_no_tabula_row_contradicts_itself(self) -> None:
        """A record states every TABULA building as a description, so the margins must accept every row that derives.

        The 121 district rows (``DE.DistrictM``) state no area at all, so no building can be derived from them, and 21 rows
        do not say how their roof is inclined.
        """
        codes = [code for code in TabulaBuildingDerivation.read_housing_reference_dataframe()["Code_BuildingVariant"].unique() if isinstance(code, str)]
        accepted = refused_roofs = 0
        for code in codes:
            try:
                description = TabulaBuildingDerivation(BuildingConfig.for_tabula_code(name="House", building_code=code)).description
            except ZeroDivisionError:
                continue
            except UnclearRoofError:
                refused_roofs += 1
                continue
            description.refuse_contradictions(building=code)
            accepted += 1
        assert (accepted, refused_roofs) == (2832, 21)


@pytest.mark.base
class TestTheEnergySystemReader:
    """A ``description`` block in a file: read as a description, refused inside, its technical room pinned."""

    def test_an_explicit_building_in_a_config_block_and_by_its_constructor_is_built(self, tmp_path: Path) -> None:
        """Both spellings give the same description, and the explicit building writes no TABULA reference KPI."""
        config_block = {"description": _wire_description(), "technical_room_location": "HEATED_ZONE"}
        by_block = _build_with_building(tmp_path / "block", {"config": config_block})
        by_constructor = _build_with_building(tmp_path / "constructor", {"constructor": {"for_description": config_block}})

        description = by_block.configured.config_of("building").description
        assert description == _tabula().record_view().description
        assert by_constructor.configured.config_of("building").description == description
        names = [entry.name for entry in _building_of(by_block).get_building_kpis_from_model_parameters([])]
        assert TABULA_REFERENCE_KPI not in names and "Building heating load" in names

    @pytest.mark.parametrize("where", ["description", "window"])
    def test_an_unknown_key_inside_the_description_is_refused(self, tmp_path: Path, where: str) -> None:
        """A misspelt key inside ``description`` or one of its windows is refused, never ignored."""
        description = _wire_description()
        (description if where == "description" else description["solar_windows"][0])["area_m2"] = 1.0
        with pytest.raises(EnergySystemError, match="area_m2"):
            _build_with_building(tmp_path, {"config": {"description": description, "technical_room_location": "HEATED_ZONE"}})

    def test_an_explicit_building_without_its_technical_room_is_refused(self, tmp_path: Path) -> None:
        """The law that reads the row's cellar refuses an explicit building and names the two locations."""
        with pytest.raises(EnergySystemError, match="'heated_zone' or 'unheated_space'"):
            _build_with_building(tmp_path, {"config": {"description": _wire_description()}})


@pytest.mark.base
class TestTheRecordView:
    """What a realized record states for a building."""

    def test_a_tabula_building_is_stated_as_its_description(self) -> None:
        """The code, the class and the overrides become ``None``; the description's source names all three."""
        config = _tabula(absolute_conditioned_floor_area_in_m2=150.0)
        view = config.record_view()

        assert view.description == TabulaBuildingDerivation(config).description
        assert view.description is not None
        assert (CODE in view.description.source, "medium" in view.description.source) == (True, True)
        assert "absolute_conditioned_floor_area_in_m2 = 150" in view.description.source
        assert all(getattr(view, name) is None for name in ("building_code", "building_heat_capacity_class", *BuildingConfig.TABULA_OVERRIDE_FIELDS))
        assert config.building_code == CODE

    def test_no_override_of_the_row_stays_beside_the_description(self) -> None:
        """Fails if the record keeps an override: every one is set here, the floor area or, in its place, the base area.

        The description must already hold what the overrides did, so the view computes the same model parameters.
        """
        overrides: Dict[str, Any] = {name: float(value) for value, name in enumerate(BuildingConfig.TABULA_OVERRIDE_FIELDS, start=1)}
        overrides.update({name: 0.2 for name in overrides if "u_value" in name})
        overrides.update({"absolute_conditioned_floor_area_in_m2": 150.0, "total_base_area_in_m2": 80.0, "facade_area_in_m2": 160.0})
        for the_other_area in ("absolute_conditioned_floor_area_in_m2", "total_base_area_in_m2"):
            stated: Dict[str, Any] = {**overrides, the_other_area: None}
            config = replace(_tabula(), **stated)

            view = config.record_view()

            assert [name for name in BuildingConfig.TABULA_OVERRIDE_FIELDS if getattr(view, name) is not None] == []
            assert (view.building_code, view.building_heat_capacity_class) == (None, None)
            assert (
                BuildingModelParameters(view).max_thermal_building_demand_in_watt == BuildingModelParameters(config).max_thermal_building_demand_in_watt
            )
            assert view.description is not None and view.description.number_of_apartments == overrides["number_of_apartments"]

    def test_an_explicit_building_and_any_other_configuration_are_stated_as_they_are(self) -> None:
        """The default of ``ConfigBase`` is the configuration itself."""
        explicit = _explicit(_hand_written())
        assert explicit.record_view() is explicit
        assert ConfigBase.record_view(_tabula()).building_code == CODE


def _digests_of_the_tables(directory: Path) -> Dict[str, str]:
    """The hash of every result table of a run, by file name."""
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(directory.glob("*.csv"))}


@pytest.mark.base
@pytest.mark.parametrize(
    "building_entry",
    [
        {"config": {"description": _hand_written().to_dict(), "technical_room_location": "HEATED_ZONE"}},  # type: ignore[attr-defined]
        {
            "constructor": {"for_tabula_code": {"building_code": CODE, "absolute_conditioned_floor_area_in_m2": 150.0}},
            "config": {"facade_u_value_in_watt_per_m2_per_kelvin": 0.8, "window_area_in_m2": 20.0},
        },
    ],
    ids=["stated_building", "tabula_building_with_overrides"],
)
def test_one_simulated_day_and_its_record_run_again_give_the_same_tables(tmp_path: Path, building_entry: Dict[str, Any]) -> None:
    """A stated building runs, and the record of either kind, which states a description, reproduces its run to the last digit."""
    first, second = tmp_path / "first", tmp_path / "second"
    run_energy_system(_mockup_with_building(tmp_path, building_entry), PARAMETERS, result_directory=str(first))
    record = first / "realized.energy_system.yaml"
    building = yaml.safe_load(record.read_text(encoding="utf-8"))["components"]["building"]["config"]
    run_energy_system(record, PARAMETERS, result_directory=str(second), rerun=True)

    tables = _digests_of_the_tables(first)
    assert building["building_code"] is None and building["description"]["window"]["area_in_m2"] == 20.0
    assert len(tables) >= 60 and _digests_of_the_tables(second) == tables
