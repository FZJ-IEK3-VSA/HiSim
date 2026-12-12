"""The heat pump's sourced capacity law, Carnot-efficiency COP and Carnot-efficiency EER (bead fpqz.5).

The COP of heating is ``eta * T_out[K] / (max(T_out - T_source, 12 K) + d)``, fitted per source type to the
certificate population (spec ``roadmap/heat_pump_model_rework_spec.md``, §3.1). The full-load capacity is the rated
power times a linear law in the source and the outlet temperature, fitted by ``scripts/fit_heat_pump_laws.py`` to
the data in ``scripts/heat_pump_laws/``. Cooling's EER is a Carnot-efficiency law fitted to the cooling population.
The tests show the COP fit and its guard, the capacity law's rating point, monotony and agreement with the
certificates at the bivalent point, the EER fit's points, and that a calibrated air/water unit meets a real
certificate at A-7/W52 and A7/W55 where the former COP plane missed by -34 % and +31 %.
"""

from typing import Any, Optional

import pytest

from hisim.components.more_advanced_heat_pump.heat_pump import (
    CompressorControl,
    MoreAdvancedHeatPumpHPLib,
    MoreAdvancedHeatPumpHPLibConfig,
)
from hisim.components.more_advanced_heat_pump.carnot_cop import (
    CarnotCopHeatPump,
    CarnotEfficiencyCop,
    CarnotEfficiencyEer,
    HeatSourceType,
    RelativeCapacityLaw,
)
from hisim.components.more_advanced_heat_pump.heat_pump_operation import CompressorResult, HeatPumpStepConditions, HeatPumpRunTimers
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base


def machine(group_id: int = 1, thermal_power_in_watt: float = 8000.0) -> CarnotCopHeatPump:
    """Return the pooled machine of a group, rated at A-7/W52 (air) or B0/W52 (brine).

    Args:
        group_id: The device group, 1 air/water or 2 brine/water.
        thermal_power_in_watt: The rated thermal power at the rating point, in W.

    Returns:
        The machine, at its 5 K rated lift.
    """
    return CarnotCopHeatPump(
        group_id=group_id,
        rated_thermal_power_in_watt=thermal_power_in_watt,
        rating_source_temperature_in_celsius=-7.0 if group_id == 1 else 0.0,
        rating_outlet_temperature_in_celsius=52.0,
    )


class TestTheLaw:
    """The COP law itself: its fit, its guard and the source type of each device group."""

    #: Per source type and rating point: the outdoor and outlet temperature in °C, the median certified COP of the
    #: Keymark units and the fit's mean absolute relative error at that point. Air: 1,743 units, brine: 176 units
    #: (brine at 0 °C), from the raw Keymark exports as prepared in hisim-x2mu. The errors are the ``carnot_raw``
    #: column of ``2026-10-21-heat-pump-keymark-benchmark/keymark_eval/summary.txt`` in the git tag
    #: ``measurements/heat-pump-model-rework``; the COP fit script and the prepared data set were not kept.
    KEYMARK_POINTS = [
        (HeatSourceType.AIR, -7, 34, 2.970, 0.082),
        (HeatSourceType.AIR, 2, 30, 4.500, 0.082),
        (HeatSourceType.AIR, 7, 27, 6.160, 0.110),
        (HeatSourceType.AIR, 12, 24, 7.920, 0.129),
        (HeatSourceType.AIR, -7, 52, 2.120, 0.116),
        (HeatSourceType.AIR, 2, 42, 3.320, 0.062),
        (HeatSourceType.AIR, 7, 36, 4.560, 0.096),
        (HeatSourceType.AIR, 12, 30, 6.230, 0.092),
        (HeatSourceType.AIR, 7, 35, 4.740, 0.098),
        (HeatSourceType.AIR, 7, 55, 2.890, 0.074),
        (HeatSourceType.BRINE, -7, 34, 4.700, 0.108),
        (HeatSourceType.BRINE, 2, 30, 5.225, 0.131),
        (HeatSourceType.BRINE, 7, 27, 5.550, 0.123),
        (HeatSourceType.BRINE, 12, 24, 5.755, 0.136),
        (HeatSourceType.BRINE, -7, 52, 3.220, 0.094),
        (HeatSourceType.BRINE, 2, 42, 3.900, 0.121),
        (HeatSourceType.BRINE, 7, 36, 4.410, 0.135),
        (HeatSourceType.BRINE, 12, 30, 4.660, 0.153),
        (HeatSourceType.BRINE, 7, 35, 4.660, 0.096),
        (HeatSourceType.BRINE, 7, 55, 3.015, 0.103),
    ]

    @pytest.mark.parametrize(("source_type", "outdoor", "outlet", "certified", "scatter"), KEYMARK_POINTS)
    def test_the_law_meets_the_keymark_median_within_the_fits_scatter(
        self, source_type: HeatSourceType, outdoor: float, outlet: float, certified: float, scatter: float
    ) -> None:
        """Catches a wrong eta, d or temperature scale: the law would leave the population's middle at some point.

        A brine unit is rated with brine at 0 °C at every outdoor temperature, so its source is 0 °C.
        """
        source = outdoor if source_type is HeatSourceType.AIR else 0.0
        cop = CarnotEfficiencyCop.cop(source_type, source, outlet)
        assert abs(cop / certified - 1.0) <= scatter

    def test_the_documented_examples(self) -> None:
        """A-7/W52 air 2.31, A7/W35 air 4.28, B0/W35 brine 4.43, as the docstrings state."""
        assert CarnotEfficiencyCop.cop(HeatSourceType.AIR, -7.0, 52.0) == pytest.approx(2.311, abs=1e-3)
        assert CarnotEfficiencyCop.cop(HeatSourceType.AIR, 7.0, 35.0) == pytest.approx(4.283, abs=1e-3)
        assert CarnotEfficiencyCop.cop(HeatSourceType.BRINE, 0.0, 35.0) == pytest.approx(4.431, abs=1e-3)

    @pytest.mark.parametrize("source_in_celsius", [13.0, 20.0, 25.0, 30.0, 40.0])
    def test_below_the_minimal_lift_the_law_holds_its_value_at_12_kelvin(self, source_in_celsius: float) -> None:
        """Catches the guard missing: at a 5 K lift the law would give 15.4, at a source above the outlet a negative COP.

        For a 25 °C outlet every source from 13 °C up gives the law at a 12 K lift, 0.451 * 298.15 / 16.45 = 8.17.
        """
        cop = CarnotEfficiencyCop.cop(HeatSourceType.AIR, source_in_celsius, 25.0)
        assert cop == pytest.approx(0.451 * 298.15 / (12.0 + 4.45))

    def test_the_guard_is_continuous_and_leaves_larger_lifts_alone(self) -> None:
        """Catches a guard that cuts in above 12 K or jumps at it."""
        at_floor = CarnotEfficiencyCop.cop(HeatSourceType.AIR, 13.0, 25.0)
        just_above = CarnotEfficiencyCop.cop(HeatSourceType.AIR, 12.99, 25.0)
        assert just_above == pytest.approx(0.451 * 298.15 / (12.01 + 4.45))
        assert 0.0 < at_floor - just_above < 0.01

    @pytest.mark.parametrize(
        ("group", "source_type"),
        [
            (1, HeatSourceType.AIR),
            (4, HeatSourceType.AIR),
            (2, HeatSourceType.BRINE),
            (5, HeatSourceType.BRINE),
            (3, HeatSourceType.BRINE),
            (6, HeatSourceType.BRINE),
        ],
    )
    def test_each_device_group_takes_its_source_types_parameters(self, group: int, source_type: HeatSourceType) -> None:
        """Air groups take the air fit; brine and water groups the brine fit (no water/water data exist)."""
        assert CarnotEfficiencyCop.source_type_of(group) is source_type

    def test_a_group_the_law_does_not_define_is_refused(self) -> None:
        """Catches an unknown group silently getting some parameters."""
        with pytest.raises(ValueError, match="group is 1 to 6"):
            CarnotEfficiencyCop.source_type_of(7)


class TestCapacityLaw:
    """The sourced capacity law: its rating point, its monotony and the certificate checks of spec §5 row d."""

    #: The certificate-derived median capacity at the bivalent point A-7/W35 relative to the A-7/W52 rating:
    #: the former capacity surface gave 13.2 kW of an 8 kW machine, +49 % above the certificates (spec §1).
    CERTIFICATE_RELATIVE_CAPACITY_AT_BIVALENT_POINT = 13200.0 / 1.49 / 8000.0

    #: The fit's stated largest relative error at the W35 datasheet points (A-7, A2 and A7), from
    #: ``scripts/fit_heat_pump_laws.py``: the air source slope is a median over seven citable datasheet pairs.
    DATASHEET_FIT_ERROR = 0.12

    @pytest.mark.parametrize("source_type", [HeatSourceType.AIR, HeatSourceType.BRINE])
    def test_the_rating_point_is_exactly_rated_capacity(self, source_type: HeatSourceType) -> None:
        """Catches a law that does not size the machine to the building's heating load at its design point."""
        assert RelativeCapacityLaw.relative_capacity(
            source_type,
            source_temperature_in_celsius=-7.0,
            outlet_temperature_in_celsius=52.0,
            rating_source_temperature_in_celsius=-7.0,
            rating_outlet_temperature_in_celsius=52.0,
        ) == pytest.approx(1.0)

    @pytest.mark.parametrize("source_type", [HeatSourceType.AIR, HeatSourceType.BRINE])
    def test_capacity_rises_with_the_source_temperature(self, source_type: HeatSourceType) -> None:
        """Catches the inverted capacity surface coming back: cold air used to give more heat than warm air."""
        cold = RelativeCapacityLaw.relative_capacity(
            source_type,
            source_temperature_in_celsius=-7.0,
            outlet_temperature_in_celsius=35.0,
            rating_source_temperature_in_celsius=-7.0,
            rating_outlet_temperature_in_celsius=52.0,
        )
        mild = RelativeCapacityLaw.relative_capacity(
            source_type,
            source_temperature_in_celsius=7.0,
            outlet_temperature_in_celsius=35.0,
            rating_source_temperature_in_celsius=-7.0,
            rating_outlet_temperature_in_celsius=52.0,
        )
        assert mild > cold > 0.0

    @pytest.mark.parametrize("source_type", [HeatSourceType.AIR, HeatSourceType.BRINE])
    def test_capacity_falls_weakly_with_the_outlet_temperature(self, source_type: HeatSourceType) -> None:
        """Catches an outlet slope of the wrong sign or a strong one: real units lose only a few percent to W55."""
        low = RelativeCapacityLaw.relative_capacity(
            source_type,
            source_temperature_in_celsius=-7.0,
            outlet_temperature_in_celsius=35.0,
            rating_source_temperature_in_celsius=-7.0,
            rating_outlet_temperature_in_celsius=52.0,
        )
        high = RelativeCapacityLaw.relative_capacity(
            source_type,
            source_temperature_in_celsius=-7.0,
            outlet_temperature_in_celsius=55.0,
            rating_source_temperature_in_celsius=-7.0,
            rating_outlet_temperature_in_celsius=52.0,
        )
        assert 0.0 < high < low
        assert low / high < 1.15

    def test_the_bivalent_point_is_within_ten_percent_of_the_certificates(self) -> None:
        """Catches the +49 % excess of the former surface at A-7/W35, which decided when the rod ran."""
        relative = RelativeCapacityLaw.relative_capacity(
            HeatSourceType.AIR,
            source_temperature_in_celsius=-7.0,
            outlet_temperature_in_celsius=35.0,
            rating_source_temperature_in_celsius=-7.0,
            rating_outlet_temperature_in_celsius=52.0,
        )
        assert abs(relative / self.CERTIFICATE_RELATIVE_CAPACITY_AT_BIVALENT_POINT - 1.0) <= 0.10

    @pytest.mark.parametrize(
        ("source_temperature_in_celsius", "certified_kilowatt"),
        [(-7.0, 6.47), (2.0, 6.79), (7.0, 8.00)],
    )
    def test_a_vitocal_like_unit_at_w35_within_the_fits_error(
        self, source_temperature_in_celsius: float, certified_kilowatt: float
    ) -> None:
        """Catches a source slope that misses the W35 certificate points quoted in the rework spec §1."""
        relative = RelativeCapacityLaw.relative_capacity(
            HeatSourceType.AIR,
            source_temperature_in_celsius=source_temperature_in_celsius,
            outlet_temperature_in_celsius=35.0,
            rating_source_temperature_in_celsius=-7.0,
            rating_outlet_temperature_in_celsius=52.0,
        )
        at_rating = RelativeCapacityLaw.relative_capacity(
            HeatSourceType.AIR,
            source_temperature_in_celsius=7.0,
            outlet_temperature_in_celsius=35.0,
            rating_source_temperature_in_celsius=-7.0,
            rating_outlet_temperature_in_celsius=52.0,
        )
        modelled_kilowatt = 8.0 * relative / at_rating
        assert abs(modelled_kilowatt / certified_kilowatt - 1.0) <= self.DATASHEET_FIT_ERROR

    def test_water_water_takes_brines_capacity_law(self) -> None:
        """Catches a water/water machine silently getting the air coefficients (decision 10)."""
        assert CarnotEfficiencyCop.source_type_of(3) is HeatSourceType.BRINE

    def test_a_named_manufacturer_model_is_refused_by_name(self) -> None:
        """Catches a named model silently falling back to the pooled unit (decision 11).

        The pooled laws replaced every named model's curves, so a configuration that still names one must say so
        instead of quietly running the average machine.
        """
        with pytest.raises(ValueError, match="no longer supported"):
            MoreAdvancedHeatPumpHPLib.compressor_of(
                model="Viessmann Vitocal 250-A",
                group_id=1,
                heating_reference_temperature_in_celsius=-10.0,
                flow_temperature_in_celsius=35.0,
                rated_thermal_power_in_watt=9000.0,
            )

    def test_the_pooled_machine_builds_at_minus_ten(self) -> None:
        """Catches a rating floor coming back: the capacity law rates a Dutch -10 °C machine like any other."""
        compressor = MoreAdvancedHeatPumpHPLib.compressor_of(
            model="Generic",
            group_id=1,
            heating_reference_temperature_in_celsius=-10.0,
            flow_temperature_in_celsius=35.0,
            rated_thermal_power_in_watt=9000.0,
        )
        answer = compressor.simulate(t_in_primary=-10.0, t_in_secondary=30.0, t_amb=-10.0, mode=1)
        assert answer["P_th"] == pytest.approx(9000.0)
        assert compressor.maximal_outlet_temperature_in_celsius(-10.0, -10.0) == pytest.approx(75.0)


class TestTheMachine:
    """The compressor's answer: the capacity law, the COP law, the EER law and the rated water flow."""

    def test_the_capacity_and_electricity_follow_the_laws(self) -> None:
        """At A2/W30 the machine gives the law's capacity and COP, and draws the capacity over the COP."""
        heat_pump = machine()
        answer = heat_pump.simulate(t_in_primary=2.0, t_in_secondary=25.0, t_amb=2.0, mode=1)
        relative = RelativeCapacityLaw.relative_capacity(
            HeatSourceType.AIR,
            source_temperature_in_celsius=2.0,
            outlet_temperature_in_celsius=30.0,
            rating_source_temperature_in_celsius=-7.0,
            rating_outlet_temperature_in_celsius=52.0,
        )
        cop = CarnotEfficiencyCop.cop(HeatSourceType.AIR, 2.0, 30.0)
        assert answer["T_out"] == pytest.approx(30.0)
        assert answer["P_th"] == pytest.approx(8000.0 * relative)
        assert answer["COP"] == pytest.approx(cop)
        assert answer["COP"] == pytest.approx(4.21, abs=0.01)
        assert answer["P_el"] == pytest.approx(answer["P_th"] / answer["COP"])
        assert answer["m_dot"] == pytest.approx(heat_pump.nominal_mass_flow_in_kg_per_second)

    @pytest.mark.parametrize(("outdoor", "outlet"), [(-7.0, 65.0), (0.0, 70.0), (-15.0, 75.0)])
    def test_the_compressor_runs_on_above_the_former_rod_switch(self, outdoor: float, outlet: float) -> None:
        """Catches a COP-1 rod switch coming back: real units keep a COP above 1.6 at a hot outlet."""
        heat_pump = machine()
        answer = heat_pump.simulate(t_in_primary=outdoor, t_in_secondary=outlet - 5.0, t_amb=outdoor, mode=1)
        assert answer["COP"] == pytest.approx(CarnotEfficiencyCop.cop(HeatSourceType.AIR, outdoor, outlet))
        assert answer["COP"] > 1.6
        assert answer["P_el"] < answer["P_th"]

    def test_the_capacity_is_continuous_across_outlets(self) -> None:
        """Catches the 3.3 kW jump of the former rod switch (0 °C, returns 64.0 to 64.1 °C) coming back."""
        heat_pump = machine()
        below = heat_pump.simulate(t_in_primary=0.0, t_in_secondary=64.0, t_amb=0.0, mode=1)
        above = heat_pump.simulate(t_in_primary=0.0, t_in_secondary=64.1, t_amb=0.0, mode=1)
        assert below["P_th"] > 0.0
        assert abs(above["P_th"] - below["P_th"]) < 50.0

    def test_the_minimum_output_is_no_property_of_the_compressors_capacity(self) -> None:
        """Catches a minimum output raising the compressor's capacity, as the former library did."""
        heat_pump = machine(thermal_power_in_watt=2000.0)
        plain = heat_pump.simulate(t_in_primary=7.0, t_in_secondary=22.0, t_amb=7.0, mode=1)
        with_minimum = heat_pump.simulate(t_in_primary=7.0, t_in_secondary=22.0, t_amb=7.0, mode=1, p_th_min=1800.0)
        assert with_minimum == plain
        assert plain["P_th"] > 1800.0

    def test_the_maximal_outlet_is_the_machines_own_limit_at_minus_ten(self) -> None:
        """Catches a rating at -10 °C being refused: the capacity law has no such limit."""
        heat_pump = machine()
        assert heat_pump.maximal_outlet_temperature_in_celsius(-10.0, -10.0) == pytest.approx(75.0)
        assert heat_pump.maximal_outlet_temperature_in_celsius(7.0, 20.0) == pytest.approx(75.0)

    @pytest.mark.parametrize(
        ("outdoor", "outlet", "certified"),
        [(27.0, 7.0, 5.244), (27.0, 18.0, 5.819), (35.0, 7.0, 3.278), (35.0, 18.0, 3.968)],
    )
    def test_the_eer_law_meets_the_cooling_population_within_its_fit_error(
        self, outdoor: float, outlet: float, certified: float
    ) -> None:
        """Catches a wrong eta or d: the Carnot EER would leave the cooling population's middle at a rating point."""
        eer = CarnotEfficiencyEer.eer(outdoor_temperature_in_celsius=outdoor, outlet_temperature_in_celsius=outlet)
        assert abs(eer / certified - 1.0) <= 0.23

    def test_the_cooling_answer_closes_its_balance_at_the_carnot_eer(self) -> None:
        """Catches a cooling answer whose heat, electricity and flow do not belong to one operating point."""
        heat_pump = machine()
        answer = heat_pump.simulate(t_in_primary=30.0, t_in_secondary=22.0, t_amb=30.0, mode=2)
        eer = CarnotEfficiencyEer.eer(outdoor_temperature_in_celsius=30.0, outlet_temperature_in_celsius=17.0)
        assert answer["T_out"] == pytest.approx(17.0)
        assert answer["EER"] == pytest.approx(eer)
        assert answer["P_th"] == pytest.approx(-8000.0)
        assert answer["P_el"] == pytest.approx(-answer["P_th"] / answer["EER"])
        assert answer["m_dot"] == pytest.approx(heat_pump.nominal_mass_flow_in_kg_per_second)


def heat_pump_component(
    scop_w35: Optional[float] = None, scop_w55: Optional[float] = None, with_hot_water: bool = False
) -> MoreAdvancedHeatPumpHPLib:
    """Return an 8 kW air/water heat pump on a one-day simulation, with an optional SCOP pair and hot water.

    Args:
        scop_w35: The stated W35 SCOP, or None.
        scop_w55: The stated W55 SCOP, or None.
        with_hot_water: Whether the heat pump also heats hot water.

    Returns:
        The heat pump.
    """
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
    config.set_thermal_output_power_in_watt = 8000.0
    config.heating_rod_rated_electrical_power_in_watt = 8000.0
    config.compressor_control = CompressorControl.INVERTER
    config.minimum_thermal_output_power_in_watt = 1800.0
    config.massflow_nominal_secondary_side_in_kg_per_s = 0.333
    config.heating_reference_temperature_in_celsius = -7.0
    config.standardized_scop_en14825_w35 = scop_w35
    config.standardized_scop_en14825_w55 = scop_w55
    config.with_domestic_hot_water_preparation = with_hot_water
    return MoreAdvancedHeatPumpHPLib(SimulationParameters.one_day_only(2021, 900), config)


def heating_answer(heat_pump: MoreAdvancedHeatPumpHPLib, outdoor: float, outlet: float) -> CompressorResult:
    """Return the compressor's calibrated heating answer at an outdoor temperature and an outlet.

    Args:
        heat_pump: The heat pump.
        outdoor: The outdoor (and source) temperature, in °C.
        outlet: The outlet temperature, in °C.

    Returns:
        The answer.
    """
    conditions = HeatPumpStepConditions(
        source_temperature_in_celsius=outdoor,
        ambient_temperature_in_celsius=outdoor,
        space_heating_return_temperature_in_celsius=outlet - 5.0,
        hot_water_return_temperature_in_celsius=0.0,
        space_heating_set_temperature_in_celsius=outlet,
        hot_water_supply_set_temperature_in_celsius=None,
    )
    return heat_pump.compressor_result(conditions, outlet_temperature_in_celsius=outlet, mode=1)


class TestACertifiedUnit:
    """A real air/water unit's certificate against the calibrated pooled machine.

    Viessmann Vitocal 250-A AWO-E-AC 251.A10, Keymark certificate data: SCOP W35 4.99, W55 3.91; EN 14825 COP at
    A-7/W52 2.5, EN 14511 COP at A7/W55 2.97. The former generic COP plane calibrated to the same SCOPs gave
    1.66 (-34 %) and 3.89 (+31 %); the Carnot-efficiency law gives 2.76 (+10 %) and 3.37 (+13 %).
    """

    #: The unit's stated SCOPs, W35 and W55.
    STATED_SCOPS = (4.99, 3.91)

    @pytest.mark.parametrize(("outdoor", "outlet", "certified"), [(-7.0, 52.0, 2.5), (7.0, 55.0, 2.97)])
    def test_the_calibrated_machine_meets_the_certificate_within_15_percent(
        self, outdoor: float, outlet: float, certified: float
    ) -> None:
        """Catches the outdoor-dependent error of the former COP plane coming back: -34 % and +31 %."""
        heat_pump = heat_pump_component(*self.STATED_SCOPS)
        answer = heating_answer(heat_pump, outdoor, outlet)
        assert abs(answer.cop / certified - 1.0) <= 0.15


class TestHotWater:
    """Hot water runs on the same curve and the same nominal flow as space heating."""

    @pytest.mark.parametrize("scops", [(None, None), (4.99, 3.91)])
    def test_hot_water_and_space_heating_share_the_cop_at_one_outlet(self, scops: Any) -> None:
        """Catches a separate hot-water model: at A7/W55 both circuits get the same (calibrated) COP."""
        heat_pump = heat_pump_component(*scops, with_hot_water=True)
        answer = heating_answer(heat_pump, 7.0, 55.0)
        assert answer.cop == pytest.approx(CarnotEfficiencyCop.cop(HeatSourceType.AIR, 7.0, 55.0) * heat_pump.scop_calibration.factor(55.0))

    def test_hot_water_charges_on_the_sized_nominal_flow(self) -> None:
        """Catches a hot-water charge on the former library's own flow instead of the machine's nominal flow."""
        heat_pump = heat_pump_component(with_hot_water=True)
        conditions = HeatPumpStepConditions(
            source_temperature_in_celsius=7.0,
            ambient_temperature_in_celsius=7.0,
            space_heating_return_temperature_in_celsius=30.0,
            hot_water_return_temperature_in_celsius=45.0,
            space_heating_set_temperature_in_celsius=35.0,
            hot_water_supply_set_temperature_in_celsius=55.0,
        )
        timers = HeatPumpRunTimers(time_on_heating_in_seconds=3600, time_on_cooling_in_seconds=0, time_off_in_seconds=0)
        operation = heat_pump.hot_water(conditions, timers, part_load_ratio=0.4)
        assert operation.mass_flow_hot_water_in_kg_per_second == pytest.approx(0.4 * heat_pump.m_dot_ref)
        assert operation.outlet_temperature_hot_water_in_celsius <= 55.0
