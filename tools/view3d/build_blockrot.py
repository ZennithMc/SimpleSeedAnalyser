"""(27/11) loot_tables/blockrot.json.gz from RotDump.java's output: per block state its rotations (clockwise 90,
180, counter-clockwise 90), mirrors (left_right, front_back) — only the states they change — and the faces it is
sturdy on (Direction order down, up, north, south, west, east; bit mask, only when not 0).
    javac -cp <server classpath> RotDump.java && java -cp <server classpath>:. RotDump rot.tsv
    python3 build_blockrot.py rot.tsv loot_tables/blockrot.json.gz"""
import gzip, json, sys

rot, sturdy = {}, {}
for line in open(sys.argv[1], encoding="utf-8"):
    f = line.rstrip("\n").split("\t")
    if len(f) != 7:
        continue
    s, t = f[0], f[1:6]
    if any(x != s for x in t):
        rot[s] = t
    m = int(f[6])
    if m:
        sturdy[s] = m
with gzip.open(sys.argv[2], "wt", encoding="utf-8") as g:
    json.dump({"rot": rot, "sturdy": sturdy}, g, separators=(",", ":"))
print(len(rot), "rotated states,", len(sturdy), "sturdy")
