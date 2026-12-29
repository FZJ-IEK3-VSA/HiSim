"""Tests for RenoVisor's simulation setup: CALENDAR_YEAR, WEATHER_YEAR and realized parameter records."""

import datetime
from pathlib import Path

import pandas as pd
import pytest
import yaml

from hisim.components.weather.calculation import WeatherSeriesInputs, WeatherSourceFiles, read_source_data, read_station_coordinates
from hisim.components.weather.config import LocationEnum, WeatherConfig
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import BillingDeterminants
from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode
from hisim.energy_system.parameters_format import ParameterFileWriter, ParameterNormalisation
from hisim.loadtypes import ComponentType, Units
from hisim.renovisor.asset_age import UnknownAge
from hisim.renovisor.constants import DesignTemperatures
from hisim.renovisor.simulation import EconomicSetup, Period, SimulationSetup
from hisim.renovisor.weather_regions import WeatherRegions
from hisim.simulationparameters import SimulationParameters


@pytest.mark.base
class TestSimulationSetupYears:
    """``SimulationSetup`` states ``CALENDAR_YEAR`` and ``WEATHER_YEAR`` separately and wires both into runs."""

    def test_calendar_year_and_weather_year_are_declared_separately_as_2019(self) -> None:
        """Catch a regression to a single YEAR constant or an unintended change of RenoVisor's 2019/2019 pin."""
        assert SimulationSetup.CALENDAR_YEAR == 2019
        assert SimulationSetup.WEATHER_YEAR == 2019
        assert not hasattr(SimulationSetup, "YEAR")

    @pytest.mark.parametrize(
        "period, expected_end",
        [
            (Period.FULL_YEAR, datetime.datetime(2020, 1, 1)),
            (Period.ONE_DAY_15MIN, datetime.datetime(2019, 1, 2)),
            (Period.ONE_WEEK_15MIN, datetime.datetime(2019, 1, 8)),
        ],
    )
    def test_parameters_sets_calendar_window_and_weather_year(
        self, tmp_path: Path, period: Period, expected_end: datetime.datetime
    ) -> None:
        """Catch a period whose start/end dates or weather_year disagree with SimulationSetup constants."""
        parameters = SimulationSetup.parameters(period=period, output_directory=tmp_path, country="IE")

        assert parameters.start_date == datetime.datetime(SimulationSetup.CALENDAR_YEAR, 1, 1)
        assert parameters.end_date == expected_end
        assert parameters.year == SimulationSetup.CALENDAR_YEAR
        assert parameters.weather_year == SimulationSetup.WEATHER_YEAR
        assert parameters.seconds_per_timestep == SimulationSetup.SECONDS_PER_TIMESTEP
        assert parameters.country == "IE"
        assert parameters.logging_level == SimulationSetup.LOGGING_LEVEL
        assert parameters.post_processing_options == list(SimulationSetup.POST_PROCESSING)
        assert parameters.lifecycle_costs_required is True
        assert (tmp_path / SimulationSetup.RESULTS_DIRECTORY).is_dir()

    def test_realized_simulation_record_carries_weather_year_line_and_round_trips(self, tmp_path: Path) -> None:
        """Catch missing weather_year serialization in realized.simulation.yaml or broken YAML round-trip."""
        parameters = SimulationSetup.parameters(
            period=Period.ONE_DAY_15MIN, output_directory=tmp_path, country="NL"
        )
        normalised = ParameterNormalisation.normalise(parameters)
        text = ParameterFileWriter.text(normalised, header=ParameterFileWriter.RUN_HEADER)

        assert normalised[ParameterNormalisation.WEATHER_YEAR_KEY] == SimulationSetup.WEATHER_YEAR
        assert f"{ParameterNormalisation.WEATHER_YEAR_KEY}: {SimulationSetup.WEATHER_YEAR}\n" in text

        loaded = yaml.safe_load(text)
        assert loaded["weather_year"] == SimulationSetup.WEATHER_YEAR
        rebuilt = SimulationParameters(
            start_date=datetime.datetime.fromisoformat(loaded["start_date"]),
            end_date=datetime.datetime.fromisoformat(loaded["end_date"]),
            seconds_per_timestep=loaded["seconds_per_timestep"],
            country=loaded["country"],
            logging_level=loaded["logging_level"],
            weather_year=loaded["weather_year"],
        )
        assert rebuilt.year == SimulationSetup.CALENDAR_YEAR
        assert rebuilt.weather_year == SimulationSetup.WEATHER_YEAR

    def test_unique_key_includes_explicit_weather_year(self, tmp_path: Path) -> None:
        """Catch a SimulationParameters unique key that drops the explicit weather_year suffix."""
        parameters = SimulationSetup.parameters(
            period=Period.ONE_DAY_15MIN, output_directory=tmp_path, country="IE"
        )
        assert f"###weather={SimulationSetup.WEATHER_YEAR}" in parameters.get_unique_key()


@pytest.mark.base
class TestRenoVisorWeatherYearCompatibility:
    """Every RenoVisor weather station supports ``SimulationSetup.WEATHER_YEAR`` and stays bit-identical to unset."""

    def test_every_renovisor_station_declares_weather_year_2019(self) -> None:
        """Catch a RenoVisor station backed by a yearless source (e.g. DWD_TRY/EPW) or a different data year."""
        stations = [LocationEnum[country] for country in sorted(DesignTemperatures.BY_COUNTRY)] + [
            region.station for regions in WeatherRegions.BY_COUNTRY.values() for region in regions
        ]
        assert stations, "expected at least one RenoVisor weather station"
        for station in stations:
            config = WeatherConfig.for_location("Weather", location=station, heating_reference_temperature_in_celsius=-3.0)
            declared = WeatherSourceFiles.data_years(config.data_source, config.source_path)
            assert declared == frozenset({SimulationSetup.WEATHER_YEAR}), (
                f"Station {station.name} ({config.data_source.value}) declares {declared!r}, "
                f"expected {{{SimulationSetup.WEATHER_YEAR}}}"
            )

    def test_open_meteo_raw_frame_with_explicit_2019_matches_unset_bit_for_bit(self) -> None:
        """Catch any numeric drift between weather_year=2019 and weather_year=None on a 2019 RenoVisor station."""
        config = WeatherConfig.for_location(
            "Weather", location=LocationEnum.IE, heating_reference_temperature_in_celsius=-3.0
        )
        longitude_in_degrees, latitude_in_degrees = read_station_coordinates(config.source_path)
        content_hash = WeatherSourceFiles.content_hash(config.data_source, config.source_path)
        common_kwargs = {
            "data_source": config.data_source,
            "source_content_hash": content_hash,
            "year": SimulationSetup.CALENDAR_YEAR,
            "seconds_per_timestep": SimulationSetup.SECONDS_PER_TIMESTEP,
            "latitude_in_degrees": latitude_in_degrees,
            "longitude_in_degrees": longitude_in_degrees,
            "source_path": config.source_path,
        }
        unset_frame = read_source_data(WeatherSeriesInputs(**common_kwargs, weather_year=None))
        explicit_kwargs = {
            **common_kwargs,
            "source_content_hash": WeatherSeriesInputs.hash_of_rows(content_hash, SimulationSetup.WEATHER_YEAR),
        }
        explicit_frame = read_source_data(WeatherSeriesInputs(**explicit_kwargs, weather_year=SimulationSetup.WEATHER_YEAR))
        pd.testing.assert_frame_equal(explicit_frame, unset_frame, check_exact=True)


@pytest.mark.base
class TestGermanRenoVisorPricing:
    """A German RenoVisor calculation (weather year 2019) is dated and priced at the 2026 rows."""

    def test_german_renovisor_dates_and_prices_at_2026(self, tmp_path: Path) -> None:
        """Both UnknownAge and the attached German EconomicParameters resolve to 2026, not 2024."""
        parameters = SimulationSetup.parameters(period=Period.ONE_DAY_15MIN, output_directory=tmp_path, country="DE")
        EconomicSetup.attach(parameters, "DE")
        assert parameters.year == 2019
        assert parameters.economic_parameters is not None
        assert parameters.economic_parameters.price_basis_year is None

        assert UnknownAge.price_basis_year("DE") == 2026
        # DE GAS_HEATER@2026 has a 20-year service life (2024 was 18): 2026 - round(20 / 2) = 2016.
        install_year, _note = UnknownAge.installation_year(ComponentType.GAS_HEATER, "DE", 1975)
        assert install_year == 2016

        inputs = EvaluationInputs(
            simulation_year=parameters.year,
            simulated_period_fraction=1.0,
            cost_facts=[
                SubjectCostFacts("HeatPump", ComponentCostFacts(asset_class=ComponentType.HEAT_PUMP, size=8.2, size_unit=Units.KILOWATT))
            ],
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=4000.0)],
        )
        perspective = Perspective(
            id="greenfield_gross", installation_context=InstallationContext.GREENFIELD, subsidy_mode=SubsidyMode.none()
        )
        database = CostDatabase()
        result_2026 = EconomicEvaluator(database, parameters.economic_parameters).evaluate(inputs, perspective)
        result_2024 = EconomicEvaluator(
            database, parameters.economic_parameters.__class__(country="DE", price_basis_year=2024)
        ).evaluate(inputs, perspective)

        assert result_2026.parameters.price_basis_year == 2026
        assert result_2026.total_npv_in_euro.best_estimate != pytest.approx(result_2024.total_npv_in_euro.best_estimate)
        # Electricity CO2 uses DE 2026 (0.344 kg/kWh), not DE 2024 (0.338 kg/kWh).
        assert result_2026.lifecycle_co2_result.emission_factor_by_carrier_in_kg_per_kwh[
            EnergyCarrier.ELECTRICITY.value
        ] == pytest.approx(0.344, rel=1e-6)
