"""Judge stage for the duplicate-purpose scanner.

The judge stage sends each candidate pair's source and purpose sentence to an OpenAI-compatible
chat-completions endpoint, parses a fixed JSON verdict and caches verdicts by the hash of both
sources. Missing configuration and malformed endpoint envelopes fail with explicit errors, while
an answer that is not the requested JSON shape is recorded as unparsed instead of guessed.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, Mapping, Optional, cast

from scripts.duplicate_purposes.models import (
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


def pair_source_hash(left: FunctionPurpose, right: FunctionPurpose, model: str = "") -> str:
    """Return the cache key: the SHA-256 hash of both functions' source texts and judge model.

    Hashing the sorted pair of sources makes the key independent of which side is left or right,
    and including the model name avoids serving stale verdicts when switching judge models.
    """
    digest = hashlib.sha256()
    if model:
        digest.update(model.encode("utf-8"))
        digest.update(b"\x00")
    for source in sorted((left.source, right.source)):
        digest.update(source.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


def _verdict_prompt(left: FunctionPurpose, right: FunctionPurpose) -> str:
    """Build the user prompt asking the model to judge two functions against their code."""
    return (
        "Compare these two Python functions from the HiSim repository. Are they two functions "
        "with the same purpose (duplicates of the same knowledge), and could one replace the other?\n\n"
        "Answer with only a JSON object of exactly this shape:\n"
        '{"same_purpose": "yes" or "no", "could_replace": "yes" or "no" or "with changes", '
        '"reason": "one sentence"}\n\n'
        f"Left function: {left.path}:{left.line} {left.qualname}\n"
        f"Purpose sentence: {left.purpose}\n"
        f"Signature: {left.signature}\n"
        f"```python\n{left.source}\n```\n\n"
        f"Right function: {right.path}:{right.line} {right.qualname}\n"
        f"Purpose sentence: {right.purpose}\n"
        f"Signature: {right.signature}\n"
        f"```python\n{right.source}\n```\n"
    )


def _extract_response_content(raw_response: str) -> str:
    """Return the assistant message content from an OpenAI-compatible response envelope.

    Args:
        raw_response: The response body decoded as UTF-8 text.

    Returns:
        The string content of ``choices[0].message.content``.

    Raises:
        JudgeRequestError: If the body is not JSON, lacks the expected nested fields or has
            non-string content.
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
    message_value = choice.get("message")
    if not isinstance(message_value, dict):
        raise JudgeRequestError("judge endpoint response has no choices[0].message.content")
    message = cast(Mapping[str, JsonValue], message_value)
    content = message.get("content")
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
        if lowered == "yes":
            return True
        if lowered == "no":
            return False
    return None


def _normalise_replacement(value: object) -> Optional[str]:
    """Return a canonical replacement verdict from yes/no/with changes, else None."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, str):
        lowered = value.strip().lower().replace("_", " ")
        if lowered in {"yes", "no", "with changes"}:
            return lowered
    return None


def parse_verdict_content(content: str) -> Verdict:
    """Parse the model's answer into a rigid verdict, recording anything else as unparsed.

    Accepted answers are a JSON object with ``same_purpose`` yes/no, ``could_replace``
    yes/no/with changes and a non-empty ``reason``; any other response shape becomes an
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
    return Verdict(status, same_purpose, could_replace, reason)


def request_verdict(
    settings: JudgeSettings,
    left: FunctionPurpose,
    right: FunctionPurpose,
    timeout_in_seconds: float = JudgeEnvironment.DEFAULT_TIMEOUT_IN_SECONDS,
) -> Verdict:
    """Call the configured chat-completions endpoint for one pair and parse its verdict.

    The request sends both functions' purpose sentence, signature and source at temperature zero
    and uses the configured API key as a Bearer token when present. Transport or envelope errors
    raise ``JudgeRequestError``; a well-formed envelope whose content is not the requested JSON
    shape returns an unparsed verdict.

    Args:
        settings: Validated endpoint, model and optional API key.
        left: First candidate function.
        right: Second candidate function.
        timeout_in_seconds: HTTP request timeout in seconds.

    Returns:
        The parsed judge verdict.

    Raises:
        JudgeRequestError: If the endpoint cannot be reached or returns an unusable envelope.
    """
    if not math.isfinite(timeout_in_seconds) or timeout_in_seconds <= 0:
        raise JudgeRequestError(f"timeout_in_seconds must be a positive finite number, got {timeout_in_seconds}")
    payload = {
        "model": settings.model,
        "temperature": 0,
        "messages": [
            {
                "role": "system",
                "content": "You judge whether two Python functions implement the same purpose. Reply only with the requested JSON.",
            },
            {"role": "user", "content": _verdict_prompt(left, right)},
        ],
    }
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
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
