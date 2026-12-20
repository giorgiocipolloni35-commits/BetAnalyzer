"""Il livello di gialli della stagione in corso (prima metà) dice qualcosa sulla seconda metà,
rispetto alla stagione prima? Quanto conviene fidarsi della stagione in corso?"""
import sys, math
from collections import defaultdict
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fd_load import CSV_DIR, WORK_DIR
import fd_load
rows = fd_load.load(CSV_DIR)
by = defaultdict(list)
for r in rows:
    by[(r["div"], r["season"])].append(r)
pairs = []
for (div, s), ms in by.items():
    prev = by.get((div, s - 1))
    if not prev or len(ms) < 150:
        continue
    ms.sort(key=lambda r: r["date"])
    h = len(ms) // 2
    rp = sum(r["hy"] + r["ay"] for r in prev) / len(prev)
    r1 = sum(r["hy"] + r["ay"] for r in ms[:h]) / h
    r2 = sum(r["hy"] + r["ay"] for r in ms[h:]) / (len(ms) - h)
    pairs.append((div, s, rp, r1, r2, h))
print("stagioni:", len(pairs))
# Previsione del livello della seconda metà: stagione prima, prima metà, miscela con peso w
for w in (0, 0.25, 0.5, 0.75, 1.0):
    err = sum((math.log((w * r1 + (1 - w) * rp) / r2)) ** 2 for _, _, rp, r1, r2, _ in pairs) / len(pairs)
    print(f"  peso alla stagione in corso {w:.2f}: errore medio {math.sqrt(err) * 100:.1f}%")
# Dopo poche giornate (circa 8 = 80 partite in un campionato da 20)
pairs2 = []
for (div, s), ms in by.items():
    prev = by.get((div, s - 1))
    if not prev or len(ms) < 150:
        continue
    ms.sort(key=lambda r: r["date"])
    rp = sum(r["hy"] + r["ay"] for r in prev) / len(prev)
    r1 = sum(r["hy"] + r["ay"] for r in ms[:80]) / 80
    r2 = sum(r["hy"] + r["ay"] for r in ms[80:]) / (len(ms) - 80)
    pairs2.append((rp, r1, r2))
print("dopo 80 partite:")
for w in (0, 0.25, 0.5, 0.75, 1.0):
    err = sum((math.log((w * r1 + (1 - w) * rp) / r2)) ** 2 for rp, r1, r2 in pairs2) / len(pairs2)
    print(f"  peso alla stagione in corso {w:.2f}: errore medio {math.sqrt(err) * 100:.1f}%")
print("\nStagione in corso (2026-27) contro la scorsa:")
for div in ["I1", "E0", "SP1", "D1", "F1"]:
    cur, prev = by.get((div, 2026)), by.get((div, 2025))
    if cur and prev:
        a = sum(r["hy"] + r["ay"] for r in cur) / len(cur); b = sum(r["hy"] + r["ay"] for r in prev) / len(prev)
        print(f"  {div}: {len(cur)} partite, {a:.2f} a partita contro {b:.2f} ({(a / b - 1) * 100:+.0f}%)")
