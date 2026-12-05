"""The Building's ``window_shading_device_factor``: shutters, blinds and awnings on the windows' solar gains.

A shading device lets through a share of the sun the glazing alone would, and ISO 13790:2008, 11.4.3 folds that
into the glazing's total solar energy transmittance: g_gl = (1 - f_sh,with) g_gl + f_sh,with g_gl+sh. The
configuration carries the result as one factor on the TABULA row's g_gl_n, averaged over the window area and the
time the devices are closed. These tests pin the two promises: unset, every window keeps the row's value bit for
bit, so no recorded system changes; set, the gains through every window scale by exactly that factor.
"""

import dataclasses
from typing import Tuple

import pytest

from hisim.components.building import Building
from hisim.components.building.solar_gains import WindowGeometry, solar_heat_gain_through_windows
from tests.test_building_one_day_snapshot import OneDaySnapshot

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


def windows_of(factor) -> Tuple[Tuple[WindowGeometry, ...], float]:
    """Return the windows and the TABULA row's g_gl_n of the default snapshot building with one factor configured."""
    config = dataclasses.replace(OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME), window_shading_device_factor=factor)
    building = Building(config=config, my_simulation_parameters=OneDaySnapshot.simulation_parameters())
    return building.window_geometries, building.my_building_information.total_solar_energy_transmittance_for_perpedicular_radiation


@pytest.mark.base
def test_without_a_factor_every_window_keeps_the_rows_transmittance_exactly() -> None:
    """Unset is today's building: the glazing's g is the row's g_gl_n, not a product that rounds differently."""
    windows, row_transmittance = windows_of(None)
    assert windows
    assert all(window.glass_solar_transmittance == float(row_transmittance) for window in windows)


@pytest.mark.base
def test_a_factor_of_one_is_the_building_without_a_factor() -> None:
    """No shading at all gives the same windows, field for field."""
    assert windows_of(1.0)[0] == windows_of(None)[0]


@pytest.mark.base
def test_a_factor_scales_the_transmittance_of_every_window_and_nothing_else() -> None:
    """The factor multiplies g; the angles, the areas and the TABULA reduction factors stay as they were."""
    unshaded, row_transmittance = windows_of(None)
    shaded, _ = windows_of(0.4)
    for before, after in zip(unshaded, shaded):
        assert after.glass_solar_transmittance == float(row_transmittance) * 0.4
        assert dataclasses.replace(after, glass_solar_transmittance=before.glass_solar_transmittance) == before


@pytest.mark.base
def test_the_solar_gains_scale_by_the_factor() -> None:
    """At one sunny moment the gain through all windows is the factor times the unshaded gain."""
    weather = {
        "azimuth": 180.0,
        "direct_normal_irradiance": 600.0,
        "diffuse_horizontal_irradiance": 120.0,
        "global_horizontal_irradiance": 450.0,
        "direct_normal_irradiance_extra": 1360.0,
        "apparent_zenith": 50.0,
    }
    unshaded = solar_heat_gain_through_windows(windows=[window.as_window() for window in windows_of(None)[0]], **weather)
    shaded = solar_heat_gain_through_windows(windows=[window.as_window() for window in windows_of(0.25)[0]], **weather)
    assert unshaded > 0
    assert shaded == pytest.approx(0.25 * unshaded, rel=1e-12)


@pytest.mark.base
@pytest.mark.parametrize("factor", [-0.1, 1.5])
def test_a_factor_outside_zero_to_one_is_refused(factor: float) -> None:
    """A device cannot let in more sun than the bare glazing, nor less than none."""
    with pytest.raises(ValueError, match="window_shading_device_factor"):
        windows_of(factor)
