"""(27/11) Feature by feature: SSA's decoration vs a server's (decoagent ",features" log), chunk by chunk in the
server's order — prints, per chunk, the first feature where the position or the random's state parts.
    python3 featcmp.py <server log> <chunks.json> <mc> <label> [N] [MARGIN]
(SSA side in Python: SSA_W3_NOVM=1 is set here; STRUCT_JAR=<jar> adds the structures.)"""
import os, re, sys, json
os.environ["SSA_W3_NOVM"] = "1"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import world3d as w3, deco
from deco_core import unwrap, tname

logp, spec, mc, label = sys.argv[1], json.load(open(sys.argv[2])), int(sys.argv[3]), sys.argv[4]
N = int(sys.argv[5]) if len(sys.argv) > 5 else 4
M = int(sys.argv[6]) if len(sys.argv) > 6 else 2
cx0, cz0 = spec["biomes"][label]


def snake(n):
    n = n[:-7] if n.endswith("Feature") else n
    return re.sub(r"(?<!^)([A-Z])", r"_\1", n).lower()


# the server: per chunk, [(feature, x, y, z, state, result)]
srv, order, cur, stack = {}, [], None, []
for line in open(logp):
    f = line.split()
    if not f:
        continue
    if f[0] == "E":
        a, b = line.split("[", 1)[1].split("]", 1)[0].split(",")
        cur = (int(a), int(b))
        if cur in srv:
            cur = None                   # decorated again? keep the first
            continue
        srv[cur] = []
        order.append(cur)
    elif f[0] == "X":
        cur = None
    elif f[0] == "F" and cur is not None and f[1] in ("Reference", "Direct"):
        stack.append([None] * 6)         # (03/12) 26.3: a holder's wrapper (no draw): not compared
    elif f[0] == "F" and cur is not None:
        nums = re.findall(r"-?\d+", line.split(None, 2)[2].rsplit(None, 1)[0])
        e = [snake(f[1]), int(nums[-3]), int(nums[-2]), int(nums[-1]), f[-1], None]
        srv[cur].append(e)
        stack.append(e)
    elif f[0] == "R" and cur is not None and stack:
        stack.pop()[5] = int(f[1])

W = w3.World3D(spec["seed"], mc)
D = deco.Decorator(W)
if os.environ.get("STRUCT_JAR"):
    import struct3d
    W.structures = D.structures = struct3d.StructWorld(spec["seed"], mc, os.environ["STRUCT_JAR"])
mine, mstack = {}, []
orig = D.place_configured


def hook(lv, rnd, ref, pos):
    cf = D.configured(ref)
    nm = tname(unwrap(cf)).split(":")[-1] if cf is not None else str(ref)
    st = f"{getattr(rnd, 'lo', 0):x}:{getattr(rnd, 'hi', 0):x}" if hasattr(rnd, "lo") else type(rnd).__name__
    e = [nm, int(pos[0]), int(pos[1]), int(pos[2]), st, None]
    mine.setdefault(lv.center, []).append(e)
    r = orig(lv, rnd, ref, pos)
    e[5] = 1 if r else 0
    e.append(TOP[0])                     # (22/12) the placed feature it comes from
    return r


TOP = [None]
orig_p = D.place_placed


def hook_p(lv, rnd, ref, pos, top=None):
    if top is not None:
        TOP[0] = top
    return orig_p(lv, rnd, ref, pos, top)


D.place_configured = hook
D.place_placed = hook_p
lv = D.level(cx0 - 1 - M, cz0 - 1 - M, N + 2 * M + 2, N + 2 * M + 2)
for cx in range(cx0 - 1 - M, cx0 + N + 1 + M):
    for cz in range(cz0 - 1 - M, cz0 + N + 1 + M):
        lv.add(cx, cz, W.chunk(cx, cz, freeze=False).blocks.copy())
allw = {(cx, cz) for cx in range(cx0 - M, cx0 + N + M) for cz in range(cz0 - M, cz0 + N + M)}
todo = [c for c in order if c in allw]
bad = 0
for c in todo:
    D.decorate(lv, *c)
    a, b = srv.get(c, []), mine.get(c, [])
    # (22/12) a feature whose code loops back to its first instruction (spike, sulfur spikes…) is logged once per turn
    q = []
    for e in a:
        if q and q[-1][5] is None and q[-1][0] == e[0] and q[-1][4] == e[4]:
            q[-1][5] = e[5]
        else:
            q.append(list(e))
    a = q
    k = 0
    while k < min(len(a), len(b)) and a[k][1:5] == b[k][1:5] and a[k][5] == b[k][5]:
        k += 1
    inside = cx0 <= c[0] < cx0 + N and cz0 <= c[1] < cz0 + N
    if k == len(a) == len(b):
        print(c, "same", len(a), "features", "" if inside else "(margin)")
        continue
    bad += 1
    print(c, f"part at #{k} of {len(a)} / {len(b)}", "" if inside else "(margin)")
    for j in range(max(0, k - 2), min(k + int(os.environ.get("CTX", "3")), max(len(a), len(b)))):
        print("   server", a[j] if j < len(a) else "-")
        print("   ssa   ", b[j] if j < len(b) else "-")
print("chunks parting:", bad, "of", len(todo))
