"""Unit and simulation tests for the 1R1C building component and solar gains calculator."""

import math

import numpy as np
import pvlib
import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components.building_1r1c import (
    Building1R1C,
    Building1R1CConfig,
    HeatCapacityClass,
    HullPart,
    IntegrationMethod,
    SolarGainsCalculator,
)
from hisim.simulationparameters import SimulationParameters


def _make_standard_config(
    use_correction_factor: bool = True,
    building_name: str = "test",
) -> Building1R1CConfig:
    """Build a deterministic 1R1C building configuration for unit tests."""
    return Building1R1CConfig(
        thermal_capacity_in_joule_per_kelvin=1.65e5 * 50.0,
        u_values_in_watt_per_m2_per_kelvin={
            HullPart.FLOOR.value: 0.2,
            HullPart.WALL.value: 0.3,
            HullPart.ROOF.value: 0.2,
            HullPart.WINDOWS.value: 1.1,
            HullPart.DOOR.value: 1.0,
        },
        areas_in_m2={
            HullPart.FLOOR.value: 60.0,
            HullPart.WALL.value: 100.0,
            HullPart.ROOF.value: 80.0,
            HullPart.WINDOWS.value: 20.0,
            HullPart.DOOR.value: 2.0,
        },
        use_correction_factor=use_correction_factor,
        building_name=building_name,
        name="Building1R1C",
        target_temperature_in_celsius=20.0,
        solar_gain_reduction_factor=0.3,
        air_volume_in_m3=200.0,
        air_exchange_rate_per_hour=0.5,
    )


def _wire_building_stsv(
    building: Building1R1C,
) -> tuple[cp.SingleTimeStepValues, dict[str, int]]:
    """Wire every input and output channel of a Building1R1C instance into a SingleTimeStepValues."""
    slot_indices: dict[str, int] = {}
    next_index = 0
    for channel_name, input_channel in building.input_channels.items():
        stub_output = cp.ComponentOutput(
            object_name="StubSource",
            field_name=channel_name,
            load_type=input_channel.loadtype,
            unit=input_channel.unit,
        )
        stub_output.global_index = next_index
        input_channel.source_output = stub_output
        slot_indices[f"in:{channel_name}"] = next_index
        next_index += 1

    for channel_name, output_channel in building.output_channels.items():
        output_channel.global_index = next_index
        slot_indices[f"out:{channel_name}"] = next_index
        next_index += 1

    return cp.SingleTimeStepValues(next_index), slot_indices


# ================================================================================================
# ===== SolarGainsCalculator unit tests ==========================================================
# ================================================================================================


@pytest.mark.parametrize(
    ("epsilon", "expected_f11", "expected_f21"),
    [
        (1.000, 0.041, -0.040),
        (1.055, 0.041, -0.040),
        (1.056, 0.054, -0.016),
        (1.253, 0.227, 0.069),
        (1.586, 0.486, 0.148),
        (2.134, 0.819, 0.268),
        (3.230, 1.020, 0.306),
        (5.980, 1.009, 0.287),
        (10.08, 0.936, 0.226),
        (25.00, 0.936, 0.226),
    ],
)
def test_perez_fij_params_selects_expected_bin(
    epsilon: float, expected_f11: float, expected_f21: float
) -> None:
    """Catches inverted or shifted Perez 1987 sky-clearness bin lookups."""
    f11, _, _, f21, _, _ = SolarGainsCalculator.get_fij_params(epsilon)
    assert math.isclose(f11, expected_f11, abs_tol=1e-9)
    assert math.isclose(f21, expected_f21, abs_tol=1e-9)


def test_perez_fij_params_rejects_invalid_epsilon() -> None:
    """Catches silent acceptance of unphysical epsilon < 1 or NaN in get_fij_params."""
    with pytest.raises(ValueError, match="epsilon"):
        SolarGainsCalculator.get_fij_params(0.99)
    with pytest.raises(ValueError, match="epsilon"):
        SolarGainsCalculator.get_fij_params(math.nan)


def test_calc_epsilon_and_delta_hand_calculated() -> None:
    """Catches formula or unit errors in Perez sky clearness epsilon and brightness delta."""
    zenith_rad = math.radians(60.0)
    dhi = 100.0
    dni = 400.0
    dni_e = 1367.0

    kappa_z3 = 1.041 * (zenith_rad**3)
    expected_epsilon = (5.0 + kappa_z3) / (1.0 + kappa_z3)
    assert math.isclose(
        SolarGainsCalculator.calc_epsilon(dhi, dni, zenith_rad),
        expected_epsilon,
        rel_tol=1e-9,
    )

    expected_delta = dhi * (1.0 / math.cos(zenith_rad)) / dni_e
    assert math.isclose(
        SolarGainsCalculator.calc_delta(dhi, dni_e, zenith_rad),
        expected_delta,
        rel_tol=1e-9,
    )


def test_calc_epsilon_rejects_non_positive_dhi() -> None:
    """Catches division by zero if calc_epsilon is called directly with dhi <= 0."""
    with pytest.raises(ValueError, match="diffuse_horizontal_irradiance"):
        SolarGainsCalculator.calc_epsilon(0.0, 500.0, math.radians(45.0))


def test_calc_delta_returns_zero_when_dni_extra_missing() -> None:
    """Catches ZeroDivisionError when optional DirectNormalIrradianceExtra is unconnected (0 W/m^2)."""
    assert SolarGainsCalculator.calc_delta(150.0, 0.0, math.radians(60.0)) == 0.0
    assert SolarGainsCalculator.calc_delta(150.0, -10.0, math.radians(60.0)) == 0.0
    assert SolarGainsCalculator.calc_delta(0.0, 1367.0, math.radians(60.0)) == 0.0


def test_get_f1_and_f2_hand_calculated_and_clamped() -> None:
    """Catches errors in Perez F1/F2 assembly or missing non-negativity clamp on F1."""
    zenith_rad = math.radians(70.0)
    dhi = 80.0
    dni = 600.0
    dni_e = 1410.0
    epsilon = SolarGainsCalculator.calc_epsilon(dhi, dni, zenith_rad)
    delta = SolarGainsCalculator.calc_delta(dhi, dni_e, zenith_rad)
    # epsilon ~ 3.588 -> bin (3.230, 5.980): [1.020, -0.260, -0.514, 0.306, -0.804, 0.046]
    assert 3.230 <= epsilon < 5.980
    expected_f1 = max(0.0, 1.020 - 0.260 * delta - 0.514 * zenith_rad)
    expected_f2 = 0.306 - 0.804 * delta + 0.046 * zenith_rad
    f1, f2 = SolarGainsCalculator.get_f1_and_f2(dhi, dni, dni_e, zenith_rad)
    assert math.isclose(f1, expected_f1, rel_tol=1e-9)
    assert math.isclose(f2, expected_f2, rel_tol=1e-9)
    assert f1 >= 0.0


def test_direct_irradiance_matches_exact_formula_and_guards_horizon() -> None:
    """Catches wrong azimuth-average factor or positive beam irradiance when the sun is below the horizon."""
    z_45 = math.radians(45.0)
    expected_45 = 800.0 * math.sin(z_45) / math.pi
    assert math.isclose(
        SolarGainsCalculator.calc_direct_irradiance_in_watt_per_m2(800.0, z_45),
        expected_45,
        rel_tol=1e-9,
    )
    # At or below horizon (z >= 90 deg), direct beam must be strictly 0.
    assert SolarGainsCalculator.calc_direct_irradiance_in_watt_per_m2(100.0, math.radians(90.0)) == 0.0
    assert SolarGainsCalculator.calc_direct_irradiance_in_watt_per_m2(100.0, math.radians(100.0)) == 0.0
    assert SolarGainsCalculator.calc_direct_irradiance_in_watt_per_m2(0.0, z_45) == 0.0
    assert SolarGainsCalculator.calc_direct_irradiance_in_watt_per_m2(800.0, 0.0) == 0.0


def test_ground_reflected_irradiance_uses_standard_albedo() -> None:
    """Catches omitted or mis-scaled ground-reflected irradiance on vertical windows."""
    # Vertical view factor 0.5 * albedo 0.2 * 800 W/m^2 = 80.0 W/m^2.
    assert math.isclose(
        SolarGainsCalculator.calc_ground_reflected_irradiance_in_watt_per_m2(800.0),
        80.0,
        rel_tol=1e-9,
    )
    assert SolarGainsCalculator.calc_ground_reflected_irradiance_in_watt_per_m2(0.0) == 0.0
    assert SolarGainsCalculator.calc_ground_reflected_irradiance_in_watt_per_m2(-50.0) == 0.0


@pytest.mark.parametrize(
    ("zenith_deg", "dni", "dhi", "dni_e"),
    [
        (70.0, 600.0, 80.0, 1410.0),   # clear winter sun
        (60.0, 0.0, 150.0, 1367.0),    # completely overcast
        (45.0, 300.0, 200.0, 1367.0),  # partly cloudy
        (30.0, 800.0, 100.0, 1322.0),  # clear summer noon
    ],
)
def test_diffuse_and_total_irradiance_match_pvlib_azimuth_average(
    zenith_deg: float, dni: float, dhi: float, dni_e: float
) -> None:
    """Catches gross Perez model errors or missing ground reflection against pvlib azimuth average."""
    ghi = dni * math.cos(math.radians(zenith_deg)) + dhi
    azimuths = np.linspace(0.0, 360.0, 360, endpoint=False)
    airmass = pvlib.atmosphere.get_relative_airmass(zenith_deg, model="simple")
    pvlib_diffuse = float(
        np.mean([pvlib.irradiance.perez(90.0, az, dhi, dni, dni_e, zenith_deg, 180.0, airmass) for az in azimuths])
    )
    pvlib_beam = float(
        np.mean(
            [
                max(0.0, dni * math.cos(math.radians(pvlib.irradiance.aoi(90.0, az, zenith_deg, 180.0))))
                for az in azimuths
            ]
        )
    )
    pvlib_ground = float(pvlib.irradiance.get_ground_diffuse(90.0, ghi, albedo=SolarGainsCalculator.ALBEDO))
    pvlib_poa_global = pvlib_beam + pvlib_diffuse + pvlib_ground

    calc_diffuse = SolarGainsCalculator.calc_diffuse_irradiance_in_watt_per_m2(
        dhi, dni, dni_e, math.radians(zenith_deg)
    )
    calc_total_1m2 = SolarGainsCalculator.calc_total_solar_gains_in_watt(
        diffuse_horizontal_irradiance_in_watt_per_m2=dhi,
        direct_normal_irradiance_in_watt_per_m2=dni,
        direct_normal_irradiance_extra_in_watt_per_m2=dni_e,
        global_horizontal_irradiance_in_watt_per_m2=ghi,
        zenith_angle_in_degrees=zenith_deg,
        window_area_in_m2=1.0,
    )
    # Perez 1987 vs pvlib 1990 coefficients agree within ~8% across all sky bins.
    assert math.isclose(calc_diffuse, pvlib_diffuse, rel_tol=0.08)
    assert math.isclose(calc_total_1m2, pvlib_poa_global, rel_tol=0.06)


def test_diffuse_irradiance_falls_back_to_isotropic_without_dni_extra() -> None:
    """Catches crash when diffuse irradiance is positive while extraterrestrial irradiance is 0."""
    result = SolarGainsCalculator.calc_diffuse_irradiance_in_watt_per_m2(
        diffuse_horizontal_irradiance_in_watt_per_m2=160.0,
        direct_normal_irradiance_in_watt_per_m2=0.0,
        direct_normal_irradiance_extra_in_watt_per_m2=0.0,
        zenith_angle_in_radians=math.radians(50.0),
    )
    assert math.isclose(result, 80.0, rel_tol=1e-9)


def test_solar_gains_zero_when_no_radiation() -> None:
    """Catches non-zero phantom solar gains when all irradiance inputs are zero."""
    out = SolarGainsCalculator.calc_total_solar_gains_in_watt(
        diffuse_horizontal_irradiance_in_watt_per_m2=0.0,
        direct_normal_irradiance_in_watt_per_m2=0.0,
        direct_normal_irradiance_extra_in_watt_per_m2=1367.0,
        global_horizontal_irradiance_in_watt_per_m2=0.0,
        zenith_angle_in_degrees=0.0,
        window_area_in_m2=10.0,
    )
    assert out == 0.0


# ================================================================================================
# ===== Building1R1CConfig tests =================================================================
# ================================================================================================


def test_config_default_constructor_produces_valid_config() -> None:
    """Catches regressions in Building1R1CConfig.get_default_config()."""
    config = Building1R1CConfig.get_default_config(building_name="BUI2")
    assert config.building_name == "BUI2"
    assert math.isclose(config.thermal_capacity_in_joule_per_kelvin, 1.65e5 * 120.0)
    assert math.isclose(config.air_volume_in_m3, 120.0 * 2.8)
    assert config.get_main_classname() == Building1R1C.get_full_classname()


def test_config_kwargs_mode_omits_optional_windows_roof_and_door() -> None:
    """Catches typo in optional kwarg lookup (windows_area) or broken kwarg error formatting."""
    config = Building1R1CConfig(
        thermal_capacity_in_joule_per_kelvin=HeatCapacityClass.MEDIUM.value,
        u_values_in_watt_per_m2_per_kelvin=None,
        areas_in_m2=None,
        window_to_wall_ratio=0.25,
        roof_slope_in_degrees=60.0,
        living_area_in_m2=100.0,
        floor_u_value=0.2,
        wall_u_value=0.3,
        roof_u_value=0.25,
        windows_u_value=1.1,
        floor_area=60.0,
        wall_area=120.0,
    )
    assert math.isclose(config.u_values_in_watt_per_m2_per_kelvin[HullPart.DOOR.value], 1.0)
    assert math.isclose(config.areas_in_m2[HullPart.DOOR.value], 2.0)
    assert math.isclose(config.areas_in_m2[HullPart.WINDOWS.value], 30.0)
    assert math.isclose(config.areas_in_m2[HullPart.ROOF.value], 120.0, rel_tol=1e-9)
    assert math.isclose(config.air_volume_in_m3, 280.0)

    # Missing mandatory kwarg must interpolate the exact kwarg name into the error message.
    with pytest.raises(TypeError, match="floor_area"):
        Building1R1CConfig(
            thermal_capacity_in_joule_per_kelvin=1e7,
            u_values_in_watt_per_m2_per_kelvin=[0.2, 0.3, 0.2, 1.1],
            areas_in_m2=None,
            wall_area=100.0,
        )


def test_config_list_inputs_are_not_mutated_in_place() -> None:
    """Catches in-place mutation of caller-supplied U-value and area lists during config init."""
    u_list: list[float | None] = [0.2, 0.3, 0.2, 1.1]
    area_list: list[float | None] = [64.0, 128.0]
    config = Building1R1CConfig(
        thermal_capacity_in_joule_per_kelvin=1e7,
        u_values_in_watt_per_m2_per_kelvin=u_list,
        areas_in_m2=area_list,
    )
    assert len(u_list) == 4
    assert len(area_list) == 2
    assert math.isclose(config.u_values_in_watt_per_m2_per_kelvin[HullPart.DOOR.value], 1.0)
    assert math.isclose(config.areas_in_m2[HullPart.DOOR.value], 2.0)
    # Inferred air volume for square floor=64 (perimeter=32), wall=128 (height=4): 64 * 4 * 0.8 = 204.8 m^3.
    assert math.isclose(config.air_volume_in_m3, 204.8, rel_tol=1e-9)


def test_config_rejects_invalid_physical_bounds() -> None:
    """Catches silent NaN or division-by-zero configurations for invalid physical parameters."""
    valid_u: dict[str, float | None] = {"floor": 0.2, "wall": 0.3, "roof": 0.2, "windows": 1.1, "door": 1.0}
    valid_a: dict[str, float | None] = {"floor": 60.0, "wall": 100.0, "roof": 80.0, "windows": 20.0, "door": 2.0}

    # Zero floor area without explicit air_volume must fail loudly rather than yielding NaN air volume.
    with pytest.raises(ValueError, match="air_volume_in_m3"):
        Building1R1CConfig(
            thermal_capacity_in_joule_per_kelvin=1e7,
            u_values_in_watt_per_m2_per_kelvin=valid_u,
            areas_in_m2={"floor": 0.0, "wall": 100.0, "roof": 80.0, "windows": 20.0, "door": 2.0},
        )
    with pytest.raises(ValueError, match="thermal_capacity"):
        Building1R1CConfig(
            thermal_capacity_in_joule_per_kelvin=0.0,
            u_values_in_watt_per_m2_per_kelvin=valid_u,
            areas_in_m2=valid_a,
        )
    with pytest.raises(ValueError, match="U-value"):
        Building1R1CConfig(
            thermal_capacity_in_joule_per_kelvin=1e7,
            u_values_in_watt_per_m2_per_kelvin={**valid_u, "wall": -0.1},
            areas_in_m2=valid_a,
        )
    with pytest.raises(ValueError, match="Area"):
        Building1R1CConfig(
            thermal_capacity_in_joule_per_kelvin=1e7,
            u_values_in_watt_per_m2_per_kelvin=valid_u,
            areas_in_m2={**valid_a, "wall": -10.0},
            air_volume_in_m3=200.0,
        )
    with pytest.raises(ValueError, match="roof_slope"):
        Building1R1CConfig(
            thermal_capacity_in_joule_per_kelvin=1e7,
            u_values_in_watt_per_m2_per_kelvin=valid_u,
            areas_in_m2=valid_a,
            roof_slope_in_degrees=90.0,
        )
    with pytest.raises(ValueError, match="heat transfer coefficient"):
        Building1R1CConfig(
            thermal_capacity_in_joule_per_kelvin=1e7,
            u_values_in_watt_per_m2_per_kelvin={"floor": 0.0, "wall": 0.0, "roof": 0.0, "windows": 0.0, "door": 0.0},
            areas_in_m2=valid_a,
            air_volume_in_m3=200.0,
            air_exchange_rate_per_hour=0.0,
        )
    with pytest.raises(KeyError, match="Unknown heat capacity class"):
        Building1R1CConfig(
            thermal_capacity_in_joule_per_kelvin="ultra_heavy",
            u_values_in_watt_per_m2_per_kelvin=valid_u,
            areas_in_m2=valid_a,
            living_area_in_m2=100.0,
        )


# ================================================================================================
# ===== Building1R1C static methods & physics tests ==============================================
# ================================================================================================


def test_heat_capacity_lookup_and_living_area_scaling() -> None:
    """Catches wrong ISO 13790 heat capacity class constants or scaling."""
    classes = Building1R1C.get_heat_capacity_classes_in_joule_per_m2_per_kelvin()
    assert math.isclose(classes[HeatCapacityClass.MEDIUM.value], 1.65e5)
    assert math.isclose(
        Building1R1C.get_heat_capacity_by_living_area_in_joule_per_kelvin(120.0, HeatCapacityClass.HEAVY.value),
        2.6e5 * 120.0,
    )
    with pytest.raises(ValueError, match="living_area_in_m2"):
        Building1R1C.get_heat_capacity_by_living_area_in_joule_per_kelvin(0.0)


def test_calc_heat_loss_correction_factor_bounds_and_monotonicity() -> None:
    """Catches broken empirical correction curve coefficients or monotonicity with time constant."""
    k_short = Building1R1C.calc_heat_loss_correction_factor(3600.0)
    k_long = Building1R1C.calc_heat_loss_correction_factor(3600.0 * 24.0 * 10.0)
    assert 0.0 < k_short < k_long < 1.0
    # Hand check at tau = 1 h: 1 / (1.5320096 * exp(-1 / 3.7337019) + 1.05360277) = 0.449439...
    expected_1h = 1.0 / (1.5320096 * math.exp(-1.0 / 3.7337019) + 1.05360277)
    assert math.isclose(k_short, expected_1h, rel_tol=1e-9)
    with pytest.raises(ValueError, match="time_constant_in_seconds"):
        Building1R1C.calc_heat_loss_correction_factor(0.0)


def test_total_heat_transfer_coefficient_matches_hand_calculation() -> None:
    """Catches errors in envelope summation, floor ground-coupling factor 0.5, or ventilation term."""
    config = _make_standard_config()
    params = SimulationParameters.one_day_only(2020, 3600)
    building = Building1R1C(params, config)
    # Hand calculation:
    # floor: 60 * 0.2 * 0.5 = 6.0 W/K
    # wall: 100 * 0.3 = 30.0 W/K
    # roof: 80 * 0.2 = 16.0 W/K
    # windows: 20 * 1.1 = 22.0 W/K
    # door: 2 * 1.0 = 2.0 W/K
    # ventilation: 0.34 * 200 * 0.5 = 34.0 W/K
    # total = 110.0 W/K
    assert math.isclose(building.total_heat_transfer_coefficient_in_watt_per_kelvin, 110.0, rel_tol=1e-12)


def test_calc_new_internal_temperature_all_methods_and_energy_balance() -> None:
    """Catches integration formula errors across analytical, trapezoidal, and explicit methods."""
    config = _make_standard_config(use_correction_factor=False)
    params = SimulationParameters.one_day_only(2020, 3600)
    building = Building1R1C(params, config)
    # C = 8.25e6 J/K, H = 110 W/K, dt = 3600 s.
    t0 = 18.0
    t_out = 0.0
    p_in = 1100.0
    # Equilibrium T_eq = 1100 / 110 + 0 = 10.0 °C.
    # Analytical: (18 - 10) * exp(-110 * 3600 / 8.25e6) + 10 = 8 * exp(-0.048) + 10.
    expected_analytical = 8.0 * math.exp(-0.048) + 10.0
    t_analytical = building.calc_new_internal_temperature_in_celsius(
        p_in, t0, t_out, 3600, method=IntegrationMethod.ANALYTICAL
    )
    t_trapezoidal = building.calc_new_internal_temperature_in_celsius(
        p_in, t0, t_out, 3600, method=IntegrationMethod.TRAPEZOIDAL_RULE
    )
    t_explicit = building.calc_new_internal_temperature_in_celsius(
        p_in, t0, t_out, 3600, method=IntegrationMethod.EXPLICIT
    )
    assert math.isclose(t_analytical, expected_analytical, rel_tol=1e-12)
    assert math.isclose(t_trapezoidal, expected_analytical, abs_tol=1e-4)
    # Explicit Euler: 18 + (1100 - 110 * 18) * 3600 / 8.25e6 = 18 - 0.384 = 17.616 °C.
    assert math.isclose(t_explicit, 17.616, rel_tol=1e-12)

    # Steady-state equilibrium check: P_in = H * (T0 - T_out) keeps temperature exact for all methods.
    p_steady = 110.0 * (20.0 - 0.0)
    for method in IntegrationMethod:
        t_next = building.calc_new_internal_temperature_in_celsius(p_steady, 20.0, 0.0, 3600, method=method)
        assert math.isclose(t_next, 20.0, abs_tol=1e-12)

    with pytest.raises(ValueError, match="not recognized"):
        building.calc_new_internal_temperature_in_celsius(0.0, 20.0, 0.0, 3600, method="runge_kutta")


def test_calc_theoretical_heat_demand_heating_zero_and_non_negative_clamp() -> None:
    """Catches wrong heating demand or negative cooling power returned by calc_theoretical_heat_demand_in_watt."""
    config = _make_standard_config(use_correction_factor=False)
    params = SimulationParameters.one_day_only(2020, 3600)
    building = Building1R1C(params, config)
    # C = 8.25e6 J/K, H = 110 W/K, target = 20.0 °C, dt = 3600 s.
    # At T_in = 19.5 °C, T_out = 0 °C, max_heating_rate = 1.0 K/h:
    # loss = 110 * 19.5 = 2145 W; heat-up = 8.25e6 * 0.5 / 3600 = 1145.8333... W -> total = 3290.8333... W.
    demand = building.calc_theoretical_heat_demand_in_watt(19.5, 0.0, 3600, max_heating_rate_in_kelvin_per_hour=1.0)
    assert math.isclose(demand, 2145.0 + 8.25e6 * 0.5 / 3600.0, rel_tol=1e-9)

    # Above target with warm outside -> 0.0 W (no cooling).
    assert building.calc_theoretical_heat_demand_in_watt(21.0, 25.0, 3600) == 0.0

    # Cold indoor (19 °C < 20 °C), hot outside (30 °C), small max_heating_rate (0.2 K/h):
    # ambient gain exceeds heat-up cap, must clamp to 0.0 W instead of returning negative cooling demand.
    clamped = building.calc_theoretical_heat_demand_in_watt(19.0, 30.0, 3600, max_heating_rate_in_kelvin_per_hour=0.2)
    assert clamped == 0.0

    with pytest.raises(ValueError, match="finite"):
        building.calc_theoretical_heat_demand_in_watt(math.nan, 0.0, 3600)


# ================================================================================================
# ===== Component simulation, iteration safety, and isolation tests ==============================
# ================================================================================================


def test_i_simulate_publishes_outputs_and_solar_gains() -> None:
    """Catches broken channel wiring, missing ground reflection in solar input, or wrong published outputs."""
    config = _make_standard_config(use_correction_factor=False)
    params = SimulationParameters.one_day_only(2020, 3600)
    building = Building1R1C(params, config)
    stsv, slots = _wire_building_stsv(building)

    stsv.values[slots[f"in:{Building1R1C.TemperatureOutside}"]] = 5.0
    stsv.values[slots[f"in:{Building1R1C.ThermalPowerDelivered}"]] = 1500.0
    stsv.values[slots[f"in:{Building1R1C.HeatingByResidents}"]] = 200.0
    stsv.values[slots[f"in:{Building1R1C.HeatingByDevices}"]] = 100.0
    stsv.values[slots[f"in:{Building1R1C.ApparentZenith}"]] = 45.0
    stsv.values[slots[f"in:{Building1R1C.DirectNormalIrradiance}"]] = 500.0
    stsv.values[slots[f"in:{Building1R1C.DirectNormalIrradianceExtra}"]] = 1367.0
    stsv.values[slots[f"in:{Building1R1C.DiffuseHorizontalIrradiance}"]] = 120.0
    stsv.values[slots[f"in:{Building1R1C.GlobalHorizontalIrradiance}"]] = 500.0 * math.cos(math.radians(45.0)) + 120.0

    building.i_simulate(0, stsv, False)

    expected_solar = building.calc_solar_power_input_in_watt(
        diffuse_horizontal_irradiance_in_watt_per_m2=120.0,
        direct_normal_irradiance_in_watt_per_m2=500.0,
        direct_normal_irradiance_extra_in_watt_per_m2=1367.0,
        global_horizontal_irradiance_in_watt_per_m2=500.0 * math.cos(math.radians(45.0)) + 120.0,
        zenith_angle_in_degrees=45.0,
    )
    expected_temp = building.calc_new_internal_temperature_in_celsius(
        thermal_power_input_in_watt=1800.0 + expected_solar,
        previous_indoor_temperature_in_celsius=20.0,
        outside_temperature_in_celsius=5.0,
        seconds_per_timestep=3600,
    )
    expected_demand = building.calc_theoretical_heat_demand_in_watt(20.0, 5.0, 3600)

    assert math.isclose(stsv.values[slots[f"out:{Building1R1C.SolarGainThroughWindows}"]], expected_solar, rel_tol=1e-12)
    assert math.isclose(stsv.values[slots[f"out:{Building1R1C.TemperatureIndoorAir}"]], expected_temp, rel_tol=1e-12)
    assert math.isclose(
        stsv.values[slots[f"out:{Building1R1C.TemperatureIndoorAirAtStartOfStepInCelsius}"]], 20.0, rel_tol=1e-12
    )
    assert math.isclose(
        stsv.values[slots[f"out:{Building1R1C.TheoreticalThermalBuildingDemand}"]], expected_demand, rel_tol=1e-12
    )


def test_iteration_safety_and_fixed_point_convergence() -> None:
    """Catches state corruption across rollback passes or demand oscillation when coupled to a heating loop."""
    config = _make_standard_config(use_correction_factor=True)
    params = SimulationParameters.one_day_only(2020, 3600)
    building = Building1R1C(params, config)
    building.state.indoor_air_temperature_in_celsius = 19.8
    stsv, slots = _wire_building_stsv(building)
    stsv.values[slots[f"in:{Building1R1C.TemperatureOutside}"]] = 0.0

    # Save state, run a trial pass with 5000 W, restore, then run with 1200 W.
    building.i_save_state()
    stsv.values[slots[f"in:{Building1R1C.ThermalPowerDelivered}"]] = 5000.0
    building.i_simulate(0, stsv, False)
    building.i_restore_state()
    stsv.values[slots[f"in:{Building1R1C.ThermalPowerDelivered}"]] = 1200.0
    building.i_simulate(0, stsv, False)
    after_rollback_temp = stsv.values[slots[f"out:{Building1R1C.TemperatureIndoorAir}"]]
    after_rollback_demand = stsv.values[slots[f"out:{Building1R1C.TheoreticalThermalBuildingDemand}"]]

    # Compare against a fresh instance receiving 1200 W directly without the trial pass.
    fresh = Building1R1C(params, config)
    fresh.state.indoor_air_temperature_in_celsius = 19.8
    fresh_stsv, fresh_slots = _wire_building_stsv(fresh)
    fresh_stsv.values[fresh_slots[f"in:{Building1R1C.TemperatureOutside}"]] = 0.0
    fresh_stsv.values[fresh_slots[f"in:{Building1R1C.ThermalPowerDelivered}"]] = 1200.0
    fresh.i_save_state()
    fresh.i_simulate(0, fresh_stsv, False)
    assert math.isclose(after_rollback_temp, fresh_stsv.values[fresh_slots[f"out:{Building1R1C.TemperatureIndoorAir}"]], rel_tol=1e-12)
    assert math.isclose(
        after_rollback_demand,
        fresh_stsv.values[fresh_slots[f"out:{Building1R1C.TheoreticalThermalBuildingDemand}"]],
        rel_tol=1e-12,
    )

    # Fixed-point loop check: feeding TheoreticalThermalBuildingDemand back into ThermalPowerDelivered
    # must converge in 2 passes with constant demand (no pass-to-pass oscillation).
    building.i_restore_state()
    demands: list[float] = []
    delivered = 0.0
    for _ in range(4):
        building.i_restore_state()
        stsv.values[slots[f"in:{Building1R1C.ThermalPowerDelivered}"]] = delivered
        building.i_simulate(0, stsv, False)
        demand = stsv.values[slots[f"out:{Building1R1C.TheoreticalThermalBuildingDemand}"]]
        demands.append(demand)
        delivered = demand
    assert all(math.isclose(d, demands[0], rel_tol=1e-12) for d in demands)


def test_multi_building_channel_isolation() -> None:
    """Catches shared class-level channel dicts where constructing a second building overwrites the first."""
    params = SimulationParameters.one_day_only(2020, 3600)
    params.multiple_buildings = True
    b1 = Building1R1C(params, _make_standard_config(building_name="BUI1"))
    b2 = Building1R1C(params, _make_standard_config(building_name="BUI2"))

    assert b1.input_channels is not b2.input_channels
    assert b1.output_channels is not b2.output_channels
    assert b1.inputs[0] is b1.input_channels[Building1R1C.TemperatureOutside]
    assert b2.inputs[0] is b2.input_channels[Building1R1C.TemperatureOutside]
    assert b1.outputs[0] is b1.output_channels[Building1R1C.TheoreticalThermalBuildingDemand]
    assert b2.outputs[0] is b2.output_channels[Building1R1C.TheoreticalThermalBuildingDemand]
    assert b1.input_channels[Building1R1C.TemperatureOutside].component_name == "BUI1_Building1R1C"
    assert b2.input_channels[Building1R1C.TemperatureOutside].component_name == "BUI2_Building1R1C"


def test_default_connections_and_report() -> None:
    """Catches swapped HDS/occupancy default connections or broken report generation."""
    hds_conns = Building1R1C.get_default_connections_from_hds()
    assert len(hds_conns) == 1
    assert hds_conns[0].target_input_name == Building1R1C.ThermalPowerDelivered
    assert hds_conns[0].source_class_name == "HeatDistribution"
    assert hds_conns[0].source_output_name == "ThermalPowerDelivered"

    occ_conns = Building1R1C.get_default_connections_from_occupancy()
    assert {c.target_input_name for c in occ_conns} == {
        Building1R1C.HeatingByResidents,
        Building1R1C.HeatingByDevices,
    }
    assert all(c.source_class_name == "LpgHousehold" for c in occ_conns)

    utsp_conns = Building1R1C.get_default_connections_from_utsp_occupancy()
    assert all(c.source_class_name == "UtspLpgConnector" for c in utsp_conns)

    weather_conns = Building1R1C.get_default_connections_from_weather()
    weather_targets = {c.target_input_name for c in weather_conns}
    assert Building1R1C.GlobalHorizontalIrradiance in weather_targets
    assert Building1R1C.TemperatureOutside in weather_targets
    assert "Altitude" not in weather_targets
    assert "Azimuth" not in weather_targets

    params = SimulationParameters.one_day_only(2020, 3600)
    building = Building1R1C(params, _make_standard_config())
    report = building.write_to_report()
    assert len(report) >= 9
    assert any("Thermal capacity [J/K]" in line for line in report)
    # Lifecycle no-ops run cleanly without raising.
    building.i_prepare_simulation()
    stsv, _ = _wire_building_stsv(building)
    building.i_doublecheck(0, stsv)
    assert building.output_channels[Building1R1C.TemperatureIndoorAir].load_type == lt.LoadTypes.TEMPERATURE
