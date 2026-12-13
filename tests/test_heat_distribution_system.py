"""Test for heat distribution system."""

#  clean
import math
from types import SimpleNamespace
from typing import Dict, List, Optional, Tuple

import pandas as pd
import pytest
from scipy.optimize import brentq
from hisim import component as cp
from hisim.components import heat_distribution_system, building, heating_curve
from hisim.components.heating_curve import HeatingCurveController
from hisim.components.room_set_points import RoomSetPointDefaults
from hisim import loadtypes as lt
from hisim.simulationparameters import SimulationParameters
from hisim.config import ComponentID, ConfigSizingError, SizingContext, concrete
from tests.part_load_rigs import AllInputsRig


@pytest.mark.base
def test_hds() -> None:
    """Catches a circuit that delivers more than its emitters can give, or a return outside supply and room.

    Over heating, cooling and zero demands and a range of supply temperatures, the circuit gives the building its
    demand capped by the emitter law at the circuit's flow (EN 442-2), nothing when the water is on the wrong side of
    the room, and returns ``T_sup - Q / (m c)``, which stays between the supply and the room.
    """
    theoretical_thermal_building_demands_in_watt = [0, -10, +10, -8000, +3000, +1000000]
    water_input_temperatures_in_celsius = [10, 15, 20, 25, 30, 40, 50]
    residence_temperature_in_celsius = 19.0

    for demand in theoretical_thermal_building_demands_in_watt:
        for water_input_temperature in water_input_temperatures_in_celsius:
            hds, water_output_temperature, delivered_in_watt = simulate_hds_for_a_given_theoretical_heating_demand_from_building(
                theoretical_building_demand_in_watt=demand,
                water_input_temperature_in_celsius=water_input_temperature,
                residence_temperature_in_celsius=residence_temperature_in_celsius,
            )
            heat_capacity_flow_in_watt_per_kelvin = (
                hds.heating_distribution_system_water_mass_flow_rate_in_kg_per_second
                * hds.specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius
            )
            excess_in_kelvin = (
                water_input_temperature - residence_temperature_in_celsius
                if demand >= 0
                else residence_temperature_in_celsius - water_input_temperature
            )
            capacity_in_watt = heat_distribution_system.EmitterLaw.heat_in_watt(
                excess_temperature_in_kelvin=excess_in_kelvin,
                heat_capacity_flow_in_watt_per_kelvin=heat_capacity_flow_in_watt_per_kelvin,
                coefficient_in_watt_per_kelvin_to_the_exponent=hds.emitter_law.coefficient_in_watt_per_kelvin_to_the_exponent,
                exponent=hds.emitter_law.emitter_design.exponent,
            )
            expected_in_watt = math.copysign(min(abs(demand), capacity_in_watt), demand) if demand != 0 else 0.0
            assert delivered_in_watt == pytest.approx(expected_in_watt, rel=1e-12, abs=1e-9)
            assert water_output_temperature == pytest.approx(
                water_input_temperature - delivered_in_watt / heat_capacity_flow_in_watt_per_kelvin, rel=1e-12
            )
            if excess_in_kelvin <= 0 or demand == 0:
                assert delivered_in_watt == 0
                assert water_output_temperature == water_input_temperature
            else:
                low, high = sorted((water_input_temperature, residence_temperature_in_celsius))
                assert low <= water_output_temperature <= high


def simulate_hds_for_a_given_theoretical_heating_demand_from_building(
    theoretical_building_demand_in_watt: float,
    water_input_temperature_in_celsius: float,
    residence_temperature_in_celsius: float,
) -> Tuple[heat_distribution_system.HeatDistribution, float, float]:
    """Simulate one step of a heat distribution system on fake inputs, for a building demand and a supply temperature.

    The system heats the standard single-family house behind a buffer, with radiators sized by the controller's
    sizing law (1.1 times the house's heating load) and cooling enabled.

    Args:
        theoretical_building_demand_in_watt: The building's ideal demand, in W; positive for heating.
        water_input_temperature_in_celsius: The supply temperature, in °C.
        residence_temperature_in_celsius: The room's temperature, in °C.

    Returns:
        The system, the return temperature it computed, in °C, and the heat it delivered, in W.
    """
    seconds_per_timestep = 60
    my_simulation_parameters = SimulationParameters.one_day_only(2017, seconds_per_timestep)

    # The design outside temperature is the weather's, not the building's: the building reads
    # it as a sized field (D-21), and this test builds no weather, so it states the number.
    my_building_config = building.BuildingConfig.preset_german_single_family_home("Building")
    my_building_config.heating_reference_temperature_in_celsius = -7.0
    my_building_information = building.BuildingInformation(config=my_building_config)

    my_hds_controller_config = heat_distribution_system.HeatDistributionControllerConfig.preset_building_derived(
        "HeatDistributionController"
    ).resolve(
        SizingContext(
            heating_load_in_watt=my_building_information.max_thermal_building_demand_in_watt,
            set_heating_temperature_in_celsius=RoomSetPointDefaults.SET_HEATING_TEMPERATURE_IN_CELSIUS,
            generator_design_supply_class=lt.DesignSupplyClass.CONVENTIONAL,
        )
    )
    my_hds_controller_config.heating_system = heat_distribution_system.HeatDistributionSystemType.RADIATOR
    my_hds_controller_information = heat_distribution_system.HeatDistributionControllerInformation(
        config=my_hds_controller_config
    )

    my_heat_distribution_system_config = heat_distribution_system.HeatDistributionConfig(
        component_id=ComponentID(name="HeatDistributionSystem"),
        device_co2_footprint_in_kg=0,
        investment_costs_in_euro=8000,
        lifetime_in_years=50,
        maintenance_costs_in_euro_per_year=80,
        subsidy_as_percentage_of_investment_costs=0,
        water_mass_flow_rate_in_kg_per_second=my_hds_controller_information.water_mass_flow_rate_in_kg_per_second,
        emitter_design_load_in_watt=my_hds_controller_information.emitter_design_load_in_watt,
        emitter_design_supply_temperature_in_celsius=my_hds_controller_information.emitter_design_supply_temperature_in_celsius,
        emitter_design_return_temperature_in_celsius=my_hds_controller_information.emitter_design_return_temperature_in_celsius,
        position_hot_water_storage_in_system=heat_distribution_system.PositionHotWaterStorageInSystemSetup.PARALLEL,
        absolute_conditioned_floor_area_in_m2=my_building_information.scaled_conditioned_floor_area_in_m2,
        heating_system=my_hds_controller_information.hds_controller_config.heating_system,
        cooling_enabled=True,
    )
    my_heat_distribution_system = heat_distribution_system.HeatDistribution(
        config=my_heat_distribution_system_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    stsv, fakes = AllInputsRig.build(my_heat_distribution_system)
    AllInputsRig.step(
        my_heat_distribution_system,
        stsv,
        fakes,
        {
            heat_distribution_system.HeatDistribution.State: 1 if theoretical_building_demand_in_watt >= 0 else -1,
            heat_distribution_system.HeatDistribution.WaterTemperatureInput: water_input_temperature_in_celsius,
            heat_distribution_system.HeatDistribution.TheoreticalThermalBuildingDemand: theoretical_building_demand_in_watt,
            heat_distribution_system.HeatDistribution.ResidenceTemperatureIndoorAir: residence_temperature_in_celsius,
            heat_distribution_system.HeatDistribution.RequestedPartLoadRatio: 1.0,
        },
    )
    return (
        my_heat_distribution_system,
        my_heat_distribution_system.state.water_output_temperature_in_celsius,
        my_heat_distribution_system.state.thermal_power_delivered_in_watt,
    )


@pytest.mark.base
def test_get_cost_capex_raises_on_unknown_heating_system() -> None:
    """Unknown heating_system values must raise ValueError, not silently return defaults.

    Regression test for the silent-default ``else`` branch in
    ``HeatDistribution.get_cost_capex``: an invalid ``heating_system`` used to
    return a default ``CapexCostDataClass`` (zero/default CAPEX), masking
    configuration errors. It must now raise a ``ValueError`` naming the
    offending value.
    """
    invalid_heating_system = "NOT_A_HEATING_SYSTEM"  # not a HeatDistributionSystemType member
    config = heat_distribution_system.HeatDistributionConfig.preset_building_derived("HeatDistributionSystem")
    config.water_mass_flow_rate_in_kg_per_second = 0.1
    config.absolute_conditioned_floor_area_in_m2 = 100.0
    config.heating_system = invalid_heating_system  # type: ignore[assignment]  # intentionally invalid
    simulation_parameters = SimulationParameters.one_day_only(2017, 60)
    with pytest.raises(ValueError, match="Unknown heating_system type"):
        heat_distribution_system.HeatDistribution.get_cost_capex(
            config=config, simulation_parameters=simulation_parameters
        )


class TestHeatDistributionValve:

    """The heat-distribution controller's valve: its transitions on the building's demand and its published state."""

    Mode = heat_distribution_system.HeatDistributionValveMode

    #: The valve's transition table: the mode before the pass, the building's theoretical demand in W, whether cooling
    #: is enabled, the next mode. A valve open for cooling while cooling is not enabled cannot occur and is refused
    #: (:meth:`test_a_cooling_valve_without_the_cooling_option_is_refused`).
    TRANSITIONS = [
        (Mode.OFF, 300.0, True, Mode.HEATING),
        (Mode.OFF, -300.0, True, Mode.COOLING),
        (Mode.OFF, 0.0, True, Mode.OFF),
        (Mode.HEATING, 300.0, True, Mode.HEATING),
        (Mode.HEATING, -300.0, True, Mode.HEATING),
        (Mode.HEATING, 0.0, True, Mode.OFF),
        (Mode.COOLING, -300.0, True, Mode.COOLING),
        (Mode.COOLING, 300.0, True, Mode.COOLING),
        (Mode.COOLING, 0.0, True, Mode.OFF),
        (Mode.OFF, 300.0, False, Mode.HEATING),
        (Mode.OFF, -300.0, False, Mode.OFF),
        (Mode.OFF, 0.0, False, Mode.OFF),
        (Mode.HEATING, 300.0, False, Mode.HEATING),
        (Mode.HEATING, -300.0, False, Mode.HEATING),
        (Mode.HEATING, 0.0, False, Mode.OFF),
    ]

    @pytest.mark.base
    @pytest.mark.parametrize(("mode", "demand_in_watt", "cooling_enabled", "expected"), TRANSITIONS)
    def test_every_transition_of_the_valve(
        self,
        mode: heat_distribution_system.HeatDistributionValveMode,
        demand_in_watt: float,
        cooling_enabled: bool,
        expected: heat_distribution_system.HeatDistributionValveMode,
    ) -> None:
        """Catches a valve that opens without a demand, or for cooling the configuration does not enable.

        It also catches a valve that closes while the building still needs heat.
        """
        assert (
            heat_distribution_system.HeatDistributionController.next_valve_mode(
                mode, demand_in_watt, cooling_enabled=cooling_enabled
            )
            is expected
        )

    @pytest.mark.base
    @pytest.mark.parametrize("demand_in_watt", [-300.0, 0.0, 300.0])
    def test_a_cooling_valve_without_the_cooling_option_is_refused(self, demand_in_watt: float) -> None:
        """Catches a valve rule that keeps a cooling valve open, or closes it silently, while cooling is not enabled.

        The controller starts closed and opens for cooling only where cooling is enabled, so a cooling valve without
        the option means its state was corrupted.
        """
        with pytest.raises(ValueError, match="cooling is not enabled"):
            heat_distribution_system.HeatDistributionController.next_valve_mode(
                self.Mode.COOLING, demand_in_watt, cooling_enabled=False
            )

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("mode", "is_heating_season", "expected_state"),
        [
            (Mode.HEATING, True, 1),
            (Mode.HEATING, False, 0),
            (Mode.COOLING, True, -1),
            (Mode.COOLING, False, -1),
            (Mode.OFF, True, 0),
            (Mode.OFF, False, 0),
        ],
    )
    def test_the_valve_heats_only_in_the_heating_season(
        self, mode: heat_distribution_system.HeatDistributionValveMode, is_heating_season: bool, expected_state: int
    ) -> None:
        """Catches a valve that passes heat outside the heating season the heating curve publishes."""
        assert (
            heat_distribution_system.HeatDistributionController.valve_state(mode, is_heating_season=is_heating_season)
            == expected_state
        )


class TestValveState:

    """The heat-distribution controller's valve mode advances only between steps, not between the passes of one step."""

    @staticmethod
    def controller_with_inputs(*, cooling_enabled: bool) -> tuple:
        """Build the controller with its two inputs wired to stand-in outputs.

        Args:
            cooling_enabled: Whether the controller may open the valve for cooling.

        Returns:
            The controller, the demand output and the step values.
        """
        config = heat_distribution_system.HeatDistributionControllerConfig(
            component_id=ComponentID(name="HeatDistributionController"),
            heating_load_of_building_in_watt=8000.0,
            set_heating_temperature_in_celsius=20.0,
            emitter_design_load_in_watt=8800.0,
            emitter_design_supply_class=lt.DesignSupplyClass.CONVENTIONAL,
            cooling_enabled=cooling_enabled,
        )
        controller = heat_distribution_system.HeatDistributionController(
            my_simulation_parameters=SimulationParameters.one_day_only(2021, 60), config=config
        )
        demand = cp.ComponentOutput(
            "Building", "Demand", lt.LoadTypes.HEATING, lt.Units.WATT, component_id=ComponentID("Building")
        )
        season = cp.ComponentOutput(
            "Curve", "Season", lt.LoadTypes.ANY, lt.Units.BINARY, component_id=ComponentID("Curve")
        )
        controller.theoretical_thermal_building_demand_channel.source_output = demand
        controller.heating_season_channel.source_output = season
        outputs = [demand, season, *controller.outputs]
        for index, output in enumerate(outputs):
            output.global_index = index
        stsv = cp.SingleTimeStepValues(len(outputs))
        stsv.set_output_value(season, 1.0)
        return controller, demand, stsv

    @staticmethod
    def published_state(
        controller: heat_distribution_system.HeatDistributionController,
        demand: cp.ComponentOutput,
        stsv: cp.SingleTimeStepValues,
        demand_in_watt: float,
    ) -> float:
        """Run one pass of the controller with this building demand and return the state it publishes.

        Args:
            controller: The controller.
            demand: The stand-in output of the building's theoretical demand.
            stsv: The step values.
            demand_in_watt: The building's theoretical demand of the pass, in W.

        Returns:
            The published valve state: 1 heating, -1 cooling, 0 closed.
        """
        stsv.set_output_value(demand, demand_in_watt)
        controller.i_restore_state()
        controller.i_simulate(0, stsv, False)
        return stsv.values[controller.state_channel.global_index]

    @pytest.mark.base
    def test_a_pass_starts_from_the_mode_the_last_step_converged_to(self) -> None:
        """Catches a valve mode that advances inside ``i_simulate``, which would make a pass depend on the pass before.

        A closed valve opens for heating on a positive demand in one pass; a later pass of the same step with a
        negative demand starts again from the closed valve and opens it for cooling, as a fresh step would.
        """
        controller, demand, stsv = self.controller_with_inputs(cooling_enabled=True)
        controller.i_save_state()
        assert self.published_state(controller, demand, stsv, 300.0) == 1
        assert self.published_state(controller, demand, stsv, -300.0) == -1
        assert self.published_state(controller, demand, stsv, 300.0) == 1
        controller.i_save_state()
        assert self.published_state(controller, demand, stsv, -300.0) == 1  # an open heating valve stays open

    @pytest.mark.base
    def test_a_forced_pass_keeps_the_mode_of_the_last_free_pass(self) -> None:
        """Catches a valve mode that moves while the simulator forces a step to converge.

        A free pass opens the closed valve for heating. A forced pass with a cooling demand leaves both the published
        state and the mode the step ends with untouched, so the next step starts from the open heating valve.
        """
        controller, demand, stsv = self.controller_with_inputs(cooling_enabled=True)
        controller.i_save_state()
        assert self.published_state(controller, demand, stsv, 300.0) == 1
        stsv.set_output_value(demand, -300.0)
        controller.i_restore_state()
        controller.i_simulate(0, stsv, True)
        assert stsv.values[controller.state_channel.global_index] == 1
        heating = heat_distribution_system.HeatDistributionValveMode.HEATING
        assert controller.state_of_last_free_pass.valve_mode == heating
        controller.i_save_state()
        assert self.published_state(controller, demand, stsv, -300.0) == 1  # the open heating valve stays open

    @pytest.mark.base
    def test_a_forced_pass_reads_its_held_state_not_the_step_values(self) -> None:
        """Catches a forced pass that reads the valve's state back from the step's value vector (bead 4g9.74).

        A free pass opens the valve for heating. A forced pass on step values whose ``State`` holds NaN, as a replay
        of the step from the controller's state and inputs gives it, publishes the held state 1; reading the value
        vector raised ``cannot convert float NaN to integer``.
        """
        controller, demand, stsv = self.controller_with_inputs(cooling_enabled=False)
        controller.i_save_state()
        assert self.published_state(controller, demand, stsv, 300.0) == 1
        stsv.values[controller.state_channel.global_index] = math.nan
        controller.i_restore_state()
        controller.i_simulate(0, stsv, True)
        assert stsv.values[controller.state_channel.global_index] == 1

    @pytest.mark.base
    def test_without_the_cooling_option_a_cooling_demand_leaves_the_valve_closed(self) -> None:
        """Catches a controller that commands cooling although its configuration, as in every preset, does not enable it.

        A closed valve stays closed on a negative demand in every pass and every step, and opens for heating as soon as
        the building needs heat.
        """
        controller, demand, stsv = self.controller_with_inputs(cooling_enabled=False)
        controller.i_save_state()
        assert self.published_state(controller, demand, stsv, -300.0) == 0
        controller.i_save_state()
        assert self.published_state(controller, demand, stsv, -300.0) == 0
        assert controller.state_of_last_free_pass.valve_mode == heat_distribution_system.HeatDistributionValveMode.OFF
        assert self.published_state(controller, demand, stsv, 300.0) == 1


class TestEmitterLaw:
    """The emitters' law by EN 442-2: its constants, its Newton solve, and the capped delivery built on it."""

    #: A rating per emitter type for the tests, in W.
    RATINGS_IN_WATT = {
        heat_distribution_system.HeatDistributionSystemType.RADIATOR: 16270.0,
        heat_distribution_system.HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR: 6030.0,
        heat_distribution_system.HeatDistributionSystemType.FLOORHEATING: 4475.0,
    }

    @staticmethod
    def law_of(emitter: heat_distribution_system.HeatDistributionSystemType) -> heat_distribution_system.EmitterLaw:
        """Return the law of an emitter type at its test rating."""
        return heat_distribution_system.EmitterLaw(
            emitter_design_load_in_watt=TestEmitterLaw.RATINGS_IN_WATT[emitter],
            emitter_design=heat_distribution_system.EmitterDesign.for_type_and_class(emitter, lt.DesignSupplyClass.CONVENTIONAL),
        )

    @staticmethod
    def design_flow_of(law: heat_distribution_system.EmitterLaw) -> float:
        """Return the flow that carries the law's rating at its design spread, in kg/s: the design flow in a 20 °C room."""
        return heat_distribution_system.HeatDistributionControllerInformation.water_mass_flow_rate_for(
            heating_load_in_watt=law.emitter_design_load_in_watt, emitter_design=law.emitter_design
        )

    @staticmethod
    def reference_heat_in_watt(
        law: heat_distribution_system.EmitterLaw, excess_in_kelvin: float, heat_capacity_flow_in_watt_per_kelvin: float
    ) -> float:
        """Return the law's heat by a bracketed root finder on the number of transfer units, in W."""

        def residual(transfer_units: float) -> float:
            effectiveness = -math.expm1(-transfer_units)
            return float(
                heat_capacity_flow_in_watt_per_kelvin * excess_in_kelvin * effectiveness
                - law.coefficient_in_watt_per_kelvin_to_the_exponent
                * (excess_in_kelvin * effectiveness / transfer_units) ** law.emitter_design.exponent
            )

        transfer_units = brentq(residual, 1e-9, 700.0, xtol=1e-15, rtol=1e-15)
        return heat_capacity_flow_in_watt_per_kelvin * excess_in_kelvin * -math.expm1(-transfer_units)

    @staticmethod
    def heat_in_watt(law: heat_distribution_system.EmitterLaw, excess_in_kelvin: float, mass_flow_in_kg_per_second: float) -> float:
        """Return the law's heat at an excess and a mass flow, in W, by the solve under test."""
        return heat_distribution_system.EmitterLaw.heat_in_watt(
            excess_temperature_in_kelvin=excess_in_kelvin,
            heat_capacity_flow_in_watt_per_kelvin=mass_flow_in_kg_per_second * 4180.0,
            coefficient_in_watt_per_kelvin_to_the_exponent=law.coefficient_in_watt_per_kelvin_to_the_exponent,
            exponent=law.emitter_design.exponent,
        )

    @pytest.mark.base
    @pytest.mark.parametrize("emitter", list(heat_distribution_system.HeatDistributionSystemType))
    def test_the_design_point_reproduces_the_rating(self, emitter: heat_distribution_system.HeatDistributionSystemType) -> None:
        """Catches constants that do not reproduce the rating at the design supply, a 20 °C room and the design flow."""
        law = self.law_of(emitter)
        excess_in_kelvin = law.emitter_design.maximal_supply_temperature_in_celsius - 20.0
        assert self.heat_in_watt(law, excess_in_kelvin, self.design_flow_of(law)) == pytest.approx(
            law.emitter_design_load_in_watt, rel=1e-12
        )

    @pytest.mark.base
    def test_the_radiator_constants_match_the_worked_example(self) -> None:
        """Catches a log-mean excess or coefficient computed with a wrong room or spread."""
        law = self.law_of(heat_distribution_system.HeatDistributionSystemType.RADIATOR)
        assert law.design_log_mean_excess_in_kelvin == pytest.approx(42.05509878085694, rel=1e-12)
        assert law.coefficient_in_watt_per_kelvin_to_the_exponent == pytest.approx(126.01530598860204, rel=1e-12)

    @pytest.mark.base
    @pytest.mark.parametrize("emitter", list(heat_distribution_system.HeatDistributionSystemType))
    def test_the_solve_agrees_with_a_bracketed_root_finder(self, emitter: heat_distribution_system.HeatDistributionSystemType) -> None:
        """Catches a Newton solve that stops early or converges to a wrong root, over excesses and part flows."""
        law = self.law_of(emitter)
        worst_relative_error = 0.0
        for excess_in_kelvin in (0.05, 0.5, 2.0, 5.0, 10.0, 20.0, 35.0, 50.0, 60.0):
            for flow_fraction in (0.01, 0.05, 0.2, 0.5, 1.0, 2.0):
                mass_flow_in_kg_per_second = self.design_flow_of(law) * flow_fraction
                solved = self.heat_in_watt(law, excess_in_kelvin, mass_flow_in_kg_per_second)
                reference = self.reference_heat_in_watt(law, excess_in_kelvin, mass_flow_in_kg_per_second * 4180.0)
                worst_relative_error = max(worst_relative_error, abs(solved - reference) / reference)
                # the heat stays below the flow's capacity, so the return lies between the supply and the room
                assert 0.0 < solved <= mass_flow_in_kg_per_second * 4180.0 * excess_in_kelvin
        assert worst_relative_error < 1e-12

    @pytest.mark.base
    @pytest.mark.parametrize("excess_in_kelvin", [0.0, -0.1, -15.0])
    def test_water_not_warmer_than_the_room_gives_no_heat(self, excess_in_kelvin: float) -> None:
        """Catches heat from water at or below the room's temperature: the dead zone of the law."""
        law = self.law_of(heat_distribution_system.HeatDistributionSystemType.FLOORHEATING)
        assert self.heat_in_watt(law, excess_in_kelvin, self.design_flow_of(law)) == 0.0

    @pytest.mark.base
    def test_a_solve_that_does_not_converge_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Catches a solve that returns an unconverged heat instead of failing, which would hide a wrong result."""
        monkeypatch.setattr(heat_distribution_system.EmitterLaw, "MAXIMAL_NEWTON_ITERATIONS", 1)
        law = self.law_of(heat_distribution_system.HeatDistributionSystemType.RADIATOR)
        with pytest.raises(heat_distribution_system.EmitterLawDidNotConvergeError, match="no root"):
            self.heat_in_watt(law, 30.0, self.design_flow_of(law))

    @pytest.mark.base
    @pytest.mark.parametrize("rating_in_watt", [0.0, -100.0, math.nan])
    def test_a_rating_not_above_zero_is_refused(self, rating_in_watt: float) -> None:
        """Catches an emitter without a rating that would give the room no heat, or NaN, from its first step."""
        with pytest.raises(ValueError, match="above 0 W"):
            heat_distribution_system.EmitterLaw(
                emitter_design_load_in_watt=rating_in_watt,
                emitter_design=heat_distribution_system.EmitterDesign.for_type_and_class(
                    heat_distribution_system.HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.CONVENTIONAL
                ),
            )

    @pytest.mark.base
    @pytest.mark.parametrize(("supply_in_celsius", "return_in_celsius"), [(35.0, 20.0), (35.0, 15.0), (35.0, 35.0), (30.0, 40.0)])
    def test_an_inconsistent_design_point_is_refused(self, supply_in_celsius: float, return_in_celsius: float) -> None:
        """Catches a design return at or below the room or not below the supply, whose log-mean excess is undefined."""
        with pytest.raises(ValueError, match="design return"):
            heat_distribution_system.EmitterLaw(
                emitter_design_load_in_watt=5000.0,
                emitter_design=heat_distribution_system.EmitterDesign(
                    maximal_supply_temperature_in_celsius=supply_in_celsius,
                    maximal_return_temperature_in_celsius=return_in_celsius,
                    exponent=1.1,
                ),
            )

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("demand_in_watt", "expected_delivered_in_watt", "expected_shortfall_in_watt"),
        [(6000.0, 6000.0, 0.0), (7000.0, 6297.757936677493, 702.2420633225074), (0.0, 0.0, 0.0)],
    )
    def test_the_circuit_delivers_the_demand_capped_by_the_law(
        self, demand_in_watt: float, expected_delivered_in_watt: float, expected_shortfall_in_watt: float
    ) -> None:
        """Catches a delivery above the emitters' capacity, a missing shortfall, or a return the two ends book apart."""
        law = self.law_of(heat_distribution_system.HeatDistributionSystemType.RADIATOR)
        exchange = heat_distribution_system.HeatDistribution.exchange_with_the_building(
            emitter_law=law,
            supply_temperature_in_celsius=43.3,
            room_temperature_in_celsius=20.0,
            mass_flow_in_kg_per_second=0.26,
            ideal_demand_in_watt=demand_in_watt,
        )
        assert exchange.thermal_power_delivered_in_watt == pytest.approx(expected_delivered_in_watt, rel=1e-12)
        assert exchange.shortfall_in_watt == pytest.approx(expected_shortfall_in_watt, rel=1e-12, abs=1e-12)
        assert exchange.return_temperature_in_celsius == pytest.approx(
            43.3 - exchange.thermal_power_delivered_in_watt / (0.26 * 4180.0), rel=1e-14
        )

    @pytest.mark.base
    def test_cooling_is_capped_by_the_law_with_the_excess_reversed(self) -> None:
        """Catches unlimited cooling through the emitters, a shortfall booked for a cooling demand, or a wrong sign."""
        law = self.law_of(heat_distribution_system.HeatDistributionSystemType.RADIATOR)
        capacity_in_watt = self.heat_in_watt(law, 10.0, 0.26)
        exchange = heat_distribution_system.HeatDistribution.exchange_with_the_building(
            emitter_law=law,
            supply_temperature_in_celsius=16.0,
            room_temperature_in_celsius=26.0,
            mass_flow_in_kg_per_second=0.26,
            ideal_demand_in_watt=-3000.0,
        )
        assert capacity_in_watt < 3000.0
        assert exchange.thermal_power_delivered_in_watt == pytest.approx(-capacity_in_watt, rel=1e-14)
        assert exchange.shortfall_in_watt == 0.0
        assert 16.0 < exchange.return_temperature_in_celsius < 26.0

    @pytest.mark.base
    def test_water_on_the_wrong_side_of_the_room_exchanges_nothing(self) -> None:
        """Catches heat from water colder than the room while heating: the dead zone leaves the whole demand short."""
        exchange = heat_distribution_system.HeatDistribution.exchange_with_the_building(
            emitter_law=self.law_of(heat_distribution_system.HeatDistributionSystemType.FLOORHEATING),
            supply_temperature_in_celsius=18.0,
            room_temperature_in_celsius=20.0,
            mass_flow_in_kg_per_second=0.2,
            ideal_demand_in_watt=1500.0,
        )
        assert exchange == (18.0, 0.0, 1500.0)


class TestDesignPointByGenerator:
    """The emitters' design point by their type and their generator's design-supply class (owner decisions D11, D13)."""

    #: The heating load of the heat-pump building-sizer twin's house, in W.
    TWIN_HEATING_LOAD_IN_WATT = 7780.75

    @staticmethod
    def resolved(
        emitter: heat_distribution_system.HeatDistributionSystemType,
        generator_design_supply_class: lt.DesignSupplyClass,
        heating_load_in_watt: float = 6030.0,
        written_class: Optional[lt.DesignSupplyClass] = None,
    ) -> heat_distribution_system.HeatDistributionControllerConfig:
        """Return the controller's preset for an emitter type, resolved beside a generator of a design-supply class.

        Args:
            emitter: The emitter type, set on the preset before it is resolved, as a file writes it.
            generator_design_supply_class: The class the generator contributes as a sizing fact.
            heating_load_in_watt: The building's heating load, in W.
            written_class: A class written on the controller, or None to leave the field ``AUTO``.

        Returns:
            The resolved configuration.
        """
        config = heat_distribution_system.HeatDistributionControllerConfig.preset_building_derived(
            "HeatDistributionController"
        )
        config.heating_system = emitter
        if written_class is not None:
            config.emitter_design_supply_class = written_class
        return config.resolve(
            SizingContext(
                heating_load_in_watt=heating_load_in_watt,
                set_heating_temperature_in_celsius=21.0,
                generator_design_supply_class=generator_design_supply_class,
            )
        )

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("emitter", "generator_design_supply_class", "expected_supply_in_celsius", "expected_return_in_celsius"),
        [
            (heat_distribution_system.HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.LOW_TEMPERATURE, 55.0, 45.0),
            (
                heat_distribution_system.HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR,
                lt.DesignSupplyClass.LOW_TEMPERATURE,
                45.0,
                35.0,
            ),
            (heat_distribution_system.HeatDistributionSystemType.FLOORHEATING, lt.DesignSupplyClass.LOW_TEMPERATURE, 35.0, 28.0),
            (heat_distribution_system.HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.CONVENTIONAL, 70.0, 55.0),
            (
                heat_distribution_system.HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR,
                lt.DesignSupplyClass.CONVENTIONAL,
                55.0,
                45.0,
            ),
            (heat_distribution_system.HeatDistributionSystemType.FLOORHEATING, lt.DesignSupplyClass.CONVENTIONAL, 35.0, 28.0),
        ],
    )
    def test_the_controller_rates_its_emitters_at_the_design_point_of_their_type_and_generator(
        self,
        emitter: heat_distribution_system.HeatDistributionSystemType,
        generator_design_supply_class: lt.DesignSupplyClass,
        expected_supply_in_celsius: float,
        expected_return_in_celsius: float,
    ) -> None:
        """Catches radiators under a heat pump rated for a boiler's 70/55 °C, or a fact the controller does not hand on."""
        config = self.resolved(emitter, generator_design_supply_class)
        assert config.emitter_design_supply_class is generator_design_supply_class
        facts = heat_distribution_system.HeatDistributionControllerConfig.sizing_facts(config, SizingContext())
        assert facts["emitter_design_supply_temperature_in_celsius"] == expected_supply_in_celsius
        assert facts["emitter_design_return_temperature_in_celsius"] == expected_return_in_celsius
        assert config.emitter_design_load_in_watt == heat_distribution_system.HeatDistributionControllerConfig.emitter_design_load_for(
            heating_load_of_building_in_watt=6030.0,
            set_heating_temperature_for_building_in_celsius=21.0,
            heating_system=emitter,
            emitter_design_supply_class=generator_design_supply_class,
        )

    @pytest.mark.base
    def test_a_written_class_is_taken_as_it_is(self) -> None:
        """Catches a written class that the generator's fact overrides: kept radiators keep their 70/55 °C."""
        config = self.resolved(
            heat_distribution_system.HeatDistributionSystemType.RADIATOR,
            lt.DesignSupplyClass.LOW_TEMPERATURE,
            written_class=lt.DesignSupplyClass.CONVENTIONAL,
        )
        assert config.emitter_design_supply_class is lt.DesignSupplyClass.CONVENTIONAL
        facts = heat_distribution_system.HeatDistributionControllerConfig.sizing_facts(config, SizingContext())
        assert (facts["emitter_design_supply_temperature_in_celsius"], facts["emitter_design_return_temperature_in_celsius"]) == (
            70.0,
            55.0,
        )

    @pytest.mark.base
    def test_a_controller_without_a_generators_class_is_refused_naming_the_fact(self) -> None:
        """Catches a controller that falls back to a design point silently where no generator states its class."""
        with pytest.raises(ConfigSizingError, match="generator_design_supply_class"):
            heat_distribution_system.HeatDistributionControllerConfig.preset_building_derived(
                "HeatDistributionController"
            ).resolve(SizingContext(heating_load_in_watt=6030.0, set_heating_temperature_in_celsius=21.0))

    @pytest.mark.base
    @pytest.mark.parametrize("generator_design_supply_class", list(lt.DesignSupplyClass))
    @pytest.mark.parametrize("emitter", list(heat_distribution_system.HeatDistributionSystemType))
    def test_the_curve_and_the_distribution_built_from_the_facts_share_the_controllers_design_point(
        self, emitter: heat_distribution_system.HeatDistributionSystemType, generator_design_supply_class: lt.DesignSupplyClass
    ) -> None:
        """Catches a curve or an emitter law that rates the emitters at another design point than the controller."""
        config = self.resolved(emitter, generator_design_supply_class)
        facts = heat_distribution_system.HeatDistributionControllerConfig.sizing_facts(config, SizingContext())
        expected = heat_distribution_system.EmitterDesign.for_type_and_class(emitter, generator_design_supply_class)
        simulation_parameters = SimulationParameters.one_day_only(2021, 60)
        curve_config = heating_curve.HeatingCurveControllerConfig.preset_building_derived("HeatingCurveController").resolve(
            SizingContext(
                heating_load_in_watt=6030.0,
                conditioned_floor_area_in_m2=120.0,
                heating_reference_temperature_in_celsius=-7.0,
                set_heating_temperature_in_celsius=21.0,
                heat_distribution_system_type=facts["heat_distribution_system_type"],
                emitter_design_load_in_watt=facts["emitter_design_load_in_watt"],
                emitter_design_supply_temperature_in_celsius=facts["emitter_design_supply_temperature_in_celsius"],
                emitter_design_return_temperature_in_celsius=facts["emitter_design_return_temperature_in_celsius"],
            )
        )
        curve = heating_curve.HeatingCurveController(my_simulation_parameters=simulation_parameters, config=curve_config)
        assert curve.emitter_design == expected
        distribution_config = heat_distribution_system.HeatDistributionConfig.preset_building_derived(
            "HeatDistributionSystem"
        ).resolve(
            SizingContext(
                conditioned_floor_area_in_m2=120.0,
                **facts,
            )
        )
        distribution = heat_distribution_system.HeatDistribution(
            config=distribution_config, my_simulation_parameters=simulation_parameters
        )
        assert distribution.emitter_law.emitter_design == expected

    @pytest.mark.base
    def test_the_design_flow_follows_the_spread_of_the_design_point(self) -> None:
        """Catches a design flow sized at the boiler's 15 K spread for radiators that a heat pump runs at 10 K.

        The twin's radiators sized to its house of 7,780.75 W carry 1.1 times its load in a 21 °C room at the design
        point's spread: 0.137 kg/s at 70/55 °C under a boiler, 0.205 kg/s at 55/45 °C under a heat pump.
        """
        flows_in_kg_per_second = {
            design_supply_class: heat_distribution_system.HeatDistributionControllerInformation(
                config=self.resolved(
                    heat_distribution_system.HeatDistributionSystemType.RADIATOR,
                    design_supply_class,
                    heating_load_in_watt=self.TWIN_HEATING_LOAD_IN_WATT,
                )
            ).water_mass_flow_rate_in_kg_per_second
            for design_supply_class in lt.DesignSupplyClass
        }
        assert flows_in_kg_per_second[lt.DesignSupplyClass.CONVENTIONAL] == pytest.approx(
            1.1 * self.TWIN_HEATING_LOAD_IN_WATT / (4180.0 * 15.0), rel=1e-12
        )
        assert flows_in_kg_per_second[lt.DesignSupplyClass.LOW_TEMPERATURE] == pytest.approx(
            1.1 * self.TWIN_HEATING_LOAD_IN_WATT / (4180.0 * 10.0), rel=1e-12
        )
        assert round(flows_in_kg_per_second[lt.DesignSupplyClass.CONVENTIONAL], 3) == 0.137
        assert round(flows_in_kg_per_second[lt.DesignSupplyClass.LOW_TEMPERATURE], 3) == 0.205


class TestEmitterSizing:
    """The emitters' rating as the controller sizes it, and the design flow and facts that follow from it."""

    @staticmethod
    def resolved(heating_load_in_watt: float) -> heat_distribution_system.HeatDistributionControllerConfig:
        """Return the controller's preset, resolved for a building of a heating load, with radiators."""
        config = heat_distribution_system.HeatDistributionControllerConfig.preset_building_derived(
            "HeatDistributionController"
        ).resolve(
            SizingContext(
                heating_load_in_watt=heating_load_in_watt,
                set_heating_temperature_in_celsius=20.0,
                generator_design_supply_class=lt.DesignSupplyClass.CONVENTIONAL,
            )
        )
        config.heating_system = heat_distribution_system.HeatDistributionSystemType.RADIATOR
        return config

    @pytest.mark.base
    def test_an_emitter_left_auto_is_sized_at_the_margin_times_the_load(self) -> None:
        """Catches emitters sized without the installer's margin, or a design flow that follows the load, not the rating."""
        config = self.resolved(6030.0)
        assert config.emitter_design_load_in_watt == pytest.approx(1.1 * 6030.0, rel=1e-15)
        information = heat_distribution_system.HeatDistributionControllerInformation(config=config)
        assert information.water_mass_flow_rate_in_kg_per_second == pytest.approx(
            1.1 * heat_distribution_system.HeatDistributionControllerInformation.water_mass_flow_rate_for(
                heating_load_in_watt=6030.0,
                emitter_design=heat_distribution_system.EmitterDesign.for_type_and_class(
                    heat_distribution_system.HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.CONVENTIONAL
                ),
            ),
            rel=1e-14,
        )

    @pytest.mark.base
    def test_a_written_rating_is_taken_as_it_is(self) -> None:
        """Catches a margin applied to a written rating, which would enlarge radiators kept from before a renovation."""
        config = heat_distribution_system.HeatDistributionControllerConfig.preset_building_derived(
            "HeatDistributionController"
        )
        config.emitter_design_load_in_watt = 16270.0
        resolved = config.resolve(
            SizingContext(
                heating_load_in_watt=6030.0,
                set_heating_temperature_in_celsius=20.0,
                generator_design_supply_class=lt.DesignSupplyClass.CONVENTIONAL,
            )
        )
        assert resolved.emitter_design_load_in_watt == 16270.0
        assert resolved.heating_load_of_building_in_watt == 6030.0
        facts = heat_distribution_system.HeatDistributionControllerConfig.sizing_facts(resolved, SizingContext())
        assert facts["emitter_design_load_in_watt"] == 16270.0
        assert facts["water_mass_flow_rate_in_kg_per_second"] == pytest.approx(16270.0 / (4180.0 * 7.0), rel=1e-14)

    @pytest.mark.base
    def test_a_heating_load_written_on_the_controller_sizes_the_emitters(self) -> None:
        """Catches a written heating load that the emitters' rating ignores in favour of the building's load."""
        config = heat_distribution_system.HeatDistributionControllerConfig.preset_building_derived(
            "HeatDistributionController"
        )
        config.heating_load_of_building_in_watt = 5000.0
        resolved = config.resolve(
            SizingContext(
                heating_load_in_watt=6030.0,
                set_heating_temperature_in_celsius=20.0,
                generator_design_supply_class=lt.DesignSupplyClass.CONVENTIONAL,
            )
        )
        assert resolved.emitter_design_load_in_watt == pytest.approx(1.1 * 5000.0, rel=1e-15)

    @pytest.mark.base
    def test_the_law_reads_as_the_margin_times_the_load_converted_from_the_room_to_20_celsius(self) -> None:
        """Catches a sizing law that describe would print differently from the one the controller applies."""
        assert heat_distribution_system.HeatDistributionControllerConfig.EMITTER_DESIGN_LOAD_LAW.describe() == (
            '1.1 * Self("heating_load_of_building_in_watt") * (ΔT_lm,n at 20 °C / ΔT_lm,n at '
            'Self("set_heating_temperature_in_celsius")) ** n of Self("heating_system") at its design '
            'point under Self("emitter_design_supply_class")'
        )

    @pytest.mark.base
    @pytest.mark.parametrize(("set_point_in_celsius", "expected_rating_in_watt"), [(20.0, 6633.000000000001), (22.0, 8329.26)])
    def test_new_floor_heating_is_rated_at_20_celsius_for_the_heat_it_gives_in_its_room(
        self, set_point_in_celsius: float, expected_rating_in_watt: float
    ) -> None:
        """Catches a rating not converted from the room to 20 °C, or converted the wrong way: smaller in a warmer room."""
        assert heat_distribution_system.HeatDistributionControllerConfig.emitter_design_load_for(
            heating_load_of_building_in_watt=6030.0,
            set_heating_temperature_in_celsius=set_point_in_celsius,
            heating_system=heat_distribution_system.HeatDistributionSystemType.FLOORHEATING,
            emitter_design_supply_class=lt.DesignSupplyClass.CONVENTIONAL,
        ) == pytest.approx(expected_rating_in_watt, abs=0.005)

    #: The set points of the design-day table, in °C: the EN 442 room and three warmer houses.
    SET_POINTS_IN_CELSIUS = [20.0, 21.0, 22.0, 24.0]

    @staticmethod
    def resolved_at(
        emitter: heat_distribution_system.HeatDistributionSystemType,
        set_point_in_celsius: float,
        emitter_design_load_in_watt: Optional[float] = None,
    ) -> heat_distribution_system.HeatDistributionControllerConfig:
        """Return the controller's preset for an emitter type in a house of 6,030 W at a set point, its rating AUTO or written."""
        config = heat_distribution_system.HeatDistributionControllerConfig.preset_building_derived("HeatDistributionController")
        config.heating_system = emitter
        config.set_heating_temperature_in_celsius = set_point_in_celsius
        if emitter_design_load_in_watt is not None:
            config.emitter_design_load_in_watt = emitter_design_load_in_watt
        return config.resolve(
            SizingContext(
                heating_load_in_watt=6030.0,
                set_heating_temperature_in_celsius=set_point_in_celsius,
                generator_design_supply_class=lt.DesignSupplyClass.CONVENTIONAL,
            )
        )

    @staticmethod
    def design_day_heat_in_watt(config: heat_distribution_system.HeatDistributionControllerConfig) -> float:
        """Return the heat the emitters give on the design day at the curve's supply and the design flow, in W.

        The supply is the heating curve's on the design day for the controller's emitters and set point; the flow is
        the controller's unrounded design flow, since the distribution system's configured flow is rounded to two
        decimals (``Size.WATER_MASS_FLOW_RATE_IN_KG_PER_SECOND.rounded(2)``) and would miss 1e-6 by that alone.
        """
        emitter_design = heat_distribution_system.EmitterDesign.for_type_and_class(config.heating_system, lt.DesignSupplyClass.CONVENTIONAL)
        set_point_in_celsius = concrete(config.set_heating_temperature_in_celsius)
        law = heat_distribution_system.EmitterLaw(
            emitter_design_load_in_watt=concrete(config.emitter_design_load_in_watt), emitter_design=emitter_design
        )
        supply_in_celsius = HeatingCurveController.design_day_supply_temperature_in_celsius(
            building_heating_load_in_watt=concrete(config.heating_load_of_building_in_watt),
            emitter_design_load_in_watt=concrete(config.emitter_design_load_in_watt),
            room_set_temperature_in_celsius=set_point_in_celsius,
            emitter_design=emitter_design,
        )
        flow_in_kg_per_second = heat_distribution_system.HeatDistributionControllerInformation(
            config=config
        ).water_mass_flow_rate_in_kg_per_second
        return heat_distribution_system.EmitterLaw.heat_in_watt(
            excess_temperature_in_kelvin=supply_in_celsius - set_point_in_celsius,
            heat_capacity_flow_in_watt_per_kelvin=flow_in_kg_per_second * 4180.0,
            coefficient_in_watt_per_kelvin_to_the_exponent=law.coefficient_in_watt_per_kelvin_to_the_exponent,
            exponent=emitter_design.exponent,
        )

    @pytest.mark.base
    @pytest.mark.parametrize("set_point_in_celsius", SET_POINTS_IN_CELSIUS)
    @pytest.mark.parametrize("emitter", list(heat_distribution_system.HeatDistributionSystemType))
    def test_a_new_emitter_gives_the_margin_times_the_load_on_the_design_day_at_every_set_point(
        self, emitter: heat_distribution_system.HeatDistributionSystemType, set_point_in_celsius: float
    ) -> None:
        """Catches new emitters that give less than 1.1 times the load in a room warmer than 20 °C (owner decision 2026-12-08).

        Rated at 20 °C alone, new floor heating gave 0.944 times the load on the design day of a 22 °C house; with the
        rating, the curve's scale and the design flow all taken in the house's own room it gives 1.1 times the load
        at the type's design supply and return, for every type and set point.
        """
        config = self.resolved_at(emitter, set_point_in_celsius)
        assert self.design_day_heat_in_watt(config) == pytest.approx(1.1 * 6030.0, abs=1e-6 * 6030.0)

    @pytest.mark.base
    @pytest.mark.parametrize("emitter", list(heat_distribution_system.HeatDistributionSystemType))
    def test_at_20_celsius_the_rating_and_the_flow_are_bit_identical_to_the_margin_times_the_load(
        self, emitter: heat_distribution_system.HeatDistributionSystemType
    ) -> None:
        """Catches a conversion that moves anything at 20 °C, where every twin and golden stands."""
        config = self.resolved_at(emitter, 20.0)
        emitter_design = heat_distribution_system.EmitterDesign.for_type_and_class(emitter, lt.DesignSupplyClass.CONVENTIONAL)
        assert config.emitter_design_load_in_watt == 6030.0 * heat_distribution_system.EmitterDesign.EMITTER_SIZING_MARGIN
        assert heat_distribution_system.HeatDistributionControllerInformation(
            config=config
        ).water_mass_flow_rate_in_kg_per_second == heat_distribution_system.HeatDistributionControllerInformation.water_mass_flow_rate_for(
            heating_load_in_watt=6030.0 * heat_distribution_system.EmitterDesign.EMITTER_SIZING_MARGIN, emitter_design=emitter_design
        )

    @pytest.mark.base
    @pytest.mark.parametrize("set_point_in_celsius", SET_POINTS_IN_CELSIUS)
    def test_a_written_rating_stays_as_stated_at_every_set_point(self, set_point_in_celsius: float) -> None:
        """Catches a written rating, an EN 442 catalogue value at 20 °C, converted or given a margin by the set point."""
        config = self.resolved_at(heat_distribution_system.HeatDistributionSystemType.RADIATOR, set_point_in_celsius, 16270.0)
        assert config.emitter_design_load_in_watt == 16270.0

    @pytest.mark.base
    def test_a_written_rating_in_a_22_celsius_house_gets_the_scale_and_flow_of_its_heat_in_that_room(self) -> None:
        """Catches kept radiators whose curve and flow are taken at 20 °C in a warmer house, which leaves it too cool.

        Radiators rated 16,270 W at 20 °C give 15,260 W at 70/55 °C in a 22 °C room: the curve scales by
        6030 / 15260 x 1.1 and the design flow carries 15,260 W at the 15 K spread.
        """
        config = self.resolved_at(heat_distribution_system.HeatDistributionSystemType.RADIATOR, 22.0, 16270.0)
        radiator = heat_distribution_system.EmitterDesign.for_type_and_class(
            heat_distribution_system.HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.CONVENTIONAL
        )
        heat_in_the_room_in_watt = 16270.0 * (radiator.log_mean_excess_in_kelvin(22.0) / radiator.log_mean_excess_in_kelvin(20.0)) ** 1.3
        assert heat_in_the_room_in_watt == pytest.approx(15260.3, abs=0.05)
        assert HeatingCurveController.emitter_load_scale(
            building_heating_load_in_watt=6030.0,
            emitter_design_load_in_watt=16270.0,
            room_set_temperature_in_celsius=22.0,
            emitter_design=radiator,
        ) == pytest.approx(6030.0 / heat_in_the_room_in_watt * 1.1, rel=1e-14)
        assert heat_distribution_system.HeatDistributionControllerInformation(
            config=config
        ).water_mass_flow_rate_in_kg_per_second == pytest.approx(heat_in_the_room_in_watt / (4180.0 * 15.0), rel=1e-14)


class TestEmitterKpis:
    """The heat-distribution KPIs of how well the supply and the emitters met the building's need."""

    @pytest.mark.base
    def test_hours_below_the_curve_count_only_heating_season_steps_well_below_it(self) -> None:
        """Catches a count that includes steps within the 2 K band, steps outside the heating season, or other units."""
        import numpy as np  # pylint: disable=import-outside-toplevel  # only this test needs arrays

        hours = heat_distribution_system.HeatDistribution.hours_of_supply_below_the_curve(
            supply_temperatures_in_celsius=np.array([40.0, 40.0, 40.0, 40.0, 41.5, 40.0, 30.0]),
            curve_supply_temperatures_in_celsius=np.array([43.0, 43.0, 43.0, 43.0, 43.0, 42.0, 43.0]),
            is_heating_season=np.array([True, True, True, True, True, True, False]),
            seconds_per_timestep=900,
        )
        assert hours == 1.0

    @staticmethod
    def run_outputs(*, with_curve: bool) -> List[cp.ComponentOutput]:
        """Return the outputs of a run of a heat distribution system and, optionally, its building's heating curve.

        Args:
            with_curve: Whether the building has a heating curve, which publishes the heating season and the set supply.

        Returns:
            The outputs, in the order of the result columns of :meth:`run_results`.
        """
        hds = heat_distribution_system.HeatDistribution
        outputs = [
            cp.ComponentOutput("HDS", hds.WaterTemperatureInlet, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, component_id=ComponentID("HDS")),
            cp.ComponentOutput("HDS", hds.EmitterShortfallInWatt, lt.LoadTypes.HEATING, lt.Units.WATT, component_id=ComponentID("HDS")),
        ]
        if with_curve:
            outputs += [
                cp.ComponentOutput("Curve", HeatingCurveController.HeatingSeason, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Curve")),
                cp.ComponentOutput(
                    "Curve",
                    HeatingCurveController.SpaceHeatingSupplyTemperatureSetInCelsius,
                    lt.LoadTypes.TEMPERATURE,
                    lt.Units.CELSIUS,
                    component_id=ComponentID("Curve"),
                ),
            ]
        return outputs

    @staticmethod
    def run_results() -> pd.DataFrame:
        """Return five quarter-hour steps, the last outside the heating season, against a curve of 40 °C.

        The supply is 37.5, 38.5, 40, 30 and 30 °C, so the first and the fourth step lie more than 2 K below the curve
        in the season; the emitters fall short by 100 W in the second step and 200 W in the fourth.
        """
        return pd.DataFrame(
            {0: [37.5, 38.5, 40.0, 30.0, 30.0], 1: [0.0, 100.0, 0.0, 200.0, 0.0], 2: [1.0, 1.0, 1.0, 1.0, 0.0], 3: [40.0] * 5}
        )

    @classmethod
    def emitter_kpis(cls, *, with_curve: bool) -> Dict[str, Tuple[str, Optional[float]]]:
        """Return the emitter KPIs of :meth:`run_results`, by name, from a stand-in heat distribution system.

        Args:
            with_curve: Whether the building has a heating curve.

        Returns:
            The unit and the value of every entry, by name.
        """
        results = cls.run_results()
        stand_in = SimpleNamespace(
            component_id=ComponentID("HDS"),
            component_name="HDS",
            my_simulation_parameters=SimpleNamespace(seconds_per_timestep=900),
            SUPPLY_BELOW_CURVE_TOLERANCE_IN_KELVIN=heat_distribution_system.HeatDistribution.SUPPLY_BELOW_CURVE_TOLERANCE_IN_KELVIN,
            SUPPLY_BELOW_CURVE_HOURS_KPI=heat_distribution_system.HeatDistribution.SUPPLY_BELOW_CURVE_HOURS_KPI,
            EMITTER_SHORTFALL_HOURS_KPI=heat_distribution_system.HeatDistribution.EMITTER_SHORTFALL_HOURS_KPI,
            EMITTER_SHORTFALL_ENERGY_KPI=heat_distribution_system.HeatDistribution.EMITTER_SHORTFALL_ENERGY_KPI,
            hours_of_supply_below_the_curve=heat_distribution_system.HeatDistribution.hours_of_supply_below_the_curve,
        )
        entries = heat_distribution_system.HeatDistribution.emitter_kpi_entries(
            stand_in,
            all_outputs=cls.run_outputs(with_curve=with_curve),
            postprocessing_results=results if with_curve else results.iloc[:, :2],
            supply_temperatures_in_celsius=results[0],
            emitter_shortfall_in_watt=results[1],
        )
        return {entry.name: (entry.unit, entry.value) for entry in entries}

    @pytest.mark.base
    def test_the_heat_distribution_publishes_its_hours_below_the_curve_and_its_emitter_shortfall(self) -> None:
        """Catches a KPI read from the wrong column, the curve's season ignored, or the shortfall's energy in other units.

        Two of the four heating-season steps lie more than 2 K below the curve, 0.5 h; the emitters fall short in two
        steps, 0.5 h, by 100 W and 200 W for a quarter hour each, 0.075 kWh.
        """
        assert self.emitter_kpis(with_curve=True) == {
            "Hours of heat distribution supply more than 2.0 K below the heating curve in the heating season": ("h", pytest.approx(0.5)),
            "Hours of emitter heat below the building's ideal heating demand": ("h", pytest.approx(0.5)),
            "Energy of emitter heat below the building's ideal heating demand": ("kWh", pytest.approx(0.075)),
        }

    @pytest.mark.base
    def test_without_a_heating_curve_only_the_emitter_shortfall_is_published(self) -> None:
        """Catches an hours-below-the-curve KPI invented for a building without a heating curve to judge the supply by."""
        assert set(self.emitter_kpis(with_curve=False)) == {
            "Hours of emitter heat below the building's ideal heating demand",
            "Energy of emitter heat below the building's ideal heating demand",
        }
