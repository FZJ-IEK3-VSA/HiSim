#!/usr/bin/env python3
"""List every attribute and method that post-processing (and other readers) reach through the PostProcessingDataTransfer.

Intra-function alias tracking: a variable bound from ppdt.wrapped_components elements is a 'wrapper', one bound from
.my_component is a 'component', one from ppdt.all_outputs elements is an 'output', ppdt.simulation_parameters is 'params',
ppdt itself is 'dto'. Every attribute read or method call on such a variable is one row.
Run: python dto_accesses.py <repo root>
"""
import ast, csv, sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(sys.argv[1])
OUT = Path(__file__).resolve().parent / "dto_accesses.tsv"
SCAN = ["hisim/postprocessing", "hisim/economics", "hisim/setup_rules", "hisim/simulator.py", "hisim/renovisor", "hisim/energy_system"]
DTO_NAMES = {"ppdt", "post_processing_data_transfer", "postprocessing_data_transfer", "data_transfer", "dto", "self.ppdt"}
KIND_OF_ATTR = {"wrapped_components": "wrapper-list", "all_outputs": "output-list", "simulation_parameters": "params",
                "my_component": "component", "results": "frame", "results_monthly": "frame", "results_hourly": "frame",
                "results_daily": "frame", "results_cumulative": "frame"}
ELEMENT_OF = {"wrapper-list": "wrapper", "output-list": "output"}
WRAPPER_ATTRS = {"my_component": "component", "component_outputs": "output-list", "component_inputs": "input-list"}
COMPONENT_ATTRS_LIST = {"outputs": "output-list", "inputs": "input-list"}

rows = []

def dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None

class FunctionScan(ast.NodeVisitor):
    def __init__(self, path, params_kinds):
        self.path = path
        self.kinds = dict(params_kinds)   # name -> kind
    def kind_of(self, node):
        name = dotted(node)
        if name is None:
            if isinstance(node, ast.Subscript):
                k = self.kind_of(node.value)
                return ELEMENT_OF.get(k)
            if isinstance(node, ast.Call):
                return None
            return None
        if name in self.kinds:
            return self.kinds[name]
        if name in DTO_NAMES:
            return "dto"
        if isinstance(node, ast.Attribute):
            base_kind = self.kind_of(node.value)
            if base_kind == "dto":
                return KIND_OF_ATTR.get(node.attr, "dto-attr")
            if base_kind == "wrapper":
                return WRAPPER_ATTRS.get(node.attr, "wrapper-attr")
            if base_kind == "component":
                return COMPONENT_ATTRS_LIST.get(node.attr, "component-attr")
            if base_kind == "params":
                return "params-attr"
        return None
    def bind(self, target, kind):
        if kind and isinstance(target, ast.Name):
            self.kinds[target.id] = kind
        elif kind and isinstance(target, ast.Tuple):
            pass
    def visit_For(self, node):
        k = self.kind_of(node.iter)
        if k in ELEMENT_OF:
            self.bind(node.target, ELEMENT_OF[k])
        elif k == "input-list":
            self.bind(node.target, "input")
        self.generic_visit(node)
    def visit_comprehension(self, node):
        k = self.kind_of(node.iter)
        if k in ELEMENT_OF:
            self.bind(node.target, ELEMENT_OF[k])
        self.generic_visit(node)
    def visit_Assign(self, node):
        k = self.kind_of(node.value)
        if k in ("dto", "wrapper", "component", "output", "params", "wrapper-list", "output-list", "frame"):
            for t in node.targets:
                self.bind(t, k)
        self.generic_visit(node)
    def visit_AnnAssign(self, node):
        if node.value is not None:
            k = self.kind_of(node.value)
            if k:
                self.bind(node.target, k)
        self.generic_visit(node)
    def visit_Attribute(self, node):
        base_kind = self.kind_of(node.value)
        if base_kind in ("dto", "wrapper", "component", "output", "params", "input"):
            rows.append({"file": str(self.path), "line": node.lineno, "object": base_kind, "attribute": node.attr,
                         "call": False, "expr": ast.unparse(node)[:90]})
        self.generic_visit(node)
    def visit_Call(self, node):
        if isinstance(node.func, ast.Attribute):
            base_kind = self.kind_of(node.func.value)
            if base_kind in ("dto", "wrapper", "component", "output", "params", "input"):
                rows.append({"file": str(self.path), "line": node.lineno, "object": base_kind, "attribute": node.func.attr,
                             "call": True, "expr": ast.unparse(node)[:90]})
                for a in node.args:
                    self.visit(a)
                for kw in node.keywords:
                    self.visit(kw.value)
                self.visit(node.func.value)
                return
        if isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2:
            k = self.kind_of(node.args[0])
            if k in ("component", "wrapper", "output"):
                rows.append({"file": str(self.path), "line": node.lineno, "object": k, "attribute": f"getattr({ast.unparse(node.args[1])})",
                             "call": False, "expr": ast.unparse(node)[:90]})
        if isinstance(node.func, ast.Name) and node.func.id == "isinstance" and len(node.args) == 2:
            k = self.kind_of(node.args[0])
            if k in ("component", "wrapper", "output"):
                rows.append({"file": str(self.path), "line": node.lineno, "object": k, "attribute": f"isinstance({ast.unparse(node.args[1])})",
                             "call": True, "expr": ast.unparse(node)[:90]})
        self.generic_visit(node)

def scan_file(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            kinds = {}
            for arg in node.args.args + node.args.kwonlyargs:
                ann = ast.unparse(arg.annotation) if arg.annotation else ""
                if "PostProcessingDataTransfer" in ann or arg.arg in DTO_NAMES:
                    kinds[arg.arg] = "dto"
                elif "ComponentWrapper" in ann and "List" not in ann and "list" not in ann:
                    kinds[arg.arg] = "wrapper"
                elif ann.endswith("ComponentWrapper]"):
                    kinds[arg.arg] = "wrapper-list"
                elif ann.endswith("ComponentOutput]"):
                    kinds[arg.arg] = "output-list"
                elif ann == "ComponentOutput" or ann == "cp.ComponentOutput":
                    kinds[arg.arg] = "output"
                elif ann in ("Component", "cp.Component", "component.Component"):
                    kinds[arg.arg] = "component"
                elif ann == "SimulationParameters":
                    kinds[arg.arg] = "params"
                elif arg.arg == "wrapped_components":
                    kinds[arg.arg] = "wrapper-list"
                elif arg.arg in ("component", "my_component") and arg.arg != "self":
                    kinds[arg.arg] = "component"
                elif arg.arg == "all_outputs":
                    kinds[arg.arg] = "output-list"
                elif arg.arg == "wrapper" or arg.arg == "wrapped_component":
                    kinds[arg.arg] = "wrapper"
            FunctionScan(path.relative_to(ROOT), kinds).visit(node)

for entry in SCAN:
    p = ROOT / entry
    files = [p] if p.is_file() else sorted(p.rglob("*.py"))
    for f in files:
        scan_file(f)

# dedupe identical (file,line,object,attribute)
seen = set(); unique = []
for r in rows:
    key = (r["file"], r["line"], r["object"], r["attribute"])
    if key in seen: continue
    seen.add(key); unique.append(r)
unique.sort(key=lambda r: (r["file"], r["line"]))
with open(OUT, "w") as f:
    w = csv.DictWriter(f, fieldnames=["file", "line", "object", "attribute", "call", "expr"], delimiter="\t")
    w.writeheader(); w.writerows(unique)
print("access sites:", len(unique))
by_obj = Counter(r["object"] for r in unique)
print("by object:", dict(by_obj))
for obj in ("component", "wrapper", "output", "params", "dto"):
    c = Counter((r["attribute"], r["call"]) for r in unique if r["object"] == obj)
    print(f"\n## {obj}: {sum(c.values())} sites, {len(c)} distinct attributes")
    for (attr, call), n in c.most_common(40):
        files = sorted({Path(r['file']).name for r in unique if r['object'] == obj and r['attribute'] == attr})
        print(f"  {n:3d} {attr}{'()' if call else ''}  <- {', '.join(files)[:110]}")
print("\nfiles:", Counter(r["file"] for r in unique).most_common(15))
