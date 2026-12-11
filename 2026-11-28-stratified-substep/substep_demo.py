"""The worked step of spec 4.3 at 900 s: one explicit step vs n sub-steps vs exact plug flow."""
c, M, m, Ts, dt = 4180.0, 49.6, 0.369, 63.0, 900.0
T0 = [20, 20, 50, 55, 58]  # bottom..top; coil enters layer 5 (idx 4), leaves layer 3 (idx 2)

def step(T, h):
    T = list(T)
    new = list(T)
    new[4] = T[4] + m * h * (Ts - T[4]) / M
    new[3] = T[3] + m * h * (T[4] - T[3]) / M
    new[2] = T[2] + m * h * (T[3] - T[2]) / M
    return new, m * c * (Ts - T[2]) * h  # tank-side heat = what the generator books

for n in (1, 7, 70, 700):
    T, q, rets = T0, 0.0, []
    for _ in range(n):
        rets.append(T[2]); T, dq = step(T, dt / n); q += dq
    print(f"n={n:4d} Co/substep={m*dt/n/M:5.2f} layers={[round(x,1) for x in T]} heat={q/3.6e6:.2f} kWh mean return={sum(rets)/n:.1f}")
cap = sum((Ts - t) * M * c for t in T0[2:]) / 3.6e6
print(f"most the upper three layers can take up to 63 C: {cap:.2f} kWh; generator at its 7.78 kW cap for 900 s: {7780*900/3.6e6:.2f} kWh; time to fill at 7.78 kW: {cap*3.6e6/7780:.0f} s")
