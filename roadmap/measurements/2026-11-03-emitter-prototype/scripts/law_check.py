"""Check the EN 442 emitter law solver of the prototype: design point, part load, a brute-force reference, cost per call."""
import math
import timeit

import numpy as np
from scipy.optimize import brentq

CP = 4180.0


class Law:
    """The prototype's law, copied: Q = K dT_lm^n, Newton on ln u, u the number of transfer units."""

    def __init__(self, q_n, t_s, t_r, n):
        self.n = n
        self.lmtd_d = ((t_s - 20) - (t_r - 20)) / math.log((t_s - 20) / (t_r - 20))
        self.k = q_n / self.lmtd_d**n
        self.m_d = q_n / (CP * (t_s - t_r))
        self.iters = 0

    def solve(self, t_sup, m, t_room):
        n = self.n
        c = m * CP
        theta = t_sup - t_room
        log_r = math.log(self.k * theta ** (n - 1) / c)
        u = math.exp(log_r)
        for _ in range(20):
            self.iters += 1
            e = math.exp(-u)
            ome = -math.expm1(-u)
            f = n * math.log(u) + (1 - n) * math.log(ome) - log_r
            df = n + (1 - n) * u * e / ome
            step = f / df
            u *= math.exp(-max(-2, min(2, step)))
            if abs(step) < 1e-10:
                break
        q = c * theta * (-math.expm1(-u))
        return t_sup - q / c, q


def reference(law, t_sup, m, t_room):
    """Brute force: bracket the number of transfer units u in m c a (1 - e^-u) = K (a (1 - e^-u) / u)^n, a = T_sup - T_room."""
    a = t_sup - t_room

    def g(u):
        eff = -math.expm1(-u)
        return m * CP * a * eff - law.k * (a * eff / u) ** law.n
    u = brentq(g, 1e-9, 700.0, xtol=1e-14, rtol=1e-14)
    q = m * CP * a * (-math.expm1(-u))
    return t_sup - q / (m * CP), q


for name, q_n, ts, tr, n in [("radiator 70/55", 16270, 70, 55, 1.3), ("LT radiator 55/45", 6030, 55, 45, 1.2), ("floor 35/28", 4475, 35, 28, 1.1)]:
    law = Law(q_n, ts, tr, n)
    print(name, "design:", [round(x, 3) for x in law.solve(ts, law.m_d, 20)], "Q_n", q_n, "lmtd_d", round(law.lmtd_d, 2))
    worst = 0.0
    for t_sup in np.linspace(20.5, ts + 10, 25):
        for frac in (0.01, 0.05, 0.2, 0.5, 1.0, 2.0):
            for t_room in (15.0, 20.0, 22.0):
                if t_sup <= t_room + 0.05:
                    continue
                a = law.solve(t_sup, law.m_d * frac, t_room)
                b = reference(law, t_sup, law.m_d * frac, t_room)
                worst = max(worst, abs(a[1] - b[1]) / max(b[1], 1e-9))
    law.iters = 0
    calls = 0
    for t_sup in np.linspace(21, ts + 5, 50):
        for frac in (0.01, 0.1, 0.5, 1.0):
            law.solve(t_sup, law.m_d * frac, 20.0)
            calls += 1
    print("  max rel. error vs brentq:", f"{worst:.2e}", " mean Newton iterations:", round(law.iters / calls, 2))
    t = timeit.timeit(lambda: law.solve(20 + 0.6 * (ts - 20), law.m_d * 0.3, 20.0), number=200000) / 200000
    print(f"  cost per call: {t*1e6:.2f} us")

# owner's example: radiators 70/55 for 16 kW, house 6 kW on the design day
law = Law(16000, 70, 55, 1.3)
t_curve = 20 + (6 / 16) ** (1 / 1.3) * 50
print("example curve supply", round(t_curve, 2), "law at design flow gives", round(law.solve(t_curve, law.m_d, 20)[1]), "W for a 6000 W need")
