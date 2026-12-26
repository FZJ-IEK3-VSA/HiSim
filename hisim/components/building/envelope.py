"""The solar radiation the opaque envelope absorbs and the heat every envelope element radiates to the sky (ISO 13790 11.3).

ISO 13790 Eq. 44 gives the solar heat flow of a building element k as F_sh,k · A_sol,k · I_sol,k − F_r,k · Φ_r,k. For an
opaque surface the collecting area is A_sol,k = α_k · R_se · U_k · A_k (Eq. 46): the share R_se · U_k of the absorbed
radiation that reaches the inside. Every element, the windows and the door included, loses
Φ_r,k = R_se · U_k · A_k · h_r · Δθ_er (Eq. 47) to a sky Δθ_er colder than the air, reduced by its view factor
F_r = (1 + cos β) / 2 (11.4.6) and, for a wall or roof surface, by its sky view reduction factor v. The building's sky term
Φ_sky = Σ_k v_k · F_r,k · Φ_r,k is one number for the whole run.

Symbols: α the solar absorptance, R_se the external surface resistance, U and A the element's U-value and area, h_r the
external radiative heat transfer coefficient, Δθ_er the difference between the outdoor air and the apparent sky
temperature, β the tilt, F_sh the shading reduction factor for external obstacles, v the share of its sky a surface really
sees (1 for a window and the door), I the irradiance on the plane.

Every function is pure: it reads the surfaces and the parameters and nothing else. The solar-gains producer does not
import this module, which imports the building description and with it the building package; the building passes each
surface's F_sh · A_sol to it as a number.
"""

import math
from dataclasses import dataclass
from types import MappingProxyType
from typing import ClassVar, Iterable, Mapping

from hisim.components.building.description import ElementDescription, Range, Ranges, SkyFacingSurfaceDescription, WindowDescription, require_a_number_in_range
from hisim.components.building.summation import left_associated_float_sum


@dataclass(frozen=True)
class EnvelopeRadiationParameters:
    """The four values the absorbed radiation and the sky term compute with, each a default a stated value replaces.

    The defaults are those of ISO 13790 and ISO 6946: α 0.6 (ISO 13790 J.1.4, ISO 52016-1 Table B.29, ASHRAE 140
    case 600), Δθ_er 11 K (ISO 13790 11.4.6, intermediate zones), R_se 0.04 m²K/W (ISO 6946 6.8 Table 7) and
    h_r = 5 ε = 4.5 W/(m²K) with ε = 0.9 (ISO 13790 11.4.6, ISO 6946 Table 5). α is the building's: a surface that states
    its own keeps it.
    """

    #: The solar absorptance α of every opaque surface that states none, dimensionless, from 0 to 1.
    opaque_solar_absorptance: float = 0.6
    #: The difference Δθ_er between the outdoor air and the apparent sky temperature, in K.
    sky_temperature_difference_in_kelvin: float = 11.0
    #: The external surface resistance R_se, in m²K/W.
    external_surface_resistance_in_m2_kelvin_per_watt: float = 0.04
    #: The external radiative heat transfer coefficient h_r, in W/(m²K).
    external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin: float = 4.5

    #: The interval of every field.
    RANGES: ClassVar[Mapping[str, Range]] = MappingProxyType(
        {
            "opaque_solar_absorptance": Ranges.UNIT_INTERVAL,
            "sky_temperature_difference_in_kelvin": Ranges.NOT_NEGATIVE,
            "external_surface_resistance_in_m2_kelvin_per_watt": Ranges.NOT_NEGATIVE,
            "external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin": Ranges.NOT_NEGATIVE,
        }
    )

    def __post_init__(self) -> None:
        """Refuse a value that is not a finite number in its range, naming the field and the value.

        Raises:
            TypeError: If a value is not an ``int`` or a ``float``.
            ValueError: If a value is not finite, negative, or an absorptance above 1.
        """
        for field_name, allowed in self.RANGES.items():
            require_a_number_in_range(type(self).__name__, field_name, getattr(self, field_name), allowed)


def sky_view_factor(tilt_angle_in_degrees: float) -> float:
    """Return the form factor F_r between a plane and the sky, (1 + cos β) / 2: 1 horizontal, 0.5 vertical, 0.854 at 45°.

    ISO 13790 11.4.6 states 1 for a horizontal and 0.5 for a vertical plane; the isotropic sky view factor gives both
    and the values between them.
    """
    return (1.0 + math.cos(math.radians(tilt_angle_in_degrees))) / 2.0


def solar_collecting_area_in_m2(surface: SkyFacingSurfaceDescription, parameters: EnvelopeRadiationParameters) -> float:
    """Return the effective collecting area A_sol,k = α_k · R_se · U_k · A_k of an opaque surface (ISO 13790 Eq. 46), in m².

    α_k is the surface's own solar absorptance where it states one, else the building's. For example, a wall of
    10 m² with U = 1 W/(m²K) and no absorptance of its own collects 0.6 · 0.04 · 1 · 10 = 0.24 m² with the default
    values; unshaded under 500 W/m² it lets in 0.24 · 500 = 120 W.
    """
    absorptance = parameters.opaque_solar_absorptance if surface.solar_absorptance is None else surface.solar_absorptance
    return (
        absorptance
        * parameters.external_surface_resistance_in_m2_kelvin_per_watt
        * surface.u_value_in_watt_per_m2_per_kelvin
        * surface.area_in_m2
    )


def sky_radiation_loss_in_watt(
    area_in_m2: float, u_value_in_watt_per_m2_per_kelvin: float, tilt_angle_in_degrees: float, parameters: EnvelopeRadiationParameters
) -> float:
    """Return F_r · Φ_r, the heat one envelope element loses to the sky (the second term of ISO 13790 Eq. 44), in W.

    Φ_r = R_se · U · A · h_r · Δθ_er is Eq. 47. For example, a wall of 10 m² with U = 1 W/(m²K) has Φ_r =
    0.04 · 1 · 10 · 4.5 · 11 = 19.8 W with the default values and loses 9.9 W vertical, 19.8 W horizontal and 16.9 W at
    45°. The result is positive, a loss.
    """
    extra_heat_flow_to_sky_in_watt = (
        parameters.external_surface_resistance_in_m2_kelvin_per_watt
        * u_value_in_watt_per_m2_per_kelvin
        * area_in_m2
        * parameters.external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin
        * parameters.sky_temperature_difference_in_kelvin
    )
    return sky_view_factor(tilt_angle_in_degrees) * extra_heat_flow_to_sky_in_watt


def building_sky_radiation_loss_in_watt(
    surfaces: Iterable[SkyFacingSurfaceDescription],
    solar_windows: Iterable[WindowDescription],
    window: ElementDescription,
    door: ElementDescription,
    parameters: EnvelopeRadiationParameters,
) -> float:
    """Return the building's sky term Φ_sky = Σ_k v_k · F_r,k · Φ_r,k over its walls, roof, windows and door, in W.

    Each surface radiates at its own tilt with its own U-value, reduced by what hides the sky from it. Each solar window radiates with its own area and tilt
    and the window element's U-value: the area per direction, not the window element's area. The door radiates
    vertically with its own area and U-value.

    Args:
        surfaces: The wall and roof surfaces, also those that see no sky (v_k = 0).
        solar_windows: The windows that receive solar gains, one per direction.
        window: The window element, for its U-value.
        door: The door element.
        parameters: The values the elements compute with.

    Returns:
        The heat the building loses to the sky, positive and constant over the run.
    """
    surfaces_loss = left_associated_float_sum(
        surface.sky_view_reduction_factor
        * sky_radiation_loss_in_watt(surface.area_in_m2, surface.u_value_in_watt_per_m2_per_kelvin, surface.tilt_angle_in_degrees, parameters)
        for surface in surfaces
    )
    windows_loss = left_associated_float_sum(
        sky_radiation_loss_in_watt(solar_window.area_in_m2, window.u_value_in_watt_per_m2_per_kelvin, solar_window.tilt_angle_in_degrees, parameters)
        for solar_window in solar_windows
    )
    door_loss = sky_radiation_loss_in_watt(door.area_in_m2, door.u_value_in_watt_per_m2_per_kelvin, 90.0, parameters)  # the door is vertical
    return surfaces_loss + windows_loss + door_loss
