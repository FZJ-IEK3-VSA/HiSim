"""Test for generic pv system."""

import dataclasses
import math
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import pytest

from hisim import component, loadtypes as lt, log, simulator as sim
from hisim.components import generic_pv_system, weather
from hisim.components.generic_pv_system import calculation
from hisim.config import ComponentID, ConfigSizingError, SizingContext, concrete
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.contracts.run_record import PostProcessingInput, RunParameters
from hisim.postprocessing.kpi_computation.compute_kpis import KpiGenerator
from hisim.postprocessing.postprocessing_datatransfer import PostProcessingDataTransfer
from tests import functions_for_testing as fft
from tests.test_pv_preparation import Given


def _run_pv_at_timestep_655(
    pvs_config: "generic_pv_system.PVSystemConfig",
    expected_power_w: float,
    seconds_per_timestep: int = 60,
) -> None:
    """Build a PVSystem + Aachen weather harness and assert power/energy at ts 655.

    Constructs full-year SimulationParameters, Aachen
    Weather, and PVSystem from ``pvs_config``; wires the eight weather outputs to
    the PV system's inputs; assigns global indices; simulates timestep 655 with
    the weather component running before the PV system (see KB-4375); and asserts
    that the electricity output matches ``expected_power_w`` and that the energy
    output equals the power times the timestep length in hours.

    Args:
        pvs_config: A fully configured PVSystemConfig (including ``power_in_watt``).
        expected_power_w: Expected electricity output in watts at timestep 655.
        seconds_per_timestep: Simulation timestep length in seconds.

    Returns:
        None
    """

    mysim = sim.SimulationParameters.full_year(
        year=2021, seconds_per_timestep=seconds_per_timestep
    )

    # Weather: 6 outputs
    # PVS:  1 output

    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")
    my_weather = weather.Weather(
        config=my_weather_config, my_simulation_parameters=mysim
    )

    my_pvs = generic_pv_system.PVSystem(
        config=pvs_config, my_simulation_parameters=mysim
    )
    fft.prepare_together(my_weather, my_pvs)
    number_of_outputs = fft.get_number_of_outputs([my_weather, my_pvs])
    stsv: component.SingleTimeStepValues = component.SingleTimeStepValues(
        number_of_outputs
    )

    my_pvs.t_out_channel.source_output = my_weather.air_temperature_output
    my_pvs.azimuth_channel.source_output = my_weather.azimuth_output
    my_pvs.dni_channel.source_output = my_weather.dni_output
    my_pvs.dni_extra_channel.source_output = my_weather.dni_extra_output
    my_pvs.dhi_channel.source_output = my_weather.dhi_output
    my_pvs.ghi_channel.source_output = my_weather.ghi_output
    my_pvs.apparent_zenith_channel.source_output = (
        my_weather.apparent_zenith_output
    )
    my_pvs.wind_speed_channel.source_output = my_weather.wind_speed_output

    fft.add_global_index_of_components([my_weather, my_pvs])

    timestep = 655
    my_weather.i_simulate(timestep, stsv, False)
    my_pvs.i_simulate(timestep, stsv, False)
    log.information(
        f"pv electricity output [W]: {stsv.values[my_pvs.electricity_output_channel.global_index]}"
    )
    log.information(
        f"pv electricity energy output [Wh]: {stsv.values[my_pvs.electricity_energy_output_channel.global_index]}"
    )

    # check pv electricity output [W] in timestep 655
    assert (
        pytest.approx(
            stsv.values[my_pvs.electricity_output_channel.global_index]
        )
        == expected_power_w
    )

    # Check pv energy output channel [Wh] which should be the electricity
    # output in W times the timestep length in hours
    assert pytest.approx(
        stsv.values[my_pvs.electricity_energy_output_channel.global_index]
    ) == expected_power_w * (seconds_per_timestep / 3600)


@pytest.mark.extendedbase
def test_photovoltaic_sandia() -> None:
    """Test the generic PV system with the SANDIA module/inverter databases.

    Configures a PVSystem using a Hanwha HSL60P6-PA-4-250T module and an ABB
    MICRO-0.25 inverter from the SANDIA databases, wires it to an Aachen weather
    component, and asserts the electricity output and energy output at timestep 655. The
    modules give 417.52 W DC, of which the default system loss of 14 % leaves 359.07 W for
    the inverters, which make 277.82 W AC of it.
    """
    my_pvs_config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    my_pvs_config.module_name = "Hanwha HSL60P6-PA-4-250T [2013]"
    my_pvs_config.module_database = generic_pv_system.PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE
    my_pvs_config.inverter_name = "ABB__MICRO_0_25_I_OUTD_US_208_208V__CEC_2014_"
    my_pvs_config.inverter_database = generic_pv_system.PVLibModuleAndInverterEnum.SANDIA_INVERTER_DATABASE
    my_pvs_config.power_in_watt = 10 * 1e3
    my_pvs_config.installation_location = lt.InstallationLocation.UNHEATED_SPACE
    _run_pv_at_timestep_655(
        pvs_config=my_pvs_config, expected_power_w=277.8189390170622
    )


@pytest.mark.extendedbase
def test_photovoltaic_cec() -> None:
    """Test the generic PV system with the default CEC module/inverter databases.

    Configures a PVSystem using the default CEC module behind the generic PVWatts inverter,
    wires it to an Aachen weather component, and asserts the electricity output and energy
    output at timestep 655. The modules give 385.92 W DC, of which the default system loss of
    14 % leaves 331.89 W for the inverter. That is 3.3 % of the array's peak power, a low load at
    which the PVWatts curve's efficiency is only 82 %, so the output is 272.79 W AC.
    """
    my_pvs_config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    my_pvs_config.power_in_watt = 10 * 1e3
    my_pvs_config.installation_location = lt.InstallationLocation.UNHEATED_SPACE
    _run_pv_at_timestep_655(
        pvs_config=my_pvs_config, expected_power_w=272.78954030755034
    )


def _prepare_rooftop_array(
    power_in_watt: float,
    cache_dir: str,
    *,
    inverter_name: Optional[str] = None,
    integrate_inverter: bool = True,
) -> generic_pv_system.PVSystem:
    """Prepare a rooftop array of the given power on one Aachen day at 900 s using an isolated cache."""
    parameters = sim.SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    parameters.cache_directories = [cache_dir]
    weather_config = weather.WeatherConfig.preset_aachen("Weather")
    my_weather = weather.Weather(config=weather_config, my_simulation_parameters=parameters)
    config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    config.power_in_watt = power_in_watt
    config.installation_location = lt.InstallationLocation.UNHEATED_SPACE
    config.integrate_inverter = integrate_inverter
    if inverter_name is not None:
        config.inverter_name = inverter_name
    my_pvs: generic_pv_system.PVSystem = generic_pv_system.PVSystem(config=config, my_simulation_parameters=parameters)
    fft.prepare_together(my_weather, my_pvs)
    return my_pvs


@pytest.mark.base
def test_every_run_logs_the_size_of_its_generic_inverter(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both cold and cached preparations log one PVWatts size line; non-generic or no-inverter runs log none."""
    messages: List[str] = []
    monkeypatch.setattr(log, "information", lambda message, *args: messages.append(message))
    cache_dir = str(tmp_path / "cache")
    expected = "PVSystem: generic PVWatts V5 inverter of 9090.91 W AC for 10000.00 W of modules (DC/AC ratio 1.1)."

    _prepare_rooftop_array(10000.0, cache_dir)
    _prepare_rooftop_array(10000.0, cache_dir)
    assert [message for message in messages if "PVWatts" in message] == [expected, expected]

    messages.clear()
    _prepare_rooftop_array(10000.0, cache_dir, integrate_inverter=False)
    assert [message for message in messages if "PVWatts" in message] == []


@pytest.mark.base
def test_generic_inverter_enum_normalizes_to_string_value_for_recording() -> None:
    """Passing GenericInverter.PVWATTS stores its string value (not the Enum) so record.py round-trips."""
    config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    config = dataclasses.replace(config, inverter_name=generic_pv_system.GenericInverter.PVWATTS)
    assert isinstance(config.inverter_name, str)
    assert not isinstance(config.inverter_name, generic_pv_system.GenericInverter)
    assert config.inverter_name == generic_pv_system.GenericInverter.PVWATTS.value


@pytest.mark.base
@pytest.mark.parametrize("impossible_power_in_watt", [float("nan"), float("inf"), -1.0])
def test_a_peak_power_no_array_can_have_is_refused_by_name(tmp_path, impossible_power_in_watt: float) -> None:
    """A NaN, infinite or negative ``power_in_watt`` is refused at preparation, naming the field.

    Catches: a NaN peak power that would turn every output into NaN and fail only after the run.
    """
    with pytest.raises(ValueError, match="PVSystem: power_in_watt must be a finite number"):
        _prepare_rooftop_array(impossible_power_in_watt, str(tmp_path / "cache"))


@pytest.mark.extendedbase
def test_photovoltaic_cache_roundtrip(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that the PV cache is written at prepare time and read back identically.

    Builds an Aachen weather component and a default (CEC) PV system with an
    isolated cache directory, runs the preparation phase, and asserts
    that the PV cache file exists immediately afterwards — before a
    single i_simulate call — so that even interrupted simulations populate the
    cache. Then prepares a second PV system with the identical configuration
    and asserts that it takes the cache-hit path and yields exactly the same
    per-timestep AC, DC and solar-power ratios as the freshly computed run:
    the binary cache entry keeps every float64 bit.
    """
    my_sim_params = sim.SimulationParameters.full_year(
        year=2021, seconds_per_timestep=3600
    )
    my_sim_params.cache_dir_path = str(tmp_path)

    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")
    my_weather = weather.Weather(
        config=my_weather_config, my_simulation_parameters=my_sim_params
    )

    my_pvs_config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    my_pvs_config.power_in_watt = 10 * 1e3
    my_pvs_config.installation_location = lt.InstallationLocation.UNHEATED_SPACE
    my_pvs = generic_pv_system.PVSystem(
        config=my_pvs_config, my_simulation_parameters=my_sim_params
    )
    assert not list(tmp_path.glob("pv_series_*.cache")), "The isolated cache directory must start out empty."

    fft.prepare_components(my_weather, my_pvs)

    # The cache must be written in the preparation phase, not at the end of the
    # simulation loop, so that interrupted runs still populate it.
    assert len(list(tmp_path.glob("pv_series_*.cache"))) == 1
    fft.prepare_together(my_weather, my_pvs)
    assert len(my_pvs.power_ratio_series.ac_power_ratio) == my_sim_params.timesteps

    my_pvs_cached = generic_pv_system.PVSystem(
        config=my_pvs_config, my_simulation_parameters=my_sim_params
    )
    monkeypatch.delattr(calculation, "produce_pv_series")
    fft.prepare_together(my_weather, my_pvs_cached)

    for name in ("ac_power_ratio", "dc_power_ratio", "solar_power_on_modules_ratio"):
        cached, computed = getattr(my_pvs_cached.power_ratio_series, name), getattr(my_pvs.power_ratio_series, name)
        assert cached is not computed and cached.tobytes() == computed.tobytes(), name


@pytest.mark.base
def test_a_rooftop_array_records_the_share_it_was_sized_with() -> None:
    """Test that a rooftop-sized config states the share it was sized with, applied exactly once.

    The rooftop law multiplies the roof's maximum by ``share_of_maximum_pv_potential`` and writes
    the *result* into ``power_in_watt``, while the share stays beside it as the provenance of that
    number. This test asserts both halves: a configuration resolved at half the rooftop potential
    still carries ``0.5``, and its power is the singly-applied power -- exactly what
    ``size_pv_system`` returns for the same share, and half (up to the two decimals that function
    rounds to) of the power the same rooftop yields at a share of ``1.0``.
    """
    rooftop_area_in_m2 = 120.0
    module_name = "Trina Solar TSM-435NE09RC.05"
    module_database = generic_pv_system.PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE

    half = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    half.share_of_maximum_pv_potential = 0.5
    half_config = half.resolve(
        SizingContext(roof_area_in_m2=rooftop_area_in_m2, technical_room_location=PvBalance.UNHEATED)
    )
    full_config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem").resolve(
        SizingContext(roof_area_in_m2=rooftop_area_in_m2, technical_room_location=PvBalance.UNHEATED)
    )

    assert half_config.share_of_maximum_pv_potential == 0.5
    assert full_config.share_of_maximum_pv_potential == 1.0

    expected_power_in_watt = generic_pv_system.PVSystemConfig.size_pv_system(
        rooftop_area_in_m2=rooftop_area_in_m2,
        share_of_maximum_pv_potential=0.5,
        module_name=module_name,
        module_database=module_database,
    )
    assert half_config.power_in_watt == expected_power_in_watt
    assert half_config.power_in_watt == pytest.approx(concrete(full_config.power_in_watt) / 2, abs=0.01)


@pytest.mark.base
def test_a_rooftop_record_re_executes_to_the_same_power() -> None:
    """Catches a scaled array whose own record would rebuild a differently sized array.

    A share is only worth recording if the record it lands in reproduces the run it describes.
    The share must survive because it is the provenance, and the power must survive *unscaled*,
    because the block already carries the scaled number: a reader that applied the recorded share
    to the recorded power a second time would halve a half-share array on every re-run.
    """
    half = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    half.share_of_maximum_pv_potential = 0.5
    scaled_config = half.resolve(SizingContext(roof_area_in_m2=120.0, technical_room_location=PvBalance.UNHEATED))

    re_executed = fft.round_trip_config_block(
        scaled_config, generic_pv_system.PVSystemConfig, "PVSystem"
    )

    assert re_executed.share_of_maximum_pv_potential == 0.5
    assert re_executed.power_in_watt == scaled_config.power_in_watt
    assert re_executed == scaled_config


@pytest.mark.base
def test_the_rooftop_preset_reproduces_the_array_the_scaled_factory_built() -> None:
    """Pins the numbers the deleted ``get_scaled_pv_system`` factory produced for the fleet.

    The conversion is only neutral if the preset plus the law lands on the same array the factory
    did. The archetype roof of the building sizers is 168.9 m2, which the factory turned into
    22 272.28 W of Trina modules; the preset resolved against that roof area has to agree, digit
    for digit, or every recorded twin in the fleet moved.
    """
    config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem").resolve(
        SizingContext(roof_area_in_m2=168.9, technical_room_location=PvBalance.UNHEATED)
    )

    assert config.power_in_watt == 22272.28
    assert config.module_name == "Trina Solar TSM-435NE09RC.05"
    assert config.module_database is generic_pv_system.PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE
    assert config.inverter_name == generic_pv_system.GenericInverter.PVWATTS.value
    assert config.inverter_database is generic_pv_system.PVLibModuleAndInverterEnum.CEC_INVERTER_DATABASE
    assert (config.azimuth, config.tilt, config.time) == (180, 30, 2019)
    assert config.integrate_inverter is True
    assert config.load_module_data is False


@pytest.mark.base
def test_a_pinned_power_survives_the_rooftop_law() -> None:
    """Catches the law overwriting a power the author stated.

    An array whose power is known is configured by pinning ``power_in_watt``; the roof then says
    nothing about it, and a context without a roof area at all must still resolve. This is the
    path the three demo setups take (D-13) and the one an archetype with a stated PV capacity
    takes.
    """
    config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    config.power_in_watt = 10000.0

    resolved = config.resolve(SizingContext(technical_room_location=PvBalance.UNHEATED))

    assert resolved.power_in_watt == 10000.0


@pytest.mark.base
def test_the_rooftop_law_contributes_the_resolved_peak_power() -> None:
    """The fact the battery reads is the array that was built, not the roof's maximum.

    Failure mode caught: the contribution reading a field that is still ``AUTO``, or reporting the
    rooftop maximum rather than the share of it that was installed -- the battery would then be
    sized for an array nobody has.
    """
    half = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    half.share_of_maximum_pv_potential = 0.5
    resolved = half.resolve(SizingContext(roof_area_in_m2=120.0, technical_room_location=PvBalance.UNHEATED))

    contribution = generic_pv_system.PVSystemConfig.SIZING_CONTRIBUTIONS[0]
    assert contribution.facts == ("pv_peak_power_in_watt",)
    assert contribution.compute(resolved, SizingContext()) == {
        "pv_peak_power_in_watt": resolved.power_in_watt
    }


@pytest.mark.base
def test_the_rooftop_law_refuses_a_context_without_a_roof() -> None:
    """Catches an unsized array reaching a simulation because nothing provided the roof area.

    The law has exactly one fact to work from, so a context without it cannot produce a number.
    The refusal has to name the fact, because a setup that forgot to resolve against its building
    has no other clue as to what is missing.
    """
    config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")

    with pytest.raises(ConfigSizingError, match="roof_area_in_m2"):
        config.resolve(SizingContext(technical_room_location=PvBalance.UNHEATED))


@pytest.mark.base
def test_the_rooftop_law_refuses_a_module_it_has_no_area_for() -> None:
    """Catches a ``config:`` override of the module alone silently sizing the wrong array.

    The module table carries two pairs and nothing else, so overriding ``module_name`` without the
    database it belongs to -- or naming a module the repository has no area and rating for -- has
    to stop the build rather than fall through to a default panel. The message names the module,
    because that is the value the author has to correct.
    """
    config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    config.module_name = "No Such Module [2099]"

    with pytest.raises(ConfigSizingError, match="No Such Module"):
        config.resolve(SizingContext(roof_area_in_m2=120.0, technical_room_location=PvBalance.UNHEATED))


@pytest.mark.base
@pytest.mark.parametrize("impossible_share", [2.0, -0.5])
def test_a_share_that_is_not_a_share_is_refused(impossible_share: float) -> None:
    """Catches a share outside [0, 1] sizing an array in silence instead of stopping.

    The share is multiplied onto the roof's maximum, so a percentage typed as a fraction or a
    negative value produces a run that finishes and reports plausible numbers for an array nobody
    asked for. The refusal has to name the value, because the number that is wrong is the only
    clue. It lives in ``__post_init__``, so every construction path reaches it -- the preset, a
    ``dataclasses.replace`` and a configuration read back from a file alike.
    """
    with pytest.raises(ValueError, match=str(impossible_share)):
        dataclasses.replace(
            generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem"),
            share_of_maximum_pv_potential=impossible_share,
        )


class PvBalance:
    """A PV array beside the Aachen weather over the first days of June 2021 at 900 s, stepped output by output.

    The tests of the split loss read every output of the array in every step: the sun on the modules, the DC and the
    AC power, the module loss, the inverter loss and the two released-heat outputs.
    """

    #: The technical room of a house with an unheated cellar, the location the sizing tests resolve against.
    UNHEATED: lt.InstallationLocation = lt.InstallationLocation.UNHEATED_SPACE
    #: The first step and the number of steps the tests read: 1 June 2021, 00:00, for three days at 900 s.
    FIRST_TIMESTEP: int = 151 * 96
    NUMBER_OF_TIMESTEPS: int = 3 * 96

    @classmethod
    def outputs_per_step(
        cls, installation_location: lt.InstallationLocation, integrate_inverter: bool = True, **fields: Any
    ) -> List[Dict[str, float]]:
        """Simulate a 10 kWp default rooftop array and return its outputs, by field name, in every step read.

        Args:
            installation_location: Where the array's inverter stands.
            integrate_inverter: Whether the inverter is simulated.
            fields: Other fields of the configuration, by name.

        Returns:
            One mapping from output field name to value, in W, per step.
        """
        my_weather, my_pvs = cls.prepared(installation_location, integrate_inverter=integrate_inverter, **fields)
        fft.add_global_index_of_components([my_weather, my_pvs])
        stsv = component.SingleTimeStepValues(fft.get_number_of_outputs([my_weather, my_pvs]))
        steps: List[Dict[str, float]] = []
        for timestep in range(cls.FIRST_TIMESTEP, cls.FIRST_TIMESTEP + cls.NUMBER_OF_TIMESTEPS):
            my_weather.i_simulate(timestep, stsv, False)
            my_pvs.i_simulate(timestep, stsv, False)
            steps.append({output.field_name: stsv.values[output.global_index] for output in my_pvs.outputs})
        return steps

    @staticmethod
    def prepared(installation_location: lt.InstallationLocation, **fields: Any) -> Tuple[weather.Weather, generic_pv_system.PVSystem]:
        """Return the Aachen weather and a 10 kWp default rooftop array over the year 2021 at 900 s, both prepared.

        Args:
            installation_location: Where the array's inverter stands.
            fields: Other fields of the configuration, by name.

        Returns:
            The weather and the array.
        """
        parameters = sim.SimulationParameters.full_year(year=2021, seconds_per_timestep=900)
        weather_config = weather.WeatherConfig.preset_aachen("Weather")
        my_weather = weather.Weather(config=weather_config, my_simulation_parameters=parameters)
        config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
        config.power_in_watt = 10000.0
        config.installation_location = installation_location
        my_pvs = generic_pv_system.PVSystem(config=dataclasses.replace(config, **fields), my_simulation_parameters=parameters)
        fft.prepare_together(my_weather, my_pvs)
        return my_weather, my_pvs


@pytest.mark.base
@pytest.mark.parametrize("installation_location", list(lt.InstallationLocation))
def test_the_array_closes_with_the_sun_the_ac_power_and_both_losses_in_every_step(
    installation_location: lt.InstallationLocation,
) -> None:
    """Sun = AC + module loss + inverter loss per step, DC >= AC, and the location fills one released-heat output.

    The module loss is the sun minus the DC power, the inverter loss the DC minus the AC power; the inverter loss leaves
    through ``HeatToHeatedZoneInWatt`` in the heated zone and through ``HeatLossInWatt`` elsewhere, and the other one
    is 0 in every step. Catches: a loss booked twice or not at all, a negative module or inverter loss, and a location
    that fills the wrong output.
    """
    steps = PvBalance.outputs_per_step(installation_location)
    pv = generic_pv_system.PVSystem
    for values in steps:
        sun, dc, ac = values[pv.SolarPowerOnModulesInWatt], values[pv.DcPowerInWatt], values[pv.ElectricityOutput]
        released = values[pv.HeatToHeatedZoneInWatt] + values[pv.HeatLossInWatt]
        assert sun == pytest.approx(ac + values[pv.ModuleLossInWatt] + released, abs=1e-9)
        assert values[pv.ModuleLossInWatt] == pytest.approx(sun - dc, abs=1e-9)
        assert released == pytest.approx(dc - ac, abs=1e-9)
        assert sun >= dc >= ac and dc >= 0.0
        idle = pv.HeatLossInWatt if installation_location.releases_into_heated_zone else pv.HeatToHeatedZoneInWatt
        assert values[idle] == 0.0
    assert max(values[pv.HeatToHeatedZoneInWatt] + values[pv.HeatLossInWatt] for values in steps) > 100.0


@pytest.mark.base
@pytest.mark.parametrize("mode", [mode for mode in Given.MODES if mode != "parameters fetched online"])
def test_the_system_loss_reduces_the_power_the_inverter_receives_in_every_mode(mode: str) -> None:
    """With 14 % loss every step gives 86 % of the DC power without it, on the same sun, and the balance still closes.

    Without an inverter the AC power falls by the same share. The fifth mode differs only in where the parameters come
    from, and needs the internet. Catches: a loss applied in one pvlib model only, to the sun, or twice.
    """
    pv = generic_pv_system.PVSystem
    fields = Given.MODES[mode]
    lossless = PvBalance.outputs_per_step(lt.InstallationLocation.OUTDOORS, system_loss_in_percent=0.0, **fields)
    default = PvBalance.outputs_per_step(lt.InstallationLocation.OUTDOORS, **fields)

    assert max(values[pv.ElectricityOutput] for values in lossless) > 5000.0
    for without, with_loss in zip(lossless, default, strict=True):
        assert with_loss[pv.DcPowerInWatt] == pytest.approx(0.86 * without[pv.DcPowerInWatt], abs=1e-9)
        if mode == "no inverter":
            assert with_loss[pv.ElectricityOutput] == with_loss[pv.DcPowerInWatt]
        assert with_loss[pv.SolarPowerOnModulesInWatt] == pytest.approx(without[pv.SolarPowerOnModulesInWatt], rel=1e-12)
        assert with_loss[pv.SolarPowerOnModulesInWatt] == pytest.approx(
            with_loss[pv.ElectricityOutput] + with_loss[pv.ModuleLossInWatt] + with_loss[pv.HeatLossInWatt], abs=1e-9
        )


@pytest.mark.base
def test_an_array_behind_a_small_inverter_delivers_the_inverters_full_rating() -> None:
    """One 250 W microinverter per 435.16 W module limits a 10 kWp array to 5,745 W AC, with the default system loss too.

    On the clear June days the modules give more than the inverter takes even after the loss, so the loss does not lower
    the highest output. Catches: a loss taken off the AC power, which would end at 86 % of the rating.
    """
    pv = generic_pv_system.PVSystem
    rating_in_watt = 250.0 / 435.16 * 10000.0

    steps = PvBalance.outputs_per_step(lt.InstallationLocation.OUTDOORS, **Given.MODES["named row, CEC modules"])
    assert max(values[pv.ElectricityOutput] for values in steps) == pytest.approx(rating_in_watt, rel=1e-9)


@pytest.mark.base
def test_an_array_its_inverter_hardly_limits_yields_less_by_about_the_system_loss() -> None:
    """Over the year in Aachen the default array yields 14 % less with the default loss, within half a percentage point.

    The generic inverter limits it in 8 hours without the loss and in none with it, and works a little less efficiently
    at the lower load. Catches: a prepared series without the loss, or one that takes it off twice.
    """
    yields = []
    for loss_in_percent in (0.0, 14.0):
        _, my_pvs = PvBalance.prepared(lt.InstallationLocation.OUTDOORS, system_loss_in_percent=loss_in_percent)
        yields.append(float(my_pvs.power_ratio_series.ac_power_ratio.sum()))

    assert yields[1] / yields[0] == pytest.approx(0.86, abs=0.005)


@pytest.mark.base
def test_the_default_system_loss_is_the_product_of_its_sourced_parts() -> None:
    """The eight parts of PVWatts V5, Table 6, in percent, multiplied as Eqn. 9 says and rounded, give 14 %."""
    parts_in_percent = {
        "soiling": 2.0,
        "shading": 3.0,
        "mismatch": 2.0,
        "wiring": 2.0,
        "connections": 0.5,
        "light-induced degradation": 1.5,
        "nameplate rating": 1.0,
        "availability": 3.0,
    }
    total_in_percent = 100.0 * (1.0 - math.prod(1.0 - part / 100.0 for part in parts_in_percent.values()))

    assert generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem").system_loss_in_percent == round(total_in_percent) == 14.0


@pytest.mark.base
@pytest.mark.parametrize("impossible_loss_in_percent", [-1.0, 100.0, 140.0, float("nan")])
def test_a_system_loss_that_is_no_loss_is_refused(impossible_loss_in_percent: float) -> None:
    """A negative loss would invent electricity, and one of 100 % or more an array that yields nothing or consumes."""
    config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")

    with pytest.raises(ValueError, match="system loss is a percentage from 0 to below 100"):
        dataclasses.replace(config, system_loss_in_percent=impossible_loss_in_percent)


@pytest.mark.base
def test_without_an_inverter_the_array_loses_nothing_in_it() -> None:
    """With ``integrate_inverter`` false the DC power is the AC power and both released-heat outputs are 0 in every step.

    Catches: an inverter loss booked for an array simulated without an inverter, which would heat the building with
    energy the array never lost.
    """
    steps = PvBalance.outputs_per_step(lt.InstallationLocation.HEATED_ZONE, integrate_inverter=False)
    pv = generic_pv_system.PVSystem
    assert all(values[pv.DcPowerInWatt] == values[pv.ElectricityOutput] for values in steps)
    assert all(values[pv.HeatToHeatedZoneInWatt] == 0.0 == values[pv.HeatLossInWatt] for values in steps)
    assert max(values[pv.ElectricityOutput] for values in steps) > 1000.0


@pytest.mark.base
def test_the_released_heat_goes_to_the_output_of_the_location() -> None:
    """``released_heat_in_watt`` puts the inverter loss into the heated zone there and out of the house elsewhere.

    120 W give ``(120.0, 0.0)`` in the heated zone and ``(0.0, 120.0)`` in an unheated space and outdoors; a negative
    loss is passed on unchanged. Catches: a location that fills the wrong output, or both.
    """
    released = generic_pv_system.PVSystem.released_heat_in_watt
    assert released(lt.InstallationLocation.HEATED_ZONE, 120.0) == (120.0, 0.0)
    assert released(lt.InstallationLocation.UNHEATED_SPACE, 120.0) == (0.0, 120.0)
    assert released(lt.InstallationLocation.OUTDOORS, 120.0) == (0.0, 120.0)
    assert released(lt.InstallationLocation.HEATED_ZONE, -0.5) == (-0.5, 0.0)


@pytest.mark.base
def test_the_ports_of_the_split_loss() -> None:
    """The module loss is a loss of sunlight, the heated-zone output room heat for the building, the other a loss of electricity.

    The DC power carries no port; the single loss output of before and an inverter-loss output are gone. Catches: an
    inverter loss booked as unconverted sunlight, and a port on an output that only tells the split.
    """
    config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    config.power_in_watt = 10000.0
    config.installation_location = lt.InstallationLocation.HEATED_ZONE
    my_pvs = generic_pv_system.PVSystem(
        config=config, my_simulation_parameters=sim.SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    )
    ports = {output.field_name: output.energy_port for output in my_pvs.outputs}
    pv = generic_pv_system.PVSystem
    assert ports[pv.ModuleLossInWatt] == EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.SOLAR)
    assert ports[pv.HeatToHeatedZoneInWatt] == EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE
    assert ports[pv.HeatLossInWatt] == EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ELECTRICITY)
    assert ports[pv.DcPowerInWatt] is None
    assert "ModuleAndInverterLossInWatt" not in ports and "InverterLossInWatt" not in ports


@pytest.mark.base
def test_the_installation_location_follows_the_technical_room_unless_pinned() -> None:
    """Left ``AUTO`` the location is the building's technical room; a pinned location stays; no building refuses it.

    Catches: an inverter that ignores the house it stands in, a pinned location the sizing overwrites, and an array
    without a building that runs with a location nobody chose.
    """
    context = SizingContext(technical_room_location=lt.InstallationLocation.HEATED_ZONE)
    config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    config.power_in_watt = 10000.0
    assert config.resolve(context).installation_location is lt.InstallationLocation.HEATED_ZONE

    pinned = dataclasses.replace(config, installation_location=lt.InstallationLocation.OUTDOORS)
    assert pinned.resolve(context).installation_location is lt.InstallationLocation.OUTDOORS

    with pytest.raises(ConfigSizingError, match="technical_room_location"):
        config.resolve(SizingContext())


class TestPvSystemComponentKpis:
    """Each PVSystem instance reports its own unrounded ``PV production`` KPI; the building General total sums them."""

    @staticmethod
    def _pv_instance(name: str, seconds_per_timestep: int = 3600) -> generic_pv_system.PVSystem:
        """Build a rooftop PVSystem instance under ``name`` without running weather preparation."""
        parameters = sim.SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep)
        config = generic_pv_system.PVSystemConfig.preset_rooftop(name)
        config.component_id = ComponentID(name=name)
        config.power_in_watt = 5000.0
        config.installation_location = lt.InstallationLocation.UNHEATED_SPACE
        pv_system: generic_pv_system.PVSystem = generic_pv_system.PVSystem(
            config=config, my_simulation_parameters=parameters
        )
        return pv_system

    @staticmethod
    def _run_kpi_generator(
        arrays: List[Tuple[generic_pv_system.PVSystem, List[float]]],
    ) -> KpiGenerator:
        """Collect component KPIs and derived building KPIs for one or more PVSystem instances."""
        all_outputs: List[component.ComponentOutput] = []
        columns: Dict[int, List[float]] = {}
        for pv_system, ac_powers_in_watt in arrays:
            for output in pv_system.outputs:
                col_index = len(all_outputs)
                all_outputs.append(output)
                columns[col_index] = (
                    ac_powers_in_watt if output is pv_system.electricity_output_channel else [0.0] * len(ac_powers_in_watt)
                )
        results = pd.DataFrame(columns)
        parameters = arrays[0][0].my_simulation_parameters
        records = tuple(
            pv_system.run_record(all_outputs=all_outputs, postprocessing_results=results, include_kpis=True)
            for pv_system, _ in arrays
        )
        run_record = PostProcessingInput(
            run_parameters=RunParameters.from_simulation_parameters(parameters),
            results=results,
            outputs=tuple(output.to_record() for output in all_outputs),
            components=records,
        )
        ppdt = PostProcessingDataTransfer(
            results=results,
            all_outputs=[],
            simulation_parameters=parameters,
            wrapped_components=[],
            mode=1,
            setup_function="test",
            execution_time_in_s=0.0,
            results_monthly=None,
            results_cumulative=None,
            run_record=run_record,
        )
        building = arrays[0][0].component_id.building_label
        return KpiGenerator(post_processing_data_transfer=ppdt, building_objects_in_district_list=[building])

    @pytest.mark.base
    def test_single_pv_reports_unrounded_production_and_clips_night_draw(self) -> None:
        """Catches a PV instance dropping negative night-standby clipping or rounding away precision."""
        pv_system = self._pv_instance("PVSystem", seconds_per_timestep=3600)
        outputs = list(pv_system.outputs)
        frame = pd.DataFrame(
            {
                index: ([1234.0, 2000.0, -10.0] if output is pv_system.electricity_output_channel else [0.0, 0.0, 0.0])
                for index, output in enumerate(outputs)
            }
        )

        entries = pv_system.get_component_kpi_entries(outputs, frame)

        assert len(entries) == 1
        entry = entries[0]
        assert entry.name == "PV production"
        assert entry.unit == "kWh"
        assert entry.tag is KpiTagEnumClass.ROOFTOP_PV
        assert entry.value == pytest.approx(3.234, rel=1e-12)

    @pytest.mark.base
    def test_get_component_kpi_entries_refuses_missing_electricity_output(self) -> None:
        """Catches a missing ElectricityOutput, or one in kW, silently counted instead of failing loudly."""
        pv_system = self._pv_instance("PVSystem")
        outputs = [output for output in pv_system.outputs if output is not pv_system.electricity_output_channel]
        frame = pd.DataFrame({index: [0.0] for index in range(len(outputs))})

        with pytest.raises(ValueError, match="ElectricityOutput in W once; the run has it 0 times"):
            pv_system.get_component_kpi_entries(outputs, frame)
        pv_system.electricity_output_channel.unit = lt.Units.KILOWATT
        frame = pd.DataFrame({index: [0.0] for index in range(len(pv_system.outputs))})
        with pytest.raises(ValueError, match="ElectricityOutput in W once; the run has it 0 times"):
            pv_system.get_component_kpi_entries(list(pv_system.outputs), frame)

    @pytest.mark.base
    @pytest.mark.parametrize("power_in_watt", [-101.0, float("nan")])
    def test_a_power_below_any_night_draw_is_refused(self, power_in_watt: float) -> None:
        """Catches an array with the wrong sign reporting 0 kWh: 5 kW of modules draw at most 2 % of it, 100 W."""
        pv_system = self._pv_instance("PVSystem")
        frame = pd.DataFrame(
            {
                index: ([1234.0, power_in_watt] if output is pv_system.electricity_output_channel else [0.0, 0.0])
                for index, output in enumerate(pv_system.outputs)
            }
        )
        with pytest.raises(ValueError, match="sign of the power is wrong or a value is missing"):
            pv_system.get_component_kpi_entries(list(pv_system.outputs), frame)

    @pytest.mark.base
    def test_one_and_two_pv_instances_report_source_qualified_kpis_summing_to_general_total(self) -> None:
        """Catches per-instance PV KPIs colliding with each other or disagreeing with the derived General sum."""
        pv_south = self._pv_instance("PVSouth", seconds_per_timestep=3600)
        pv_west = self._pv_instance("PVWest", seconds_per_timestep=3600)

        one_gen = self._run_kpi_generator([(pv_south, [2500.0, 1234.0, -5.0])])
        one_finder = one_gen.finder
        one_general = one_finder.value(name="PV production", tag=KpiTagEnumClass.GENERAL, derived=True)
        one_component = one_finder.value(name="PV production", tag=KpiTagEnumClass.ROOFTOP_PV, source="PVSouth")
        assert one_general == pytest.approx(3.734, rel=1e-12)
        assert one_component == pytest.approx(3.734, rel=1e-12)

        two_gen = self._run_kpi_generator([(pv_south, [2500.0, 1234.0, -5.0]), (pv_west, [800.0, 1500.5, -10.0])])
        two_finder = two_gen.finder
        south_addr, south_entry = two_finder.one(name="PV production", source="PVSouth")
        west_addr, west_entry = two_finder.one(name="PV production", source="PVWest")
        general_addr, general_entry = two_finder.one(name="PV production", derived=True)
        assert south_addr.tag == KpiTagEnumClass.ROOFTOP_PV.value and south_addr.source is not None
        assert west_addr.tag == KpiTagEnumClass.ROOFTOP_PV.value and west_addr.source is not None
        assert general_addr.tag == KpiTagEnumClass.GENERAL.value and general_addr.source is None
        assert south_entry["value"] == pytest.approx(3.734, rel=1e-12)
        assert west_entry["value"] == pytest.approx(2.3005, rel=1e-12)
        assert south_entry["value"] + west_entry["value"] == pytest.approx(general_entry["value"], abs=1e-12)
