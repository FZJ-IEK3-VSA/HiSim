# Iteration trace (diagnostic): from step trace_from on, write every pass's changed outputs to work/trace.txt.
from hisim import component as _cp
_orig_close = _cp.SingleTimeStepValues.is_close_enough_to_previous
_trace = {"step": None, "pass": 0, "fh": open(work / "results" / "trace.txt", "w", encoding="utf-8")}
_all_outputs = sim.all_outputs


def _close(self, previous):
    r = _orig_close(self, previous)
    step = state["step"]
    if step is not None and trace_from <= step <= int(__import__("os").environ.get("TRACE_TO_STEP", "10**9").replace("10**9","1000000000")):
        if _trace["step"] != step:
            _trace["step"] = step
            _trace["pass"] = 0
        _trace["pass"] += 1
        diff = " | ".join(f"{_all_outputs[i].get_pretty_name()} {previous.values[i]:.15g} -> {self.values[i]:.15g}"
                          for i in range(len(self.values)) if abs(previous.values[i] - self.values[i]) > 1e-4)
        _trace["fh"].write(f"STEP {step} PASS {_trace['pass']} converged={r}\n{diff}\n")
        _trace["fh"].flush()
    return r


_cp.SingleTimeStepValues.is_close_enough_to_previous = _close
