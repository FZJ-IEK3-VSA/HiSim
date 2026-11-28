#!/usr/bin/env bash
# The gate of an inspection task (conversion protocol §4.2), run by run_agent.py in a fresh container. It checks the
# form of /logs/findings.json, not its content: a person and Opus read that. Every check prints a line starting with GATE.
set -uo pipefail
fail() { echo "GATE FAIL: $*"; exit 1; }

[ -f /logs/findings.json ] || fail "no /logs/findings.json"
changed=$(git -C /workspace status --porcelain --untracked-files=all | head -20)
[ -z "$changed" ] || fail "the inspection changed the repository: $changed"
echo "GATE ok: the repository is unchanged"

python - <<'PY' || exit 1
import json
import sys
from pathlib import Path

ITEMS = ("state", "arithmetic", "ports", "role", "physics", "structure", "determinism", "tests")
CRITERIA = ("state_outside_save_restore", "history_dependence", "nondeterminism", "platform_arithmetic")
FIELDS = ("item", "title", "file", "line", "consequence", "class", "proposed_fix", "changes_results")

def fail(message):
    print(f"GATE FAIL: {message}")
    sys.exit(1)

try:
    report = json.loads(Path("/logs/findings.json").read_text(encoding="utf-8"))
except (OSError, ValueError) as error:
    fail(f"findings.json does not parse: {error}")
expected = json.loads(Path("/task/mechanical.json").read_text(encoding="utf-8"))["class"]
if report.get("class") != expected:
    fail(f"findings.json is about {report.get('class')!r}, the task about {expected!r}")
checked = report.get("checked")
if not isinstance(checked, dict):
    fail("'checked' is not an object")
missing = [item for item in ITEMS if not str(checked.get(item, "")).strip()]
if missing:
    fail(f"no entry in 'checked' for {missing}")
findings = report.get("findings")
if not isinstance(findings, list):
    fail("'findings' is not a list")
for number, finding in enumerate(findings, 1):
    where = f"finding {number} ({str(finding.get('title', ''))[:60]!r})"
    absent = [name for name in FIELDS if name not in finding or finding[name] in ("", None)]
    if absent:
        fail(f"{where} lacks {absent}")
    if finding["item"] not in ITEMS:
        fail(f"{where}: item {finding['item']!r} is not on the checklist")
    if finding["class"] not in ("blocking", "non-blocking"):
        fail(f"{where}: class {finding['class']!r} is neither blocking nor non-blocking")
    if finding["class"] == "blocking" and finding.get("blocking_criterion") not in CRITERIA:
        fail(f"{where}: a blocking finding needs a blocking_criterion from {CRITERIA}")
    if not isinstance(finding["changes_results"], bool):
        fail(f"{where}: changes_results is not true or false")
    path = Path("/workspace") / str(finding["file"]).removeprefix("/workspace/")
    if not path.is_file():
        fail(f"{where}: no file {finding['file']}")
    lines = len(path.read_text(encoding="utf-8").splitlines())
    if not isinstance(finding["line"], int) or not 1 <= finding["line"] <= lines:
        fail(f"{where}: line {finding['line']} is not in {finding['file']} ({lines} lines)")
blocking = sum(1 for finding in findings if finding["class"] == "blocking")
print(f"GATE ok: findings.json has every checklist item and {len(findings)} well-formed findings ({blocking} blocking)")
PY
echo "GATE PASS"
