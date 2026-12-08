"""Vectorised mcnoise == scalar surface_ice (itself checked against the game)."""
import os, random, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import numpy as np
import mcnoise as mn
import surface_ice as si
bad = 0
for seed in (12345, -5583943022471250075, 8112289023114088219):
    root_s = si.Xoro.from_seed(seed).fork_positional()
    root_v = mn.Xoro.from_seed(seed).fork_positional()
    assert (root_s.lo, root_s.hi) == (root_v.lo, root_v.hi)
    ns = si.Normal(root_s.from_hash("minecraft:surface"), -6, [1.0, 1.0, 1.0])
    nv = mn.Normal(root_v.from_hash("minecraft:surface"), -6, [1.0, 1.0, 1.0])
    pts = [(random.randint(-30000, 30000), random.randint(-64, 320), random.randint(-30000, 30000)) for _ in range(300)]
    X = np.array([p[0] for p in pts], float); Y = np.array([p[1] for p in pts], float); Z = np.array([p[2] for p in pts], float)
    vv = nv.value(X, Y, Z)
    for k, (x, y, z) in enumerate(pts):
        if ns.value(x, y, z) != vv[k]: bad += 1
    # positional at(): nextDouble, nextFloat
    xs = np.array([p[0] for p in pts]); ys = np.array([p[1] for p in pts]); zs = np.array([p[2] for p in pts])
    rv = root_v.at(xs, ys, zs); d1 = rv.next_double(); f2 = rv.next_float()
    for k, (x, y, z) in enumerate(pts):
        r = root_s.at(x, y, z)
        if r.next_double() != d1[k]: bad += 1
        b = r.next_long() >> 40
        if np.float32(b) * np.float32(5.9604645E-8) != f2[k]: bad += 1
ps = si._PerlinSimplex(3456, [-2, -1, 0]); pv = mn.PerlinSimplex(3456, [-2, -1, 0])
pts = [(random.uniform(-5000, 5000), random.uniform(-5000, 5000)) for _ in range(500)]
vv = pv.value(np.array([p[0] for p in pts]), np.array([p[1] for p in pts]))
for k, (x, z) in enumerate(pts):
    if ps.value(x, z) != vv[k]: bad += 1
print("ERRORS", bad)
