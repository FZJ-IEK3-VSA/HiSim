"""The heat pump's backup heating rod while its controller has not released it: it adds only the lift beyond the outlet limit.

The rod sits inside the heat pump, its rated power is the sized field ``heating_rod_rated_electrical_power_in_watt``
(9 kW, at most the machine's rated thermal power), and it heats at a COP of 1 where the required outlet exceeds the
compressor's maximal outlet, the configured maximal space-heating supply temperature (60 °C in these tests) or the
hot-water compressor ceiling; a request above the
compressor's capacity is not filled by it (owner decision of 2026-11-26) until the space-heating controller releases it,
which tests/test_heat_pump_backup_rod_release.py checks. Its electricity is the
output ``ElectricalInputPowerHeatingRod`` with its own energy port and part of the heat pump's total. The tests check the
pure share between compressor and rod (:meth:`BackupHeatingRod.heating`), the compressor's maximal outlet, the heat pump
in one step at 60 s and at 900 s, the sizing law, the KPI split and that the SCOP rating knows no rod.
"""

import math
from typing import ClassVar, Dict, List, Tuple

import pandas as pd
import pytest

from hisim import hydronics
from hisim.component import ComponentConnection
from hisim.components.more_advanced_heat_pump.backup_rod import BackupHeatingRod, RodAssistedHeating, RodHeatingCircuit
from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotCopHeatPump
from hisim.components.more_advanced_heat_pump.controller_dhw import HeatPumpDhwState, MoreAdvancedHeatPumpHPLibControllerDHW
from hisim.components.more_advanced_heat_pump.cycling import PartLoadRating
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig, PositionHotWaterStorageInSystemSetup
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpStepConditions, OperatingTrack
from hisim.components.more_advanced_heat_pump.seasonal_cop import ScopApplication, StandardizedSeasonalCop
from hisim.components.simple_water_storage import SimpleHotWaterStorage
from hisim.config import SizingContext, concrete
from hisim.contracts.compressor_running_time import HeatPumpMode
from hisim.loadtypes import EnergyBalanceCarrier, EnergyRole
from hisim.simulationparameters import SimulationParameters
from tests.test_heat_pump_dhw_controller import dhw_controller_with_fake_inputs
from tests.test_heat_pump_flow_booking import SingleStep

pytestmark = pytest.mark.base


class RodCase:
    """A heating circuit of 0.4 kg/s from a 60 °C return to a 65 °C required outlet, at a compressor COP of 2.5.

    0.4 kg/s carries 1672 W per kelvin, so the full-load request is 8360 W.
    """

    #: The circuit's flow at full load, in kg/s.
    MASS_FLOW_IN_KG_PER_SECOND: ClassVar[float] = 0.4
    #: The circuit's return temperature, in °C.
    RETURN_IN_CELSIUS: ClassVar[float] = 60.0
    #: The outlet the step asks for, in °C.
    REQUIRED_OUTLET_IN_CELSIUS: ClassVar[float] = 65.0
    #: The heat the flow carries per kelvin, in W/K.
    HEAT_PER_KELVIN_IN_WATT_PER_KELVIN: ClassVar[float] = 0.4 * 4180.0

    @classmethod
    def heating(
        cls,
        *,
        rated_electrical_power_in_watt: float = 9000.0,
        part_load_ratio: float = 1.0,
        capacity_in_watt: float = 10000.0,
        maximal_outlet_in_celsius: float = 75.0,
        required_outlet_in_celsius: float = REQUIRED_OUTLET_IN_CELSIUS,
        required_outlet_without_raise_in_celsius: float = REQUIRED_OUTLET_IN_CELSIUS,
        return_in_celsius: float = RETURN_IN_CELSIUS,
        released: bool = False,
    ) -> RodAssistedHeating:
        """Return the circuit's step shared between a compressor and a rod.

        Args:
            rated_electrical_power_in_watt: The rod's rated power, in W.
            part_load_ratio: The fraction of the step the request asks for at full load.
            capacity_in_watt: The compressor's thermal capacity, in W.
            maximal_outlet_in_celsius: The compressor's maximal outlet, in °C.
            required_outlet_in_celsius: The raised outlet the step asks for, in °C.
            required_outlet_without_raise_in_celsius: The outlet the step needs without a raise, in °C.
            return_in_celsius: The circuit's return temperature, in °C.
            released: Whether the space-heating controller released the rod for a capacity shortfall.

        Returns:
            The step.
        """
        return BackupHeatingRod(rated_electrical_power_in_watt=rated_electrical_power_in_watt).heating(
            RodHeatingCircuit(
                part_load_ratio=part_load_ratio,
                mass_flow_in_kg_per_second=cls.MASS_FLOW_IN_KG_PER_SECOND,
                return_temperature_in_celsius=return_in_celsius,
                required_outlet_temperature_in_celsius=required_outlet_in_celsius,
                required_outlet_temperature_without_raise_in_celsius=required_outlet_without_raise_in_celsius,
            ),
            compressor_thermal_capacity_in_watt=capacity_in_watt,
            compressor_maximal_outlet_temperature_in_celsius=maximal_outlet_in_celsius,
            compressor_cop=2.5,
            capacity_shortfall_released=released,
        )


class TestTheShareBetweenCompressorAndRod:
    """:meth:`BackupHeatingRod.heating`, the pure share of one step's request."""

    def test_where_the_compressor_copes_the_rod_does_not_run(self) -> None:
        """Catches a rod that runs without a shortfall: 8360 W asked of a 10 kW compressor that reaches 75 °C."""
        heating = RodCase.heating()
        assert heating.heating_rod_electrical_power_in_watt == 0.0
        assert heating.compressor_thermal_power_in_watt == pytest.approx(8360.0)
        assert heating.compressor_electrical_power_in_watt == pytest.approx(8360.0 / 2.5)
        assert heating.outlet_temperature_in_celsius == 65.0
        assert heating.compressor_share_of_full_output == pytest.approx(1.0)

    def test_a_request_above_the_capacity_below_the_maximal_outlet_runs_no_rod(self) -> None:
        """8360 W asked of a 6 kW compressor that reaches 75 °C without controller release: rod stays off, outlet falls short.

        Catches a rod that fills a transient request above the capacity when ``capacity_shortfall_released`` is false:
        a cold return after a hot-water charge would otherwise run the rod where no real unit's rod runs.
        """
        heating = RodCase.heating(capacity_in_watt=6000.0)
        assert heating.compressor_thermal_power_in_watt == pytest.approx(6000.0)
        assert heating.heating_rod_electrical_power_in_watt == 0.0
        assert heating.electrical_power_in_watt == pytest.approx(6000.0 / 2.5)
        assert heating.outlet_temperature_in_celsius == pytest.approx(60.0 + 6000.0 / 1672.0)

    def test_an_outlet_above_the_compressors_maximum_gets_the_lift_beyond_it_from_the_rod(self) -> None:
        """Case 2: the compressor stops at 62 °C, the rod lifts on to 65 °C, ``m c (T_required - T_max)`` = 5016 W."""
        heating = RodCase.heating(maximal_outlet_in_celsius=62.0)
        assert heating.compressor_thermal_power_in_watt == pytest.approx(RodCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN * 2.0)
        assert heating.heating_rod_electrical_power_in_watt == pytest.approx(
            RodCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN * 3.0
        )
        assert heating.outlet_temperature_in_celsius == 65.0
        assert heating.cop == pytest.approx(8360.0 / (3344.0 / 2.5 + 5016.0))

    def test_a_return_above_the_compressors_maximum_leaves_the_whole_lift_to_the_rod(self) -> None:
        """The compressor cannot heat water already above its maximal outlet: it stands, the rod lifts all 5 K."""
        heating = RodCase.heating(maximal_outlet_in_celsius=58.0)
        assert heating.compressor_thermal_power_in_watt == 0.0
        assert heating.compressor_electrical_power_in_watt == 0.0
        assert heating.compressor_share_of_full_output == 0.0
        assert heating.heating_rod_electrical_power_in_watt == pytest.approx(8360.0)
        assert heating.cop == pytest.approx(1.0)

    def test_a_rod_only_step_leaves_no_rounding_rest_to_the_compressor(self) -> None:
        """At a limit of 58 °C a 60.1 to 62 °C lift is the rod's alone; a rest of 1e-13 W would count as a compressor start."""
        rod_only = [
            RodCase.heating(
                part_load_ratio=ratio / 100.0, maximal_outlet_in_celsius=58.0,
                required_outlet_in_celsius=outlet, required_outlet_without_raise_in_celsius=outlet,
            )
            for ratio in range(1, 101) for outlet in (60.1, 61.3, 62.0)
        ]
        assert {heating.compressor_thermal_power_in_watt for heating in rod_only} == {0.0}

    def test_what_the_rod_cannot_cover_is_not_delivered(self) -> None:
        """A 2 kW rod beside a compressor that stops at 62 °C delivers 5344 W of the 8360 W, at an outlet of 63.20 °C."""
        heating = RodCase.heating(rated_electrical_power_in_watt=2000.0, maximal_outlet_in_celsius=62.0)
        assert heating.heating_rod_electrical_power_in_watt == 2000.0
        assert heating.thermal_power_in_watt == pytest.approx(3344.0 + 2000.0)
        assert heating.mass_flow_in_kg_per_second == RodCase.MASS_FLOW_IN_KG_PER_SECOND
        assert heating.outlet_temperature_in_celsius == pytest.approx(60.0 + 5344.0 / 1672.0)

    def test_a_capacity_below_the_request_beside_an_outlet_limit_gets_only_the_lift_beyond_the_limit(self) -> None:
        """A 2 kW compressor that stops at 62 °C: the rod adds the 5016 W above 62 °C, not the capacity's shortfall."""
        heating = RodCase.heating(capacity_in_watt=2000.0, maximal_outlet_in_celsius=62.0)
        assert heating.compressor_thermal_power_in_watt == pytest.approx(2000.0)
        assert heating.heating_rod_electrical_power_in_watt == pytest.approx(RodCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN * 3.0)
        assert heating.outlet_temperature_in_celsius == pytest.approx(60.0 + (2000.0 + 5016.0) / 1672.0)

    def test_a_heat_pump_without_a_rod_delivers_only_the_compressors_heat(self) -> None:
        """A 0 W rod adds nothing where a 9 kW one covers the 3 K beyond the compressor's 62 °C limit.

        The compressor stops at 62 °C with 3344 W; a 9 kW rod lifts the same circuit to 65 °C with 5016 W, while a
        0 W rod leaves the outlet at 62 °C and draws no electricity.
        """
        without = RodCase.heating(rated_electrical_power_in_watt=0.0, capacity_in_watt=6000.0, maximal_outlet_in_celsius=62.0)
        with_rod = RodCase.heating(capacity_in_watt=6000.0, maximal_outlet_in_celsius=62.0)
        assert with_rod.heating_rod_electrical_power_in_watt == pytest.approx(
            RodCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN * 3.0
        )
        assert without.heating_rod_electrical_power_in_watt == 0.0
        assert without.compressor_thermal_power_in_watt == pytest.approx(RodCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN * 2.0)
        assert without.thermal_power_in_watt == pytest.approx(RodCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN * 2.0)
        assert without.outlet_temperature_in_celsius == pytest.approx(62.0)

    #: Per-step energy decision ``E_rod = min(Q_unraised - Q_up_to_T_max, P_rod dt)`` in average powers: the part-load
    #: ratio, the compressor's maximal outlet in °C, and the rod's average power in W. The compressor stopping at 62 °C
    #: delivers ``r m c (62 - 60)`` over the step and the rod ``r m c (65 - 62)``.
    PER_STEP_ROWS: ClassVar[List[Tuple[float, float, float]]] = [
        (0.4, 62.0, 0.4 * 5016.0),
        (0.5, 62.0, 0.5 * 5016.0),
        (1.0, 62.0, 5016.0),
        (0.5, 75.0, 0.0),
    ]

    @pytest.mark.parametrize(("part_load_ratio", "maximal_outlet_in_celsius", "rod_in_watt"), PER_STEP_ROWS)
    def test_above_600_s_the_rod_covers_only_the_missing_share_of_the_step(
        self, part_load_ratio: float, maximal_outlet_in_celsius: float, rod_in_watt: float
    ) -> None:
        """Catches a rod that runs the whole requested share once the outlet crosses the limit, as the old switch did.

        At a ratio of 0.4 the averaged flow carries 3344 W from 60 to 65 °C: the compressor lifts it to 62 °C (1337.6 W)
        and the rod the remaining 3 K (2006.4 W), at the averaged flow and required outlet.
        """
        heating = RodCase.heating(part_load_ratio=part_load_ratio, maximal_outlet_in_celsius=maximal_outlet_in_celsius)
        assert heating.heating_rod_electrical_power_in_watt == pytest.approx(rod_in_watt, abs=1e-9)
        assert heating.thermal_power_in_watt == pytest.approx(part_load_ratio * 8360.0)
        assert heating.mass_flow_in_kg_per_second == pytest.approx(part_load_ratio * 0.4)
        assert heating.outlet_temperature_in_celsius == 65.0

    def test_a_part_loaded_step_at_the_limit_books_the_requested_share_as_running_time(self) -> None:
        """Catches a running share taken from the step's own share of the heat, which would book a full step.

        At a ratio of 0.4 the compressor gives 1337.6 W of the 3344 W with which it lifts the full flow to 62 °C, so it
        runs for 0.4 of the step.
        """
        heating = RodCase.heating(part_load_ratio=0.4, maximal_outlet_in_celsius=62.0)
        assert heating.compressor_share_of_full_output == pytest.approx(0.4)

    def test_a_rod_rated_above_the_shortfall_adds_no_more_than_the_shortfall(self) -> None:
        """The rod is capped by the lift beyond the maximal outlet, not run at its rating: 9 kW rated, 5016 W drawn."""
        assert RodCase.heating(maximal_outlet_in_celsius=62.0).heating_rod_electrical_power_in_watt == pytest.approx(5016.0)

    @pytest.mark.parametrize(
        ("raised_outlet_in_celsius", "unraised_outlet_in_celsius", "maximal_outlet_in_celsius", "expected_outlet_in_celsius"),
        [(65.0, 65.0, 75.0, 65.0), (75.0, 61.0, 62.0, 62.0), (75.0, 65.0, 62.0, 65.0)],
    )
    def test_the_outlet_aim_caps_a_raise_and_floors_it_at_the_unraised_outlet(
        self,
        raised_outlet_in_celsius: float,
        unraised_outlet_in_celsius: float,
        maximal_outlet_in_celsius: float,
        expected_outlet_in_celsius: float,
    ) -> None:
        """Catches an aim that follows a raised outlet or stops below a real unraised shortfall."""
        assert BackupHeatingRod.outlet_aim_temperature_in_celsius(
            required_outlet_temperature_in_celsius=raised_outlet_in_celsius,
            required_outlet_temperature_without_raise_in_celsius=unraised_outlet_in_celsius,
            compressor_maximal_outlet_temperature_in_celsius=maximal_outlet_in_celsius,
        ) == expected_outlet_in_celsius

    def test_a_raise_above_the_compressors_maximum_runs_no_rod(self) -> None:
        """Catches a rod that covers a raised target: the compressor stops at 62 °C, the rod's own target is 61 °C."""
        heating = RodCase.heating(
            maximal_outlet_in_celsius=62.0, required_outlet_in_celsius=75.0, required_outlet_without_raise_in_celsius=61.0
        )
        assert heating.heating_rod_electrical_power_in_watt == 0.0
        assert heating.outlet_temperature_in_celsius == pytest.approx(62.0)
        assert heating.compressor_thermal_power_in_watt == pytest.approx(RodCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN * 2.0)

    def test_a_raise_beside_a_real_shortfall_covers_only_the_unraised_outlet(self) -> None:
        """Catches a rod that follows the raised 75 °C target: it must still add the 3 K to the unraised 65 °C."""
        raised = RodCase.heating(
            maximal_outlet_in_celsius=62.0, required_outlet_in_celsius=75.0, required_outlet_without_raise_in_celsius=65.0
        )
        unraised = RodCase.heating(maximal_outlet_in_celsius=62.0)
        assert raised.heating_rod_electrical_power_in_watt == pytest.approx(5016.0)
        assert raised.outlet_temperature_in_celsius == pytest.approx(65.0)
        assert raised.thermal_power_in_watt == unraised.thermal_power_in_watt

    def test_a_part_loaded_raise_above_the_compressors_maximum_scales_the_capped_outlet_heat(self) -> None:
        """Catches a capped part-load step that books whole-step heat into an averaged flow."""
        heating = RodCase.heating(
            part_load_ratio=0.5,
            maximal_outlet_in_celsius=62.0,
            required_outlet_in_celsius=75.0,
            required_outlet_without_raise_in_celsius=61.0,
        )
        assert heating.heating_rod_electrical_power_in_watt == 0.0
        assert heating.outlet_temperature_in_celsius == pytest.approx(62.0)
        assert heating.mass_flow_in_kg_per_second == pytest.approx(0.5 * RodCase.MASS_FLOW_IN_KG_PER_SECOND)
        assert heating.thermal_power_in_watt == pytest.approx(0.5 * RodCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN * 2.0)

    def test_an_unraised_outlet_above_the_raised_outlet_is_refused(self) -> None:
        """A reversed raise would ask the rod to cool the raised part of a target."""
        with pytest.raises(ValueError, match="outlet without the raise"):
            RodCase.heating(required_outlet_in_celsius=64.0, required_outlet_without_raise_in_celsius=65.0)

    def test_a_step_at_ratio_zero_books_nothing(self) -> None:
        """No flow, heat or electricity, the outlet at the return and a COP of 0."""
        heating = RodCase.heating(part_load_ratio=0.0, maximal_outlet_in_celsius=62.0)
        assert heating.mass_flow_in_kg_per_second == 0.0
        assert heating.electrical_power_in_watt == 0.0
        assert heating.outlet_temperature_in_celsius == 60.0
        assert heating.cop == 0.0

    @pytest.mark.parametrize("rated_electrical_power_in_watt", [-1.0, math.inf, math.nan])
    def test_an_impossible_rated_power_is_refused(self, rated_electrical_power_in_watt: float) -> None:
        """A negative, infinite or undefined rating would book negative or infinite electricity."""
        with pytest.raises(ValueError, match="rated electrical power"):
            BackupHeatingRod(rated_electrical_power_in_watt=rated_electrical_power_in_watt)


class TestTheCompressorsMaximalOutlet:
    """The configured maximal space-heating supply temperature, not a machine-law outlet ceiling."""

    #: Source temperatures in °C at which the configured limit is checked; it does not move with the source.
    SOURCES_IN_CELSIUS: ClassVar[List[float]] = [-10.0, -7.0, 0.0, 7.0]

    @staticmethod
    def heat_pump(
        *,
        rated_thermal_power_in_watt: float = 10000.0,
        heating_reference_temperature_in_celsius: float = -7.0,
        maximal_space_heating_supply_temperature_in_celsius: float = 60.0,
    ) -> MoreAdvancedHeatPumpHPLib:
        """Build the single-step 10 kW machine with no rod and the stated configured space-heating limit."""
        base = SingleStep.heat_pump(
            PositionHotWaterStorageInSystemSetup.PARALLEL, heating_rod_rated_electrical_power_in_watt=0.0
        )
        config = base.config
        assert isinstance(config, MoreAdvancedHeatPumpHPLibConfig)
        config.set_thermal_output_power_in_watt = rated_thermal_power_in_watt
        config.heating_reference_temperature_in_celsius = heating_reference_temperature_in_celsius
        config.maximal_space_heating_supply_temperature_in_celsius = (
            maximal_space_heating_supply_temperature_in_celsius
        )
        heat_pump = MoreAdvancedHeatPumpHPLib(
            config=config,
            my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60),
        )
        heat_pump.state = base.state
        heat_pump.state.control = OperatingTrack(HeatPumpMode.SPACE_HEATING, 10**6)
        return heat_pump

    @staticmethod
    def step(heat_pump: MoreAdvancedHeatPumpHPLib, *, source_in_celsius: float) -> Dict[str, float]:
        """Run one space-heating step from a 54 °C return towards a 70 °C set point."""
        return SingleStep.step(
            heat_pump,
            {
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: source_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: source_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 54.0,
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 70.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
                MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1,
                MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 1.0,
            },
        )

    @pytest.mark.parametrize("source_in_celsius", SOURCES_IN_CELSIUS)
    def test_the_limit_is_the_configured_space_heating_supply(self, source_in_celsius: float) -> None:
        """Catches the former flat 75 °C compressor method: the configured 60 °C limit stops the compressor at every source."""
        heat_pump = self.heat_pump()
        assert heat_pump.config.maximal_space_heating_supply_temperature_in_celsius == pytest.approx(60.0)
        outputs = self.step(heat_pump, source_in_celsius=source_in_celsius)
        assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(60.0, abs=0.02)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0

    @pytest.mark.parametrize(
        ("rated_thermal_power_in_watt", "heating_reference_temperature_in_celsius"),
        [(10000.0, -10.0), (16000.0, -7.0), (20000.0, -3.0)],
    )
    def test_the_limit_does_not_depend_on_the_size_or_the_rating_point(
        self, rated_thermal_power_in_watt: float, heating_reference_temperature_in_celsius: float
    ) -> None:
        """Catches a size or rating point changing the configured supply limit."""
        heat_pump = self.heat_pump(
            rated_thermal_power_in_watt=rated_thermal_power_in_watt,
            heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius,
        )
        assert heat_pump.heatpump.rating_source_temperature_in_celsius == heating_reference_temperature_in_celsius
        outputs = self.step(heat_pump, source_in_celsius=-10.0)
        assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(60.0, abs=0.02)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0

    def test_a_configured_limit_is_honoured(self) -> None:
        """A configured 65 °C limit stops the compressor there instead of at 60 °C."""
        heat_pump = self.heat_pump(
            rated_thermal_power_in_watt=20000.0,
            maximal_space_heating_supply_temperature_in_celsius=65.0,
        )
        outputs = SingleStep.step(
            heat_pump,
            {
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 0.0,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 0.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 58.0,
                MoreAdvancedHeatPumpHPLib.EmitterReturnTemperatureSH: 58.0,  # no colder water behind a buffer
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 70.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
                MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1,
                MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 1.0,
            },
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(65.0, abs=0.02)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0


class OneStep:
    """One step of the 10 kW air/water heat pump of :class:`tests.test_heat_pump_flow_booking.SingleStep`."""

    @staticmethod
    def space_heating(
        *,
        source_in_celsius: float,
        return_in_celsius: float,
        set_point_in_celsius: float,
        part_load_ratio: float = 1.0,
        seconds_per_timestep: int = 60,
    ) -> Dict[str, float]:
        """Return every output of one space-heating step with a parallel buffer, the machine having run for 600 s.

        Args:
            source_in_celsius: The outdoor (source and ambient) temperature, in °C.
            return_in_celsius: The buffer's return, in °C.
            set_point_in_celsius: The outlet the controller asks the machine to hold, in °C.
            part_load_ratio: The requested space-heating ratio.
            seconds_per_timestep: The step length, in s.

        Returns:
            The outputs by field name.
        """
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep)
        return SingleStep.step(
            heat_pump,
            {
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: source_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: source_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: return_in_celsius,
                MoreAdvancedHeatPumpHPLib.EmitterReturnTemperatureSH: return_in_celsius,  # no colder water behind a buffer
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: set_point_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
                MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1,
                MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: part_load_ratio,
            },
        )


class TestTheHeatPumpWithItsRod:
    """The rod inside :class:`MoreAdvancedHeatPumpHPLib`, one step at a time."""

    def test_a_mild_day_runs_no_rod(self) -> None:
        """10 °C outside, a 30 °C return and a 35 °C set point: the compressor delivers about 7 kW alone at a COP above 4."""
        outputs = OneStep.space_heating(source_in_celsius=10.0, return_in_celsius=30.0, set_point_in_celsius=35.0)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] > 6900.0
        assert outputs[MoreAdvancedHeatPumpHPLib.COP] > 4.0

    def test_a_zero_watt_rod_draws_no_electricity_above_the_compressor_limit(self) -> None:
        """Catches a 0 W rod falling back to a 9 kW element: above the 60 °C limit it draws 0 W and 0 kWh.

        The same 74 °C return held at 78 °C draws positive rod electricity at 9 kW, so the branch is exercised.
        """
        outputs: Dict[float, Dict[str, float]] = {}
        for rating in (0.0, 9000.0):
            heat_pump = SingleStep.heat_pump(
                PositionHotWaterStorageInSystemSetup.PARALLEL,
                heating_rod_rated_electrical_power_in_watt=rating,
            )
            outputs[rating] = SingleStep.step(
                heat_pump,
                {
                    MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 0.0,
                    MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 0.0,
                    MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 74.0,
                    MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 78.0,
                    MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
                    MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1,
                    MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 1.0,
                },
            )
        rod_without_in_watt = outputs[0.0][MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod]
        rod_with_in_watt = outputs[9000.0][MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod]
        assert rod_without_in_watt == 0.0
        assert rod_with_in_watt > 0.0
        without_in_kilowatt_hour = MoreAdvancedHeatPumpHPLib.heating_rod_energies_in_kilowatt_hour(
            heating_rod_power_in_watt=pd.Series([rod_without_in_watt]),
            on_off_state=pd.Series([1.0]),
            seconds_per_timestep=60,
        )
        with_in_kilowatt_hour = MoreAdvancedHeatPumpHPLib.heating_rod_energies_in_kilowatt_hour(
            heating_rod_power_in_watt=pd.Series([rod_with_in_watt]),
            on_off_state=pd.Series([1.0]),
            seconds_per_timestep=60,
        )
        assert without_in_kilowatt_hour == (0.0, 0.0)
        assert sum(with_in_kilowatt_hour) > 0.0

    def test_the_outlet_trigger_fires_at_the_compressors_limit(self) -> None:
        """The configured space-heating limit is 60 °C: a 54 °C return held at 65 °C gets the rest from the rod.

        A 50 °C return held at 54 °C, which the compressor reaches, gets none.
        """
        below = OneStep.space_heating(source_in_celsius=0.0, return_in_celsius=50.0, set_point_in_celsius=54.0)
        assert below[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0
        above = OneStep.space_heating(source_in_celsius=0.0, return_in_celsius=54.0, set_point_in_celsius=65.0)
        mass_flow = above[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH]
        outlet = above[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH]
        assert 64.9 < outlet <= 65.0
        assert above[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == pytest.approx(
            mass_flow * 4180.0 * (outlet - 60.0), rel=1e-4
        )
        # the compressor heats the rest at the Carnot COP at its 60 °C limit, 0.451 * 333.15 / (60 + 4.45)
        compressor_heat_in_watt = (
            above[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] - above[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod]
        )
        assert compressor_heat_in_watt / above[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] == pytest.approx(
            0.451 * (60.0 + 273.15) / (60.0 + 4.45), rel=1e-4
        )

    def test_the_rods_electricity_is_its_own_and_in_the_total(self) -> None:
        """The total is the compressor's plus the rod's; the COP is the heat over both."""
        outputs = OneStep.space_heating(source_in_celsius=0.0, return_in_celsius=74.0, set_point_in_celsius=78.0)
        rod = outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod]
        compressor = outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH]
        assert rod > 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotal] == pytest.approx(compressor + rod)
        assert outputs[MoreAdvancedHeatPumpHPLib.COP] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] / (compressor + rod)
        )
        # the heat taken from the environment is the compressor's heat minus its electricity, without the rod
        assert outputs[MoreAdvancedHeatPumpHPLib.ThermalPowerFromEnvironment] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] - compressor - rod
        )

    def test_the_rods_output_carries_its_own_electricity_consumption_port(self) -> None:
        """Catches a rod booked into the space-heating port, which would hide it from the balance and the meter."""
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
        port = heat_pump.p_el_heating_rod.energy_port
        assert port is not None
        assert (port.role, port.carrier) == (EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY)

    def test_above_600_s_a_part_loaded_step_splits_at_the_limit_at_its_averaged_flow(self) -> None:
        """At 900 s and a ratio of 0.5 the 54 °C return splits at the 60 °C limit at the averaged flow.

        The compressor lifts the averaged flow from 54 to 60 °C (4175.8 W) and the rod from 60 to 65 °C (3479.8 W);
        neither books the whole-step request on the compressor above the limit.
        """
        half = OneStep.space_heating(
            source_in_celsius=0.0,
            return_in_celsius=54.0,
            set_point_in_celsius=65.0,
            part_load_ratio=0.5,
            seconds_per_timestep=900,
        )
        whole = OneStep.space_heating(
            source_in_celsius=0.0,
            return_in_celsius=54.0,
            set_point_in_celsius=65.0,
            part_load_ratio=1.0,
            seconds_per_timestep=900,
        )
        mass_flow = half[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH]
        heat_per_kelvin_in_watt_per_kelvin = mass_flow * 4180.0
        rod_in_watt = half[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod]
        thermal_in_watt = half[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH]
        compressor_in_watt = thermal_in_watt - rod_in_watt
        assert rod_in_watt == pytest.approx(heat_per_kelvin_in_watt_per_kelvin * (65.0 - 60.0), rel=5e-3)
        assert compressor_in_watt == pytest.approx(heat_per_kelvin_in_watt_per_kelvin * (60.0 - 54.0), rel=5e-3)
        assert 54.0 + compressor_in_watt / heat_per_kelvin_in_watt_per_kelvin == pytest.approx(60.0, abs=0.05)
        assert half[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(65.0, abs=0.02)
        assert thermal_in_watt == pytest.approx(0.5 * whole[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH], rel=5e-3)
        assert rod_in_watt == pytest.approx(0.5 * whole[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod], rel=5e-3)
        assert whole[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] > 0.0


class RaisedOutletCase:
    """One heat-pump step whose controller has raised the required outlet above the compressor's limit."""

    #: The field names of the required outlets without the raise, which the L1 controllers publish.
    SPACE_HEATING_WITHOUT_RAISE = MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureWithoutRaiseInCelsius
    HOT_WATER_WITHOUT_RAISE = MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetWithoutRaiseInCelsius

    #: The source and returns of the cases: space heating stops at the configured 60 °C limit, hot water at 75 °C.
    SOURCE_IN_CELSIUS: ClassVar[float] = 0.0
    SPACE_HEATING_RETURN_IN_CELSIUS: ClassVar[float] = 56.0
    HOT_WATER_RETURN_IN_CELSIUS: ClassVar[float] = 73.5
    #: A buffer large enough that one 900 s charge at the capped outlet cannot heat it past that outlet.
    BUFFER_MASS_IN_KG: ClassVar[float] = 1000.0

    @staticmethod
    def space_heating_limit_in_celsius() -> float:
        """Return the configured maximal space-heating supply of the cases, in °C."""
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
        config = heat_pump.config
        assert isinstance(config, MoreAdvancedHeatPumpHPLibConfig)
        return float(concrete(config.maximal_space_heating_supply_temperature_in_celsius))

    @staticmethod
    def hot_water_limit_in_celsius() -> float:
        """Return the compressor's hot-water outlet ceiling of the cases, in °C."""
        return CarnotCopHeatPump.MAXIMAL_HOT_WATER_OUTLET_TEMPERATURE_IN_CELSIUS

    @classmethod
    def space_heating(
        cls,
        *,
        set_point_in_celsius: float,
        set_point_without_raise_in_celsius: float,
        part_load_ratio: float = 1.0,
        seconds_per_timestep: int = 60,
    ) -> Dict[str, float]:
        """Return one space-heating step at a raised set point and the set point without the raise."""
        return SingleStep.step(
            SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep),
            {
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: cls.SOURCE_IN_CELSIUS,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: cls.SOURCE_IN_CELSIUS,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: cls.SPACE_HEATING_RETURN_IN_CELSIUS,
                MoreAdvancedHeatPumpHPLib.EmitterReturnTemperatureSH: cls.SPACE_HEATING_RETURN_IN_CELSIUS,  # no colder water behind a buffer
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: set_point_in_celsius,
                cls.SPACE_HEATING_WITHOUT_RAISE: set_point_without_raise_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
                MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1,
                MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: part_load_ratio,
            },
        )

    @classmethod
    def hot_water(
        cls,
        *,
        position: PositionHotWaterStorageInSystemSetup,
        set_point_in_celsius: float,
        set_point_without_raise_in_celsius: float,
        part_load_ratio: float = 1.0,
        seconds_per_timestep: int = 60,
    ) -> Dict[str, float]:
        """Return one hot-water step at a raised set point and the set point without the raise."""
        heat_pump = SingleStep.heat_pump(position, seconds_per_timestep)
        # Allow DHW outlets up to 80 °C in this test so the compressor's 75 °C limit triggers the rod branch.
        heat_pump.config.maximal_dhw_supply_temperature_in_celsius = 80.0
        return SingleStep.step(
            heat_pump,
            {
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: cls.SOURCE_IN_CELSIUS,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: cls.SOURCE_IN_CELSIUS,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: cls.HOT_WATER_RETURN_IN_CELSIUS,
                MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetForDHWInCelsius: set_point_in_celsius,
                cls.HOT_WATER_WITHOUT_RAISE: set_point_without_raise_in_celsius,
                MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2,
                MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioDhw: part_load_ratio,
            },
        )


class TestTheRodIgnoresTheEnergyManagersRaise:
    """The rod covers a shortfall against the unraised outlet, never the raised part of a target."""

    def test_a_raise_beyond_the_space_heating_limit_runs_no_rod_and_caps_the_outlet(self) -> None:
        """Catches a rod that heats a PV-surplus raise: the unraised 58 °C target lies below the 60 °C limit."""
        outputs = RaisedOutletCase.space_heating(set_point_in_celsius=65.0, set_point_without_raise_in_celsius=58.0)
        maximal_outlet_in_celsius = RaisedOutletCase.space_heating_limit_in_celsius()
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(maximal_outlet_in_celsius, abs=0.02)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] > 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH] > 0.0

    @pytest.mark.parametrize("position", list(PositionHotWaterStorageInSystemSetup))
    def test_a_raise_beyond_the_hot_water_limit_runs_no_rod_and_caps_the_outlet(
        self, position: PositionHotWaterStorageInSystemSetup
    ) -> None:
        """Catches a rod that heats a PV-surplus hot-water raise: the unraised 74.8 °C target lies below 75 °C."""
        outputs = RaisedOutletCase.hot_water(
            position=position, set_point_in_celsius=76.5, set_point_without_raise_in_celsius=74.8
        )
        maximal_outlet_in_celsius = RaisedOutletCase.hot_water_limit_in_celsius()
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputDHW] == pytest.approx(maximal_outlet_in_celsius, abs=0.02)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW] > 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW] > 0.0

    def test_without_a_raise_a_space_heating_shortfall_keeps_the_rods_heat(self) -> None:
        """Catches a rod that stops covering a real shortfall: a 76 °C set point lies above the 60 °C limit."""
        outputs = RaisedOutletCase.space_heating(set_point_in_celsius=76.0, set_point_without_raise_in_celsius=76.0)
        maximal_outlet_in_celsius = RaisedOutletCase.space_heating_limit_in_celsius()
        expected_rod_in_watt = hydronics.circuit_power_w(
            mass_flow_kg_per_s=outputs[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH],
            t_supply_c=outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH],
            t_return_c=maximal_outlet_in_celsius,
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == pytest.approx(expected_rod_in_watt)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] > 0.0

    @pytest.mark.parametrize("position", list(PositionHotWaterStorageInSystemSetup))
    def test_without_a_raise_a_hot_water_shortfall_keeps_the_rods_heat(
        self, position: PositionHotWaterStorageInSystemSetup
    ) -> None:
        """Catches a rod that stops covering a real hot-water shortfall: 76.0 °C lies above the 75 °C limit."""
        outputs = RaisedOutletCase.hot_water(
            position=position, set_point_in_celsius=76.0, set_point_without_raise_in_celsius=76.0
        )
        maximal_outlet_in_celsius = RaisedOutletCase.hot_water_limit_in_celsius()
        expected_rod_in_watt = hydronics.circuit_power_w(
            mass_flow_kg_per_s=outputs[MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW],
            t_supply_c=outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputDHW],
            t_return_c=maximal_outlet_in_celsius,
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == pytest.approx(expected_rod_in_watt)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] > 0.0

    def test_a_900_s_part_loaded_raise_runs_no_rod_ends_the_buffer_below_the_cap_and_books_the_carried_heat(self) -> None:
        """Catches a coarse step that runs the rod on a raise, or charges the buffer towards an outlet it cannot reach.

        A raised 65 °C set point beside an unraised 58 °C one, below the 60 °C limit, at 0 °C outside: a whole 900 s
        step holds the outlet at the compressor's 60 °C limit, and half of the step runs no rod, ends a 1000 kg
        buffer at or below the limit and books exactly the heat its averaged flow carries.
        """
        whole = RaisedOutletCase.space_heating(
            set_point_in_celsius=65.0,
            set_point_without_raise_in_celsius=58.0,
            seconds_per_timestep=900,
        )
        maximal_outlet_in_celsius = RaisedOutletCase.space_heating_limit_in_celsius()
        assert whole[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(maximal_outlet_in_celsius, abs=0.02)
        # PV mode's ratio for a 1000 W target at a 2000 W full load, the raised ratio of a charge that runs the whole step
        part_load_ratio = 0.5
        part = RaisedOutletCase.space_heating(
            set_point_in_celsius=65.0,
            set_point_without_raise_in_celsius=58.0,
            part_load_ratio=part_load_ratio,
            seconds_per_timestep=900,
        )
        heat_capacity_in_joule_per_kelvin = RaisedOutletCase.BUFFER_MASS_IN_KG * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K
        start_in_celsius = RaisedOutletCase.SPACE_HEATING_RETURN_IN_CELSIUS
        part_step = SimpleHotWaterStorage.start_of_step_node_step(
            t0_c=start_in_celsius,
            inflows=[
                hydronics.Inflow(
                    part[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH],
                    part[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH],
                )
            ],
            ua_w_per_k=0.0,
            t_amb_c=start_in_celsius,
            dt_s=900.0,
            heat_capacity_j_per_k=heat_capacity_in_joule_per_kelvin,
        )
        assert part_step.t_end_c <= maximal_outlet_in_celsius
        carried_heat_in_watt = hydronics.circuit_power_w(
            mass_flow_kg_per_s=part[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH],
            t_supply_c=part[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH],
            t_return_c=part[MoreAdvancedHeatPumpHPLib.TemperatureInputSH],
        )
        assert part[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0
        assert part[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] == pytest.approx(carried_heat_in_watt)

    def test_a_raise_beside_a_space_heating_shortfall_lifts_only_to_the_unraised_target(self) -> None:
        """Catches a rod that lifts a raised 68 °C target: only the unraised 64 °C shortfall may be covered."""
        raised = RaisedOutletCase.space_heating(set_point_in_celsius=68.0, set_point_without_raise_in_celsius=64.0)
        unraised = RaisedOutletCase.space_heating(set_point_in_celsius=64.0, set_point_without_raise_in_celsius=64.0)
        assert raised[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(
            unraised[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH], abs=1e-6
        )
        assert raised[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == pytest.approx(
            unraised[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod], abs=1e-6
        )

    @pytest.mark.parametrize("position", list(PositionHotWaterStorageInSystemSetup))
    def test_a_raise_beside_a_hot_water_shortfall_lifts_only_to_the_unraised_target(
        self, position: PositionHotWaterStorageInSystemSetup
    ) -> None:
        """Catches a rod that lifts a raised 77.5 °C hot-water target: only the unraised 76.0 °C shortfall is covered."""
        raised = RaisedOutletCase.hot_water(
            position=position, set_point_in_celsius=77.5, set_point_without_raise_in_celsius=76.0
        )
        unraised = RaisedOutletCase.hot_water(
            position=position, set_point_in_celsius=76.0, set_point_without_raise_in_celsius=76.0
        )
        assert raised[MoreAdvancedHeatPumpHPLib.TemperatureOutputDHW] == pytest.approx(
            unraised[MoreAdvancedHeatPumpHPLib.TemperatureOutputDHW], abs=1e-6
        )
        assert raised[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == pytest.approx(
            unraised[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod], abs=1e-6
        )


class TestTheRodsSize:
    """The sizing law of ``heating_rod_rated_electrical_power_in_watt``."""

    #: The building's heating load in W and the rod's rated power the law gives, in W. The last machine is smaller than
    #: 9 kW: the load times the defrost margin of -7 °C outside and 52 °C water, 1.067255.
    ROWS: ClassVar[List[Tuple[float, float]]] = [(16000.0, 9000.0), (9000.0, 9000.0), (6000.0, 6403.53)]

    @pytest.mark.parametrize(("heating_load_in_watt", "rated_electrical_power_in_watt"), ROWS)
    def test_nine_kilowatts_at_most_the_machines_thermal_power(
        self, heating_load_in_watt: float, rated_electrical_power_in_watt: float
    ) -> None:
        """Catches a rod larger than the machine it backs up, or a default other than the 9 kW element class."""
        config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump").resolve(
            SizingContext(heating_load_in_watt=heating_load_in_watt, heating_reference_temperature_in_celsius=-7.0)
        )
        assert config.heating_rod_rated_electrical_power_in_watt == pytest.approx(rated_electrical_power_in_watt, abs=0.01)

    def test_a_stated_rod_is_kept(self) -> None:
        """A preset or request that states the rod keeps it: 3 kW stays 3 kW beside a 16 kW machine."""
        config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
        config.heating_rod_rated_electrical_power_in_watt = 3000.0
        resolved = config.resolve(
            SizingContext(heating_load_in_watt=16000.0, heating_reference_temperature_in_celsius=-7.0)
        )
        assert resolved.heating_rod_rated_electrical_power_in_watt == 3000.0

    def test_the_rod_is_no_part_of_the_seasonal_rating(self) -> None:
        """The EN 14825 rating and the SCOP calibration read the compressor only: the rod's size changes neither."""
        ratings = []
        for rated_electrical_power_in_watt in (0.0, 9000.0):
            config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump").resolve(
                SizingContext(heating_load_in_watt=8000.0, heating_reference_temperature_in_celsius=-7.0)
            )
            config.heating_rod_rated_electrical_power_in_watt = rated_electrical_power_in_watt
            config.standardized_scop_en14825_w55 = 3.0
            heat_pump = MoreAdvancedHeatPumpHPLib(
                my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60),
                config=config,
            )
            ratings.append(
                (
                    StandardizedSeasonalCop.of(
                        heatpump=heat_pump.heatpump,
                        application=ScopApplication.W55,
                        calibration=heat_pump.scop_calibration,
                        part_load=PartLoadRating.of_config(config),
                    ),
                    dict(heat_pump.scop_calibration.factors),
                )
            )
        assert ratings[0] == ratings[1]
        assert ratings[0][0] == pytest.approx(3.0, abs=1e-4)


class TestTheRodsKpiSplit:
    """:meth:`MoreAdvancedHeatPumpHPLib.heating_rod_energies_in_kilowatt_hour`."""

    def test_a_hot_water_step_books_to_hot_water_and_every_other_to_space_heating(self) -> None:
        """9000 W in a space-heating step and 3000 W in a hot-water step at 900 s: 2.25 and 0.75 kWh."""
        space_heating, hot_water = MoreAdvancedHeatPumpHPLib.heating_rod_energies_in_kilowatt_hour(
            heating_rod_power_in_watt=pd.Series([9000.0, 3000.0, 0.0]),
            on_off_state=pd.Series([1.0, 2.0, 0.0]),
            seconds_per_timestep=900,
        )
        assert (space_heating, hot_water) == pytest.approx((2.25, 0.75))

    def test_without_a_rod_column_both_are_zero(self) -> None:
        """An empty rod series, as from a run without the output, gives 0 kWh in either mode."""
        assert MoreAdvancedHeatPumpHPLib.heating_rod_energies_in_kilowatt_hour(
            heating_rod_power_in_watt=pd.Series([], dtype=float),
            on_off_state=pd.Series([], dtype=float),
            seconds_per_timestep=60,
        ) == (0.0, 0.0)


def test_the_cop_with_the_rod_is_heat_over_all_electricity() -> None:
    """3344 W from the compressor at a COP of 2.5 and 5016 W from the rod: 8360 W for 6353.6 W, a COP of 1.32."""
    heating = RodAssistedHeating(
        compressor_thermal_power_in_watt=3344.0,
        compressor_electrical_power_in_watt=3344.0 / 2.5,
        heating_rod_electrical_power_in_watt=5016.0,
        compressor_share_of_full_output=1.0,
        mass_flow_in_kg_per_second=0.4,
        outlet_temperature_in_celsius=65.0,
    )
    assert heating.thermal_power_in_watt == pytest.approx(8360.0)
    assert heating.electrical_power_in_watt == pytest.approx(6353.6)
    assert heating.cop == pytest.approx(8360.0 / 6353.6)


class TestTheCapacityLookupWithoutARaise:
    """The compressor's capacity is looked up at the outlet it reaches, its maximal outlet, also with no raise."""

    def test_a_set_point_above_the_limit_gets_the_compressors_capacity_at_the_limit(self) -> None:
        """Catches a capacity looked up at the unreachable set point rather than at the 60 °C limit.

        No raise (the unraised set point is the raised one), -3 °C outside, a 40 °C return and a 78 °C set point:
        the compressor stops at its 60 °C limit, delivers its capacity at that outlet at the COP there, and the rod
        lifts the rest towards 78 °C.
        """
        source_in_celsius = -3.0
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
        maximal_outlet_in_celsius = heat_pump.config.maximal_space_heating_supply_temperature_in_celsius
        assert maximal_outlet_in_celsius == pytest.approx(60.0, abs=0.01)
        capacity = heat_pump.capacity_at_outlet(
            HeatPumpStepConditions(
                source_temperature_in_celsius=source_in_celsius,
                ambient_temperature_in_celsius=source_in_celsius,
                space_heating_return_temperature_in_celsius=40.0,
                hot_water_return_temperature_in_celsius=45.0,
                space_heating_set_temperature_in_celsius=78.0,
                hot_water_supply_set_temperature_in_celsius=SingleStep.UNLIMITING_SET_TEMPERATURE_IN_CELSIUS,
                space_heating_set_temperature_without_raise_in_celsius=78.0,
                hot_water_supply_set_temperature_without_raise_in_celsius=SingleStep.UNLIMITING_SET_TEMPERATURE_IN_CELSIUS,
                minimal_cooling_supply_temperature_in_celsius=19.0,
            ),
            outlet_temperature_in_celsius=maximal_outlet_in_celsius,
        )
        outputs = OneStep.space_heating(source_in_celsius=source_in_celsius, return_in_celsius=40.0, set_point_in_celsius=78.0)
        rod_heat_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod]
        compressor_heat_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] - rod_heat_in_watt
        assert rod_heat_in_watt > 0.0
        assert compressor_heat_in_watt == pytest.approx(capacity.thermal_power_in_watt, rel=1e-6)
        assert compressor_heat_in_watt == pytest.approx(10306.0, abs=1.0)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] == pytest.approx(
            compressor_heat_in_watt / heat_pump.compressor_cop_at_outlet(
                source_temperature_in_celsius=source_in_celsius, outlet_temperature_in_celsius=maximal_outlet_in_celsius
            ),
            rel=1e-6,
        )


class TestARaisedHotWaterChargeEndsWhereTheHeatPumpReaches:
    """The heat pump publishes the highest hot-water supply a raise reaches; a raised charge ends there.

    The rod lifts the hot-water supply only to the set temperature without the energy manager's raise, so a raised
    target above the compressor's 75 °C hot-water ceiling lies above what the compressor reaches. A charge that aimed
    at it would never end while the raise lasts and would hold the machine every other step for a few hundred watts.
    """

    #: The source temperature in °C and the highest hot-water supply a raise reaches there, in °C: the compressor's
    #: 75 °C hot-water ceiling of the 10 kW air/water machine, at most its maximal hot-water supply.
    PUBLISHED_ROWS: ClassVar[List[Tuple[float, float]]] = [(-7.0, 75.0), (0.0, 75.0), (7.0, 75.0)]

    @pytest.mark.parametrize(("source_in_celsius", "expected_in_celsius"), PUBLISHED_ROWS)
    def test_the_heat_pump_publishes_its_compressors_limit_at_most_the_maximal_hot_water_supply(
        self, source_in_celsius: float, expected_in_celsius: float
    ) -> None:
        """Catches a published limit off the 75 °C hot-water ceiling, or one above the maximal hot-water supply."""
        outputs = SingleStep.step(
            SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL),
            {
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: source_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: source_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 50.0,
            },
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.MaximalOutletTemperatureForDHWInCelsius] == pytest.approx(
            expected_in_celsius, abs=0.01
        )

    @pytest.mark.parametrize(
        ("raise_in_kelvin", "maximal_outlet_in_celsius", "expected_in_celsius"),
        [
            (0.0, 75.0, 60.0),  # no raise: t_max
            (0.0, 50.0, 60.0),  # no raise below the limit: t_max, which the rod reaches
            (10.0, 75.0, 70.0),  # a raise the heat pump reaches
            (10.0, 63.24, 63.24),  # a raise above the limit at -2.5 °C outside stops at the limit
            (10.0, 57.0, 60.0),  # a limit below t_max: t_max, the controller's own need
        ],
    )
    def test_the_supply_set_temperature_stops_at_the_limit_and_never_below_t_max(
        self, raise_in_kelvin: float, maximal_outlet_in_celsius: float, expected_in_celsius: float
    ) -> None:
        """Catches a raised set temperature above what the heat pump reaches, or one below the unraised t_max."""
        assert MoreAdvancedHeatPumpHPLibControllerDHW.supply_temperature_set_in_celsius(
            maximum_temperature_in_celsius=60.0,
            raise_in_kelvin=raise_in_kelvin,
            maximal_outlet_temperature_in_celsius=maximal_outlet_in_celsius,
        ) == pytest.approx(expected_in_celsius)

    @pytest.mark.parametrize(
        ("tank_in_celsius", "raise_in_kelvin", "maximal_outlet_in_celsius", "expected"),
        [
            (61.23, 10.0, 63.24, HeatPumpDhwState.ON),  # below the reachable charge end, 63.24 - 2 K: on
            (61.24, 10.0, 63.24, HeatPumpDhwState.OFF),  # at it: off, where the old 68 °C end kept it on
            (67.99, 10.0, 75.0, HeatPumpDhwState.ON),  # a heat pump that reaches 70 °C: the end stays 68 °C
            (57.99, 0.0, 50.0, HeatPumpDhwState.ON),  # no raise: the 58 °C end, whatever the limit
            (58.0, 0.0, 50.0, HeatPumpDhwState.OFF),
        ],
    )
    def test_a_raised_charge_ends_at_the_limit_less_the_charge_end(
        self, tank_in_celsius: float, raise_in_kelvin: float, maximal_outlet_in_celsius: float, expected: HeatPumpDhwState
    ) -> None:
        """Catches a raised charge that aims above the heat pump's limit and so never ends while the raise lasts.

        A charge running at the start of the step, one pass of the controller: it publishes the supply set temperature
        it decided on and, as the target of the part-load ratio, that temperature less the 2 K charge end.
        """
        controller, stsv, fakes = dhw_controller_with_fake_inputs()
        stsv.set_output_value(fakes[MoreAdvancedHeatPumpHPLibControllerDHW.WaterTemperatureInputFromDHWStorage], tank_in_celsius)
        stsv.set_output_value(fakes[MoreAdvancedHeatPumpHPLibControllerDHW.DHWStorageTemperatureModifier], raise_in_kelvin)
        stsv.set_output_value(
            fakes[MoreAdvancedHeatPumpHPLibControllerDHW.MaximalOutletTemperatureForDHWInCelsius], maximal_outlet_in_celsius
        )
        controller.state_at_step_start = controller.state_at_step_start._replace(
            charge=HeatPumpDhwState.ON, charge_without_raise=HeatPumpDhwState.ON
        )
        controller.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
        supply_set_in_celsius = max(60.0, min(60.0 + raise_in_kelvin, maximal_outlet_in_celsius))
        assert controller.state_of_last_free_pass.charge == expected
        assert stsv.values[controller.supply_temperature_set_for_dhw_in_celsius_channel.global_index] == pytest.approx(
            supply_set_in_celsius
        )
        assert stsv.values[controller.dhw_part_load.target_channel.global_index] == pytest.approx(supply_set_in_celsius - 2.0)

    def test_the_controller_reads_the_limit_from_the_heat_pump_by_default_and_needs_it(self) -> None:
        """Catches a limit left unwired: it would read 0 °C and end every raised charge at the unraised 58 °C."""
        controller, _, _ = dhw_controller_with_fake_inputs()
        assert controller.maximal_outlet_temperature_channel.is_mandatory
        assert (
            ComponentConnection(
                MoreAdvancedHeatPumpHPLibControllerDHW.MaximalOutletTemperatureForDHWInCelsius,
                MoreAdvancedHeatPumpHPLib.get_classname(),
                MoreAdvancedHeatPumpHPLib.MaximalOutletTemperatureForDHWInCelsius,
            )
            in MoreAdvancedHeatPumpHPLibControllerDHW.get_default_connections_from_more_advanced_heat_pump()
        )
