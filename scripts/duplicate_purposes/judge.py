"""Judge stage for the duplicate-purpose scanner.

The judge stage sends each candidate cluster's sources, purpose sentences and repository
architecture context to an OpenAI-compatible chat-completions endpoint, parses a fixed JSON
verdict and caches verdicts by the hash of the cluster's sources and model. Truncated responses
(``finish_reason="length"``), missing configuration and malformed endpoint envelopes fail fast
with explicit errors, while a well-formed non-JSON answer is recorded as ``unparsed``.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import http.client
import json
import math
import os
import tempfile
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple, cast

from scripts.duplicate_purposes.models import (
    ArchitectureContext,
    CandidateCluster,
    DuplicatePurposeError,
    FunctionPurpose,
    JsonObject,
    JsonValue,
    JudgeEnvironment,
    JudgeRequestError,
    JudgeSettings,
    Verdict,
    as_json_object,
)


def cluster_source_hash(members: Sequence[FunctionPurpose], model: str = "") -> str:
    """Return the cache key: SHA-256 of the judge model and all sorted member source texts.

    Hashing the sorted member sources makes the key independent of member ordering, and including
    the model name avoids serving stale verdicts when switching judge models. For two members the
    digest matches :func:`pair_source_hash` byte for byte.
    """
    digest = hashlib.sha256()
    if model:
        digest.update(model.encode("utf-8"))
        digest.update(b"\x00")
    for source in sorted(member.source for member in members):
        digest.update(source.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


def pair_source_hash(left: FunctionPurpose, right: FunctionPurpose, model: str = "") -> str:
    """Return the cache key for one candidate pair (delegates to :func:`cluster_source_hash`)."""
    return cluster_source_hash((left, right), model=model)


def _cluster_verdict_prompt(
    members: Sequence[FunctionPurpose],
    context: Optional[ArchitectureContext] = None,
) -> str:
    """Build the user prompt asking the model to judge a cluster of candidate functions."""
    lines: List[str] = [
        f"Compare these {len(members)} Python functions from the HiSim repository. Are they functions "
        "with the same purpose (duplicates of the same knowledge), and should they be consolidated?",
        "",
        "Answer with only a JSON object of this shape:",
        '{"same_purpose": "yes" or "no", "could_replace": "yes" or "no" or "with changes", '
        '"merge_value": "high" or "medium" or "low" or "do_not_merge", '
        '"recommended_home": "suggested module path or empty string", '
        '"already_tracked_by": "matching open bead id or empty string", '
        '"reason": "one sentence"}',
        "",
        "Guidance:",
        "- Set merge_value to 'do_not_merge' if merging would violate module-graph boundaries or "
        "unhelpfully couple independent components.",
        "- Set already_tracked_by to one of the matching open bead IDs below only if that open bead "
        "already covers consolidating these functions; otherwise use an empty string.",
        "",
    ]
    if context is not None and (context.merge_legality != "unknown" or context.already_tracked_beads):
        lines.append("Repository context:")
        if context.merge_legality != "unknown":
            lines.append(f"- Module-graph legality: {context.merge_legality}")
            if context.groups_by_module:
                group_pairs = ", ".join(
                    f"{module} -> {group}" for module, group in sorted(context.groups_by_module.items())
                )
                lines.append(f"- Module groups: {group_pairs}")
            if context.direct_target_groups:
                lines.append(f"- Groups every member may already import: {', '.join(context.direct_target_groups)}")
            if context.shared_lower_groups:
                lines.append(f"- Legal shared lower groups for a common helper: {', '.join(context.shared_lower_groups)}")
        if context.already_tracked_beads:
            lines.append("- Potentially matching open beads:")
            for bead_id, title in context.already_tracked_beads:
                lines.append(f"  - {bead_id}: {title}")
        lines.append("")

    for index, member in enumerate(members, start=1):
        label = "Left function" if len(members) == 2 and index == 1 else (
            "Right function" if len(members) == 2 and index == 2 else f"Function {index}"
        )
        lines.extend(
            [
                f"{label}: {member.path}:{member.line} {member.qualname}",
                f"Purpose sentence: {member.purpose}",
                f"Signature: {member.signature}",
                f"```python\n{member.source}\n```",
                "",
            ]
        )
    return "\n".join(lines)


def _extract_response_content(raw_response: str) -> str:
    """Return the assistant message content from an OpenAI-compatible response envelope.

    Fails fast on truncated completions (``finish_reason`` of ``length`` or ``max_tokens``) so
    exhausted reasoning traces are never misclassified as unparsed JSON.

    Args:
        raw_response: The response body decoded as UTF-8 text.

    Returns:
        The string content of ``choices[0].message.content``.

    Raises:
        JudgeRequestError: If the body is not JSON, lacks the expected nested fields, has
            non-string content, or was truncated at the token limit.
    """
    try:
        parsed: object = json.loads(raw_response)
    except json.JSONDecodeError as error:
        raise JudgeRequestError(f"judge endpoint returned invalid JSON: {error}") from error
    try:
        envelope = as_json_object(parsed, "judge endpoint response")
    except DuplicatePurposeError as error:
        raise JudgeRequestError(str(error)) from error
    choices = envelope.get("choices")
    if not isinstance(choices, list) or not choices:
        raise JudgeRequestError("judge endpoint response has no choices[0].message.content")
    first_choice = choices[0]
    if not isinstance(first_choice, dict):
        raise JudgeRequestError("judge endpoint response has no choices[0].message.content")
    choice = cast(Mapping[str, JsonValue], first_choice)
    finish_reason = choice.get("finish_reason")
    message_value = choice.get("message")
    if not isinstance(message_value, dict):
        raise JudgeRequestError("judge endpoint response has no choices[0].message.content")
    message = cast(Mapping[str, JsonValue], message_value)
    content = message.get("content")
    if isinstance(finish_reason, str) and finish_reason.lower() in {"length", "max_tokens"}:
        reasoning = message.get("reasoning_content")
        tail_parts: List[str] = []
        if isinstance(reasoning, str) and reasoning.strip():
            tail_parts.append(f"reasoning_tail={reasoning.strip()[-300:]!r}")
        if isinstance(content, str) and content.strip():
            tail_parts.append(f"content_tail={content.strip()[-300:]!r}")
        suffix = f" ({', '.join(tail_parts)})" if tail_parts else ""
        raise JudgeRequestError(
            f"judge response truncated (finish_reason={finish_reason!r}); increase --max-tokens{suffix}"
        )
    if not isinstance(content, str):
        raise JudgeRequestError("judge endpoint response has no choices[0].message.content")
    return content


def _strip_code_fence(text: str) -> str:
    """Return JSON text with one surrounding markdown code fence removed when present."""
    stripped = text.strip()
    if stripped.startswith("```") and stripped.endswith("```"):
        first_newline = stripped.find("\n")
        if first_newline != -1:
            return stripped[first_newline + 1 : -3].strip()
    return stripped


def _normalise_yes_no(value: object) -> Optional[bool]:
    """Return a boolean for a model's yes/no answer in string or boolean form, else None."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"yes", "true"}:
            return True
        if lowered in {"no", "false"}:
            return False
    return None


def _normalise_replacement(value: object) -> Optional[str]:
    """Return one of ``yes``, ``no`` or ``with changes`` from the model's answer, else None."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, str):
        lowered = " ".join(value.strip().lower().split())
        if lowered in {"yes", "no", "with changes"}:
            return lowered
    return None


def _normalise_merge_value(value: object) -> Optional[str]:
    """Return one of ``high``, ``medium``, ``low`` or ``do_not_merge`` when present, else None."""
    if not isinstance(value, str):
        return None
    lowered = value.strip().lower().replace("-", "_").replace(" ", "_")
    if lowered in {"high", "medium", "low", "do_not_merge"}:
        return lowered
    return None


def parse_verdict_content(content: str) -> Verdict:
    """Parse the model's answer into a rigid verdict, recording anything else as unparsed.

    Accepted answers are a JSON object with ``same_purpose`` yes/no, ``could_replace``
    yes/no/with changes and a non-empty ``reason``, plus optional ``merge_value``,
    ``recommended_home`` and ``already_tracked_by`` fields. Any other response shape becomes an
    ``unparsed`` verdict carrying a short parse-failure description instead of a guess.

    Args:
        content: The assistant message content returned by the judge endpoint.

    Returns:
        A confirmed, rejected or unparsed verdict.
    """
    stripped = _strip_code_fence(content)
    try:
        parsed: object = json.loads(stripped)
    except json.JSONDecodeError:
        return Verdict("unparsed", None, None, f"response is not JSON: {content.strip()[:200]}")
    if not isinstance(parsed, dict):
        return Verdict("unparsed", None, None, "response JSON is not an object")
    payload = cast(JsonObject, parsed)
    same_purpose = _normalise_yes_no(payload.get("same_purpose"))
    replacement_key = next(
        (
            key
            for key in (
                "could_replace",
                "can_replace",
                "replacement",
                "could_one_replace_the_other",
                "one_can_replace_the_other",
                "can_one_replace_the_other",
                "one_could_replace_the_other",
            )
            if key in payload
        ),
        None,
    )
    could_replace = _normalise_replacement(payload.get(replacement_key)) if replacement_key else None
    reason_value = payload.get("reason")
    reason = reason_value.strip() if isinstance(reason_value, str) else ""
    if same_purpose is None or could_replace is None or not reason:
        return Verdict("unparsed", None, None, f"response does not match the verdict shape: {content.strip()[:200]}")
    status = "confirmed" if same_purpose else "rejected"
    merge_value = _normalise_merge_value(payload.get("merge_value"))
    raw_home = payload.get("recommended_home")
    recommended_home = raw_home.strip() if isinstance(raw_home, str) else ""
    raw_tracked = payload.get("already_tracked_by")
    already_tracked_by = raw_tracked.strip() if isinstance(raw_tracked, str) else ""
    return Verdict(
        status=status,
        same_purpose=same_purpose,
        could_replace=could_replace,
        reason=reason,
        merge_value=merge_value,
        recommended_home=recommended_home,
        already_tracked_by=already_tracked_by,
    )


def request_cluster_verdict(
    settings: JudgeSettings,
    members: Sequence[FunctionPurpose],
    *,
    context: Optional[ArchitectureContext] = None,
    timeout_in_seconds: float = JudgeEnvironment.DEFAULT_TIMEOUT_IN_SECONDS,
    session_key: Optional[str] = None,
) -> Verdict:
    """Call the configured chat-completions endpoint for one cluster and parse its verdict.

    Sends configured ``temperature``, ``top_p``, ``max_tokens`` and an ``X-Hisim-Meta`` sticky
    session header so parallel workers spread across multiple LLM backends cleanly.

    Args:
        settings: Validated endpoint, model, sampling settings and optional API key.
        members: Two or more candidate functions in the cluster.
        context: Optional module-graph and open-bead repository context.
        timeout_in_seconds: HTTP request timeout in seconds.
        session_key: Optional sticky-session key placed in ``X-Hisim-Meta.task``.

    Returns:
        The parsed judge verdict.

    Raises:
        JudgeRequestError: If the endpoint cannot be reached, truncates at ``max_tokens``,
            or returns an unusable envelope.
    """
    if not math.isfinite(timeout_in_seconds) or timeout_in_seconds <= 0:
        raise JudgeRequestError(f"timeout_in_seconds must be a positive finite number, got {timeout_in_seconds}")
    payload: Dict[str, object] = {
        "model": settings.model,
        "temperature": settings.temperature,
        "top_p": settings.top_p,
        "max_tokens": settings.max_tokens,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You judge whether Python functions implement the same purpose and whether "
                    "consolidating them respects the repository's module graph. Reply only with the requested JSON."
                ),
            },
            {"role": "user", "content": _cluster_verdict_prompt(members, context=context)},
        ],
    }
    task_key = session_key or f"dup-{uuid.uuid4().hex[:12]}"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        JudgeEnvironment.SESSION_META_HEADER: json.dumps(
            {"task": task_key, "source": JudgeEnvironment.SESSION_SOURCE},
            separators=(",", ":"),
        ),
    }
    if settings.api_key:
        headers["Authorization"] = f"Bearer {settings.api_key}"
    try:
        request = urllib.request.Request(
            settings.url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout_in_seconds) as response:
            raw_response = response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        with error:
            body = error.read().decode("utf-8", errors="replace")
        raise JudgeRequestError(f"judge endpoint returned HTTP {error.code}: {body[:500]}") from error
    except urllib.error.URLError as error:
        raise JudgeRequestError(f"could not reach judge endpoint {settings.url}: {error.reason}") from error
    except (TimeoutError, http.client.HTTPException, UnicodeDecodeError, ValueError, OSError) as error:
        raise JudgeRequestError(f"judge request to {settings.url} failed: {error}") from error
    content = _extract_response_content(raw_response)
    return parse_verdict_content(content)


def request_verdict(
    settings: JudgeSettings,
    left: FunctionPurpose,
    right: FunctionPurpose,
    timeout_in_seconds: float = JudgeEnvironment.DEFAULT_TIMEOUT_IN_SECONDS,
) -> Verdict:
    """Call the configured chat-completions endpoint for one candidate pair."""
    return request_cluster_verdict(settings, (left, right), timeout_in_seconds=timeout_in_seconds)


def judge_clusters(
    settings: JudgeSettings,
    items: Sequence[Tuple[CandidateCluster, Optional[ArchitectureContext]]],
    cache: Dict[str, Verdict],
    cache_path: Path,
    *,
    timeout_in_seconds: float = JudgeEnvironment.DEFAULT_TIMEOUT_IN_SECONDS,
    worker_count: int = JudgeEnvironment.DEFAULT_WORKER_COUNT,
) -> Tuple[List[Tuple[CandidateCluster, Verdict, Optional[ArchitectureContext]]], int, int]:
    """Judge every cluster in ``items`` using ``cache`` and optional parallel workers.

    Cached non-unparsed verdicts are reused without hitting the endpoint. Uncached clusters are
    judged with up to ``worker_count`` concurrent HTTP workers, each tagged with its own
    ``X-Hisim-Meta`` session key, flushing cache updates atomically every 10 verdicts and on exit.

    Returns:
        Tuple of ``(results_in_input_order, judged_now_count, cached_now_count)``.
    """
    if worker_count <= 0:
        raise DuplicatePurposeError(f"worker_count must be a positive integer, got {worker_count}")

    results: List[Optional[Tuple[CandidateCluster, Verdict, Optional[ArchitectureContext]]]] = [None] * len(items)
    pending: List[Tuple[int, str, CandidateCluster, Optional[ArchitectureContext]]] = []
    cached_now = 0
    for index, (cluster, context) in enumerate(items):
        key = cluster_source_hash(cluster.members, model=settings.model)
        if key in cache and cache[key].status != "unparsed":
            results[index] = (cluster, cache[key], context)
            cached_now += 1
        else:
            pending.append((index, key, cluster, context))

    if not pending:
        return [entry for entry in results if entry is not None], 0, cached_now

    run_nonce = uuid.uuid4().hex[:8]
    lock = threading.Lock()
    judged_now = 0
    dirty = False

    def _run_one(entry: Tuple[int, str, CandidateCluster, Optional[ArchitectureContext]]) -> Tuple[int, str, Verdict]:
        index, key, cluster, context = entry
        session_key = f"dup-{run_nonce}-w{index % worker_count}"
        verdict = request_cluster_verdict(
            settings,
            cluster.members,
            context=context,
            timeout_in_seconds=timeout_in_seconds,
            session_key=session_key,
        )
        return index, key, verdict

    try:
        if worker_count == 1:
            for entry in pending:
                index, key, verdict = _run_one(entry)
                _idx, _key, cluster, context = entry
                results[index] = (cluster, verdict, context)
                if verdict.status != "unparsed":
                    cache[key] = verdict
                    dirty = True
                judged_now += 1
                if dirty and judged_now % 10 == 0:
                    write_cache(cache_path, cache)
                    dirty = False
        else:
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                future_to_entry = {pool.submit(_run_one, entry): entry for entry in pending}
                for future in as_completed(future_to_entry):
                    index, key, verdict = future.result()
                    _idx, _key, cluster, context = future_to_entry[future]
                    with lock:
                        results[index] = (cluster, verdict, context)
                        if verdict.status != "unparsed":
                            cache[key] = verdict
                            dirty = True
                        judged_now += 1
                        if dirty and judged_now % 10 == 0:
                            write_cache(cache_path, cache)
                            dirty = False
    finally:
        if dirty:
            write_cache(cache_path, cache)

    return [entry for entry in results if entry is not None], judged_now, cached_now


def load_cache(path: Path) -> Dict[str, Verdict]:
    """Load the judge verdict cache, returning an empty cache when no file exists yet.

    Args:
        path: Path of the ``judge_cache.json`` file beside the report.

    Returns:
        Mapping from source hash to its cached verdict.

    Raises:
        DuplicatePurposeError: If the cache file exists but cannot be read, is not a JSON object
            or holds a non-object entry.
    """
    if not path.exists():
        return {}
    try:
        parsed: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise DuplicatePurposeError(f"cannot read judge cache {path}: {error}") from error
    data = as_json_object(parsed, f"judge cache {path}")
    cache: Dict[str, Verdict] = {}
    for key, value in data.items():
        if not isinstance(value, dict):
            raise DuplicatePurposeError(f"judge cache {path} entry {key!r} is not a JSON object")
        cache[str(key)] = Verdict.from_dict(cast(Mapping[str, JsonValue], value))
    return cache


def write_cache(path: Path, cache: Mapping[str, Verdict]) -> None:
    """Write the judge verdict cache atomically as sorted, indented JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    serialised = {key: verdict.to_dict() for key, verdict in cache.items()}
    content = json.dumps(serialised, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    descriptor, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
