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
import math
from dataclasses import dataclass, replace
from typing import Annotated, Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple, TypeVar, Union

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, ValidationInfo, field_validator, model_validator
from pydantic_core import ErrorDetails, InitErrorDetails, PydanticCustomError

from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.financing import FinancingPlan
from hisim.economics.parameters import EconomicParameters, StatedEnergyPrice
from hisim.economics.perspectives import Perspective, SubsidyMode, SubsidyModeKind
from hisim.economics.plain_messages import PlainMessages
from hisim.economics.results import RateOrigin


class ParameterKeys:
    """Every key name the staged parameter block uses, on input and on output.

    One class serves the reader and the writer, so a rename changes what `--parameters` accepts and what
    `economics_result.json` publishes together. The mapping onto the engine record's field names lives in
    `StagedParameters.from_mapping`.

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
    #: ``economic_inputs.json``, falling back to ``simulation_year`` when unset). Accepted and
    #: ignored on input: it is a fact of the stages, not an assumption a caller may state. It dates
    #: nothing in the document; the plan's calendar is :attr:`PLAN_START_YEAR`.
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
        HORIZON_YEARS, INTEREST_RATE, COUNTRY, PRICE_BASIS_YEAR, PLAN_START_YEAR, WEATHER_YEAR, PERSPECTIVE_ID,
        SUBSIDY_MODE, FINANCING, ESCALATION, ENERGY_PRICES, INVESTMENT_OVERRIDES, SUBSIDY_CATALOG, ORIGINS,
    )

    #: Former key names of the top-level block, with the sentence that says what became of each.
    #: They are refused as ``parameters.unknown_key`` with that sentence as the message.
    RENAMED: ClassVar[Mapping[str, str]] = {
        "simulation_year": (
            "'simulation_year' was renamed `weather_year` in schema version 5 (renovisorissues #57): "
            "it is the year of the stages' weather, accepted and ignored on input. The calendar "
            "years of the rows are dated by `plan_start_year`."
        ),
    }

    #: Every key one :attr:`INVESTMENT_OVERRIDES` entry has, all of them required.
    ACCEPTED_OVERRIDE: ClassVar[Tuple[str, ...]] = (OVERRIDE_STAGE, OVERRIDE_MEASURE_ID, OVERRIDE_AMOUNT, OVERRIDE_SOURCE)

    #: Every key the :attr:`ESCALATION` block accepts.
    ACCEPTED_ESCALATION: ClassVar[Tuple[str, ...]] = (ESCALATION_GENERAL, ESCALATION_INVESTMENT, ESCALATION_FEED_IN, ESCALATION_ENERGY)

    #: Every key one carrier of the :attr:`ENERGY_PRICES` block accepts.
    ACCEPTED_ENERGY_PRICE: ClassVar[Tuple[str, ...]] = (PRICE_WORKING, PRICE_STANDING)

    #: Every key the :attr:`FINANCING` block accepts; the three loan fields are meaningless for a
    #: cash purchase and are refused there.
    ACCEPTED_FINANCING: ClassVar[Tuple[str, ...]] = (FINANCING_KIND, FINANCING_SHARE, FINANCING_INTEREST_RATE, FINANCING_TERM)

    #: The dotted path the top-level block is reported under in ``problems.json``.
    ROOT_PATH: ClassVar[str] = "parameters"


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


def _custom_error(err_type: str, message: str, accepted: Optional[Tuple[str, ...]] = None) -> PydanticCustomError:
    """Build a `PydanticCustomError` carrying a formatted message and optional accepted-values tuple."""
    ctx: Dict[str, object] = {"msg": message}
    if accepted is not None:
        ctx["accepted"] = accepted
    return PydanticCustomError(err_type, "{msg}", ctx)


def _init_error(loc: Tuple[Union[int, str], ...], err_type: str, message: str, input_value: object, accepted: Optional[Tuple[str, ...]] = None) -> InitErrorDetails:
    """Build one `InitErrorDetails` entry for multi-error `ValidationError.from_exception_data` collection."""
    return InitErrorDetails(type=_custom_error(err_type, message, accepted), loc=loc, input=input_value)


class Band(BaseModel):
    """Pydantic value object for an ordered uncertainty band ``{"min", "best", "max"}`` or a bare number.

    Accepts either a mapping with exact keys ``min``, ``best`` and ``max`` (ordered ``min <= best <= max``) or a bare
    finite number, which expands to an exact band with all three slots equal. Booleans and non-numeric values are
    refused. Converts to and from :class:`UncertainValue` so declarative codecs can share one band parser.

    Example::

        Band.model_validate(0.31).to_uncertain_value() == UncertainValue.exact(0.31)
        Band.model_validate({"min": 0.28, "best": 0.31, "max": 0.35}).to_uncertain_value()
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)

    min: float
    best: float
    max: float

    @model_validator(mode="before")
    @classmethod
    def _coerce_number_or_mapping(cls, value: object) -> object:
        """Accept a bare number as an exact band and require exact band keys on a mapping."""
        if isinstance(value, cls):
            return value
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                number = float(value)
            except OverflowError:
                number = math.inf  # a whole number no float can hold; refused like infinity
            if not math.isfinite(number):
                raise _custom_error("invalid", f"{value!r} is not a finite number.")
            return {"min": number, "best": number, "max": number}
        if isinstance(value, Mapping):
            if set(value) != set(ParameterKeys.BAND_KEYS):
                raise _custom_error("band_keys", f"{value!r} is not a band: a band states exactly min, best and max.", ParameterKeys.BAND_KEYS)
            return dict(value)
        raise _custom_error("invalid", f"{value!r} is not a number or a {{min, best, max}} band.")

    @model_validator(mode="after")
    def _check_ordered(self) -> "Band":
        """Refuse a band whose slots are not ordered ``min <= best <= max``."""
        if not self.min <= self.best <= self.max:
            raise _custom_error("band_order", f"band slots must be ordered min <= best <= max (got min={self.min}, best={self.best}, max={self.max}).")
        return self

    def check_bounds(self, *, above: Optional[float] = None, at_least: Optional[float] = None, at_most: Optional[float] = None) -> "Band":
        """Validate that every slot lies within the stated bounds and return self.

        Args:
            above: Exclusive lower bound, or None.
            at_least: Inclusive lower bound, or None.
            at_most: Inclusive upper bound, or None.

        Returns:
            Self when every slot satisfies every bound.

        Raises:
            PydanticCustomError: When any slot falls outside the stated bounds.
        """
        faults: List[str] = []
        slots = {"": self.best} if self.min == self.max else {"min: ": self.min, "best: ": self.best, "max: ": self.max}
        for slot_name, slot_value in slots.items():
            if above is not None and slot_value <= above:
                faults.append(f"{slot_name}{slot_value!r} is not above {above}.")
            elif at_least is not None and slot_value < at_least:
                faults.append(f"{slot_name}{slot_value!r} is below the smallest accepted value {at_least}.")
            elif at_most is not None and slot_value > at_most:
                faults.append(f"{slot_name}{slot_value!r} is above the largest accepted value {at_most}.")
        if faults:
            raise _custom_error("invalid", " ".join(faults))
        return self

    def to_uncertain_value(self) -> UncertainValue:
        """Return this band as an :class:`UncertainValue`."""
        return UncertainValue(best_estimate=self.best, minimum=self.min, maximum=self.max)

    @classmethod
    def from_uncertain_value(cls, value: UncertainValue) -> "Band":
        """Return a :class:`Band` from an :class:`UncertainValue`."""
        return cls(min=value.minimum, best=value.best_estimate, max=value.maximum)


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


class _Omitted(enum.Enum):
    """Sentinel distinguishing an omitted top-level key from an explicit ``null`` during Pydantic validation."""

    VALUE = "OMITTED"


class _ValidationVocabularies:
    """Static accepted-value tuples and error templates shared by the Pydantic input models and error mapper."""

    CARRIER_VALUES: ClassVar[Tuple[str, ...]] = tuple(member.value for member in EnergyCarrier)
    FINANCING_KINDS: ClassVar[Tuple[str, ...]] = tuple(member.value for member in FinancingKindName)
    SUBSIDY_MODES: ClassVar[Tuple[str, ...]] = tuple(member.value for member in SubsidyModeName)
    EMPTY_PRICE_MESSAGE: ClassVar[str] = "a carrier in energy_prices states at least one price; leave the carrier out to price it from the database."
    STRICT_CONFIG: ClassVar[ConfigDict] = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)


def _forbid_none(value: object) -> object:
    """Refuse an explicit ``null`` on keys that must be omitted rather than set to null."""
    if value is None:
        raise _custom_error("invalid", "null is not accepted; leave the key out to keep what the stages were priced under.")
    return value


def _forbid_feed_in_escalation(carrier: EnergyCarrier) -> EnergyCarrier:
    """Refuse ``ELECTRICITY_FEED_IN`` inside ``escalation.energy`` because it has no per-carrier escalation rate."""
    if carrier is EnergyCarrier.ELECTRICITY_FEED_IN:
        raise _custom_error(
            "feed_in_escalation",
            "the feed-in remuneration has no per-carrier rate of its own: a fixed tariff is held fixed for its contract "
            "period and then follows `escalation.feed_in`, and a market-linked rate (Ireland's Clean Export Guarantee) follows the ELECTRICITY rate.",
        )
    return carrier


def _reemit_errors(exc: ValidationError, prefix: Tuple[Union[int, str], ...]) -> List[InitErrorDetails]:
    """Re-wrap every error from a nested `ValidationError` under `prefix` so an outer model collects them all."""
    return [
        InitErrorDetails(
            type=PydanticCustomError(err["type"], "{msg}", {**(err.get("ctx") or {}), "msg": PlainMessages.of(err)}),
            loc=(*prefix, *err["loc"]),
            input=err["input"],
        )
        for err in exc.errors()
    ]


def _materialize_mappings(value: object) -> object:
    """Convert non-dict mappings recursively to plain dicts so strict Pydantic models accept any ``Mapping``."""
    if isinstance(value, Mapping):
        return {key: _materialize_mappings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_materialize_mappings(item) for item in value]
    return value


_EnumT = TypeVar("_EnumT", bound=enum.Enum)


def _parse_enum_spelling(value: object, enum_cls: type[_EnumT], noun: str, accepted: Tuple[str, ...]) -> _EnumT:
    """Parse one string enum value strictly, reporting accepted spellings for unknown strings."""
    if not isinstance(value, str):
        raise _custom_error("invalid", f"{value!r} is not a string.")
    try:
        return enum_cls(value)
    except ValueError as exc:
        raise _custom_error("invalid", f"{value!r} is no {noun}.", accepted) from exc


class _FinancingInput(BaseModel):
    """Declarative Pydantic model for the ``financing`` block (cash purchase or annuity loan)."""

    model_config = _ValidationVocabularies.STRICT_CONFIG

    kind: FinancingKindName
    financed_share: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    nominal_interest_rate: Optional[float] = Field(default=None, gt=-1.0)
    term_in_years: Optional[int] = Field(default=None, ge=1)

    @field_validator("kind", mode="before")
    @classmethod
    def _validate_kind(cls, value: object) -> FinancingKindName:
        """Parse `kind` strictly from string, reporting accepted spellings for unknown strings."""
        return _parse_enum_spelling(value, FinancingKindName, "financing kind", _ValidationVocabularies.FINANCING_KINDS)

    @field_validator("financed_share", "nominal_interest_rate", "term_in_years", mode="before")
    @classmethod
    def _validate_loan_fields(cls, value: object, info: ValidationInfo) -> object:
        """Refuse loan-only fields on a cash purchase and explicit nulls on a loan."""
        if "kind" not in info.data:
            return None
        if info.data["kind"] is FinancingKindName.CASH:
            raise _custom_error("invalid", f"{info.field_name!r} describes a loan, and this block buys for cash.")
        return _forbid_none(value)

    def to_plan(self) -> Optional[FinancingPlan]:
        """Convert this validated block into a `FinancingPlan`, or None for a cash purchase."""
        if self.kind is FinancingKindName.CASH:
            return None
        default = FinancingPlan()
        return FinancingPlan(
            financed_share=default.financed_share if self.financed_share is None else self.financed_share,
            nominal_interest_rate=default.nominal_interest_rate if self.nominal_interest_rate is None else self.nominal_interest_rate,
            term_in_years=default.term_in_years if self.term_in_years is None else self.term_in_years,
        )


class _EscalationInput(BaseModel):
    """Declarative Pydantic model for the ``escalation`` block."""

    model_config = _ValidationVocabularies.STRICT_CONFIG

    general: Annotated[Optional[float], BeforeValidator(_forbid_none), Field(gt=-1.0)] = None
    investment: Annotated[Optional[float], BeforeValidator(_forbid_none), Field(gt=-1.0)] = None
    feed_in: Annotated[Optional[float], BeforeValidator(_forbid_none), Field(gt=-1.0)] = None
    energy: Annotated[
        Optional[Dict[Annotated[EnergyCarrier, Field(strict=False), AfterValidator(_forbid_feed_in_escalation)], Annotated[float, Field(gt=-1.0)]]],
        BeforeValidator(_forbid_none),
    ] = None


class _CarrierPriceInput(BaseModel):
    """Declarative Pydantic model for one non-feed-in carrier inside ``energy_prices``."""

    model_config = _ValidationVocabularies.STRICT_CONFIG

    working_price_in_euro_per_kwh: Annotated[Optional[Band], BeforeValidator(_forbid_none)] = None
    standing_charge_in_euro_per_year: Annotated[Optional[Band], BeforeValidator(_forbid_none)] = None

    @field_validator("working_price_in_euro_per_kwh")
    @classmethod
    def _check_working_bounds(cls, band: Optional[Band]) -> Optional[Band]:
        """Ensure a stated working price lies inside `StatedPriceBounds`."""
        if band is None:
            return None
        return band.check_bounds(above=StatedPriceBounds.WORKING_PRICE_ABOVE_IN_EURO_PER_KWH, at_most=StatedPriceBounds.WORKING_PRICE_MAXIMUM_IN_EURO_PER_KWH)

    @field_validator("standing_charge_in_euro_per_year")
    @classmethod
    def _check_standing_bounds(cls, band: Optional[Band]) -> Optional[Band]:
        """Ensure a stated standing charge lies inside `StatedPriceBounds`."""
        if band is None:
            return None
        return band.check_bounds(at_least=StatedPriceBounds.STANDING_CHARGE_MINIMUM_IN_EURO_PER_YEAR, at_most=StatedPriceBounds.STANDING_CHARGE_MAXIMUM_IN_EURO_PER_YEAR)

    @model_validator(mode="after")
    def _require_at_least_one_term(self) -> "_CarrierPriceInput":
        """Refuse an empty carrier object that states neither working price nor standing charge."""
        if self.working_price_in_euro_per_kwh is None and self.standing_charge_in_euro_per_year is None:
            raise _custom_error("missing", _ValidationVocabularies.EMPTY_PRICE_MESSAGE, ParameterKeys.ACCEPTED_ENERGY_PRICE)
        return self

    def to_stated_price(self) -> StatedEnergyPrice:
        """Convert this validated entry to a :class:`StatedEnergyPrice`."""
        return StatedEnergyPrice(
            working_price_in_euro_per_kwh=self.working_price_in_euro_per_kwh.to_uncertain_value() if self.working_price_in_euro_per_kwh is not None else None,
            standing_charge_in_euro_per_year=self.standing_charge_in_euro_per_year.to_uncertain_value() if self.standing_charge_in_euro_per_year is not None else None,
        )


class _FeedInPriceInput(BaseModel):
    """Declarative Pydantic model for ``ELECTRICITY_FEED_IN`` inside ``energy_prices``."""

    model_config = _ValidationVocabularies.STRICT_CONFIG

    working_price_in_euro_per_kwh: Annotated[Optional[Band], BeforeValidator(_forbid_none)] = None
    standing_charge_in_euro_per_year: object = None

    @field_validator("working_price_in_euro_per_kwh")
    @classmethod
    def _check_feed_in_bounds(cls, band: Optional[Band]) -> Optional[Band]:
        """Ensure a stated feed-in rate lies inside `StatedPriceBounds`."""
        if band is None:
            return None
        return band.check_bounds(at_least=StatedPriceBounds.FEED_IN_MINIMUM_IN_EURO_PER_KWH, at_most=StatedPriceBounds.FEED_IN_MAXIMUM_IN_EURO_PER_KWH)

    @field_validator("standing_charge_in_euro_per_year", mode="before")
    @classmethod
    def _forbid_standing_charge(cls, _value: object) -> object:
        """Refuse any standing charge stated on the feed-in carrier."""
        raise _custom_error(
            "invalid",
            "the feed-in carrier is a remuneration per kWh sold and has no standing charge; state it for ELECTRICITY, whose contract the feed-in rate belongs to.",
        )

    @model_validator(mode="after")
    def _require_working_price(self) -> "_FeedInPriceInput":
        """Refuse an empty ``ELECTRICITY_FEED_IN`` block."""
        if self.working_price_in_euro_per_kwh is None:
            raise _custom_error("missing", _ValidationVocabularies.EMPTY_PRICE_MESSAGE, (ParameterKeys.PRICE_WORKING,))
        return self

    def to_stated_price(self) -> StatedEnergyPrice:
        """Convert this validated feed-in entry to a :class:`StatedEnergyPrice`."""
        assert self.working_price_in_euro_per_kwh is not None
        return StatedEnergyPrice(working_price_in_euro_per_kwh=self.working_price_in_euro_per_kwh.to_uncertain_value())


class _QuoteInput(BaseModel):
    """Declarative Pydantic model for one entry of ``investment_overrides``."""

    model_config = _ValidationVocabularies.STRICT_CONFIG

    stage: int = Field(ge=0)
    measure_id: str
    amount_in_euro: float = Field(gt=0.0)
    source: str

    @field_validator("source")
    @classmethod
    def _require_non_blank_source(cls, value: str) -> str:
        """Refuse a blank quote source because it is echoed beside the price it sets."""
        if not value.strip():
            raise _custom_error("invalid", "a quote names where it comes from; the source is echoed beside the price it sets.")
        return value

    def to_stated_quote(self, position: int) -> StatedQuote:
        """Convert this validated quote entry to a :class:`StatedQuote` at `position`."""
        return StatedQuote(stage=self.stage, measure_id=self.measure_id, amount_in_euro=self.amount_in_euro, source=self.source, position=position)


def _parse_energy_prices(value: object) -> Dict[EnergyCarrier, StatedEnergyPrice]:
    """Validate the ``energy_prices`` mapping in one pass, dispatching feed-in vs. retail carrier models."""
    if not isinstance(value, Mapping):
        raise _custom_error("invalid", f"{value!r} is not an object. Leave the key out to keep what the stages were priced under.")
    errors: List[InitErrorDetails] = []
    stated: Dict[EnergyCarrier, StatedEnergyPrice] = {}
    for spelling, raw_entry in value.items():
        if not isinstance(spelling, str) or spelling not in _ValidationVocabularies.CARRIER_VALUES:
            errors.append(_init_error((str(spelling),), "unknown_key", f"{spelling!r} is no energy carrier.", raw_entry, _ValidationVocabularies.CARRIER_VALUES))
            continue
        carrier = EnergyCarrier(spelling)
        model_cls: Union[type[_FeedInPriceInput], type[_CarrierPriceInput]] = _FeedInPriceInput if carrier is EnergyCarrier.ELECTRICITY_FEED_IN else _CarrierPriceInput
        try:
            stated[carrier] = model_cls.model_validate(raw_entry).to_stated_price()
        except ValidationError as exc:
            errors.extend(_reemit_errors(exc, (spelling,)))
    if errors:
        raise ValidationError.from_exception_data(ParameterKeys.ENERGY_PRICES, errors)
    return stated


def _parse_investment_overrides(value: object) -> Tuple[StatedQuote, ...]:
    """Validate the ``investment_overrides`` list in one pass, including duplicate ``(stage, measure_id)`` checks."""
    if not isinstance(value, list):
        raise _custom_error("invalid", f"{value!r} is not a list of quotes; each quote is an object with {', '.join(ParameterKeys.ACCEPTED_OVERRIDE)}.")
    errors: List[InitErrorDetails] = []
    quotes: List[StatedQuote] = []
    seen: Dict[Tuple[int, str], int] = {}
    for position, entry in enumerate(value):
        if not isinstance(entry, Mapping):
            msg = f"{entry!r} is not a quote; a quote is an object with {', '.join(ParameterKeys.ACCEPTED_OVERRIDE)}."
            errors.append(_init_error((position,), "invalid", msg, entry, ParameterKeys.ACCEPTED_OVERRIDE))
            continue
        try:
            quote = _QuoteInput.model_validate(entry).to_stated_quote(position)
        except ValidationError as exc:
            errors.extend(_reemit_errors(exc, (position,)))
            continue
        key = (quote.stage, quote.measure_id)
        if key in seen:
            msg = f"a second quote for {quote.measure_id!r} in stage {quote.stage} (the first is entry {seen[key]}); one measure of one stage has one quote."
            errors.append(_init_error((position,), "duplicate", msg, entry))
            continue
        seen[key] = position
        quotes.append(quote)
    if errors:
        raise ValidationError.from_exception_data(ParameterKeys.INVESTMENT_OVERRIDES, errors)
    return tuple(quotes)


class _StagedParametersInput(BaseModel):
    """Declarative Pydantic v2 schema for the top-level staged ``--parameters`` JSON object."""

    model_config = _ValidationVocabularies.STRICT_CONFIG

    horizon_years: Annotated[Optional[int], BeforeValidator(_forbid_none), Field(ge=1)] = None
    interest_rate: Annotated[Optional[float], BeforeValidator(_forbid_none), Field(gt=-1.0)] = None
    country: Union[str, _Omitted] = Field(default=_Omitted.VALUE, validate_default=True)
    plan_start_year: Optional[int] = Field(default=None, ge=PlanYearBounds.MINIMUM, le=PlanYearBounds.MAXIMUM)
    price_basis_year: Optional[int] = Field(default=None, validate_default=True)
    weather_year: object = None
    perspective_id: Annotated[Optional[str], BeforeValidator(_forbid_none)] = None
    subsidy_mode: Optional[SubsidyModeName] = None
    financing: Annotated[Optional[_FinancingInput], BeforeValidator(_forbid_none)] = None
    escalation: Annotated[Optional[_EscalationInput], BeforeValidator(_forbid_none)] = None
    energy_prices: Annotated[Optional[Dict[EnergyCarrier, StatedEnergyPrice]], BeforeValidator(_parse_energy_prices)] = None
    investment_overrides: Annotated[Tuple[StatedQuote, ...], BeforeValidator(_parse_investment_overrides)] = ()
    subsidy_catalog: object = None
    origins: object = None

    @field_validator("country", mode="before")
    @classmethod
    def _validate_country(cls, value: object, info: ValidationInfo) -> str:
        """Resolve and validate ``country`` against the stages' country, with no default."""
        stored_country: Optional[str] = info.context.get("stored_country") if info.context else None
        if value is _Omitted.VALUE:
            if stored_country is None:
                raise _custom_error(
                    "missing",
                    "no stage says which country it was priced for — neither its stored evaluation nor its stored inputs "
                    "— and there is no default country: name `country` in the --parameters file.",
                )
            return stored_country
        if not isinstance(value, str):
            raise _custom_error("invalid", f"{value!r} is not a string.")
        if not (len(value) == 2 and value.isalpha() and value.isupper()):
            raise _custom_error("invalid", f"{value!r} is not an upper-case ISO-3166 alpha-2 country code.")
        if stored_country is not None and value != stored_country:
            raise _custom_error(
                "mismatch",
                f"the parameters name {value!r} but the stages were priced for {stored_country!r}; one plan is one country's price data, and the stages decide which.",
            )
        return value

    @field_validator("price_basis_year", mode="before")
    @classmethod
    def _validate_price_basis_year(cls, value: object, info: ValidationInfo) -> Optional[int]:
        """Resolve and validate ``price_basis_year`` against the stages and ``plan_start_year``."""
        stored_year: Optional[int] = info.context.get("stored_price_basis_year") if info.context else None
        plan_start_year: Optional[int] = info.data.get("plan_start_year")
        if value is None:
            if stored_year is None and plan_start_year is not None:
                return None
            if stored_year is None:
                raise _custom_error(
                    "missing",
                    "no stage says which price basis year it was priced at — neither its stored evaluation nor its stored "
                    "inputs — and re-deriving one from the weather year would price the plan at a level none of its runs "
                    "used: name `price_basis_year` or `plan_start_year` in the --parameters file, or re-run the jobs.",
                )
            return stored_year
        if isinstance(value, bool) or not isinstance(value, int):
            raise _custom_error("invalid", f"{value!r} is not a whole number.")
        if stored_year is not None and value != stored_year:
            raise _custom_error(
                "mismatch",
                f"the parameters name {value} but the stages were priced at {stored_year}; the stored inputs cannot be re-based without re-running them.",
            )
        return value

    @field_validator("subsidy_mode", mode="before")
    @classmethod
    def _validate_subsidy_mode(cls, value: object) -> SubsidyModeName:
        """Parse `subsidy_mode` strictly from string, reporting accepted spellings for unknown strings."""
        return _parse_enum_spelling(value, SubsidyModeName, "subsidy mode", _ValidationVocabularies.SUBSIDY_MODES)


def _format_loc(loc: Tuple[Union[int, str], ...], *, include_indices: bool) -> str:
    """Format a Pydantic error location tuple as a dotted ``parameters.*`` path."""
    path = ParameterKeys.ROOT_PATH
    for segment in loc:
        if isinstance(segment, int):
            if include_indices:
                path = f"{path}[{segment}]"
        else:
            path = f"{path}.{segment}"
    return path


def _accepted_keys_for_parent(parent_loc: Tuple[Union[int, str], ...]) -> Optional[Tuple[str, ...]]:
    """Return the accepted keys tuple for an ``extra_forbidden`` error under `parent_loc`."""
    fixed: Dict[Tuple[Union[int, str], ...], Tuple[str, ...]] = {
        (): ParameterKeys.ACCEPTED,
        (ParameterKeys.FINANCING,): ParameterKeys.ACCEPTED_FINANCING,
        (ParameterKeys.ESCALATION,): ParameterKeys.ACCEPTED_ESCALATION,
    }
    if parent_loc in fixed:
        return fixed[parent_loc]
    if len(parent_loc) == 2 and parent_loc[0] == ParameterKeys.ENERGY_PRICES:
        return ParameterKeys.ACCEPTED_ENERGY_PRICE
    if len(parent_loc) == 2 and parent_loc[0] == ParameterKeys.INVESTMENT_OVERRIDES and isinstance(parent_loc[1], int):
        return ParameterKeys.ACCEPTED_OVERRIDE
    return None


def _map_single_error(loc: Tuple[Union[int, str], ...], err: ErrorDetails) -> ParameterProblem:
    """Map one normalized Pydantic error onto a `ParameterProblem` preserving path, code and accepted."""
    err_type, message = err["type"], PlainMessages.of(err)
    accepted_raw = (err.get("ctx") or {}).get("accepted")
    accepted: Optional[Tuple[Any, ...]] = tuple(accepted_raw) if isinstance(accepted_raw, (tuple, list)) else None
    path = _format_loc(loc, include_indices=True)

    if err_type in ("extra_forbidden", "unknown_key"):
        parent_loc = loc[:-1]
        if err_type == "extra_forbidden":
            accepted = _accepted_keys_for_parent(parent_loc)
            if not parent_loc and loc and isinstance(loc[0], str) and loc[0] in ParameterKeys.RENAMED:
                message = ParameterKeys.RENAMED[loc[0]]
        code_path = _format_loc(parent_loc, include_indices=False)
        return ParameterProblem(path=path, code=ParameterProblemCodes.UNKNOWN_KEY.format(path=code_path), message=message, accepted=accepted)

    code_path = _format_loc(loc, include_indices=False)
    templates = {"missing": ParameterProblemCodes.MISSING, "mismatch": ParameterProblemCodes.MISMATCH, "duplicate": ParameterProblemCodes.DUPLICATE}
    if err_type == "missing" and loc == (ParameterKeys.FINANCING, ParameterKeys.FINANCING_KIND) and accepted is None:
        accepted = _ValidationVocabularies.FINANCING_KINDS
    template = templates.get(err_type, ParameterProblemCodes.INVALID)
    return ParameterProblem(path=path, code=template.format(path=code_path), message=message, accepted=accepted)


def _problems_from_validation_error(exc: ValidationError) -> Tuple[ParameterProblem, ...]:
    """Convert a Pydantic `ValidationError` into `ParameterProblem` rows with exact paths, codes and accepted sets."""
    errors = exc.errors()
    suppressed = {err["loc"][:-1] for err in errors if err["loc"] and err["loc"][-1] == "[key]"}
    problems: List[ParameterProblem] = []
    band_slot_messages: Dict[Tuple[Union[int, str], ...], List[str]] = {}

    for err in errors:
        loc = err["loc"]
        if loc and loc[-1] == "[key]":
            key_loc = loc[:-1]
            key_path = _format_loc(key_loc, include_indices=True)
            if err["type"] == "feed_in_escalation":
                code = ParameterProblemCodes.INVALID.format(path=_format_loc(key_loc, include_indices=False))
                problems.append(ParameterProblem(path=key_path, code=code, message=err["msg"]))
            else:
                code = ParameterProblemCodes.UNKNOWN_KEY.format(path=_format_loc(key_loc[:-1], include_indices=False))
                message = f"{key_loc[-1]!r} is no energy carrier."
                problems.append(ParameterProblem(path=key_path, code=code, message=message, accepted=_ValidationVocabularies.CARRIER_VALUES))
            continue
        if loc in suppressed:
            continue
        if len(loc) == 4 and loc[0] == ParameterKeys.ENERGY_PRICES and isinstance(loc[3], str) and loc[3] in ParameterKeys.BAND_KEYS:
            band_slot_messages.setdefault(loc[:3], []).append(f"{loc[3]}: {PlainMessages.of(err)}")
            continue
        problems.append(_map_single_error(loc, err))

    for band_loc, messages in band_slot_messages.items():
        code = ParameterProblemCodes.INVALID.format(path=_format_loc(band_loc, include_indices=False))
        problems.append(ParameterProblem(path=_format_loc(band_loc, include_indices=True), code=code, message=" ".join(messages)))
    return tuple(problems)


@dataclass(frozen=True)
class StagedParameters:
    """A parsed `--parameters` file of `python -m hisim.economics staged`.

    It holds the engine parameter record to price with, the perspective the caller named, the financing and subsidy
    overrides, and every fault found. `parameters` is None exactly when `problems` is non-empty; the CLI then writes
    `problems.json` and exits 2. Three accepted keys are ignored when read: `weather_year` (a fact of the stages),
    `subsidy_catalog` (the catalogue actually used comes from the shipped directory or `--subsidy-catalog`) and
    `origins`. They are accepted so a document's own `parameters` block is a legal input file.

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
        problems: Every fault found, in the order found.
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
                exception.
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

        resolved_country = stored_country if stored_country is not None else (stored.country if stored is not None else None)
        resolved_basis_year = stored_price_basis_year if stored_price_basis_year is not None else (stored.price_basis_year if stored is not None else None)
        try:
            validated = _StagedParametersInput.model_validate(
                _materialize_mappings(raw),
                context={"stored_country": resolved_country, "stored_price_basis_year": resolved_basis_year},
            )
        except ValidationError as exc:
            raw_perspective = raw.get(ParameterKeys.PERSPECTIVE_ID)
            return cls(
                parameters=None,
                perspective_id=raw_perspective if isinstance(raw_perspective, str) else None,
                problems=_problems_from_validation_error(exc),
            )

        overrides = cls._engine_overrides(validated)
        # With no stored parameters the record is built from the overrides alone, so no field
        # default can stand in for a country: `_validate_country` has already refused a file that
        # names none, and `country` is therefore always in `overrides` on this branch.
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
    def _engine_overrides(validated: _StagedParametersInput) -> Dict[str, Any]:
        """Collect the `EconomicParameters` field overrides from a validated staged-parameters model."""
        assert isinstance(validated.country, str)
        esc = validated.escalation
        candidates: Tuple[Tuple[str, object], ...] = (
            ("country", validated.country),
            ("observation_period_in_years", validated.horizon_years),
            ("interest_rate", validated.interest_rate),
            ("price_basis_year", validated.price_basis_year),
            ("general_price_escalation_rate", esc.general if esc is not None else None),
            ("investment_price_escalation_rate", esc.investment if esc is not None else None),
            ("feed_in_escalation_rate", esc.feed_in if esc is not None else None),
            ("energy_price_escalation_rates", dict(esc.energy) if esc is not None and esc.energy is not None else None),
            ("energy_prices", dict(validated.energy_prices) if validated.energy_prices is not None else None),
        )
        return {name: val for name, val in candidates if val is not None}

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
            ParameterKeys.ENERGY_PRICES: {
                carrier.value: {key: value.per_slot().to_band() for key, value, _origin in price.fields()} for carrier, price in prices
            },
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
