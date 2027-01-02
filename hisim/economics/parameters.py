"""Economic parameters of the lifecycle cost evaluation: the assumptions, not the data.

`EconomicParameters` holds horizon, interest, escalation rates, the CO2 scenario, the country and the data paths;
prices, lifetimes and subsidy rules live in the data files. One instance travels with a run into `EvaluationInputs`,
onto every `LifecycleCostResult` and into `economic_inputs.json`, so a stored result can be re-priced without
re-simulating. Scenario axes vary these fields.
"""

from __future__ import annotations

import math
import numbers
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, ClassVar, Dict, Mapping, Optional, Tuple

from hisim.contracts.provenance import StatedProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.codec import DataclassCodec, EnumSpelling, contract_field
from hisim.economics.timeline import discount_factor
from hisim.loadtypes import ComponentType


@dataclass(frozen=True)
class StatedEnergyPrice:
    """The year-1 price terms a plan states for one carrier, in place of the database's.

    A household often knows its own gas or electricity price better than a national average. Each field is optional and
    replaces only its half of the flat contract built from the price entry (`calculators/energy.py`); None keeps the
    database value.

    The working price is the all-in year-1 price per kWh, carbon included. For a carrier with `co2_price_exposure > 0`
    the engine books carbon separately from the CO2 price path, so it subtracts that component's year-1 value (exposure
    x emission factor x CO2 price) and bills the rest as working price: year 1 costs exactly the stated price. For
    `ELECTRICITY_FEED_IN` the working price is the remuneration per kWh sold, and there is no standing charge. The
    standing charge replaces the fixed annual charge and escalates with the general rate.

    Args:
        working_price_in_euro_per_kwh: The all-in year-1 working price, or None to keep the database's.
        standing_charge_in_euro_per_year: The fixed annual charge, or None to keep the database's.
    """

    #: The JSON key of the working price, in `EconomicParameters.to_dict` and in a plan's block.
    WORKING_PRICE_KEY: ClassVar[str] = "working_price_in_euro_per_kwh"

    #: The JSON key of the standing charge.
    STANDING_CHARGE_KEY: ClassVar[str] = "standing_charge_in_euro_per_year"

    #: Why `ELECTRICITY_FEED_IN` states no standing charge, for every message that refuses one.
    NO_FEED_IN_STANDING_CHARGE: ClassVar[str] = "the feed-in carrier is a remuneration per kWh sold and has no standing charge"

    working_price_in_euro_per_kwh: Optional[UncertainValue] = None
    standing_charge_in_euro_per_year: Optional[UncertainValue] = None


@dataclass
class EconomicParameters:
    """Assumptions of the lifecycle cost evaluation (annuity method, VDI 2067 / DIN EN 15459).

    All rates are nominal and results are nominal euros discounted to year 0; supply real rates consistently for a real
    calculation. `EconomicParameters()` is a complete baseline: 20-year horizon, 3 % interest, 2 % general escalation,
    "central" CO2 path, 250 EUR/t damage cost. An unset per-carrier or per-asset-class escalation rate falls back to
    the country's `escalation_defaults_<COUNTRY>.json`, then to the general rate. `country` and the data
    paths cannot be changed by scenario overlays, so a sweep never switches datasets.

    `stated_origins` says, per field, where the builder of the record took a value from (cost provenance spec D20):
    the staged command states every assumption its `--parameters` block sets as a CONFIG_OVERRIDE naming the key.
    The ledger records a stated field with that origin, also when its value equals the engine's default. A field
    nobody states is recorded by comparing it with the default: ENGINE_DEFAULT when equal, else the caller's
    CONFIG_OVERRIDE (`engine_defaults.EngineDefaults.record_for`).
    """

    #: The year whose prices a non-staged evaluation without a stated price year reads (moved up to the country's
    #: earliest covered device year if later): the year of the reviewed cost rows (owner decision of 2026-12-27,
    #: bead hisim-audit-hp-pv-tank-capex-y6z7). The weather and the calendar of the simulation say nothing about
    #: the prices; a staged plan uses its stated `plan_start_year` instead, or is refused when neither is stated.
    DEFAULT_PRICE_BASIS_YEAR: ClassVar[int] = 2026

    observation_period_in_years: int = 20
    # Nominal calculation interest rate (discount rate).
    interest_rate: float = 0.03
    # General price change for maintenance/operation-related costs.
    general_price_escalation_rate: float = 0.02
    # Per-carrier nominal energy price escalation rates. Unset carriers fall back to the country's
    # escalation defaults file (§3.5), then to `general_price_escalation_rate`.
    energy_price_escalation_rates: Dict[EnergyCarrier, float] = field(default_factory=dict)
    # Escalation applied to feed-in remuneration (EEG-style tariffs are nominally fixed -> 0.0).
    feed_in_escalation_rate: float = 0.0
    # Investment price change rate for replacements.
    investment_price_escalation_rate: float = 0.02
    # Per-asset-class overrides for diverging technology trajectories. Unset classes fall back to
    # the country defaults file (§3.5), then to `investment_price_escalation_rate`.
    investment_price_escalation_rates: Dict[ComponentType, float] = field(default_factory=dict)
    # Named CO2-price trajectory (§3.5); "none" disables explicit carbon pricing.
    co2_price_scenario: str = "central"
    # CO2 damage cost for the macroeconomic perspective (UBA recommendation ~250 EUR/t).
    co2_damage_cost_in_euro_per_ton: float = 250.0
    # Price basis year for database lookups. None means nobody stated one: a staged plan then takes its start year
    # when stated (otherwise the plan is refused), any other evaluation `DEFAULT_PRICE_BASIS_YEAR`, moved up to the
    # country's earliest covered device year if later (`evaluator.effective_price_basis_year`).
    price_basis_year: Optional[int] = None
    country: str = "DE"
    apply_subsidies: bool = True  # default for perspectives that don't override it
    cost_database_path: Optional[str] = None
    subsidy_catalog_path: Optional[str] = None
    # Escalation of spot-price spreads / flexibility value (§8.5); None = carrier escalation rate.
    spread_escalation_rate: Optional[float] = None
    # Escalation of grid fees / capacity charges (§8.5); None = general escalation rate.
    grid_fee_escalation_rate: Optional[float] = None
    # Anyway-cost (Sowieso-Kosten) threshold in remaining-life years (§4.1).
    anyway_threshold_years: float = 2.0
    # Opt-in for rebilling a load profile under a tariff it was not simulated with (§4.6).
    allow_counterfactual_billing: bool = False
    # Year-1 price terms a plan states per carrier in place of the database's; a carrier absent
    # here is priced from `energy_prices_<COUNTRY>.json`. See `StatedEnergyPrice` for what the
    # working price means (all-in, carbon included).
    energy_prices: Dict[EnergyCarrier, StatedEnergyPrice] = field(default_factory=dict)
    # Where the builder took a value from, by field name (`STATABLE_FIELDS`); a field without one is recorded by
    # comparing it with its default.
    stated_origins: Dict[str, StatedProvenance] = field(default_factory=dict)

    #: The bounds of the horizon and the interest rate; the staged command's parameter block refuses a value outside them as well.
    SHORTEST_OBSERVATION_PERIOD_IN_YEARS: ClassVar[int] = 1
    INTEREST_RATE_ABOVE: ClassVar[float] = -1.0
    #: Every rate is a fraction, 0.03 for 3 %. A 3 would be 300 % a year, which is always a percentage written as a number.
    RATE_BELOW: ClassVar[float] = 1.0
    #: The fields `stated_origins` may name: the assumptions the ledger records with a value.
    STATABLE_FIELDS: ClassVar[Tuple[str, ...]] = (
        "observation_period_in_years",
        "interest_rate",
        "general_price_escalation_rate",
        "energy_price_escalation_rates",
        "feed_in_escalation_rate",
        "investment_price_escalation_rate",
        "investment_price_escalation_rates",
        "co2_damage_cost_in_euro_per_ton",
        "spread_escalation_rate",
        "grid_fee_escalation_rate",
        "anyway_threshold_years",
        "energy_prices",
    )
    #: The key of `stated_origins` in `to_dict`; written only when a field is stated, so older files stay alike.
    STATED_ORIGINS_KEY: ClassVar[str] = "stated_origins"

    def __post_init__(self) -> None:
        """Check the conditions that would make discounting or the annuity meaningless, and the stated-price rule.

        Other odd input (a negative escalation rate, an unknown CO2 scenario, a country without data) is legitimate or
        caught later by the data loaders.

        Raises:
            ValueError: If the observation period is not a whole number >= 1, the interest rate is non-finite or
                <= -1.0, a rate is 1.0 or more, a standing charge is stated for `ELECTRICITY_FEED_IN`, or
                `stated_origins` names a field outside `STATABLE_FIELDS` or holds something other than a
                `StatedProvenance`.
        """
        horizon: Any = self.observation_period_in_years
        if isinstance(horizon, bool) or not isinstance(horizon, numbers.Integral) or horizon < self.SHORTEST_OBSERVATION_PERIOD_IN_YEARS:
            raise ValueError(f"observation_period_in_years must be >= {self.SHORTEST_OBSERVATION_PERIOD_IN_YEARS}.")
        try:
            finite_interest = math.isfinite(self.interest_rate)
        except (TypeError, OverflowError):
            finite_interest = False
        if isinstance(self.interest_rate, bool) or not finite_interest or not self.interest_rate > self.INTEREST_RATE_ABOVE:
            raise ValueError(f"interest_rate must be > {self.INTEREST_RATE_ABOVE * 100:.0f} %.")
        for name, rate in self._rates().items():
            if rate >= self.RATE_BELOW:
                raise ValueError(f"{name} is {rate:g}, which is {rate * 100:g} % a year; a rate is a fraction, 0.03 for 3 %.")
        feed_in = self.energy_prices.get(EnergyCarrier.ELECTRICITY_FEED_IN)
        if feed_in is not None and feed_in.standing_charge_in_euro_per_year is not None:
            raise ValueError(f"energy_prices states a standing charge for ELECTRICITY_FEED_IN; {StatedEnergyPrice.NO_FEED_IN_STANDING_CHARGE}.")
        unknown = sorted(set(self.stated_origins) - set(self.STATABLE_FIELDS))
        if unknown:
            raise ValueError(f"EconomicParameters.stated_origins names {unknown}; it may name {list(self.STATABLE_FIELDS)}.")
        if not all(isinstance(statement, StatedProvenance) for statement in self.stated_origins.values()):
            raise ValueError("EconomicParameters.stated_origins must map each field to a StatedProvenance.")

    def _rates(self) -> Dict[str, float]:
        """Return every stated yearly rate by its name, e.g. ``{"interest_rate": 0.03, "energy_price_escalation_rates.ELECTRICITY": 0.02}``."""
        rates: Dict[str, Optional[float]] = {
            "interest_rate": self.interest_rate,
            "general_price_escalation_rate": self.general_price_escalation_rate,
            "feed_in_escalation_rate": self.feed_in_escalation_rate,
            "investment_price_escalation_rate": self.investment_price_escalation_rate,
            "spread_escalation_rate": self.spread_escalation_rate,
            "grid_fee_escalation_rate": self.grid_fee_escalation_rate,
            **{f"energy_price_escalation_rates.{carrier.value}": rate for carrier, rate in self.energy_price_escalation_rates.items()},
            **{f"investment_price_escalation_rates.{asset.value}": rate for asset, rate in self.investment_price_escalation_rates.items()},
        }
        return {name: rate for name, rate in rates.items() if rate is not None}

    def discount_factor(self, year: int) -> float:
        """Return ``1 / (1 + i)**year`` at this interest rate, via `timeline.discount_factor`.

        Year 0 is the investment date (end-of-year convention), so year 0 yields exactly 1.0.
        """
        return discount_factor(self.interest_rate, year)

    def annuity_factor(self) -> float:
        """Return the annuity factor over the horizon, ``i(1+i)^T / ((1+i)^T - 1)``; 1/T for a zero interest rate.

        It turns a net present cost into the equivalent annual cost, the headline KPI; it is the capital
        recovery factor of VDI 2067-1. At i = 0 the formula is 0/0 and the limit spreads the NPV evenly.
        """
        interest = self.interest_rate
        years = self.observation_period_in_years
        if interest == 0.0:
            return 1.0 / years
        return interest * (1.0 + interest) ** years / ((1.0 + interest) ** years - 1.0)

    def to_dict(self) -> Dict[str, Any]:
        """Return the parameters as a JSON-serializable dict, one key per field.

        Rate-dict and energy-price keys are serialized as enum values (``"HeatPump"``, ``"NATURAL_GAS"``), which
        :meth:`from_dict` reads back by value or member name. ``stated_origins`` is omitted when empty.
        """
        return ParameterCodecs.ECONOMIC_PARAMETERS.as_json(self)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "EconomicParameters":
        """Rebuild a parameter record from a mapping such as :meth:`to_dict` wrote or a hand-written parameters file.

        Rate-dict keys are converted back to enum members by value or name. An omitted field keeps its default, so a
        subset is valid input. Unknown keys are refused.

        Args:
            raw: The mapping to read.

        Returns:
            The parameter record, validated by `__post_init__`.

        Raises:
            ValueError: If a key is not a field, a rate dict is present but not a mapping, or a rate-dict key names no
                enum member.
        """
        return ParameterCodecs.ECONOMIC_PARAMETERS.from_json(raw)


class ParameterCodecs:
    """How :class:`StatedEnergyPrice` and :class:`EconomicParameters` stand in a file; rate keys may be written by hand under either spelling."""

    STATED_ENERGY_PRICE: ClassVar[DataclassCodec[StatedEnergyPrice]] = DataclassCodec(
        StatedEnergyPrice, omit_empty_fields=(StatedEnergyPrice.WORKING_PRICE_KEY, StatedEnergyPrice.STANDING_CHARGE_KEY)
    )
    _OPTIONS: ClassVar[Mapping[str, Any]] = MappingProxyType({
        "omit_empty_fields": (EconomicParameters.STATED_ORIGINS_KEY,),
        "enum_spellings": {
            "energy_price_escalation_rates": EnumSpelling.VALUE_OR_NAME,
            "investment_price_escalation_rates": EnumSpelling.VALUE_OR_NAME,
            "energy_prices": EnumSpelling.VALUE_OR_NAME,
        },
        "nested": {StatedEnergyPrice: STATED_ENERGY_PRICE.as_field(), StatedProvenance: contract_field(StatedProvenance)},
    })
    #: A parameters file a person writes: a key left out keeps the engine's default.
    ECONOMIC_PARAMETERS: ClassVar[DataclassCodec[EconomicParameters]] = DataclassCodec(EconomicParameters, **_OPTIONS)
    #: The parameters in ``lifecycle_costs.json``, which HiSim writes with every key.
    STORED_PARAMETERS: ClassVar[DataclassCodec[EconomicParameters]] = DataclassCodec(EconomicParameters, requires_every_key=True, **_OPTIONS)
