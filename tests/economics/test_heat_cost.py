"""Heat-only levelized cost of heat (LCOH) from declared energy ports (hisim-lcoh-heat-costs-only-9f07).

Verifies owner decisions of 2026-11-13 (heat costs only), 2026-11-25 (D1–D3 of
``roadmap/economics_on_energy_ports_spec.md``: port-derived heat subjects, carrier heat shares, multi-output
useful-output split, completeness rule, staged union) and 2026-12-26 (Option B: net electricity cost after PV
self-consumption and electricity standing charge allocated proportionally by ``heating_kWh / total_electricity_kWh``).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.port_energies import LoopTag, MeterEnergy, PeerKind, PortEnergies, PortEnergy
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics import bridge
from hisim.economics.calculators.heat_cost import HeatCostAttribution, HeatCostBasis
from hisim.economics.carriers import EnergyCarrier, revenue_subject
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import BillingDeterminants
from hisim.economics.parameters import EconomicParameters, StatedEnergyPrice
from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode
from hisim.economics.serialization import result_from_json
from hisim.economics.staged import Stage, StagedEvaluator
from hisim.economics.staged_exchanges import ExchangedSubjects
from hisim.economics.timeline import CashFlowEntry, CashFlowTimeline, CostCategory, SubjectKind
from hisim.loadtypes import ComponentType, EnergyBalanceCarrier, EnergyRole, Units

pytestmark = pytest.mark.base


def _port(
    subject: str,
    role: EnergyRole,
    carrier: EnergyBalanceCarrier,
    kwh: float,
    *,
    port: str = "port",
    peer: str = "peer",
    peer_kind: PeerKind = PeerKind.METER,
    steps: np.ndarray | None = None,
) -> PortEnergy:
    """Build a synthetic ``PortEnergy`` with optional per-step kWh series."""
    return PortEnergy(
        subject=subject,
        port=port,
        role=role,
        carrier=carrier,
        environment=None,
        peer=peer,
        peer_kind=peer_kind,
        energy_of_simulated_period_in_kwh=kwh,
        energy_per_step_in_kwh=steps,
    )


def _gas_boiler_ports(gas_kwh: float = 12000.0, appliance_kwh: float = 3000.0, pv_kwh: float = 0.0) -> PortEnergies:
    """A gas-boiler house with appliances and optional PV."""
    ports = [
        _port("GasBoiler", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 10000.0, peer="Building", peer_kind=PeerKind.COMPONENT),
        _port("GasBoiler", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.NATURAL_GAS, gas_kwh, peer="GasMeter"),
        _port("Occupancy", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, appliance_kwh, peer="ElectricityMeter"),
    ]
    if pv_kwh > 0.0:
        ports.append(_port("PVSystem", EnergyRole.PRODUCTION, EnergyBalanceCarrier.ELECTRICITY, pv_kwh, peer="ElectricityMeter"))
    return PortEnergies(ports=tuple(ports))


def _heat_pump_ports(
    hp_elec_kwh: float = 4000.0,
    appliance_kwh: float = 2000.0,
    pv_kwh: float = 0.0,
    ev_kwh: float = 0.0,
    battery_charge_kwh: float = 0.0,
    battery_discharge_kwh: float = 0.0,
) -> PortEnergies:
    """A heat-pump house with appliances and optional PV, EV battery and home battery."""
    ports = [
        _port("HeatPump", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 12000.0, peer="Building", peer_kind=PeerKind.COMPONENT),
        _port("HeatPump", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, hp_elec_kwh, peer="ElectricityMeter"),
        _port("Occupancy", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, appliance_kwh, peer="ElectricityMeter"),
    ]
    if pv_kwh > 0.0:
        ports.append(_port("PVSystem", EnergyRole.PRODUCTION, EnergyBalanceCarrier.ELECTRICITY, pv_kwh, peer="ElectricityMeter"))
    if ev_kwh > 0.0:
        ports.append(_port("CarBattery", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, ev_kwh, peer="ElectricityMeter"))
        ports.append(
            _port("CarBattery", EnergyRole.PRODUCTION, EnergyBalanceCarrier.VEHICLE_ELECTRICITY, 0.9 * ev_kwh, peer="Car", peer_kind=PeerKind.COMPONENT)
        )
    if battery_charge_kwh > 0.0:
        ports.append(_port("Battery", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, battery_charge_kwh, port="Charge", peer="ElectricityMeter"))
        ports.append(_port("Battery", EnergyRole.PRODUCTION, EnergyBalanceCarrier.ELECTRICITY, battery_discharge_kwh, port="Discharge", peer="ElectricityMeter"))
    return PortEnergies(ports=tuple(ports))


class TestCarrierMappingAndHeatSubjects:
    """Every metered balance carrier maps to its timeline subject, and heat subjects come only from ports/loops."""

    def test_every_metered_carrier_has_a_timeline_subject(self):
        """Catches a new metered carrier added to ``EnergyPort.METERED_CARRIERS`` without a heat-cost mapping."""
        assert set(HeatCostAttribution.CARRIER_TIMELINE_SUBJECT) == EnergyPort.METERED_CARRIERS
        assert HeatCostAttribution.CARRIER_TIMELINE_SUBJECT[EnergyBalanceCarrier.DISTRICT_HEAT] == EnergyCarrier.DISTRICT_HEATING.value

    def test_heat_subjects_cover_generators_storages_emitters_solar_and_idle_devices(self):
        """Production, storage change and fluid-loop tags identify heat subjects; building, PV and cooling-only stay out."""
        record = PortEnergies(
            ports=(
                _port("IdleHP", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 0.0),
                _port("DHWTank", EnergyRole.STORED_CHANGE, EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT, 5.0),
                _port("DistrictHeat", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.DISTRICT_HEAT, 9000.0),
                _port("SolarThermal", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, 80.0),
                _port("ElectricHeater", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 1000.0),
                _port("ElectricHeater", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, 1000.0),
                _port("Building", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 10000.0),
                _port("PVSystem", EnergyRole.PRODUCTION, EnergyBalanceCarrier.ELECTRICITY, 5000.0),
                _port("SimpleAC", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.COOLING, 1500.0),
                _port("SimpleAC", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, 500.0),
                _port("Occupancy", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, 2420.0),
            ),
            loop_tags=(
                LoopTag("HeatDistribution", "sh_loop", EnergyBalanceCarrier.SPACE_HEATING_HEAT, supplies=False),
                LoopTag("DistrictHeat", "dh_loop", EnergyBalanceCarrier.SPACE_HEATING_HEAT, supplies=True),
                LoopTag("SolarThermal", "solar_dhw", EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT, supplies=True),
            ),
        )
        attr = HeatCostAttribution.of_stage(record)
        assert attr is not None
        assert set(attr.subject_weights) == {"IdleHP", "DHWTank", "DistrictHeat", "HeatDistribution", "SolarThermal", "ElectricHeater"}
        assert all(weight == pytest.approx(1.0) for weight in attr.subject_weights.values())
        assert attr.carrier_shares[EnergyCarrier.DISTRICT_HEATING.value] == pytest.approx(1.0)
        # Electricity consumers: SolarThermal (80) + ElectricHeater (1000) + SimpleAC (500) + Occupancy (2420) = 4000 kWh.
        # Heat electricity: SolarThermal (80) + ElectricHeater (1000) = 1080 kWh -> 1080 / 4000 = 0.27.
        assert attr.carrier_shares[EnergyCarrier.ELECTRICITY.value] == pytest.approx(1080.0 / 4000.0)

    def test_home_battery_counts_only_losses_and_ev_battery_counts_full_charge(self):
        """Spec §3: home battery net consumption is charge - discharge; EV battery is all charge; PV is producer."""
        record = _heat_pump_ports(
            hp_elec_kwh=4000.0,
            appliance_kwh=2000.0,
            pv_kwh=6000.0,
            ev_kwh=1900.0,
            battery_charge_kwh=1000.0,
            battery_discharge_kwh=900.0,
        )
        attr = HeatCostAttribution.of_stage(record)
        assert attr is not None
        # Total electricity consumers: HP (4000) + Occupancy (2000) + EV (1900) + Battery losses (100) = 8000 kWh.
        assert attr.carrier_shares[EnergyCarrier.ELECTRICITY.value] == pytest.approx(4000.0 / 8000.0)

    def test_shared_hydrogen_splits_between_boiler_and_non_heat_fuel_cell(self):
        """A bought fuel consumed by both heat and non-heat devices gets its port-derived share, not hard-coded 1."""
        record = PortEnergies(
            ports=(
                _port("H2Boiler", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 3600.0),
                _port("H2Boiler", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.HYDROGEN, 4000.0),
                _port("FuelCell", EnergyRole.PRODUCTION, EnergyBalanceCarrier.ELECTRICITY, 3000.0),
                _port("FuelCell", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.HYDROGEN, 6000.0),
            ),
        )
        attr = HeatCostAttribution.of_stage(record)
        assert attr is not None
        assert set(attr.subject_weights) == {"H2Boiler"}
        assert attr.carrier_shares[EnergyCarrier.HYDROGEN.value] == pytest.approx(0.4)


class TestMultiOutputDevicesD3:
    """D3 (owner 2026-11-25): devices with two useful outputs split per step by H_t / (H_t + O_t) and capex by H / (H + O)."""

    def test_reversible_air_conditioner_per_step_split_and_json_round_trip(self):
        """Winter heating (COP 3), summer cooling (EER 6) and standby step: per-step split survives JSON persistence."""
        # Step 0 (winter): H=30, C=0, E=10 -> s_0 = 1.0 -> heat_E = 10
        # Step 1 (summer): H=0, C=30, E=5  -> s_1 = 0.0 -> heat_E = 0
        # Step 2 (standby): H=0, C=0, E=2  -> s_2 = stage_share = 30/(30+30) = 0.5 -> heat_E = 1
        # Total heat_E = 11 kWh out of 17 kWh (naive total-based split would wrongly give 0.5 * 17 = 8.5 kWh!).
        raw = PortEnergies(
            ports=(
                _port("AC", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 30.0, port="Heat", steps=np.array([30.0, 0.0, 0.0])),
                _port("AC", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.COOLING, 30.0, port="Cool", steps=np.array([0.0, 30.0, 0.0])),
                _port("AC", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, 17.0, port="Elec", steps=np.array([10.0, 5.0, 2.0])),
                _port("Occupancy", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, 3.0, port="Load", steps=np.array([1.0, 1.0, 1.0])),
            ),
        )
        enriched = HeatCostAttribution.with_heat_attribution(raw)
        reloaded = PortEnergies.from_json(enriched.to_json())
        # Step arrays are gone after JSON round-trip, yet heat_energy_of_simulated_period_in_kwh preserves 11.0 kWh.
        ac_elec = next(port for port in reloaded.ports if port.subject == "AC" and port.carrier is EnergyBalanceCarrier.ELECTRICITY)
        assert ac_elec.energy_per_step_in_kwh is None
        assert ac_elec.heat_energy_of_simulated_period_in_kwh == pytest.approx(11.0)

        for candidate in (raw, enriched, reloaded):
            attr = HeatCostAttribution.of_stage(candidate)
            assert attr is not None
            assert attr.subject_weights["AC"] == pytest.approx(0.5)
            assert attr.carrier_shares[EnergyCarrier.ELECTRICITY.value] == pytest.approx(11.0 / 20.0)

    def test_chp_splits_gas_and_own_costs_by_heat_over_heat_plus_electricity(self):
        """G5: a CHP producing heat and electricity splits fuel and capex by H / (H + E) and is an electricity producer."""
        record = PortEnergies(
            ports=(
                _port("CHP", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 7000.0, steps=np.array([7000.0])),
                _port("CHP", EnergyRole.PRODUCTION, EnergyBalanceCarrier.ELECTRICITY, 3000.0, steps=np.array([3000.0])),
                _port("CHP", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.NATURAL_GAS, 12000.0, steps=np.array([12000.0])),
                _port("Occupancy", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, 2500.0, steps=np.array([2500.0])),
            ),
        )
        attr = HeatCostAttribution.of_stage(record)
        assert attr is not None
        assert attr.subject_weights["CHP"] == pytest.approx(0.7)
        assert attr.carrier_shares[EnergyCarrier.NATURAL_GAS.value] == pytest.approx(0.7)
        assert attr.carrier_shares[EnergyCarrier.ELECTRICITY.value] == pytest.approx(0.0)

    def test_cooling_only_operation_of_reversible_unit_counts_zero_and_idle_counts_one(self):
        """A reversible unit that only cooled has share 0; one with zero total useful output has share 1."""
        cooling_only = PortEnergies(
            ports=(
                _port("AC", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 0.0),
                _port("AC", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.COOLING, 2000.0),
                _port("AC", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, 500.0),
            ),
        )
        attr = HeatCostAttribution.of_stage(cooling_only)
        assert attr is not None
        assert attr.subject_weights["AC"] == pytest.approx(0.0)
        assert attr.carrier_shares[EnergyCarrier.ELECTRICITY.value] == pytest.approx(0.0)

        idle = PortEnergies(
            ports=(
                _port("AC", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 0.0),
                _port("AC", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.COOLING, 0.0),
            ),
        )
        idle_attr = HeatCostAttribution.of_stage(idle)
        assert idle_attr is not None
        assert idle_attr.subject_weights["AC"] == pytest.approx(1.0)


class TestCompletenessAndNullCases:
    """Completeness rule (spec §3), missing port record, and zero heat demand."""

    def test_none_port_energies_gives_unknown_attribution(self):
        """An older economic_inputs.json without port_energies yields None rather than guessing."""
        assert HeatCostAttribution.of_stage(None) is None
        basis = HeatCostBasis.for_single_stage(12000.0, None, horizon=20)
        assert not basis.is_known

    def test_disagreeing_meter_makes_attribution_unknown_and_bridge_marks_unresolved(self):
        """A priced-carrier meter with agrees=False triggers an unresolved subject in bridge and suppresses LCOH."""
        broken = PortEnergies(
            ports=_heat_pump_ports().ports,
            meters=(
                MeterEnergy("ElectricityMeter", EnergyBalanceCarrier.ELECTRICITY, "FromGrid", "ToGrid", 6000.0, 0.0, agrees=False),
            ),
        )
        assert HeatCostAttribution.of_stage(broken) is None
        params = SimpleNamespace(
            year=2026,
            seconds_per_timestep=900,
            start_date=datetime(2026, 1, 1),
            end_date=datetime(2026, 1, 1) + timedelta(days=365),
            economic_context=None,
        )
        inputs = bridge.build_evaluation_inputs([], [], pd.DataFrame(), params, port_energies=broken)
        assert any(item.subject == "ElectricityMeter" and "completeness rule" in item.reason for item in inputs.unresolved_subjects)


class TestEndToEndOptionBAndRegression:
    """Full evaluator & staged plan checks for Option B (2026-12-26), PV, appliances, EV, zero heat and G8."""

    @pytest.fixture(name="database", scope="class")
    def fixture_database(self):
        """Shipped cost database (DE 2026: gas, electricity, standing charge, CO2 price and feed-in)."""
        return CostDatabase()

    @staticmethod
    def _parameters() -> EconomicParameters:
        return EconomicParameters(
            observation_period_in_years=10,
            interest_rate=0.03,
            country="DE",
            price_basis_year=2026,
            co2_price_scenario="none",
            apply_subsidies=False,
        )

    @staticmethod
    def _perspective() -> Perspective:
        return Perspective(
            id="greenfield_gross",
            installation_context=InstallationContext.GREENFIELD,
            subsidy_mode=SubsidyMode.none(),
        )

    @staticmethod
    def _facts(asset_class: ComponentType, size: float, investment: float) -> ComponentCostFacts:
        return ComponentCostFacts(
            asset_class=asset_class,
            size=size,
            size_unit=Units.KILOWATT,
            investment_cost_override_in_euro=UncertainValue.exact(investment),
            lifetime_override_in_years=20.0,
            override_source="test",
        )

    def test_gas_boiler_lcoh_is_unaffected_by_pv_appliances_and_ev(self, database):
        """Adding PV, more appliance electricity or an EV to a gas-boiler house leaves LCOH bit-identical."""
        evaluator = EconomicEvaluator(database, self._parameters())
        base_inputs = EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            cost_facts=[SubjectCostFacts("GasBoiler", self._facts(ComponentType.GAS_HEATER, 15.0, 9000.0))],
            billing=[
                BillingDeterminants(carrier=EnergyCarrier.NATURAL_GAS, energy_bought_in_kwh=12000.0),
                BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=3000.0),
            ],
            annual_heat_demand_in_kwh=10000.0,
            port_energies=_gas_boiler_ports(gas_kwh=12000.0, appliance_kwh=3000.0),
        )
        with_pv_and_ev = EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            cost_facts=[
                SubjectCostFacts("GasBoiler", self._facts(ComponentType.GAS_HEATER, 15.0, 9000.0)),
                SubjectCostFacts("PVSystem", self._facts(ComponentType.PV, 8.0, 14000.0)),
            ],
            billing=[
                BillingDeterminants(carrier=EnergyCarrier.NATURAL_GAS, energy_bought_in_kwh=12000.0),
                BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=5500.0, energy_sold_in_kwh=4500.0),
            ],
            annual_heat_demand_in_kwh=10000.0,
            port_energies=_gas_boiler_ports(gas_kwh=12000.0, appliance_kwh=7000.0, pv_kwh=6000.0),
        )
        base = evaluator.evaluate(base_inputs, self._perspective())
        changed = evaluator.evaluate(with_pv_and_ev, self._perspective())

        assert base.levelized_cost_of_heat_in_euro_per_kwh is not None
        assert changed.levelized_cost_of_heat_in_euro_per_kwh is not None
        assert changed.total_npv_in_euro.best_estimate != pytest.approx(base.total_npv_in_euro.best_estimate)
        assert changed.levelized_cost_of_heat_in_euro_per_kwh.best_estimate == pytest.approx(
            base.levelized_cost_of_heat_in_euro_per_kwh.best_estimate, rel=1e-12
        )
        assert set(changed.heat_cost_subjects) == {"GasBoiler", EnergyCarrier.NATURAL_GAS.value}

    def test_pv_visibly_lowers_heat_pump_lcoh_via_option_b_proportional_allocation(self, database):
        """Option B (2026-12-26): PV self-consumption lowers the net electricity bill, proportionally lowering HP LCOH."""
        evaluator = EconomicEvaluator(database, self._parameters())
        hp_only = EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            cost_facts=[SubjectCostFacts("HeatPump", self._facts(ComponentType.HEAT_PUMP, 9.0, 16000.0))],
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=6000.0)],
            annual_heat_demand_in_kwh=12000.0,
            port_energies=_heat_pump_ports(hp_elec_kwh=4000.0, appliance_kwh=2000.0),
        )
        # Adding PV self-consumes 2400 kWh (grid import drops 6000 -> 3600 kWh) and exports 3600 kWh.
        hp_with_pv = EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            cost_facts=[
                SubjectCostFacts("HeatPump", self._facts(ComponentType.HEAT_PUMP, 9.0, 16000.0)),
                SubjectCostFacts("PVSystem", self._facts(ComponentType.PV, 8.0, 14000.0)),
            ],
            billing=[
                BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=3600.0, energy_sold_in_kwh=3600.0),
            ],
            annual_heat_demand_in_kwh=12000.0,
            port_energies=_heat_pump_ports(hp_elec_kwh=4000.0, appliance_kwh=2000.0, pv_kwh=6000.0),
        )
        no_pv = evaluator.evaluate(hp_only, self._perspective())
        with_pv = evaluator.evaluate(hp_with_pv, self._perspective())

        assert no_pv.levelized_cost_of_heat_in_euro_per_kwh is not None
        assert with_pv.levelized_cost_of_heat_in_euro_per_kwh is not None
        assert no_pv.heat_cost_npv_in_euro is not None and with_pv.heat_cost_npv_in_euro is not None
        # PV capex and feed-in revenue are excluded; net electricity cost dropped by 2400 kWh/a, weighted by 4000/6000.
        assert with_pv.levelized_cost_of_heat_in_euro_per_kwh.best_estimate < no_pv.levelized_cost_of_heat_in_euro_per_kwh.best_estimate
        assert "PVSystem" not in with_pv.heat_cost_subjects
        assert revenue_subject(EnergyCarrier.ELECTRICITY) not in with_pv.heat_cost_subjects

        # Check exact Option B arithmetic: heat_cost_npv difference equals (4000/6000) * (elec_npv_with_pv - elec_npv_no_pv).
        elec_no_pv = no_pv.npv_by_component[EnergyCarrier.ELECTRICITY.value].best_estimate
        elec_with_pv = with_pv.npv_by_component[EnergyCarrier.ELECTRICITY.value].best_estimate
        expected_delta = (4000.0 / 6000.0) * (elec_with_pv - elec_no_pv)
        assert (with_pv.heat_cost_npv_in_euro.best_estimate - no_pv.heat_cost_npv_in_euro.best_estimate) == pytest.approx(expected_delta, rel=1e-12)

    def test_heat_pump_working_cost_share_is_invariant_to_added_appliance_or_ev_load(self, database):
        """With zero standing charge and no PV, adding appliance/EV load leaves heat-pump LCOH strictly unchanged."""
        params = EconomicParameters(
            observation_period_in_years=10,
            interest_rate=0.03,
            country="DE",
            price_basis_year=2026,
            co2_price_scenario="none",
            apply_subsidies=False,
            energy_prices={EnergyCarrier.ELECTRICITY: self._standing_zero_price()},
        )
        evaluator = EconomicEvaluator(database, params)
        small_load = EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            cost_facts=[SubjectCostFacts("HeatPump", self._facts(ComponentType.HEAT_PUMP, 9.0, 16000.0))],
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=6000.0)],
            annual_heat_demand_in_kwh=12000.0,
            port_energies=_heat_pump_ports(hp_elec_kwh=4000.0, appliance_kwh=2000.0),
        )
        with_ev = EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            cost_facts=[SubjectCostFacts("HeatPump", self._facts(ComponentType.HEAT_PUMP, 9.0, 16000.0))],
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=10000.0)],
            annual_heat_demand_in_kwh=12000.0,
            port_energies=_heat_pump_ports(hp_elec_kwh=4000.0, appliance_kwh=2000.0, ev_kwh=4000.0),
        )
        res_small = evaluator.evaluate(small_load, self._perspective())
        res_ev = evaluator.evaluate(with_ev, self._perspective())
        assert res_small.levelized_cost_of_heat_in_euro_per_kwh is not None
        assert res_ev.levelized_cost_of_heat_in_euro_per_kwh is not None
        assert res_ev.levelized_cost_of_heat_in_euro_per_kwh.best_estimate == pytest.approx(
            res_small.levelized_cost_of_heat_in_euro_per_kwh.best_estimate, rel=1e-12
        )

    @staticmethod
    def _standing_zero_price() -> StatedEnergyPrice:
        return StatedEnergyPrice(
            working_price_in_euro_per_kwh=UncertainValue.exact(0.30),
            standing_charge_in_euro_per_year=UncertainValue.exact(0.0),
        )

    def test_electricity_standing_charge_is_allocated_proportionally_under_option_b(self, database):
        """Option B: electricity standing charge is split by heating_kWh / total_electricity_kWh."""
        params = EconomicParameters(
            observation_period_in_years=10,
            interest_rate=0.0,
            country="DE",
            price_basis_year=2026,
            co2_price_scenario="none",
            apply_subsidies=False,
            energy_prices={
                EnergyCarrier.ELECTRICITY: StatedEnergyPrice(
                    working_price_in_euro_per_kwh=UncertainValue.exact(0.0),
                    standing_charge_in_euro_per_year=UncertainValue.exact(200.0),
                )
            },
            general_price_escalation_rate=0.0,
        )
        evaluator = EconomicEvaluator(database, params)
        inputs = EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            cost_facts=[],
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=8000.0)],
            annual_heat_demand_in_kwh=10000.0,
            port_energies=_heat_pump_ports(hp_elec_kwh=6000.0, appliance_kwh=2000.0),
        )
        result = evaluator.evaluate(inputs, self._perspective())
        assert result.heat_cost_npv_in_euro is not None
        assert result.levelized_cost_of_heat_in_euro_per_kwh is not None
        # 10 years * 200 EUR/a * (6000 / 8000) = 1500 EUR over 100,000 kWh = 0.015 EUR/kWh.
        assert result.heat_cost_npv_in_euro.best_estimate == pytest.approx(1500.0, rel=1e-12)
        assert result.levelized_cost_of_heat_in_euro_per_kwh.best_estimate == pytest.approx(0.015, rel=1e-12)

    def test_zero_heat_demand_returns_none_without_division_by_zero(self, database):
        """Zero delivered heat suppresses LCOH (None) without raising ZeroDivisionError."""
        evaluator = EconomicEvaluator(database, self._parameters())
        inputs = EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            cost_facts=[SubjectCostFacts("HeatPump", self._facts(ComponentType.HEAT_PUMP, 9.0, 16000.0))],
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=4000.0)],
            annual_heat_demand_in_kwh=None,
            useful_heat_of_simulated_period_in_kwh=None,
            port_energies=_heat_pump_ports(hp_elec_kwh=4000.0, appliance_kwh=0.0),
        )
        result = evaluator.evaluate(inputs, self._perspective())
        assert result.levelized_cost_of_heat_in_euro_per_kwh is None
        assert result.heat_cost_npv_in_euro is not None

    def test_exchanged_subject_ports_are_renamed_and_staged_plan_unions_heat_subjects(self, database):
        """G8 + ExchangedSubjects: replacing a gas boiler with a pellet boiler keeps both in staged heat subjects."""
        stage0 = Stage(
            inputs=EvaluationInputs(
                simulation_year=2026,
                simulated_period_fraction=1.0,
                cost_facts=[SubjectCostFacts("heating-Boiler", self._facts(ComponentType.GAS_HEATER, 15.0, 9000.0))],
                billing=[
                    BillingDeterminants(carrier=EnergyCarrier.NATURAL_GAS, energy_bought_in_kwh=12000.0),
                    BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=3000.0),
                ],
                annual_heat_demand_in_kwh=10000.0,
                port_energies=PortEnergies(
                    ports=(
                        _port("heating-Boiler", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 10000.0),
                        _port("heating-Boiler", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.NATURAL_GAS, 12000.0),
                        _port("Occupancy", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, 3000.0),
                    )
                ),
            ),
            from_year=0,
            label="gas",
        )
        stage1 = Stage(
            inputs=EvaluationInputs(
                simulation_year=2026,
                simulated_period_fraction=1.0,
                cost_facts=[SubjectCostFacts("heating-Boiler", self._facts(ComponentType.HEAT_PUMP, 9.0, 16000.0))],
                billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=6000.0)],
                annual_heat_demand_in_kwh=10000.0,
                port_energies=PortEnergies(
                    ports=(
                        _port("heating-Boiler", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT, 10000.0),
                        _port("heating-Boiler", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, 4000.0),
                        _port("Occupancy", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, 2000.0),
                    )
                ),
            ),
            from_year=4,
            label="heat pump",
        )
        names = ExchangedSubjects.names_by_stage([stage0, stage1])
        renamed = ExchangedSubjects.in_stages([stage0, stage1], names)
        assert renamed[1].inputs.port_energies is not None
        assert {p.subject for p in renamed[1].inputs.port_energies.ports} == {"heating-Boiler#exchange_stage1", "Occupancy"}

        staged = StagedEvaluator(database).evaluate(renamed, self._parameters(), self._perspective())
        assert staged.plan.heat_subjects == frozenset({"heating-Boiler", "heating-Boiler#exchange_stage1"})
        assert staged.plan.levelized_cost_of_heat_in_euro_per_kwh is not None
        assert staged.plan.heat_cost_npv_in_euro is not None
        assert staged.reference.levelized_cost_of_heat_in_euro_per_kwh is not None
        assert staged.plan.levelized_cost_of_heat_in_euro_per_kwh.best_estimate != pytest.approx(
            staged.reference.levelized_cost_of_heat_in_euro_per_kwh.best_estimate
        )

    def test_result_serialization_round_trips_heat_cost_fields_and_loads_older_files(self, database):
        """`heat_cost_npv_in_euro`, `heat_cost_subjects` and `heat_subjects` survive JSON round-trip."""
        evaluator = EconomicEvaluator(database, self._parameters())
        inputs = EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            cost_facts=[SubjectCostFacts("HeatPump", self._facts(ComponentType.HEAT_PUMP, 9.0, 16000.0))],
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=6000.0)],
            annual_heat_demand_in_kwh=12000.0,
            port_energies=_heat_pump_ports(hp_elec_kwh=4000.0, appliance_kwh=2000.0),
        )
        result = evaluator.evaluate(inputs, self._perspective())
        raw = result.to_json()
        reloaded = result_from_json(raw, result.timeline, result.ledger)
        assert reloaded.heat_cost_npv_in_euro == result.heat_cost_npv_in_euro
        assert reloaded.heat_cost_subjects == result.heat_cost_subjects
        assert reloaded.heat_subjects == result.heat_subjects

        for key in (
            "heat_cost_basis",
            "heat_cost_npv_in_euro",
            "heat_cost_subjects",
            "heat_subjects",
            "levelized_cost_of_heat_in_euro_per_kwh",
        ):
            del raw[key]
        legacy = result_from_json(raw, result.timeline, result.ledger)
        assert legacy.heat_cost_npv_in_euro is None
        assert legacy.heat_cost_subjects == ()
        assert legacy.heat_subjects == frozenset()

    def test_feed_in_revenue_entry_always_has_weight_zero(self):
        """Even if a feed-in revenue entry sits under ELECTRICITY (future PR 6), its heat-cost weight is 0."""
        basis = HeatCostBasis(
            annual_heat_demand_in_kwh=10000.0,
            subject_weights_by_year=({"HeatPump": 1.0}, {"HeatPump": 1.0}),
            carrier_shares_by_year=({"ELECTRICITY": 0.7}, {"ELECTRICITY": 0.7}),
            fallback_subject_weights={"HeatPump": 1.0},
        )
        timeline = CashFlowTimeline()
        timeline.extend(
            [
                CashFlowEntry(
                    year=1, amount_in_euro=UncertainValue.exact(1000.0),
                    category=CostCategory.ENERGY_WORKING, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER,
                ),
                CashFlowEntry(
                    year=1, amount_in_euro=UncertainValue.exact(-400.0),
                    category=CostCategory.FEED_IN_REVENUE, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER,
                ),
            ]
        )
        computed = HeatCostAttribution.heat_cost_npv(timeline, basis, interest_rate=0.0)
        assert computed.heat_cost_npv_in_euro.best_estimate == pytest.approx(700.0)
        assert computed.counted_subjects == ("ELECTRICITY",)
