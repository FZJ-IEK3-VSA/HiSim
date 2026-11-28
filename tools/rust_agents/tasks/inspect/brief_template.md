# Task: inspect the step code of `{class_path}` before it is converted to Rust, and report what you find

You are inspecting one component of HiSim, a household energy simulator, before its step is converted to Rust. The
Rust twin will be accepted when it gives exactly Python's results, so whatever is wrong or ambiguous in the Python step
is copied into the twin. Your job is to find it first. **You change nothing**: the repository at `/workspace` is
read-only for you, `/workspace/rust/` included. You may run Python and simulations, writing only under `/tmp`.

Your one output is the file **`/logs/findings.json`** (format below). A gate checks its form; a person and Opus read its
content and turn each finding into a bead.

## What to read

1. **`/task/mechanical.md`** (and `/task/mechanical.json`): what a script already found from {days} January days of
   {setups}. The step code: every function a step of the component runs, or can reach through `self` calls,
   with the lines and branches the run did not reach. The replay of the component's trace in recorded and shuffled
   order (a disagreeing call means state outside save and restore). Static checks, each a list of source lines.
   These are leads, not findings: decide for each whether it matters and say why.
2. The step code itself, function by function, starting at `{class_name}.i_simulate`, `i_save_state` and
   `i_restore_state` in `{class_file}`. Also read the class's `__init__`, `i_prepare_simulation`, its state class and
   its configuration: what they set is what the step reads.
3. `/workspace/system_docs/component_design_principles.md` and `/workspace/system_docs/modelling_guide.md`: the rules
   the "role" and "physics" items refer to.

## The checklist

Check every item. For each, write in `checked` what you looked at and what you found, even when it is nothing.

| Item | What to check |
|---|---|
| `state` | Everything a step reads from one call to the next is saved and restored. Every cache or memo is a pure function of its complete key: a key that leaves out something the cached value depends on makes the answer depend on which call came first. State set outside the state record. |
| `arithmetic` | No CPU-dependent call where a portable one is meant (numpy's `exp`, `log`, `power` on scalars differ from the C library in the last bit). Exact `==` on floats only where the value is exact by construction. `round(x, n)`, `int()` and NaN handling deliberate. A value whose type changes between steps (an int at the start, floats later). |
| `ports` | Inputs read only through ports (`stsv.get_input_value`), never from the step values directly. The branch for an unconnected optional input deliberate. Which outputs a call leaves unset, and why. |
| `role` | The component keeps to its kind (data source, physics, L1 or L2 controller, meter) and decides nothing its controller decides. |
| `physics` | Energy ports declared and balanced. Signs and units stated. Every parameter has a source. A limit is clamped or refused, never silently passed (a temperature or a state of charge that leaves its physical range). |
| `structure` | Step code apart from KPI, cost and report code. Dead branches. Logic duplicated with another component. Docstrings that say something the code does not do. |
| `determinism` | Unseeded randomness, wall-clock time, iteration over sets or other unordered containers that changes results. |
| `tests` | Which configurations and branches no real run reaches (the mechanical table): what a test harness must add so that a twin is checked there. |

## Blocking or not

A finding is **blocking** if a twin converted from the code as it is could not be judged right or wrong. Only these
four make a finding blocking; name the one that applies:

- `state_outside_save_restore`: something a step reads is neither saved and restored nor rebuilt every call;
- `history_dependence`: a result depends on which call came first, in a way the component does not declare (a cache
  whose key omits something the answer depends on, when calls differ in it);
- `nondeterminism`: unseeded randomness, time, unordered iteration that changes results;
- `platform_arithmetic`: a result that depends on the CPU or the library in a way a tolerance of 1e-9 relative does
  not absorb.

A finding is blocking only if a **valid configuration** reaches it: a run built from a configuration HiSim accepts, without
changing a class constant or setting an internal attribute by hand. Name that configuration in the `consequence`.
If you can trigger it only by editing a constant or an object's private field, it is a latent trap: non-blocking.

Everything else is **non-blocking**: design, naming, structure, latent traps, physics defects the twin would copy
faithfully, test gaps.

## The report

`/logs/findings.json`:

```json
{{
  "class": "{class_path}",
  "checked": {{
    "state": "what you checked, and what you found or that you found nothing",
    "arithmetic": "...", "ports": "...", "role": "...", "physics": "...", "structure": "...",
    "determinism": "...", "tests": "..."
  }},
  "findings": [
    {{
      "item": "state",
      "title": "One sentence stating the defect",
      "file": "hisim/components/....py",
      "line": 123,
      "consequence": "What goes wrong, for whom, in which runs; a finding without a consequence is dropped",
      "class": "blocking",
      "blocking_criterion": "history_dependence",
      "proposed_fix": "What to change",
      "changes_results": false
    }}
  ]
}}
```

`file` is a path under `/workspace` without that prefix, `line` a line of it. `class` is `blocking` or
`non-blocking`; `blocking_criterion` is required for a blocking finding and must be one of the four. `changes_results`
says whether the proposed fix would change any simulation result. Write findings only for what you have checked in
the code; where you ran something to confirm a finding, say what in its `consequence`.

## How the gate checks it

The JSON parses; every checklist item has a non-empty entry in `checked`; every finding has every field, a `file` that
exists and a `line` inside it, an `item` from the checklist, a valid `class`, and for a blocking finding a valid
`blocking_criterion`; nothing in `/workspace` was changed. Finish with a short summary of the findings in your last
message.
