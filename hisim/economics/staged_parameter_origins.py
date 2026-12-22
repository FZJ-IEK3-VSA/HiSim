"""The origins the staged command states for the assumptions its `--parameters` block sets (cost provenance spec D20).

The staged command builds the economic parameters and the financing plan of a plan from the block a reader or the
RenoVisor backend writes. Whoever builds the parameters states where each value comes from, so every assumption the
block sets is a CONFIG_OVERRIDE whose source text names its key, also when the value equals the engine's default:
``"horizon_years": 20`` is recorded as the block's statement, not as the engine's default horizon. An assumption the
block leaves out keeps the statement of the stages' stored parameters, if any, and is otherwise told by comparing it
with the engine's default (`engine_defaults.EngineDefaults.record_for`).

Example::

    parsed = StagedParameterOrigins.applied(StagedParameters.from_mapping(raw, stored), raw)
    parsed.parameters.stated_origins["interest_rate"].source_text  # "the staged command's --parameters block (parameters.interest_rate)"
"""

from __future__ import annotations

from dataclasses import replace
from types import MappingProxyType
from typing import Any, ClassVar, Dict, Mapping, Tuple

from hisim.economics.provenance import ParameterOrigin, StatedProvenance
from hisim.economics.staged_parameters import ParameterKeys, StagedParameters


class StagedParameterOrigins:
    """States a CONFIG_OVERRIDE origin for every assumption a parsed `--parameters` block sets.

    `PARAMETER_FIELDS` and `LOAN_FIELDS` map a key path of the block to the field of `EconomicParameters` and of
    `FinancingPlan` it sets; `applied` adds one `StatedProvenance` per key the block states.
    """

    #: The source text of an assumption the block sets; ``{path}`` is the key's dotted path, as problems name it.
    SOURCE_TEXT: ClassVar[str] = "the staged command's --parameters block ({path})"
    #: Key path of the block -> the field of `EconomicParameters` it sets.
    PARAMETER_FIELDS: ClassVar[Mapping[Tuple[str, ...], str]] = MappingProxyType({
        (ParameterKeys.HORIZON_YEARS,): "observation_period_in_years",
        (ParameterKeys.INTEREST_RATE,): "interest_rate",
        (ParameterKeys.ESCALATION, ParameterKeys.ESCALATION_GENERAL): "general_price_escalation_rate",
        (ParameterKeys.ESCALATION, ParameterKeys.ESCALATION_INVESTMENT): "investment_price_escalation_rate",
        (ParameterKeys.ESCALATION, ParameterKeys.ESCALATION_FEED_IN): "feed_in_escalation_rate",
        (ParameterKeys.ESCALATION, ParameterKeys.ESCALATION_ENERGY): "energy_price_escalation_rates",
        (ParameterKeys.ENERGY_PRICES,): "energy_prices",
    })
    #: Key path of the block -> the field of `FinancingPlan` it sets, for a loan.
    LOAN_FIELDS: ClassVar[Mapping[Tuple[str, ...], str]] = MappingProxyType({
        (ParameterKeys.FINANCING, ParameterKeys.FINANCING_SHARE): "financed_share",
        (ParameterKeys.FINANCING, ParameterKeys.FINANCING_INTEREST_RATE): "nominal_interest_rate",
        (ParameterKeys.FINANCING, ParameterKeys.FINANCING_TERM): "term_in_years",
    })

    @staticmethod
    def statements(raw: Mapping[str, Any], fields: Mapping[Tuple[str, ...], str]) -> Dict[str, StatedProvenance]:
        """Return the statement of every field whose key path the block states with a value other than null.

        Example: ``statements({"interest_rate": 0.03, "escalation": {"general": null}}, PARAMETER_FIELDS)`` is
        ``{"interest_rate": StatedProvenance(CONFIG_OVERRIDE, source_text="the staged command's --parameters block
        (parameters.interest_rate)")}``.

        Args:
            raw: The `--parameters` block as read, already accepted by `StagedParameters.from_mapping`.
            fields: Key path -> field name, `PARAMETER_FIELDS` or `LOAN_FIELDS`.

        Returns:
            Field name -> its statement, for the key paths the block states.
        """
        stated: Dict[str, StatedProvenance] = {}
        for path, field_name in fields.items():
            value: Any = raw
            for key in path:
                value = value.get(key) if isinstance(value, Mapping) else None
            if value is not None:
                dotted = ".".join((ParameterKeys.ROOT_PATH, *path))
                stated[field_name] = StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text=StagedParameterOrigins.SOURCE_TEXT.format(path=dotted))
        return stated

    @staticmethod
    def applied(parsed: StagedParameters, raw: Mapping[str, Any]) -> StagedParameters:
        """Return the parsed block with the origins of what it sets stated on its parameters and its loan.

        The parameters keep the statements of the stages' stored record for what the block leaves out; a loan's terms
        are stated where the block's `financing` sets them. A refused block (no parameters) is returned unchanged.

        Args:
            parsed: The result of `StagedParameters.from_mapping` over `raw`.
            raw: The block it was read from.

        Returns:
            A copy of `parsed` whose `parameters.stated_origins` and `financing.stated_origins` hold the statements.
        """
        if parsed.parameters is None:
            return parsed
        stated = {**parsed.parameters.stated_origins, **StagedParameterOrigins.statements(raw, StagedParameterOrigins.PARAMETER_FIELDS)}
        financing = parsed.financing
        if financing is not None:
            financing = replace(financing, stated_origins=StagedParameterOrigins.statements(raw, StagedParameterOrigins.LOAN_FIELDS))
        return replace(parsed, parameters=replace(parsed.parameters, stated_origins=stated), financing=financing)
