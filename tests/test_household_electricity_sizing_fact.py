"""Tests for the first sizing fact taken from a time-series profile: the household's yearly electricity.

The occupancy contributes ``household_electricity_consumption_in_kwh_per_year``, the sum of its own load profile over
the whole calendar year the run simulates. The sizing step gets that year from the run (``simulation_year``), and the
occupancy computes the sum only when a law reads it, because computing it loads the profile. These tests pin the
value on the shipped CHR01 profile, that a short window still gives the full year, that a leap year sums the days the
source delivers, that a sizing which reads no such fact loads no profile, that a run's configuration hands its year to
the sizing, and what sizing without a run does.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Dict, List

import pandas as pd
import pytest
from dataclasses_json import dataclass_json
from utspclient.helpers.lpgdata import Households

from hisim import utils
from hisim.cli import ExitCodes, main
from hisim.component import Component, SingleTimeStepValues
from hisim.components.loadprofilegenerator_utsp_connector import (
    LpgDataAcquisitionMode,
    LpgMinuteProfile,
    UtspLpgConnector,
    UtspLpgConnectorConfig,
)
from hisim.config import ComponentID, ConfigBase, ConfigSizingError, DisplayConfig, Sizable, Size, SizingContext, SizingFactEngine, sized_field
from hisim.energy_system import executor as executor_module
from hisim.energy_system.configure import configure_energy_system
from hisim.energy_system.document import RawDocument
from hisim.energy_system.executor import EnergySystemExecutor
from hisim.energy_system.loader import EnergySystemReader, load_energy_system, parse_energy_system
from hisim.energy_system.sizing_bridge import resolve_sizing
from hisim.simulationparameters import SimulationParameters
from hisim.window_offset import WindowOffsetError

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
        """Returns the full class name of the component this configuration belongs to."""
        return _HouseholdElectricityReader.get_full_classname()


class _HouseholdElectricityReader(Component):
    """A component that exists only so an energy-system file can name :class:`_HouseholdElectricityReaderConfig`.

    The class-bound stage pairs the dotted name under ``class:`` with the dataclass its constructor annotates, so a
    configuration cannot appear in a file without a component to carry it. Nothing here ever runs a timestep.
    """

    def __init__(self, my_simulation_parameters: SimulationParameters, config: _HouseholdElectricityReaderConfig) -> None:
        """Builds the reader with no inputs and no outputs.

        Args:
            my_simulation_parameters: The run's simulation parameters.
            config: The reader's configuration.
        """
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=DisplayConfig(),
        )

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """No-op: the reader has nothing to simulate."""

    def i_prepare_simulation(self) -> None:
        """No-op: the reader needs no preparation."""

    def i_save_state(self) -> None:
        """No-op: the reader is stateless."""

    def i_restore_state(self) -> None:
        """No-op: the reader is stateless."""

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """No-op: there is nothing to double-check."""


class _ReaderSystem:
    """An energy system of the reference household's occupancy and the fixture reader of its yearly electricity."""

    #: The file, written inline: the occupancy's preset is the shipped CHR01 profile.
    TEXT: ClassVar[str] = """schema_version: 3
name: household electricity reader
setup_kind: demo
components:
  occupancy:
    class: hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector
    preset: couple_both_at_work
  reader:
    class: tests.test_household_electricity_sizing_fact._HouseholdElectricityReader
    config: {}
"""

    @classmethod
    def model(cls) -> Any:
        """Returns the parsed file."""
        return EnergySystemReader.build(RawDocument.parse_text(cls.TEXT, "inline"), "inline")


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
def test_a_leap_year_sums_the_days_the_shipped_profile_has() -> None:
    """Catches a leap year refusing the sizing: the shipped 365-day profile is summed over its days, not refused.

    2024 has 366 days and the shipped profile 365, so the full-year window is clipped to the profile; the sum is that of
    a common year, about 2,972 kWh, within the few Wh the daylight-saving reshaping moves between years.
    """
    leap_year = resolve_sizing([_occupancy(), _reader()], {}, ["Occupancy", "Reader"], year=2024)
    common_year = resolve_sizing([_occupancy(), _reader()], {}, ["Occupancy", "Reader"], year=2023)
    assert leap_year.failure is None
    assert common_year.failure is None
    assert leap_year.configs[1].capacity_in_kwh == pytest.approx(common_year.configs[1].capacity_in_kwh, rel=1e-4)
    assert leap_year.configs[1].capacity_in_kwh == pytest.approx(2972.2, abs=0.5)


def _constant_profile(days: int) -> LpgMinuteProfile:
    """A profile of 1 W in every minute of ``days`` days from 1 January on the wall clock, as a source of that length.

    Args:
        days: the days the profile covers: 365 as the shipped profiles, 367 as a generator's profile of a leap year.

    Returns:
        LpgMinuteProfile: the profile.
    """
    minutes = days * 24 * 60
    return LpgMinuteProfile(
        start_time="2021-01-01T00:00:00",
        persons_at_high_activity=[1.0] * minutes,
        persons_at_low_activity=[0.0] * minutes,
        electricity_per_minute_in_kwh=[1 / 60_000] * minutes,
        warm_water_per_minute_in_liter=[0.0] * minutes,
        inner_device_heat_gains_per_minute_in_kwh=[0.0] * minutes,
        flexibility={},
        car_states={},
        car_locations={},
        driving_distances={},
    )


def _occupancy_of_the_year(year: int, window_clipped_to_the_profile: bool) -> UtspLpgConnector:
    """An occupancy set up to cut a whole year's window from a profile, without loading one.

    Args:
        year: the year of the window.
        window_clipped_to_the_profile: whether the window ends where the profile does.

    Returns:
        UtspLpgConnector: the occupancy, with only what :meth:`UtspLpgConnector.series_of_the_run` reads.
    """
    occupancy: UtspLpgConnector = UtspLpgConnector.__new__(UtspLpgConnector)
    occupancy.component_name = "Occupancy"
    occupancy.utsp_config = _occupancy()
    occupancy.my_simulation_parameters = SimulationParameters.full_year(year=year, seconds_per_timestep=60)
    occupancy.window_clipped_to_the_profile = window_clipped_to_the_profile
    return occupancy


@pytest.mark.base
def test_the_clip_ends_a_leap_years_window_where_a_365_day_profile_ends() -> None:
    """Catches the clip not applied, or applied to a profile that covers the year: a generated leap year keeps 366 days.

    A run refuses the shipped profile's 365 days for the window of 2024; the sizing's clipped window takes all of
    them. A generator's profile of 2024 runs to 1 January 2025, covers the whole window and is not clipped.
    """
    with pytest.raises(WindowOffsetError):
        _occupancy_of_the_year(2024, window_clipped_to_the_profile=False).series_of_the_run(_constant_profile(days=365))
    clipped = _occupancy_of_the_year(2024, window_clipped_to_the_profile=True)
    assert len(clipped.series_of_the_run(_constant_profile(days=365)).electricity_consumption) == 365 * 1440
    assert len(clipped.series_of_the_run(_constant_profile(days=367)).electricity_consumption) == 366 * 1440


@pytest.mark.base
def test_the_configuration_of_a_run_hands_its_year_to_a_reader_of_the_fact() -> None:
    """Catches configure_energy_system dropping the run's year on its way to the sizing, which would refuse the reader."""
    configured = configure_energy_system(_ReaderSystem.model(), year=2021)
    reader = dict(configured.configs)["reader"]
    assert reader.capacity_in_kwh == pytest.approx(_shipped_profile_sum_in_kwh(), rel=1e-6)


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
    with pytest.raises(ConfigSizingError) as refusal:
        SizingFactEngine().resolve_all([_occupancy(), _reader()])
    message = str(refusal.value)
    assert "'simulation_year' needed by 'Occupancy' is provided by nobody" in message
    assert f"needed for {FACT}, which the law of 'Reader.capacity_in_kwh' reads" in message, "the law that needs the year"
    assert "run the system with its simulation parameters" in message, "the remedy of a run"
    assert "seed SizingContext(simulation_year=...)" in message, "the remedy of a Python setup"
    assert not calls


@pytest.mark.base
def test_the_facts_command_sizes_a_household_without_a_run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """Catches ``hisim energy-system facts`` needing a run, or loading a profile, for a file no law of which reads one."""
    calls = _refuse_profile_loads(monkeypatch)
    code = main(["energy-system", "facts", str(HOUSEHOLD_FILE)])
    printed = capsys.readouterr().out
    assert code == ExitCodes.OK
    assert f"{FACT}  occupancy" in printed, "the occupancy is listed as the fact's provider, apart from the fact's name"
    assert not calls
