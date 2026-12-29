"""The staged command's parameter vocabulary: the `parameters` block of `economics_result.json`, read and written.

`StagedParameters.from_mapping` validates a `--parameters` file in the document's own key names (`horizon_years`,
`perspective_id`, `financing`, `subsidy_mode`, ...) through declarative Pydantic v2 models onto the engine's
`EconomicParameters`, and `StagedParameters.to_document_block` writes the block back in the same shape, so a document's
block fed back in gives the same run. There is no default country: the country is the one the stages were priced under.
Validation faults are collected in one pass and mapped onto `ParameterProblem` rows; the CLI writes them to
`problems.json` with exit 2.

Example::

    parsed = StagedParameters.from_mapping({"horizon_years": 20, "subsidy_mode": "full"}, stored=stage_parameters)
    parameters, perspective = parsed.applied_to(bundle_perspective)
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Annotated, Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple, Type, TypeVar, Union

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PlainValidator,
    ValidationError,
    ValidationInfo,
    create_model,
    field_validator,
    model_validator,
)

from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.financing import FinancingPlan
from hisim.economics.parameters import EconomicParameters, StatedEnergyPrice
from hisim.economics.perspectives import Perspective, SubsidyMode, SubsidyModeKind
from hisim.economics.plain_messages import PlainMessages
from hisim.economics.results import RateOrigin


class ParameterKeys:
    """Every key name the staged parameter block uses, on input and on output.

    `ParameterKeys` is the shared vocabulary for the document writer and the problem tables; the Pydantic input models
    declare matching field identifiers and `test_staged_parameters.py` holds the two lists to each other. The mapping
    onto `EconomicParameters` and `FinancingPlan` fields lives in `ParameterKeys.ENGINE_FIELDS` and
    `ParameterKeys.LOAN_FIELDS`.

    Example::

        ParameterKeys.HORIZON_YEARS in ParameterKeys.ACCEPTED
    """

    #: Observation period in years; maps to ``EconomicParameters.observation_period_in_years``.
    HORIZON_YEARS: ClassVar[str] = "horizon_years"

    #: Nominal calculation interest rate; maps to ``EconomicParameters.interest_rate``.
    INTEREST_RATE: ClassVar[str] = "interest_rate"

    #: ISO-2 country code deciding the price data and the subsidy catalogue.
    COUNTRY: ClassVar[str] = "country"

    #: Price basis year of the database lookups. A null says nothing: the stages' year when they
    #: state one, else the plan's start year (:attr:`PLAN_START_YEAR`) clamped to the earliest year
    #: the country's device data covers (see :func:`~hisim.economics.evaluator.effective_price_basis_year`).
    PRICE_BASIS_YEAR: ClassVar[str] = "price_basis_year"

    #: The calendar year the plan starts in: year 0 of the horizon. Every
    #: calendar year the document publishes is this plus the relative year, and none is published
    #: without it. An assumption of the reader, not a fact of the stages.
    PLAN_START_YEAR: ClassVar[str] = "plan_start_year"

    #: Id of the perspective the plan is priced under.
    PERSPECTIVE_ID: ClassVar[str] = "perspective_id"

    #: Whether the subsidy catalogue is applied at all: ``full`` or ``none``.
    SUBSIDY_MODE: ClassVar[str] = "subsidy_mode"

    #: Cash or one annuity loan per buying stage.
    FINANCING: ClassVar[str] = "financing"

    #: The reader's quoted prices, one per measure of a stage: a list of
    #: ``{"stage", "measure_id", "amount_in_euro", "source"}``.
    INVESTMENT_OVERRIDES: ClassVar[str] = "investment_overrides"

    #: The stage index a quote is for, inside one :attr:`INVESTMENT_OVERRIDES` entry.
    OVERRIDE_STAGE: ClassVar[str] = "stage"

    #: The catalogue measure a quote is for.
    OVERRIDE_MEASURE_ID: ClassVar[str] = "measure_id"

    #: The quoted total in euro, installed: a positive number, exact.
    OVERRIDE_AMOUNT: ClassVar[str] = "amount_in_euro"

    #: Where the quote comes from, as the reader states it; echoed on the priced subject.
    OVERRIDE_SOURCE: ClassVar[str] = "source"

    #: The escalation rates, as a nested block.
    ESCALATION: ClassVar[str] = "escalation"

    #: The year-1 price terms stated per carrier, as a nested block.
    ENERGY_PRICES: ClassVar[str] = "energy_prices"

    #: Where each echoed energy rate and price came from. Written by a document, accepted and
    #: ignored on input: it describes the run, it is not an assumption a caller may state.
    ORIGINS: ClassVar[str] = "origins"

    #: Under :attr:`ORIGINS`: the years every amount of the document was escalated between, written
    #: only when ``plan_start_year`` differs from ``price_basis_year``.
    PRICE_LEVEL: ClassVar[str] = "price_level"

    #: Under :attr:`PRICE_LEVEL`: the year the prices were read at, the price basis year.
    PRICE_LEVEL_FROM: ClassVar[str] = "from_year"

    #: Under :attr:`PRICE_LEVEL`: the year whose money the amounts are in, the plan's start year.
    PRICE_LEVEL_TO: ClassVar[str] = "to_year"

    #: Which catalogue produced a document. Accepted and ignored on input (see the class docstring
    #: of :class:`StagedParameters`): the catalogue comes from the shipped directory or from
    #: ``--subsidy-catalog``.
    SUBSIDY_CATALOG: ClassVar[str] = "subsidy_catalog"

    #: The year of the weather the stages were simulated with (the ``weather_year`` of their
    #: ``economic_inputs.json``), or null when it is not known. Accepted and ignored on input: it is a
    #: fact of the stages, not an assumption a caller may state. It dates nothing in the document; the
    #: plan's calendar is :attr:`PLAN_START_YEAR`.
    WEATHER_YEAR: ClassVar[str] = "weather_year"

    #: General price escalation, inside :attr:`ESCALATION`.
    ESCALATION_GENERAL: ClassVar[str] = "general"

    #: Investment price escalation, inside :attr:`ESCALATION`.
    ESCALATION_INVESTMENT: ClassVar[str] = "investment"

    #: Feed-in remuneration escalation, inside :attr:`ESCALATION`.
    ESCALATION_FEED_IN: ClassVar[str] = "feed_in"

    #: Per-carrier energy price escalation, inside :attr:`ESCALATION`.
    ESCALATION_ENERGY: ClassVar[str] = "energy"

    #: The all-in year-1 working price in EUR/kWh, inside one carrier of :attr:`ENERGY_PRICES`;
    #: for ``ELECTRICITY_FEED_IN`` the feed-in remuneration per kWh sold.
    PRICE_WORKING: ClassVar[str] = StatedEnergyPrice.WORKING_PRICE_KEY

    #: The fixed annual charge in EUR/a, inside one carrier of :attr:`ENERGY_PRICES`.
    PRICE_STANDING: ClassVar[str] = StatedEnergyPrice.STANDING_CHARGE_KEY

    #: The three keys of a price band, in the document's spelling.
    BAND_KEYS: ClassVar[Tuple[str, ...]] = ("min", "best", "max")

    #: Cash or loan, inside :attr:`FINANCING`.
    FINANCING_KIND: ClassVar[str] = "kind"

    #: Share of the year-0 net investment that is borrowed, inside :attr:`FINANCING`.
    FINANCING_SHARE: ClassVar[str] = "financed_share"

    #: Nominal loan interest rate, inside :attr:`FINANCING`.
    FINANCING_INTEREST_RATE: ClassVar[str] = "nominal_interest_rate"

    #: Loan term in years, inside :attr:`FINANCING`.
    FINANCING_TERM: ClassVar[str] = "term_in_years"

    #: Every key the top-level block accepts, in the order the document writes them.
    ACCEPTED: ClassVar[Tuple[str, ...]] = (
        HORIZON_YEARS,
        INTEREST_RATE,
        COUNTRY,
        PRICE_BASIS_YEAR,
        PLAN_START_YEAR,
        WEATHER_YEAR,
        PERSPECTIVE_ID,
        SUBSIDY_MODE,
        FINANCING,
        ESCALATION,
        ENERGY_PRICES,
        INVESTMENT_OVERRIDES,
        SUBSIDY_CATALOG,
        ORIGINS,
    )

    #: Former key names of the top-level block, with the sentence that says what became of each.
    #: They are refused as ``parameters.unknown_key`` with that sentence as the message.
    RENAMED: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "simulation_year": (
                "'simulation_year' was renamed `weather_year` in schema version 5 (renovisorissues #57): "
                "it is the year of the stages' weather, accepted and ignored on input. The calendar "
                "years of the rows are dated by `plan_start_year`."
            ),
        }
    )

    #: Every key one :attr:`INVESTMENT_OVERRIDES` entry has, all of them required.
    ACCEPTED_OVERRIDE: ClassVar[Tuple[str, ...]] = (OVERRIDE_STAGE, OVERRIDE_MEASURE_ID, OVERRIDE_AMOUNT, OVERRIDE_SOURCE)

    #: Every key the :attr:`ESCALATION` block accepts.
    ACCEPTED_ESCALATION: ClassVar[Tuple[str, ...]] = (ESCALATION_GENERAL, ESCALATION_INVESTMENT, ESCALATION_FEED_IN, ESCALATION_ENERGY)

    #: Every key one carrier of the :attr:`ENERGY_PRICES` block accepts; the standing charge is
    #: meaningless for ``ELECTRICITY_FEED_IN`` and is refused there.
    ACCEPTED_ENERGY_PRICE: ClassVar[Tuple[str, ...]] = (PRICE_WORKING, PRICE_STANDING)

    #: Every key the :attr:`FINANCING` block accepts; the three loan fields are meaningless for a
    #: cash purchase and are refused there.
    ACCEPTED_FINANCING: ClassVar[Tuple[str, ...]] = (FINANCING_KIND, FINANCING_SHARE, FINANCING_INTEREST_RATE, FINANCING_TERM)

    #: Where a key stands in the block -> the field of ``EconomicParameters`` it sets, for the assumptions the cost
    #: ledger records with their origin. The country and the price basis year are the stages' and not among them.
    ENGINE_FIELDS: ClassVar[Mapping[Tuple[str, ...], str]] = MappingProxyType(
        {
            (HORIZON_YEARS,): "observation_period_in_years",
            (INTEREST_RATE,): "interest_rate",
            (ESCALATION, ESCALATION_GENERAL): "general_price_escalation_rate",
            (ESCALATION, ESCALATION_INVESTMENT): "investment_price_escalation_rate",
            (ESCALATION, ESCALATION_FEED_IN): "feed_in_escalation_rate",
            (ESCALATION, ESCALATION_ENERGY): "energy_price_escalation_rates",
            (ENERGY_PRICES,): "energy_prices",
        }
    )

    #: Where a key stands in ``financing`` -> the field of ``FinancingPlan`` it sets, for a loan.
    LOAN_FIELDS: ClassVar[Mapping[Tuple[str, ...], str]] = MappingProxyType(
        {
            (FINANCING, FINANCING_SHARE): "financed_share",
            (FINANCING, FINANCING_INTEREST_RATE): "nominal_interest_rate",
            (FINANCING, FINANCING_TERM): "term_in_years",
        }
    )

    #: The dotted path the top-level block is reported under in ``problems.json``.
    ROOT_PATH: ClassVar[str] = "parameters"

    @staticmethod
    def at(source: Any, path: Tuple[str, ...]) -> Any:
        """Return the value at `path` inside nested mappings or input models, or None when absent.

        Example: ``ParameterKeys.at({"escalation": {"general": 0.02}}, ("escalation", "general")) == 0.02``.

        Args:
            source: A raw parameter mapping or a validated input model.
            path: Key names from the top-level block down to the field.
        """
        value: Any = source
        for key in path:
            if isinstance(value, Mapping):
                value = value.get(key)
            elif isinstance(value, BaseModel):
                value = getattr(value, key, None)
            else:
                return None
        return value


class StatedPriceBounds:
    """The ranges a stated energy price must lie in: typo guards, not market limits.

    Each bound is wide enough for any household bill in the shipped countries and narrow enough to catch a price in
    cents instead of euros, a price per MWh, or a monthly charge typed as annual. A value outside is refused as
    `parameters.energy_prices.<CARRIER>.<field>.invalid`.

    Example::

        StatedPriceBounds.WORKING_PRICE_MAXIMUM_IN_EURO_PER_KWH == 2.0
    """

    #: A working price is strictly positive: a free purchase is not a price anyone pays.
    WORKING_PRICE_ABOVE_IN_EURO_PER_KWH: ClassVar[float] = 0.0

    #: And at most 2 EUR/kWh, several times the dearest retail price in the shipped data.
    WORKING_PRICE_MAXIMUM_IN_EURO_PER_KWH: ClassVar[float] = 2.0

    #: A feed-in rate may be zero (export unpaid) but not negative.
    FEED_IN_MINIMUM_IN_EURO_PER_KWH: ClassVar[float] = 0.0

    #: And at most 1 EUR/kWh.
    FEED_IN_MAXIMUM_IN_EURO_PER_KWH: ClassVar[float] = 1.0

    #: A standing charge may be zero but not negative.
    STANDING_CHARGE_MINIMUM_IN_EURO_PER_YEAR: ClassVar[float] = 0.0

    #: And at most 5,000 EUR a year.
    STANDING_CHARGE_MAXIMUM_IN_EURO_PER_YEAR: ClassVar[float] = 5000.0


class PlanYearBounds:
    """The range `plan_start_year` must lie in: a typo guard, not a statement about plans.

    It catches a two-digit year, a year with a digit too many and a relative year typed where a calendar year belongs.
    A value outside is refused as `parameters.plan_start_year.invalid`.

    Example::

        PlanYearBounds.MINIMUM <= 2026 <= PlanYearBounds.MAXIMUM
    """

    #: The earliest calendar year a plan may start in.
    MINIMUM: ClassVar[int] = 1900

    #: The latest calendar year a plan may start in.
    MAXIMUM: ClassVar[int] = 2100


class EchoOrigin(enum.Enum):
    """Where an echoed energy rate or price came from, as `parameters.origins` spells it.

    A per-carrier escalation rate is `stated` (the plan's assumptions name it), `country_default` (the country's
    `escalation_defaults_<COUNTRY>.json`) or `general` (the general escalation rate). A price field is `stated` or
    `database` (the price entry at the price basis year). `plan_start_year` appears only under
    `origins.price_basis_year`, when neither the stages nor the parameters stated a price basis year and the plan's
    start year supplied it.

    Example::

        EchoOrigin.of_rate(RateOrigin.COUNTRY_DEFAULTS) is EchoOrigin.COUNTRY_DEFAULT
    """

    STATED = "stated"
    COUNTRY_DEFAULT = "country_default"
    GENERAL = "general"
    DATABASE = "database"
    PLAN_START_YEAR = "plan_start_year"

    @classmethod
    def of_rate(cls, origin: RateOrigin) -> "EchoOrigin":
        """Return the echo spelling of one step of the escalation fallback chain.

        Args:
            origin: The step that produced the rate.

        Returns:
            `STATED` for a configured rate, `COUNTRY_DEFAULT` for the defaults file, `GENERAL` for the general-rate
                fallback.
        """
        return {RateOrigin.CONFIGURATION: cls.STATED, RateOrigin.COUNTRY_DEFAULTS: cls.COUNTRY_DEFAULT, RateOrigin.GENERAL_FALLBACK: cls.GENERAL}[origin]


@dataclass(frozen=True)
class EchoedPrice:
    """The year-1 price terms one carrier was priced at, as the document echoes them.

    Args:
        working_price_in_euro_per_kwh: The all-in year-1 working price (carbon included), or the feed-in rate for
            `ELECTRICITY_FEED_IN`; None when unknown.
        working_price_origin: Where the working price came from.
        standing_charge_in_euro_per_year: The fixed annual charge; None for the feed-in carrier and when unknown.
        standing_charge_origin: Where the standing charge came from.
    """

    working_price_in_euro_per_kwh: Optional[UncertainValue] = None
    working_price_origin: Optional[EchoOrigin] = None
    standing_charge_in_euro_per_year: Optional[UncertainValue] = None
    standing_charge_origin: Optional[EchoOrigin] = None

    def fields(self) -> List[Tuple[str, UncertainValue, EchoOrigin]]:
        """The known fields, as ``(key, value, origin)`` in the order the document writes them."""
        known: List[Tuple[str, UncertainValue, EchoOrigin]] = []
        for key, value, origin in (
            (ParameterKeys.PRICE_WORKING, self.working_price_in_euro_per_kwh, self.working_price_origin),
            (ParameterKeys.PRICE_STANDING, self.standing_charge_in_euro_per_year, self.standing_charge_origin),
        ):
            if value is not None and origin is not None:
                known.append((key, value, origin))
        return known


@dataclass(frozen=True)
class EnergyEcho:
    """The per-carrier escalation rates and year-1 prices a plan was priced with.

    This is what `parameters.escalation.energy`, `parameters.energy_prices` and `parameters.origins` publish: the
    values actually used for every carrier a stage bills or the plan names, and where each came from. The staged
    evaluator resolves it against the cost database; `stated_only` is the fallback for a caller with parameters but no
    priced plan.

    Args:
        rates: Carrier -> `(nominal annual rate, origin)`.
        prices: Carrier -> the echoed price terms.
    """

    rates: Mapping[EnergyCarrier, Tuple[float, EchoOrigin]]
    prices: Mapping[EnergyCarrier, EchoedPrice]

    @classmethod
    def stated_only(cls, parameters: EconomicParameters) -> "EnergyEcho":
        """Return the echo of what the parameters state, without a database to resolve the rest.

        Args:
            parameters: The assumptions.

        Returns:
            The stated per-carrier rates and price fields, each with origin `stated`.
        """
        prices: Dict[EnergyCarrier, EchoedPrice] = {}
        for carrier, stated in parameters.energy_prices.items():
            working, standing = stated.working_price_in_euro_per_kwh, stated.standing_charge_in_euro_per_year
            prices[carrier] = EchoedPrice(
                working_price_in_euro_per_kwh=working,
                working_price_origin=EchoOrigin.STATED if working is not None else None,
                standing_charge_in_euro_per_year=standing,
                standing_charge_origin=EchoOrigin.STATED if standing is not None else None,
            )
        return cls(
            rates={carrier: (rate, EchoOrigin.STATED) for carrier, rate in parameters.energy_price_escalation_rates.items()},
            prices=prices,
        )


class SubsidyModeName(enum.Enum):
    """How a parameter file spells "apply the subsidy catalogue" (`full`) and "do not" (`none`).

    It is narrower than the engine's `SubsidyModeKind`, which also has `ONLY` and `EXCLUDE`: a RenoVisor caller chooses
    whether the catalogue runs, not which schemes it contains.

    Example::

        SubsidyModeName("full") is SubsidyModeName.FULL
    """

    FULL = "full"
    NONE = "none"


class FinancingKindName(enum.Enum):
    """How a parameter file spells "paid from cash" and "paid from one annuity loan".

    `CASH` gives the perspective no `FinancingPlan` at all. `LOAN` means one annuity loan per buying stage, with fields
    the file does not state at the engine's defaults.

    Example::

        FinancingKindName("loan") is FinancingKindName.LOAN
    """

    CASH = "cash"
    LOAN = "loan"


class ParameterProblemCodes:
    """The code templates a refused parameter block reports, as format strings taking the dotted `path`.

    One template serves every block: `"parameters.horizon_years.invalid"` and `"parameters.financing.kind.invalid"`
    both come from `INVALID`. Keeping them in one class shows the set a backend branches on.

    Example::

        ParameterProblemCodes.INVALID.format(path="parameters.interest_rate")
    """

    #: A key the block does not accept. The path is the block's, not the key's, and the problem's
    #: ``accepted`` lists the keys that would have been accepted.
    UNKNOWN_KEY: ClassVar[str] = "{path}.unknown_key"

    #: A value of the wrong type or outside its range.
    INVALID: ClassVar[str] = "{path}.invalid"

    #: A value that contradicts what the stages were priced under.
    MISMATCH: ClassVar[str] = "{path}.mismatch"

    #: A value neither the file nor the stages state, and that has no default.
    MISSING: ClassVar[str] = "{path}.missing"

    #: The ``--parameters`` file itself: not there, not JSON, or not a JSON object.
    UNREADABLE: ClassVar[str] = "{path}.unreadable"

    #: A value naming something the plan does not have: a quote's stage index.
    UNKNOWN: ClassVar[str] = "{path}.unknown"

    #: A quote for a measure the stage does not carry out -- not among its measures, or carried
    #: over from an earlier stage so that the stage buys nothing for it.
    NOT_IN_STAGE: ClassVar[str] = "{path}.not_in_stage"

    #: A quote for a measure that costs nothing to carry out (a setting, not a purchase).
    COSTLESS: ClassVar[str] = "{path}.costless"

    #: A second quote for the same measure of the same stage.
    DUPLICATE: ClassVar[str] = "{path}.duplicate"


@dataclass(frozen=True)
class ParameterProblem:
    """One reason a `--parameters` block was refused, at one path.

    It is one row of `problems.json`, in the same shape as the translator's `hisim.renovisor.request.Problem`, so a
    backend reads both refusals alike; the codes are the `parameters.*` set.

    Args:
        path: The dotted path of the offending value, e.g. `parameters.financing.kind`.
        code: A filled-in `ParameterProblemCodes` template.
        message: One readable sentence naming the value and what is wrong with it.
        accepted: The values or keys that would have been accepted, or None when a list would not help (a number out of
            range, a mismatch against the stages).
    """

    path: str
    code: str
    message: str
    accepted: Optional[Tuple[Any, ...]] = None

    def to_json(self) -> Dict[str, Any]:
        """Return the problem as one row of `problems.json`.

        Returns:
            `{"path": ..., "code": ..., "message": ...}`, plus `"accepted"` when the problem names accepted values.
        """
        row: Dict[str, Any] = {"path": self.path, "code": self.code, "message": self.message}
        if self.accepted is not None:
            row["accepted"] = list(self.accepted)
        return row


class ParameterFault(ValueError):
    """What a check of the input models raises: the message, the code template and what would have been accepted.

    Pydantic keeps the exception and adds where the refused value stands, so a check names no path itself.

    Example::

        raise ParameterFault("a carrier states at least one price.", ParameterProblemCodes.MISSING)

    Args:
        message: One readable sentence, as `ParameterProblem.message`.
        code: The `ParameterProblemCodes` template of the problem.
        accepted: The values or keys that would have been accepted, or None when a list would not help.
    """

    def __init__(self, message: str, code: str = ParameterProblemCodes.INVALID, accepted: Optional[Tuple[str, ...]] = None) -> None:
        """Store the code template and the accepted values beside the message."""
        super().__init__(message)
        self.code = code
        self.accepted = accepted


def _require_json_number(value: object) -> object:
    """Refuse non-JSON numeric types such as `Decimal` or `Fraction` that Pydantic's strict `float` coerces."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    raise ParameterFault(f"{PlainMessages.shown(value)} is not a number.")


_Number = Annotated[float, BeforeValidator(_require_json_number)]


class _InputBlock(BaseModel):
    """Base of the input models: no unknown key, no boolean or text read as a number, no NaN and no infinity."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False, revalidate_instances="always")


class Band(_InputBlock):
    """An amount as the document states it: a band `{min, best, max}`, or a bare number for an exact amount.

    The three slots are finite and ordered `min <= best <= max`. The engine's `UncertainValue` checks both again for
    every band it builds, but it accepts slots that rounding noise has put out of order, which a stated band does not
    have. `model_copy` and `model_construct` check nothing, as in every Pydantic model; `to_uncertain_value` refuses
    non-finite values and real ordering violations (while `UncertainValue` still snaps rounding noise within its
    tolerance).

    Example::

        Band.model_validate(0.31).to_uncertain_value() == UncertainValue.exact(0.31)
        Band.model_validate({"min": 0.28, "best": 0.31, "max": 0.35}).to_uncertain_value()
    """

    min: _Number
    best: _Number
    max: _Number

    @model_validator(mode="wrap")
    @classmethod
    def _read(cls, value: Any, handler: ModelWrapValidatorHandler["Band"]) -> "Band":
        """Read a number or a band, and report everything wrong with it as one fault of the amount itself.

        Pydantic alone would report each slot at a path of its own, e.g. `...working_price_in_euro_per_kwh.min`.
        """
        is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
        if isinstance(value, dict) and set(value) != set(ParameterKeys.BAND_KEYS):
            raise ParameterFault(
                f"{PlainMessages.shown(value)} is not a band: a band states exactly min, best and max.",
                accepted=ParameterKeys.BAND_KEYS,
            )
        if not (is_number or isinstance(value, (dict, cls))):
            raise ParameterFault(f"{PlainMessages.shown(value)} is not a number or a {{min, best, max}} band.")
        try:
            band = handler(dict.fromkeys(ParameterKeys.BAND_KEYS, value) if is_number else value)
        except ValidationError as exc:
            faults = exc.errors()
            slots = [PlainMessages.of(faults[0])] if is_number else [f"{fault['loc'][0]}: {PlainMessages.of(fault)}" for fault in faults]
            raise ParameterFault(" ".join(slots)) from exc
        if not band.min <= band.best <= band.max:
            raise ParameterFault(f"{PlainMessages.shown(value)} is not ordered min <= best <= max.")
        return band

    def check_bounds(self, *, above: Optional[float] = None, at_least: Optional[float] = None, at_most: Optional[float] = None) -> "Band":
        """Return the band when every slot lies within the stated bounds.

        Each comparison asks whether the slot is within the bound, so a NaN as a bound refuses every band instead of
        accepting it.

        Args:
            above: Exclusive lower bound, or None.
            at_least: Inclusive lower bound, or None.
            at_most: Inclusive upper bound, or None.

        Returns:
            The band itself.

        Raises:
            ParameterFault: When a slot lies outside a bound; the message names every such slot.
        """
        faults: List[str] = []
        slots = {"": self.best} if self.min == self.max else {"min: ": self.min, "best: ": self.best, "max: ": self.max}
        for name, amount in slots.items():
            if above is not None and not amount > above:
                faults.append(f"{name}{amount!r} is not above {above}.")
            elif at_least is not None and not amount >= at_least:
                faults.append(f"{name}{amount!r} is below the smallest accepted value {at_least}.")
            elif at_most is not None and not amount <= at_most:
                faults.append(f"{name}{amount!r} is above the largest accepted value {at_most}.")
        if faults:
            raise ParameterFault(" ".join(faults))
        return self

    def to_uncertain_value(self) -> UncertainValue:
        """Return this band as an `UncertainValue`."""
        return UncertainValue(best_estimate=self.best, minimum=self.min, maximum=self.max)


@dataclass(frozen=True)
class StatedQuote:
    """One entry of `investment_overrides`: a reader's quoted price for one measure of one stage.

    `StagedParameters.from_mapping` checks its structure; `StagedParameters.check_quotes` checks it against the stages,
    after which the staged command resolves the measure to the subject it prices.

    Args:
        stage: The stage index.
        measure_id: The catalogue measure.
        amount_in_euro: The quoted installed total in euro, positive and exact.
        source: Where the quote comes from.
        position: The entry's index in the list, for problem paths.
    """

    stage: int
    measure_id: str
    amount_in_euro: float
    source: str
    position: int = 0

    def to_json(self) -> Dict[str, Any]:
        """Return the entry as the document echoes it, which is also how the file states it."""
        return {
            ParameterKeys.OVERRIDE_STAGE: self.stage,
            ParameterKeys.OVERRIDE_MEASURE_ID: self.measure_id,
            ParameterKeys.OVERRIDE_AMOUNT: self.amount_in_euro,
            ParameterKeys.OVERRIDE_SOURCE: self.source,
        }


def _refuse_null(value: object) -> object:
    """Refuse a `null`: leaving the key out is how a file says "nothing stated"."""
    if value is None:
        raise ParameterFault("null is not accepted; leave the key out to keep what the stages were priced under.")
    return value


_T = TypeVar("_T")
#: A key that may be left out, but not stated as null.
_Stated = Annotated[Optional[_T], BeforeValidator(_refuse_null)]
#: A yearly rate of change: at -100 % or below nothing is left to change, and at 100 % or above a percentage was written as a number.
_Rate = Annotated[_Number, Field(gt=EconomicParameters.INTEREST_RATE_ABOVE, lt=EconomicParameters.RATE_BELOW)]


class _FinancingInput(_InputBlock):
    """The `financing` block: a cash purchase, or one annuity loan per buying stage.

    The share and term bounds are `FinancingPlan`'s own, checked here as well so that the problem names the key (the
    plan alone would raise a bare `ValueError`); `nominal_interest_rate` also checks the staged yearly-rate bound
    `EconomicParameters.INTEREST_RATE_ABOVE`, which `FinancingPlan` itself does not enforce.
    """

    kind: Annotated[FinancingKindName, Field(strict=False)]
    financed_share: _Stated[_Number] = Field(default=None, ge=FinancingPlan.SMALLEST_FINANCED_SHARE, le=FinancingPlan.LARGEST_FINANCED_SHARE)
    nominal_interest_rate: _Stated[_Rate] = None
    term_in_years: _Stated[int] = Field(default=None, ge=FinancingPlan.SHORTEST_TERM_IN_YEARS)

    @field_validator("financed_share", "nominal_interest_rate", "term_in_years", mode="before")
    @classmethod
    def _refuse_for_cash(cls, value: object, info: ValidationInfo) -> object:
        """Refuse a loan field on a cash purchase: ignoring it would price a plan the caller did not describe.

        When `kind` itself is refused, the field is still checked as a loan's, so both faults are reported at once.
        """
        if info.data.get("kind") is FinancingKindName.CASH:
            raise ParameterFault(f"{info.field_name!r} describes a loan, and this block buys for cash.")
        return value

    def to_plan(self) -> Optional[FinancingPlan]:
        """Return the loan, with the engine's defaults for what the block leaves out, or None for a cash purchase."""
        if self.kind is FinancingKindName.CASH:
            return None
        stated = {field_name: getattr(self, key) for (_, key), field_name in ParameterKeys.LOAN_FIELDS.items() if getattr(self, key) is not None}
        return FinancingPlan(**stated)


class _CarrierPriceInput(_InputBlock):
    """The stated price terms of one bought carrier, each within `StatedPriceBounds`."""

    #: The keys a block that states no price is told to state.
    PRICE_KEYS: ClassVar[Tuple[str, ...]] = ParameterKeys.ACCEPTED_ENERGY_PRICE

    working_price_in_euro_per_kwh: _Stated[Band] = None
    standing_charge_in_euro_per_year: _Stated[Band] = None

    @field_validator("working_price_in_euro_per_kwh")
    @classmethod
    def _check_working_price(cls, band: Band) -> Band:
        """Refuse a working price outside its bounds."""
        return band.check_bounds(above=StatedPriceBounds.WORKING_PRICE_ABOVE_IN_EURO_PER_KWH, at_most=StatedPriceBounds.WORKING_PRICE_MAXIMUM_IN_EURO_PER_KWH)

    @field_validator("standing_charge_in_euro_per_year")
    @classmethod
    def _check_standing_charge(cls, band: Band) -> Band:
        """Refuse a standing charge outside its bounds."""
        return band.check_bounds(
            at_least=StatedPriceBounds.STANDING_CHARGE_MINIMUM_IN_EURO_PER_YEAR,
            at_most=StatedPriceBounds.STANDING_CHARGE_MAXIMUM_IN_EURO_PER_YEAR,
        )

    @model_validator(mode="after")
    def _require_a_price(self) -> "_CarrierPriceInput":
        """Refuse a carrier that states neither price."""
        if self.working_price_in_euro_per_kwh is None and self.standing_charge_in_euro_per_year is None:
            raise ParameterFault(
                "a carrier in energy_prices states at least one price; leave the carrier out to price it from the database.",
                ParameterProblemCodes.MISSING,
                self.PRICE_KEYS,
            )
        return self

    def to_stated_price(self) -> StatedEnergyPrice:
        """Return the terms as the engine's record."""
        working, standing = self.working_price_in_euro_per_kwh, self.standing_charge_in_euro_per_year
        return StatedEnergyPrice(
            working_price_in_euro_per_kwh=working.to_uncertain_value() if working is not None else None,
            standing_charge_in_euro_per_year=standing.to_uncertain_value() if standing is not None else None,
        )


class _FeedInPriceInput(_CarrierPriceInput):
    """The stated price of `ELECTRICITY_FEED_IN`: only a working price, the feed-in rate.

    Inherits `standing_charge_in_euro_per_year` so stating one is refused as `.invalid` with guidance pointing to
    `ELECTRICITY`, rather than as `.unknown_key` (matching the existing `problems.json` contract).
    """

    PRICE_KEYS: ClassVar[Tuple[str, ...]] = (ParameterKeys.PRICE_WORKING,)

    @field_validator("working_price_in_euro_per_kwh")
    @classmethod
    def _check_working_price(cls, band: Band) -> Band:
        """Refuse a feed-in rate outside its bounds, which are not those of a bought carrier."""
        return band.check_bounds(at_least=StatedPriceBounds.FEED_IN_MINIMUM_IN_EURO_PER_KWH, at_most=StatedPriceBounds.FEED_IN_MAXIMUM_IN_EURO_PER_KWH)

    @field_validator("standing_charge_in_euro_per_year", mode="before")
    @classmethod
    def _refuse_standing_charge(cls, _value: object) -> object:
        """Refuse a standing charge, whatever its value."""
        raise ParameterFault(f"{StatedEnergyPrice.NO_FEED_IN_STANDING_CHARGE}; state it for ELECTRICITY, whose contract the feed-in rate belongs to.")


def _refuse_feed_in_rate(_value: object) -> object:
    """Refuse an escalation rate of `ELECTRICITY_FEED_IN`, which nothing would read."""
    raise ParameterFault(
        "the feed-in remuneration has no per-carrier rate of its own: a fixed tariff is held fixed for its contract period and then follows "
        "`escalation.feed_in`, and a market-linked rate (Ireland's Clean Export Guarantee) follows the ELECTRICITY rate."
    )


def _model_by_carrier(name: str, *, bought: Any, feed_in: Any) -> Type[BaseModel]:
    """Return an input model with one field per `EnergyCarrier`, which may be left out but not stated as null.

    Args:
        name: The name of the model.
        bought: The type of the value of every carrier a household buys.
        feed_in: The type of the value of `ELECTRICITY_FEED_IN`.
    """
    fields: Dict[str, Any] = {}
    for carrier in EnergyCarrier:
        value_type = feed_in if carrier is EnergyCarrier.ELECTRICITY_FEED_IN else bought
        fields[carrier.value] = (Annotated[Optional[value_type], BeforeValidator(_refuse_null)], None)
    return create_model(name, __base__=_InputBlock, **fields)


class _ByCarrier:
    """The two blocks keyed by carrier, each read by a model with one field per `EnergyCarrier`.

    A model rather than a `Dict[EnergyCarrier, ...]`: the feed-in carrier has rules of its own, and Pydantic reports a
    misspelled carrier like every other unknown key.
    """

    RATES: ClassVar[Type[BaseModel]] = _model_by_carrier("_RatesInput", bought=_Rate, feed_in=Annotated[object, BeforeValidator(_refuse_feed_in_rate)])
    PRICES: ClassVar[Type[BaseModel]] = _model_by_carrier("_PricesInput", bought=_CarrierPriceInput, feed_in=_FeedInPriceInput)

    @staticmethod
    def rates(value: object) -> Mapping[EnergyCarrier, float]:
        """Read `escalation.energy`.

        An empty block states "no rate per carrier", so every carrier falls back to the country's defaults file and
        then to the general rate.
        """
        stated = _ByCarrier.RATES.model_validate(value)
        return MappingProxyType({EnergyCarrier(name): rate for name, rate in stated if rate is not None})

    @staticmethod
    def prices(value: object) -> Mapping[EnergyCarrier, StatedEnergyPrice]:
        """Read `energy_prices`; a present block, also an empty one, replaces the stages' stated prices as a whole."""
        stated = _ByCarrier.PRICES.model_validate(value)
        return MappingProxyType({EnergyCarrier(name): price.to_stated_price() for name, price in stated if price is not None})


class _EscalationInput(_InputBlock):
    """The `escalation` block."""

    general: _Stated[_Rate] = None
    investment: _Stated[_Rate] = None
    feed_in: _Stated[_Rate] = None
    energy: Annotated[Optional[Mapping[EnergyCarrier, float]], PlainValidator(_ByCarrier.rates)] = None


class _QuoteInput(_InputBlock):
    """One entry of `investment_overrides`; a quote is exact, so its amount is a number and no band."""

    stage: int = Field(ge=0)
    measure_id: str
    amount_in_euro: _Number = Field(gt=0.0)
    source: str

    @field_validator("source")
    @classmethod
    def _require_a_source(cls, value: str) -> str:
        """Refuse a blank source."""
        if not value.strip():
            raise ParameterFault("a quote names where it comes from; the source is echoed beside the price it sets.")
        return value

    @staticmethod
    def quotes(value: object) -> Tuple[StatedQuote, ...]:
        """Read the whole list, entry by entry, so that a second quote is found beside entries with faults of their own.

        Whether the stages and measures exist is checked later by `StagedParameters.check_quotes`.

        Args:
            value: The list as the file states it.

        Returns:
            The quotes in file order.

        Raises:
            ParameterFault: When the value is no list.
            ValidationError: With every fault of every entry, and one for each second quote of a measure in a stage.
        """
        if not isinstance(value, list):
            raise ParameterFault(
                f"{PlainMessages.shown(value)} is not a list of quotes; each quote is an object with {', '.join(ParameterKeys.ACCEPTED_OVERRIDE)}."
            )
        faults: List[Any] = []
        quotes: List[StatedQuote] = []
        first_position: Dict[Tuple[int, str], int] = {}
        for position, entry in enumerate(value):
            try:
                quote = StatedQuote(**dict(_QuoteInput.model_validate(entry)), position=position)
            except ValidationError as exc:
                faults.extend({**fault, "loc": (position, *fault["loc"])} for fault in exc.errors())
                continue
            first = first_position.setdefault((quote.stage, quote.measure_id), position)
            if first != position:
                second = ParameterFault(
                    f"a second quote for {quote.measure_id!r} in stage {quote.stage} (the first is entry {first}); one measure of one stage has one quote.",
                    ParameterProblemCodes.DUPLICATE,
                )
                faults.append({"type": "value_error", "loc": (position,), "input": entry, "ctx": {"error": second}})
            quotes.append(quote)
        if faults:
            raise ValidationError.from_exception_data(ParameterKeys.INVESTMENT_OVERRIDES, faults)
        return tuple(quotes)


class _ParametersInput(_InputBlock):
    """The whole `--parameters` object.

    A field has the name of its key, which `ParameterKeys` states as well: Pydantic names a field by an identifier.
    `test_staged_parameters.py` holds the two lists to each other. The bounds of the horizon and the interest rate are
    the engine record's own, checked here as well so that the problem names the key; the record alone would raise a
    bare `ValueError`.

    The country and the price basis year are those of the stages, which come in as Pydantic's validation context under
    the same two keys. A file may repeat them but not change them: stored inputs cannot be priced again for another
    country or price level without running them again.
    """

    horizon_years: _Stated[int] = Field(default=None, ge=EconomicParameters.SHORTEST_OBSERVATION_PERIOD_IN_YEARS)
    interest_rate: _Stated[_Number] = Field(default=None, gt=EconomicParameters.INTEREST_RATE_ABOVE, lt=EconomicParameters.RATE_BELOW)
    country: str
    # `plan_start_year` precedes `price_basis_year` so `_resolve_price_basis_year` sees it in `info.data`
    # during one-pass validation even when another field fails (a `mode="after"` model validator would be skipped).
    plan_start_year: Optional[int] = Field(default=None, ge=PlanYearBounds.MINIMUM, le=PlanYearBounds.MAXIMUM)
    price_basis_year: Optional[int] = Field(default=None, validate_default=True)
    weather_year: object = None
    perspective_id: _Stated[str] = None
    subsidy_mode: _Stated[Annotated[SubsidyModeName, Field(strict=False)]] = None
    financing: _Stated[_FinancingInput] = None
    escalation: _Stated[_EscalationInput] = None
    energy_prices: Annotated[Optional[Mapping[EnergyCarrier, StatedEnergyPrice]], PlainValidator(_ByCarrier.prices)] = None
    investment_overrides: Annotated[Tuple[StatedQuote, ...], PlainValidator(_QuoteInput.quotes)] = ()
    subsidy_catalog: object = None
    origins: object = None

    @field_validator("country")
    @classmethod
    def _check_country(cls, country: str, info: ValidationInfo) -> str:
        """Refuse what is no country code, and a country other than the stages'."""
        if not (len(country) == 2 and country.isalpha() and country.isupper()):
            raise ParameterFault(f"{country!r} is not an upper-case ISO-3166 alpha-2 country code.")
        stages: Mapping[str, Any] = info.context or {}
        stages_country = stages.get(ParameterKeys.COUNTRY)
        if stages_country is not None and country != stages_country:
            raise ParameterFault(
                f"the parameters name {country!r} but the stages were priced for {stages_country!r}; one plan is one country's price data, "
                "and the stages decide which.",
                ParameterProblemCodes.MISMATCH,
            )
        return country

    @field_validator("price_basis_year")
    @classmethod
    def _resolve_price_basis_year(cls, year: Optional[int], info: ValidationInfo) -> Optional[int]:
        """Return the stages' year when the file states none or a null, and refuse another year than theirs.

        When neither states a year, a stated `plan_start_year` supplies it: the year stays None here, and the staged
        evaluator resolves it from the start year with the one clamp every entry point shares. Without a start year
        the plan is refused rather than priced at the simulation year, which says nothing about price levels.
        """
        stages: Mapping[str, Any] = info.context or {}
        stages_year: Optional[int] = stages.get(ParameterKeys.PRICE_BASIS_YEAR)
        if year is None:
            if stages_year is None and info.data.get("plan_start_year") is None:
                raise ParameterFault(
                    "no stage says which price basis year it was priced at — neither its stored evaluation nor its stored "
                    "inputs — and re-deriving one from the simulation year would price the plan at a level none of its runs "
                    "used: name `price_basis_year` or `plan_start_year` in the --parameters file, or re-run the jobs.",
                    ParameterProblemCodes.MISSING,
                )
            return stages_year
        if stages_year is not None and year != stages_year:
            raise ParameterFault(
                f"the parameters name {year} but the stages were priced at {stages_year}; the stored inputs cannot be re-based without re-running them.",
                ParameterProblemCodes.MISMATCH,
            )
        return year


class _ProblemRows:
    """Turns the errors of a Pydantic `ValidationError` into the rows of `problems.json`.

    Pydantic says where a value stands as a tuple, e.g. `("investment_overrides", 1, "stage")`. The row's path names
    the entry, `parameters.investment_overrides[1].stage`, and its code does not:
    `parameters.investment_overrides.stage.invalid`.
    """

    #: Stands in the two tables below for any carrier and any entry of the list of quotes.
    ANY: ClassVar[str] = "*"

    #: Every carrier a block keyed by carrier accepts.
    CARRIERS: ClassVar[Tuple[str, ...]] = tuple(carrier.value for carrier in EnergyCarrier)

    #: Where a block stands -> the keys it accepts. ``(ENERGY_PRICES, ANY)`` keeps ``ACCEPTED_ENERGY_PRICE`` for every
    #: carrier (including ``ELECTRICITY_FEED_IN``, just as ``ACCEPTED_FINANCING`` stays intact for cash) to preserve
    #: the existing ``problems.json`` contract.
    ACCEPTED_KEYS: ClassVar[Mapping[Tuple[Union[int, str], ...], Tuple[str, ...]]] = MappingProxyType(
        {
            (): ParameterKeys.ACCEPTED,
            (ParameterKeys.FINANCING,): ParameterKeys.ACCEPTED_FINANCING,
            (ParameterKeys.ESCALATION,): ParameterKeys.ACCEPTED_ESCALATION,
            (ParameterKeys.ESCALATION, ParameterKeys.ESCALATION_ENERGY): CARRIERS,
            (ParameterKeys.ENERGY_PRICES,): CARRIERS,
            (ParameterKeys.ENERGY_PRICES, ANY): ParameterKeys.ACCEPTED_ENERGY_PRICE,
            (ParameterKeys.INVESTMENT_OVERRIDES, ANY): ParameterKeys.ACCEPTED_OVERRIDE,
        }
    )

    #: Where a value of a fixed vocabulary stands -> its spellings.
    ACCEPTED_VALUES: ClassVar[Mapping[Tuple[str, ...], Tuple[str, ...]]] = MappingProxyType(
        {
            (ParameterKeys.SUBSIDY_MODE,): tuple(mode.value for mode in SubsidyModeName),
            (ParameterKeys.FINANCING, ParameterKeys.FINANCING_KIND): tuple(kind.value for kind in FinancingKindName),
        }
    )

    #: What is said of a country neither the file nor the stages state.
    NO_COUNTRY: ClassVar[str] = (
        "no stage says which country it was priced for — neither its stored evaluation nor its stored inputs — and there is no default country: "
        "name `country` in the --parameters file."
    )

    @classmethod
    def _order_key(cls, err: Mapping[str, Any]) -> Tuple[int, int, int, Tuple[str, ...], str]:
        """Sort key placing known top-level keys in document order and unknown keys deterministically after them."""
        loc = err["loc"]
        top = loc[0]
        rank = ParameterKeys.ACCEPTED.index(top) if top in ParameterKeys.ACCEPTED else len(ParameterKeys.ACCEPTED)
        entry = loc[1] if len(loc) > 1 and top == ParameterKeys.INVESTMENT_OVERRIDES and isinstance(loc[1], int) else -1
        is_unknown = 1 if err["type"] in ("extra_forbidden", "invalid_key") else 0
        parent = tuple(PlainMessages.shown(step) for step in loc[:-1]) if is_unknown else ()
        unknown_key = PlainMessages.shown(loc[-1]) if is_unknown else ""
        return (rank, entry, is_unknown, parent, unknown_key)

    @classmethod
    def of(cls, exc: ValidationError) -> Tuple[ParameterProblem, ...]:
        """Return one row per error, in the order the document writes its top-level keys, unknown keys sorted last.

        So the rows follow the document whatever order the file states its keys in.
        """
        return tuple(cls.row(err) for err in sorted(exc.errors(), key=cls._order_key))

    @classmethod
    def row(cls, err: Mapping[str, Any]) -> ParameterProblem:
        """Return the row of one error of `ValidationError.errors()`."""
        loc, kind, message = err["loc"], err["type"], PlainMessages.of(err)
        code, code_loc = ParameterProblemCodes.INVALID, loc
        accepted: Optional[Tuple[str, ...]] = None
        if kind in ("extra_forbidden", "invalid_key"):  # the second is a key that is no string, which JSON cannot state
            code, code_loc = ParameterProblemCodes.UNKNOWN_KEY, loc[:-1]
            accepted = cls.accepted_keys(code_loc)
            message = ParameterKeys.RENAMED.get(loc[0], message) if not code_loc else message
        elif kind == "value_error":
            fault = err["ctx"]["error"]
            if isinstance(fault, ParameterFault):
                code, accepted = fault.code, fault.accepted
        elif kind == "missing":
            code, accepted = ParameterProblemCodes.MISSING, cls.ACCEPTED_VALUES.get(loc)
            message = cls.NO_COUNTRY if loc == (ParameterKeys.COUNTRY,) else message
        elif kind == "enum" and isinstance(err["input"], str):
            accepted = cls.ACCEPTED_VALUES[loc]
        elif kind == "model_type" and loc[0] == ParameterKeys.INVESTMENT_OVERRIDES:
            accepted = ParameterKeys.ACCEPTED_OVERRIDE
        return ParameterProblem(path=cls.path(loc), code=code.format(path=cls.path(code_loc, names_entry=False)), message=message, accepted=accepted)

    @classmethod
    def accepted_keys(cls, block: Tuple[Union[int, str], ...]) -> Tuple[str, ...]:
        """Return the keys the block at this place accepts, e.g. `("energy_prices", "PELLETS")` -> the two price terms.

        Raises:
            KeyError: When neither `block` nor its wildcard parent `(*block[:-1], ANY)` is in `ACCEPTED_KEYS`.
        """
        return cls.ACCEPTED_KEYS[block if block in cls.ACCEPTED_KEYS else (*block[:-1], cls.ANY)]

    @staticmethod
    def path(loc: Tuple[Union[int, str], ...], names_entry: bool = True) -> str:
        """Return the dotted path of a place in the file; an empty key adds nothing to the path of its block.

        Args:
            loc: The place as Pydantic states it.
            names_entry: Whether an entry of `investment_overrides`, the one list of the file, is named by its index.
        """
        path = ParameterKeys.ROOT_PATH
        for depth, step in enumerate(loc):
            if depth == 1 and loc[0] == ParameterKeys.INVESTMENT_OVERRIDES:
                path += f"[{step}]" if names_entry else ""
            elif step != "":
                try:
                    path += f".{step}"
                except ValueError:
                    path += f".{PlainMessages.shown(step)}"
        return path


@dataclass(frozen=True)
class StagedParameters:
    """A parsed `--parameters` file of `python -m hisim.economics staged`.

    It holds the engine parameter record to price with, the perspective the caller named, the financing and subsidy
    overrides, and every fault found. `from_mapping` returns `parameters=None` exactly when `problems` is non-empty,
    and the CLI then writes `problems.json` and exits 2; direct construction with neither `parameters` nor `problems`
    remains allowed for unit-test stubs that supply only `investment_overrides`. Three accepted keys are ignored when
    read: `weather_year` (a fact of the stages), `subsidy_catalog` (the catalogue actually used comes from the shipped
    directory or `--subsidy-catalog`) and `origins`. They are accepted so a document's own `parameters` block is a
    legal input file.

    A refused file from `from_mapping` carries only its `problems` and its `perspective_id`, which the command still
    compares with `--perspective`; the other fields then keep their defaults, whatever the file states.

    Example::

        parsed = StagedParameters.from_mapping({"horizon_years": 20}, stored=stage_parameters)
        parameters, priced_under = parsed.applied_to(perspective)

    Args:
        parameters: The engine record to price with, or None when the file was refused.
        perspective_id: The perspective the file named, or None.
        financing: The financing plan for `loan`; None for `cash` and when the file said nothing (`financing_given`
            tells these apart).
        financing_given: Whether the file stated `financing` at all.
        subsidy_mode: The subsidy mode the file asked for, or None.
        plan_start_year: The calendar year the plan starts in, or None, in which case the document dates nothing.
        investment_overrides: The reader's quotes, structurally checked; empty when none are stated.
        problems: Every fault found, in the order the document writes its top-level keys, with the unknown keys last.
    """

    #: The perspective a RenoVisor plan is priced under when neither the file nor ``--perspective``
    #: names one: existing assets in the register, subsidies applied where a catalogue says so,
    #: cash financing.
    DEFAULT_PERSPECTIVE_ID: ClassVar[str] = "brownfield_net"

    #: The path a list entry's problem is reported at, and the path its code is built from: the
    #: row names the entry, the code the key, so a backend branches on one code per fault.
    OVERRIDE_ENTRY_PATH: ClassVar[str] = f"{ParameterKeys.ROOT_PATH}.{ParameterKeys.INVESTMENT_OVERRIDES}"

    parameters: Optional[EconomicParameters]
    perspective_id: Optional[str] = None
    financing: Optional[FinancingPlan] = None
    financing_given: bool = False
    subsidy_mode: Optional[SubsidyModeName] = None
    plan_start_year: Optional[int] = None
    investment_overrides: Tuple[StatedQuote, ...] = ()
    problems: Tuple[ParameterProblem, ...] = ()

    def __post_init__(self) -> None:
        """Refuse contradictory states: accepted parameters with problems, or a loan with `financing_given=False`."""
        if self.parameters is not None and self.problems:
            raise ValueError("StagedParameters cannot carry both accepted parameters and problems.")
        if self.financing is not None and not self.financing_given:
            raise ValueError("StagedParameters cannot carry a financing plan when financing_given is False.")

    @classmethod
    def from_mapping(
        cls,
        raw: Any,
        stored: Optional[EconomicParameters],
        stored_country: Optional[str] = None,
        stored_price_basis_year: Optional[int] = None,
    ) -> "StagedParameters":
        """Read one parameter mapping in the document's shape onto the engine's record.

        Every key is optional: what the file does not state comes from what the stages were priced under (`stored`),
        and otherwise from the engine's default, except the country, which has no default. A `country` in the file must
        equal the stages' country or the run is refused naming both; no country anywhere is refused too.
        `price_basis_year` follows the same rule, except that when neither the stages nor the file state one, a stated
        `plan_start_year` supplies it (left unset on the record for `StagedEvaluator.evaluate` to resolve and clamp).

        Example::

            StagedParameters.from_mapping({"country": "IE"}, stored=None).parameters.country == "IE"

        Args:
            raw: The parsed `--parameters` document; anything other than a JSON object is one problem, not an
                exception. Nested blocks and bands must be plain `dict`s, as parsed from JSON.
            stored: The parameters the stages were priced under (from the first stage with a stored evaluation), or
                None.
            stored_country: The one country the stages were priced for, resolved by the caller over every stage source;
                when None and `stored` is given, `stored.country` is used.
            stored_price_basis_year: The one price basis year the stages were priced at, resolved the same way.

        Returns:
            The parsed result, carrying either the engine parameters or the problems.
        """
        if not isinstance(raw, Mapping):
            problem = ParameterProblem(
                path=ParameterKeys.ROOT_PATH,
                code=ParameterProblemCodes.UNREADABLE.format(path=ParameterKeys.ROOT_PATH),
                message=f"the parameters must be a JSON object of assumptions, not {type(raw).__name__}.",
                accepted=ParameterKeys.ACCEPTED,
            )
            return cls(parameters=None, problems=(problem,))

        stages_country = stored_country if stored_country is not None or stored is None else stored.country
        stages_year = stored_price_basis_year if stored_price_basis_year is not None or stored is None else stored.price_basis_year
        # The stages' country stands in for one the file leaves out; a file that states null is refused.
        stated = dict(raw) if stages_country is None else {ParameterKeys.COUNTRY: stages_country, **raw}
        try:
            validated = _ParametersInput.model_validate(stated, context={ParameterKeys.COUNTRY: stages_country, ParameterKeys.PRICE_BASIS_YEAR: stages_year})
        except ValidationError as exc:
            perspective_id = raw.get(ParameterKeys.PERSPECTIVE_ID)
            return cls(parameters=None, perspective_id=perspective_id if isinstance(perspective_id, str) else None, problems=_ProblemRows.of(exc))

        overrides = cls._engine_overrides(validated)
        parameters = EconomicParameters(**overrides) if stored is None else replace(stored, **overrides)
        return cls(
            parameters=parameters,
            perspective_id=validated.perspective_id,
            financing=validated.financing.to_plan() if validated.financing is not None else None,
            financing_given=validated.financing is not None,
            subsidy_mode=validated.subsidy_mode,
            plan_start_year=validated.plan_start_year,
            investment_overrides=validated.investment_overrides,
        )

    @staticmethod
    def _engine_overrides(validated: _ParametersInput) -> Dict[str, Any]:
        """Return the `EconomicParameters` fields the block sets, with the country and resolved price basis year.

        `country` is always written out, and `price_basis_year` whenever resolved (leaving it None only when
        `plan_start_year` supplies it for the evaluator): without a stored record the parameters are built from these
        overrides alone, and the field defaults would price every house in Germany ("DE") or re-derive a price basis
        year further on.
        """
        overrides: Dict[str, Any] = {"country": validated.country}
        if validated.price_basis_year is not None:
            overrides["price_basis_year"] = validated.price_basis_year
        for path, field_name in ParameterKeys.ENGINE_FIELDS.items():
            value = ParameterKeys.at(validated, path)
            if value is not None:
                overrides[field_name] = dict(value) if isinstance(value, Mapping) else value
        return overrides

    @classmethod
    def check_quotes(
        cls,
        quotes: Sequence[StatedQuote],
        stage_measures: Sequence[Sequence[str]],
        costless_measures: Sequence[str],
        catalogue_measures: Sequence[str],
    ) -> List[ParameterProblem]:
        """Check the quotes against the stages of the plan they are for.

        The codes are `parameters.investment_overrides.stage.unknown` for a stage index the plan lacks,
        `...measure_id.invalid` for a measure the catalogue lacks, `...measure_id.not_in_stage` for a measure the stage
        does not carry out, and `...measure_id.costless` for a measure that costs nothing. Every priced catalogue
        measure a stage carries out accepts a quote, an unpriced one included.

        Args:
            quotes: The structurally checked quotes.
            stage_measures: Per stage, in order, the measures it carries out (for a RenoVisor plan the measures new in
                that stage; stage 0's own).
            costless_measures: The measures that cost nothing to carry out.
            catalogue_measures: Every measure id of the catalogue.

        Returns:
            One problem per refused quote, in file order; empty when every quote fits.
        """
        problems: List[ParameterProblem] = []
        for quote in quotes:
            entry_path = f"{cls.OVERRIDE_ENTRY_PATH}[{quote.position}]"
            if quote.stage >= len(stage_measures):
                problems.append(
                    ParameterProblem(
                        path=f"{entry_path}.{ParameterKeys.OVERRIDE_STAGE}",
                        code=ParameterProblemCodes.UNKNOWN.format(path=f"{cls.OVERRIDE_ENTRY_PATH}.{ParameterKeys.OVERRIDE_STAGE}"),
                        message=f"the plan has {len(stage_measures)} stage(s), 0 to {len(stage_measures) - 1}; there is no stage {quote.stage} to quote for.",
                        accepted=tuple(range(len(stage_measures))),
                    )
                )
                continue
            measure_path = f"{entry_path}.{ParameterKeys.OVERRIDE_MEASURE_ID}"
            code_path = f"{cls.OVERRIDE_ENTRY_PATH}.{ParameterKeys.OVERRIDE_MEASURE_ID}"
            if quote.measure_id not in catalogue_measures:
                problems.append(
                    ParameterProblem(
                        path=measure_path,
                        code=ParameterProblemCodes.INVALID.format(path=code_path),
                        message=f"{quote.measure_id!r} is no measure of the catalogue.",
                        accepted=tuple(catalogue_measures),
                    )
                )
                continue
            if quote.measure_id in costless_measures:
                problems.append(
                    ParameterProblem(
                        path=measure_path,
                        code=ParameterProblemCodes.COSTLESS.format(path=code_path),
                        message=f"{quote.measure_id!r} costs nothing to carry out (a setting, not a purchase), so there is no price a quote could replace.",
                    )
                )
                continue
            carried_out = tuple(stage_measures[quote.stage])
            if quote.measure_id not in carried_out:
                problems.append(
                    ParameterProblem(
                        path=measure_path,
                        code=ParameterProblemCodes.NOT_IN_STAGE.format(path=code_path),
                        message=f"stage {quote.stage} does not carry out {quote.measure_id!r}, so it buys nothing a quote could price.",
                        accepted=carried_out,
                    )
                )
        return problems

    @classmethod
    def reconciled_perspective_id(cls, in_file: Optional[str], on_command_line: Optional[str], problems: List[ParameterProblem]) -> str:
        """Return the one perspective id, reconciling the file's `perspective_id` and the `--perspective` flag.

        Two sources that disagree are refused rather than one silently winning.

        Args:
            in_file: `perspective_id` as the file stated it, or None.
            on_command_line: The `--perspective` flag, or None.
            problems: The shared problem list; a disagreement is appended to it.

        Returns:
            Whichever source named an id, or `DEFAULT_PERSPECTIVE_ID` when neither did. On a disagreement the file's id
                is returned and the appended problem refuses the run.
        """
        if in_file is not None and on_command_line is not None and in_file != on_command_line:
            path = f"{ParameterKeys.ROOT_PATH}.{ParameterKeys.PERSPECTIVE_ID}"
            problems.append(
                ParameterProblem(
                    path=path,
                    code=ParameterProblemCodes.MISMATCH.format(path=path),
                    message=f"the parameters name perspective {in_file!r} and --perspective names {on_command_line!r}; name one of them, or the same one twice.",
                )
            )
        if in_file is not None:
            return in_file
        if on_command_line is not None:
            return on_command_line
        return cls.DEFAULT_PERSPECTIVE_ID

    def applied_to(self, perspective: Perspective) -> Tuple[EconomicParameters, Perspective]:
        """Return the engine record and the perspective the plan is actually priced under.

        `financing` and `subsidy_mode` are perspective dimensions, so they are applied by copying the bundle's
        perspective with those two replaced. `apply_subsidies` on the record is then set from the subsidy mode in
        force, so the document's echo describes the run.

        Args:
            perspective: The perspective named by id, as the shipped bundle defines it.

        Returns:
            `(parameters, perspective)`, ready for the staged evaluator.

        Raises:
            ValueError: If the file was refused (this result has problems and no parameters).
        """
        if self.parameters is None:
            raise ValueError("a refused parameter file has no parameters to price with.")
        priced_under = perspective
        if self.financing_given:
            priced_under = replace(priced_under, financing=self.financing)
        if self.subsidy_mode is not None:
            mode = SubsidyMode.full() if self.subsidy_mode is SubsidyModeName.FULL else SubsidyMode.none()
            priced_under = replace(priced_under, subsidy_mode=mode)
        applies_catalog = priced_under.subsidy_mode.kind is not SubsidyModeKind.NONE
        return replace(self.parameters, apply_subsidies=applies_catalog), priced_under

    @classmethod
    def subsidy_mode_of(cls, perspective: Perspective) -> SubsidyModeName:
        """Return how a document spells the subsidy mode a perspective ran under.

        The document's vocabulary says only whether the catalogue was applied, so the engine's `ONLY` and `EXCLUDE`
        kinds (which no parameter file can ask for) are reported as `full`.

        Args:
            perspective: The perspective the plan was priced under.

        Returns:
            `SubsidyModeName.NONE` when nothing was admitted, `SubsidyModeName.FULL` otherwise.
        """
        return SubsidyModeName.NONE if perspective.subsidy_mode.kind is SubsidyModeKind.NONE else SubsidyModeName.FULL

    @classmethod
    def financing_block(cls, plan: Optional[FinancingPlan]) -> Dict[str, Any]:
        """Return how a document states the financing a plan ran under.

        Args:
            plan: The perspective's financing plan, or None for a cash purchase.

        Returns:
            `{"kind": "cash"}`, or `{"kind": "loan", ...}` with the three loan fields of the input vocabulary; the
                repayment shape and any soft-loan scheme are not stated.
        """
        if plan is None:
            return {ParameterKeys.FINANCING_KIND: FinancingKindName.CASH.value}
        return {
            ParameterKeys.FINANCING_KIND: FinancingKindName.LOAN.value,
            ParameterKeys.FINANCING_SHARE: plan.financed_share,
            ParameterKeys.FINANCING_INTEREST_RATE: plan.nominal_interest_rate,
            ParameterKeys.FINANCING_TERM: plan.term_in_years,
        }

    @classmethod
    def to_document_block(
        cls,
        parameters: EconomicParameters,
        perspective: Perspective,
        weather_year: Optional[int],
        subsidy_catalog: Optional[str],
        energy: Optional[EnergyEcho] = None,
        plan_start_year: Optional[int] = None,
        price_basis_year_origin: Optional[EchoOrigin] = None,
        investment_overrides: Sequence[Mapping[str, Any]] = (),
    ) -> Dict[str, Any]:
        """Return the `parameters` block `economics_result.json` publishes.

        Every key is one `from_mapping` accepts, so the block handed back as `--parameters` over the same stages gives
        the same run. `weather_year` (the year of the stages' weather; it dates nothing), `subsidy_catalog` and
        `origins` describe the run and are ignored when read back; `plan_start_year` is an assumption (`null` when the
        plan named none). `escalation.energy` and `energy_prices` state the per-carrier rates and year-1 prices
        actually used for every carrier a stage bills or the plan named, so a second run fed this block prices the same
        numbers with every `origins` entry `stated`.

        Args:
            parameters: The engine record the plan was priced with.
            perspective: The perspective it was priced under, after overrides.
            weather_year: The year of the weather the stages were simulated with, or None.
            subsidy_catalog: The catalogue id in force, or None.
            energy: The rates and prices as the staged evaluator resolved them; None echoes only what `parameters`
                states.
            plan_start_year: The calendar year the plan starts in, or None.
            price_basis_year_origin: `EchoOrigin.PLAN_START_YEAR` when the start year supplied the price basis year
                (written as `origins.price_basis_year`); None otherwise. `origins.price_level` is written whenever the
                basis year and the start year differ.
            investment_overrides: The reader's quotes, each as `StatedQuote.to_json` writes it; empty without any.

        Returns:
            The block, keys in the order the document writes them.
        """
        echo = energy if energy is not None else EnergyEcho.stated_only(parameters)
        rates = sorted(echo.rates.items(), key=lambda item: item[0].value)
        prices = sorted(echo.prices.items(), key=lambda item: item[0].value)
        origins: Dict[str, Any] = {
            ParameterKeys.ESCALATION: {ParameterKeys.ESCALATION_ENERGY: {carrier.value: origin.value for carrier, (_rate, origin) in rates}},
            ParameterKeys.ENERGY_PRICES: {carrier.value: {key: origin.value for key, _value, origin in price.fields()} for carrier, price in prices},
        }
        if price_basis_year_origin is not None:
            origins[ParameterKeys.PRICE_BASIS_YEAR] = price_basis_year_origin.value
        level = cls.price_level(parameters.price_basis_year, plan_start_year)
        if level is not None:
            origins[ParameterKeys.PRICE_LEVEL] = level
        return {
            ParameterKeys.HORIZON_YEARS: parameters.observation_period_in_years,
            ParameterKeys.INTEREST_RATE: parameters.interest_rate,
            ParameterKeys.COUNTRY: parameters.country,
            ParameterKeys.PRICE_BASIS_YEAR: parameters.price_basis_year,
            ParameterKeys.PLAN_START_YEAR: plan_start_year,
            ParameterKeys.WEATHER_YEAR: weather_year,
            ParameterKeys.PERSPECTIVE_ID: perspective.id,
            ParameterKeys.SUBSIDY_MODE: cls.subsidy_mode_of(perspective).value,
            ParameterKeys.FINANCING: cls.financing_block(perspective.financing),
            ParameterKeys.ESCALATION: {
                ParameterKeys.ESCALATION_GENERAL: parameters.general_price_escalation_rate,
                ParameterKeys.ESCALATION_INVESTMENT: parameters.investment_price_escalation_rate,
                ParameterKeys.ESCALATION_FEED_IN: parameters.feed_in_escalation_rate,
                ParameterKeys.ESCALATION_ENERGY: {carrier.value: rate for carrier, (rate, _origin) in rates},
            },
            ParameterKeys.ENERGY_PRICES: {carrier.value: {key: value.per_slot().to_band() for key, value, _origin in price.fields()} for carrier, price in prices},
            ParameterKeys.INVESTMENT_OVERRIDES: [dict(quote) for quote in investment_overrides],
            ParameterKeys.SUBSIDY_CATALOG: subsidy_catalog,
            ParameterKeys.ORIGINS: origins,
        }

    @staticmethod
    def price_level(price_basis_year: Optional[int], plan_start_year: Optional[int]) -> Optional[Dict[str, int]]:
        """Return `origins.price_level`: the years the document's amounts were escalated between.

        Prices are read at `price_basis_year`; when the plan starts in another year every amount is escalated (or
        de-escalated, for an earlier start) to `plan_start_year` at its own escalation rate, except a reader's quote
        and a fixed-amount grant. The echoed year-1 prices in `energy_prices` stay at the price basis year, so the
        block reads back into the same run.

        Args:
            price_basis_year: The year the plan was priced at.
            plan_start_year: The calendar year of the plan's year 0, or None.

        Returns:
            `{"from_year": price_basis_year, "to_year": plan_start_year}`, or None when nothing was escalated (no start
                year, or the same year).
        """
        if price_basis_year is None or plan_start_year is None or plan_start_year == price_basis_year:
            return None
        return {ParameterKeys.PRICE_LEVEL_FROM: price_basis_year, ParameterKeys.PRICE_LEVEL_TO: plan_start_year}
