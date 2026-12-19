"""Shared constants, errors, JSON types and value objects for the duplicate-purpose scanner.

The models carry the data passed between the extract, candidates, judge and report stages, so
each stage can read and write JSON lines without falling back to untyped dictionaries. Every
named value holds either a physical payload or a documented technical limit with its source.
"""
from __future__ import annotations

import ast
import math
import re
from dataclasses import dataclass
from typing import FrozenSet, Mapping, Optional, Tuple, TypeAlias, cast

JsonScalar: TypeAlias = str | int | float | bool | None
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]
JsonObject: TypeAlias = dict[str, JsonValue]


def as_json_object(value: object, description: str) -> Mapping[str, JsonValue]:
    """Return a parsed JSON object as a typed mapping, refusing any other value.

    Args:
        value: The value produced by ``json.loads`` or read from a cache file.
        description: Human-readable name of the value used in the error message.

    Returns:
        The same object viewed as a mapping with JSON values.

    Raises:
        DuplicatePurposeError: If the value is not a JSON object.
    """
    if not isinstance(value, dict):
        raise DuplicatePurposeError(f"{description} is not a JSON object")
    return cast(Mapping[str, JsonValue], value)


class DuplicatePurposeError(RuntimeError):
    """Raised when a stage cannot run, with a message telling the caller what to fix."""


class JudgeConfigurationError(DuplicatePurposeError):
    """Raised when the judge endpoint or model environment variable is missing."""


class JudgeRequestError(DuplicatePurposeError):
    """Raised when the configured judge endpoint cannot be reached or returns an unusable envelope."""


class SkipRules:
    """Functions left out of duplicate-purpose searching, with the reason for each rule.

    Component lifecycle hooks, report and KPI hooks, default-connection builders, presets,
    constructors and dunder methods share a purpose by design, so they stay inspectable in the
    extract output but never enter candidate generation.
    """

    #: Exact method names whose shared purpose is part of a component's contract.
    REASON_BY_NAME: Mapping[str, str] = {
        "i_prepare_simulation": "component lifecycle hook every component implements",
        "i_simulate": "component lifecycle hook every component implements",
        "i_save_state": "component lifecycle hook every component implements",
        "i_restore_state": "component lifecycle hook every component implements",
        "i_doublecheck": "component lifecycle hook every component implements",
        "write_to_report": "report-writing hook every component implements",
        "get_component_kpi_entries": "KPI hook every component implements",
    }

    #: Method-name prefixes whose shared purpose is part of a component's contract.
    REASON_BY_PREFIX: Mapping[str, str] = {
        "get_default_connections_": "default-connection builder specific to one component pair",
        "get_cost_": "cost hook shared by every priced component",
        "preset_": "named config preset declared through the @preset convention",
    }

    #: Decorator names that mark config builders, which share a purpose by design.
    REASON_BY_DECORATOR: Mapping[str, str] = {
        "preset": "named config preset declared through the @preset convention",
        "constructor": "named config constructor declared through the @constructor convention",
    }

    #: Method-name prefixes of named constructors, skipped when they are classmethods.
    CONSTRUCTOR_CLASSMETHOD_PREFIXES: Tuple[str, ...] = ("for_", "from_")

    #: Reason recorded for dunder methods.
    DUNDER_REASON: str = "dunder methods are Python protocols shared by design"

    #: Reason recorded for named-constructor classmethods.
    CONSTRUCTOR_REASON: str = "named config constructor declared through the @constructor convention"


class ExtractionDefaults:
    """Names and files used by the extraction and candidate stages.

    These constants define the default package, ignored directories, stage output names and the
    repository-relative directory where the script writes the results directory by default.
    """

    #: Package scanned by ``extract`` unless ``--package`` changes it.
    PACKAGE: str = "hisim"
    #: Directories never scanned as part of the package.
    SKIP_DIRECTORIES: FrozenSet[str] = frozenset({".git", "__pycache__", ".mypy_cache", ".venv", "build", "dist", "node_modules"})
    #: Default output file names for each stage.
    PURPOSES_FILE: str = "purposes.jsonl"
    CANDIDATES_FILE: str = "candidates.jsonl"
    REPORT_FILE: str = "report.md"
    #: File holding cached judge verdicts beside the report.
    CACHE_FILE: str = "judge_cache.json"
    #: Repository-relative directory holding stage outputs and the judge cache by default.
    OUTPUT_DIRECTORY: str = "results/find_duplicate_purposes"


class PurposeText:
    """Normalisation and similarity rules for comparing first docstring sentences.

    A purpose sentence is reduced to lowercase tokens, stop words are removed and the remaining
    words are crudely stemmed before computing token-set Jaccard similarity.
    """

    #: Small set of words that carry no distinguishing purpose in a sentence.
    STOP_WORDS: FrozenSet[str] = frozenset(
        {
            "a",
            "an",
            "the",
            "of",
            "to",
            "in",
            "for",
            "on",
            "by",
            "with",
            "from",
            "and",
            "or",
            "that",
            "this",
            "its",
            "is",
            "are",
            "be",
            "as",
            "at",
            "it",
            "into",
            "than",
            "then",
            "when",
            "which",
            "while",
            "return",
            "returns",
        }
    )

    #: Common abbreviations whose full stop does not end a sentence.
    ABBREVIATIONS: FrozenSet[str] = frozenset(
        {
            "e.g",
            "i.e",
            "etc",
            "vs",
            "cf",
            "approx",
            "dr",
            "mr",
            "mrs",
            "ms",
            "no",
            "fig",
            "eq",
            "vol",
            "ch",
            "sec",
            "pp",
            "al",
            "st",
        }
    )

    @staticmethod
    def first_sentence(docstring: Optional[str]) -> Optional[str]:
        """Return the first sentence of a docstring, or None when it has no non-empty text.

        The first paragraph is taken, its line breaks are collapsed to single spaces, and it
        ends at the first full stop, question mark or exclamation mark followed by whitespace
        or the end of the paragraph. Common abbreviations such as ``e.g.`` and single-letter
        initials do not end the sentence.
        """
        if docstring is None:
            return None
        text = docstring.strip()
        if not text:
            return None
        paragraph = re.split(r"\n\s*\n", text, maxsplit=1)[0]
        sentence_text = re.sub(r"\s+", " ", paragraph).strip()
        if not sentence_text:
            return None
        for index, character in enumerate(sentence_text):
            if character not in ".?!":
                continue
            at_end = index + 1 == len(sentence_text)
            followed_by_space = not at_end and sentence_text[index + 1].isspace()
            if not (at_end or followed_by_space):
                continue
            if character == ".":
                match = re.search(r"([A-Za-z][A-Za-z.]*)$", sentence_text[:index])
                raw_token = match.group(1) if match else ""
                token = raw_token.lower()
                if token in PurposeText.ABBREVIATIONS or (len(raw_token) == 1 and raw_token.isupper()):
                    continue
            return sentence_text[: index + 1].strip()
        return sentence_text

    @staticmethod
    def stem(word: str) -> str:
        """Return a crudely stemmed word by dropping plural and verb endings.

        For example, ``returns`` becomes ``return`` and ``multiplied`` becomes ``multipli``;
        stemming only needs to make equivalent purpose sentences share tokens.
        """
        result = word
        if len(result) > 4 and result.endswith("ies"):
            result = result[:-3] + "y"
        elif len(result) > 4 and result.endswith(("ches", "shes", "xes", "zes")):
            result = result[:-2]
        elif len(result) > 3 and result.endswith("s") and not result.endswith("ss"):
            result = result[:-1]
        if len(result) > 5 and result.endswith("ing"):
            result = result[:-3]
        elif len(result) > 4 and result.endswith("ed"):
            result = result[:-2]
        return result

    @staticmethod
    def tokens(sentence: str) -> FrozenSet[str]:
        """Return the normalised token set of a purpose sentence for Jaccard comparison.

        Words are lowercased, punctuation is dropped, stop words are removed and each remaining
        word is stemmed so plurals and verb endings do not hide a shared purpose.
        """
        words = re.findall(r"[a-z0-9]+", sentence.lower())
        result = set()
        for word in words:
            if word in PurposeText.STOP_WORDS:
                continue
            stemmed = PurposeText.stem(word)
            if stemmed not in PurposeText.STOP_WORDS and len(stemmed) > 1:
                result.add(stemmed)
        return frozenset(result)

    @staticmethod
    def jaccard(left: FrozenSet[str], right: FrozenSet[str]) -> float:
        """Return the Jaccard similarity ratio of two token sets, zero when both are empty.

        The ratio is the number of shared tokens divided by the number of tokens in either set,
        lying between 0 and 1 inclusive.
        """
        if not left and not right:
            return 0.0
        union = left | right
        return len(left & right) / len(union) if union else 0.0


class JudgeEnvironment:
    """Environment variables and protocol constants of the judge stage.

    The endpoint and model names are read from the environment at call time so a user can point
    the judge at any OpenAI-compatible server without editing the script.
    """

    URL_VARIABLE: str = "HISIM_DUPLICATE_JUDGE_URL"
    MODEL_VARIABLE: str = "HISIM_DUPLICATE_JUDGE_MODEL"
    API_KEY_VARIABLE: str = "HISIM_DUPLICATE_JUDGE_API_KEY"
    TEMPERATURE_VARIABLE: str = "HISIM_DUPLICATE_JUDGE_TEMPERATURE"
    TOP_P_VARIABLE: str = "HISIM_DUPLICATE_JUDGE_TOP_P"
    MAX_TOKENS_VARIABLE: str = "HISIM_DUPLICATE_JUDGE_MAX_TOKENS"
    #: Request timeout in seconds (source: OpenAI Python SDK DEFAULT_TIMEOUT = 600 s, reduced to
    #: 120 s because this tool judges one short function cluster per request against a local server).
    DEFAULT_TIMEOUT_IN_SECONDS: float = 120.0
    #: Default sampling temperature (source: DeepSeek recommended sampling parameters for reasoning models).
    DEFAULT_TEMPERATURE: float = 1.0
    #: Default nucleus sampling top_p (source: DeepSeek recommended sampling parameters).
    DEFAULT_TOP_P: float = 0.95
    #: Default completion token budget, large enough for reasoning models without silent truncation.
    DEFAULT_MAX_TOKENS: int = 16384
    #: Default parallel HTTP worker count for ``judge``.
    DEFAULT_WORKER_COUNT: int = 1
    #: Header used by the local LiteLLM proxy for sticky-session load balancing across backends.
    SESSION_META_HEADER: str = "X-Hisim-Meta"
    #: Source identifier recorded inside ``X-Hisim-Meta``.
    SESSION_SOURCE: str = "duplicate-purposes"


class CliDefaults:
    """Default values shared by the command-line stages.

    The similarity threshold is a dimensionless token-set Jaccard ratio, tuned on this repository
    so candidate lists remain reviewable by hand.
    """

    #: Jaccard similarity ratio threshold for similar-purpose candidates, tuned on the repository.
    SIMILARITY_THRESHOLD_RATIO: float = 0.8


@dataclass(frozen=True)
class ExtractionSummary:
    """Counts reported by the extract stage after scanning a package.

    Attributes:
        files: Number of Python files successfully parsed.
        functions: Number of function and method definitions found.
        extracted: Number of documented functions emitted as records, including skipped ones.
        without_docstring: Number of functions omitted because they had no docstring.
        skipped_by_rule: Mapping from skip reason to number of emitted functions carrying it.
    """

    files: int
    functions: int
    extracted: int
    without_docstring: int
    skipped_by_rule: Mapping[str, int]


@dataclass(frozen=True)
class FunctionPurpose:
    """One documented function or method extracted from the package.

    Attributes:
        path: Repository-relative POSIX path of the source file.
        module: Dotted module name derived from the path.
        qualname: Qualified name inside the module, such as ``Class.method`` or ``outer.inner``.
        line: Line number of the ``def`` statement.
        signature: Parameter list and return annotation rendered as source text.
        purpose: First docstring sentence.
        code_lines: Number of non-blank, non-comment code lines, excluding the docstring.
        body_hash: SHA-256 of the normalised body AST with local names replaced by position.
        source: Function source text sent to the judge.
        class_name: Fully qualified enclosing class when the function is a method.
        class_ancestors: Fully qualified ancestor classes of the enclosing class.
        parameter_count: Number of declared parameters including ``*args``/``**kwargs``.
        return_annotation: Return annotation source text, or the empty string.
        skip_reason: Why the function is excluded from candidate search, or None.
    """

    path: str
    module: str
    qualname: str
    line: int
    signature: str
    purpose: str
    code_lines: int
    body_hash: str
    source: str
    class_name: Optional[str] = None
    class_ancestors: Tuple[str, ...] = ()
    parameter_count: int = 0
    return_annotation: str = ""
    skip_reason: Optional[str] = None

    @property
    def function_name(self) -> str:
        """Return the bare function name, the last component of the qualified name."""
        return self.qualname.rsplit(".", 1)[-1]

    @property
    def location(self) -> str:
        """Return the ``path:line`` address shown in reports and bead descriptions."""
        return f"{self.path}:{self.line}"

    def to_dict(self) -> JsonObject:
        """Return the JSON object written to ``purposes.jsonl`` for this function.

        The field names and value shapes are the stable interface between the extract and
        candidates stages, so they are spelled out rather than derived from ``asdict``.
        """
        return {
            "path": self.path,
            "module": self.module,
            "qualname": self.qualname,
            "line": self.line,
            "signature": self.signature,
            "purpose": self.purpose,
            "code_lines": self.code_lines,
            "body_hash": self.body_hash,
            "source": self.source,
            "class_name": self.class_name,
            "class_ancestors": list(self.class_ancestors),
            "parameter_count": self.parameter_count,
            "return_annotation": self.return_annotation,
            "skip_reason": self.skip_reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> "FunctionPurpose":
        """Rebuild a record from one parsed JSON object, validating field types.

        Args:
            data: One JSON object read from ``purposes.jsonl``.

        Returns:
            The reconstructed function record.

        Raises:
            DuplicatePurposeError: If required numeric or list fields have invalid types.
        """
        line = _require_int(data.get("line", 0), "line")
        code_lines = _require_int(data.get("code_lines", 0), "code_lines")
        parameter_count = _require_int(data.get("parameter_count", 0), "parameter_count")
        ancestors = data.get("class_ancestors", ())
        if ancestors != () and not isinstance(ancestors, list):
            raise DuplicatePurposeError("field 'class_ancestors' must be a list of strings")
        return cls(
            path=_require_str(data.get("path", ""), "path"),
            module=_require_str(data.get("module", ""), "module"),
            qualname=_require_str(data.get("qualname", ""), "qualname"),
            line=line,
            signature=_require_str(data.get("signature", ""), "signature"),
            purpose=_require_str(data.get("purpose", ""), "purpose"),
            code_lines=code_lines,
            body_hash=_require_str(data.get("body_hash", ""), "body_hash"),
            source=_require_str(data.get("source", ""), "source"),
            class_name=_optional_str(data.get("class_name"), "class_name"),
            class_ancestors=tuple(_require_str(item, "class_ancestors[]") for item in ancestors),
            parameter_count=parameter_count,
            return_annotation=_require_str(data.get("return_annotation", ""), "return_annotation"),
            skip_reason=_optional_str(data.get("skip_reason"), "skip_reason"),
        )


def _require_int(value: JsonValue, field_name: str) -> int:
    """Return an integer JSON field value, rejecting booleans and non-integers."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise DuplicatePurposeError(f"field {field_name!r} must be an integer, got {type(value).__name__}")
    return value


def _require_float(value: JsonValue, field_name: str) -> float:
    """Return a finite float JSON field value, rejecting booleans and non-numbers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DuplicatePurposeError(f"field {field_name!r} must be a number, got {type(value).__name__}")
    return float(value)


def _require_str(value: JsonValue, field_name: str) -> str:
    """Return a string JSON field value, rejecting non-strings."""
    if not isinstance(value, str):
        raise DuplicatePurposeError(f"field {field_name!r} must be a string, got {type(value).__name__}")
    return value


def _optional_str(value: JsonValue, field_name: str) -> Optional[str]:
    """Return an optional string JSON field value, treating empty or None as None."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise DuplicatePurposeError(f"field {field_name!r} must be a string or null, got {type(value).__name__}")
    return value or None


def _function_arguments(arguments: ast.arguments) -> list[ast.arg]:
    """Return every parameter of an ``ast.arguments`` node in declaration order.

    Positional-only, positional, ``*args``, keyword-only and ``**kwargs`` parameters are included
    in declaration order so parameter counts match the signature a reader sees.
    """
    items = list(arguments.posonlyargs) + list(arguments.args)
    if arguments.vararg is not None:
        items.append(arguments.vararg)
    items.extend(arguments.kwonlyargs)
    if arguments.kwarg is not None:
        items.append(arguments.kwarg)
    return items


@dataclass(frozen=True)
class CandidatePair:
    """One candidate pair of functions worth judging, with the evidence that paired them.

    Attributes:
        left: First function record in the deterministic pair order.
        right: Second function record in the deterministic pair order.
        kind: ``identical_body`` for a normalised-body clone or ``similar_purpose`` for a
            token-similarity match.
        similarity_ratio: Dimensionless Jaccard similarity ratio between the purpose sentences.
        shared_signals: Structural signals the pair shares, such as parameter count or name.
    """

    left: FunctionPurpose
    right: FunctionPurpose
    kind: str
    similarity_ratio: float
    shared_signals: Tuple[str, ...] = ()

    def to_dict(self) -> JsonObject:
        """Return the JSON object written to ``candidates.jsonl`` for this pair.

        The nested function records keep the same shape as ``purposes.jsonl`` so the judge stage
        can reconstruct both sides without re-reading the extraction file.
        """
        return {
            "left": self.left.to_dict(),
            "right": self.right.to_dict(),
            "kind": self.kind,
            "similarity_ratio": round(self.similarity_ratio, 6),
            "shared_signals": list(self.shared_signals),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> "CandidatePair":
        """Rebuild a candidate pair from one parsed JSON object.

        Args:
            data: One JSON object read from ``candidates.jsonl``.

        Returns:
            The reconstructed candidate pair.

        Raises:
            DuplicatePurposeError: If either side is missing or is not a JSON object.
        """
        left = data.get("left")
        right = data.get("right")
        if not isinstance(left, dict) or not isinstance(right, dict):
            raise DuplicatePurposeError("candidate line must contain 'left' and 'right' objects")
        signals = data.get("shared_signals", ())
        if signals != () and not isinstance(signals, list):
            raise DuplicatePurposeError("field 'shared_signals' must be a list of strings")
        return cls(
            left=FunctionPurpose.from_dict(cast(Mapping[str, JsonValue], left)),
            right=FunctionPurpose.from_dict(cast(Mapping[str, JsonValue], right)),
            kind=_require_str(data.get("kind", "similar_purpose"), "kind"),
            similarity_ratio=_require_float(data.get("similarity_ratio", 0.0), "similarity_ratio"),
            shared_signals=tuple(_require_str(item, "shared_signals[]") for item in signals),
        )


@dataclass(frozen=True)
class CandidateCluster:
    """Connected component of candidate duplicate functions collapsed before judging.

    Grouping identical-body clone families and overlapping similar-purpose pairs eliminates the
    O(k^2) pairwise explosion when three or more functions duplicate the same logic.

    Attributes:
        members: Deterministically ordered function records belonging to this cluster.
        kind: ``identical_body`` when every link in the cluster is a clone, ``similar_purpose``
            when every link is a purpose-similarity match, or ``mixed`` when both appear.
        max_similarity_ratio: Highest pairwise Jaccard similarity ratio observed in the cluster.
        shared_signals: Union of structural signals shared across the cluster's links.
        pair_count: Number of pairwise candidate edges collapsed into this cluster.
    """

    members: Tuple[FunctionPurpose, ...]
    kind: str
    max_similarity_ratio: float
    shared_signals: Tuple[str, ...] = ()
    pair_count: int = 1

    def to_dict(self) -> JsonObject:
        """Return a deterministic JSON object representing this cluster."""
        return {
            "members": [member.to_dict() for member in self.members],
            "kind": self.kind,
            "max_similarity_ratio": round(self.max_similarity_ratio, 6),
            "shared_signals": list(self.shared_signals),
            "pair_count": self.pair_count,
        }

    @classmethod
    def from_pair(cls, pair: CandidatePair) -> "CandidateCluster":
        """Wrap a single candidate pair as a two-member cluster."""
        return cls(
            members=(pair.left, pair.right),
            kind=pair.kind,
            max_similarity_ratio=pair.similarity_ratio,
            shared_signals=pair.shared_signals,
            pair_count=1,
        )


@dataclass(frozen=True)
class ArchitectureContext:
    """Repository architecture and open-bead context attached to one candidate cluster.

    Attributes:
        groups_by_module: Mapping from dotted module name to ``system_docs/module_graph.yaml`` group.
        merge_legality: One of ``same_group``, ``direct_import_allowed``, ``shared_lower_group``,
            ``cross_boundary_forbidden``, or ``unknown``.
        direct_target_groups: Groups that every member's group may already import directly.
        shared_lower_groups: Lower groups importable by every member's group (legal shared homes).
        already_tracked_beads: Matching open ``(bead_id, title)`` pairs from ``.beads/issues.jsonl``.
    """

    groups_by_module: Mapping[str, str]
    merge_legality: str = "unknown"
    direct_target_groups: Tuple[str, ...] = ()
    shared_lower_groups: Tuple[str, ...] = ()
    already_tracked_beads: Tuple[Tuple[str, str], ...] = ()

    def summary_line(self) -> str:
        """Return a concise one-line description of module-graph legality and tracked beads."""
        group_names = sorted(set(self.groups_by_module.values()))
        parts = [f"module_graph={self.merge_legality}"]
        if group_names:
            parts.append(f"groups={', '.join(group_names)}")
        if self.direct_target_groups:
            parts.append(f"direct_target={', '.join(self.direct_target_groups)}")
        if self.shared_lower_groups:
            parts.append(f"shared_lower_groups={', '.join(self.shared_lower_groups)}")
        if self.already_tracked_beads:
            ids = ", ".join(bead_id for bead_id, _title in self.already_tracked_beads)
            parts.append(f"matching_open_beads={ids}")
        return "; ".join(parts)


@dataclass(frozen=True)
class Verdict:
    """The judge's answer for one candidate pair or cluster.

    Attributes:
        status: ``confirmed`` when the functions share a purpose, ``rejected`` when they do
            not, or ``unparsed`` when the model response was not in the requested shape.
        same_purpose: The model's yes/no answer, or None when unparsed.
        could_replace: ``yes``, ``no``, ``with changes`` or None when unparsed.
        reason: One-sentence reason from the model, or the parse failure description.
        merge_value: Optional consolidation priority: ``high``, ``medium``, ``low`` or ``do_not_merge``.
        recommended_home: Optional suggested target module path for the consolidated function.
        already_tracked_by: Optional existing open bead ID that already tracks this cleanup.
    """

    status: str
    same_purpose: Optional[bool]
    could_replace: Optional[str]
    reason: str
    merge_value: Optional[str] = None
    recommended_home: str = ""
    already_tracked_by: str = ""

    def to_dict(self) -> JsonObject:
        """Return the JSON object stored for this verdict in the judge cache."""
        payload: JsonObject = {
            "status": self.status,
            "same_purpose": self.same_purpose,
            "could_replace": self.could_replace,
            "reason": self.reason,
        }
        if self.merge_value is not None:
            payload["merge_value"] = self.merge_value
        if self.recommended_home:
            payload["recommended_home"] = self.recommended_home
        if self.already_tracked_by:
            payload["already_tracked_by"] = self.already_tracked_by
        return payload

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> "Verdict":
        """Rebuild a verdict from its cached JSON object, keeping unknown statuses unparsed."""
        same = data.get("same_purpose")
        could = data.get("could_replace")
        raw_status = data.get("status", "unparsed")
        status = raw_status if isinstance(raw_status, str) and raw_status in {"confirmed", "rejected", "unparsed"} else "unparsed"
        raw_value = data.get("merge_value")
        merge_value = (
            raw_value
            if isinstance(raw_value, str) and raw_value in {"high", "medium", "low", "do_not_merge"}
            else None
        )
        raw_home = data.get("recommended_home")
        raw_tracked = data.get("already_tracked_by")
        return cls(
            status=status,
            same_purpose=same if isinstance(same, bool) else None,
            could_replace=str(could) if isinstance(could, str) else None,
            reason=str(data.get("reason", "")),
            merge_value=merge_value,
            recommended_home=raw_home.strip() if isinstance(raw_home, str) else "",
            already_tracked_by=raw_tracked.strip() if isinstance(raw_tracked, str) else "",
        )


@dataclass(frozen=True)
class JudgeSettings:
    """Endpoint, model, sampling controls and optional API key read from the environment.

    Settings are validated once at the start of the judge stage so a missing configuration
    refuses before any network request or report file is written.
    """

    url: str
    model: str
    api_key: Optional[str] = None
    temperature: float = JudgeEnvironment.DEFAULT_TEMPERATURE
    top_p: float = JudgeEnvironment.DEFAULT_TOP_P
    max_tokens: int = JudgeEnvironment.DEFAULT_MAX_TOKENS

    @classmethod
    def from_environment(
        cls,
        environ: Mapping[str, str],
        *,
        temperature: Optional[float] = None,
        top_p: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> "JudgeSettings":
        """Read the judge configuration, refusing when the URL or model variable is missing.

        Args:
            environ: The environment mapping, normally ``os.environ``.
            temperature: Optional CLI override for sampling temperature.
            top_p: Optional CLI override for nucleus sampling ``top_p``.
            max_tokens: Optional CLI override for completion token budget.

        Returns:
            The validated judge settings with the full chat-completions URL.

        Raises:
            JudgeConfigurationError: If required variables are missing or sampling settings are invalid.
        """
        url = environ.get(JudgeEnvironment.URL_VARIABLE, "").strip()
        model = environ.get(JudgeEnvironment.MODEL_VARIABLE, "").strip()
        missing = []
        if not url:
            missing.append(JudgeEnvironment.URL_VARIABLE)
        if not model:
            missing.append(JudgeEnvironment.MODEL_VARIABLE)
        if missing:
            raise JudgeConfigurationError(
                "the judge stage needs an OpenAI-compatible endpoint: set "
                f"{JudgeEnvironment.URL_VARIABLE} and {JudgeEnvironment.MODEL_VARIABLE} "
                f"(missing: {', '.join(missing)})"
            )
        api_key = environ.get(JudgeEnvironment.API_KEY_VARIABLE, "").strip() or None
        resolved_temperature = _parse_optional_float(
            temperature, environ.get(JudgeEnvironment.TEMPERATURE_VARIABLE), JudgeEnvironment.DEFAULT_TEMPERATURE, "temperature"
        )
        resolved_top_p = _parse_optional_float(
            top_p, environ.get(JudgeEnvironment.TOP_P_VARIABLE), JudgeEnvironment.DEFAULT_TOP_P, "top_p"
        )
        resolved_max_tokens = _parse_optional_positive_int(
            max_tokens, environ.get(JudgeEnvironment.MAX_TOKENS_VARIABLE), JudgeEnvironment.DEFAULT_MAX_TOKENS, "max_tokens"
        )
        if resolved_temperature < 0.0:
            raise JudgeConfigurationError(f"temperature must be non-negative, got {resolved_temperature}")
        if not 0.0 < resolved_top_p <= 1.0:
            raise JudgeConfigurationError(f"top_p must lie in (0, 1], got {resolved_top_p}")
        return cls(
            url=cls.chat_completions_url(url),
            model=model,
            api_key=api_key,
            temperature=resolved_temperature,
            top_p=resolved_top_p,
            max_tokens=resolved_max_tokens,
        )

    @staticmethod
    def chat_completions_url(url: str) -> str:
        """Return the full chat-completions URL from either a base URL or a complete endpoint URL.

        A base URL gains ``/v1/chat/completions``, a ``/v1`` URL gains only ``/chat/completions``,
        and a URL already ending in ``/chat/completions`` is returned unchanged.
        """
        stripped = url.rstrip("/")
        if stripped.endswith("/chat/completions"):
            return stripped
        if stripped.endswith("/v1"):
            return f"{stripped}/chat/completions"
        return f"{stripped}/v1/chat/completions"


def _parse_optional_float(
    override: Optional[float], raw_env: Optional[str], default: float, name: str
) -> float:
    """Resolve a finite float setting from CLI override, environment variable, or default."""
    if override is not None:
        value = float(override)
    elif raw_env is not None and raw_env.strip():
        try:
            value = float(raw_env.strip())
        except ValueError as error:
            raise JudgeConfigurationError(f"{name} must be a finite number, got {raw_env!r}") from error
    else:
        value = default
    if not math.isfinite(value):
        raise JudgeConfigurationError(f"{name} must be a finite number, got {value}")
    return value


def _parse_optional_positive_int(
    override: Optional[int], raw_env: Optional[str], default: int, name: str
) -> int:
    """Resolve a positive integer setting from CLI override, environment variable, or default."""
    if override is not None:
        value = int(override)
    elif raw_env is not None and raw_env.strip():
        try:
            value = int(raw_env.strip())
        except ValueError as error:
            raise JudgeConfigurationError(f"{name} must be a positive integer, got {raw_env!r}") from error
    else:
        value = default
    if value <= 0:
        raise JudgeConfigurationError(f"{name} must be a positive integer, got {value}")
    return value
