"""The plausibility audit judges the standing loss of both models of a heating buffer.

A file of its own beside ``test_plausibility_audit.py``, whose sound house and faults it uses.
"""

from pathlib import Path

import pytest

from hisim.components.stratified_hot_water_storage import StratifiedHotWaterStorage, StratifiedHotWaterStorageConfig
from scripts.plausibility_audit_lib.catalogue import Checks
from tests.test_plausibility_audit import CleanHouse, Faults, audit


@pytest.mark.base
@pytest.mark.parametrize("is_layered", [False, True])
@pytest.mark.parametrize(
    "volume_in_liter, u_value_in_watt_per_m2_per_kelvin, is_found", [(80.0, 1.332, False), (80.0, 1.334, True), (500.0, 1.19, False), (500.0, 1.21, True)]
)
def test_a_small_buffer_may_lose_more_per_m2(
    volume_in_liter: float, u_value_in_watt_per_m2_per_kelvin: float, is_found: bool, is_layered: bool, tmp_path: Path
) -> None:
    """The limit is 1.333 W/(m² K) for a new tank of 80 l and 1.2 W/(m² K) for one of 500 l, in the mixed and in the layered buffer."""
    house = CleanHouse.build()
    Faults.config("heating-Buffer", "volume_heating_water_storage_in_liter", volume_in_liter)(house)
    Faults.config("heating-Buffer", "heat_transfer_coefficient_in_watt_per_m2_per_kelvin", u_value_in_watt_per_m2_per_kelvin)(house)
    if is_layered:
        house.realized["components"]["heating-Buffer"]["class"] = StratifiedHotWaterStorageConfig.MAIN_CLASS
    found = [(finding.check_id, finding.bead) for finding in audit(house, tmp_path / "house").findings]
    assert found == ([(Checks.BUFFER_U_VALUE.check_id, "")] if is_found else [])


@pytest.mark.base
def test_the_loss_of_a_layered_buffer_is_judged_like_that_of_a_mixed_one(tmp_path: Path) -> None:
    """Catches a layered buffer whose loss is too large, or differs between the KPIs and the energy balance, and is not found."""
    house = CleanHouse.build()
    Faults.entry("heating-Buffer", **{"class": StratifiedHotWaterStorage.__name__})(house)
    assert not audit(house, tmp_path / "clean").findings
    Faults.entry("Building", carriers={"space_heating_heat": {"consumption_kwh": 4000.0}})(house)
    Faults.kpi("Standby heat loss of Hot water storage", "heating-Buffer", 304.0)(house)
    assert {finding.check_id for finding in audit(house, tmp_path / "faulty").findings} == {Checks.BUFFER_LOSS_SHARE.check_id, Checks.BUFFER_LOSS.check_id}
