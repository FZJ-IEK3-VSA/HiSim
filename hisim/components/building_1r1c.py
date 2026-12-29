"""Simplified single-zone building component following the 1R1C thermal network approach.

Models one uniform thermal zone with a single thermal capacity and one lumped thermal
conductance to ambient air, plus azimuth-averaged solar heat gains through vertical windows.
"""

import math
from dataclasses import dataclass
from enum import Enum
from typing import ClassVar

import numpy as np
from dataclasses_json import dataclass_json

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.simulationparameters import SimulationParameters


class HullPart(str, Enum):
    """Building envelope elements tracked by the 1R1C heat-loss model."""

    FLOOR = "floor"
    WALL = "wall"
    ROOF = "roof"
    WINDOWS = "windows"
    DOOR = "door"


class HeatCapacityClass(str, Enum):
    """ISO 13790 Table 12 specific thermal mass classes for buildings."""

    VERY_LIGHT = "very light"
    LIGHT = "light"
    MEDIUM = "medium"
    HEAVY = "heavy"
    VERY_HEAVY = "very heavy"


class IntegrationMethod(str, Enum):
    """Time-integration schemes supported for the 1R1C thermal ODE."""

    ANALYTICAL = "analytical"
    TRAPEZOIDAL_RULE = "trapezoidal_rule"
    EXPLICIT = "explicit"


@dataclass
class Building1R1CState:
    """Thermal state carried by Building1R1C from one time step into the next."""

    indoor_air_temperature_in_celsius: float

    def clone(self) -> "Building1R1CState":
        """Return an independent copy of this thermal state."""
        return Building1R1CState(indoor_air_temperature_in_celsius=self.indoor_air_temperature_in_celsius)


@dataclass_json
@dataclass
class Building1R1CConfig(cp.ConfigBase):
    """Configuration for the 1R1C single-zone building thermal component.

    Attributes:
        thermal_capacity_in_joule_per_kelvin: Total effective thermal capacity of the building zone, in J/K.
        u_values_in_watt_per_m2_per_kelvin: Envelope U-values keyed by HullPart value, in W/(m^2*K).
        areas_in_m2: Envelope areas keyed by HullPart value, in m^2.
        use_correction_factor: Whether to apply the empirical heat-loss correction factor k_c.
        building_name: Identifier separating multiple buildings in the same simulation.
        name: Component display name used in reports and logs.
        target_temperature_in_celsius: Indoor heating target and initial zone temperature, in °C.
        solar_gain_reduction_factor: Combined dimensionless reduction factor for window solar gains.
        air_volume_in_m3: Interior ventilated air volume, in m^3.
        air_exchange_rate_per_hour: Ventilation air exchange rate, in h^-1.
        air_heat_capacity_in_watt_hour_per_m3_per_kelvin: Volumetric heat capacity of air, in Wh/(m^3*K).
    """

    DEFAULT_TARGET_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 20.0
    # Combined default: glazing g-value (0.65) * non-perpendicular incidence (0.9)
    # * glazed area fraction (0.7) * external shading (0.7).
    DEFAULT_SOLAR_GAIN_REDUCTION_FACTOR: ClassVar[float] = 0.65 * 0.9 * 0.7 * 0.7
    DEFAULT_AIR_EXCHANGE_RATE_PER_HOUR: ClassVar[float] = 0.5
    # Standard volumetric heat capacity of air at ~20 °C per DIN EN ISO 13790 (rho * c_p / 3600).
    AIR_VOLUMETRIC_HEAT_CAPACITY_IN_WATT_HOUR_PER_M3_PER_KELVIN: ClassVar[float] = 0.34
    DEFAULT_WINDOW_TO_WALL_RATIO: ClassVar[float] = 0.2
    DEFAULT_ROOF_SLOPE_IN_DEGREES: ClassVar[float] = 42.0
    DEFAULT_DOOR_U_VALUE_IN_WATT_PER_M2_PER_KELVIN: ClassVar[float] = 1.0
    DEFAULT_DOOR_AREA_IN_M2: ClassVar[float] = 2.0
    # Typical storey height used to estimate air volume from living area.
    DEFAULT_ROOM_HEIGHT_IN_METERS: ClassVar[float] = 2.8
    # Ratio of interior air volume to gross envelope volume, accounting for wall and slab thickness.
    NET_TO_GROSS_VOLUME_FACTOR: ClassVar[float] = 0.8
    # Ground-coupling temperature reduction factor b_tr for floor slabs against ground.
    FLOOR_HEAT_LOSS_FACTOR: ClassVar[float] = 0.5

    thermal_capacity_in_joule_per_kelvin: float
    u_values_in_watt_per_m2_per_kelvin: dict[str, float]
    areas_in_m2: dict[str, float]
    use_correction_factor: bool

    building_name: str
    name: str
    target_temperature_in_celsius: float
    solar_gain_reduction_factor: float

    air_volume_in_m3: float
    air_exchange_rate_per_hour: float
    air_heat_capacity_in_watt_hour_per_m3_per_kelvin: float

    @classmethod
    def get_main_classname(cls) -> str:
        """Return the fully qualified class name of the component configured by this class."""
        return str(Building1R1C.get_full_classname())

    @classmethod
    def get_default_config(cls, building_name: str = "BUI1") -> "Building1R1CConfig":
        """Return a default single-family house configuration for Building1R1C."""
        return cls(
            thermal_capacity_in_joule_per_kelvin=HeatCapacityClass.MEDIUM.value,
            u_values_in_watt_per_m2_per_kelvin={
                HullPart.FLOOR.value: 0.3, HullPart.WALL.value: 0.3, HullPart.ROOF.value: 0.2,
                HullPart.WINDOWS.value: 1.1, HullPart.DOOR.value: cls.DEFAULT_DOOR_U_VALUE_IN_WATT_PER_M2_PER_KELVIN,
            },
            areas_in_m2={
                HullPart.FLOOR.value: 80.0, HullPart.WALL.value: 160.0, HullPart.ROOF.value: 100.0,
                HullPart.WINDOWS.value: 32.0, HullPart.DOOR.value: cls.DEFAULT_DOOR_AREA_IN_M2,
            },
            building_name=building_name,
            living_area_in_m2=120.0,
        )

    def __init__(
        self,
        thermal_capacity_in_joule_per_kelvin: float | str,
        u_values_in_watt_per_m2_per_kelvin: dict[str, float | None] | list[float | None] | None = None,
        areas_in_m2: dict[str, float | None] | list[float | None] | None = None,
        use_correction_factor: bool = True,
        building_name: str = "BUI1",
        name: str = "Building1R1C",
        target_temperature_in_celsius: float = DEFAULT_TARGET_TEMPERATURE_IN_CELSIUS,
        solar_gain_reduction_factor: float = DEFAULT_SOLAR_GAIN_REDUCTION_FACTOR,
        air_volume_in_m3: float | None = None,
        air_exchange_rate_per_hour: float = DEFAULT_AIR_EXCHANGE_RATE_PER_HOUR,
        window_to_wall_ratio: float = DEFAULT_WINDOW_TO_WALL_RATIO,
        roof_slope_in_degrees: float = DEFAULT_ROOF_SLOPE_IN_DEGREES,
        **kwargs: float,
    ) -> None:
        """Build and validate a 1R1C building configuration from explicit or derived envelope parameters.

        U-values and areas can be passed as dicts keyed by HullPart values, ordered lists
        (floor, wall, roof, windows, door), or omitted in favor of ``<part>_u_value`` and
        ``<part>_area`` keyword arguments. Optional door, windows, and roof entries receive
        documented physical defaults when omitted.

        Args:
            thermal_capacity_in_joule_per_kelvin: Zone thermal capacity in J/K, or a
                HeatCapacityClass string paired with ``living_area_in_m2``.
            u_values_in_watt_per_m2_per_kelvin: Hull U-values in W/(m^2*K), or None for kwargs.
            areas_in_m2: Hull surface areas in m^2, or None for kwargs.
            use_correction_factor: Whether to apply the empirical heat-loss correction factor.
            building_name: Building identifier for multi-building simulations.
            name: Component display name.
            target_temperature_in_celsius: Target and initial indoor temperature, in °C.
            solar_gain_reduction_factor: Combined dimensionless reduction factor in [0, 1].
            air_volume_in_m3: Interior air volume in m^3; estimated if None.
            air_exchange_rate_per_hour: Ventilation air exchange rate, in h^-1.
            window_to_wall_ratio: Ratio used to derive window area from wall area when omitted.
            roof_slope_in_degrees: Roof pitch in degrees in [0, 90), used when roof area is omitted.
            **kwargs: Optional ``living_area_in_m2`` (m^2) and per-part ``<part>_u_value`` / ``<part>_area``.

        Raises:
            TypeError: If an input has an unsupported type or a required keyword argument is missing.
            KeyError: If an unknown heat capacity class is given.
            ValueError: If any physical parameter violates its valid bounds.
        """
        super().__init__(name=name, building_name=building_name)
        self._validate_scalar_parameters(
            target_temperature_in_celsius, solar_gain_reduction_factor,
            air_exchange_rate_per_hour, window_to_wall_ratio, roof_slope_in_degrees,
        )
        self.target_temperature_in_celsius = float(target_temperature_in_celsius)
        self.solar_gain_reduction_factor = float(solar_gain_reduction_factor)
        self.use_correction_factor = use_correction_factor
        self.air_exchange_rate_per_hour = float(air_exchange_rate_per_hour)
        self.air_heat_capacity_in_watt_hour_per_m3_per_kelvin = (
            self.AIR_VOLUMETRIC_HEAT_CAPACITY_IN_WATT_HOUR_PER_M3_PER_KELVIN
        )
        self.thermal_capacity_in_joule_per_kelvin = self._resolve_thermal_capacity_in_joule_per_kelvin(
            thermal_capacity_in_joule_per_kelvin, kwargs
        )

        raw_u_values = self._normalize_hull_input(u_values_in_watt_per_m2_per_kelvin, "u_value", kwargs)
        raw_areas = self._normalize_hull_input(areas_in_m2, "area", kwargs)
        self.u_values_in_watt_per_m2_per_kelvin = self._finalize_u_values(raw_u_values)
        self.areas_in_m2 = self._finalize_areas(raw_areas, window_to_wall_ratio, roof_slope_in_degrees)

        if air_volume_in_m3 is not None:
            if not math.isfinite(air_volume_in_m3) or air_volume_in_m3 <= 0.0:
                raise ValueError(f"air_volume_in_m3 must be finite and > 0, got {air_volume_in_m3}")
            self.air_volume_in_m3 = float(air_volume_in_m3)
        else:
            self.air_volume_in_m3 = self._estimate_air_volume_in_m3(self.areas_in_m2, kwargs)

        total_htc = self.compute_total_heat_transfer_coefficient_in_watt_per_kelvin()
        if not math.isfinite(total_htc) or total_htc <= 0.0:
            raise ValueError(f"Total heat transfer coefficient must be finite and > 0 W/K, got {total_htc} W/K.")

    @staticmethod
    def _validate_scalar_parameters(
        target_temperature_in_celsius: float,
        solar_gain_reduction_factor: float,
        air_exchange_rate_per_hour: float,
        window_to_wall_ratio: float,
        roof_slope_in_degrees: float,
    ) -> None:
        """Validate scalar configuration parameters against their physical bounds."""
        if not math.isfinite(target_temperature_in_celsius):
            raise ValueError(f"target_temperature_in_celsius must be finite, got {target_temperature_in_celsius}")
        if not math.isfinite(solar_gain_reduction_factor) or not 0.0 <= solar_gain_reduction_factor <= 1.0:
            raise ValueError(f"solar_gain_reduction_factor must be in [0, 1], got {solar_gain_reduction_factor}")
        if not math.isfinite(air_exchange_rate_per_hour) or air_exchange_rate_per_hour < 0.0:
            raise ValueError(f"air_exchange_rate_per_hour must be finite and >= 0, got {air_exchange_rate_per_hour}")
        if not math.isfinite(window_to_wall_ratio) or window_to_wall_ratio < 0.0:
            raise ValueError(f"window_to_wall_ratio must be finite and >= 0, got {window_to_wall_ratio}")
        if not math.isfinite(roof_slope_in_degrees) or not 0.0 <= roof_slope_in_degrees < 90.0:
            raise ValueError(f"roof_slope_in_degrees must be in [0, 90), got {roof_slope_in_degrees}")

    @staticmethod
    def _resolve_thermal_capacity_in_joule_per_kelvin(
        thermal_capacity_in_joule_per_kelvin: float | str, kwargs: dict[str, float]
    ) -> float:
        """Resolve and validate the building thermal capacity, in J/K, from a number or class name."""
        if isinstance(thermal_capacity_in_joule_per_kelvin, (float, int)) and not isinstance(
            thermal_capacity_in_joule_per_kelvin, bool
        ):
            capacity = float(thermal_capacity_in_joule_per_kelvin)
        elif isinstance(thermal_capacity_in_joule_per_kelvin, str):
            classes = Building1R1C.get_heat_capacity_classes_in_joule_per_m2_per_kelvin()
            if thermal_capacity_in_joule_per_kelvin not in classes:
                raise KeyError(f"Unknown heat capacity class: {thermal_capacity_in_joule_per_kelvin!r}.")
            if "living_area_in_m2" not in kwargs:
                raise TypeError("Heat capacity class was provided without 'living_area_in_m2' keyword argument.")
            living_area_in_m2 = float(kwargs["living_area_in_m2"])
            if not math.isfinite(living_area_in_m2) or living_area_in_m2 <= 0.0:
                raise ValueError(f"living_area_in_m2 must be finite and > 0, got {living_area_in_m2}")
            capacity = Building1R1C.get_heat_capacity_by_living_area_in_joule_per_kelvin(
                living_area_in_m2, thermal_capacity_in_joule_per_kelvin
            )
        else:
            raise TypeError(
                f"Parameter 'thermal_capacity_in_joule_per_kelvin' must be float, int, or str, "
                f"got {type(thermal_capacity_in_joule_per_kelvin)}"
            )
        if not math.isfinite(capacity) or capacity <= 0.0:
            raise ValueError(f"thermal_capacity_in_joule_per_kelvin must be finite and > 0, got {capacity}")
        return capacity

    @classmethod
    def _normalize_hull_input(
        cls, raw_input: dict[str, float | None] | list[float | None] | None, mode: str, kwargs: dict[str, float]
    ) -> dict[str, float | None]:
        """Convert a hull-part dict, list, or kwargs specification into a fresh dictionary."""
        hull_keys = [part.value for part in HullPart]
        if raw_input is None:
            return cls.fill_dict_from_kwargs(mode, kwargs)
        if isinstance(raw_input, dict):
            return dict(raw_input)
        if isinstance(raw_input, list):
            if len(raw_input) > len(hull_keys):
                raise ValueError(f"Expected at most {len(hull_keys)} entries for '{mode}s', got {len(raw_input)}.")
            if mode == "u_value" and len(raw_input) < 4:
                raise ValueError(f"Expected 4 or 5 entries for 'u_values', got {len(raw_input)}.")
            # Copy caller list so the original sequence is never mutated.
            padded: list[float | None] = list(raw_input) + [None] * (len(hull_keys) - len(raw_input))
            return {hp: padded[idx] for idx, hp in enumerate(hull_keys)}
        raise TypeError(f"Unsupported type for '{mode}s': {type(raw_input)}")

    @classmethod
    def _finalize_u_values(cls, raw_u_values: dict[str, float | None]) -> dict[str, float]:
        """Apply door default and validate non-negative finite U-values in W/(m^2*K) for every hull part."""
        result: dict[str, float] = {}
        for part in HullPart:
            key = part.value
            val = raw_u_values.get(key)
            if val is None:
                if part is HullPart.DOOR:
                    val = cls.DEFAULT_DOOR_U_VALUE_IN_WATT_PER_M2_PER_KELVIN
                else:
                    raise ValueError(f"Missing required U-value for hull part '{key}'.")
            numeric_val = float(val)
            if not math.isfinite(numeric_val) or numeric_val < 0.0:
                raise ValueError(f"U-value for '{key}' must be finite and >= 0, got {numeric_val}")
            result[key] = numeric_val
        return result

    @classmethod
    def _finalize_areas(
        cls, raw_areas: dict[str, float | None], window_to_wall_ratio: float, roof_slope_in_degrees: float
    ) -> dict[str, float]:
        """Derive optional areas and validate non-negative finite areas in m^2 for every hull part."""
        floor_raw = raw_areas.get(HullPart.FLOOR.value)
        wall_raw = raw_areas.get(HullPart.WALL.value)
        if floor_raw is None:
            raise ValueError("Missing required area for hull part 'floor'.")
        if wall_raw is None:
            raise ValueError("Missing required area for hull part 'wall'.")
        floor_area, wall_area = float(floor_raw), float(wall_raw)
        if not math.isfinite(floor_area) or floor_area < 0.0:
            raise ValueError(f"Area for 'floor' must be finite and >= 0, got {floor_area}")
        if not math.isfinite(wall_area) or wall_area < 0.0:
            raise ValueError(f"Area for 'wall' must be finite and >= 0, got {wall_area}")

        door_raw = raw_areas.get(HullPart.DOOR.value)
        windows_raw = raw_areas.get(HullPart.WINDOWS.value)
        roof_raw = raw_areas.get(HullPart.ROOF.value)
        result = {
            HullPart.FLOOR.value: floor_area,
            HullPart.WALL.value: wall_area,
            HullPart.ROOF.value: (
                floor_area / math.cos(math.radians(roof_slope_in_degrees)) if roof_raw is None else float(roof_raw)
            ),
            HullPart.WINDOWS.value: wall_area * window_to_wall_ratio if windows_raw is None else float(windows_raw),
            HullPart.DOOR.value: cls.DEFAULT_DOOR_AREA_IN_M2 if door_raw is None else float(door_raw),
        }
        for key, numeric_val in result.items():
            if not math.isfinite(numeric_val) or numeric_val < 0.0:
                raise ValueError(f"Area for '{key}' must be finite and >= 0, got {numeric_val}")
        return result

    @classmethod
    def _estimate_air_volume_in_m3(cls, areas_in_m2: dict[str, float], kwargs: dict[str, float]) -> float:
        """Estimate the interior air volume, in m^3, from living area or floor and wall areas."""
        if "living_area_in_m2" in kwargs:
            living_area_in_m2 = float(kwargs["living_area_in_m2"])
            if not math.isfinite(living_area_in_m2) or living_area_in_m2 <= 0.0:
                raise ValueError(f"living_area_in_m2 must be finite and > 0, got {living_area_in_m2}")
            return living_area_in_m2 * cls.DEFAULT_ROOM_HEIGHT_IN_METERS
        floor_area, wall_area = areas_in_m2[HullPart.FLOOR.value], areas_in_m2[HullPart.WALL.value]
        if floor_area <= 0.0 or wall_area <= 0.0:
            raise ValueError(
                f"Cannot infer air_volume_in_m3 unless floor and wall areas are > 0 m^2 "
                f"(got floor={floor_area}, wall={wall_area}); provide air_volume_in_m3 explicitly."
            )
        # Approximate a square footprint to derive storey height from wall and floor area.
        circumference_in_m = 4.0 * math.sqrt(floor_area)
        height_in_m = wall_area / circumference_in_m
        return floor_area * height_in_m * cls.NET_TO_GROSS_VOLUME_FACTOR

    @staticmethod
    def fill_dict_from_kwargs(mode: str, kwargs: dict[str, float]) -> dict[str, float | None]:
        """Extract hull-part U-values or areas from keyword arguments into a HullPart-keyed dictionary.

        Args:
            mode: Suffix specifying the quantity type, either ``"u_value"`` or ``"area"``.
            kwargs: Keyword arguments passed to ``Building1R1CConfig.__init__``.

        Returns:
            Dictionary mapping every HullPart string value to a float or None (for defaultable parts).

        Raises:
            TypeError: If a mandatory ``<part>_<mode>`` keyword argument is missing.
        """
        optional_keys = {
            f"{HullPart.DOOR.value}_u_value", f"{HullPart.DOOR.value}_area",
            f"{HullPart.ROOF.value}_area", f"{HullPart.WINDOWS.value}_area",
        }
        result: dict[str, float | None] = {}
        for part in HullPart:
            key = f"{part.value}_{mode}"
            if key in kwargs:
                result[part.value] = float(kwargs[key])
            elif key in optional_keys:
                result[part.value] = None
            else:
                raise TypeError(
                    f"Building1R1CConfig __init__: '{mode}s' is None, but no value was provided for required kwarg '{key}'."
                )
        return result

    def compute_total_heat_transfer_coefficient_in_watt_per_kelvin(
        self,
        areas_in_m2: dict[str, float] | None = None,
        u_values_in_watt_per_m2_per_kelvin: dict[str, float] | None = None,
    ) -> float:
        """Return the lumped transmission and ventilation heat transfer coefficient, in W/K.

        Sums ``A * U`` over wall, roof, windows, and door, weights floor losses by
        ``FLOOR_HEAT_LOSS_FACTOR`` (0.5) for ground coupling, and adds ventilation heat loss.
        """
        areas = self.areas_in_m2 if areas_in_m2 is None else areas_in_m2
        u_values = self.u_values_in_watt_per_m2_per_kelvin if u_values_in_watt_per_m2_per_kelvin is None else u_values_in_watt_per_m2_per_kelvin
        transmission = sum(
            areas[part.value] * u_values[part.value] * (self.FLOOR_HEAT_LOSS_FACTOR if part is HullPart.FLOOR else 1.0)
            for part in HullPart
        )
        # Unit check: (Wh / (m^3 * K)) * m^3 * (1 / h) = W / K.
        ventilation = (
            self.air_heat_capacity_in_watt_hour_per_m3_per_kelvin * self.air_volume_in_m3 * self.air_exchange_rate_per_hour
        )
        return transmission + ventilation


class Building1R1C(cp.Component):
    """Single-zone 1R1C thermal building component with solar gains through vertical windows.

    Models one uniform thermal capacity connected to outside air through a single lumped
    heat transfer coefficient (transmission plus ventilation). Supports analytical, trapezoidal,
    and explicit Euler time integration of the zone temperature ODE.

    Inputs:
        TemperatureOutside: Ambient air temperature, in °C (mandatory).
        ThermalPowerDelivered: Space heating power from a heat distribution system, in W (optional).
        HeatingByResidents: Internal heat gains from occupants, in W (optional).
        HeatingByDevices: Internal heat gains from household appliances, in W (optional).
        ApparentZenith: Solar zenith angle, in degrees (optional).
        DirectNormalIrradiance: Direct normal solar irradiance, in W/m^2 (optional).
        DirectNormalIrradianceExtra: Extraterrestrial direct normal irradiance, in W/m^2 (optional).
        DiffuseHorizontalIrradiance: Diffuse horizontal solar irradiance, in W/m^2 (optional).
        GlobalHorizontalIrradiance: Global horizontal solar irradiance, in W/m^2 (optional).

    Outputs:
        TheoreticalThermalBuildingDemand: Heating power needed to hold or reach target temperature, in W.
        TemperatureIndoorAir: Indoor zone temperature at the end of the current time step, in °C.
        TemperatureIndoorAirAtStartOfStepInCelsius: Indoor zone temperature at the start of the step, in °C.
        SolarGainThroughWindows: Net thermal solar gain entering through windows, in W.

    Attributes:
        total_heat_transfer_coefficient_in_watt_per_kelvin: Unadjusted transmission + ventilation conductance, in W/K.
        time_constant_in_seconds: Thermal cooldown time constant ``C / H``, in s.
        heat_loss_correction_factor: Empirical correction factor ``k_c`` applied to ``H`` (1.0 when disabled).
    """

    SECONDS_PER_HOUR: ClassVar[float] = 3600.0
    # ISO 13790 Table 12 specific thermal capacities per unit living area, in J/(m^2*K).
    HEAT_CAPACITY_CLASSES_IN_JOULE_PER_M2_PER_KELVIN: ClassVar[dict[str, float]] = {
        HeatCapacityClass.VERY_LIGHT.value: 8.0e4,
        HeatCapacityClass.LIGHT.value: 1.1e5,
        HeatCapacityClass.MEDIUM.value: 1.65e5,
        HeatCapacityClass.HEAVY.value: 2.6e5,
        HeatCapacityClass.VERY_HEAVY.value: 3.7e5,
    }
    # Empirical correction curve fitted against 480 buildings comparing 1R1C vs 5R1C annual demand
    # (R^2 = 0.86, RMSE = 0.054): overestimation_ratio = A * exp(-tau_hours / B) + C.
    EMPIRICAL_CORRECTION_A: ClassVar[float] = 1.5320096
    EMPIRICAL_CORRECTION_B_IN_HOURS: ClassVar[float] = 3.7337019
    EMPIRICAL_CORRECTION_C: ClassVar[float] = 1.05360277

    TemperatureOutside: ClassVar[str] = "TemperatureOutside"
    ThermalPowerDelivered: ClassVar[str] = "ThermalPowerDelivered"
    HeatingByResidents: ClassVar[str] = "HeatingByResidents"
    HeatingByDevices: ClassVar[str] = "HeatingByDevices"
    ApparentZenith: ClassVar[str] = "ApparentZenith"
    DirectNormalIrradiance: ClassVar[str] = "DirectNormalIrradiance"
    DirectNormalIrradianceExtra: ClassVar[str] = "DirectNormalIrradianceExtra"
    DiffuseHorizontalIrradiance: ClassVar[str] = "DiffuseHorizontalIrradiance"
    GlobalHorizontalIrradiance: ClassVar[str] = "GlobalHorizontalIrradiance"

    TheoreticalThermalBuildingDemand: ClassVar[str] = "TheoreticalThermalBuildingDemand"
    TemperatureIndoorAir: ClassVar[str] = "TemperatureIndoorAir"
    TemperatureIndoorAirAtStartOfStepInCelsius: ClassVar[str] = "TemperatureIndoorAirAtStartOfStepInCelsius"
    SolarGainThroughWindows: ClassVar[str] = "SolarGainThroughWindows"

    config: Building1R1CConfig
    my_simulation_parameters: SimulationParameters
    state: Building1R1CState
    previous_state: Building1R1CState
    input_channels: dict[str, cp.ComponentInput]
    output_channels: dict[str, cp.ComponentOutput]
    total_heat_transfer_coefficient_in_watt_per_kelvin: float
    time_constant_in_seconds: float
    heat_loss_correction_factor: float

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: Building1R1CConfig,
        my_display_config: cp.DisplayConfig | None = None,
    ) -> None:
        """Initialize the 1R1C building component, its thermal parameters, state, and I/O channels.

        Args:
            my_simulation_parameters: Simulation timing and global execution settings.
            config: Validated Building1R1CConfig (use Building1R1CConfig.get_default_config() for a default).
            my_display_config: Optional display configuration for reports and webtool visibility.
        """
        display_config = cp.DisplayConfig() if my_display_config is None else my_display_config
        self.config = config
        self.my_simulation_parameters = my_simulation_parameters
        self.component_name = self.get_component_name()
        super().__init__(
            name=self.component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=display_config,
        )
        self.total_heat_transfer_coefficient_in_watt_per_kelvin = self.get_total_heat_transfer_coefficient_in_watt_per_kelvin()
        self.time_constant_in_seconds = (
            self.config.thermal_capacity_in_joule_per_kelvin / self.total_heat_transfer_coefficient_in_watt_per_kelvin
        )
        self.heat_loss_correction_factor = (
            self.calc_heat_loss_correction_factor(self.time_constant_in_seconds) if self.config.use_correction_factor else 1.0
        )
        self.state = Building1R1CState(indoor_air_temperature_in_celsius=config.target_temperature_in_celsius)
        self.previous_state = self.state.clone()

        self.input_channels = {}
        self.output_channels = {}
        self._add_inputs_and_outputs()
        self.add_default_connections(self.get_default_connections_from_weather())
        self.add_default_connections(self.get_default_connections_from_occupancy())
        self.add_default_connections(self.get_default_connections_from_utsp_occupancy())
        self.add_default_connections(self.get_default_connections_from_hds())

    def _add_inputs_and_outputs(self) -> None:
        """Register all component input and output channels on this instance."""
        input_specs: list[tuple[str, lt.LoadTypes, lt.Units, bool]] = [
            (self.TemperatureOutside, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, True),
            (self.ThermalPowerDelivered, lt.LoadTypes.HEATING, lt.Units.WATT, False),
            (self.HeatingByResidents, lt.LoadTypes.HEATING, lt.Units.WATT, False),
            (self.HeatingByDevices, lt.LoadTypes.HEATING, lt.Units.WATT, False),
            (self.ApparentZenith, lt.LoadTypes.ANY, lt.Units.DEGREES, False),
            (self.DirectNormalIrradiance, lt.LoadTypes.IRRADIANCE, lt.Units.WATT_PER_SQUARE_METER, False),
            (self.DirectNormalIrradianceExtra, lt.LoadTypes.IRRADIANCE, lt.Units.WATT_PER_SQUARE_METER, False),
            (self.DiffuseHorizontalIrradiance, lt.LoadTypes.IRRADIANCE, lt.Units.WATT_PER_SQUARE_METER, False),
            (self.GlobalHorizontalIrradiance, lt.LoadTypes.IRRADIANCE, lt.Units.WATT_PER_SQUARE_METER, False),
        ]
        output_specs: list[tuple[str, lt.LoadTypes, lt.Units, str]] = [
            (
                self.TheoreticalThermalBuildingDemand, lt.LoadTypes.HEATING, lt.Units.WATT,
                "Theoretical heating power needed to keep or raise the building to target temperature, in W.",
            ),
            (
                self.TemperatureIndoorAir, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS,
                "Indoor air temperature of the building zone at the end of the time step, in °C.",
            ),
            (
                self.TemperatureIndoorAirAtStartOfStepInCelsius, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS,
                "Indoor air temperature of the building zone at the start of the time step, in °C.",
            ),
            (
                self.SolarGainThroughWindows, lt.LoadTypes.HEATING, lt.Units.WATT,
                "Net thermal solar power gained through windows, in W.",
            ),
        ]
        for field_name, load_type, unit, mandatory in input_specs:
            self.input_channels[field_name] = self.add_input(self.component_name, field_name, load_type, unit, mandatory)
        for field_name, load_type, unit, description in output_specs:
            self.output_channels[field_name] = self.add_output(
                self.component_name, field_name, load_type, unit, output_description=description
            )

    @staticmethod
    def get_default_connections_from_weather() -> list[cp.ComponentConnection]:
        """Return default input connections from the Weather component."""
        weather_fields = (
            Building1R1C.ApparentZenith,
            Building1R1C.DirectNormalIrradiance,
            Building1R1C.DirectNormalIrradianceExtra,
            Building1R1C.DiffuseHorizontalIrradiance,
            Building1R1C.GlobalHorizontalIrradiance,
            Building1R1C.TemperatureOutside,
        )
        return [cp.ComponentConnection(field, "Weather", field) for field in weather_fields]

    @staticmethod
    def get_default_connections_from_hds() -> list[cp.ComponentConnection]:
        """Return default input connections from the HeatDistribution component."""
        return [cp.ComponentConnection(Building1R1C.ThermalPowerDelivered, "HeatDistribution", "ThermalPowerDelivered")]

    @staticmethod
    def get_default_connections_from_occupancy() -> list[cp.ComponentConnection]:
        """Return default internal heat-gain connections from the LpgHousehold occupancy component."""
        return [
            cp.ComponentConnection(Building1R1C.HeatingByResidents, "LpgHousehold", "HeatingByResidents"),
            cp.ComponentConnection(Building1R1C.HeatingByDevices, "LpgHousehold", "HeatingByDevices"),
        ]

    @staticmethod
    def get_default_connections_from_utsp_occupancy() -> list[cp.ComponentConnection]:
        """Return default internal heat-gain connections from the UtspLpgConnector occupancy component."""
        return [
            cp.ComponentConnection(Building1R1C.HeatingByResidents, "UtspLpgConnector", "HeatingByResidents"),
            cp.ComponentConnection(Building1R1C.HeatingByDevices, "UtspLpgConnector", "HeatingByDevices"),
        ]

    def get_total_heat_transfer_coefficient_in_watt_per_kelvin(
        self,
        areas_in_m2: dict[str, float] | None = None,
        u_values_in_watt_per_m2_per_kelvin: dict[str, float] | None = None,
    ) -> float:
        """Return the unadjusted total heat transfer coefficient of the building, in W/K."""
        return self.config.compute_total_heat_transfer_coefficient_in_watt_per_kelvin(
            areas_in_m2=areas_in_m2, u_values_in_watt_per_m2_per_kelvin=u_values_in_watt_per_m2_per_kelvin
        )

    @staticmethod
    def get_heat_capacity_by_living_area_in_joule_per_kelvin(
        living_area_in_m2: float, capacity_class: str = HeatCapacityClass.MEDIUM.value
    ) -> float:
        """Return the zone thermal capacity, in J/K, from living area and ISO 13790 mass class.

        Args:
            living_area_in_m2: Heated living floor area, in m^2.
            capacity_class: One of the HeatCapacityClass string values.

        Returns:
            Building thermal capacity, in J/K.

        Raises:
            ValueError: If living_area_in_m2 is not finite and positive.
            KeyError: If capacity_class is not a recognized ISO 13790 class.
        """
        if not math.isfinite(living_area_in_m2) or living_area_in_m2 <= 0.0:
            raise ValueError(f"living_area_in_m2 must be finite and > 0, got {living_area_in_m2}")
        return Building1R1C.HEAT_CAPACITY_CLASSES_IN_JOULE_PER_M2_PER_KELVIN[capacity_class] * living_area_in_m2

    @staticmethod
    def get_heat_capacity_classes_in_joule_per_m2_per_kelvin() -> dict[str, float]:
        """Return a copy of the ISO 13790 Table 12 specific heat capacity classes, in J/(m^2*K)."""
        return dict(Building1R1C.HEAT_CAPACITY_CLASSES_IN_JOULE_PER_M2_PER_KELVIN)

    @staticmethod
    def calc_heat_loss_correction_factor(time_constant_in_seconds: float) -> float:
        """Return the dimensionless empirical correction factor k_c reducing 1R1C loss overestimation.

        Args:
            time_constant_in_seconds: Building cooldown time constant ``C / H``, in s.

        Returns:
            Dimensionless correction factor ``k_c`` in (0, 1).

        Raises:
            ValueError: If time_constant_in_seconds is not finite and positive.
        """
        if not math.isfinite(time_constant_in_seconds) or time_constant_in_seconds <= 0.0:
            raise ValueError(f"time_constant_in_seconds must be finite and > 0, got {time_constant_in_seconds}")
        time_constant_in_hours = time_constant_in_seconds / Building1R1C.SECONDS_PER_HOUR
        overestimation_ratio = float(
            Building1R1C.EMPIRICAL_CORRECTION_A
            * np.exp(-time_constant_in_hours / Building1R1C.EMPIRICAL_CORRECTION_B_IN_HOURS)
            + Building1R1C.EMPIRICAL_CORRECTION_C
        )
        return 1.0 / overestimation_ratio

    def i_save_state(self) -> None:
        """Checkpoint the current thermal state for fixed-point iteration rollback."""
        self.previous_state = self.state.clone()

    def i_restore_state(self) -> None:
        """Restore the thermal state from the start-of-step checkpoint."""
        self.state = self.previous_state.clone()

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Perform post-step sanity checks; no additional checks required for this component."""

    def i_prepare_simulation(self) -> None:
        """Prepare component before the time-step loop; no precomputation required."""

    def write_to_report(self) -> list[str]:
        """Return human-readable configuration lines for the simulation report."""
        return [
            f"Building 1R1C model: {self.config.name}",
            f"Building name: {self.config.building_name}",
            f"U-values [W/(m^2*K)]: {self.config.u_values_in_watt_per_m2_per_kelvin}",
            f"Areas [m^2]: {self.config.areas_in_m2}",
            f"Thermal capacity [J/K]: {self.config.thermal_capacity_in_joule_per_kelvin}",
            f"Air volume [m^3]: {self.config.air_volume_in_m3}",
            f"Air exchange rate [1/h]: {self.config.air_exchange_rate_per_hour}",
            f"Air heat capacity [Wh/(m^3*K)]: {self.config.air_heat_capacity_in_watt_hour_per_m3_per_kelvin}",
            f"Target temperature [°C]: {self.config.target_temperature_in_celsius}",
        ]

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Advance the 1R1C building thermal state by one time step and publish outputs.

        Theoretical heat demand is evaluated from the start-of-step indoor temperature so that it
        remains invariant across fixed-point convergence passes within a time step.
        """
        seconds_per_timestep = self.my_simulation_parameters.seconds_per_timestep
        outside_temp = stsv.get_input_value(self.input_channels[self.TemperatureOutside])
        thermal_delivered = stsv.get_input_value(self.input_channels[self.ThermalPowerDelivered])
        residents_heat = stsv.get_input_value(self.input_channels[self.HeatingByResidents])
        devices_heat = stsv.get_input_value(self.input_channels[self.HeatingByDevices])

        solar_power = self.calc_solar_power_input_in_watt(
            diffuse_horizontal_irradiance_in_watt_per_m2=stsv.get_input_value(self.input_channels[self.DiffuseHorizontalIrradiance]),
            direct_normal_irradiance_in_watt_per_m2=stsv.get_input_value(self.input_channels[self.DirectNormalIrradiance]),
            direct_normal_irradiance_extra_in_watt_per_m2=stsv.get_input_value(self.input_channels[self.DirectNormalIrradianceExtra]),
            global_horizontal_irradiance_in_watt_per_m2=stsv.get_input_value(self.input_channels[self.GlobalHorizontalIrradiance]),
            zenith_angle_in_degrees=stsv.get_input_value(self.input_channels[self.ApparentZenith]),
        )

        start_temp = self.state.indoor_air_temperature_in_celsius
        total_power = thermal_delivered + residents_heat + devices_heat + solar_power
        new_temp = self.calc_new_internal_temperature_in_celsius(total_power, start_temp, outside_temp, seconds_per_timestep)
        heat_demand = self.calc_theoretical_heat_demand_in_watt(start_temp, outside_temp, seconds_per_timestep)

        self.state.indoor_air_temperature_in_celsius = new_temp
        stsv.set_output_value(self.output_channels[self.TheoreticalThermalBuildingDemand], heat_demand)
        stsv.set_output_value(self.output_channels[self.TemperatureIndoorAir], new_temp)
        stsv.set_output_value(self.output_channels[self.TemperatureIndoorAirAtStartOfStepInCelsius], start_temp)
        stsv.set_output_value(self.output_channels[self.SolarGainThroughWindows], solar_power)

    def calc_theoretical_heat_demand_in_watt(
        self,
        indoor_temperature_in_celsius: float,
        outside_temperature_in_celsius: float,
        seconds_per_timestep: int,
        max_heating_rate_in_kelvin_per_hour: float = 1.0,
    ) -> float:
        """Return the heating-only theoretical thermal demand, in W, ignoring internal and solar gains.

        Cooling is not modeled, so the returned demand is clamped to >= 0.0 W.

        Args:
            indoor_temperature_in_celsius: Start-of-step indoor temperature, in °C.
            outside_temperature_in_celsius: Ambient outside air temperature, in °C.
            seconds_per_timestep: Time-step duration, in s.
            max_heating_rate_in_kelvin_per_hour: Maximum heat-up ramp rate, in K/h.

        Returns:
            Non-negative theoretical heating demand, in W.

        Raises:
            ValueError: If temperatures are non-finite, seconds_per_timestep <= 0, or ramp rate < 0.
        """
        if not math.isfinite(indoor_temperature_in_celsius) or not math.isfinite(outside_temperature_in_celsius):
            raise ValueError(
                f"Temperatures must be finite, got indoor={indoor_temperature_in_celsius}, outside={outside_temperature_in_celsius}"
            )
        if seconds_per_timestep <= 0:
            raise ValueError(f"seconds_per_timestep must be > 0, got {seconds_per_timestep}")
        if not math.isfinite(max_heating_rate_in_kelvin_per_hour) or max_heating_rate_in_kelvin_per_hour < 0.0:
            raise ValueError(
                f"max_heating_rate_in_kelvin_per_hour must be finite and >= 0, got {max_heating_rate_in_kelvin_per_hour}"
            )

        thermal_capacity = self.config.thermal_capacity_in_joule_per_kelvin
        effective_htc = self.total_heat_transfer_coefficient_in_watt_per_kelvin * self.heat_loss_correction_factor
        loss_power_in_watt = effective_htc * (indoor_temperature_in_celsius - outside_temperature_in_celsius)
        projected_temperature = indoor_temperature_in_celsius - loss_power_in_watt / thermal_capacity * seconds_per_timestep
        if projected_temperature >= self.config.target_temperature_in_celsius:
            return 0.0

        max_heat_up = max_heating_rate_in_kelvin_per_hour / self.SECONDS_PER_HOUR * seconds_per_timestep
        deficit = self.config.target_temperature_in_celsius - indoor_temperature_in_celsius
        heating_power = thermal_capacity * min(deficit, max_heat_up) / seconds_per_timestep
        return max(0.0, loss_power_in_watt + heating_power)

    def calc_solar_power_input_in_watt(
        self,
        diffuse_horizontal_irradiance_in_watt_per_m2: float,
        direct_normal_irradiance_in_watt_per_m2: float,
        direct_normal_irradiance_extra_in_watt_per_m2: float,
        global_horizontal_irradiance_in_watt_per_m2: float,
        zenith_angle_in_degrees: float,
    ) -> float:
        """Return the net solar thermal gain entering the zone through windows, in W."""
        incident_solar_power = SolarGainsCalculator.calc_total_solar_gains_in_watt(
            diffuse_horizontal_irradiance_in_watt_per_m2=diffuse_horizontal_irradiance_in_watt_per_m2,
            direct_normal_irradiance_in_watt_per_m2=direct_normal_irradiance_in_watt_per_m2,
            direct_normal_irradiance_extra_in_watt_per_m2=direct_normal_irradiance_extra_in_watt_per_m2,
            global_horizontal_irradiance_in_watt_per_m2=global_horizontal_irradiance_in_watt_per_m2,
            zenith_angle_in_degrees=zenith_angle_in_degrees,
            window_area_in_m2=self.config.areas_in_m2[HullPart.WINDOWS.value],
        )
        return incident_solar_power * self.config.solar_gain_reduction_factor

    def calc_new_internal_temperature_in_celsius(
        self,
        thermal_power_input_in_watt: float,
        previous_indoor_temperature_in_celsius: float,
        outside_temperature_in_celsius: float,
        seconds_per_timestep: int,
        method: str | IntegrationMethod = IntegrationMethod.ANALYTICAL,
    ) -> float:
        """Return the end-of-step indoor zone temperature, in °C, by integrating the 1R1C ODE.

        Solves ``C * dT/dt = P_in - H_eff * (T - T_out)`` using the exact analytical solution,
        implicit trapezoidal rule, or explicit Euler.

        Args:
            thermal_power_input_in_watt: Sum of heating, internal, and solar thermal power inputs, in W.
            previous_indoor_temperature_in_celsius: Indoor temperature at the start of the step, in °C.
            outside_temperature_in_celsius: Ambient outside air temperature, in °C.
            seconds_per_timestep: Time-step duration, in s.
            method: Time-integration scheme (``"analytical"``, ``"trapezoidal_rule"``, or ``"explicit"``).

        Returns:
            Indoor zone temperature at the end of the step, in °C.

        Raises:
            ValueError: If seconds_per_timestep <= 0 or method is unrecognized.
        """
        if seconds_per_timestep <= 0:
            raise ValueError(f"seconds_per_timestep must be > 0, got {seconds_per_timestep}")

        cap = self.config.thermal_capacity_in_joule_per_kelvin
        htc = self.total_heat_transfer_coefficient_in_watt_per_kelvin * self.heat_loss_correction_factor

        if method == IntegrationMethod.ANALYTICAL.value:
            t_eq = thermal_power_input_in_watt / htc + outside_temperature_in_celsius
            decay = math.exp(-(htc / cap) * seconds_per_timestep)
            return (previous_indoor_temperature_in_celsius - t_eq) * decay + t_eq

        if method == IntegrationMethod.TRAPEZOIDAL_RULE.value:
            half_ratio = htc * seconds_per_timestep / (2.0 * cap)
            t_gain = thermal_power_input_in_watt / cap * seconds_per_timestep
            t_amb = outside_temperature_in_celsius * htc / cap * seconds_per_timestep
            return (previous_indoor_temperature_in_celsius * (1.0 - half_ratio) + t_gain + t_amb) / (1.0 + half_ratio)

        if method == IntegrationMethod.EXPLICIT.value:
            t_gain = thermal_power_input_in_watt / cap * seconds_per_timestep
            loss_rate = htc * (previous_indoor_temperature_in_celsius - outside_temperature_in_celsius) / cap
            return previous_indoor_temperature_in_celsius + t_gain - loss_rate * seconds_per_timestep

        raise ValueError(f"Calculation method not recognized: {method!r}")


class SolarGainsCalculator:
    """Static solar irradiance calculator for azimuth-averaged vertical windows.

    Computes plane-of-array beam, sky-diffuse (simplified Perez 1987 model), and isotropic
    ground-reflected irradiance on vertical surfaces averaged uniformly over all azimuth angles.

    Reference: Perez, Seals, Ineichen, Stewart, and Menicucci (1987), "A new simplified version
    of the Perez diffuse irradiance model for tilted surfaces", Solar Energy 39(3).
    """

    # Standard EN ISO 52010-1:2017 ground albedo, matching the 5R1C Building Window.ALBEDO.
    ALBEDO: ClassVar[float] = 0.2
    # Vertical surface view factor to the ground and sky: (1 - cos(90°)) / 2 = (1 + cos(90°)) / 2 = 0.5.
    VERTICAL_VIEW_FACTOR: ClassVar[float] = 0.5
    # Perez (1987) clearness constant kappa for zenith angle in radians.
    PEREZ_KAPPA: ClassVar[float] = 1.041
    # Cap zenith at 85° in 1/cos(z) and tan(z) to avoid singular blow-up near the horizon.
    MAX_ZENITH_IN_RADIANS: ClassVar[float] = math.radians(85.0)
    # Perez (1987) Table 1 brightness coefficients ordered by ascending upper epsilon bound.
    PEREZ_1987_COEFFICIENTS: ClassVar[
        tuple[tuple[float | None, tuple[float, float, float, float, float, float]], ...]
    ] = (
        (1.056, (0.041, 0.621, -0.105, -0.040, 0.074, -0.031)),
        (1.253, (0.054, 0.966, -0.166, -0.016, 0.114, -0.045)),
        (1.586, (0.227, 0.866, -0.250, 0.069, -0.002, -0.062)),
        (2.134, (0.486, 0.670, -0.373, 0.148, -0.137, -0.056)),
        (3.230, (0.819, 0.106, -0.465, 0.268, -0.497, -0.029)),
        (5.980, (1.020, -0.260, -0.514, 0.306, -0.804, 0.046)),
        (10.08, (1.009, -0.708, -0.433, 0.287, -1.286, 0.166)),
        (None, (0.936, -1.121, -0.352, 0.226, -2.449, 0.383)),
    )

    @staticmethod
    def calc_total_solar_gains_in_watt(
        diffuse_horizontal_irradiance_in_watt_per_m2: float,
        direct_normal_irradiance_in_watt_per_m2: float,
        direct_normal_irradiance_extra_in_watt_per_m2: float,
        global_horizontal_irradiance_in_watt_per_m2: float,
        zenith_angle_in_degrees: float,
        window_area_in_m2: float,
    ) -> float:
        """Return total incident solar power on azimuth-averaged vertical windows, in W.

        Sums direct beam, Perez sky-diffuse, and isotropic ground-reflected irradiance and
        multiplies by ``window_area_in_m2``.
        """
        zenith_rad = math.radians(zenith_angle_in_degrees)
        direct = SolarGainsCalculator.calc_direct_irradiance_in_watt_per_m2(
            direct_normal_irradiance_in_watt_per_m2, zenith_rad
        )
        diffuse = SolarGainsCalculator.calc_diffuse_irradiance_in_watt_per_m2(
            diffuse_horizontal_irradiance_in_watt_per_m2,
            direct_normal_irradiance_in_watt_per_m2,
            direct_normal_irradiance_extra_in_watt_per_m2,
            zenith_rad,
        )
        ground = SolarGainsCalculator.calc_ground_reflected_irradiance_in_watt_per_m2(
            global_horizontal_irradiance_in_watt_per_m2
        )
        return (direct + diffuse + ground) * window_area_in_m2

    @staticmethod
    def calc_direct_irradiance_in_watt_per_m2(
        direct_normal_irradiance_in_watt_per_m2: float, zenith_angle_in_radians: float
    ) -> float:
        """Return azimuth-averaged direct beam irradiance on a vertical surface, in W/m^2.

        Returns 0.0 when ``dni <= 0`` or the sun is at or below the horizon (``z >= pi/2``).
        """
        if (
            direct_normal_irradiance_in_watt_per_m2 <= 0.0
            or zenith_angle_in_radians <= 0.0
            or zenith_angle_in_radians >= math.pi / 2.0
        ):
            return 0.0
        return float(direct_normal_irradiance_in_watt_per_m2 * math.sin(zenith_angle_in_radians) / math.pi)

    @staticmethod
    def calc_ground_reflected_irradiance_in_watt_per_m2(
        global_horizontal_irradiance_in_watt_per_m2: float, albedo: float = ALBEDO
    ) -> float:
        """Return isotropic ground-reflected irradiance ``0.5 * albedo * GHI`` on a vertical surface, in W/m^2."""
        if global_horizontal_irradiance_in_watt_per_m2 <= 0.0 or albedo <= 0.0:
            return 0.0
        return SolarGainsCalculator.VERTICAL_VIEW_FACTOR * albedo * global_horizontal_irradiance_in_watt_per_m2

    @staticmethod
    def calc_diffuse_irradiance_in_watt_per_m2(
        diffuse_horizontal_irradiance_in_watt_per_m2: float,
        direct_normal_irradiance_in_watt_per_m2: float,
        direct_normal_irradiance_extra_in_watt_per_m2: float,
        zenith_angle_in_radians: float,
    ) -> float:
        """Return azimuth-averaged sky-diffuse irradiance on a vertical surface, in W/m^2.

        Implements Eq. 9 of Perez et al. (1987) for a vertical plane averaged over all azimuths,
        falling back to isotropic diffuse (``0.5 * dhi``) when ``dni_e <= 0`` or ``z >= pi/2``.
        """
        if diffuse_horizontal_irradiance_in_watt_per_m2 <= 0.0:
            return 0.0
        if direct_normal_irradiance_extra_in_watt_per_m2 <= 0.0 or zenith_angle_in_radians >= math.pi / 2.0:
            return SolarGainsCalculator.VERTICAL_VIEW_FACTOR * diffuse_horizontal_irradiance_in_watt_per_m2

        f1, f2 = SolarGainsCalculator.get_f1_and_f2(
            diffuse_horizontal_irradiance_in_watt_per_m2,
            direct_normal_irradiance_in_watt_per_m2,
            direct_normal_irradiance_extra_in_watt_per_m2,
            zenith_angle_in_radians,
        )
        capped_zenith = min(SolarGainsCalculator.MAX_ZENITH_IN_RADIANS, max(0.0, zenith_angle_in_radians))
        diffuse_irradiance = diffuse_horizontal_irradiance_in_watt_per_m2 * (
            SolarGainsCalculator.VERTICAL_VIEW_FACTOR * (1.0 - f1) + math.tan(capped_zenith) / math.pi * f1 + f2
        )
        return max(0.0, float(diffuse_irradiance))

    @staticmethod
    def get_f1_and_f2(
        diffuse_horizontal_irradiance_in_watt_per_m2: float,
        direct_normal_irradiance_in_watt_per_m2: float,
        direct_normal_irradiance_extra_in_watt_per_m2: float,
        zenith_angle_in_radians: float,
    ) -> tuple[float, float]:
        """Return the dimensionless Perez circumsolar (F1 >= 0) and horizon (F2) brightness coefficients."""
        epsilon = SolarGainsCalculator.calc_epsilon(
            diffuse_horizontal_irradiance_in_watt_per_m2, direct_normal_irradiance_in_watt_per_m2, zenith_angle_in_radians
        )
        delta = SolarGainsCalculator.calc_delta(
            diffuse_horizontal_irradiance_in_watt_per_m2,
            direct_normal_irradiance_extra_in_watt_per_m2,
            zenith_angle_in_radians,
        )
        f11, f12, f13, f21, f22, f23 = SolarGainsCalculator.get_fij_params(epsilon)
        f1 = f11 + f12 * delta + f13 * zenith_angle_in_radians
        f2 = f21 + f22 * delta + f23 * zenith_angle_in_radians
        return max(0.0, f1), f2

    @staticmethod
    def calc_epsilon(
        diffuse_horizontal_irradiance_in_watt_per_m2: float,
        direct_normal_irradiance_in_watt_per_m2: float,
        zenith_angle_in_radians: float,
    ) -> float:
        """Return the dimensionless Perez sky clearness index epsilon (>= 1.0).

        Raises:
            ValueError: If diffuse_horizontal_irradiance_in_watt_per_m2 <= 0.
        """
        if diffuse_horizontal_irradiance_in_watt_per_m2 <= 0.0:
            raise ValueError(
                f"diffuse_horizontal_irradiance_in_watt_per_m2 must be > 0, got {diffuse_horizontal_irradiance_in_watt_per_m2}"
            )
        ratio = (
            diffuse_horizontal_irradiance_in_watt_per_m2 + max(0.0, direct_normal_irradiance_in_watt_per_m2)
        ) / diffuse_horizontal_irradiance_in_watt_per_m2
        kappa_z3 = SolarGainsCalculator.PEREZ_KAPPA * (max(0.0, zenith_angle_in_radians) ** 3)
        return (ratio + kappa_z3) / (1.0 + kappa_z3)

    @staticmethod
    def calc_delta(
        diffuse_horizontal_irradiance_in_watt_per_m2: float,
        direct_normal_irradiance_extra_in_watt_per_m2: float,
        zenith_angle_in_radians: float,
    ) -> float:
        """Return the dimensionless Perez sky brightness index delta (>= 0.0).

        Returns 0.0 when ``dni_e <= 0`` or ``dhi <= 0`` to avoid division by zero.
        """
        if direct_normal_irradiance_extra_in_watt_per_m2 <= 0.0 or diffuse_horizontal_irradiance_in_watt_per_m2 <= 0.0:
            return 0.0
        capped_zenith = min(SolarGainsCalculator.MAX_ZENITH_IN_RADIANS, max(0.0, zenith_angle_in_radians))
        air_mass = 1.0 / math.cos(capped_zenith)
        return diffuse_horizontal_irradiance_in_watt_per_m2 * air_mass / direct_normal_irradiance_extra_in_watt_per_m2

    @staticmethod
    def get_fij_params(epsilon: float) -> tuple[float, float, float, float, float, float]:
        """Return the six Perez (1987) brightness coefficients ``(f11, f12, f13, f21, f22, f23)`` for epsilon.

        Raises:
            ValueError: If epsilon is non-finite or less than 1.0.
        """
        if not math.isfinite(epsilon) or epsilon < 1.0:
            raise ValueError(f"Perez sky clearness epsilon must be finite and >= 1.0, got {epsilon}")
        for upper_bound, coefficients in SolarGainsCalculator.PEREZ_1987_COEFFICIENTS:
            if upper_bound is None or epsilon < upper_bound:
                return coefficients
        raise RuntimeError(f"No Perez coefficient bin matched epsilon={epsilon}")
