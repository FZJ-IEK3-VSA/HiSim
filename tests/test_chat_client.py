"""Tests of ``scripts/chat_client.py``: the request, the errors it can end in, and the kept verdicts."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from scripts.chat_client import AnswerEnvelope, ChatClientError, ChatSettings, chat_payload, content_hash, read_verdicts, request_answer, strip_code_fence, write_verdicts
from tests.test_find_duplicate_purposes import FakeJudgeServer


def settings_for(url: str) -> ChatSettings:
    """Return the settings of a test server."""
    return ChatSettings(url=url, model="a-model", api_key="a-key", temperature=0.0, top_p=1.0, max_tokens=100)


@pytest.mark.base
def test_an_image_travels_as_the_second_part_of_the_question() -> None:
    """Catches an image that is dropped, or sent in a form no OpenAI-compatible server reads."""
    payload = chat_payload(settings_for("http://localhost"), system_prompt="Judge.", user_prompt="What is it?", png_image=b"\x89PNG")
    text, image = payload["messages"][1]["content"]
    assert payload["messages"][0] == {"role": "system", "content": "Judge."}
    assert text == {"type": "text", "text": "What is it?"}
    scheme, encoded = image["image_url"]["url"].split(",")
    assert (image["type"], scheme, base64.b64decode(encoded)) == ("image_url", "data:image/png;base64", b"\x89PNG")


@pytest.mark.base
def test_a_question_without_an_image_stays_plain_text() -> None:
    """Catches a text-only model that is sent a list of parts, which some servers refuse."""
    payload = chat_payload(settings_for("http://localhost"), system_prompt="Judge.", user_prompt="What is it?")
    assert payload["messages"][1] == {"role": "user", "content": "What is it?"}
    assert (payload["model"], payload["temperature"], payload["top_p"], payload["max_tokens"]) == ("a-model", 0.0, 1.0, 100)


@pytest.mark.base
def test_a_request_sends_key_and_headers_and_returns_the_text() -> None:
    """Catches a key or a header that does not reach the server."""
    with FakeJudgeServer(["an answer"]) as server:
        answer = request_answer(settings_for(server.url), {"model": "a-model"}, timeout_in_seconds=10.0, extra_headers={"X-Meta": "1"})
    assert answer == "an answer"
    assert server.request_headers[0]["authorization"] == "Bearer a-key"
    assert server.request_headers[0]["x-meta"] == "1"


@pytest.mark.base
def test_a_failed_request_names_its_cause() -> None:
    """Catches an HTTP error or a dead server that ends in another exception than the one the callers handle."""
    with FakeJudgeServer(["too large"], status=413) as server:
        with pytest.raises(ChatClientError, match="HTTP 413: .*too large"):
            request_answer(settings_for(server.url), {}, timeout_in_seconds=10.0)
    with pytest.raises(ChatClientError, match="could not reach"):
        request_answer(settings_for(server.url), {}, timeout_in_seconds=10.0)
    with pytest.raises(ChatClientError, match="positive finite"):
        request_answer(settings_for(server.url), {}, timeout_in_seconds=0.0)


@pytest.mark.base
@pytest.mark.parametrize(
    ("response", "message"),
    [
        ("no JSON", "invalid JSON"),
        ("[]", "no choices"),
        ('{"choices": []}', "no choices"),
        ('{"choices": [{"message": {"content": null}}]}', "no choices"),
        ('{"choices": [{"finish_reason": "length", "message": {"content": "half an ans"}}]}', "truncated.*half an ans"),
    ],
)
def test_a_response_without_a_complete_answer_is_refused(response: str, message: str) -> None:
    """Catches a truncated or empty response that is taken for an answer."""
    with pytest.raises(ChatClientError, match=message):
        AnswerEnvelope.content(response)


@pytest.mark.base
@pytest.mark.parametrize(
    ("answer", "text"),
    [
        (' {"a": 1} ', '{"a": 1}'),
        ('```json\n{"a": 1}\n```', '{"a": 1}'),
        ('```\n{"a": 1}\n```', '{"a": 1}'),
        ('Here it is:\n```json\n{"a": 1}\n```\nAnything else?', '{"a": 1}'),
        ('{"a": "a fence\\n```x```"}', '{"a": "a fence\\n```x```"}'),
        ("no JSON", "no JSON"),
    ],
)
def test_a_code_fence_around_an_answer_is_removed(answer: str, text: str) -> None:
    """Catches a sound answer lost to the Markdown around it, or cut at a fence inside one of its strings."""
    assert strip_code_fence(answer) == text


@pytest.mark.base
def test_the_hash_tells_apart_where_one_part_ends() -> None:
    """Catches two questions that share a kept verdict because their parts join to the same bytes."""
    assert content_hash([b"ab", b"c"]) != content_hash([b"a", b"bc"])
    # The SHA-256 of "a\0", computed with sha256sum.
    assert content_hash([b"a"]) == "ffe9aaeaa2a2d5048174df0b80599ef0197ec024c4b051bc9860cff58ef7f9f3"


@pytest.mark.base
def test_kept_verdicts_are_read_back_and_a_broken_file_is_refused(tmp_path: Path) -> None:
    """Catches a damaged file of verdicts that counts as an empty one, and a temporary file left behind."""
    path = tmp_path / "kept" / "verdicts.json"
    assert not read_verdicts(path)
    write_verdicts(path, {"key": {"verdict": "pass"}})
    assert read_verdicts(path) == {"key": {"verdict": "pass"}}
    assert list(path.parent.iterdir()) == [path]
    for broken in ("{", "[]", json.dumps({"key": "pass"})):
        path.write_text(broken, encoding="utf-8")
        with pytest.raises(ChatClientError, match="kept verdicts"):
            read_verdicts(path)
