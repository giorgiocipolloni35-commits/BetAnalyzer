"""Giocatore contro una squadra precisa: chi ha già preso gialli (o segnato) contro quella squadra
ci ricasca più del previsto? Dati Transfermarkt 2012-2025, 7 campionati.
Atteso di base fatto solo con dati precedenti: ritmo del giocatore (gialli o gol ogni 90', con le
stagioni vecchie che pesano meno), minuti giocati, e quanto l'avversaria in generale fa prendere
gialli / concede gol. Poi si guarda se lo storico contro QUELLA squadra aggiunge qualcosa.
Imparato 2013-2019, provato 2020-2025.
Uso, dalla cartella del progetto: venv/bin/python tools/studio_cartellini/tm_contro_squadra.py gialli|gol"""
import csv, gzip, math, os, sys
from collections import defaultdict
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tm_load import TM_DIR as D, LEAGUES as LG
WHAT = sys.argv[1] if len(sys.argv) > 1 else "gialli"  # "gialli" o "gol"


def rd(n):
    return csv.DictReader(gzip.open(f"{D}/{n}.csv.gz", "rt", encoding="utf-8"))


G = {}
for x in rd("games"):
    if x["competition_id"] in LG and x["date"]:
        G[x["game_id"]] = (date.fromisoformat(x["date"]), int(x["season"]), x["competition_id"],
                           int(x["home_club_id"]), int(x["away_club_id"]))
apps = defaultdict(list)
for x in rd("appearances"):
    if x["game_id"] in G:
        m = int(x["minutes_played"] or 0)
        if m <= 0:
            continue
        v = int(x["yellow_cards"]) > 0 if WHAT == "gialli" else int(x["goals"]) > 0
        apps[x["game_id"]].append((int(x["player_id"]), int(x["player_club_id"]), m, int(v)))

HALF = 365.0  # le partite di un anno fa pesano la metà


class Dec:
    __slots__ = ("a", "b", "t")

    def __init__(self):
        self.a = self.b = 0.0; self.t = None

    def get(self, d):
        if self.t is not None:
            f = 0.5 ** ((d - self.t).days / HALF); self.a *= f; self.b *= f
        self.t = d
        return self.a, self.b


player = defaultdict(Dec)     # (eventi, minuti/90)
opp_allow = defaultdict(Dec)  # avversaria: eventi concessi agli altri, partite
league = defaultdict(Dec)     # campionato: eventi, minuti/90 ; e per squadra-partita
league_tm = defaultdict(Dec)
pair = defaultdict(lambda: [0, 0, 0.0])
tot = defaultdict(lambda: [0, 0.0])  # (giocatore, avversaria): presenze, eventi, attesi

rows = []
for gid in sorted(G, key=lambda g: G[g][0]):
    d, season, lg, h, a = G[gid]
    ap = apps.get(gid)
    if not ap:
        continue
    le, lm = league[lg].get(d)
    rate_lg = le / lm if lm > 50 else (0.17 if WHAT == "gialli" else 0.12)
    lte, ltn = league_tm[lg].get(d)
    per_team = lte / ltn if ltn > 20 else rate_lg * 11
    out = []
    for pid, club, mins, v in ap:
        opp = a if club == h else h
        pe, pm = player[pid].get(d)
        K = 8.0
        rate = (pe + rate_lg * K) / (pm + K)
        oe, on = opp_allow[opp].get(d)
        oppf = ((oe + per_team * 6) / (on + 6)) / per_team if per_team > 0 else 1.0
        lam = rate * mins / 90 * oppf
        p = min(max(1 - math.exp(-lam), 1e-4), 0.999)
        n_vs, y_vs, e_vs = pair[(pid, opp)]
        if season >= 2013 and pm > 5:
            ty, te = tot[pid]
            rows.append((season, p, v, n_vs, y_vs, e_vs, mins, (ty - y_vs) - (te - e_vs)))
        out.append((pid, club, opp, mins, v, p))
    # aggiornamento dopo la partita
    ev_by_club = defaultdict(int)
    for pid, club, opp, mins, v, p in out:
        player[pid].a += v; player[pid].b += mins / 90
        league[lg].a += v; league[lg].b += mins / 90
        ev_by_club[club] += v
        s = pair[(pid, opp)]; s[0] += 1; s[1] += v; s[2] += p
        tt = tot[pid]; tt[0] += v; tt[1] += p
    for club, opp in ((h, a), (a, h)):
        opp_allow[opp].a += ev_by_club[club]; opp_allow[opp].b += 1
        league_tm[lg].a += ev_by_club[club]; league_tm[lg].b += 1


def logit(p):
    return math.log(p / (1 - p))


def fit(X, Y, iters=25):
    k = len(X[0]); w = [0.0] * k; w[1] = 1.0
    for _ in range(iters):
        g = [0.0] * k; H = [[0.0] * k for _ in range(k)]
        for x, y in zip(X, Y):
            z = sum(a * b for a, b in zip(w, x)); q = 1 / (1 + math.exp(-z)); r = q * (1 - q)
            for i in range(k):
                g[i] += (y - q) * x[i]
                for j in range(k):
                    H[i][j] += r * x[i] * x[j]
        for i in range(k):
            H[i][i] += 1e-6
        # risolvi H dw = g
        A = [H[i][:] + [g[i]] for i in range(k)]
        for i in range(k):
            piv = max(range(i, k), key=lambda r_: abs(A[r_][i])); A[i], A[piv] = A[piv], A[i]
            for r_ in range(k):
                if r_ != i:
                    f = A[r_][i] / A[i][i]
                    A[r_] = [u - f * vv for u, vv in zip(A[r_], A[i])]
        w = [w[i] + A[i][k] / A[i][i] for i in range(k)]
    return w


def ll(X, Y, w):
    s = 0.0
    for x, y in zip(X, Y):
        q = 1 / (1 + math.exp(-sum(a * b for a, b in zip(w, x))))
        q = min(max(q, 1e-9), 1 - 1e-9)
        s -= y * math.log(q) + (1 - y) * math.log(1 - q)
    return s / len(Y)


FEATS = {
    "base": lambda n, y, e, o: [],
    "eccesso contro le ALTRE squadre": lambda n, y, e, o: [o],
    "altre + già fatto contro QUESTA": lambda n, y, e, o: [o, 1.0 if y > 0 else 0.0],
    "altre + eccesso contro QUESTA": lambda n, y, e, o: [o, y - e],
}
TR = [r for r in rows if r[0] <= 2019]; TE = [r for r in rows if r[0] >= 2020]
print(f"{WHAT}: presenze {len(rows)} (impara {len(TR)}, prova {len(TE)}), "
      f"con almeno un precedente contro l'avversaria {sum(r[3] > 0 for r in rows)}")
base_ll = None
for name, f in FEATS.items():
    X = [[1.0, logit(r[1])] + f(r[3], r[4], r[5], r[7]) for r in TR]; Y = [r[2] for r in TR]
    w = fit(X, Y)
    XT = [[1.0, logit(r[1])] + f(r[3], r[4], r[5], r[7]) for r in TE]; YT = [r[2] for r in TE]
    l = ll(XT, YT, w)
    if base_ll is None:
        base_ll = l; wb = w
        print(f"  {name:32s} log loss {l:.5f}")
    else:
        print(f"  {name:32s} log loss {l:.5f}  guadagno {100 * (base_ll - l) / base_ll:+.3f}%  pesi {[round(x, 3) for x in w[2:]]}")

# rapporto veri/attesi (atteso di base tarato) per gruppi di storico contro l'avversaria
cal = lambda r: 1 / (1 + math.exp(-(wb[0] + wb[1] * logit(r[1]))))
groups = defaultdict(lambda: [0, 0, 0.0])
for r in rows:
    n, y, e = r[3], r[4], r[5]
    if n == 0:
        k = "mai affrontata"
    elif n < 3:
        k = f"1-2 precedenti, {'mai' if y == 0 else str(min(y, 2)) + ('+' if y >= 2 else '')} {WHAT}"
    else:
        k = f"3+ precedenti, {'mai' if y == 0 else ('1' if y == 1 else '2+')} {WHAT}"
    if n >= 3 and y >= 2:
        k2 = "3+ precedenti, molto sopra l'atteso (veri >= 2x attesi)" if y >= 2 * e else None
        if k2:
            g = groups[k2]; g[0] += 1; g[1] += r[2]; g[2] += cal(r)
    g = groups[k]; g[0] += 1; g[1] += r[2]; g[2] += cal(r)
print("  Gruppo                                                  presenze  veri  attesi  rapporto")
for k in sorted(groups):
    n, y, e = groups[k]
    se = math.sqrt(e) / e if e else 0
    print(f"  {k:55s} {n:7d} {y:6d} {e:7.0f}   {y / e:.2f} ±{1.96 * se:.2f}")
