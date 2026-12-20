"""Cosa prevede il pareggio di UNA partita? 25 anni dei 5 grandi campionati + Eredivisie, Portogallo,
Championship (football-data.co.uk). Si confrontano, imparando fino al 2014 e provando dal 2015:
- media del campionato;
- tendenza delle due squadre (ultime 5 stagioni nel campionato, scarto dalla media);
- equilibrio: differenza di punti a partita finora (dalla 6a giornata);
- astinenza: partite consecutive senza pareggio delle due squadre (la martingala);
- pareggi della stagione in corso delle due squadre;
- quota del pareggio (media dei bookmaker, tolto il margine), dove c'è.
Uso, dalla cartella del progetto: venv/bin/python tools/studio_cartellini/fd_pareggi_partita.py"""
import csv, glob, io, math, os, sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fd_load import CSV_DIR

DIVS = ["E0", "I1", "SP1", "D1", "F1", "N1", "P1", "E1"]


def fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


games = defaultdict(list)
for f in glob.glob(os.path.join(CSV_DIR, "*.csv")):
    div, s = os.path.basename(f)[:-4].split("_")
    if div not in DIVS:
        continue
    year = 2000 + int(s[:2]) if int(s[:2]) < 50 else 1900 + int(s[:2])
    raw = open(f, "rb").read().decode("latin-1").lstrip("﻿")
    for i, r in enumerate(csv.DictReader(io.StringIO(raw))):
        if r.get("FTR") not in ("H", "D", "A") or not r.get("HomeTeam"):
            continue
        oh, od, oa = (fnum(r.get(k)) for k in ("AvgH", "AvgD", "AvgA"))
        if not od:
            oh, od, oa = (fnum(r.get(k)) for k in ("BbAvH", "BbAvD", "BbAvA"))
        pd_ = None
        if oh and od and oa:
            s_ = 1 / oh + 1 / od + 1 / oa; pd_ = (1 / od) / s_
        games[(div, year)].append((i, r["HomeTeam"].strip(), r["AwayTeam"].strip(), r["FTR"], pd_))

season_team = defaultdict(lambda: [0, 0])
LG = {}
for (div, y), ms in games.items():
    LG[(div, y)] = sum(m[3] == "D" for m in ms) / len(ms)
    for _, h, a, res, _ in ms:
        for t in (h, a):
            season_team[(div, t, y)][0] += res == "D"; season_team[(div, t, y)][1] += 1


def dev5(div, t, y):
    ss = [(season_team[(div, t, y - k)], LG[(div, y - k)]) for k in range(1, 6) if (div, t, y - k) in season_team]
    if not ss:
        return 0.0, 0
    n = sum(s[1] for s, _ in ss)
    return sum(s[0] - L * s[1] for s, L in ss) / n, len(ss)


CARRY = {0: 0.0, 1: 0.15, 2: 0.23, 3: 0.31, 4: 0.40, 5: 0.49}
rows = []
for (div, y), ms in games.items():
    if (div, y - 1) not in LG:
        continue
    Lp = sum(LG.get((div, y - k), 0) for k in range(1, 6) if (div, y - k) in LG) / sum(1 for k in range(1, 6) if (div, y - k) in LG)
    st = defaultdict(lambda: {"n": 0, "pts": 0, "d": 0, "dry": 0})
    for _, h, a, res, pd_ in sorted(ms):
        H, A = st[h], st[a]
        if H["n"] >= 5 and A["n"] >= 5:
            dh, nh = dev5(div, h, y); da, na = dev5(div, a, y)
            rows.append(dict(y=y, d=res == "D", L=Lp, tend=CARRY[nh] * dh + CARRY[na] * da,
                             gap=abs(H["pts"] / H["n"] - A["pts"] / A["n"]),
                             dry=H["dry"] + A["dry"], now=(H["d"] + A["d"]) / (H["n"] + A["n"]), pd=pd_))
        for t, side in ((h, "H"), (a, "A")):
            s = st[t]; s["n"] += 1; s["d"] += res == "D"
            s["pts"] += 1 if res == "D" else 3 if res == side else 0
            s["dry"] = 0 if res == "D" else s["dry"] + 1


def ll(R, f):
    out = 0.0
    for r in R:
        p = min(max(f(r), 0.01), 0.99); out -= math.log(p if r["d"] else 1 - p)
    return out / len(R)


TE = [r for r in rows if r["y"] >= 2015]
TR = [r for r in rows if r["y"] < 2015]
base = ll(TE, lambda r: r["L"])
print(f"partite di prova (dal 2015) {len(TE)}; pareggi {100 * sum(r['d'] for r in TE) / len(TE):.1f}%")


def fit1(name, g):
    """Coefficiente imparato fino al 2014, provato dopo: p = media + b * g(r)."""
    best = min((ll(TR, lambda r, b=b: r["L"] + b * g(r)), b) for b in [x / 100 for x in range(-60, 201, 2)])
    b = best[1]
    l = ll(TE, lambda r: r["L"] + b * g(r))
    print(f"  {name:48s} peso {b:+.2f}  guadagno {100 * (base - l) / base:+.3f}%")
    return b


b_t = fit1("tendenza delle due squadre (ultime 5 stagioni)", lambda r: r["tend"])
b_g = fit1("equilibrio (differenza punti a partita)", lambda r: r["gap"])
b_d = fit1("astinenza delle due squadre (partite senza X)", lambda r: r["dry"] / 10)
b_n = fit1("pareggi della stagione in corso", lambda r: r["now"] - r["L"])
l2 = ll(TE, lambda r: r["L"] + b_t * r["tend"] + b_g * r["gap"])
print(f"  {'tendenza + equilibrio':48s}             guadagno {100 * (base - l2) / base:+.3f}%")
Q = [r for r in TE if r["pd"]]
bq = ll(Q, lambda r: r["L"])
for name, f in (("quota del pareggio", lambda r: r["pd"]), ("quota + tendenza", lambda r: r["pd"] + b_t * r["tend"])):
    print(f"  {name:48s} (partite con quota {len(Q)})  guadagno {100 * (bq - ll(Q, f)) / bq:+.3f}%")
acc = defaultdict(lambda: [0, 0, 0.0])
for r in TE:
    k = "0-2" if r["dry"] <= 2 else "3-5" if r["dry"] <= 5 else "6-9" if r["dry"] <= 9 else "10-14" if r["dry"] <= 14 else "15+"
    acc[k][0] += 1; acc[k][1] += r["d"]; acc[k][2] += r["L"]
print("Astinenza sommata delle due squadre -> pareggi veri / media del campionato:")
for k in ("0-2", "3-5", "6-9", "10-14", "15+"):
    n, d, e = acc[k]
    print(f"  {k:6s} partite {n:6d}  pareggi {100 * d / n:.1f}%  media {100 * e / n:.1f}%")

# Tendenza e pareggi della stagione in corso insieme (per squadra: metà del peso sulla coppia)
best = min((ll(TR, lambda r, bt=bt, bn=bn: r["L"] + bt * r["tend"] + bn * (r["now"] - r["L"]) + b_g * r["gap"]), bt, bn)
           for bt in [x / 20 for x in range(0, 31)] for bn in [x / 50 for x in range(-5, 16)])
_, bt, bn = best
l3 = ll(TE, lambda r: r["L"] + bt * r["tend"] + bn * (r["now"] - r["L"]) + b_g * r["gap"])
print(f"tendenza {bt:.2f} + stagione in corso {bn:.2f} + equilibrio: guadagno {100 * (base - l3) / base:+.3f}% "
      f"(senza stagione in corso {100 * (base - l2) / base:+.3f}%); peso per squadra della stagione in corso {bn / 2:.2f}")
