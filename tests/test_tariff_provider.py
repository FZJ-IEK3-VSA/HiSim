"""Tests for the tariff provider component (roadmap/cost_spec.md §8.3).

The point of the component is that control and billing read *one* contract. These tests pin
that property where it can actually break: the price a controller sees per timestep must
integrate to the bill `apply_tariff` charges for the same load, for every supply kind (§8.4).
The provider prices moments with `tariffs.marginal_purchase_price_in_euro_per_kwh`, the bill prices
the year's sums with the parts of that function, so a future change to price selection has to break
these tests before it can make the two drift apart.

**How it is covered.** No golden files and no database: every test builds an in-memory contract
with round prices, runs the component over one simulated day, and compares the *integral* of the
published price series against the bill for exactly that energy. The expected value is therefore
never a stored constant — it is recomputed from the same load and the same contract on the
billing side, which is what makes the test an agreement check rather than a second copy of the
formula. The three supply kinds are covered separately because each selects its price
differently (constant / weekday-hour band mask / spot series x `spot_factor`).

**Error class.** A failure here is the §8.1 consistency problem returning: the simulation
optimized against one price and the lifecycle cost engine billed another. That is a *coupling*
defect between `hisim/components/tariff_provider.py` and `hisim/economics/tariffs.py`, not a
pricing-data problem and not an evaluator problem — the same contract is used on both sides here,
so the data cannot be at fault. The duplication that made this possible was removed with the
tariff straggler commit (cost-spec-v2 §2.2); these tests are what keeps it removed.
"""

import datetime
import time
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, Dict, List, Optional, Tuple

import pytest
from dataclasses_json import dataclass_json

from hisim import cli, loadtypes as lt
from hisim.component import ComponentOutput, PhysicsComponent, SingleTimeStepValues
from hisim.component_trace import trace
from hisim.components.electricity_meter import ElectricityMeter, ElectricityMeterConfig
from hisim.components.tariff_provider import TariffProvider, TariffProviderConfig
from hisim.config import ComponentID, ConfigBase, DisplayConfig
from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.setup_kind import SetupKind
from hisim.contracts.tariffs import (
    CapacityCharge,
    CapacityChargeKind,
    ResolvedTariff,
    SupplyKind,
    TariffContract,
    TariffSupply,
    TimeOfUseBand,
    synthetic_reference_spot_series,
    synthetic_test_resolved_tariff,
)
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics import tariffs
from hisim.economics.facts import BillingDeterminants
from hisim.economics.tariffs import DatabaseTariffResolver, apply_tariff
from hisim.economics.timeline import CostCategory
from hisim.energy_system.errors import EnergySystemWiringError
from hisim.energy_system.executor import build_energy_system, write_records
from hisim.simulationparameters import ComponentTraceSettings, SimulationParameters
from hisim.simulator import Simulator
from hisim.window_offset import WindowOffsetError
from tests.test_contracts_tariffs import make_contract
from tests.test_energy_system_layering import Layering
from tests.test_ledger_completeness_runs import _example

pytestmark = pytest.mark.base

#: One kWh bought in every timestep, so the bill is the plain sum of the published prices.
ENERGY_PER_TIMESTEP_IN_KWH = 1.0


def make_provider(
    contract: TariffContract,
    seconds_per_timestep: Optional[int] = None,
    parameters: Optional[SimulationParameters] = None,
) -> TariffProvider:
    """A provider on an in-memory contract, prepared for one simulated day or the given parameters.

    The contract is handed in resolved, a DYNAMIC one with the synthetic spot prices, so the tests
    never touch the shipped tariff directory and a price-data PR cannot move their expected values.
    `i_prepare_simulation()` is what lays the spot prices onto the timestep grid and derives the
    capacity billing interval, so it must run before any price is read. Pass ``parameters`` to reuse an existing run's parameters instead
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
            tariff_contract_id=contract.id,
        ),
        resolved_tariff=ResolvedTariff(
            contract, tuple(synthetic_reference_spot_series()) if contract.supply.kind == SupplyKind.DYNAMIC else None
        ),
    )
    provider.i_prepare_simulation()
    return provider


def supply_with_additive_components(**energy_part: Any) -> TariffSupply:
    """A supply of the given kind and energy price with the non-energy per-kWh components every contract below shares.

    Markup, grid fee and taxes/levies are added to whatever the energy price of the moment is,
    independently of the supply kind — that is exactly why they belong in a shared builder: each
    test then varies only the *energy* half and the agreement it checks still has to hold with a
    realistic 0.162 EUR/kWh of additive components on top. They are stored separately from the
    energy price because the macroeconomic view strips the tax and levy share (§3.3).
    """
    return TariffSupply(
        **energy_part,
        markup_in_euro_per_kwh=UncertainValue.exact(0.017),
        grid_fee_in_euro_per_kwh=UncertainValue.exact(0.094),
        taxes_and_levies_in_euro_per_kwh=UncertainValue.exact(0.051),
    )


def simulated_prices(provider: TariffProvider) -> list:
    """The price the component publishes in every timestep of the simulated period.

    This is the controller's view of the tariff: what the component writes to its
    purchase-price output each timestep, collected without running the simulator. Every test
    below integrates this series against a constant 1 kWh per timestep and compares the result
    with the bill, so this helper is the "simulation side" of every agreement assertion.
    """
    return published_prices(provider)[0]


def published_prices(provider: TariffProvider) -> Tuple[List[float], List[float]]:
    """The purchase and the injection prices `i_simulate` writes to the two outputs, one value per timestep."""
    for index, output in enumerate(provider.outputs):
        output.global_index = index
    stsv = SingleTimeStepValues(len(provider.outputs))
    purchase: List[float] = []
    injection: List[float] = []
    for step in range(provider.my_simulation_parameters.timesteps):
        provider.i_simulate(step, stsv, False)
        purchase.append(float(stsv.values[provider.price_purchase_output.global_index]))
        injection.append(float(stsv.values[provider.price_injection_output.global_index]))
    return purchase, injection


class TestSimulationPriceEqualsBillingPrice:
    """§8.4: what the controller pays attention to is what the bill charges."""

    def test_flat(self):
        """FLAT: every timestep sees the same all-in price, and the bill is that price x kWh."""
        supply = supply_with_additive_components(kind=SupplyKind.FLAT, working_price_in_euro_per_kwh=UncertainValue.exact(0.21))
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
        bands = [
            TimeOfUseBand(
                name="night",
                price_in_euro_per_kwh=UncertainValue.exact(0.15),
                hours=list(range(6)) + list(range(22, 24)),
            ),
            TimeOfUseBand(
                name="day",
                price_in_euro_per_kwh=UncertainValue.exact(0.28),
                hours=list(range(6, 22)),
            ),
        ]
        supply = supply_with_additive_components(kind=SupplyKind.TIME_OF_USE, bands=bands)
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
        supply = supply_with_additive_components(kind=SupplyKind.DYNAMIC, spot_series="__synthetic__", spot_factor=1.1)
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
    supply = supply_with_additive_components(kind=SupplyKind.FLAT, working_price_in_euro_per_kwh=UncertainValue.exact(0.21))
    capacity_charge = CapacityCharge(
        kind=kind,
        price_in_euro_per_kw=UncertainValue.exact(CAPACITY_PRICE_IN_EURO_PER_KW),
        billing_interval_in_minutes=60,
    )
    return make_provider(replace(make_contract(supply), capacity_charge=capacity_charge), parameters=parameters)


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


class TestTariffProviderSeamIsolationAndResolution:
    """The component imports no economics, and every way to build it resolves the contract to the same prices."""

    REPOSITORY: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: Purchase price at 0 and at 10 o'clock of 1 January and the feed-in rate, in EUR/kWh, by hand: 0.08 + 0.04 *
    #: (sin(-60 degrees) + 0.2) and, at the daily maximum, 0.08 + 0.04 * (1 + 0.2), each plus 0.162 of markup, grid fee
    #: and taxes. Only the catalog contract pays for what is fed in.
    PRICES_AT_0_AND_10_AND_FEED_IN: ClassVar[Dict[str, Tuple[float, float, float]]] = {
        "SYNTHETIC_TEST": (0.215359, 0.290000, 0.0),
        "DE_DYNAMIC_SYNTHETIC_2024": (0.215359, 0.290000, 0.081),
    }

    @staticmethod
    def _write_energy_system(directory: Path, contract_id: str) -> Path:
        """Write an energy-system file whose one component is a provider of the named contract."""
        path = directory / f"tariff_{contract_id}.energy_system.yaml"
        path.write_text(
            "schema_version: 6\n"
            f"name: tariff_{contract_id}\n"
            "setup_kind: demo\n"
            "components:\n"
            "  TariffProvider:\n"
            "    class: hisim.components.tariff_provider.TariffProvider\n"
            "    config:\n"
            f"      tariff_contract_id: {contract_id}\n",
            encoding="utf-8",
        )
        return path

    def test_importing_tariff_provider_loads_no_economics_module(self) -> None:
        """Importing ``hisim.components.tariff_provider`` in a fresh process loads no ``hisim.economics`` module."""
        loaded = Layering.loaded_modules("hisim.components.tariff_provider")
        offending = [
            name for name in loaded if name == "hisim.economics" or name.startswith("hisim.economics.")
        ]
        assert not offending, f"Importing tariff_provider loaded hisim.economics module(s): {offending}"

    @pytest.mark.parametrize("contract_id", ("SYNTHETIC_TEST", "DE_DYNAMIC_SYNTHETIC_2024"))
    def test_python_and_energy_system_builds_publish_the_same_prices(
        self, tmp_path: Path, contract_id: str
    ) -> None:
        """A Python setup, an energy-system file and the record of its run publish the same prices, two of them checked by hand."""
        resolver = DatabaseTariffResolver()
        params_py = SimulationParameters.one_day_only(year=2024, seconds_per_timestep=900)
        py_provider = TariffProvider(
            my_simulation_parameters=params_py,
            config=TariffProviderConfig(
                component_id=ComponentID(name="TariffProvider"),
                tariff_contract_id=contract_id,
            ),
            resolved_tariff=resolver.resolve(contract_id),
        )
        py_provider.i_prepare_simulation()
        purchase, injection = published_prices(py_provider)
        assert len(purchase) == 96
        assert (purchase[0], purchase[40], injection[0]) == pytest.approx(self.PRICES_AT_0_AND_10_AND_FEED_IN[contract_id], abs=2e-6)

        yaml_path = self._write_energy_system(tmp_path, contract_id)
        params_yaml = SimulationParameters.one_day_only(year=2024, seconds_per_timestep=900)
        params_yaml.result_directory = str(tmp_path / f"results_{contract_id}")
        built = build_energy_system(yaml_path, params_yaml, tariff_resolver=resolver)
        yaml_provider = built.wired.component_of("TariffProvider")
        assert isinstance(yaml_provider, TariffProvider)
        yaml_provider.i_prepare_simulation()
        assert published_prices(yaml_provider) == (purchase, injection)

        # Realized record contains only plain serializable config data and re-runs cleanly.
        record_path, _audit, _wire, _params = write_records(built, str(tmp_path / f"rec_{contract_id}"))
        rerun_params = SimulationParameters.one_day_only(year=2024, seconds_per_timestep=900)
        rerun_params.result_directory = str(tmp_path / f"rerun_{contract_id}")
        rebuilt = build_energy_system(record_path, rerun_params, rerun=True, tariff_resolver=resolver)
        rebuilt_provider = rebuilt.wired.component_of("TariffProvider")
        assert isinstance(rebuilt_provider, TariffProvider)
        rebuilt_provider.i_prepare_simulation()
        assert published_prices(rebuilt_provider) == (purchase, injection)

    def test_catalog_contract_without_resolved_tariff_raises_cost_data_error(self, tmp_path: Path) -> None:
        """Requesting a catalog contract without ``resolved_tariff`` or a ``TariffResolver`` fails cleanly."""
        params = SimulationParameters.one_day_only(year=2024, seconds_per_timestep=900)
        config = TariffProviderConfig(
            component_id=ComponentID(name="TariffProvider"),
            tariff_contract_id="DE_DYNAMIC_SYNTHETIC_2024",
        )
        with pytest.raises(CostDataError, match="without a resolved_tariff"):
            TariffProvider(my_simulation_parameters=params, config=config)

        yaml_path = self._write_energy_system(tmp_path, "DE_DYNAMIC_SYNTHETIC_2024")
        with pytest.raises(EnergySystemWiringError) as exc_info:
            build_energy_system(yaml_path, params)
        assert isinstance(exc_info.value.__cause__, CostDataError)

    def test_the_command_line_runs_a_file_with_a_catalog_contract(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """``hisim energy-system run`` resolves the contract through every layer down to the component."""
        parameters = self.REPOSITORY / "simulation_parameters" / "one_day_15min_export.simulation.yaml"
        energy_system = self._write_energy_system(tmp_path, "DE_DYNAMIC_SYNTHETIC_2024")
        results = tmp_path / "results"
        status = cli.main(["energy-system", "run", str(energy_system), str(parameters), "--result-dir", str(results)])
        assert status == 0, capsys.readouterr().err
        assert (results / "finished.flag").is_file()

    def test_database_tariff_resolver_resolves_synthetic_and_catalog_contracts(self) -> None:
        """The reserved id gives the generator's prices, the catalog contract those of its file; an unknown id is refused."""
        resolver = DatabaseTariffResolver()
        synthetic = resolver.resolve("SYNTHETIC_TEST")
        catalog = resolver.resolve("DE_DYNAMIC_SYNTHETIC_2024")
        assert synthetic.contract.id == "SYNTHETIC_TEST"
        assert catalog.contract.id == "DE_DYNAMIC_SYNTHETIC_2024"
        # Hour 0 of 1 January: 0.08 + 0.04 * (sin(-60 degrees) + 0.2) EUR/kWh; the file has six decimals, the generator all.
        generated = synthetic_reference_spot_series()
        assert generated[0] == pytest.approx(0.0533590, abs=1e-7)
        assert synthetic.hourly_spot_prices_in_euro_per_kwh == tuple(generated)
        assert catalog.hourly_spot_prices_in_euro_per_kwh == tuple(round(price, 6) for price in generated)

        with pytest.raises(CostDataError, match="No tariff contract"):
            resolver.resolve("NONEXISTENT_CONTRACT_ID")

    @pytest.mark.parametrize("supply", (
        TariffSupply(kind=SupplyKind.FLAT, spot_series="read_by_nobody"),
        TariffSupply(kind=SupplyKind.TIME_OF_USE, bands=[TimeOfUseBand("all", UncertainValue.exact(0.3))]),
    ), ids=("flat", "time_of_use"))
    def test_a_catalog_contract_without_hourly_prices_resolves_without_a_series(
        self, monkeypatch: pytest.MonkeyPatch, supply: TariffSupply
    ) -> None:
        """Only a DYNAMIC contract makes the resolver read a price file."""
        contract = make_contract(supply)
        monkeypatch.setattr(tariffs, "load_tariff_contract", {contract.id: contract}.__getitem__)
        resolved = DatabaseTariffResolver().resolve(contract.id)
        assert resolved.contract is contract
        assert resolved.hourly_spot_prices_in_euro_per_kwh is None

    def test_the_example_attaches_a_provider_of_a_catalog_contract(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """`attach_tariff_provider` resolves whatever contract its configuration names, as the examples' README says."""
        example = _example("economic_example_heatpump")
        config = TariffProviderConfig(ComponentID(name="TariffProvider"), tariff_contract_id="DE_DYNAMIC_SYNTHETIC_2024")
        monkeypatch.setattr(TariffProviderConfig, "get_default_config", lambda: config)
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
        meter = ElectricityMeter(parameters, ElectricityMeterConfig.preset_standard("ElectricityMeter"))
        added: List[Any] = []
        simulator = SimpleNamespace(wrapped_components=[SimpleNamespace(my_component=meter)], add_component=added.append)
        provider = example.attach_tariff_provider(simulator, parameters)
        assert added == [provider]
        assert provider.contract.id == "DE_DYNAMIC_SYNTHETIC_2024"

    def test_a_resolved_tariff_of_another_contract_is_refused(self) -> None:
        """The config's contract id and the contract handed in must be the same."""
        with pytest.raises(CostDataError, match="carries contract"):
            TariffProvider(
                my_simulation_parameters=SimulationParameters.one_day_only(year=2024, seconds_per_timestep=900),
                config=TariffProviderConfig(ComponentID(name="TariffProvider"), tariff_contract_id="OTHER_ID"),
                resolved_tariff=synthetic_test_resolved_tariff(),
            )


class TestTheProviderReadsThePricesOfTheRunsDays:
    """A run prices each timestep with its own hour of the year, whenever it starts."""

    @staticmethod
    def _numbered_hours(hours: int) -> ResolvedTariff:
        """A contract without additive components whose spot price of hour n is n / 1000 EUR/kWh."""
        contract = make_contract(TariffSupply(kind=SupplyKind.DYNAMIC, spot_series="numbered"))
        return ResolvedTariff(contract, tuple(hour / 1000.0 for hour in range(hours)))

    @classmethod
    def _prepared(cls, hours: int, parameters: SimulationParameters) -> TariffProvider:
        """A provider of the numbered prices, prepared for the run."""
        tariff = cls._numbered_hours(hours)
        config = TariffProviderConfig(ComponentID(name="TariffProvider"), tariff_contract_id=tariff.contract.id)
        provider = TariffProvider(my_simulation_parameters=parameters, config=config, resolved_tariff=tariff)
        provider.i_prepare_simulation()
        return provider

    def test_a_july_run_reads_july(self) -> None:
        """1 July 2021 starts at hour 181 * 24 = 4344, and every hourly price holds for four quarters of an hour."""
        prices = simulated_prices(self._prepared(8760, SimulationParameters.one_week_july(year=2021, seconds_per_timestep=900)))
        assert prices[:5] == pytest.approx([4.344] * 4 + [4.345])
        assert prices[-1] == pytest.approx(4.344 + 0.167)

    @pytest.mark.parametrize("seconds_per_timestep", (60, 900, 3600))
    def test_a_july_week_of_the_shipped_contract_has_the_mean_price_of_these_hours(self, seconds_per_timestep: int) -> None:
        """0.162 EUR/kWh of markup, grid fee and taxes on the mean of the 168 spot prices from hour 4344 on, at every step length.

        The daily sine sums to zero over whole days, so the spot mean is by hand 0.08 + 0.04 * 0.2 * cos(2 pi * 4427.5 /
        8760) = 0.07201 EUR/kWh; a week read from 1 January on would give 0.08798.
        """
        contract_id = "DE_DYNAMIC_SYNTHETIC_2024"
        provider = TariffProvider(
            my_simulation_parameters=SimulationParameters.one_week_july(year=2021, seconds_per_timestep=seconds_per_timestep),
            config=TariffProviderConfig(ComponentID(name="TariffProvider"), tariff_contract_id=contract_id),
            resolved_tariff=DatabaseTariffResolver().resolve(contract_id),
        )
        provider.i_prepare_simulation()
        prices = simulated_prices(provider)
        assert sum(prices) / len(prices) == pytest.approx(0.162 + 0.07201, abs=1e-5)

    @pytest.mark.parametrize("hours", (8760, 8784))
    def test_a_july_run_of_a_leap_year_reads_one_day_later(self, hours: int) -> None:
        """1 July 2024 is day 183, so it starts at hour 182 * 24 = 4368, in a series of 365 days as in one of 366."""
        prices = simulated_prices(self._prepared(hours, SimulationParameters.one_week_july(year=2024, seconds_per_timestep=3600)))
        assert (prices[0], prices[-1]) == pytest.approx((4.368, 4.368 + 0.167))

    def test_the_last_day_of_a_leap_year_needs_8784_prices_and_no_other_year_takes_them(self) -> None:
        """8784 prices serve all of 2024; 8760 do not reach its 31 December, and 8784 do not belong to 2021."""
        leap_year = SimulationParameters.full_year(year=2024, seconds_per_timestep=3600)
        assert simulated_prices(self._prepared(8784, leap_year))[-1] == pytest.approx(8.783)
        with pytest.raises(WindowOffsetError, match="2024 is a leap year"):
            self._prepared(8760, leap_year)
        with pytest.raises(CostDataError, match="those of a leap year, which 2021 is not"):
            self._prepared(8784, SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600))

    def test_time_of_use_hours_are_those_of_the_run_whatever_the_machines_time_zone(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """On a machine in Berlin a summer day of a full-year run changes its band at 6:00 of the run's clock, not at 5:00."""
        bands = [TimeOfUseBand("night", UncertainValue.exact(0.15), hours=list(range(6))), TimeOfUseBand("day", UncertainValue.exact(0.28))]
        contract = make_contract(TariffSupply(kind=SupplyKind.TIME_OF_USE, bands=bands))
        first_hour_of_july = 181 * 24
        try:
            with monkeypatch.context() as context:
                context.setenv("TZ", "Europe/Berlin")
                time.tzset()
                provider = make_provider(contract, parameters=SimulationParameters.full_year(year=2021, seconds_per_timestep=3600))
                prices = simulated_prices(provider)
        finally:
            time.tzset()  # the environment is restored by now, so this is the machine's own zone again
        assert prices[first_hour_of_july + 4:first_hour_of_july + 7] == [0.15, 0.15, 0.28]
