"""The client of the scripts that ask a language model: one request to an OpenAI-compatible server, and kept verdicts.

``find_duplicate_purposes.py`` asks about source code and ``audit_images_vlm.py`` about images. Both build a payload
with :func:`chat_payload`, send it with :func:`request_answer` and keep what the model said by :func:`content_hash`,
so that an unchanged question is not asked twice.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import math
import os
import re
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Dict, Iterable, List, Mapping, Optional


class ChatClientError(RuntimeError):
    """The server gave no usable answer, or a file of kept verdicts cannot be read."""


@dataclass(frozen=True)
class ChatSettings:
    """Where the model is served and how it answers.

    Attributes:
        url: The full address of the endpoint; :meth:`chat_completions_url` completes a base URL.
        model: The name the server knows the model by.
        api_key: Sent as a bearer token; None sends none.
        temperature: The sampling temperature; 0 takes the likeliest answer.
        top_p: The share of the probability the sampling draws from, above 0 and at most 1.
        max_tokens: The longest answer, in tokens. A reasoning model spends them on its reasoning too.
    """

    url: str
    model: str
    api_key: Optional[str]
    temperature: float
    top_p: float
    max_tokens: int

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


class AnswerEnvelope:
    """The JSON object a server wraps the model's answer in: ``{"choices": [{"message": {"content": ...}}]}``."""

    MISSING_CONTENT: ClassVar[str] = "the endpoint's response has no choices[0].message.content"
    #: The reasons to stop that mean the answer ran into the token limit.
    TRUNCATED: ClassVar[frozenset[str]] = frozenset({"length", "max_tokens"})
    #: How much of a truncated answer the error shows, in characters.
    TAIL_LENGTH: ClassVar[int] = 300

    @classmethod
    def content(cls, raw_response: str) -> str:
        """Return the model's text from the body of a response.

        Args:
            raw_response: The body of the response.

        Returns:
            The text of the first choice.

        Raises:
            ChatClientError: If the body is no such object, or the answer was cut off at the token limit, which would
                otherwise look like an answer in the wrong form.
        """
        try:
            envelope = json.loads(raw_response)
        except json.JSONDecodeError as error:
            raise ChatClientError(f"the endpoint returned invalid JSON: {error}") from error
        choices = envelope.get("choices") if isinstance(envelope, dict) else None
        choice = choices[0] if isinstance(choices, list) and choices else None
        message = choice.get("message") if isinstance(choice, dict) else None
        if not isinstance(choice, dict) or not isinstance(message, dict):
            raise ChatClientError(cls.MISSING_CONTENT)
        finish_reason = choice.get("finish_reason")
        if isinstance(finish_reason, str) and finish_reason.lower() in cls.TRUNCATED:
            texts = {"reasoning_tail": message.get("reasoning_content"), "content_tail": message.get("content")}
            tails = [f"{name}={text.strip()[-cls.TAIL_LENGTH:]!r}" for name, text in texts.items() if isinstance(text, str) and text.strip()]
            suffix = f" ({', '.join(tails)})" if tails else ""
            raise ChatClientError(f"the answer was truncated (finish_reason={finish_reason!r}); increase --max-tokens{suffix}")
        content = message.get("content")
        if not isinstance(content, str):
            raise ChatClientError(cls.MISSING_CONTENT)
        return content


def chat_payload(settings: ChatSettings, *, system_prompt: str, user_prompt: str, png_image: Optional[bytes] = None) -> Dict[str, Any]:
    """Return the body of a chat-completions request.

    Args:
        settings: The model and its sampling.
        system_prompt: What the model is to do.
        user_prompt: The question.
        png_image: The bytes of a PNG image to look at; it travels in the message as a base64 data URL.

    Returns:
        The JSON-compatible body.
    """
    content: Any = user_prompt
    if png_image is not None:
        data_url = f"data:image/png;base64,{base64.b64encode(png_image).decode('ascii')}"
        content = [{"type": "text", "text": user_prompt}, {"type": "image_url", "image_url": {"url": data_url}}]
    return {
        "model": settings.model,
        "temperature": settings.temperature,
        "top_p": settings.top_p,
        "max_tokens": settings.max_tokens,
        "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": content}],
    }


def request_answer(
    settings: ChatSettings, payload: Mapping[str, Any], *, timeout_in_seconds: float, extra_headers: Optional[Mapping[str, str]] = None
) -> str:
    """Send one request and return the model's text.

    Args:
        settings: The endpoint and its key.
        payload: The body, from :func:`chat_payload`.
        timeout_in_seconds: How long the server may stay silent, in s.
        extra_headers: Further HTTP headers.

    Returns:
        The text of the answer.

    Raises:
        ChatClientError: If the server cannot be reached, answers with an HTTP error, stays silent too long, or
            returns no complete answer.
    """
    if not math.isfinite(timeout_in_seconds) or timeout_in_seconds <= 0:
        raise ChatClientError(f"timeout_in_seconds must be a positive finite number, got {timeout_in_seconds}")
    headers = {"Content-Type": "application/json", "Accept": "application/json", **(extra_headers or {})}
    if settings.api_key:
        headers["Authorization"] = f"Bearer {settings.api_key}"
    try:
        request = urllib.request.Request(settings.url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=timeout_in_seconds) as response:
            raw_response = response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        with error:
            body = error.read().decode("utf-8", errors="replace")
        raise ChatClientError(f"the endpoint returned HTTP {error.code}: {body[:500]}") from error
    except urllib.error.URLError as error:
        raise ChatClientError(f"could not reach the endpoint {settings.url}: {error.reason}") from error
    except (TimeoutError, http.client.HTTPException, UnicodeDecodeError, ValueError, OSError) as error:
        raise ChatClientError(f"the request to {settings.url} failed: {error}") from error
    return AnswerEnvelope.content(raw_response)


def strip_code_fence(text: str) -> str:
    """Return the JSON text of an answer without the Markdown fence, and the prose around it, that models like to add.

    Example: ``Here it is:`` followed by a fenced ``{"a": 1}`` gives ``{"a": 1}``. A text that starts with a brace is
    returned as it is, since a fence can stand inside one of its strings.
    """
    stripped = text.strip()
    if stripped.startswith("{"):
        return stripped
    fenced = re.search(r"^```\w*\s(.*)```", stripped, re.DOTALL | re.MULTILINE)
    return fenced.group(1).strip() if fenced else stripped


def content_hash(parts: Iterable[bytes]) -> str:
    """Return the SHA-256 of several byte strings, each closed by a zero byte so that ``ab, c`` and ``a, bc`` differ."""
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part)
        digest.update(b"\x00")
    return digest.hexdigest()


def read_verdicts(path: Path) -> Dict[str, Dict[str, Any]]:
    """Return the kept verdicts of a file by their hash; none when there is no such file.

    Raises:
        ChatClientError: If the file cannot be read, or is no JSON object of JSON objects.
    """
    if not path.exists():
        return {}
    try:
        verdicts = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ChatClientError(f"cannot read the kept verdicts in {path}: {error}") from error
    if not isinstance(verdicts, dict):
        raise ChatClientError(f"the kept verdicts in {path} are not a JSON object")
    broken: List[str] = [key for key, verdict in verdicts.items() if not isinstance(verdict, dict)]
    if broken:
        raise ChatClientError(f"the kept verdicts in {path} have entries that are no JSON object: {', '.join(broken)}")
    return verdicts


def write_verdicts(path: Path, verdicts: Mapping[str, Mapping[str, Any]]) -> None:
    """Write verdicts by their hash as sorted JSON, in one move, so that a stopped run leaves no half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(verdicts, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(temporary_path, path)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise
