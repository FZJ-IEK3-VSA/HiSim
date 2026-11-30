"""Write ``tools/rust_agents/tasks/declare_<twin>/`` for every whole twin: the hy4 task of its ``Component::declare``.

One task per twin registered whole in ``hisim/rust_engine/twins.py`` (bead 4fhq.72), from ``tasks/_declare_template/``:
the brief filled in with the twin's crate, package, module, class and harness, the template's gate, ``task.env`` naming
them for the gate, a ``hide.txt`` that hides nothing, and ``traces/`` copied from the twin's own task (its visible and
held-out recordings; not committed). Run from the repository root; it rewrites the tasks it writes and nothing else.

    python tools/rust_agents/make_declare_tasks.py
"""

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from hisim.rust_engine import twins  # noqa: E402  pylint: disable=wrong-import-position

TASKS = ROOT / "tools" / "rust_agents" / "tasks"
TEMPLATE = TASKS / "_declare_template"
#: The harness file of a twin whose name is not its file's.
HARNESS_FILES = {"heat_pump": "test_more_advanced_heat_pump.py"}


def crate_of(module: str) -> Path:
    """The crate directory below ``rust/`` whose PyO3 crate builds the module."""
    for pyproject in (ROOT / "rust").rglob("python/pyproject.toml"):
        if re.search(rf'^name = "{module.replace("_", "[-_]")}"', pyproject.read_text(encoding="utf-8"), re.M):
            return pyproject.parent.parent.relative_to(ROOT / "rust")
    raise ValueError(f"no PyO3 crate builds {module}")


def write_task(spec: twins.TwinSpec) -> str:
    """Write one twin's task; return a line describing it."""
    crate_dir = crate_of(spec.module).as_posix()
    package = re.search(r'^name = "([^"]+)"', (ROOT / "rust" / crate_dir / "Cargo.toml").read_text(encoding="utf-8"), re.M)
    test_file = HARNESS_FILES.get(spec.name, f"test_{spec.name}.py")
    if package is None or not (ROOT / "tests" / "rust_twins" / test_file).is_file():
        raise ValueError(f"{spec.name}: no package name or no harness {test_file}")
    fields = {
        "twin": spec.name, "crate_dir": crate_dir, "package": package.group(1), "module": spec.module,
        "class_path": spec.class_path, "class_name": spec.class_path.rsplit(".", 1)[1], "test_file": test_file,
    }
    task = TASKS / f"declare_{spec.name}"
    task.mkdir(exist_ok=True)
    (task / "brief.md").write_text((TEMPLATE / "brief.md").read_text(encoding="utf-8").format(**fields), encoding="utf-8")
    shutil.copy(TEMPLATE / "gate.sh", task / "gate.sh")
    env_keys = ("twin", "crate_dir", "package", "module", "test_file")
    (task / "task.env").write_text("".join(f"{key.upper()}={fields[key]}\n" for key in env_keys), encoding="utf-8")
    (task / "hide.txt").write_text("# Nothing is hidden: the task adds Component::declare to the accepted crate.\n", encoding="utf-8")
    (task / ".gitignore").write_text(f"# Copies of tools/rust_agents/tasks/{spec.name}/'s recordings (its make_traces.sh), not committed.\ntraces/\n", encoding="utf-8")
    traces = task / "traces"
    shutil.rmtree(traces, ignore_errors=True)
    traces.mkdir()
    for directory in (TASKS / spec.name / "traces", TASKS / spec.name / "holdout" / "traces"):
        for trace in sorted(directory.glob("*.jsonl.gz")) if directory.is_dir() else []:
            target = traces / trace.name if not (traces / trace.name).exists() else traces / f"holdout_{trace.name}"
            shutil.copy(trace, target)
    return f"declare_{spec.name}: {crate_dir} ({fields['package']}), {len(list(traces.glob('*.jsonl.gz')))} traces"


def main() -> None:
    """Write every whole twin's task."""
    for spec in twins.TWINS.values():
        if spec.whole:
            print(write_task(spec))


if __name__ == "__main__":
    main()
