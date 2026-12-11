"""Seasonal effect of the Roccatello et al. (2023) defrost regression (DOF in %, RH in %) on DWD TRY weather
versus the same regression at the EN 14511 test humidity (RH interpolated A-7 75 %, A2 84 %, A7 87 %).
Heat-weighted by (15 - T) over hours below 15 degC. Usage: python roccatello_try.py <data_processed dir>"""
import glob, os, sys
import numpy as np, pandas as pd
C = dict(a=15.05, b=-0.2543, c=0.01351, d=-0.007022, e=0.4319, f=-0.005945, g=0.03681)

def dof(t, rh):
    t = np.asarray(t, float); rh = np.asarray(rh, float)
    tt = np.maximum(t, -4.0)
    v = C["a"] + C["b"]*rh + C["c"]*tt + C["d"]*rh*tt + C["e"]*tt**2 + C["f"]*rh*tt**2 + C["g"]*tt**3
    return np.where((rh < 70) | (t > 3), 0.0, v) / 100.0

for tt, rh in ((2, 84), (-7, 75), (0, 90), (-2, 95), (2, 70), (5, 95)):
    print(f"T {tt:+d} RH {rh}: COP x{1+dof(tt, rh):.3f}")
print("region: seasonal COP multiplier at weather RH / at test RH (heat-weighted), and the ratio")
for path in sorted(glob.glob(os.path.join(sys.argv[1], "*.dat"))):
    lines = open(path, encoding="latin-1").readlines()
    start = next(i for i, l in enumerate(lines) if l.split()[:3] == ["RW", "HW", "MM"])
    df = pd.read_csv(path, sep=r"\s+", skiprows=start, encoding="latin-1")
    df = df[pd.to_numeric(df["t"], errors="coerce").notna()].astype(float)
    h = df[df.t < 15]; w = (15 - h.t).to_numpy()
    rh_test = np.interp(h.t, [-7, 2, 7], [75, 84, 87])
    m_w = np.sum(w*(1+dof(h.t, h.RF)))/w.sum(); m_t = np.sum(w*(1+dof(h.t, rh_test)))/w.sum()
    print(f"  {lines[0].split(':',1)[1].strip()[:20]:20s} weather {m_w:.4f}  test {m_t:.4f}  ratio {m_w/m_t:.4f}")
