"""Le squadre "pareggione" restano tali? 25 anni dei 5 grandi campionati (football-data.co.uk).
Scarto dalla media del campionato: quanto si trasmette dalla stagione prima, dalle ultime 3-5,
e dall'andata al ritorno. Serve a decidere come mescolare storico e stagione in corso.
Uso, dalla cartella del progetto: venv/bin/python tools/studio_cartellini/fd_pareggi.py"""
import csv, glob, io, math, os, sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fd_load import CSV_DIR

DIVS = ["E0", "I1", "SP1", "D1", "F1"]
M = defaultdict(list)
for f in glob.glob(os.path.join(CSV_DIR, "*.csv")):
    div, s = os.path.basename(f)[:-4].split("_")
    if div not in DIVS:
        continue
    year = 2000 + int(s[:2]) if int(s[:2]) < 50 else 1900 + int(s[:2])
    raw = open(f, "rb").read().decode("latin-1").lstrip("﻿")
    for r in csv.DictReader(io.StringIO(raw)):
        if r.get("FTR") in ("H", "D", "A") and r.get("HomeTeam"):
            M[(div, year)].append((r["HomeTeam"], r["AwayTeam"], r["FTR"] == "D"))

TS = defaultdict(lambda: [0, 0])
H1, H2 = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
LG = {}
for (div, s), ms in M.items():
    LG[(div, s)] = sum(d for _, _, d in ms) / len(ms)
    cnt = defaultdict(int)
    for h, a, d in ms:
        for t in (h, a):
            TS[(div, t, s)][0] += d; TS[(div, t, s)][1] += 1
            cnt[t] += 1
            half = H1 if cnt[t] <= 19 else H2
            half[(div, t, s)][0] += d; half[(div, t, s)][1] += 1


def corr(xs, ys):
    n = len(xs); mx = sum(xs) / n; my = sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return sxy / math.sqrt(sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys))


def slope(xs, ys):
    mx = sum(xs) / len(xs); my = sum(ys) / len(ys)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)


def prev_seasons(div, t, s, k):
    return [(TS[(div, t, s - j)], LG[(div, s - j)]) for j in range(1, k + 1)
            if (div, t, s - j) in TS and TS[(div, t, s - j)][1] >= 30]


for k, need in ((1, 1), (3, 3), (5, 5)):
    X, Y = [], []
    for (div, t, s), (d, n) in TS.items():
        if n < 30 or (div, s - 1) not in LG:
            continue
        p = prev_seasons(div, t, s, k)
        if len(p) >= need:
            X.append(sum(pp[0] - L * pp[1] for pp, L in p) / sum(pp[1] for pp, _ in p)); Y.append(d / n - LG[(div, s)])
    print(f"ultime {k} stagioni -> questa: n={len(X)}  correlazione {corr(X, Y):.2f}  si trasmette il {100 * slope(X, Y):.0f}%")

A, B = [], []
for key, (d, n) in H1.items():
    d2, n2 = H2.get(key, (0, 0))
    if n >= 17 and n2 >= 15:
        L = LG[(key[0], key[2])]; A.append(d / n - L); B.append(d2 / n2 - L)
print(f"andata -> ritorno: n={len(A)}  correlazione {corr(A, B):.2f}  si trasmette il {100 * slope(A, B):.0f}%")

R = []
for key, (d, n) in H1.items():
    div, t, s = key; d2, n2 = H2.get(key, (0, 0))
    p = prev_seasons(div, t, s, 3)
    if n >= 17 and n2 >= 15 and len(p) >= 2:
        L = LG[(div, s)]
        R.append((d / n - L, sum(pp[0] - Lp * pp[1] for pp, Lp in p) / sum(pp[1] for pp, _ in p), d2 / n2 - L))
best = min(((sum((y - a / 20 * x1 - b / 20 * x2) ** 2 for x1, x2, y in R), a / 20, b / 20)
            for a in range(21) for b in range(21)))
base = sum(y * y for _, _, y in R)
print(f"ritorno da andata + ultime 3 stagioni (n={len(R)}): peso andata {best[1]:.2f}, peso storico {best[2]:.2f}, "
      f"varianza spiegata {100 * (1 - best[0] / base):.1f}%")
for name, a, b in (("andata a peso pieno", 1, 0), ("storico a peso pieno", 0, 1)):
    e = sum((y - a * x1 - b * x2) ** 2 for x1, x2, y in R)
    print(f"   {name}: varianza spiegata {100 * (1 - e / base):.1f}%")
print("pareggi medi dal 2015:", {d: round(100 * sum(v for (dd, s), v in LG.items() if dd == d and s >= 2015)
                                          / sum(1 for (dd, s) in LG if dd == d and s >= 2015), 1) for d in DIVS})
