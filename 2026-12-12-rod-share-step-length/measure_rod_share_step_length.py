"""Measure case B's heat-pump rod share at four step lengths under three charge-target rules.

The script runs the matrix the owner's decision of 2026-12-10 asks for: case B's first January week and the full year
2021 at 60, 300, 900 and 3600 s with today's +2.5 K end target, a +0 K end target and the midpoint target; plus the
floor-heated twin's year at 60 and 900 s with today's target and the midpoint target. It also runs case B's January
week with the radiators' design point left to sizing (``case_b_auto_emitters``) under all three targets. The two
alternative laws live in the test rig and are selected on the controller class, which the record's patch
``charge_target_strategy.patch`` adds; the shipped controller keeps only today's law.

Every run writes one JSON file below the result directory, and the script writes three tables beside them:
``table.md`` the raw figures of every selected run, ``deviations.md`` each run's deviations from its own rule's 60 s
run ("n/a" where that run was not selected or its figure is zero), and ``criterion.md`` the decision's tolerance checks,
written only when every run of the matrix is present. Existing JSON files are reused unless ``--force`` is given.

Start it from the repository root, after the patch is applied and the rig is in ``tests/``:
``python scripts/measure_rod_share_step_length.py --case case_b --window january_week``. The default runs two
simulations at a time; a full-year run at 60 s takes about half an hour and some 450 MB.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import ClassVar, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

# Make the repository root importable when the script is started as a file, so ``tests.case_b_heat_pump`` resolves.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from hisim import log  # noqa: E402  # pylint: disable=wrong-import-position
from tests.case_b_heat_pump import (  # noqa: E402  # pylint: disable=wrong-import-position
    CaseBMeasurement,
    Measurement,
    MeasurementCase,
    MeasurementResult,
    MeasurementWindow,
    TargetRule,
)


@dataclass(frozen=True)
class MeasurementJob:
    """One measurement and where its result file goes."""

    measurement: Measurement
    directory: str
    force: bool


class RodShareRuns:
    """The matrix, its process-local execution, and the tables it writes."""

    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]
    DEFAULT_OUTPUT: ClassVar[Path] = ROOT / "results" / "rod_share_measurement"
    STEP_LENGTHS_IN_SECONDS: ClassVar[Tuple[int, ...]] = (60, 300, 900, 3600)
    CASE_B_RULES: ClassVar[Tuple[TargetRule, ...]] = (
        TargetRule.END_HALF_OFFSET,
        TargetRule.END_AT_SUPPLY,
        TargetRule.MIDPOINT,
    )
    TWIN_RULES: ClassVar[Tuple[TargetRule, ...]] = (TargetRule.END_HALF_OFFSET, TargetRule.MIDPOINT)
    #: How many simulations run at once unless ``--workers`` says otherwise.
    DEFAULT_WORKERS: ClassVar[int] = 2
    RULE_LABELS: ClassVar[Mapping[TargetRule, str]] = {
        TargetRule.END_HALF_OFFSET: "a: end +2.5 K",
        TargetRule.END_AT_SUPPLY: "b: end +0 K",
        TargetRule.MIDPOINT: "c: midpoint",
    }
    #: The figures the decision names: rod electricity and share, heat-pump electricity and delivered heat.
    CRITERION_FIELDS: ClassVar[Tuple[str, ...]] = (
        "heating_rod_electricity_in_kwh",
        "rod_share_of_heat_pump_heat_in_percent",
        "space_heating_rod_share_of_space_heating_heat_in_percent",
        "space_heating_electricity_in_kwh",
        "total_heat_pump_electricity_in_kwh",
        "delivered_heat_in_kwh",
    )

    @classmethod
    def measurements(cls) -> List[Measurement]:
        """Return the 24 case-B runs, the 12 January-week runs of case B with sized emitters and the four twin runs."""
        cases = [
            Measurement(MeasurementCase.CASE_B, window, rule, seconds)
            for window in (MeasurementWindow.JANUARY_WEEK, MeasurementWindow.YEAR)
            for rule in cls.CASE_B_RULES
            for seconds in cls.STEP_LENGTHS_IN_SECONDS
        ]
        sized_emitters = [
            Measurement(MeasurementCase.CASE_B_AUTO_EMITTERS, MeasurementWindow.JANUARY_WEEK, rule, seconds)
            for rule in cls.CASE_B_RULES
            for seconds in cls.STEP_LENGTHS_IN_SECONDS
        ]
        twin = [
            Measurement(MeasurementCase.FLOOR_TWIN, MeasurementWindow.YEAR, rule, seconds)
            for rule in cls.TWIN_RULES
            for seconds in (60, 900)
        ]
        return cases + sized_emitters + twin

    @staticmethod
    def result_path(directory: Path, measurement: Measurement) -> Path:
        """Return the JSON file of one measurement."""
        return directory / "runs" / measurement.label / "measurement.json"

    @classmethod
    def run_job(cls, job: MeasurementJob) -> MeasurementResult:
        """Run one measurement, or read its completed JSON file, in a worker process."""
        path = cls.result_path(Path(job.directory), job.measurement)
        if path.exists() and not job.force:
            return MeasurementResult(**json.loads(path.read_text(encoding="utf-8")))
        result = CaseBMeasurement.run(job.measurement, path.parent)
        path.write_text(json.dumps(asdict(result), indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
        return result

    @staticmethod
    def relative_difference_in_percent(value: float, reference: float) -> Optional[float]:
        """Return how far ``value`` lies from ``reference``, as a percentage of the reference; None for a zero reference.

        For example, 101 against 100 gives +1.0. A zero reference, such as a house without rod energy, has no relative
        deviation, so the tables print "n/a" for it and the tolerance check leaves it out.
        """
        if reference == 0.0:
            return None
        return 100.0 * (value - reference) / reference

    @staticmethod
    def formatted_difference(delta: Optional[float]) -> str:
        """Return a relative deviation as a signed percentage with two decimals, or "n/a" where there is none."""
        return "n/a" if delta is None else f"{delta:+.2f}"

    @classmethod
    def by_measurement(cls, results: Iterable[MeasurementResult]) -> Dict[Tuple[str, str, str, int], MeasurementResult]:
        """Return the measured results by case, window, rule and step length."""
        return {
            (result.case, result.window, result.target_rule, result.seconds_per_timestep): result for result in results
        }

    @classmethod
    def raw_table(cls, results: Sequence[MeasurementResult]) -> str:
        """Return the Markdown table of every run's measured figures."""
        header = (
            "| case | window | rule | dt s | rod kWh | rod % of HP heat | SH rod % of SH heat | supply mean °C | "
            "supply p99 °C | delivered kWh | SH compressor kWh | compressor kWh | total HP kWh | SH electricity kWh | "
            "h<20 °C | forced steps |\n"
            "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|\n"
        )
        rows = [
            "| {case} | {window} | {rule} | {seconds} | {rod:.2f} | {share:.2f} | {sh_share:.2f} | {mean:.2f} | "
            "{p99:.2f} | {delivered:.2f} | {sh_comp:.2f} | {comp:.2f} | {total:.2f} | {sh_el:.2f} | {hours:.2f} | "
            "{forced} |".format(
                case=result.case,
                window=result.window,
                rule=cls.RULE_LABELS[TargetRule(result.target_rule)],
                seconds=result.seconds_per_timestep,
                rod=result.heating_rod_electricity_in_kwh,
                share=result.rod_share_of_heat_pump_heat_in_percent,
                sh_share=result.space_heating_rod_share_of_space_heating_heat_in_percent,
                mean=result.reached_supply_mean_in_celsius,
                p99=result.reached_supply_p99_in_celsius,
                delivered=result.delivered_heat_in_kwh,
                sh_comp=result.space_heating_compressor_electricity_in_kwh,
                comp=result.compressor_electricity_in_kwh,
                total=result.total_heat_pump_electricity_in_kwh,
                sh_el=result.space_heating_electricity_in_kwh,
                hours=result.hours_below_20_degrees_celsius,
                forced=result.forced_steps,
            )
            for result in sorted(
                results,
                key=lambda item: (
                    item.case,
                    item.window,
                    list(cls.RULE_LABELS).index(TargetRule(item.target_rule)),
                    item.seconds_per_timestep,
                ),
            )
        ]
        return header + "\n".join(rows) + "\n"

    @classmethod
    def deviation_table(cls, results: Mapping[Tuple[str, str, str, int], MeasurementResult]) -> str:
        """Return the Markdown table of the decision figures' deviations from each rule's own 60 s run."""
        header = (
            "| case | window | rule | dt s | Δrod kWh % | Δrod share % | ΔSH rod share % | ΔSH electricity % | "
            "Δtotal HP electricity % | Δdelivered heat % |\n|---|---|---|---:|---:|---:|---:|---:|---:|---:|\n"
        )
        rows: List[str] = []
        for key in sorted(
            results,
            key=lambda item: (item[0], item[1], list(cls.RULE_LABELS).index(TargetRule(item[2])), item[3]),
        ):
            case, window, rule, seconds = key
            reference = results.get((case, window, rule, 60))
            result = results[key]
            deltas: List[Optional[float]] = [
                None
                if reference is None
                else cls.relative_difference_in_percent(float(getattr(result, field)), float(getattr(reference, field)))
                for field in cls.CRITERION_FIELDS
            ]
            rows.append(
                f"| {case} | {window} | {cls.RULE_LABELS[TargetRule(rule)]} | {seconds} | "
                + " | ".join(cls.formatted_difference(delta) for delta in deltas)
                + " |"
            )
        return header + "\n".join(rows) + "\n"

    @classmethod
    def criterion_text(cls, results: Mapping[Tuple[str, str, str, int], MeasurementResult]) -> str:
        """Return the owner's week, year and twin tolerance checks, with every deciding number."""
        lines = ["# Decision checks", "", "Relative deviations of the 900 s midpoint run against the 60 s end-target run:", ""]
        verdict = True
        for window, tolerance in ((MeasurementWindow.JANUARY_WEEK, 1.0), (MeasurementWindow.YEAR, 2.0)):
            baseline = results[(MeasurementCase.CASE_B.value, window.value, TargetRule.END_HALF_OFFSET.value, 60)]
            compared = results[(MeasurementCase.CASE_B.value, window.value, TargetRule.MIDPOINT.value, 900)]
            lines.append(f"## Case B, {window.value}, tolerance {tolerance:.0f} %")
            lines.append("")
            for field in cls.CRITERION_FIELDS:
                before = float(getattr(baseline, field))
                after = float(getattr(compared, field))
                delta = cls.relative_difference_in_percent(after, before)
                if delta is not None:
                    verdict = verdict and abs(delta) <= tolerance
                lines.append(f"- {field}: {before:.4f} → {after:.4f} ({cls.formatted_difference(delta)} %)")
            lines.append("")
        lines.append("## Floor-heated twin, space-heating electricity at 900 s against 60 s")
        lines.append("")
        twin_deltas: Dict[str, float] = {}
        for rule in cls.TWIN_RULES:
            twin_at_60_s = results[(MeasurementCase.FLOOR_TWIN.value, MeasurementWindow.YEAR.value, rule.value, 60)]
            twin_at_900_s = results[(MeasurementCase.FLOOR_TWIN.value, MeasurementWindow.YEAR.value, rule.value, 900)]
            twin_delta = cls.relative_difference_in_percent(
                twin_at_900_s.space_heating_electricity_in_kwh, twin_at_60_s.space_heating_electricity_in_kwh
            )
            if twin_delta is None:
                raise ValueError(f"The floor-heated twin's 60 s run under {rule.value} has no space-heating electricity.")
            twin_deltas[rule.value] = twin_delta
            lines.append(
                f"- {cls.RULE_LABELS[rule]}: {twin_at_60_s.space_heating_electricity_in_kwh:.4f} → "
                f"{twin_at_900_s.space_heating_electricity_in_kwh:.4f} kWh ({twin_delta:+.2f} %)"
            )
        midpoint_worse = abs(twin_deltas[TargetRule.MIDPOINT.value]) > max(
            1.0, abs(twin_deltas[TargetRule.END_HALF_OFFSET.value])
        )
        lines.append("")
        lines.append(f"Midpoint criterion met: {verdict and not midpoint_worse}")
        lines.append("")
        return "\n".join(lines)


def selected_measurements(arguments: argparse.Namespace) -> List[Measurement]:
    """Return the measurements the command-line filters select."""
    cases = set(arguments.case or [item.value for item in MeasurementCase])
    windows = set(arguments.window or [item.value for item in MeasurementWindow])
    rules = set(arguments.rule or [item.value for item in TargetRule])
    seconds = set(arguments.step or RodShareRuns.STEP_LENGTHS_IN_SECONDS)
    return [
        measurement
        for measurement in RodShareRuns.measurements()
        if measurement.case.value in cases
        and measurement.window.value in windows
        and measurement.target_rule.value in rules
        and measurement.seconds_per_timestep in seconds
    ]


def main() -> None:
    """Run the selected measurements in parallel and write the tables into the result directory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=RodShareRuns.DEFAULT_OUTPUT)
    parser.add_argument("--workers", type=int, default=RodShareRuns.DEFAULT_WORKERS)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--case", action="append", choices=[item.value for item in MeasurementCase])
    parser.add_argument("--window", action="append", choices=[item.value for item in MeasurementWindow])
    parser.add_argument("--rule", action="append", choices=[item.value for item in TargetRule])
    parser.add_argument("--step", action="append", type=int, choices=RodShareRuns.STEP_LENGTHS_IN_SECONDS)
    arguments = parser.parse_args()
    measurements = selected_measurements(arguments)
    arguments.out.mkdir(parents=True, exist_ok=True)
    jobs = [
        MeasurementJob(measurement=measurement, directory=str(arguments.out), force=arguments.force)
        for measurement in measurements
    ]
    log.information(f"Running {len(jobs)} measurements with {arguments.workers} workers into {arguments.out}.")
    with ProcessPoolExecutor(
        max_workers=arguments.workers, mp_context=multiprocessing.get_context("spawn")
    ) as executor:
        results = list(executor.map(RodShareRuns.run_job, jobs))
    by_measurement = RodShareRuns.by_measurement(results)
    (arguments.out / "table.md").write_text(RodShareRuns.raw_table(results), encoding="utf-8")
    (arguments.out / "deviations.md").write_text(RodShareRuns.deviation_table(by_measurement), encoding="utf-8")
    if len(results) == len(RodShareRuns.measurements()):
        (arguments.out / "criterion.md").write_text(RodShareRuns.criterion_text(by_measurement), encoding="utf-8")
    else:
        log.information(
            f"Skipped criterion.md: it needs all {len(RodShareRuns.measurements())} runs of the matrix, "
            f"and {len(results)} were selected."
        )
    log.information(f"Wrote {len(results)} measurement results and the tables to {arguments.out}.")


if __name__ == "__main__":
    main()
