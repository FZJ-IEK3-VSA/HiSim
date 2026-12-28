"""Tests for ``scripts/find_duplicate_purposes.py``: extraction, deterministic candidates, judging and reports.

Every test works on small synthetic trees or an in-process HTTP server, so no test reads the
real repository, needs a model or leaves a file outside ``tmp_path``.
"""

from __future__ import annotations

import json
import shlex
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Tuple, cast

import pytest

from scripts import find_duplicate_purposes as duplicate_purposes
from scripts.duplicate_purposes.context import ModuleGraphPolicy, OpenBeadIndex, build_architecture_context
from scripts.duplicate_purposes.models import CandidateCluster, JsonObject, PurposeText, Verdict
from scripts.duplicate_purposes.report import BeadAreaLabels, render_cluster_report, render_report
from scripts.find_duplicate_purposes import CandidatePair, DuplicatePurposeError, FunctionPurpose, JudgeSettings, candidate_pairs, cluster_candidates, extract_purposes

pytestmark = pytest.mark.base


def _write_tree(root: Path, files: Mapping[str, str]) -> None:
    """Write the synthetic package files of a test under a temporary root."""
    for relative_path, content in files.items():
        path = root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _sample_tree() -> Dict[str, str]:
    """Return the small ``hisim`` package used by the extraction and candidate tests."""
    return {
        "hisim/sample.py": (
            '"""Module docstring."""\n'
            "\n"
            "def with_abbreviation(value: int) -> int:\n"
            '    """Return the value, e.g. doubled. Another sentence."""\n'
            "    return value * 2\n"
            "\n"
            "def multiline(value: int) -> int:\n"
            '    """Return the value\n'
            "    multiplied by two.\n"
            "    More detail after.\n"
            '    """\n'
            "    return value * 2\n"
            "\n"
            "def no_doc(value: int) -> int:\n"
            "    return value\n"
            "\n"
            "def helper(a: int) -> int:\n"
            '    """Return the a value."""\n'
            "    result = a + 1\n"
            "    return result\n"
            "\n"
            "def renamed(b: int) -> int:\n"
            '    """Return the a value."""\n'
            "    other = b + 1\n"
            "    return other\n"
            "\n"
            "def different(a: int) -> int:\n"
            '    """Return the a value."""\n'
            "    result = a - 1\n"
            "    return result\n"
            "\n"
            "def outer(value: int) -> int:\n"
            '    """Return the outer value."""\n'
            "    def inner(inner_value: int) -> int:\n"
            '        """Return the inner value."""\n'
            "        return inner_value + 1\n"
            "    return inner(value)\n"
            "\n"
            "class Example:\n"
            '    """Example class."""\n'
            "\n"
            "    def __init__(self) -> None:\n"
            '        """Construct the example."""\n'
            "        self.value = 1\n"
            "\n"
            "    def method(self, value: int) -> int:\n"
            '        """Return the method value."""\n'
            "        return value\n"
            "\n"
            "    def i_simulate(self) -> None:\n"
            '        """Simulate the example."""\n'
            "        return None\n"
            "\n"
            "    @preset\n"
            "    @classmethod\n"
            "    def preset_standard(cls, name: str) -> \"Example\":\n"
            '        """Make the standard preset."""\n'
            "        return cls()\n"
            "\n"
            "    @classmethod\n"
            "    def from_value(cls, value: int) -> \"Example\":\n"
            '        """Make from a value."""\n'
            "        return cls()\n"
            "\n"
            "class Child(Example):\n"
            '    """Child class."""\n'
            "\n"
            "    def method(self, value: int) -> int:\n"
            '        """Return the method value."""\n'
            "        return value + 1\n"
        ),
        "hisim/other.py": (
            "def alpha(value: int) -> int:\n"
            '    """Return the temperature in celsius for a value."""\n'
            "    return value + 1\n"
            "\n"
            "def beta(value: int) -> int:\n"
            '    """Return the temperature in celsius for a value."""\n'
            "    return value + 2\n"
            "\n"
            "def unrelated(text: str) -> str:\n"
            '    """Format a weather station name."""\n'
            "    return text.strip()\n"
        ),
    }


def _by_qualname(records: List[FunctionPurpose]) -> Dict[str, FunctionPurpose]:
    """Index extracted records by qualified name for readable assertions."""
    return {record.qualname: record for record in records}


class TestExtraction:
    """The extract stage reads purpose sentences, signatures, source and normalised body hashes."""

    def test_first_sentence_and_abbreviation(self, tmp_path: Path) -> None:
        """A first sentence containing 'e.g.' must not be cut at its abbreviation."""
        _write_tree(tmp_path, _sample_tree())
        records, _summary = extract_purposes(tmp_path)
        indexed = _by_qualname(records)
        assert indexed["with_abbreviation"].purpose == "Return the value, e.g. doubled."
        assert indexed["multiline"].purpose == "Return the value multiplied by two."

    def test_signature_and_code_lines(self, tmp_path: Path) -> None:
        """The signature carries annotations and the code-line count excludes the docstring."""
        _write_tree(tmp_path, _sample_tree())
        records, _summary = extract_purposes(tmp_path)
        indexed = _by_qualname(records)
        assert indexed["with_abbreviation"].signature == "(value: int) -> int"
        assert indexed["with_abbreviation"].parameter_count == 1
        assert indexed["with_abbreviation"].return_annotation == "int"
        assert indexed["helper"].code_lines == 3

    def test_missing_docstring_is_counted_and_not_emitted(self, tmp_path: Path) -> None:
        """An undocumented function is counted in the summary and absent from the records."""
        _write_tree(tmp_path, _sample_tree())
        records, summary = extract_purposes(tmp_path)
        assert "no_doc" not in _by_qualname(records)
        assert summary.without_docstring == 1

    def test_methods_nested_functions_and_hierarchy(self, tmp_path: Path) -> None:
        """A method carries its enclosing class and ancestors; a nested function keeps its qualified name."""
        _write_tree(tmp_path, _sample_tree())
        records, _summary = extract_purposes(tmp_path)
        indexed = _by_qualname(records)
        assert indexed["outer.inner"].qualname == "outer.inner"
        assert indexed["outer.inner"].class_name is None
        assert indexed["Example.method"].class_name == "hisim.sample.Example"
        assert indexed["Child.method"].class_name == "hisim.sample.Child"
        assert indexed["Child.method"].class_ancestors == ("hisim.sample.Example",)

    def test_skip_list_and_reasons(self, tmp_path: Path) -> None:
        """Dunder methods, lifecycle hooks, presets and constructors are emitted with skip reasons."""
        _write_tree(tmp_path, _sample_tree())
        records, summary = extract_purposes(tmp_path)
        indexed = _by_qualname(records)
        assert indexed["Example.__init__"].skip_reason == "dunder methods are Python protocols shared by design"
        assert indexed["Example.i_simulate"].skip_reason == "component lifecycle hook every component implements"
        assert indexed["Example.preset_standard"].skip_reason == "named config preset declared through the @preset convention"
        assert indexed["Example.from_value"].skip_reason == "named config constructor declared through the @constructor convention"
        assert indexed["Example.method"].skip_reason is None
        assert "component lifecycle hook every component implements" in summary.skipped_by_rule
        assert "dunder methods are Python protocols shared by design" in summary.skipped_by_rule
        assert summary.skipped_by_rule["named config constructor declared through the @constructor convention"] == 1

    def test_body_hash_ignores_local_names_and_catches_operator_change(self, tmp_path: Path) -> None:
        """Renaming locals must leave the body hash equal; changing an operator must change it."""
        _write_tree(tmp_path, _sample_tree())
        records, _summary = extract_purposes(tmp_path)
        indexed = _by_qualname(records)
        assert indexed["helper"].body_hash == indexed["renamed"].body_hash
        assert indexed["helper"].body_hash != indexed["different"].body_hash

    def test_unparseable_python_file_raises_naming_the_file(self, tmp_path: Path) -> None:
        """Silently dropping a syntactically broken file would hide duplicate candidates from the scan."""
        _write_tree(tmp_path, {"hisim/broken.py": "def broken(:\n    pass\n"})
        with pytest.raises(duplicate_purposes.DuplicatePurposeError, match="broken.py"):
            extract_purposes(tmp_path)


class TestCandidates:
    """The candidates stage finds obvious pairs deterministically and drops overrides."""

    def test_obvious_pair_found_and_unrelated_not_found(self, tmp_path: Path) -> None:
        """Two functions with the same purpose statement and signature become a candidate pair."""
        _write_tree(tmp_path, _sample_tree())
        records, _summary = extract_purposes(tmp_path)
        pairs = candidate_pairs(records)
        names = {(pair.left.qualname, pair.right.qualname) for pair in pairs}
        assert ("alpha", "beta") in names
        assert ("unrelated", "alpha") not in names
        assert ("with_abbreviation", "unrelated") not in names

    def test_override_and_base_are_dropped(self, tmp_path: Path) -> None:
        """A subclass method and the base method it overrides are not a duplicate candidate."""
        _write_tree(tmp_path, _sample_tree())
        records, _summary = extract_purposes(tmp_path)
        pairs = candidate_pairs(records)
        assert all({pair.left.qualname, pair.right.qualname} != {"Example.method", "Child.method"} for pair in pairs)

    def test_output_is_sorted_and_stable(self, tmp_path: Path) -> None:
        """Reversing the input order must produce byte-identical candidate records."""
        _write_tree(tmp_path, _sample_tree())
        records, _summary = extract_purposes(tmp_path)
        forward_pairs = candidate_pairs(records)
        backward_pairs = candidate_pairs(list(reversed(records)))
        assert [pair.to_dict() for pair in forward_pairs] == [pair.to_dict() for pair in backward_pairs]
        identities = [
            (
                pair.left.path,
                pair.left.line,
                pair.left.qualname,
                pair.right.path,
                pair.right.line,
                pair.right.qualname,
            )
            for pair in forward_pairs
        ]
        assert identities == sorted(identities)

    def test_threshold_filters_similar_pairs(self) -> None:
        """A higher threshold drops partial matches and out-of-range thresholds are refused."""
        left = FunctionPurpose(
            path="hisim/a.py",
            module="hisim.a",
            qualname="alpha",
            line=1,
            signature="(value: int) -> int",
            purpose="Compute temperature in celsius for storage.",
            code_lines=2,
            body_hash="h1",
            source="def alpha(value: int) -> int:\n    return value + 1\n",
            parameter_count=1,
            return_annotation="int",
        )
        right = FunctionPurpose(
            path="hisim/b.py",
            module="hisim.b",
            qualname="beta",
            line=1,
            signature="(value: int) -> int",
            purpose="Compute temperature in celsius for building.",
            code_lines=2,
            body_hash="h2",
            source="def beta(value: int) -> int:\n    return value + 2\n",
            parameter_count=1,
            return_annotation="int",
        )
        assert candidate_pairs([left, right], similarity_threshold_ratio=0.5)
        assert not candidate_pairs([left, right], similarity_threshold_ratio=0.9)
        with pytest.raises(DuplicatePurposeError, match="similarity_threshold_ratio"):
            candidate_pairs([left, right], similarity_threshold_ratio=1.1)
        with pytest.raises(DuplicatePurposeError, match="similarity_threshold_ratio"):
            candidate_pairs([left, right], similarity_threshold_ratio=float("nan"))

    def test_generic_subscript_base_and_trivial_stubs_and_unaliased_imports(self, tmp_path: Path) -> None:
        """Generic bases resolve ancestors, stubs skip identical_body, and unaliased imports keep module names."""
        _write_tree(
            tmp_path,
            {
                "hisim/generic.py": (
                    "from typing import Generic, TypeVar\n"
                    "T = TypeVar('T')\n"
                    "class Base(Generic[T]):\n"
                    "    def check(self, x: T) -> None:\n"
                    '        """Validate the input item."""\n'
                    "        raise NotImplementedError\n"
                    "class Sub(Base[int]):\n"
                    "    def check(self, x: int) -> None:\n"
                    '        """Validate the input item."""\n'
                    "        return None\n"
                    "def other_stub(x: int) -> None:\n"
                    '    """Unrelated stub."""\n'
                    "    raise NotImplementedError\n"
                    "def use_math(x: float) -> float:\n"
                    '    """Compute math operation."""\n'
                    "    import math\n"
                    "    return math.sqrt(x)\n"
                    "def use_os(x: float) -> float:\n"
                    '    """Compute os operation."""\n'
                    "    import os\n"
                    "    return os.sqrt(x)\n"
                )
            },
        )
        records, _summary = extract_purposes(tmp_path)
        indexed = _by_qualname(records)
        assert "hisim.generic.Base" in indexed["Sub.check"].class_ancestors
        assert indexed["Base.check"].body_hash == ""
        assert indexed["other_stub"].body_hash == ""
        assert indexed["use_math"].body_hash != indexed["use_os"].body_hash
        pairs = candidate_pairs(records)
        assert all({pair.left.qualname, pair.right.qualname} != {"Base.check", "Sub.check"} for pair in pairs)
        assert all(pair.kind != "identical_body" for pair in pairs)

    def test_bead_area_labels_never_emit_retired_cleanup(self) -> None:
        """Mapped directories select valid area labels and unmapped core files use the <area> placeholder."""
        assert BeadAreaLabels.for_path("hisim/inputs/weather.py") == "data"
        assert BeadAreaLabels.for_path("hisim/config/base.py") == "energy-systems"
        assert BeadAreaLabels.for_path("hisim/setup_rules/engine.py") == "energy-systems"
        assert BeadAreaLabels.for_path("hisim/component_trace/trace.py") == "components"
        assert BeadAreaLabels.for_path("hisim/simulator.py") == "<area>"
        left = FunctionPurpose(
            path="hisim/simulator.py",
            module="hisim.simulator",
            qualname="f",
            line=1,
            signature="()",
            purpose="Run a step.",
            code_lines=2,
            body_hash="h1",
            source="def f(): return 1\n",
        )
        right = FunctionPurpose(
            path="hisim/utils.py",
            module="hisim.utils",
            qualname="g",
            line=1,
            signature="()",
            purpose="Run a step.",
            code_lines=2,
            body_hash="h2",
            source="def g(): return 2\n",
        )
        pair = CandidatePair(left=left, right=right, kind="similar_purpose", similarity_ratio=1.0)
        rendered = render_report([(pair, Verdict("confirmed", True, "yes", "Same."))])
        assert "-l cleanup" not in rendered
        assert "-l <area>" in rendered
        assert "# Replace <area> with one valid area label" in rendered

    def test_purpose_text_and_model_validation_edge_cases(self) -> None:
        """Single-letter lowercase variables end sentences, invalid JSON types fail, and unknown statuses stay unparsed."""
        assert PurposeText.first_sentence("Return x. Next sentence.") == "Return x."
        assert PurposeText.tokens("Returning values") == PurposeText.tokens("Returns values")
        with pytest.raises(DuplicatePurposeError, match="line"):
            FunctionPurpose.from_dict({"line": True})
        with pytest.raises(DuplicatePurposeError, match="similarity_ratio"):
            CandidatePair.from_dict({"left": {}, "right": {}, "similarity_ratio": "bad"})
        assert Verdict.from_dict({"status": "bogus", "reason": "x"}).status == "unparsed"

    def test_identical_body_is_a_clone_candidate(self) -> None:
        """Two different functions with the same normalised body are listed as certain clones."""
        left = FunctionPurpose(
            path="hisim/a.py",
            module="hisim.a",
            qualname="left",
            line=1,
            signature="(value: int) -> int",
            purpose="Return a number.",
            code_lines=2,
            body_hash="same",
            source="def left(value: int) -> int:\n    return value\n",
            parameter_count=1,
            return_annotation="int",
        )
        right = FunctionPurpose(
            path="hisim/b.py",
            module="hisim.b",
            qualname="right",
            line=1,
            signature="(value: int) -> int",
            purpose="Compute something else.",
            code_lines=2,
            body_hash="same",
            source="def right(value: int) -> int:\n    return value\n",
            parameter_count=1,
            return_annotation="int",
        )
        pairs = candidate_pairs([left, right])
        assert len(pairs) == 1
        assert pairs[0].kind == "identical_body"
        assert pairs[0].shared_signals == ("identical_body",)


class FakeJudgeServer:
    """A tiny in-process OpenAI-compatible chat-completions server returning canned answers."""

    def __init__(
        self,
        contents: List[str],
        *,
        finish_reason: str = "stop",
        reasoning_content: Optional[str] = None,
        status: int = 200,
    ) -> None:
        """Store the message contents to answer with, one per request, and the HTTP status of every response."""
        self.status = status
        self.contents = contents
        self.finish_reason = finish_reason
        self.reasoning_content = reasoning_content
        self.requests: List[Tuple[str, JsonObject]] = []
        self.request_headers: List[Dict[str, str]] = []
        self._lock = threading.Lock()
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.url = ""

    def __enter__(self) -> "FakeJudgeServer":
        """Start the server on an ephemeral localhost port and return it."""
        owner = self

        class Handler(BaseHTTPRequestHandler):
            """Handle one POST like an OpenAI-compatible chat-completions endpoint."""

            def do_POST(self) -> None:  # pylint: disable=invalid-name  # BaseHTTPRequestHandler dispatch uses do_POST
                """Record the request and answer with the next canned assistant content."""
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8")
                with owner._lock:  # pylint: disable=protected-access
                    owner.requests.append((self.path, cast(JsonObject, json.loads(body))))
                    owner.request_headers.append({k.lower(): v for k, v in self.headers.items()})
                    index = min(len(owner.requests) - 1, len(owner.contents) - 1)
                message: Dict[str, object] = {"content": owner.contents[index]}
                if owner.reasoning_content is not None:
                    message["reasoning_content"] = owner.reasoning_content
                payload = {"choices": [{"finish_reason": owner.finish_reason, "message": message}]}
                encoded = json.dumps(payload).encode("utf-8")
                self.send_response(owner.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002  # BaseHTTPRequestHandler names the argument format
                """Keep the test output free of HTTP access log lines."""
                del format, args

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        """Stop the server and wait for its thread to finish."""
        del exc_type, exc, traceback
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)


def _candidate_file(tmp_path: Path) -> Path:
    """Write one candidate pair under ``tmp_path`` and return the candidates JSON-lines path."""
    left = FunctionPurpose(
        path="hisim/components/a.py",
        module="hisim.components.a",
        qualname="left",
        line=1,
        signature="(value: int) -> int",
        purpose="Return the temperature in celsius for a value.",
        code_lines=2,
        body_hash="hash-left",
        source="def left(value: int) -> int:\n    return value + 1\n",
        parameter_count=1,
        return_annotation="int",
    )
    right = FunctionPurpose(
        path="hisim/components/b.py",
        module="hisim.components.b",
        qualname="right",
        line=1,
        signature="(value: int) -> int",
        purpose="Return the temperature in celsius for a value.",
        code_lines=2,
        body_hash="hash-right",
        source="def right(value: int) -> int:\n    return value + 2\n",
        parameter_count=1,
        return_annotation="int",
    )
    pair = CandidatePair(
        left=left, right=right, kind="similar_purpose", similarity_ratio=1.0, shared_signals=("parameter_count",)
    )
    path = tmp_path / "candidates.jsonl"
    path.write_text(json.dumps(pair.to_dict(), sort_keys=True) + "\n", encoding="utf-8")
    return path


class TestJudge:
    """The judge stage calls an OpenAI-compatible endpoint, caches verdicts and renders bead lines."""

    def test_missing_environment_variables_refuse(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        """Without the URL and model variables the stage must fail naming both variables."""
        monkeypatch.delenv("HISIM_DUPLICATE_JUDGE_URL", raising=False)
        monkeypatch.delenv("HISIM_DUPLICATE_JUDGE_MODEL", raising=False)
        candidates = _candidate_file(tmp_path)
        output = tmp_path / "report.md"
        exit_code = duplicate_purposes.main(["judge", "--in", str(candidates), "--out", str(output), "--root", str(tmp_path)])
        captured = capsys.readouterr()
        assert exit_code == 2
        assert "HISIM_DUPLICATE_JUDGE_URL" in captured.err
        assert "HISIM_DUPLICATE_JUDGE_MODEL" in captured.err
        assert not output.exists()

    def test_confirmed_pair_report_and_cache(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A confirmed answer writes a bead line, sends default sampling/session headers and caches the result."""
        verdict = {"same_purpose": "yes", "could_replace": "with changes", "reason": "Both return a shifted temperature."}
        candidates = _candidate_file(tmp_path)
        output = tmp_path / "report.md"
        with FakeJudgeServer([json.dumps(verdict)]) as server:
            monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_URL", server.url)
            monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_MODEL", "local-test-model")
            assert duplicate_purposes.main(["judge", "--in", str(candidates), "--out", str(output), "--root", str(tmp_path)]) == 0
            assert duplicate_purposes.main(["judge", "--in", str(candidates), "--out", str(output), "--root", str(tmp_path)]) == 0
            assert len(server.requests) == 1
            path, body = server.requests[0]
            assert path == "/v1/chat/completions"
            assert body["model"] == "local-test-model"
            assert body["temperature"] == 1.0
            assert body["top_p"] == 0.95
            assert body["max_tokens"] == 16384
            meta = json.loads(server.request_headers[0]["x-hisim-meta"])
            assert meta["source"] == "duplicate-purposes"
            assert str(meta["task"]).startswith("dup-")
        report = output.read_text(encoding="utf-8")
        assert "hisim/components/a.py:1" in report
        assert "hisim/components/b.py:1" in report
        assert "Both return a shifted temperature." in report
        assert "br create" in report
        assert "--parent hisim-repo-cleanup-o6a" in report
        assert "-t chore" in report
        assert "-p 3" in report
        assert "-l components" in report
        assert "could replace = with changes" in report
        assert (tmp_path / "judge_cache.json").exists()

    def test_confirmed_pair_bead_command_follows_schema_across_areas(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A generated bead missing Source:, a difficulty label or carrying two area labels breaks the bead schema."""
        verdict = {"same_purpose": "yes", "could_replace": "yes", "reason": "Both compute the same value."}
        candidates = _candidate_file(tmp_path)
        data = json.loads(candidates.read_text(encoding="utf-8").splitlines()[0])
        data["right"]["path"] = "hisim/economics/b.py"
        candidates.write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8")
        output = tmp_path / "report.md"
        with FakeJudgeServer([json.dumps(verdict)]) as server:
            monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_URL", server.url)
            monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_MODEL", "local-test-model")
            assert duplicate_purposes.main(["judge", "--in", str(candidates), "--out", str(output), "--root", str(tmp_path)]) == 0
        command_line = next(
            line.strip() for line in output.read_text(encoding="utf-8").splitlines() if line.strip().startswith("br create")
        )
        tokens = shlex.split(command_line)
        assert tokens[:2] == ["br", "create"]
        assert tokens[tokens.index("-t") + 1] == "chore"
        assert tokens[tokens.index("-p") + 1] == "3"
        assert tokens[tokens.index("--parent") + 1] == "hisim-repo-cleanup-o6a"
        labels = [tokens[index + 1] for index, token in enumerate(tokens) if token == "-l"]
        assert len(labels) == 2
        assert sum(1 for label in labels if label.startswith("difficulty:")) == 1
        assert sum(1 for label in labels if not label.startswith("difficulty:")) == 1
        assert "components" in labels
        description = tokens[tokens.index("-d") + 1]
        assert description.startswith("Source: scripts/find_duplicate_purposes.py")

    def test_malformed_answer_is_recorded_unparsed_without_bead_line(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A non-JSON answer is recorded as unparsed and never turned into a confirmed duplicate."""
        candidates = _candidate_file(tmp_path)
        output = tmp_path / "report.md"
        with FakeJudgeServer(["not json at all"]) as server:
            monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_URL", server.url)
            monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_MODEL", "local-test-model")
            assert duplicate_purposes.main(["judge", "--in", str(candidates), "--out", str(output), "--root", str(tmp_path)]) == 0
        report = output.read_text(encoding="utf-8")
        assert "Unparsed verdicts: 1" in report
        assert "response is not JSON" in report
        assert "br create" not in report
        assert not (tmp_path / "judge_cache.json").exists()

    def test_switching_model_invalidates_cache_and_in_out_overlap_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Switching judge models requests a fresh verdict, and --in == --out is refused."""
        answer = json.dumps({"same_purpose": "no", "could_replace": "no", "reason": "Different."})
        candidates = _candidate_file(tmp_path)
        output = tmp_path / "report.md"
        with FakeJudgeServer([answer, answer]) as server:
            monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_URL", server.url)
            monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_MODEL", "model-a")
            assert duplicate_purposes.main(["judge", "--in", str(candidates), "--out", str(output), "--root", str(tmp_path)]) == 0
            monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_MODEL", "model-b")
            assert duplicate_purposes.main(["judge", "--in", str(candidates), "--out", str(output), "--root", str(tmp_path)]) == 0
            assert len(server.requests) == 2
            assert duplicate_purposes.main(["judge", "--in", str(candidates), "--out", str(candidates), "--root", str(tmp_path)]) == 2
            assert "refusing to overwrite input file" in capsys.readouterr().err

    def test_changed_source_rejudges_but_unchanged_pair_uses_cache(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The cache key is the source hash, so changed code forces a fresh judge request."""
        answer = json.dumps({"same_purpose": "no", "could_replace": "no", "reason": "Different calculations."})
        candidates = _candidate_file(tmp_path)
        output = tmp_path / "report.md"
        with FakeJudgeServer([answer, answer]) as server:
            monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_URL", server.url)
            monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_MODEL", "local-test-model")
            assert duplicate_purposes.main(["judge", "--in", str(candidates), "--out", str(output), "--root", str(tmp_path)]) == 0
            data = json.loads(candidates.read_text(encoding="utf-8").splitlines()[0])
            data["left"]["source"] = "def left(value: int) -> int:\n    return value * 2\n"
            candidates.write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8")
            assert duplicate_purposes.main(["judge", "--in", str(candidates), "--out", str(output), "--root", str(tmp_path)]) == 0
            assert len(server.requests) == 2
        assert "1 pairs judged as not the same purpose." in output.read_text(encoding="utf-8")

    def test_endpoint_url_accepts_base_or_full_path(self) -> None:
        """Both a server base URL and a full chat-completions URL point at the same endpoint."""
        assert JudgeSettings.chat_completions_url("http://localhost:8000") == "http://localhost:8000/v1/chat/completions"
        assert JudgeSettings.chat_completions_url("http://localhost:8000/v1/") == "http://localhost:8000/v1/chat/completions"
        assert JudgeSettings.chat_completions_url("http://localhost:8000/v1/chat/completions") == "http://localhost:8000/v1/chat/completions"

    def test_output_inside_hisim_is_refused(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """The script must refuse to write any output path inside the package it scans."""
        _write_tree(tmp_path, {"hisim/a.py": 'def f() -> int:\n    """Return one."""\n    return 1\n'})
        refused = tmp_path / "hisim" / "purposes.jsonl"
        exit_code = duplicate_purposes.main(["extract", "--root", str(tmp_path), "--out", str(refused)])
        captured = capsys.readouterr()
        assert exit_code == 2
        assert "refusing to write output inside" in captured.err
        assert not refused.exists()


def test_cli_extract_and_candidates_roundtrip(tmp_path: Path) -> None:
    """The extract and candidates subcommands read and write the documented JSON-lines files."""
    _write_tree(tmp_path, _sample_tree())
    output_dir = tmp_path / "out"
    assert duplicate_purposes.main(["extract", "--root", str(tmp_path), "--out-dir", str(output_dir)]) == 0
    assert duplicate_purposes.main(["candidates", "--root", str(tmp_path), "--out-dir", str(output_dir)]) == 0
    purposes = [json.loads(line) for line in (output_dir / "purposes.jsonl").read_text(encoding="utf-8").splitlines()]
    candidates = [json.loads(line) for line in (output_dir / "candidates.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(record["qualname"] == "with_abbreviation" for record in purposes)
    assert any(record["qualname"] == "Example.__init__" and record["skip_reason"] for record in purposes)
    assert any(pair["left"]["qualname"] == "alpha" and pair["right"]["qualname"] == "beta" for pair in candidates)


def test_cli_default_outputs_go_to_results_directory(tmp_path: Path) -> None:
    """Omitted output paths create and use results/find_duplicate_purposes under the root."""
    _write_tree(tmp_path, _sample_tree())
    assert duplicate_purposes.main(["extract", "--root", str(tmp_path)]) == 0
    assert duplicate_purposes.main(["candidates", "--root", str(tmp_path)]) == 0
    results_dir = tmp_path / "results" / "find_duplicate_purposes"
    assert (results_dir / "purposes.jsonl").exists()
    assert (results_dir / "candidates.jsonl").exists()
    assert not (tmp_path / "purposes.jsonl").exists()
    assert not (tmp_path / "candidates.jsonl").exists()


def _make_function(path: str, module: str, qualname: str, body_hash: str, source: str) -> FunctionPurpose:
    """Build a synthetic FunctionPurpose record for clustering and context tests."""
    return FunctionPurpose(
        path=path,
        module=module,
        qualname=qualname,
        line=10,
        signature="(x: float) -> float",
        purpose="Compute water enthalpy in joule per kg.",
        code_lines=3,
        body_hash=body_hash,
        source=source,
        parameter_count=1,
        return_annotation="float",
    )


def test_clone_family_collapses_into_single_cluster_and_one_bead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Four identical copies (6 pairwise edges) collapse into 1 cluster, 1 LLM call and 1 bead line."""
    members = [
        _make_function(f"hisim/components/c{i}.py", f"hisim.components.c{i}", f"enthalpy_{i}", "same-hash", f"def enthalpy_{i}(x):\n    return x * 4184\n")
        for i in range(4)
    ]
    pairs = candidate_pairs(members)
    assert len(pairs) == 6
    clusters = cluster_candidates(pairs)
    assert len(clusters) == 1
    assert len(clusters[0].members) == 4
    assert clusters[0].pair_count == 6
    assert clusters[0].kind == "identical_body"

    cand_file = tmp_path / "candidates.jsonl"
    cand_file.write_text("\n".join(json.dumps(pair.to_dict(), sort_keys=True) for pair in pairs) + "\n", encoding="utf-8")
    out_file = tmp_path / "report.md"
    verdict = {
        "same_purpose": "yes",
        "could_replace": "yes",
        "merge_value": "high",
        "recommended_home": "hisim/components/shared/water.py",
        "already_tracked_by": "",
        "reason": "All four functions compute identical water enthalpy.",
    }
    with FakeJudgeServer([json.dumps(verdict)]) as server:
        monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_URL", server.url)
        monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_MODEL", "deepseek-test")
        assert duplicate_purposes.main(["judge", "--in", str(cand_file), "--out", str(out_file), "--root", str(tmp_path)]) == 0
        assert len(server.requests) == 1
    report = out_file.read_text(encoding="utf-8")
    assert report.count("br create") == 1
    for i in range(4):
        assert f"hisim/components/c{i}.py:10" in report
    assert "hisim/components/shared/water.py" in report


def test_truncated_completion_fails_hard_without_caching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A response with finish_reason='length' must fail hard with a diagnostic tail instead of becoming unparsed."""
    candidates = _candidate_file(tmp_path)
    output = tmp_path / "report.md"
    with FakeJudgeServer([""], finish_reason="length", reasoning_content="Still comparing the two formulas...") as server:
        monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_URL", server.url)
        monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_MODEL", "deepseek-test")
        exit_code = duplicate_purposes.main(["judge", "--in", str(candidates), "--out", str(output), "--root", str(tmp_path)])
    stderr = capsys.readouterr().err
    assert exit_code == 2
    assert "truncated" in stderr
    assert "Still comparing" in stderr
    assert not (tmp_path / "judge_cache.json").exists()


def test_parallel_workers_sampling_overrides_and_sticky_session_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parallel --workers spreads requests with distinct X-Hisim-Meta keys and honors sampling overrides."""
    pairs = [
        CandidatePair(
            left=_make_function(f"hisim/components/a{i}.py", f"hisim.components.a{i}", f"fn_a{i}", f"h_a{i}", f"def fn_a{i}(x): return x + {i}\n"),
            right=_make_function(f"hisim/components/b{i}.py", f"hisim.components.b{i}", f"fn_b{i}", f"h_b{i}", f"def fn_b{i}(x): return x + {i} + 1\n"),
            kind="similar_purpose",
            similarity_ratio=0.9,
            shared_signals=("parameter_count",),
        )
        for i in range(3)
    ]
    cand_file = tmp_path / "candidates.jsonl"
    cand_file.write_text("\n".join(json.dumps(pair.to_dict(), sort_keys=True) for pair in pairs) + "\n", encoding="utf-8")
    out_file = tmp_path / "report.md"
    answer = json.dumps({"same_purpose": "no", "could_replace": "no", "reason": "Distinct formulas."})
    with FakeJudgeServer([answer]) as server:
        monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_URL", server.url)
        monkeypatch.setenv("HISIM_DUPLICATE_JUDGE_MODEL", "deepseek-test")
        exit_code = duplicate_purposes.main(
            [
                "judge",
                "--in",
                str(cand_file),
                "--out",
                str(out_file),
                "--root",
                str(tmp_path),
                "--workers",
                "3",
                "--temperature",
                "0.2",
                "--top-p",
                "0.8",
                "--max-tokens",
                "4096",
            ]
        )
        assert exit_code == 0
        assert len(server.requests) == 3
        for _path, body in server.requests:
            assert body["temperature"] == 0.2
            assert body["top_p"] == 0.8
            assert body["max_tokens"] == 4096
        task_keys = {json.loads(hdr["x-hisim-meta"])["task"] for hdr in server.request_headers}
        assert len(task_keys) == 3


def test_module_graph_open_bead_context_and_ranked_report(tmp_path: Path) -> None:
    """ModuleGraphPolicy, OpenBeadIndex, and render_cluster_report rank high-value merges and suppress tracked/forbidden ones."""
    (tmp_path / "system_docs").mkdir()
    (tmp_path / "system_docs" / "module_graph.yaml").write_text(
        "groups:\n"
        "  leaves:\n"
        "    modules: [hisim.utils]\n"
        "    may_import: []\n"
        "  components:\n"
        "    modules: [hisim.components]\n"
        "    may_import: [leaves]\n"
        "  economics:\n"
        "    modules: [hisim.economics]\n"
        "    may_import: [leaves]\n"
        "  isolated_a:\n"
        "    modules: [hisim.iso_a]\n"
        "    may_import: []\n"
        "  isolated_b:\n"
        "    modules: [hisim.iso_b]\n"
        "    may_import: []\n",
        encoding="utf-8",
    )
    (tmp_path / ".beads").mkdir()
    (tmp_path / ".beads" / "issues.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "id": "hisim-open-1",
                        "status": "open",
                        "issue_type": "chore",
                        "title": "Merge water_enthalpy helper",
                        "description": "Deduplicate hisim/components/boiler.py",
                    }
                ),
                json.dumps(
                    {
                        "id": "hisim-closed-1",
                        "status": "closed",
                        "issue_type": "chore",
                        "title": "Old water_enthalpy bead",
                        "description": "hisim/components/boiler.py",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    policy = ModuleGraphPolicy.from_root(tmp_path)
    beads = OpenBeadIndex.from_root(tmp_path)

    f_comp = _make_function("hisim/components/boiler.py", "hisim.components.boiler", "water_enthalpy", "h1", "def water_enthalpy(x): return x\n")
    f_econ = _make_function("hisim/economics/calc.py", "hisim.economics.calc", "water_enthalpy", "h1", "def water_enthalpy(x): return x\n")
    ctx_shared = build_architecture_context((f_comp, f_econ), policy, beads)
    assert ctx_shared.merge_legality == "shared_lower_group"
    assert ctx_shared.shared_lower_groups == ("leaves",)
    assert ctx_shared.already_tracked_beads == (("hisim-open-1", "Merge water_enthalpy helper"),)

    f_iso_a = _make_function("hisim/iso_a/x.py", "hisim.iso_a.x", "alpha_calc", "h2", "def alpha_calc(x): return x\n")
    f_iso_b = _make_function("hisim/iso_b/y.py", "hisim.iso_b.y", "beta_calc", "h2", "def beta_calc(x): return x\n")
    ctx_forbidden = build_architecture_context((f_iso_a, f_iso_b), policy, beads)
    assert ctx_forbidden.merge_legality == "cross_boundary_forbidden"

    cluster_low = CandidateCluster(members=(f_comp, f_econ), kind="similar_purpose", max_similarity_ratio=0.9, pair_count=1)
    cluster_high = CandidateCluster(members=(f_comp, f_econ, f_iso_a), kind="identical_body", max_similarity_ratio=1.0, pair_count=3)
    cluster_tracked = CandidateCluster(members=(f_comp, f_econ), kind="identical_body", max_similarity_ratio=1.0, pair_count=1)
    cluster_forbidden = CandidateCluster(members=(f_iso_a, f_iso_b), kind="identical_body", max_similarity_ratio=1.0, pair_count=1)

    report = render_cluster_report(
        [
            (cluster_low, Verdict("confirmed", True, "with changes", "Low value duplicate.", merge_value="low"), ctx_shared),
            (cluster_high, Verdict("confirmed", True, "yes", "High value clone.", merge_value="high", recommended_home="hisim/utils.py"), ctx_shared),
            (cluster_tracked, Verdict("confirmed", True, "yes", "Tracked already.", merge_value="high", already_tracked_by="hisim-open-1"), ctx_shared),
            (cluster_forbidden, Verdict("confirmed", True, "no", "Forbidden cross-boundary.", merge_value="do_not_merge"), ctx_forbidden),
        ]
    )
    assert report.index("High value clone.") < report.index("Low value duplicate.")
    assert "## Already tracked by open beads" in report
    assert "hisim-open-1" in report
    assert "## Confirmed same-purpose (do not merge)" in report
    # Only the 2 actionable clusters (high and low) emit `br create`; tracked & do_not_merge do NOT.
    assert report.count("br create") == 2
