"""Unit tests for PR D of ``roadmap/weather_year.md`` (``hisim-weather-year-wps1.4``).

Covers:
1. ``Weather.declared_weather_years`` on single-year shipped files, yearless sources (DWD TRY, EPW),
   multi-year files, and missing/unreadable files.
2. ``adapter.effective_weather_year`` pure logic across frozen ``ComponentEconomicsRecord`` entries and
   live ``Weather`` components (explicit year, single-year fallback, yearless, multi-year, zero weather
   components, and multiple agreeing/disagreeing weather components).
3. ``RunParameters.from_simulation_parameters``, ``ComponentWrapper.economics_record``, and
   ``bridge.build_evaluation_inputs`` (frozen ``EconomicsInput`` and legacy wrapper paths in parity).
4. ``economic_inputs.json`` round-trip and backwards compatibility for ``EvaluationInputs.weather_year``.
5. ``StagedEvaluator`` same-year consistency check and ``StagedDocument`` ``parameters.weather_year``
   echo (including fallback to ``simulation_year`` when unset and schema validation with ``None``).
"""

from __future__ import annotations

import datetime
import json
from dataclasses import replace
from pathlib import Path
from typing import Optional, Tuple

import pandas as pd
import pytest

from hisim.component_wrapper import ComponentWrapper
from hisim.components.weather import LocationEnum, Weather, WeatherConfig, WeatherDataSourceEnum
from hisim.config import ComponentID, DisplayConfig
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.economics_input import ComponentEconomicsRecord, EconomicsInput
from hisim.contracts.kpi_structure import KpiSource
from hisim.contracts.port_energies import PortEnergies
from hisim.contracts.run_record import RunParameters
from hisim.economics import adapter, bridge, serialization
from hisim.economics.evaluator import EvaluationInputs
from hisim.economics.parameters import EconomicParameters
from hisim.economics.staged import StagedEvaluationError, StagedEvaluator
from hisim.economics.staged_document import StagedDocument
from hisim.simulationparameters import SimulationParameters
from tests.economics.synthetic_stages import SyntheticPlan, baseline_stage, brownfield_perspective, envelope_stage, write_database

pytestmark = pytest.mark.base


def _one_day_params(year: int = 2026, weather_year: Optional[int] = None) -> SimulationParameters:
    """Return one hourly day of ``year`` with an optional explicit ``weather_year``."""
    return SimulationParameters(
        datetime.datetime(year, 1, 1),
        datetime.datetime(year, 1, 2),
        3600,
        weather_year=weather_year,
    )


def _weather_record(name: str, declared_weather_years: Optional[Tuple[int, ...]]) -> ComponentEconomicsRecord:
    """Build a minimal frozen ``ComponentEconomicsRecord`` carrying ``declared_weather_years``."""
    return ComponentEconomicsRecord(
        component_name=name,
        class_name="Weather" if declared_weather_years is not None else "GenericBoiler",
        class_module="hisim.components.weather" if declared_weather_years is not None else "hisim.components.generic_boiler",
        cost_relevance=CostRelevance.FREE_OF_COST,
        kpi_source=KpiSource.for_component(ComponentID(name=name), DisplayConfig()),
        declared_weather_years=declared_weather_years,
    )


def _write_year_bearing_csv(path: Path, years: Tuple[int, ...]) -> Path:
    """Write a minimal DWD_10MIN-layout CSV declaring ``years`` in its ``year`` column."""
    header = "meta line 1\nmeta line 2\nyear,month,day\n"
    rows = "".join(f"{year},1,1\n" for year in years)
    path.write_text(header + rows, encoding="utf-8")
    return path


class TestWeatherDeclaredYears:
    """``Weather.declared_weather_years`` extracts declared years or returns ``None`` cleanly."""

    def test_single_year_shipped_file_returns_that_year(self) -> None:
        """Catches a regression where a single-year shipped file (NSRDB_15MIN DE) loses its declared year."""
        params = _one_day_params(year=2026)
        config = WeatherConfig.for_location("Weather", LocationEnum.DE, heating_reference_temperature_in_celsius=-12.0)
        component = Weather(my_simulation_parameters=params, config=config)
        assert component.declared_weather_years() == frozenset({2019})

    def test_yearless_dwd_try_returns_none(self) -> None:
        """Catches DWD TRY (a synthetic test reference year with no calendar year) reporting a bogus year."""
        params = _one_day_params(year=2026)
        component = Weather(my_simulation_parameters=params, config=WeatherConfig.preset_aachen("Weather"))
        assert component.declared_weather_years() is None

    def test_yearless_epw_returns_none(self, tmp_path: Path) -> None:
        """Catches an EPW source (no calendar data year) reporting a year or raising during economics extraction."""
        epw_file = tmp_path / "station.epw"
        epw_file.write_text("LOCATION,Test\n", encoding="utf-8")
        params = _one_day_params(year=2026)
        config = WeatherConfig.for_data_file("Weather", str(epw_file), WeatherDataSourceEnum.EPW, -10.0)
        component = Weather(my_simulation_parameters=params, config=config)
        assert component.declared_weather_years() is None

    def test_multi_year_file_returns_all_declared_years(self, tmp_path: Path) -> None:
        """Catches a multi-year weather file collapsing to one year instead of returning every declared year."""
        csv_file = _write_year_bearing_csv(tmp_path / "multi.csv", (2019, 2020))
        params = _one_day_params(year=2026)
        config = WeatherConfig.for_data_file("Weather", str(csv_file), WeatherDataSourceEnum.DWD_10MIN, -10.0)
        component = Weather(my_simulation_parameters=params, config=config)
        assert component.declared_weather_years() == frozenset({2019, 2020})

    def test_missing_or_unreadable_file_returns_none(self, tmp_path: Path) -> None:
        """Catches a synthetic or unreadable weather file crashing economics extraction instead of returning None."""
        params = _one_day_params(year=2026)
        missing_config = WeatherConfig(
            component_id=ComponentID(name="Weather"),
            location="Synthetic",
            source_path=str(tmp_path / "does_not_exist.csv"),
            data_source=WeatherDataSourceEnum.DWD_10MIN,
            heating_reference_temperature_in_celsius=-10.0,
        )
        assert Weather(my_simulation_parameters=params, config=missing_config).declared_weather_years() is None

        broken_file = tmp_path / "broken.csv"
        broken_file.write_text("meta1\nmeta2\nno_year_column\n1\n", encoding="utf-8")
        broken_config = WeatherConfig.for_data_file("Weather", str(broken_file), WeatherDataSourceEnum.DWD_10MIN, -10.0)
        assert Weather(my_simulation_parameters=params, config=broken_config).declared_weather_years() is None


class TestEffectiveWeatherYear:
    """Pure resolution tests for ``adapter.effective_weather_year``."""

    @pytest.mark.parametrize(
        "explicit, records, expected",
        [
            (2018, [_weather_record("W", (2019,))], 2018),
            (2018, [_weather_record("W", (2019, 2020))], 2018),
            (2018, [_weather_record("W", ())], 2018),
            (2018, [], 2018),
            (None, [_weather_record("W", (2019,))], 2019),
            (None, [_weather_record("Other", None), _weather_record("W", (2019,))], 2019),
            (None, [_weather_record("W", ())], None),
            (None, [_weather_record("W", (2019, 2020))], None),
            (None, [], None),
            (None, [_weather_record("Other", None)], None),
            (None, [_weather_record("W1", (2019,)), _weather_record("W2", (2019,))], 2019),
            (None, [_weather_record("W1", (2019,)), _weather_record("W2", (2021,))], None),
            (None, [_weather_record("W1", (2019,)), _weather_record("W2", ())], None),
        ],
    )
    def test_frozen_records_resolve_effective_weather_year(
        self,
        explicit: Optional[int],
        records: list[ComponentEconomicsRecord],
        expected: Optional[int],
    ) -> None:
        """Catches any mis-resolution across explicit, single-year, yearless, multi-year, and multi-weather cases."""
        assert adapter.effective_weather_year(explicit, records) == expected


class TestBridgeWeatherYear:
    """End-to-end ``bridge.build_evaluation_inputs`` weather-year extraction across frozen and legacy paths."""

    @staticmethod
    def _extract_both_paths(
        params: SimulationParameters,
        wrappers: list[ComponentWrapper],
    ) -> Tuple[EvaluationInputs, EvaluationInputs]:
        """Extract ``EvaluationInputs`` via both frozen ``EconomicsInput`` and legacy wrapper paths."""
        results = pd.DataFrame()
        frozen_input = EconomicsInput(
            results=results,
            outputs=(),
            components=tuple(wrapper.economics_record([], results) for wrapper in wrappers),
            run_parameters=RunParameters.from_simulation_parameters(params),
            port_energies=PortEnergies(),
        )
        frozen_eval = bridge.build_evaluation_inputs(frozen_input)
        legacy_eval = bridge.build_evaluation_inputs(wrappers, [], results, params, port_energies=PortEnergies())
        return frozen_eval, legacy_eval

    def test_explicit_weather_year_wins_over_calendar_and_file_year(self) -> None:
        """Catches ``SimulationParameters.weather_year`` being dropped or overwritten by ``simulation_year``."""
        params = _one_day_params(year=2026, weather_year=2018)
        assert RunParameters.from_simulation_parameters(params).weather_year == 2018
        config = WeatherConfig.for_location("Weather", LocationEnum.DE, heating_reference_temperature_in_celsius=-12.0)
        wrapper = ComponentWrapper(Weather(my_simulation_parameters=params, config=config), is_cachable=False, connect_automatically=False)
        frozen_eval, legacy_eval = self._extract_both_paths(params, [wrapper])
        assert frozen_eval.simulation_year == 2026
        assert frozen_eval.weather_year == 2018
        assert legacy_eval.weather_year == 2018

    def test_single_year_file_fallback_when_weather_year_is_unset(self) -> None:
        """Catches unset ``weather_year`` failing to fall back to the weather file's single declared year (2019)."""
        params = _one_day_params(year=2026, weather_year=None)
        config = WeatherConfig.for_location("Weather", LocationEnum.DE, heating_reference_temperature_in_celsius=-12.0)
        wrapper = ComponentWrapper(Weather(my_simulation_parameters=params, config=config), is_cachable=False, connect_automatically=False)
        record = wrapper.economics_record([], pd.DataFrame())
        assert record.declared_weather_years == (2019,)
        frozen_eval, legacy_eval = self._extract_both_paths(params, [wrapper])
        assert frozen_eval.simulation_year == 2026
        assert frozen_eval.weather_year == 2019
        assert legacy_eval.weather_year == 2019

    def test_yearless_dwd_try_yields_none_when_weather_year_is_unset(self) -> None:
        """Catches yearless DWD TRY weather populating ``weather_year`` with the calendar year instead of ``None``."""
        params = _one_day_params(year=2026, weather_year=None)
        wrapper = ComponentWrapper(
            Weather(my_simulation_parameters=params, config=WeatherConfig.preset_aachen("Weather")),
            is_cachable=False,
            connect_automatically=False,
        )
        record = wrapper.economics_record([], pd.DataFrame())
        assert record.declared_weather_years == ()
        frozen_eval, legacy_eval = self._extract_both_paths(params, [wrapper])
        assert frozen_eval.weather_year is None
        assert legacy_eval.weather_year is None

    def test_multi_year_file_yields_none_without_explicit_weather_year(self, tmp_path: Path) -> None:
        """Catches a multi-year weather file without ``weather_year`` guessing a single year instead of ``None``."""
        csv_file = _write_year_bearing_csv(tmp_path / "two_years.csv", (2019, 2020))
        params = _one_day_params(year=2026, weather_year=None)
        config = WeatherConfig.for_data_file("Weather", str(csv_file), WeatherDataSourceEnum.DWD_10MIN, -10.0)
        wrapper = ComponentWrapper(Weather(my_simulation_parameters=params, config=config), is_cachable=False, connect_automatically=False)
        record = wrapper.economics_record([], pd.DataFrame())
        assert record.declared_weather_years == (2019, 2020)
        frozen_eval, legacy_eval = self._extract_both_paths(params, [wrapper])
        assert frozen_eval.weather_year is None
        assert legacy_eval.weather_year is None

    def test_zero_weather_components_yields_none_without_explicit_weather_year(self) -> None:
        """Catches a synthetic run without any ``Weather`` component failing or inventing a ``weather_year``."""
        params = _one_day_params(year=2026, weather_year=None)
        frozen_eval, legacy_eval = self._extract_both_paths(params, [])
        assert frozen_eval.weather_year is None
        assert legacy_eval.weather_year is None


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
    """Staged consistency check and ``StagedDocument`` echo for ``weather_year``."""

    @staticmethod
    def _parameters() -> EconomicParameters:
        """Return synthetic staged economic parameters matching ``SyntheticPlan``."""
        return EconomicParameters(
            observation_period_in_years=SyntheticPlan.HORIZON,
            interest_rate=SyntheticPlan.INTEREST_RATE,
            country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR,
            co2_price_scenario="none",
            apply_subsidies=False,
        )

    def test_staged_evaluator_accepts_matching_weather_year_and_document_echoes_it(self, tmp_path: Path) -> None:
        """Catches ``StagedDocument`` echoing ``simulation_year`` (2026) instead of the stages' real ``weather_year`` (2019)."""
        database = write_database(str(tmp_path / "db"))
        parameters = self._parameters()
        perspective = brownfield_perspective()
        base = baseline_stage()
        env = envelope_stage(0)
        stages = [
            replace(base, inputs=replace(base.inputs, simulation_year=2026, weather_year=2019)),
            replace(env, inputs=replace(env.inputs, simulation_year=2026, weather_year=2019)),
        ]
        result = StagedEvaluator(database).evaluate(stages, parameters, perspective)
        document = StagedDocument(result, parameters, perspective).write(tmp_path / "staged_2019.json")
        assert document["parameters"]["weather_year"] == 2019

    def test_staged_evaluator_accepts_matching_none_weather_year_and_document_falls_back_to_simulation_year(
        self, tmp_path: Path
    ) -> None:
        """Catches yearless/legacy stages (``weather_year=None``) failing validation or changing existing fallback output."""
        database = write_database(str(tmp_path / "db"))
        parameters = self._parameters()
        perspective = brownfield_perspective()
        base = baseline_stage()
        env = envelope_stage(0)
        assert base.inputs.weather_year is None and env.inputs.weather_year is None
        result = StagedEvaluator(database).evaluate([base, env], parameters, perspective)
        document = StagedDocument(result, parameters, perspective).write(tmp_path / "staged_unset.json")
        assert document["parameters"]["weather_year"] == SyntheticPlan.YEAR

    def test_staged_document_schema_accepts_none_when_both_weather_and_simulation_year_are_none(
        self, tmp_path: Path
    ) -> None:
        """Catches schema or document-builder failure when neither ``weather_year`` nor ``simulation_year`` is set."""
        database = write_database(str(tmp_path / "db"))
        parameters = self._parameters()
        perspective = brownfield_perspective()
        result = StagedEvaluator(database).evaluate([baseline_stage(), envelope_stage(0)], parameters, perspective)
        result_without_year = replace(result, plan=replace(result.plan, simulation_year=None))
        document = StagedDocument(result_without_year, parameters, perspective).write(tmp_path / "staged_null.json")
        assert document["parameters"]["weather_year"] is None

    @pytest.mark.parametrize(
        "stage0_weather_year, stage1_weather_year",
        [
            (2019, 2021),
            (2019, None),
            (None, 2019),
        ],
    )
    def test_staged_evaluator_refuses_differing_weather_year_across_stages(
        self,
        tmp_path: Path,
        stage0_weather_year: Optional[int],
        stage1_weather_year: Optional[int],
    ) -> None:
        """Catches stages simulated under different weather years slipping into one staged plan."""
        database = write_database(str(tmp_path / "db"))
        parameters = self._parameters()
        perspective = brownfield_perspective()
        base = baseline_stage()
        env = envelope_stage(0)
        stages = [
            replace(base, inputs=replace(base.inputs, simulation_year=2026, weather_year=stage0_weather_year)),
            replace(env, inputs=replace(env.inputs, simulation_year=2026, weather_year=stage1_weather_year)),
        ]
        with pytest.raises(StagedEvaluationError, match="weather_year"):
            StagedEvaluator(database).evaluate(stages, parameters, perspective)
