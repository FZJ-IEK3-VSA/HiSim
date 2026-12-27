"""The batch files of AI cost estimates, their loader, and the cost-database values the repository check holds to them.

An estimate batch is the set of estimates one agent run produced. Its batch file,
``hisim/cost_database/estimates/<date>_<name>.json``, records the date, the model, the brief both agents were given,
and per estimated value the first agent's band, the registry sources it read and its reasoning, and the same for a
second agent that saw neither the first value nor its sources (the blind second estimate). A registry entry of kind
EXPERT_ESTIMATE and author `ai` names the file in its `estimate_batch` field, and every value that cites that entry
must equal the estimate the file states. The procedure the agents follow is in the README of the estimates directory.
Two cases differ: a correction of a factual error and a decision of the project owner (`estimate_rulings.py`).

The July 2026 placeholders cite `src_ai_estimates`, an AI estimate entry that has no batch file. It is the one
legacy entry (`CommittedEstimates.LEGACY_SOURCE_IDS`) the check lets pass without a batch; a test holds the number of
values resting on it to a ceiling that only goes down.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Tuple, Union

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.evidence_vocabulary import EvidenceAuthor
from hisim.contracts.provenance import ParameterProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.escalation import EscalationRecords
from hisim.economics.catalog_entries import DeviceEntry, EnergyPriceEntry
from hisim.economics.database import CostDatabase
from hisim.economics.estimate_rulings import EstimateCorrection, OwnerDecision, RulingFields
from hisim.economics.sources import EvidenceStatement, SourceRegistry


@dataclass(frozen=True)
class AgentEstimate:
    """One agent's estimate of one value: its band, the registry sources it read and its reasoning.

    Example: ``{"value": {"min": 1300, "best_estimate": 1600, "max": 2000}, "sources_read": ["src_seai_hp_grant"],
    "reasoning": "..."}``. `sources_read` may be empty (a judgement from general knowledge); every id in it must be a
    registry entry, so a reviewer can open what the agent read.
    """

    value: UncertainValue
    sources_read: Tuple[str, ...]
    reasoning: str

    #: The keys of an estimate in the batch file.
    KEYS: ClassVar[FrozenSet[str]] = frozenset({"value", "sources_read", "reasoning"})

    @classmethod
    def from_json(cls, raw: Any, context: str) -> "AgentEstimate":
        """Parse one agent's estimate: a band, a list of registry source ids and a non-empty reasoning.

        Source ids carry no excerpt suffix (``src_x#excerpt``): the registry stores no excerpts yet, so such a suffix
        could not be resolved and is refused rather than read past.

        Args:
            raw: The estimate as it stands in the file, without the second estimate's `agrees` key.
            context: The location of the estimate, quoted in the errors.

        Returns:
            The parsed estimate.

        Raises:
            CostDataError: If the estimate is not an object, a key is missing or unknown, the band is malformed,
                `sources_read` is not a list of strings or holds an excerpt suffix, or `reasoning` is empty.
        """
        if not isinstance(raw, dict):
            raise CostDataError(f"{context} must be an object {{value, sources_read, reasoning}}, got {raw!r}.")
        if set(raw.keys()) != cls.KEYS:
            raise CostDataError(f"{context} must hold exactly {sorted(cls.KEYS)}, got {sorted(raw.keys())}.")
        value = RulingFields.band(raw["value"], f"{context}.value")
        sources_read = raw["sources_read"]
        if not isinstance(sources_read, list) or not all(isinstance(source_id, str) and source_id for source_id in sources_read):
            raise CostDataError(f"{context}.sources_read must be a list of registry source ids, got {sources_read!r}.")
        with_excerpt = [source_id for source_id in sources_read if "#" in source_id]
        if with_excerpt:
            raise CostDataError(f"{context}.sources_read cites excerpts {with_excerpt}, but the registry stores no excerpts yet; cite the source id.")
        if not isinstance(raw["reasoning"], str) or not raw["reasoning"].strip():
            raise CostDataError(f"{context}.reasoning must be a non-empty text.")
        return cls(value=value, sources_read=tuple(sources_read), reasoning=raw["reasoning"])


@dataclass(frozen=True)
class BatchEstimate:
    """The estimate of one cost-database value in a batch file: the parameter, its unit, and the two blind estimates.

    `parameter` is the value's path as the provenance ledger names it, e.g.
    ``devices_IE.HEAT_PUMP@2026.specific_investment`` in ``EUR/kW``. `first` is the estimate that is committed,
    `second` the blind second estimate. The file states whether the two agree (`agrees`); the loader recomputes it and
    refuses a file whose flag differs or whose estimates disagree, because a disagreeing pair goes to a person and is
    not committed.

    At most one of two blocks beside the estimates changes the committed value: `correction`, where a published page
    proves a factual error of both estimates, and `owner_decision`, where the project owner chose the value. Only an
    owner decision lets a disagreeing pair into a batch file.
    """

    parameter: str
    unit: str
    first: AgentEstimate
    second: AgentEstimate
    correction: Optional[EstimateCorrection] = None
    owner_decision: Optional[OwnerDecision] = None

    #: The keys of an estimate entry in the batch file.
    KEYS: ClassVar[FrozenSet[str]] = frozenset({"parameter", "unit", "value", "sources_read", "reasoning", "second_estimate"})
    #: The keys of the two blocks that change the committed value; an entry holds at most one of them.
    RULING_KEYS: ClassVar[FrozenSet[str]] = frozenset({"correction", "owner_decision"})
    #: The files whose sources and author stand once for a whole table or path, so that no single number can cite a ruling.
    FILES_WITHOUT_RULINGS: ClassVar[Tuple[str, ...]] = ("escalation_defaults_", f"{CostDatabase.CO2_FILE_STEM}.")

    @property
    def committed(self) -> UncertainValue:
        """The band the database must state: the owner's or the corrected one where there is one, else the first estimate's."""
        if self.owner_decision is not None:
            return self.owner_decision.value
        return self.first.value if self.correction is None else self.correction.value

    @staticmethod
    def estimates_agree(first: UncertainValue, second: UncertainValue) -> bool:
        """Return whether two estimates of one value agree: each best estimate lies inside the other's band.

        The bands are inclusive. Example: 1600 in [1300, 2000] and 1500 in [1200, 1900] agree; 1600 in [1500, 1700]
        and 1400 in [1200, 1550] do not, since 1400 lies below 1500. A band is never widened to make two estimates
        agree: the band states the spread between buildings, not how sure the estimate is.

        Args:
            first: The first agent's band.
            second: The second agent's band.

        Returns:
            True if both best estimates lie inside the other band.
        """
        return first.minimum <= second.best_estimate <= first.maximum and second.minimum <= first.best_estimate <= second.maximum

    @classmethod
    def from_json(cls, raw: Any, batch_date: date, context: str) -> "BatchEstimate":
        """Parse one estimate entry of a batch file and check the agreement of its two estimates.

        Example: ``{"parameter": "devices_IE.HEAT_PUMP@2026.specific_investment", "unit": "EUR/kW", "value": {...},
        "sources_read": [...], "reasoning": "...", "second_estimate": {"value": {...}, "sources_read": [...],
        "reasoning": "...", "agrees": true}}``, and optionally a `correction` or an `owner_decision`.

        Args:
            raw: The entry as it stands in the file.
            batch_date: The date of the batch; an owner decision about it cannot be older.
            context: The location of the entry, quoted in the errors.

        Returns:
            The parsed entry.

        Raises:
            CostDataError: If the entry is not an object, a key is missing or unknown, `parameter` or `unit` is empty,
                an estimate is invalid (`AgentEstimate.from_json`), `agrees` is not a boolean or differs from what the
                two bands say, the two estimates disagree without an owner decision, both rulings are present, the
                parameter is an escalation rate or a CO2 price point, which can hold no ruling, or the ruling is invalid (`EstimateCorrection`, `OwnerDecision`).
        """
        if not isinstance(raw, dict) or set(raw.keys()) - cls.RULING_KEYS != cls.KEYS:
            got = sorted(raw.keys()) if isinstance(raw, dict) else raw
            raise CostDataError(f"{context} must be an object with exactly {sorted(cls.KEYS)} and at most one of {sorted(cls.RULING_KEYS)}, got {got!r}.")
        for key in ("parameter", "unit"):
            if not isinstance(raw[key], str) or not raw[key].strip():
                raise CostDataError(f"{context}.{key} must be a non-empty text, got {raw[key]!r}.")
        context = f"{context} ({raw['parameter']})"
        first = AgentEstimate.from_json({key: raw[key] for key in AgentEstimate.KEYS}, context)
        second_raw = raw["second_estimate"]
        if not isinstance(second_raw, dict) or not isinstance(second_raw.get("agrees"), bool):
            raise CostDataError(f"{context}.second_estimate must be an object with a boolean agrees, got {second_raw!r}.")
        second = AgentEstimate.from_json({key: value for key, value in second_raw.items() if key != "agrees"}, f"{context}.second_estimate")
        agree = cls.estimates_agree(first.value, second.value)
        if second_raw["agrees"] != agree:
            raise CostDataError(f"{context}: second_estimate.agrees is {second_raw['agrees']}, but the bands say {agree} (each best estimate inside the other's band).")
        if cls.RULING_KEYS & set(raw.keys()) and raw["parameter"].startswith(cls.FILES_WITHOUT_RULINGS):
            raise CostDataError(
                f"{context}: a correction or an owner decision can be recorded for a field of a device or energy price row only. The escalation "
                "rates of a table and the points of a CO2 price path share one statement of sources, so a single number of them cannot cite it."
            )
        if cls.RULING_KEYS <= set(raw.keys()):
            raise CostDataError(f"{context} holds a correction and an owner_decision; the owner's decision alone states the value.")
        if not agree and "owner_decision" not in raw:
            raise CostDataError(f"{context}: the two estimates disagree; a disagreeing pair goes to a person and is not committed.")
        correction, owner_decision = None, None
        if "correction" in raw:
            correction = EstimateCorrection.from_json(raw["correction"], f"{context}.correction")
            correction.check_against(first.value, second.value, f"{context}.correction")
        if "owner_decision" in raw:
            owner_decision = OwnerDecision.from_json(raw["owner_decision"], batch_date, f"{context}.owner_decision")
        return cls(parameter=raw["parameter"], unit=raw["unit"], first=first, second=second, correction=correction, owner_decision=owner_decision)

    def states(self, value: Union[UncertainValue, float]) -> bool:
        """Return whether a value of the database equals the band `committed` of this entry.

        A field the database stores as a band (a price) must equal the estimate's minimum, best estimate and maximum.
        A field it stores as one number (a service life, an emission factor) must equal the best estimate; the band
        of such an estimate serves the agreement rule only. Example: the estimate 18 in [15, 22] states a service life
        of 18 a, not of 20 a.

        Args:
            value: The committed value, as the ledger records it.

        Returns:
            True if the value is what the estimate states.
        """
        stated = self.committed
        if isinstance(value, UncertainValue):
            return (value.minimum, value.best_estimate, value.maximum) == (stated.minimum, stated.best_estimate, stated.maximum)
        return float(value) == stated.best_estimate


@dataclass(frozen=True)
class EstimateBatch:
    """One batch file: the estimates one agent run produced, with the date, the model and the brief.

    The file's name is the batch's name, ``<date>_<name>.json``, and the registry entry of the batch names it in
    `estimate_batch`. Example: ``2027-01-15_ie_heat_generators.json`` holds ``"batch": "2027-01-15_ie_heat_generators",
    "date": "2027-01-15"``.
    """

    name: str
    batch_date: date
    model: str
    brief: str
    estimates: Mapping[str, BatchEstimate]

    #: The directory of the batch files, beside the registry of the cost database.
    DIRECTORY_NAME: ClassVar[str] = "estimates"
    #: The keys of a batch file.
    KEYS: ClassVar[FrozenSet[str]] = frozenset({"batch", "date", "model", "brief", "estimates"})
    #: How the parameters of RenoVisor's envelope cost overlay begin, e.g.
    #: ``envelope_cost_overlay.IE.basement_ceiling_insulation[stone_wool,glass_wool]``. The overlay lies outside the
    #: cost database, so `tests/renovisor/test_envelope_cost_overlay.py` holds its rows to their batch.
    OVERLAY_PARAMETER_PREFIX: ClassVar[str] = "envelope_cost_overlay."
    #: A batch name: an ISO date, an underscore and a lowercase name of letters, digits and underscores.
    NAME_PATTERN: ClassVar["re.Pattern[str]"] = SourceRegistry.ESTIMATE_BATCH_NAME_PATTERN

    @classmethod
    def path_of(cls, cost_database_path: str, name: str) -> str:
        """Return the path of the batch file a registry entry names, e.g. ``<database>/estimates/<name>.json``."""
        return os.path.join(cost_database_path, cls.DIRECTORY_NAME, f"{name}.json")

    @classmethod
    def load(cls, path: str) -> "EstimateBatch":
        """Read and check one batch file; its file name without ``.json`` is the batch name it must state.

        Raises:
            CostDataError: If the file is not valid JSON or fails `from_json`.
        """
        with open(path, encoding="utf-8") as file:
            try:
                raw = json.load(file)
            except json.JSONDecodeError as err:
                raise CostDataError(f"Estimate batch {path} is not valid JSON: {err}") from err
        return cls.from_json(raw, os.path.splitext(os.path.basename(path))[0])

    @classmethod
    def from_json(cls, raw: Any, file_stem: str) -> "EstimateBatch":
        """Parse a batch file's content and check it against the name of the file it was read from.

        Args:
            raw: The parsed JSON of the file.
            file_stem: The file name without ``.json``.

        Returns:
            The batch, its estimates keyed by parameter.

        Raises:
            CostDataError: If the content is not an object with exactly the batch keys, `batch` differs from the file
                name or is not ``<date>_<name>``, `date` is not the date the name starts with, `model` or `brief` is
                empty, `estimates` is empty or not a list, an estimate is invalid (`BatchEstimate.from_json`), or two
                estimates name one parameter.
        """
        context = f"Estimate batch {file_stem}"
        if not isinstance(raw, dict) or set(raw.keys()) != cls.KEYS:
            got = sorted(raw.keys()) if isinstance(raw, dict) else raw
            raise CostDataError(f"{context} must be an object with exactly {sorted(cls.KEYS)}, got {got!r}.")
        match = cls.NAME_PATTERN.fullmatch(str(raw["batch"]))
        if raw["batch"] != file_stem or match is None:
            raise CostDataError(f"{context}: batch {raw['batch']!r} must equal the file name and read <YYYY-MM-DD>_<lowercase_name>.")
        if raw["date"] != match.group(1):
            raise CostDataError(f"{context}: date {raw['date']!r} is not the date {match.group(1)} the batch name starts with.")
        try:
            batch_date = datetime.strptime(raw["date"], "%Y-%m-%d").date()
        except ValueError as err:
            raise CostDataError(f"{context}: date {raw['date']!r} is not a calendar date.") from err
        for key in ("model", "brief"):
            if not isinstance(raw[key], str) or not raw[key].strip():
                raise CostDataError(f"{context}: {key} must be a non-empty text.")
        if not isinstance(raw["estimates"], list) or not raw["estimates"]:
            raise CostDataError(f"{context}: estimates must be a non-empty list.")
        estimates: Dict[str, BatchEstimate] = {}
        for index, estimate_raw in enumerate(raw["estimates"]):
            estimate = BatchEstimate.from_json(estimate_raw, batch_date, f"{context}.estimates[{index}]")
            if estimate.parameter in estimates:
                raise CostDataError(f"{context}: two estimates name {estimate.parameter!r}; a batch estimates each value once.")
            estimates[estimate.parameter] = estimate
        return cls(name=raw["batch"], batch_date=batch_date, model=raw["model"], brief=raw["brief"], estimates=estimates)

    def sources_read(self) -> Tuple[str, ...]:
        """Return the registry ids the estimates, corrections and decisions name, each once, in order of first mention."""
        cited: List[str] = []
        for estimate in self.estimates.values():
            ruling_ids = () if estimate.correction is None else tuple(item.source_id for item in estimate.correction.evidence)
            if estimate.owner_decision is not None:
                ruling_ids = (estimate.owner_decision.source_id,)
            for source_id in estimate.first.sources_read + estimate.second.sources_read + ruling_ids:
                if source_id not in cited:
                    cited.append(source_id)
        return tuple(cited)


class CommittedEstimates:
    """The values of a cost database that can rest on an AI estimate, and the rules that hold them to their batches.

    A committed value is one record as the provenance ledger names it: a field of a device or energy price row
    (``devices_IE.PV@2026.specific_investment``), one rate of an escalation file
    (``escalation_defaults_IE.carriers.ELECTRICITY``) or one point of a CO2 price path
    (``co2_price_paths.IE.central@2030``). An AI estimate is a value of class `judgement` whose author is an AI; it
    must cite the registry entry of its batch, or one of the legacy entries below.
    """

    #: Registry entries of AI estimates that have no batch file: the July 2026 placeholders. This set only shrinks; a
    #: new AI estimate is committed with its batch file.
    LEGACY_SOURCE_IDS: ClassVar[FrozenSet[str]] = frozenset({"src_ai_estimates"})
    #: The authors whose `judgement` values are AI estimates.
    AI_AUTHORS: ClassVar[FrozenSet[EvidenceAuthor]] = frozenset({EvidenceAuthor.AI, EvidenceAuthor.AI_CHECKED_BY_HUMAN})

    @staticmethod
    def entry_values(
        entry: Union[DeviceEntry, EnergyPriceEntry], values_from: Union[DeviceEntry, EnergyPriceEntry]
    ) -> Tuple[List[ParameterProvenance], List[Tuple[str, EvidenceStatement]]]:
        """Return the ledger record of every numeric field of a device or price row, and the blocks no number stands behind.

        A block covers a numeric field when the row states a number for it; the block of a categorical field
        (`feed_in_kind`) or of a field left unset (`scaling_exponent` of null) covers none, and is returned with its
        location so the check can refuse a batch citation there. A block that covers a numeric and a categorical field
        (``specific_investment`` with its `per_unit`) counts as covering a number.

        Args:
            entry: The row as the database stores it.
            values_from: The row whose values the ledger records: the same row, or a price row's copy in EUR/kWh.

        Returns:
            The records, and the blocks without a number as ``(location, statement)`` pairs.
        """
        records: List[ParameterProvenance] = []
        covered: List[str] = []
        for field_name in type(entry).provenance_fields():
            key = entry.FILE_KEY_OF_FIELD.get(field_name, field_name)
            value = getattr(values_from, field_name)
            if key in entry.provenance and entry.FIELD_UNITS[field_name] is not None and value is not None:
                records.append(CostDatabase.database_record(values_from, field_name, value, None))
                covered.append(key)
        uncovered = [(f"{entry.entry_key}.{key}", statement) for key, statement in entry.provenance.items() if key not in covered]
        return records, uncovered

    @staticmethod
    def database_values(database: CostDatabase) -> Tuple[List[ParameterProvenance], List[Tuple[str, EvidenceStatement]]]:
        """Return the ledger record of every committed value of a cost database, and the blocks no number stands behind.

        Device and price rows give one record per numeric field (`entry_values`), a price row quoted per ton or liter
        in the EUR/kWh the ledger records. Escalation files give one record per rate, CO2 paths one per point, a
        point of a shared EU segment once. An empty escalation table is a block without a number.

        Args:
            database: The loaded cost database.

        Returns:
            The records, each parameter once, and the blocks without a number as ``(location, statement)`` pairs.
        """
        records: List[ParameterProvenance] = []
        uncovered: List[Tuple[str, EvidenceStatement]] = []
        for entries in database.devices.values():
            for device in entries:
                device_records, device_uncovered = CommittedEstimates.entry_values(device, device)
                records.extend(device_records)
                uncovered.extend(device_uncovered)
        for price_entries in database.energy_prices.values():
            for price in price_entries:
                content = database.energy_content_of(price)
                price_records, price_uncovered = CommittedEstimates.entry_values(price, price if content is None else price.in_euro_per_kwh(content))
                records.extend(price_records)
                uncovered.extend(price_uncovered)
        for defaults in database.escalation_defaults.values():
            for table_field in defaults.provenance_fields():
                table = getattr(defaults, table_field)
                for key, rate in table.items():
                    records.append(EscalationRecords.country_default_record(defaults, table_field, key.value if table_field == "carrier_rates" else key.name, rate))
                if not table:
                    uncovered.append((f"escalation_defaults_{defaults.country}.{defaults.FILE_KEY_OF_FIELD[table_field]}", defaults.statement_for(table_field)))
        for path in database.co2_price_paths.values():
            records.extend(CostDatabase.co2_price_record(path, year) for year, _ in path.points)
        unique: Dict[str, ParameterProvenance] = {}
        for record in records:
            unique.setdefault(record.parameter, record)
        return list(unique.values()), uncovered
