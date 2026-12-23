"""tools/biometree/mktree.py — (19/12) the game's climate tree as a cubiomes BiomeTree table.

Cloud-side tool (not used by SSA). 26.3+ trees have 19 children per node and 26.4 changed
Parameter.distance (half-open: v - max + 1 above max), so the tables are built from the
game's own RTree instead of cubiomes-viewer's:

    javac -cp <server classpath> TreeDump.java TreeQuery.java
    java -cp .:<server classpath> TreeDump tree26.4.txt          # P points + N/L nodes
    python3 mktree.py tree26.4.txt btree264 ../../cubiomes_src/tables/btree264.h halfopen
    java -cp .:<server classpath> TreeQuery points.txt game.txt   # the game's answers (lastResult)

Layout: order = the most children of a node; every node has `order` slots (real children
first, then padding nodes: box (1e9, 1e9), a padding leaf has byte 7 0xFE); a leaf above
the bottom depth goes down a chain (itself as first child); the root box is (0, 0) as in
the cubiomes tables. `halfopen`: every maximum - 1 (26.4+).
Biome ids: cubiomes' biome2str (the built libcubiomes)."""
import sys, re
src, name, out = sys.argv[1], sys.argv[2], sys.argv[3]
HALFOPEN = len(sys.argv) > 4 and sys.argv[4] == 'halfopen'   # 26.4: Parameter.distance = v - max + 1 above max
BIO = {}
import ctypes, os
_R = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_L = ctypes.CDLL(os.path.join(_R, "libcubiomes.dll" if os.name == "nt" else "libcubiomes.so"))
_L.biome2str.restype = ctypes.c_char_p
_L.biome2str.argtypes = [ctypes.c_int, ctypes.c_int]
for _i in range(256):
    _n = _L.biome2str(1000, _i)          # mc above every version: the newest names
    if _n:
        BIO.setdefault(_n.decode(), _i)
ALIAS = {'snowy_plains': 'snowy_tundra'}
class N:
    __slots__ = ('leaf', 'box', 'kids', 'bio')
nodes = []
stack = []
root = None
for l in open(src):
    if l[0] not in 'NL': continue
    t = l.split()
    d = int(t[1]); box = [tuple(int(v) for v in t[2 + k].split(',')) for k in range(7)]
    if HALFOPEN: box = [(lo, hi - 1) for lo, hi in box]
    n = N(); n.box = box[:6]; n.kids = []; n.leaf = t[0] == 'L'
    if n.leaf:
        b = l.strip().rsplit('minecraft:', 1)[1].rstrip(']')
        if b not in BIO: b = ALIAS.get(b, b)
        if b not in BIO: raise SystemExit('unknown biome ' + b)
        n.bio = BIO[b]
        assert box[6] in ((0, 0), (0, -1))
    while stack and stack[-1][0] >= d: stack.pop()
    if stack: stack[-1][1].kids.append(n)
    else: root = n
    if not n.leaf: stack.append((d, n))
def depth(n): return 0 if n.leaf else 1 + max(depth(k) for k in n.kids)
D = depth(root); O = max(len(n.kids) for n in [root] + [k for k in []]) 
def maxk(n): return 0 if n.leaf else max([len(n.kids)] + [maxk(k) for k in n.kids])
O = maxk(root)
size = [0] * (D + 1); size[D] = 1
for d in range(D - 1, -1, -1): size[d] = 1 + O * size[d + 1]
steps = [size[d + 1] for d in range(D)] + [0]
DUMMY = (1000000000, 1000000000)
params = {}
def pidx(r):
    if r not in params: params[r] = None
    return r
arr = {}
def place(n, idx, d):
    # n None = dummy
    if d == D:
        if n is None:
            arr[idx] = ('D', [DUMMY] * 6)
        else:
            while not n.leaf: raise SystemExit('leaf depth')
            arr[idx] = ('L', n.box, n.bio)
        return
    if n is not None and n.leaf:      # a leaf above the bottom: wrap it
        arr[idx] = ('I', n.box, idx + 1)
        place(n, idx + 1, d + 1) if d + 1 == D else place(n, idx + 1, d + 1)
        for i in range(1, O): place(None, idx + 1 + i * steps[d], d + 1)
        return
    box = [DUMMY] * 6 if n is None else n.box
    arr[idx] = ('I', box, idx + 1)
    kids = [] if n is None else n.kids
    for i in range(O):
        place(kids[i] if i < len(kids) else None, idx + 1 + i * steps[d], d + 1)
# wrapping a leaf at depth < D: the leaf itself goes down the chain
def place2(n, idx, d):
    if d == D:
        arr[idx] = ('D', [DUMMY] * 6) if n is None else ('L', n.box, n.bio); return
    if n is not None and n.leaf:
        arr[idx] = ('I', n.box, idx + 1)
        place2(n, idx + 1, d + 1)
        for i in range(1, O): place2(None, idx + 1 + i * steps[d], d + 1)
        return
    arr[idx] = ('I', [DUMMY] * 6 if n is None else n.box, idx + 1)
    kids = [] if n is None else n.kids
    for i in range(O): place2(kids[i] if i < len(kids) else None, idx + 1 + i * steps[d], d + 1)
# root: only its real children (the search stops at the array end)
arr[0] = ('I', [(0, 0)] * 6, 1)   # the root: (0, 0) like the cubiomes tables (its box is only read as the dat start, alt 0)
for i, k in enumerate(root.kids): place2(k, 1 + i * steps[0], 1)
L = 1 + len(root.kids) * steps[0]
assert L == len(arr) and max(arr) == L - 1, (L, len(arr))
assert L < 0xFF00
rngs = sorted({r for v in arr.values() for r in v[1]})
assert len(rngs) <= 256, len(rngs)
ri = {r: i for i, r in enumerate(rngs)}
def enc(v):
    x = 0
    for k in range(6): x |= ri[v[1][k]] << (8 * k)
    if v[0] == 'L': x |= v[2] << 48 | 0xFF << 56
    elif v[0] == 'I': x |= v[2] << 48
    else: x |= 0xFE << 56          # a dummy leaf: never the nearest, not a leaf for leaf_boxes
    return x
with open(out, 'w') as f:
    f.write('#include <inttypes.h>\n\n')
    f.write(f'enum {{ {name}_order = {O} }};\n\n')
    f.write(f'static const uint32_t {name}_steps[] = {{ {", ".join(map(str, steps))} }};\n\n')
    f.write(f'static const int32_t {name}_param[][2] =\n{{\n')
    for i in range(0, len(rngs), 4):
        f.write('    ' + ','.join('{%6d,%6d}' % r for r in rngs[i:i+4]) + ', // %02X-%02X\n' % (i, min(i+3, len(rngs)-1)))
    f.write('};\n\n')
    f.write(f'static const uint64_t {name}_nodes[] =\n{{\n')
    vals = [enc(arr[i]) for i in range(L)]
    for i in range(0, L, 4):
        f.write('    ' + ','.join('0x%016X' % v for v in vals[i:i+4]) + ',\n')
    f.write('};\n')
print(name, 'order', O, 'depth', D, 'steps', steps, 'nodes', L, 'ranges', len(rngs))
