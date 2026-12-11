"""Tests for the first sizing fact taken from a time-series profile: the household's yearly electricity.

The occupancy contributes ``household_electricity_consumption_in_kwh_per_year``, the sum of its own load profile over
the whole calendar year the run simulates. The sizing step gets that year from the run (``simulation_year``), and the
occupancy computes the sum only when a law reads it, because computing it loads the profile. These tests pin the
value on the shipped CHR01 profile, that a short window still gives the full year, that a sizing which reads no such
fact loads no profile, and what sizing without a run does.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import pytest
from dataclasses_json import dataclass_json
from utspclient.helpers.lpgdata import Households

from hisim import utils
from hisim.cli import ExitCodes, main
from hisim.components.loadprofilegenerator_utsp_connector import LpgDataAcquisitionMode, UtspLpgConnector, UtspLpgConnectorConfig
from hisim.config import ComponentID, ConfigBase, ConfigSizingError, Sizable, Size, SizingContext, SizingFactEngine, sized_field
from hisim.energy_system import executor as executor_module
from hisim.energy_system.configure import configure_energy_system
from hisim.energy_system.executor import EnergySystemExecutor
from hisim.energy_system.loader import load_energy_system, parse_energy_system
from hisim.energy_system.sizing_bridge import resolve_sizing
from hisim.simulationparameters import SimulationParameters

FACT = "household_electricity_consumption_in_kwh_per_year"
HOUSEHOLD_FILE = Path(__file__).resolve().parents[1] / "energy_systems" / "gas_boiler_household.energy_system.yaml"


@dataclass_json
@dataclass
class _HouseholdElectricityReaderConfig(ConfigBase):
    """A fixture consumer sized from the household's yearly electricity, as the battery will be."""

    component_id: ComponentID
    capacity_in_kwh: Sizable[float] = sized_field(rule=1.0 * Size.HOUSEHOLD_ELECTRICITY_CONSUMPTION_IN_KWH_PER_YEAR)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_household_electricity_sizing_fact._HouseholdElectricityReaderConfig"


def _occupancy() -> UtspLpgConnectorConfig:
    """The reference household on its shipped profile."""
    return UtspLpgConnectorConfig.for_household(
        "Occupancy", household=Households.CHR01_Couple_both_at_Work, data_acquisition_mode=LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE
    )


def _reader() -> _HouseholdElectricityReaderConfig:
    return _HouseholdElectricityReaderConfig(component_id=ComponentID(name="Reader"))


def _shipped_profile_sum_in_kwh() -> float:
    """The yearly sum of the shipped CHR01 electricity profile, read straight from its file."""
    path = utils.HISIMPATH["occupancy"]["CHR01 Couple both at Work"]["electricity_consumption"]
    return float(pd.read_csv(path, sep=";", usecols=["Sum [kWh]"])["Sum [kWh]"].sum())


def _refuse_profile_loads(monkeypatch: pytest.MonkeyPatch) -> List[Any]:
    """Makes loading a profile for sizing fail the test, and returns the list of attempted loads."""
    calls: List[Any] = []

    def refuse(config: Any, parameters: Any) -> Any:
        calls.append((config, parameters))
        raise AssertionError("the sizing loaded a profile although no law reads it")

    monkeypatch.setattr(UtspLpgConnector, "electricity_consumption_of", refuse)
    return calls


@pytest.mark.base
def test_the_fact_is_the_yearly_sum_of_the_shipped_profile() -> None:
    """Catches a sum over the wrong period, resolution or unit: 2021 lays the shipped profile onto its year by position."""
    facts = UtspLpgConnectorConfig.household_electricity_facts(_occupancy(), SizingContext(simulation_year=2021))
    assert facts[FACT] == pytest.approx(_shipped_profile_sum_in_kwh(), rel=1e-6)


@pytest.mark.base
def test_a_short_window_still_sizes_from_the_full_year() -> None:
    """Catches the fact following the run's window: a one-day run of 2021 reads the same yearly sum through the bridge."""
    one_day = SimulationParameters.one_day_only(year=2021)
    outcome = resolve_sizing([_occupancy(), _reader()], {}, ["Occupancy", "Reader"], year=one_day.year)
    assert outcome.failure is None
    assert outcome.configs[1].capacity_in_kwh == pytest.approx(_shipped_profile_sum_in_kwh(), rel=1e-6)


@pytest.mark.base
def test_a_python_setup_seeds_the_year_into_the_engine() -> None:
    """Catches the Python path losing the year: a setup's seed context carries it to the occupancy's contribution."""
    engine = SizingFactEngine(seed=SizingContext(simulation_year=2021))
    _occupancy_resolved, reader = engine.resolve_all([_occupancy(), _reader()])
    assert reader.capacity_in_kwh == pytest.approx(_shipped_profile_sum_in_kwh(), rel=1e-6)
    assert engine.report.unconsumed == [("Occupancy", "occupancy_identity")]


@pytest.mark.base
def test_a_sizing_that_reads_no_profile_fact_loads_no_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the on-demand contribution being computed eagerly, which would load a profile in every sizing run."""
    calls = _refuse_profile_loads(monkeypatch)
    configured = configure_energy_system(load_energy_system(HOUSEHOLD_FILE), year=2021)
    assert not calls
    assert all(fact != FACT for _producer, fact in configured.report.unconsumed)
    assert not any("simulation_year" in warning for warning in configured.warnings), "an unread seed is no warning"


@pytest.mark.base
def test_the_run_hands_its_year_to_the_sizing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the energy-system run sizing without its year, which would refuse every profile fact at run time."""
    seen: Dict[str, Any] = {}

    class _Stop(Exception):
        """Ends the construction once the sizing was called."""

    def capture(*_args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        raise _Stop

    monkeypatch.setattr(executor_module, "configure_energy_system", capture)
    executor = EnergySystemExecutor(parse_energy_system(HOUSEHOLD_FILE), SimulationParameters.one_day_only(year=2021))
    with pytest.raises(_Stop):
        executor.construct()
    assert seen["year"] == 2021


@pytest.mark.base
def test_sizing_without_a_run_refuses_a_profile_fact_by_naming_the_year(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a no-run sizing inventing a year, or failing without saying the year is what only a run knows."""
    calls = _refuse_profile_loads(monkeypatch)
    with pytest.raises(ConfigSizingError, match=r"'simulation_year' needed by 'Occupancy' is provided by nobody.*only a run knows"):
        SizingFactEngine().resolve_all([_occupancy(), _reader()])
    assert not calls


@pytest.mark.base
def test_the_facts_command_sizes_a_household_without_a_run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """Catches ``hisim energy-system facts`` needing a run, or loading a profile, for a file no law of which reads one."""
    calls = _refuse_profile_loads(monkeypatch)
    code = main(["energy-system", "facts", str(HOUSEHOLD_FILE)])
    printed = capsys.readouterr().out
    assert code == ExitCodes.OK
    assert FACT in printed, "the occupancy is listed as the fact's provider"
    assert not calls
