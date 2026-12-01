"""Write ``tools/rust_agents/tasks/<kind>_<twin>/`` for whole twins: the hy4 task of one more part of each.

Two kinds, each from its template: ``declare`` (``tasks/_declare_template/``, its ``Component::declare``, bead 4fhq.72)
and ``kpis`` (``tasks/_kpis_template/``, its ``ComponentKpis``, bead 4fhq.37.3). One task per twin registered whole in
``hisim/rust_engine/twins.py``, or per twin named after the kind: the brief filled in with the twin's crate, package,
module, class and harness, the template's gate, ``task.env`` naming them for the gate, a ``hide.txt`` that hides
nothing, and ``traces/`` copied from the twin's own task (its visible and held-out recordings; not committed). Run from
the repository root; it rewrites the tasks it writes and nothing else.

    python tools/rust_agents/make_declare_tasks.py                  # every twin's declare task
    python tools/rust_agents/make_declare_tasks.py kpis heat_pump   # the heat pump's KPI task
"""

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from hisim.rust_engine import twins  # noqa: E402  pylint: disable=wrong-import-position

TASKS = ROOT / "tools" / "rust_agents" / "tasks"
#: Each kind's template directory and what its ``hide.txt`` says.
KINDS = {
    "declare": (TASKS / "_declare_template", "the task adds Component::declare to the accepted crate"),
    "kpis": (TASKS / "_kpis_template", "the task adds ComponentKpis to the accepted crate"),
}
#: The harness file of a twin whose name is not its file's.
HARNESS_FILES = {"heat_pump": "test_more_advanced_heat_pump.py"}


def crate_of(module: str) -> Path:
    """The crate directory below ``rust/`` whose PyO3 crate builds the module."""
    for pyproject in (ROOT / "rust").rglob("python/pyproject.toml"):
        if re.search(rf'^name = "{module.replace("_", "[-_]")}"', pyproject.read_text(encoding="utf-8"), re.M):
            return pyproject.parent.parent.relative_to(ROOT / "rust")
    raise ValueError(f"no PyO3 crate builds {module}")


def write_task(spec: twins.TwinSpec, kind: str) -> str:
    """Write one twin's task of the kind; return a line describing it."""
    template, purpose = KINDS[kind]
    crate_dir = crate_of(spec.module).as_posix()
    package = re.search(r'^name = "([^"]+)"', (ROOT / "rust" / crate_dir / "Cargo.toml").read_text(encoding="utf-8"), re.M)
    test_file = HARNESS_FILES.get(spec.name, f"test_{spec.name}.py")
    if package is None or not (ROOT / "tests" / "rust_twins" / test_file).is_file():
        raise ValueError(f"{spec.name}: no package name or no harness {test_file}")
    fields = {
        "twin": spec.name, "crate_dir": crate_dir, "package": package.group(1), "module": spec.module,
        "class_path": spec.class_path, "class_name": spec.class_path.rsplit(".", 1)[1], "test_file": test_file,
    }
    task = TASKS / f"{kind}_{spec.name}"
    task.mkdir(exist_ok=True)
    (task / "brief.md").write_text((template / "brief.md").read_text(encoding="utf-8").format(**fields), encoding="utf-8")
    shutil.copy(template / "gate.sh", task / "gate.sh")
    env_keys = ("twin", "crate_dir", "package", "module", "test_file")
    (task / "task.env").write_text("".join(f"{key.upper()}={fields[key]}\n" for key in env_keys), encoding="utf-8")
    (task / "hide.txt").write_text(f"# Nothing is hidden: {purpose}.\n", encoding="utf-8")
    (task / ".gitignore").write_text(f"# Copies of tools/rust_agents/tasks/{spec.name}/'s recordings (its make_traces.sh), not committed.\ntraces/\n", encoding="utf-8")
    traces = task / "traces"
    shutil.rmtree(traces, ignore_errors=True)
    traces.mkdir()
    for directory in (TASKS / spec.name / "traces", TASKS / spec.name / "holdout" / "traces"):
        for trace in sorted(directory.glob("*.jsonl.gz")) if directory.is_dir() else []:
            target = traces / trace.name if not (traces / trace.name).exists() else traces / f"holdout_{trace.name}"
            shutil.copy(trace, target)
    return f"{kind}_{spec.name}: {crate_dir} ({fields['package']}), {len(list(traces.glob('*.jsonl.gz')))} traces"


def main(arguments: list) -> None:
    """Write the tasks of the kind (``declare`` when none is named) for the named twins, or every whole twin."""
    kind = arguments[0] if arguments else "declare"
    if kind not in KINDS:
        sys.exit(f"usage: make_declare_tasks.py [{'|'.join(KINDS)} [twin ...]]")
    names = arguments[1:] or [name for name, spec in twins.TWINS.items() if spec.whole]
    for name in names:
        spec = twins.TWINS[name]
        if not spec.whole:
            sys.exit(f"{name} is not a whole twin")
        print(write_task(spec, kind))


if __name__ == "__main__":
    main(sys.argv[1:])
