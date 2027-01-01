"""Tests for the tariff provider component (roadmap/cost_spec.md §8.3).

The point of the component is that control and billing read *one* contract. These tests pin
that property where it can actually break: the price a controller sees per timestep must
integrate to the bill `apply_tariff` charges for the same load, for every supply kind (§8.4).
Both sides go through `tariffs.marginal_purchase_price_in_euro_per_kwh`, so a future change to
price selection has to break these tests before it can make the two drift apart.

**How it is covered.** No golden files and no database: every test builds an in-memory contract
with round prices, runs the component over one simulated day, and compares the *integral* of the
published price series against the bill for exactly that energy. The expected value is therefore
never a stored constant — it is recomputed from the same load and the same contract on the
billing side, which is what makes the test an agreement check rather than a second copy of the
formula. The three supply kinds are covered separately because each selects its price
differently (constant / weekday-hour band mask / spot series x `spot_factor`). A fourth test used
to pin the component's 24 h `SingletonSimRepository` forecast against the same published output;
the forecast itself was deleted once the MPC controller that read it moved to `obsolete/`, and the
test went with it -- it asserted nothing about the provider's own outputs.

**Error class.** A failure here is the §8.1 consistency problem returning: the simulation
optimized against one price and the lifecycle cost engine billed another. That is a *coupling*
defect between `hisim/components/tariff_provider.py` and `hisim/economics/tariffs.py`, not a
pricing-data problem and not an evaluator problem — the same contract is used on both sides here,
so the data cannot be at fault. The duplication that made this possible was removed with the
tariff straggler commit (cost-spec-v2 §2.2); these tests are what keeps it removed.
"""

import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, List, Optional

import pytest
from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.component import ComponentOutput, PhysicsComponent, SingleTimeStepValues
from hisim.component_trace import trace
from hisim.config import ComponentID, ConfigBase, DisplayConfig
from hisim.components.tariff_provider import TariffProvider, TariffProviderConfig
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.facts import BillingDeterminants
from hisim.economics.tariffs import (
    CapacityCharge,
    CapacityChargeKind,
    SupplyKind,
    TariffContract,
    TariffSupply,
    TimeOfUseBand,
    apply_tariff,
    synthetic_reference_spot_series,
)
from hisim.economics.timeline import CostCategory
from hisim.economics.uncertainty import UncertainValue
from hisim.simulationparameters import ComponentTraceSettings, SimulationParameters
from hisim.simulator import Simulator
from hisim.setup_rules.kinds import SetupKind

# The price helpers below are what the published outputs are computed from, so the tests
# call them directly rather than re-deriving the expected numbers a second way.
# pylint: disable=protected-access

pytestmark = pytest.mark.base

#: One kWh bought in every timestep, so the bill is the plain sum of the published prices.
ENERGY_PER_TIMESTEP_IN_KWH = 1.0


def make_provider(
    contract: TariffContract,
    seconds_per_timestep: Optional[int] = None,
    parameters: Optional[SimulationParameters] = None,
) -> TariffProvider:
    """A provider on an in-memory contract, prepared for one simulated day or the given parameters.

    The config names a contract id (`SYNTHETIC_TEST`) that no catalog file holds; the contract is
    assigned directly afterwards, so the tests never touch the shipped tariff directory and a
    price-data PR cannot move their expected values. `i_prepare_simulation()` is what resamples
    the spot series onto the timestep grid and derives the capacity billing interval, so it must
    run before any price is read. Pass ``parameters`` to reuse an existing run's parameters instead
    of building a fresh one-day ``SimulationParameters`` with ``seconds_per_timestep``.
    """
    if parameters is not None and seconds_per_timestep is not None:
        raise ValueError("Pass either parameters or seconds_per_timestep, not both.")
    if parameters is None:
        parameters = SimulationParameters.one_day_only(
            year=2024, seconds_per_timestep=3600 if seconds_per_timestep is None else seconds_per_timestep
        )
    provider = TariffProvider(
        my_simulation_parameters=parameters,
        config=TariffProviderConfig(
            component_id=ComponentID(name="TariffProvider"),
            tariff_contract_id="SYNTHETIC_TEST",
        ),
    )
    provider.contract = contract
    provider.i_prepare_simulation()
    return provider


def additive_components() -> TariffSupply:
    """The non-energy per-kWh components every contract below shares.

    Markup, grid fee and taxes/levies are added to whatever the energy price of the moment is,
    independently of the supply kind — that is exactly why they belong in a shared builder: each
    test then varies only the *energy* half and the agreement it checks still has to hold with a
    realistic 0.162 EUR/kWh of additive components on top. They are stored separately from the
    energy price because the macroeconomic view strips the tax and levy share (§3.3).
    """
    return TariffSupply(
        kind=SupplyKind.FLAT,
        markup_in_euro_per_kwh=UncertainValue.exact(0.017),
        grid_fee_in_euro_per_kwh=UncertainValue.exact(0.094),
        taxes_and_levies_in_euro_per_kwh=UncertainValue.exact(0.051),
    )


def make_contract(supply: TariffSupply) -> TariffContract:
    """A contract carrying the given supply, no standing charge (it is not a per-kWh price).

    The standing charge is deliberately zero: it is an annual amount that lands in its own
    ENERGY_STANDING category and would appear in the bill without ever appearing in a
    per-timestep marginal price, so leaving it out keeps the comparison below an exact identity
    instead of one needing a correction term. Everything else a contract can carry (capacity
    charge, feed-in, §14a discount) is left at its NONE default for the same reason.
    """
    return TariffContract(
        id="TEST_AGREEMENT",
        carrier=EnergyCarrier.ELECTRICITY,
        country="DE",
        region=None,
        valid_from_year=2024,
        supply=supply,
        standing_charge_in_euro_per_year=UncertainValue.exact(0.0),
        source_ids=("inline:price agreement test",),
    )


def simulated_prices(provider: TariffProvider) -> list:
    """The price the component publishes in every timestep of the simulated period.

    This is the controller's view of the tariff: exactly what the component writes to its
    purchase-price output each timestep, collected without running the simulator. Every test
    below integrates this series against a constant 1 kWh per timestep and compares the result
    with the bill, so this helper is the "simulation side" of every agreement assertion.
    """
    return [
        provider._purchase_price(step)  # noqa: SLF001 — the published output, under test
        for step in range(provider.my_simulation_parameters.timesteps)
    ]


class TestSimulationPriceEqualsBillingPrice:
    """§8.4: what the controller pays attention to is what the bill charges."""

    def test_flat(self):
        """FLAT: every timestep sees the same all-in price, and the bill is that price x kWh."""
        supply = additive_components()
        supply.working_price_in_euro_per_kwh = UncertainValue.exact(0.21)
        provider = make_provider(make_contract(supply))
        prices = simulated_prices(provider)
        assert len(set(prices)) == 1

        energy = ENERGY_PER_TIMESTEP_IN_KWH * len(prices)
        bill = apply_tariff(
            BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=energy),
            provider.contract,
        )
        simulated_cost = sum(price * ENERGY_PER_TIMESTEP_IN_KWH for price in prices)
        assert bill.by_category[CostCategory.ENERGY_WORKING].best_estimate == pytest.approx(simulated_cost)

    def test_time_of_use(self):
        """ToU: the bands the provider selects per timestep are the bands the bill charges."""
        supply = additive_components()
        supply.kind = SupplyKind.TIME_OF_USE
        supply.bands = [
            TimeOfUseBand(
                name="night",
                price_in_euro_per_kwh=UncertainValue.exact(0.15),
                hours=list(range(0, 6)) + list(range(22, 24)),
            ),
            TimeOfUseBand(
                name="day",
                price_in_euro_per_kwh=UncertainValue.exact(0.28),
                hours=list(range(6, 22)),
            ),
        ]
        provider = make_provider(make_contract(supply))
        prices = simulated_prices(provider)

        # The meter's job, done here explicitly: attribute each timestep's kWh to its band.
        per_band = {band.name: 0.0 for band in supply.bands}
        start = provider.my_simulation_parameters.start_date
        for step in range(provider.my_simulation_parameters.timesteps):
            moment = start + datetime.timedelta(
                seconds=step * provider.my_simulation_parameters.seconds_per_timestep
            )
            band_name = "night" if moment.hour in supply.bands[0].hours else "day"
            per_band[band_name] += ENERGY_PER_TIMESTEP_IN_KWH
        assert all(energy > 0 for energy in per_band.values())  # both bands are exercised

        bill = apply_tariff(
            BillingDeterminants(
                carrier=EnergyCarrier.ELECTRICITY,
                energy_bought_in_kwh=sum(per_band.values()),
                energy_bought_per_band_in_kwh=per_band,
            ),
            provider.contract,
        )
        simulated_cost = sum(price * ENERGY_PER_TIMESTEP_IN_KWH for price in prices)
        assert bill.by_category[CostCategory.ENERGY_WORKING].best_estimate == pytest.approx(simulated_cost)

    def test_dynamic(self):
        """DYNAMIC: the spot value (times spot_factor) plus components, both sides."""
        supply = additive_components()
        supply.kind = SupplyKind.DYNAMIC
        supply.spot_series = "__synthetic__"
        supply.spot_factor = 1.1
        provider = make_provider(make_contract(supply))
        prices = simulated_prices(provider)
        assert len(set(prices)) > 1  # the profile actually varies

        # The meter integrates the *energy-only* spot cost; the engine adds the components.
        hourly = synthetic_reference_spot_series()
        seconds = provider.my_simulation_parameters.seconds_per_timestep
        spot_cost = sum(
            hourly[min(int(step * seconds // 3600), len(hourly) - 1)]
            * supply.spot_factor
            * ENERGY_PER_TIMESTEP_IN_KWH
            for step in range(provider.my_simulation_parameters.timesteps)
        )
        bill = apply_tariff(
            BillingDeterminants(
                carrier=EnergyCarrier.ELECTRICITY,
                energy_bought_in_kwh=ENERGY_PER_TIMESTEP_IN_KWH * len(prices),
                cost_integrated_in_euro=spot_cost,
            ),
            provider.contract,
        )
        simulated_cost = sum(price * ENERGY_PER_TIMESTEP_IN_KWH for price in prices)
        assert bill.by_category[CostCategory.ENERGY_WORKING].best_estimate == pytest.approx(simulated_cost)


class TestCapacityChargeMarginalIsAPeakSignal:
    """§8.3: `CapacityChargeMarginal` costs money only where a kilowatt more raises the peak.

    The output exists so a rule-based EMS can shave peaks without any tariff bookkeeping: staying
    under the period's running maximum has to read as free, touching it as expensive. A component
    that emitted the price on every timestep would tell a controller that load is always worth
    shifting, which is exactly the decision the capacity charge does *not* pay for.
    """

    def test_below_the_running_peak_costs_nothing(self):
        """Below the period peak the signal is 0; at or above it, the full contract price."""
        provider = capacity_charge_provider(CapacityChargeKind.ANNUAL_PEAK)
        stsv, grid_index = connected_grid_input(provider)

        charges = [
            capacity_charge_at(provider, stsv, grid_index, timestep=0, power_in_watt=5_000.0),
            capacity_charge_at(provider, stsv, grid_index, timestep=1, power_in_watt=3_000.0),
            capacity_charge_at(provider, stsv, grid_index, timestep=2, power_in_watt=6_000.0),
        ]
        assert charges == [CAPACITY_PRICE_IN_EURO_PER_KW, 0.0, CAPACITY_PRICE_IN_EURO_PER_KW]
        assert stsv.values[provider.peak_so_far_output.global_index] == pytest.approx(6.0)

    def test_the_signal_returns_after_the_billing_period_resets(self):
        """A MONTHLY_PEAK period starts with no peak, so its first draw sets one and is priced."""
        provider = capacity_charge_provider(CapacityChargeKind.MONTHLY_PEAK)
        stsv, grid_index = connected_grid_input(provider)
        # One simulated day over twelve periods: the reset falls on every even timestep.
        steps_per_period = max(1, provider.my_simulation_parameters.timesteps // 12)
        assert steps_per_period == 2

        capacity_charge_at(provider, stsv, grid_index, timestep=0, power_in_watt=9_000.0)
        below = capacity_charge_at(provider, stsv, grid_index, timestep=1, power_in_watt=2_000.0)
        after_reset = capacity_charge_at(provider, stsv, grid_index, timestep=2, power_in_watt=2_000.0)
        assert below == 0.0
        assert after_reset == CAPACITY_PRICE_IN_EURO_PER_KW

    def test_a_discarded_convergence_iteration_does_not_change_the_signal(self):
        """The peak a rolled-back iteration saw must not silence the signal in the kept one."""
        provider = capacity_charge_provider(CapacityChargeKind.ANNUAL_PEAK)
        stsv, grid_index = connected_grid_input(provider)
        capacity_charge_at(provider, stsv, grid_index, timestep=1, power_in_watt=5_000.0)

        provider.i_save_state()
        discarded = capacity_charge_at(provider, stsv, grid_index, timestep=3, power_in_watt=9_000.0)
        provider.i_restore_state()
        kept = capacity_charge_at(provider, stsv, grid_index, timestep=3, power_in_watt=7_000.0)

        assert discarded == CAPACITY_PRICE_IN_EURO_PER_KW  # 9 kW was a new peak in that iteration
        assert kept == CAPACITY_PRICE_IN_EURO_PER_KW  # 7 kW is one too, against the restored 5 kW
        assert stsv.values[provider.peak_so_far_output.global_index] == pytest.approx(7.0)

    def test_a_forced_convergence_iteration_still_resets_the_monthly_peak(self):
        """Catches a month boundary keeping the previous month's peak when it converges late.

        The reset used to be skipped on a forced-convergence iteration, on the theory that it was
        not idempotent. It is: `i_restore_state` puts the pre-timestep peak back before every
        iteration, so zeroing it at a boundary produces the same state however often it runs — and
        a timestep whose *only* iteration is the forced one then never got its reset, so the first
        draw of the new billing period was compared against the old period's peak and the capacity
        signal stayed silent through a peak that would be billed.
        """
        provider = capacity_charge_provider(CapacityChargeKind.MONTHLY_PEAK)
        stsv, grid_index = connected_grid_input(provider)
        steps_per_period = max(1, provider.my_simulation_parameters.timesteps // 12)
        assert steps_per_period == 2

        capacity_charge_at(provider, stsv, grid_index, timestep=0, power_in_watt=9_000.0)
        provider.i_save_state()
        provider.i_restore_state()
        stsv.values[grid_index] = 2_000.0
        provider.i_simulate(2, stsv, True)  # the boundary timestep, forced convergence

        assert float(stsv.values[provider.capacity_charge_output.global_index]) == (
            CAPACITY_PRICE_IN_EURO_PER_KW
        )
        assert stsv.values[provider.peak_so_far_output.global_index] == pytest.approx(2.0)


#: Capacity price of the contracts below, in EUR/kW — round, and unlike any per-kWh price here.
CAPACITY_PRICE_IN_EURO_PER_KW = 100.0


def capacity_charge_provider(
    kind: CapacityChargeKind,
    parameters: Optional[SimulationParameters] = None,
) -> TariffProvider:
    """A FLAT-supply provider whose contract carries a capacity charge of the given kind.

    The billing interval is one hour so that it is a whole multiple of the hourly timestep the
    tests run on, which is what `validate_billing_interval` demands before a run may start. The
    supply half is deliberately the plainest one available: these tests are about the power-based
    term, and a varying energy price would only add noise to the outputs they read. Optional
    ``parameters`` are forwarded to :func:`make_provider` for full-simulator trace tests.
    """
    supply = additive_components()
    supply.working_price_in_euro_per_kwh = UncertainValue.exact(0.21)
    contract = make_contract(supply)
    contract.capacity_charge = CapacityCharge(
        kind=kind,
        price_in_euro_per_kw=UncertainValue.exact(CAPACITY_PRICE_IN_EURO_PER_KW),
        billing_interval_in_minutes=60,
    )
    return make_provider(contract, parameters=parameters)


def connected_grid_input(provider: TariffProvider):
    """Wires the optional grid-draw input to a value slot, as the simulator would.

    The peak tracker only runs when `ElectricityFromGridInWatt` has a source, so a test that never
    connects it would exercise the zero branch instead of the signal. This stands in for the
    connection the simulator makes: one extra slot in the value buffer, and an output object
    pointing at it. Returns the buffer and the index of the grid slot.
    """
    for index, output in enumerate(provider.outputs):
        output.global_index = index
    grid_index = len(provider.outputs)
    source = ComponentOutput(
        object_name="Meter",
        field_name="ElectricityToGrid",
        load_type=provider.electricity_from_grid_input.loadtype,
        unit=provider.electricity_from_grid_input.unit,
        component_id=ComponentID(name="Meter"),
    )
    source.global_index = grid_index
    provider.electricity_from_grid_input.source_output = source
    return SingleTimeStepValues(grid_index + 1), grid_index


def capacity_charge_at(provider, stsv, grid_index: int, timestep: int, power_in_watt: float) -> float:
    """Runs one iteration at the given draw and returns the marginal capacity charge published."""
    stsv.values[grid_index] = power_in_watt
    provider.i_simulate(timestep, stsv, False)
    return float(stsv.values[provider.capacity_charge_output.global_index])


def _single_time_step_values(provider: TariffProvider):
    """A value buffer for the provider's outputs, indexed as the simulator would.

    `i_simulate` writes through `output.global_index`, which the real simulator assigns while
    wiring all components together; this hands out the same indices for one isolated component so
    the forecast test can call `i_simulate` without building a `Simulator`.
    """
    for index, output in enumerate(provider.outputs):
        output.global_index = index
    return SingleTimeStepValues(len(provider.outputs))


@dataclass_json
@dataclass
class GridDrawProfileConfig(ConfigBase):
    """Identity of the test grid-draw source that feeds a tariff provider."""

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns the full class name of the grid-draw source."""
        return GridDrawProfile.get_full_classname()

    component_id: ComponentID


class GridDrawProfile(PhysicsComponent):
    """Publishes a fixed repeating grid-draw profile in watts so the capacity peak changes."""

    MODELS_NO_DEVICE: ClassVar[bool] = True
    ENERGY_PORTS_EXEMPT_BECAUSE = "the test source only publishes a grid draw"
    ElectricityFromGridInWatt: ClassVar[str] = "ElectricityFromGridInWatt"
    POWERS_IN_WATT: ClassVar[tuple] = (
        1_000.0, 5_000.0, 2_000.0, 3_000.0, 1_500.0, 4_000.0,
        500.0, 2_500.0, 3_500.0, 1_000.0, 4_500.0, 2_000.0,
    )

    def __init__(self, my_simulation_parameters: SimulationParameters, config: GridDrawProfileConfig) -> None:
        """Builds the source and declares its grid-draw output."""
        self.config = config
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=DisplayConfig(),
        )
        self.grid_output: ComponentOutput = self.add_output(
            self.component_name,
            self.ElectricityFromGridInWatt,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            output_description="Grid draw of the test profile.",
        )

    def i_save_state(self) -> None:
        """Saves no state; the profile depends only on the timestep."""

    def i_restore_state(self) -> None:
        """Restores no state."""

    def i_prepare_simulation(self) -> None:
        """Prepares nothing."""

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Checks nothing."""

    def write_to_report(self) -> List[str]:
        """Returns no report lines."""
        return []

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Publishes the profile value for this timestep."""
        stsv.set_output_value(
            self.grid_output,
            self.POWERS_IN_WATT[timestep % len(self.POWERS_IN_WATT)],
        )


class TestACapacityChargeProviderReplaysItsTrace:
    """The billing-period peak belongs to the recorded state, so a trace replays without mismatches."""

    def test_a_traced_capacity_charge_provider_replays_in_order_and_shuffled(self, tmp_path: Path) -> None:
        """Catches a peak kept in an underscore attribute that the snapshot leaves out."""
        parameters = SimulationParameters.one_day_only(year=2024, seconds_per_timestep=3600)
        parameters.result_directory = str(tmp_path / "results")
        parameters.component_trace = ComponentTraceSettings(("TariffProvider",))
        simulator = Simulator(
            module_directory=str(tmp_path),
            module_filename="tariff_provider_trace",
            my_simulation_parameters=parameters,
        )
        simulator.declare_setup_kind(SetupKind.DEMO)
        simulator.set_simulation_parameters(parameters)
        source = GridDrawProfile(parameters, GridDrawProfileConfig(component_id=ComponentID(name="GridDraw")))
        provider = capacity_charge_provider(CapacityChargeKind.ANNUAL_PEAK, parameters=parameters)
        provider.connect_input(
            TariffProvider.ElectricityFromGridInWatt,
            source.component_name,
            GridDrawProfile.ElectricityFromGridInWatt,
        )
        simulator.add_component(source)
        simulator.add_component(provider)

        simulator.run_all_timesteps()

        path = tmp_path / "results" / "traces" / f"{provider.component_name}.jsonl.gz"
        assert path.is_file()
        assert {"peak_so_far_in_kw", "saved_peak_in_kw"} <= set(trace.mutable_keys(path))
        target = trace.PythonReplayTarget.for_trace(provider, path)
        in_order = trace.replay(path, target)
        shuffled = trace.replay(path, target, shuffle_seed=7)
        fresh_provider = capacity_charge_provider(CapacityChargeKind.ANNUAL_PEAK, parameters=parameters)
        lifecycle = trace.replay_in_order(path, trace.PythonReplayTarget.for_trace(fresh_provider, path))
        assert in_order.passed, in_order.mismatches
        assert shuffled.passed, shuffled.mismatches
        assert lifecycle.passed, lifecycle.mismatches
