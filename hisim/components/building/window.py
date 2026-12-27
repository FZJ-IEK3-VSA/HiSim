"""Window solar-gain model used by the Building component.

Part of the ``hisim.components.building`` package split (see the package ``__init__``
for the layout and the RC_BuildingSimulator reference). Holds ``Window``, moved
verbatim from the former single-module ``building.py``.
"""

import math
from typing import ClassVar, Optional

import numpy as np
import pvlib


# =====================================================================================================================================
class Window:
    """Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)."""

    #: Solar reflectivity of the ground in front of the window, which decides the ground-reflected share of
    #: the irradiance on its plane. The default of EN ISO 52010-1:2017, and the value the PV system computes
    #: with (``hisim.components.generic_pv_system.calculation.ALBEDO``, kept equal by
    #: ``tests/test_building_window.py``); stated here because pvlib would otherwise fall back to its own
    #: default of 0.25.
    ALBEDO: ClassVar[float] = 0.2

    def __init__(
        self,
        window_azimuth_angle=None,
        window_tilt_angle=None,
        area=None,
        glass_solar_transmittance=None,
        frame_area_fraction_reduction_factor=None,
        external_shading_vertical_reduction_factor=None,
        nonperpendicular_reduction_factor=None,
    ):
        """Construct all the neccessary attributes."""
        # Angles
        self.window_tilt_angle = window_tilt_angle
        self.window_azimuth_angle = window_azimuth_angle
        self.window_tilt_angle_rad: float = 0

        # Area
        self.area = area

        # Transmittance
        self.glass_solar_transmittance = glass_solar_transmittance
        # Incident Solar Radiation
        self.incident_solar: int

        # Reduction factors
        self.nonperpendicular_reduction_factor = nonperpendicular_reduction_factor
        self.external_shading_vertical_reduction_factor = external_shading_vertical_reduction_factor
        self.frame_area_fraction_reduction_factor = frame_area_fraction_reduction_factor

        self.reduction_factor = (
            glass_solar_transmittance
            * nonperpendicular_reduction_factor
            * external_shading_vertical_reduction_factor
            * (1 - frame_area_fraction_reduction_factor)
        )

        self.reduction_factor_with_area = self.reduction_factor * self.area

    def calc_direct_solar_factor(
        self,
        sun_altitude,
        sun_azimuth,
        apparent_zenith,
    ):
        """Calculate the cosine of the angle of incidence on the window.

        Commented equations, that provide a direct calculation, were derived in:

        Proportion of the radiation incident on the window (cos of the incident ray)
        ref:Quaschning, Volker, and Rolf Hanitsch. "Shade calculations in photovoltaic systems."
        ISES Solar World Conference, Harare. 1995.

        Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)
        """
        sun_altitude_rad = math.radians(sun_altitude)

        aoi = pvlib.irradiance.aoi(
            self.window_tilt_angle,
            self.window_azimuth_angle,
            apparent_zenith,
            sun_azimuth,
        )

        direct_factor = math.cos(aoi) / (math.sin(sun_altitude_rad))

        return direct_factor

    def calc_diffuse_solar_factor(
        self,
    ):
        """Calculate the proportion of diffuse radiation.

        Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)
        """
        self.window_tilt_angle_rad = math.radians(self.window_tilt_angle)
        # Proportion of incident light on the window surface
        return (1 + math.cos(self.window_tilt_angle_rad)) / 2

    @staticmethod
    def irradiance_on_plane_in_watt_per_m2(
        tilt_angle_in_degrees: float,
        azimuth_angle_in_degrees: Optional[float],
        *,
        sun_azimuth_in_degrees: np.ndarray,
        direct_normal_irradiance_in_watt_per_m2: np.ndarray,
        diffuse_horizontal_irradiance_in_watt_per_m2: np.ndarray,
        global_horizontal_irradiance_in_watt_per_m2: np.ndarray,
        direct_normal_irradiance_extra_in_watt_per_m2: np.ndarray,
        apparent_zenith_in_degrees: np.ndarray,
    ) -> np.ndarray:
        """Return the total irradiance on a plane, in W/m², one value per timestep of the weather series.

        Beam, sky-diffuse and ground-reflected share, as ``pvlib.irradiance.get_total_irradiance`` sums them under an
        isotropic sky (ISO 13790:2008, 11.3.2 to 11.4.2; the TABULA calculation method, Loga et al. 2013). A window's
        solar gain is this times its reduction factor and area, a wall's or roof's this times F_sh · A_sol. A horizontal
        plane has no azimuth (``None``) and is passed to pvlib with 0, which cancels at a tilt of 0.

        Args:
            tilt_angle_in_degrees: The plane's tilt against the horizontal, 0 horizontal, 90 vertical.
            azimuth_angle_in_degrees: The plane's azimuth, 180 being south; ``None`` for a horizontal plane.
            sun_azimuth_in_degrees: Azimuth angle of the sun, 180 being south.
            direct_normal_irradiance_in_watt_per_m2: Direct normal irradiance from the weather.
            diffuse_horizontal_irradiance_in_watt_per_m2: Diffuse horizontal irradiance from the weather.
            global_horizontal_irradiance_in_watt_per_m2: Global horizontal irradiance from the weather.
            direct_normal_irradiance_extra_in_watt_per_m2: Extraterrestrial normal irradiance.
            apparent_zenith_in_degrees: Apparent zenith angle of the sun.

        Raises:
            ValueError: When a tilted plane has no azimuth, or when the irradiance on the plane is not a finite number in a timestep, which a gap in one of the
                weather series that enter it causes.
        """
        if azimuth_angle_in_degrees is None and tilt_angle_in_degrees != 0:
            raise ValueError(f"A plane of tilt {tilt_angle_in_degrees}° has no azimuth; only a horizontal plane needs none.")
        irradiance_in_watt_per_m2 = np.asarray(
            pvlib.irradiance.get_total_irradiance(
                tilt_angle_in_degrees,
                0 if azimuth_angle_in_degrees is None else azimuth_angle_in_degrees,
                apparent_zenith_in_degrees,
                sun_azimuth_in_degrees,
                direct_normal_irradiance_in_watt_per_m2,
                global_horizontal_irradiance_in_watt_per_m2,
                diffuse_horizontal_irradiance_in_watt_per_m2,
                direct_normal_irradiance_extra_in_watt_per_m2,
                albedo=Window.ALBEDO,
            )["poa_global"]
        )
        gaps = np.flatnonzero(~np.isfinite(irradiance_in_watt_per_m2))
        if gaps.size:
            gap = gaps[0]
            raise ValueError(
                f"The irradiance on the plane of tilt {tilt_angle_in_degrees}° and azimuth {azimuth_angle_in_degrees}° is not a "
                f"finite number in {gaps.size} timesteps with daylight, first {irradiance_in_watt_per_m2[gap]} from a direct normal "
                f"{direct_normal_irradiance_in_watt_per_m2[gap]}, diffuse horizontal {diffuse_horizontal_irradiance_in_watt_per_m2[gap]} "
                f"and global horizontal {global_horizontal_irradiance_in_watt_per_m2[gap]} W/m² at sun azimuth {sun_azimuth_in_degrees[gap]}° "
                f"and zenith {apparent_zenith_in_degrees[gap]}°. A gap in the weather file carries straight through."
            )
        return irradiance_in_watt_per_m2
