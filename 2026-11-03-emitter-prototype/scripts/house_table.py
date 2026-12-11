"""The cases: house, heating load, emitter, its rating Q_n, design flow, load ratio and the derived curve's design-day supply."""
import math

LOADS_W = {"02.001": 16269.9, "02.002": 6030.21, "02.003": 3596.19, "06.001": 11790.12, "06.002": 5804.5, "06.003": 3785.6,
           "12.001": 4475.1}
YEARS = {"02": "1860-1918", "06": "1969-1978", "12": "2016-"}
LEVEL = {"001": "existing", "002": "usual refurb.", "003": "advanced refurb."}
DESIGN = {"r70": (70.0, 55.0, 1.3, "radiator 70/55"), "r70o": (70.0, 55.0, 1.3, "radiator 70/55, sized for .001"),
          "r55": (55.0, 45.0, 1.2, "LT radiator 55/45"), "f35": (35.0, 28.0, 1.1, "floor 35/28")}
CP = 4180.0


def row(house: str, emitter: str) -> str:
    """Return a markdown row."""
    t_s, t_r, n, label = DESIGN[emitter]
    q_n = LOADS_W[house[:2] + ".001"] if emitter == "r70o" else LOADS_W[house]
    load = LOADS_W[house]
    ratio = load / q_n
    flow = q_n / (CP * (t_s - t_r))
    supply = 20 + ratio ** (1 / n) * (t_s - 20)
    return (f"| {house} | {YEARS[house[:2]]}, {LEVEL[house[3:]]} | {load:.0f} | {load / 121.2:.0f} | {emitter} ({label}) | {q_n:.0f} | "
            f"{flow:.3f} | {ratio:.2f} | {supply:.1f} |")


print("| house | class | heating load W | W/m2 | emitter | Q_n W | design flow kg/s | load / Q_n | design-day supply degC |")
print("|---|---|---|---|---|---|---|---|---|")
for h, e in [("02.002", "r70o"), ("02.003", "r70o"), ("06.002", "r70o"), ("06.003", "r70o"),
             ("02.002", "r55"), ("02.003", "r55"), ("06.002", "r55"), ("06.003", "r55"),
             ("02.002", "f35"), ("02.003", "f35"), ("06.002", "f35"), ("06.003", "f35"),
             ("02.001", "r70"), ("06.001", "r70"), ("12.001", "f35")]:
    print(row(h, e))
