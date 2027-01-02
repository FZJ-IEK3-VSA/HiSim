"""Unit tests for ``scripts/ci_changes.py`` path-filtering rules."""

from __future__ import annotations

from pathlib import Path
from typing import List

import pytest

from scripts import ci_changes

pytestmark = pytest.mark.base


class TestGateSelection:
    """Conservative, fail-open classification of changed repository paths."""

    def test_beads_only_skips_heavy_workflows(self) -> None:
        """Beads and agent-skill metadata PRs cannot affect code, tests, docs, or simulation results."""
        for path in (".beads/issues.jsonl", ".agents/skills/pull-request-stack/SKILL.md"):
            gates = ci_changes.classify_paths([path])
            assert gates == ci_changes.GateSelection(
                run_tests=False,
                run_goldens=False,
                run_renovisor=False,
                run_docs=False,
                run_worked_examples=False,
                run_quality=False,
            ), path

    def test_all_pr_workflows_support_stacked_run_ci_trigger(self) -> None:
        """Every PR workflow accepts stacked PRs on any base branch gated by ``run-ci`` without cancelling live runs."""
        workflows_dir = Path(__file__).resolve().parents[1] / ".github" / "workflows"
        pr_workflows = (
            "tests.yml",
            "quality.yml",
            "tests-pants.yml",
        )
        for filename in pr_workflows:
            text = (workflows_dir / filename).read_text(encoding="utf-8")
            assert "'**'" in text, f"{filename} missing '**' stacked branch trigger"
            assert "labeled" in text, f"{filename} missing pull_request labeled trigger"
            assert "run-ci" in text, f"{filename} missing run-ci label gate"
            assert "-noop" in text, f"{filename} missing -noop concurrency isolation for skipped events"

    @pytest.mark.parametrize("filename", ["golden-check.yml", "golden-year.yml"])
    def test_the_goldens_without_pants_do_not_start_on_a_pull_request(self, filename: str) -> None:
        """Catches the weekly or yearly goldens running twice on a pull request, where ``tests-pants.yml`` runs them."""
        text = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / filename).read_text(encoding="utf-8")
        triggers = text[text.index("\non:\n") : text.index("\npermissions:\n")]
        assert "  workflow_dispatch:\n" in triggers
        assert "  pull_request:\n" not in triggers

    def test_github_markdown_skips_simulation_test_and_lint_gates(self) -> None:
        """Editing CI notes such as ``.github/ci-monitoring.md`` skips every heavy gate."""
        for path in (".github/ci-monitoring.md", ".github/nested/guide.md"):
            gates = ci_changes.classify_paths([path])
            assert gates == ci_changes.GateSelection(
                run_tests=False,
                run_goldens=False,
                run_renovisor=False,
                run_docs=False,
                run_worked_examples=False,
                run_quality=False,
            )

    def test_roadmap_markdown_skips_heavy_workflows_but_translation_map_keeps_tests_and_renovisor(self) -> None:
        """Markdown roadmap specs skip CI, while generated ``translation_map.html`` still triggers tests & RenoVisor."""
        md_gates = ci_changes.classify_paths(["roadmap/rust_ideas/rust_simulator_spec.md"])
        assert not md_gates.run_tests
        assert not md_gates.run_goldens
        assert not md_gates.run_renovisor

        html_gates = ci_changes.classify_paths(["roadmap/renovisor/translation_map.html"])
        assert html_gates.run_tests
        assert html_gates.run_renovisor
        assert not html_gates.run_goldens

        template_gates = ci_changes.classify_paths(["roadmap/templates/component_record_template.md"])
        assert template_gates.run_tests
        assert template_gates.run_quality
        assert not template_gates.run_goldens
        assert not template_gates.run_renovisor
        assert not template_gates.run_docs

        record_gates = ci_changes.classify_paths(["hisim/components/advanced_battery_bslib/RECORD_Battery.md"])
        assert record_gates == ci_changes.GateSelection(
            run_tests=True,
            run_goldens=False,
            run_renovisor=False,
            run_docs=False,
            run_worked_examples=False,
            run_quality=True,
        )

    def test_test_only_pr_runs_tests_and_quality_but_skips_goldens_and_docs(self) -> None:
        """Editing an ordinary test file runs pytest and linters without 265 min of golden-year."""
        gates = ci_changes.classify_paths(["tests/test_economics_bridge.py", ".beads/issues.jsonl"])
        assert gates.run_tests
        assert gates.run_quality
        assert not gates.run_goldens
        assert not gates.run_renovisor
        assert not gates.run_docs
        assert not gates.run_worked_examples

    def test_renovisor_test_triggers_renovisor_gate(self) -> None:
        """Editing ``tests/renovisor/`` keeps RenoVisor probes and path verification enabled."""
        gates = ci_changes.classify_paths(["tests/renovisor/test_request.py"])
        assert gates.run_tests
        assert gates.run_renovisor
        assert gates.run_quality
        assert not gates.run_goldens

    def test_component_change_enables_tests_goldens_renovisor_docs_and_quality(self) -> None:
        """Any edit under ``hisim/`` keeps every physics, RenoVisor, docs, and quality gate active."""
        gates = ci_changes.classify_paths(["hisim/components/advanced_battery_bslib/battery.py"])
        assert gates.run_tests
        assert gates.run_goldens
        assert gates.run_renovisor
        assert gates.run_docs
        assert gates.run_quality
        assert not gates.run_worked_examples

    def test_golden_script_change_keeps_goldens_enabled(self) -> None:
        """Editing ``scripts/golden_check.py`` triggers goldens, while an unrelated script does not."""
        golden_script = ci_changes.classify_paths(["scripts/golden_check.py"])
        assert golden_script.run_goldens
        assert golden_script.run_tests
        assert golden_script.run_quality

        syntax_script = ci_changes.classify_paths(["scripts/check_syntax.py"])
        assert not syntax_script.run_goldens
        assert syntax_script.run_tests
        assert syntax_script.run_quality

    def test_system_docs_change_keeps_tests_enabled(self) -> None:
        """``tests/test_job_markers.py`` and ``test_module_graph.py`` read ``system_docs/``."""
        gates = ci_changes.classify_paths(["system_docs/testing.md"])
        assert gates.run_tests
        assert not gates.run_goldens

    def test_docs_rst_runs_docs_build_only(self) -> None:
        """A Sphinx reST edit runs the Sphinx build without running simulations or Python linters."""
        gates = ci_changes.classify_paths(["docs/installation.rst"])
        assert gates.run_docs
        assert not gates.run_tests
        assert not gates.run_goldens
        assert not gates.run_quality

    def test_worked_examples_workbook_triggers_worked_examples_gate(self) -> None:
        """Editing an Excel workbook or its converter enables the worked-examples drift gate."""
        for path in ("tests/worked_examples/example.xlsx", "tools/convert_worked_examples.py"):
            gates = ci_changes.classify_paths([path])
            assert gates.run_worked_examples

    def test_worked_examples_image_definition_triggers_gate(self) -> None:
        """Changes to the test image or quality workflow rerun the drift check that runs inside it."""
        for path in (
            "Dockerfile.test",
            ".github/workflows/docker-test-image.yml",
            ".github/workflows/quality.yml",
            "requirements-ci-linters.txt",
        ):
            gates = ci_changes.classify_paths([path])
            assert gates.run_worked_examples, path

    def test_empty_or_unknown_path_fails_open(self) -> None:
        """Empty diffs and unrecognized top-level files fail open so nothing slips past CI."""
        assert ci_changes.classify_paths([]) == ci_changes.GateSelection.all_enabled()
        unknown = ci_changes.classify_paths(["brand_new_top_level_dir/foo.dat"])
        assert unknown.run_tests
        assert unknown.run_goldens
        assert unknown.run_renovisor
        assert unknown.run_docs
        assert unknown.run_quality

    def test_non_pull_request_event_enables_all_gates(self, tmp_path: Path) -> None:
        """``workflow_dispatch``, ``workflow_call``, ``schedule``, and ``push`` always run everything."""
        output_file = tmp_path / "github_output.txt"
        rc = ci_changes.main(["--event", "workflow_dispatch", "--github-output", str(output_file)])
        assert rc == 0
        lines: List[str] = output_file.read_text(encoding="utf-8").splitlines()
        assert set(lines) == {
            "run_tests=true",
            "run_goldens=true",
            "run_renovisor=true",
            "run_docs=true",
            "run_worked_examples=true",
            "run_quality=true",
        }
