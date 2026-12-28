"""The year of the weather data a run was simulated with, from the weather component to the staged document.

The weather notes the years when it is prepared, ``adapter.effective_weather_year`` reduces those of a run to one,
``economic_inputs.json`` stores it, and a staged plan compares it between its stages and publishes it.
"""

from __future__ import annotations

import datetime
import json
from dataclasses import replace
from pathlib import Path
from typing import List, Optional, Tuple

import pandas as pd
import pytest

from hisim import log
from hisim.component_wrapper import ComponentWrapper
from hisim.components.random_numbers import RandomNumbers, RandomNumbersConfig
from hisim.components.weather import LocationEnum, Weather, WeatherConfig, WeatherDataSourceEnum
from hisim.config import ComponentID
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.economics_input import ComponentEconomicsRecord
from hisim.contracts.setup_kind import SetupKind
from hisim.economics import adapter, serialization
from hisim.economics.evaluator import EvaluationInputs
from hisim.economics.parameters import EconomicParameters
from hisim.economics.staged import StagedEvaluationError, StagedEvaluator
from hisim.economics.staged_document import StagedDocument
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from tests.economics.synthetic_stages import SyntheticPlan, baseline_stage, brownfield_perspective, envelope_stage, write_database
from tests.fake_component_source import NamedComponentSource, plain_component_source

pytestmark = pytest.mark.base


def _one_day_params(year: int = 2026, weather_year: Optional[int] = None) -> SimulationParameters:
    """Return one hourly day of ``year`` with an optional explicit ``weather_year``."""
    return SimulationParameters(datetime.datetime(year, 1, 1), datetime.datetime(year, 1, 2), 3600, weather_year=weather_year)


class TestTheWeatherNotesItsYears:
    """``Weather.note_the_weather_year`` records the years that ``get_weather_years`` returns after the run."""

    @staticmethod
    def _over_file(path: Path, data_source: WeatherDataSourceEnum = WeatherDataSourceEnum.DWD_10MIN) -> Weather:
        """Return a weather component that reads ``path``, in a run of 2026."""
        config = WeatherConfig.for_data_file("Weather", str(path), data_source, -10.0)
        component: Weather = Weather(my_simulation_parameters=_one_day_params(), config=config)
        return component

    @staticmethod
    def _file_with_years(path: Path, years: Tuple[object, ...]) -> Path:
        """Write a file in the ten-minute layout of the German weather service with one row per entry of ``years``."""
        path.write_text("meta line 1\nmeta line 2\nyear,month,day\n" + "".join(f"{year},1,1\n" for year in years), encoding="utf-8")
        return path

    @pytest.fixture(name="messages")
    def fixture_messages(self, monkeypatch: pytest.MonkeyPatch) -> List[str]:
        """What the test logs at INFO."""
        messages: List[str] = []
        monkeypatch.setattr(log, "information", messages.append)
        return messages

    @pytest.mark.parametrize("weather_year, years", [(None, (2019,)), (2018, (2018,))], ids=["the file's year", "the selected year"])
    def test_a_file_of_one_year(self, weather_year: Optional[int], years: Tuple[int, ...]) -> None:
        """Catches the calendar year 2026 or, when a weather year is selected, the file's year being recorded."""
        config = WeatherConfig.for_location("Weather", LocationEnum.DE, heating_reference_temperature_in_celsius=-12.0)
        component = Weather(my_simulation_parameters=_one_day_params(weather_year=weather_year), config=config)
        component.note_the_weather_year()
        assert component.get_weather_years() == years

    def test_a_test_reference_year_has_none(self, messages: List[str]) -> None:
        """Catches a test reference year reporting a year, or being taken for a file whose year cannot be read."""
        component = Weather(my_simulation_parameters=_one_day_params(), config=WeatherConfig.preset_aachen("Weather"))
        component.note_the_weather_year()
        assert component.get_weather_years() == ()
        assert not messages

    def test_an_epw_file_has_none(self, tmp_path: Path, messages: List[str]) -> None:
        """Catches an EPW file being read for a year: that attempt would log that its year is not readable."""
        path = tmp_path / "station.epw"
        path.write_text("LOCATION,Test\n", encoding="utf-8")
        component = self._over_file(path, WeatherDataSourceEnum.EPW)
        component.note_the_weather_year()
        assert component.get_weather_years() == ()
        assert not messages

    def test_several_years_are_sorted(self, tmp_path: Path) -> None:
        """Catches the years coming in the order of the rows or of a set."""
        component = self._over_file(self._file_with_years(tmp_path / "years.csv", (2021, 2016, 2019)))
        component.note_the_weather_year()
        assert component.get_weather_years() == (2016, 2019, 2021)

    @pytest.mark.parametrize("year", ["inf", "unknown"])
    def test_an_unreadable_year_is_unknown_and_logged(self, tmp_path: Path, messages: List[str], year: str) -> None:
        """Catches a year column without a usable year ending the run, or passing without a word."""
        component = self._over_file(self._file_with_years(tmp_path / "broken.csv", (year,)))
        component.note_the_weather_year()
        assert component.get_weather_years() == ()
        assert len(messages) == 1 and "no readable year" in messages[0]

    def test_a_missing_file_is_an_error(self, tmp_path: Path) -> None:
        """Catches a file that is not there being recorded as weather without a year."""
        path = self._file_with_years(tmp_path / "gone.csv", (2019,))
        component = self._over_file(path)
        path.unlink()
        with pytest.raises(FileNotFoundError):
            component.note_the_weather_year()

    def test_the_years_are_those_of_the_preparation(self, tmp_path: Path) -> None:
        """Catches the file being opened again after the run, when it may hold another year or be gone."""
        path = self._file_with_years(tmp_path / "weather.csv", (2019,))
        component = self._over_file(path)
        component.note_the_weather_year()
        path.unlink()
        assert component.get_weather_years() == (2019,)


class _LiveComponent(NamedComponentSource):
    """A stand-in for a live component that gives the run the weather of ``weather_years``."""

    def __init__(self, component_name: str, weather_years: Optional[Tuple[int, ...]]) -> None:
        """Name the component and its years."""
        self.component_name = component_name
        self.weather_years = weather_years

    def get_weather_years(self) -> Optional[Tuple[int, ...]]:  # type: ignore[override]
        """Return the years."""
        return self.weather_years


class TestTheYearOfARun:
    """``adapter.effective_weather_year`` and the way from a simulation to ``economic_inputs.json``."""

    @pytest.mark.parametrize(
        "years_by_component, expected, warns",
        [
            pytest.param([(2019,)], 2019, False, id="one year"),
            pytest.param([None, (2019,), None], 2019, False, id="one year beside other components"),
            pytest.param([()], None, False, id="weather without a year"),
            pytest.param([(2019, 2020)], None, False, id="several years"),
            pytest.param([], None, False, id="no component"),
            pytest.param([None], None, False, id="no weather"),
            pytest.param([(2019,), (2019,)], 2019, False, id="two weathers that agree"),
            pytest.param([(2019,), (2021,)], None, True, id="two weathers that disagree"),
            pytest.param([(2019,), ()], None, True, id="one of two weathers without a year"),
        ],
    )
    def test_the_years_of_the_components_give_one(
        self,
        monkeypatch: pytest.MonkeyPatch,
        years_by_component: List[Optional[Tuple[int, ...]]],
        expected: Optional[int],
        warns: bool,
    ) -> None:
        """Catches a wrong year, a disagreement nobody is told of, and frozen records read differently from components."""
        warnings: List[str] = []
        monkeypatch.setattr(log, "warning", warnings.append)
        records = [
            ComponentEconomicsRecord(
                component_name=f"C{index}",
                class_name="C",
                class_module="tests",
                cost_relevance=CostRelevance.FREE_OF_COST,
                kpi_source=plain_component_source(f"C{index}"),
                weather_years=years,
            )
            for index, years in enumerate(years_by_component)
        ]
        live = [_LiveComponent(f"C{index}", years) for index, years in enumerate(years_by_component)]
        assert adapter.effective_weather_year(records) == expected
        assert adapter.effective_weather_year(live) == expected
        assert len(warnings) == (2 if warns else 0)

    def test_a_component_without_weather_names_no_years(self) -> None:
        """Catches the default for other components being the empty tuple, which means weather without a year."""
        config = RandomNumbersConfig(component_id=ComponentID(name="Random"), minimum=1.0, maximum=2.0, seed=1)
        component = RandomNumbers(my_simulation_parameters=_one_day_params(), config=config)
        record = ComponentWrapper(component, is_cachable=False, connect_automatically=False).economics_record([], pd.DataFrame())
        assert record.weather_years is None

    def test_a_simulation_writes_the_year_of_its_weather(self, tmp_path: Path) -> None:
        """Catches the year getting lost anywhere between the weather's preparation and ``economic_inputs.json``."""
        params = _one_day_params()
        params.result_directory = str(tmp_path / "run")
        params.post_processing_options = [PostProcessingOptions.COMPUTE_LIFECYCLE_COSTS]
        simulator = Simulator(module_directory=str(tmp_path), module_filename="weather_year", my_simulation_parameters=params)
        simulator.declare_setup_kind(SetupKind.DEMO)
        config = WeatherConfig.for_location("Weather", LocationEnum.DE, heating_reference_temperature_in_celsius=-12.0)
        simulator.prepare_series([config])
        simulator.add_component(Weather(my_simulation_parameters=params, config=config))
        simulator.run_all_timesteps()
        inputs = serialization.read_inputs(params.result_directory)
        assert (inputs.simulation_year, inputs.weather_year) == (2026, 2019)


class TestSerializationRoundTrip:
    """``economic_inputs.json`` serialization, round-trip, and backwards compatibility for ``weather_year``."""

    @pytest.mark.parametrize("weather_year", [2019, None])
    def test_weather_year_round_trips_through_economic_inputs_json(
        self, tmp_path: Path, weather_year: Optional[int]
    ) -> None:
        """Catches ``EvaluationInputs.weather_year`` being lost or altered when written to ``economic_inputs.json``."""
        inputs = EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            weather_year=weather_year,
        )
        serialization.write_inputs(inputs, str(tmp_path), country="DE", price_basis_year=2026)
        raw = json.loads((tmp_path / serialization.SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME).read_text(encoding="utf-8"))
        assert "weather_year" in raw
        assert raw["weather_year"] == weather_year
        restored = serialization.read_inputs(str(tmp_path))
        assert restored.simulation_year == 2026
        assert restored.weather_year == weather_year

    def test_versioned_economic_inputs_without_weather_year_key_reads_as_none(self) -> None:
        """Catches omitted ``weather_year`` in a v1 ``economic_inputs.json`` failing to default to ``None``."""
        restored = serialization.inputs_from_json(
            {"schema_version": EvaluationInputs.SCHEMA_VERSION, "simulation_year": 2024, "simulated_period_fraction": 1.0}
        )
        assert restored.simulation_year == 2024
        assert restored.weather_year is None

    @pytest.mark.parametrize("bad_value", ["2019", True, 2019.5])
    def test_non_integer_weather_year_in_json_is_refused(self, bad_value: object) -> None:
        """Catches corrupted ``weather_year`` values in ``economic_inputs.json`` slipping through silently."""
        with pytest.raises(ValueError, match="weather_year"):
            serialization.inputs_from_json(
                {
                    "schema_version": EvaluationInputs.SCHEMA_VERSION,
                    "simulation_year": 2024,
                    "simulated_period_fraction": 1.0,
                    "weather_year": bad_value,
                }
            )


class TestStagedWeatherYear:
    """The stages of a plan are compared by their weather year, and the document publishes it."""

    @staticmethod
    def _evaluate_and_write(tmp_path: Path, weather_years: Tuple[Optional[int], Optional[int]]) -> dict:
        """Price a plan of two stages with the given weather years and return its document."""
        parameters = EconomicParameters(
            observation_period_in_years=SyntheticPlan.HORIZON,
            interest_rate=SyntheticPlan.INTEREST_RATE,
            country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR,
            co2_price_scenario="none",
            apply_subsidies=False,
        )
        stages = [
            replace(stage, inputs=replace(stage.inputs, weather_year=weather_year))
            for stage, weather_year in zip((baseline_stage(), envelope_stage(0)), weather_years, strict=True)
        ]
        perspective = brownfield_perspective()
        result = StagedEvaluator(write_database(str(tmp_path / "db"))).evaluate(stages, parameters, perspective)
        return StagedDocument(result, parameters, perspective).write(tmp_path / "staged.json")

    def test_stages_of_the_same_year_are_accepted(self, tmp_path: Path) -> None:
        """Catches equal years being refused; each stage has its own ``int``, as when two files are read."""
        document = self._evaluate_and_write(tmp_path, (int("2018"), int("2018")))
        assert document["parameters"]["weather_year"] == 2018

    def test_stages_of_unknown_years_are_accepted_and_published_as_null(self, tmp_path: Path) -> None:
        """Catches the simulated calendar year being published as the year of the weather."""
        assert self._evaluate_and_write(tmp_path, (None, None))["parameters"]["weather_year"] is None

    @pytest.mark.parametrize("weather_years", [(2019, 2021), (2019, None), (None, 2019)], ids=["two years", "second unknown", "first unknown"])
    def test_stages_of_different_years_are_refused(self, tmp_path: Path, weather_years: Tuple[Optional[int], Optional[int]]) -> None:
        """Catches stages with different weather, or with a known and an unknown one, being priced as one plan."""
        with pytest.raises(StagedEvaluationError, match=r"stages\[1\].* has weather_year"):
            self._evaluate_and_write(tmp_path, weather_years)
