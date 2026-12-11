#!/usr/bin/env python3
"""Measure the import graph of hisim/ with the standard library only.

Writes into the directory of this script:
  modules.json          every module: its package, imports (module-level and function-local), importers
  package_graph.tsv     package -> package edge counts (module-level, lazy)
  package_cycles.txt    cycles at package level
  module_cycles.txt     strongly connected components at module level
  lazy_imports.tsv      every function-local or try-guarded import of a hisim module, with its reason comment
  importlib_uses.tsv    every importlib.import_module / __import__ call
  top_level.tsv         the top-level hisim/*.py modules: importers and imports
  private_imports.tsv   cross-package imports of underscore names
  components_multi.tsv  components whose module imports another components module (spanning)

Run: python import_graph.py <repo root>
"""
from __future__ import annotations

import ast
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
OUT = Path(__file__).resolve().parent
PKG = ROOT / "hisim"


def module_name(path: Path) -> str:
    rel = path.relative_to(ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


PACKAGE_DIRS = {f"hisim.{p.name}" for p in PKG.iterdir() if p.is_dir() and (p / "__init__.py").exists()}


def package_of(mod: str) -> str:
    """hisim.components.building.window -> hisim.components; hisim.simulator -> hisim.<top>; hisim.config -> hisim.config."""
    parts = mod.split(".")
    if len(parts) == 1:
        return "hisim"
    if len(parts) == 2:
        return mod if mod in PACKAGE_DIRS else "hisim.<top>"
    return ".".join(parts[:2])


def component_package_of(mod: str) -> str:
    """Finer: hisim.components.building.window -> hisim.components.building; flat module -> itself."""
    parts = mod.split(".")
    if parts[:2] == ["hisim", "components"] and len(parts) >= 3:
        return ".".join(parts[:3])
    return mod


files = sorted(p for p in PKG.rglob("*.py") if "inputs" not in p.relative_to(ROOT).parts)
all_modules = {module_name(p): p for p in files}
module_set = set(all_modules)


def resolve(base: str | None, level: int, current: str, is_init: bool) -> str | None:
    if level == 0:
        return base
    parts = current.split(".")
    if not is_init:
        parts = parts[:-1]
    if level > 1:
        parts = parts[: len(parts) - (level - 1)]
    return ".".join(parts + ([base] if base else []))


def to_module(name: str) -> str | None:
    """Reduce a dotted import target to the hisim module that defines it (or None if external)."""
    if not name.startswith("hisim"):
        return None
    while name and name not in module_set:
        if "." not in name:
            return None
        name = name.rsplit(".", 1)[0]
    return name or None


class Visitor(ast.NodeVisitor):
    def __init__(self, mod: str, is_init: bool, source_lines: list[str]):
        self.mod = mod
        self.is_init = is_init
        self.depth = 0
        self.in_try = 0
        self.in_type_checking = 0
        self.lines = source_lines
        self.imports: list[dict] = []
        self.importlib: list[dict] = []

    def _record(self, node, base, names, level):
        resolved = resolve(base, level, self.mod, self.is_init)
        if resolved is None:
            return
        # Most specific first: `from hisim import log` targets hisim.log, not the hisim package.
        targets: dict[str, list[str]] = {}
        for n in names:
            specific = to_module(f"{resolved}.{n}")
            if specific is not None and specific != resolved and specific.endswith("." + n):
                targets.setdefault(specific, [])
            else:
                base_target = to_module(resolved)
                if base_target is not None:
                    targets.setdefault(base_target, []).append(n)
        if not names:
            base_target = to_module(resolved)
            if base_target is not None:
                targets.setdefault(base_target, [])
        for target, imported_names in targets.items():
            if target == self.mod:
                continue
            self.imports.append(
                {
                    "target": target,
                    "names": imported_names,
                    "line": node.lineno,
                    "lazy": self.depth > 0,
                    "guarded": self.in_try > 0,
                    "type_checking": self.in_type_checking > 0,
                    "comment": self._nearby_comment(node.lineno),
                }
            )

    def _nearby_comment(self, lineno: int) -> str:
        out = []
        for i in range(max(0, lineno - 4), min(len(self.lines), lineno + 1)):
            line = self.lines[i]
            if "#" in line:
                out.append(line.split("#", 1)[1].strip())
        return " | ".join(out)[:200]

    def visit_Import(self, node):
        for alias in node.names:
            self._record(node, alias.name, [], 0)

    def visit_ImportFrom(self, node):
        self._record(node, node.module, [a.name for a in node.names], node.level)

    def visit_FunctionDef(self, node):
        self.depth += 1
        self.generic_visit(node)
        self.depth -= 1

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Try(self, node):
        self.in_try += 1
        self.generic_visit(node)
        self.in_try -= 1

    def visit_If(self, node):
        test = ast.unparse(node.test)
        if "TYPE_CHECKING" in test:
            self.in_type_checking += 1
            for n in node.body:
                self.visit(n)
            self.in_type_checking -= 1
            for n in node.orelse:
                self.visit(n)
        else:
            self.generic_visit(node)

    def visit_Call(self, node):
        text = ast.unparse(node.func)
        if text in ("importlib.import_module", "import_module", "__import__"):
            arg = ast.unparse(node.args[0]) if node.args else ""
            self.importlib.append({"line": node.lineno, "arg": arg, "comment": self._nearby_comment(node.lineno)})
        self.generic_visit(node)


modules: dict[str, dict] = {}
for mod, path in all_modules.items():
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(path))
    v = Visitor(mod, path.name == "__init__.py", src.splitlines())
    v.visit(tree)
    # count code lines (non-blank, non-comment; docstrings counted roughly as code excluded is hard; keep simple)
    code_lines = sum(1 for l in src.splitlines() if l.strip() and not l.strip().startswith("#"))
    modules[mod] = {
        "path": str(path.relative_to(ROOT)),
        "package": package_of(mod),
        "imports": v.imports,
        "importlib": v.importlib,
        "lines": code_lines,
        "importers": [],
    }

for mod, info in modules.items():
    for imp in info["imports"]:
        modules[imp["target"]]["importers"].append({"from": mod, "lazy": imp["lazy"], "line": imp["line"]})

(OUT / "modules.json").write_text(json.dumps(modules, indent=1))

# ---------- package graph ----------
edges_static: Counter = Counter()
edges_lazy: Counter = Counter()
for mod, info in modules.items():
    src_pkg = info["package"]
    for imp in info["imports"]:
        dst_pkg = modules[imp["target"]]["package"]
        if src_pkg == dst_pkg:
            continue
        if imp["type_checking"]:
            continue
        (edges_lazy if imp["lazy"] else edges_static)[(src_pkg, dst_pkg)] += 1

with open(OUT / "package_graph.tsv", "w") as f:
    f.write("source\ttarget\tstatic\tlazy\n")
    for key in sorted(set(edges_static) | set(edges_lazy)):
        f.write(f"{key[0]}\t{key[1]}\t{edges_static[key]}\t{edges_lazy[key]}\n")

with open(OUT / "package_edges_detail.tsv", "w") as f:
    f.write("source_package\ttarget_package\tsource_module\ttarget_module\tlazy\tline\tnames\n")
    for mod, info in sorted(modules.items()):
        for imp in info["imports"]:
            if imp["type_checking"]:
                continue
            dst_pkg = modules[imp["target"]]["package"]
            if dst_pkg == info["package"]:
                continue
            f.write(
                f"{info['package']}\t{dst_pkg}\t{mod}\t{imp['target']}\t{imp['lazy']}\t{imp['line']}\t{','.join(imp['names'])}\n"
            )

# ---------- cycles ----------
def tarjan(graph: dict[str, set[str]]) -> list[list[str]]:
    index = {}
    low = {}
    stack = []
    on_stack = set()
    result = []
    counter = [0]

    def strong(v):
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in graph.get(v, ()):
            if w not in index:
                strong(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1 or v in graph.get(v, ()):
                result.append(sorted(comp))

    sys.setrecursionlimit(10000)
    for v in sorted(graph):
        if v not in index:
            strong(v)
    return result


pkg_graph_static: dict[str, set[str]] = defaultdict(set)
pkg_graph_all: dict[str, set[str]] = defaultdict(set)
for (s, t), n in edges_static.items():
    pkg_graph_static[s].add(t)
    pkg_graph_all[s].add(t)
for (s, t), n in edges_lazy.items():
    pkg_graph_all[s].add(t)

with open(OUT / "package_cycles.txt", "w") as f:
    f.write("# package-level strongly connected components, module-level (static) imports only\n")
    for comp in tarjan(pkg_graph_static):
        f.write(" <-> ".join(comp) + "\n")
    f.write("\n# including function-local (lazy) imports\n")
    for comp in tarjan(pkg_graph_all):
        f.write(" <-> ".join(comp) + "\n")

mod_graph_static: dict[str, set[str]] = defaultdict(set)
mod_graph_all: dict[str, set[str]] = defaultdict(set)
for mod, info in modules.items():
    for imp in info["imports"]:
        if imp["type_checking"]:
            continue
        mod_graph_all[mod].add(imp["target"])
        if not imp["lazy"]:
            mod_graph_static[mod].add(imp["target"])

with open(OUT / "module_cycles.txt", "w") as f:
    f.write("# module-level strongly connected components (static imports only)\n")
    sccs = sorted(tarjan(mod_graph_static), key=len, reverse=True)
    for comp in sccs:
        f.write(f"[{len(comp)}] " + ", ".join(comp) + "\n")
    f.write("\n# module-level SCCs including function-local imports\n")
    sccs_all = sorted(tarjan(mod_graph_all), key=len, reverse=True)
    for comp in sccs_all:
        f.write(f"[{len(comp)}] " + ", ".join(comp) + "\n")

# ---------- lazy imports ----------
with open(OUT / "lazy_imports.tsv", "w") as f:
    f.write("module\tline\ttarget\tguarded\tcomment\n")
    for mod, info in sorted(modules.items()):
        for imp in info["imports"]:
            if imp["lazy"] and not imp["type_checking"]:
                f.write(f"{mod}\t{imp['line']}\t{imp['target']}\t{imp['guarded']}\t{imp['comment']}\n")

with open(OUT / "importlib_uses.tsv", "w") as f:
    f.write("module\tline\targ\tcomment\n")
    for mod, info in sorted(modules.items()):
        for use in info["importlib"]:
            f.write(f"{mod}\t{use['line']}\t{use['arg']}\t{use['comment']}\n")

# ---------- top-level modules ----------
with open(OUT / "top_level.tsv", "w") as f:
    f.write("module\tlines\tn_importers\timporter_packages\tn_imports\timports_packages\n")
    for mod, info in sorted(modules.items()):
        if info["package"] != "hisim.<top>":
            continue
        imp_pkgs = Counter(modules[i["from"]]["package"] for i in info["importers"])
        out_pkgs = Counter(modules[i["target"]]["package"] for i in info["imports"] if not i["type_checking"])
        f.write(
            f"{mod}\t{info['lines']}\t{len(info['importers'])}\t{dict(imp_pkgs)}\t{sum(out_pkgs.values())}\t{dict(out_pkgs)}\n"
        )

# ---------- private names across packages ----------
with open(OUT / "private_imports.tsv", "w") as f:
    f.write("module\tline\ttarget\tname\n")
    n = 0
    for mod, info in sorted(modules.items()):
        for imp in info["imports"]:
            if modules[imp["target"]]["package"] == info["package"]:
                continue
            for name in imp["names"]:
                if name.startswith("_") and name != "__init__":
                    f.write(f"{mod}\t{imp['line']}\t{imp['target']}\t{name}\n")
                    n += 1
    f.write(f"# total {n}\n")

# ---------- components importing components ----------
with open(OUT / "components_cross_imports.tsv", "w") as f:
    f.write("module\tline\ttarget\tlazy\tnames\n")
    n_static = n_lazy = 0
    for mod, info in sorted(modules.items()):
        if not mod.startswith("hisim.components."):
            continue
        for imp in info["imports"]:
            if imp["type_checking"]:
                continue
            t = imp["target"]
            if not t.startswith("hisim.components."):
                continue
            if component_package_of(t) == component_package_of(mod):
                continue
            f.write(f"{mod}\t{imp['line']}\t{t}\t{imp['lazy']}\t{','.join(imp['names'])}\n")
            if imp["lazy"]:
                n_lazy += 1
            else:
                n_static += 1
    f.write(f"# static {n_static} lazy {n_lazy}\n")

# ---------- summary ----------
summary = {
    "modules": len(modules),
    "packages": sorted(set(i["package"] for i in modules.values())),
    "top_level_modules": sum(1 for i in modules.values() if i["package"] == "hisim.<top>"),
    "static_edges_between_packages": sum(edges_static.values()),
    "lazy_edges_between_packages": sum(edges_lazy.values()),
    "lazy_hisim_imports_total": sum(
        1 for i in modules.values() for imp in i["imports"] if imp["lazy"] and not imp["type_checking"]
    ),
    "importlib_calls": sum(len(i["importlib"]) for i in modules.values()),
    "module_sccs_static": [len(c) for c in sccs],
    "module_sccs_all": [len(c) for c in sccs_all],
    "package_sccs_static": tarjan(pkg_graph_static),
    "package_sccs_all": tarjan(pkg_graph_all),
}
(OUT / "summary.json").write_text(json.dumps(summary, indent=1))
print(json.dumps(summary, indent=1))
