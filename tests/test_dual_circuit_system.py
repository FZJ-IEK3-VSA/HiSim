"""The diverter valve of the dual-circuit generators' controllers, and the return the generators' hot-water circuits read.

The controllers of the boiler, the electric heater and the district-heating substation each build one instead of
keeping a copy of its rules; the tests pin the rules once for all of them.
"""

from dataclasses import replace
from typing import ClassVar, Optional, Tuple, Type, Union

import pytest

from hisim.components.generic_boiler import GenericBoilerController, GenericBoilerControllerConfig
from hisim.components.generic_district_heating import DistrictHeating, DistrictHeatingConfig, DistrictHeatingController, DistrictHeatingControllerConfig
from hisim.components.generic_electric_heating import ElectricHeating, ElectricHeatingConfig, ElectricHeatingController, ElectricHeatingControllerConfig
from hisim.config import SizingContext
from hisim.loadtypes import HeatingMode
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.valves import DiverterValve
from tests.part_load_rigs import AllInputsRig


class TestDiverterValve:

    """The diverter valve's two-point hot-water control with its latch, and the mode it sets beside space heating."""

    #: The valve of the electric heater and the district-heating substation as shipped: 60 °C hot water with a 15 K
    #: hysteresis, one circuit at a time.
    VALVE: ClassVar[DiverterValve] = DiverterValve(
        dhw_set_temperature_in_celsius=60.0, hysteresis_in_kelvin=15.0, with_domestic_hot_water_preparation=True
    )
    #: The same valve with both circuits allowed at once.
    PARALLEL_VALVE: ClassVar[DiverterValve] = replace(VALVE, parallel_space_heating_and_dhw_option=True)
    #: The same valve of a generator without a hot-water tank.
    VALVE_WITHOUT_TANK: ClassVar[DiverterValve] = replace(VALVE, with_domestic_hot_water_preparation=False)

    @pytest.mark.base
    @pytest.mark.parametrize("set_temperature_in_celsius", [0.0, -5.0, float("nan"), float("inf")])
    def test_an_impossible_set_temperature_is_refused(self, set_temperature_in_celsius: float) -> None:
        """Catches a tank that is charged for ever, and a wrong set temperature that is blamed on the hysteresis."""
        with pytest.raises(ValueError, match="dhw_set_temperature_in_celsius"):
            replace(self.VALVE, dhw_set_temperature_in_celsius=set_temperature_in_celsius)

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("storage_temperature_in_celsius", "expected_lift_in_kelvin"),
        [
            (50.0, 25.0),  # below the set temperature: the distance plus the hysteresis
            (62.0, 15.0),  # above it: the hysteresis only, the generator cannot cool
            (60.0, 15.0),  # exactly at it
        ],
    )
    def test_a_hot_water_charge_asks_for_the_tank_s_distance_below_the_set_temperature_plus_the_hysteresis(
        self, storage_temperature_in_celsius: float, expected_lift_in_kelvin: float
    ) -> None:
        """A lift without the hysteresis would end a charge at the aim; a negative lift would ask a heater to cool."""
        assert self.VALVE.hot_water_lift_in_kelvin(storage_temperature_in_celsius=storage_temperature_in_celsius) == expected_lift_in_kelvin

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("is_heating_season", "water_temperature_in_celsius", "expected"),
        [(True, 44.9, True), (True, 45.0, False), (False, 44.9, False)],
        ids=["below set plus hysteresis", "at set plus hysteresis", "outside the heating season"],
    )
    def test_space_heating_asks_for_heat_in_the_heating_season_below_set_plus_hysteresis(
        self, is_heating_season: bool, water_temperature_in_celsius: float, expected: bool
    ) -> None:
        """Catches space heating that runs in summer, or that stops at another temperature than 30 + 15 = 45 °C."""
        needed = self.VALVE.space_heating_needed(
            is_heating_season=is_heating_season, water_temperature_in_celsius=water_temperature_in_celsius, set_temperature_in_celsius=30.0
        )
        assert needed is expected

    #: The hot-water transition table: the mode at the start of the step, the tank temperature in °C, and whether a
    #: charge runs in this step. The switch-on point is 60 - 15 = 45 °C.
    CHARGE_TRANSITIONS: ClassVar = [
        (HeatingMode.OFF, 44.9, True),  # below the switch-on point: a charge starts
        (HeatingMode.OFF, 45.0, False),  # exactly at the switch-on point: no charge starts
        (HeatingMode.OFF, 50.0, False),
        (HeatingMode.SPACE_HEATING, 44.9, True),
        (HeatingMode.SPACE_HEATING, 50.0, False),  # space heating alone does not latch a charge
        (HeatingMode.DOMESTIC_HOT_WATER, 50.0, True),  # a running charge goes on above the switch-on point
        (HeatingMode.DOMESTIC_HOT_WATER, 59.99, True),
        (HeatingMode.DOMESTIC_HOT_WATER, 60.0, False),  # at the set temperature the charge ends
        (HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL, 44.9, True),
        (HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL, 45.0, True),  # the latch holds in parallel
        (HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL, 59.99, True),
        (HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL, 60.0, False),
    ]

    @pytest.mark.base
    @pytest.mark.parametrize(("controller_mode", "storage_temperature_in_celsius", "expected"), CHARGE_TRANSITIONS)
    def test_every_transition_of_the_hot_water_charge(
        self, controller_mode: HeatingMode, storage_temperature_in_celsius: float, expected: bool
    ) -> None:
        """Catches a charge that ends at the switch-on point in one of its modes, or one that starts above it.

        A charge beside space heating that ended at 45 °C instead of 60 °C would top the tank up after every draw.
        """
        assert (
            self.VALVE.hot_water_charge_needed(
                controller_mode=controller_mode, storage_temperature_in_celsius=storage_temperature_in_celsius
            )
            is expected
        )

    #: The mode transitions with the parallel option: the mode at the start of the step, the tank temperature in °C,
    #: whether space heating asks for heat, and the mode of the step.
    MODE_TRANSITIONS_WITH_PARALLEL_OPTION: ClassVar = [
        (HeatingMode.SPACE_HEATING, 44.0, True, HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL),
        (HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL, 50.0, True, HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL),
        (HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL, 60.0, True, HeatingMode.SPACE_HEATING),
        (HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL, 50.0, False, HeatingMode.DOMESTIC_HOT_WATER),
        (HeatingMode.DOMESTIC_HOT_WATER, 50.0, True, HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL),
        (HeatingMode.SPACE_HEATING, 50.0, True, HeatingMode.SPACE_HEATING),
        (HeatingMode.OFF, 50.0, False, HeatingMode.OFF),
    ]

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("current_mode", "storage_temperature_in_celsius", "space_heating_requested", "expected_mode"),
        MODE_TRANSITIONS_WITH_PARALLEL_OPTION,
    )
    def test_every_mode_transition_with_the_parallel_option(
        self,
        current_mode: HeatingMode,
        storage_temperature_in_celsius: float,
        space_heating_requested: bool,
        expected_mode: HeatingMode,
    ) -> None:
        """Catches a parallel charge that is dropped above the switch-on point, or a mode that ignores one of the circuits."""
        mode = self.PARALLEL_VALVE.determine_operating_mode(
            current_controller_mode=current_mode,
            space_heating_requested=space_heating_requested,
            dhw_storage_temperature_in_celsius=storage_temperature_in_celsius,
        )
        assert mode is expected_mode

    @pytest.mark.base
    def test_without_the_parallel_option_a_running_charge_keeps_priority_over_space_heating(self) -> None:
        """Catches a charge that gives way to space heating before the tank reaches its set temperature."""
        mode = self.VALVE.determine_operating_mode(
            current_controller_mode=HeatingMode.DOMESTIC_HOT_WATER, space_heating_requested=True, dhw_storage_temperature_in_celsius=50.0
        )
        assert mode is HeatingMode.DOMESTIC_HOT_WATER

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("space_heating_requested", "expected_mode"), [(True, HeatingMode.SPACE_HEATING), (False, HeatingMode.OFF)]
    )
    def test_a_generator_without_a_tank_heats_the_rooms_or_nothing(
        self, space_heating_requested: bool, expected_mode: HeatingMode
    ) -> None:
        """Catches a missing tank taken for a cold one, which would be charged for ever."""
        mode = self.VALVE_WITHOUT_TANK.determine_operating_mode(
            current_controller_mode=HeatingMode.OFF,
            space_heating_requested=space_heating_requested,
            dhw_storage_temperature_in_celsius=None,
        )
        assert mode is expected_mode

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("valve", "tank_temperature_in_celsius"), [(VALVE, None), (VALVE_WITHOUT_TANK, 30.0)], ids=["missing", "without a tank"]
    )
    def test_a_tank_and_its_temperature_go_together(
        self, valve: DiverterValve, tank_temperature_in_celsius: Optional[float]
    ) -> None:
        """Catches a missing temperature that switches the hot water off, and a charge of a tank that is not configured."""
        with pytest.raises(ValueError, match="with_domestic_hot_water_preparation"):
            valve.determine_operating_mode(
                current_controller_mode=HeatingMode.OFF,
                space_heating_requested=True,
                dhw_storage_temperature_in_celsius=tank_temperature_in_celsius,
            )


class TestHotWaterReturn:

    """The generators read the hot-water circuit's return from the tank, idle or charging, and mark it without a tank."""

    @staticmethod
    def supply_in_celsius_and_power_in_watt(
        generator_class: Type[Union[ElectricHeating, DistrictHeating]], *, with_tank: bool, mode: HeatingMode
    ) -> Tuple[float, float]:
        """Return the published hot-water supply and heat of a 10 kW generator that is asked for a 5 K hot-water lift.

        With a tank it reads the tank's 47.5 °C and a set temperature of 52.5 °C; without one it has neither input.
        """
        config: Union[ElectricHeatingConfig, DistrictHeatingConfig]
        if generator_class is ElectricHeating:
            heater = ElectricHeatingConfig.preset_resistive("Generator")
            heater.maximum_electric_power_w = 10_000.0
            config = heater
        else:
            connection = DistrictHeatingConfig.preset_standard("Generator")
            connection.connected_load_in_w = 10_000.0
            config = connection
        config.with_domestic_hot_water_preparation = with_tank
        inputs = {generator_class.HeatingMode: float(mode.value), generator_class.DeltaTemperatureNeededForDHW: 5.0}
        if with_tank:
            inputs |= {generator_class.WaterInputTemperatureDhw: 47.5, generator_class.SupplyTemperatureSetForDHWInCelsius: 52.5}
        generator = generator_class(SimulationParameters.one_day_only(2021, 900), config)  # type: ignore[arg-type]
        outputs = AllInputsRig.step_once(generator, inputs)
        return outputs[generator_class.WaterOutputDhwTemperature], outputs[generator_class.ThermalOutputDhwPower]

    @pytest.mark.base
    @pytest.mark.parametrize("generator_class", [ElectricHeating, DistrictHeating])
    @pytest.mark.parametrize(
        ("with_tank", "mode", "expected_supply_in_celsius", "expected_power_in_watt"),
        [
            (True, HeatingMode.OFF, 47.5, 0.0),
            (True, HeatingMode.SPACE_HEATING, 47.5, 0.0),
            (True, HeatingMode.DOMESTIC_HOT_WATER, 52.5, 500.0),  # the pumps carry 10 kW at a 100 K lift
            (False, HeatingMode.OFF, 0.0, 0.0),
        ],
        ids=["off", "space heating", "charging", "without a tank"],
    )
    def test_the_hot_water_circuit_starts_from_the_tank_s_return(
        self,
        generator_class: Type[Union[ElectricHeating, DistrictHeating]],
        with_tank: bool,
        mode: HeatingMode,
        expected_supply_in_celsius: float,
        expected_power_in_watt: float,
    ) -> None:
        """Catches a generator that reads another input as its return, or none, or reads one without a tank."""
        supply_and_power = self.supply_in_celsius_and_power_in_watt(generator_class, with_tank=with_tank, mode=mode)
        assert supply_and_power == pytest.approx((expected_supply_in_celsius, expected_power_in_watt), rel=1e-9)


class TestHysteresisGuard:
    """Every dual-circuit controller refuses a hysteresis outside ``0 < hysteresis < set temperature`` when it is built.

    The switch-on point of a hot-water charge is the 60 °C set temperature less the hysteresis. A negative value
    charges above the set temperature, 0 starts and ends a charge at one point, and 60 K or more never starts one.
    """

    #: The three dual-circuit controllers, by the names :meth:`build_controller` knows them.
    CONTROLLERS = ("boiler", "electric_heating", "district_heating")

    @staticmethod
    def build_controller(controller: str, hysteresis_in_kelvin: float) -> None:
        """Build the named controller from its preset with the given hysteresis, at 60 s steps.

        Args:
            controller: One of :attr:`CONTROLLERS`.
            hysteresis_in_kelvin: The hysteresis to set on the preset.
        """
        simulation_parameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=60)
        if controller == "boiler":
            boiler_config = GenericBoilerControllerConfig.preset_modulating("BoilerController").resolve(
                SizingContext(maximal_thermal_power_in_watt=10000.0, minimal_thermal_power_in_watt=2000.0)
            )
            boiler_config.hysteresis_water_temperature_offset = hysteresis_in_kelvin
            GenericBoilerController(simulation_parameters, boiler_config)
        elif controller == "electric_heating":
            electric_config = ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController")
            electric_config.hysteresis_water_temperature_offset = hysteresis_in_kelvin
            ElectricHeatingController(simulation_parameters, electric_config)
        else:
            district_config = DistrictHeatingControllerConfig.preset_standard("DistrictHeatingController")
            district_config.hysteresis_water_temperature_offset_in_celsius = hysteresis_in_kelvin
            DistrictHeatingController(simulation_parameters, district_config)

    @pytest.mark.base
    @pytest.mark.parametrize("controller", CONTROLLERS)
    @pytest.mark.parametrize("hysteresis_in_kelvin", [-5.0, 0.0, 60.0, 75.0, float("nan")])
    def test_a_hysteresis_outside_the_range_is_refused(self, controller: str, hysteresis_in_kelvin: float) -> None:
        """The message names the configuration's field and the value, so the author sees which number to change."""
        with pytest.raises(ValueError, match=rf"hysteresis_water_temperature_offset .* {hysteresis_in_kelvin!r} K"):
            self.build_controller(controller, hysteresis_in_kelvin)

    @pytest.mark.base
    @pytest.mark.parametrize("controller", CONTROLLERS)
    @pytest.mark.parametrize("hysteresis_in_kelvin", [10.0, 15.0, 59.9])
    def test_a_hysteresis_inside_the_range_is_accepted(self, controller: str, hysteresis_in_kelvin: float) -> None:
        """The shipped 10 K and 15 K build, and so does a value just below the set temperature."""
        self.build_controller(controller, hysteresis_in_kelvin)
