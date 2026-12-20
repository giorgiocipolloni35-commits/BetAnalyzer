"""Modulo contro modulo, 2012-2025, 7 campionati (archivio Transfermarkt, modulo iniziale di ogni squadra).
Per ogni squadra-partita un "atteso" di gialli fatto solo con dati precedenti: quanti gialli prende di
solito la squadra, quanti ne fa prendere l'avversaria, casa/trasferta, livello del campionato.
Poi: i gialli veri si scostano dall'atteso a seconda del modulo proprio e di quello avversario?
Uso, dalla cartella del progetto: venv/bin/python tools/studio_cartellini/tm_moduli.py"""
import csv, gzip, math, os, sys
from collections import defaultdict
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tm_load import TM_DIR, LEAGUES, Dec

rd = lambda n: csv.DictReader(gzip.open(os.path.join(TM_DIR, f"{n}.csv.gz"), "rt", encoding="utf-8"))


def family(f):
    """Famiglia del modulo: difesa (3/4/5) e punte (1/2/3)."""
    f = (f or "").strip()
    if not f:
        return None
    parts = f.split()[0].split("-")
    try:
        nums = [int(x) for x in parts]
    except ValueError:
        return None
    back = nums[0]
    fwd = nums[-1]
    if back == 5:
        back_s = "5 dietro"
    elif back == 3:
        back_s = "3 dietro"
    else:
        back_s = "4 dietro"
    if f.startswith("4-4-1-1"):
        fwd = 2
    return f"{back_s}, {fwd if fwd <= 3 else 3} punt{'a' if fwd == 1 else 'e'}"


def style(f):
    f = f or ""
    if f.startswith("5-") or "Defending" in f:
        return "difensivo"
    if "Attacking" in f or f.startswith("4-2-4") or f.startswith("3-4-3"):
        return "offensivo"
    return "normale"


G = {}
for x in rd("games"):
    if x["competition_id"] in LEAGUES and x["date"]:
        G[x["game_id"]] = dict(d=date.fromisoformat(x["date"]), season=int(x["season"]), lg=x["competition_id"],
                               h=int(x["home_club_id"]), a=int(x["away_club_id"]),
                               fh=x["home_club_formation"].strip(), fa=x["away_club_formation"].strip())
Y = defaultdict(lambda: defaultdict(int))
for x in rd("appearances"):
    if x["game_id"] in G:
        Y[x["game_id"]][int(x["player_club_id"])] += int(x["yellow_cards"] or 0)

taken, drawn = defaultdict(Dec), defaultdict(Dec)
lvl, home_adv = defaultdict(Dec), defaultdict(lambda: [0.0, 0.0])
rows = []
for gid in sorted(G, key=lambda g: G[g]["d"]):
    g = G[gid]
    if gid not in Y:
        continue
    d, lg = g["d"], g["lg"]
    le, ln = lvl[lg].get(d)
    L = le / ln if ln > 30 else 2.0
    hy, ay = home_adv[lg]
    hf = math.sqrt(hy / ay) if hy > 100 and ay > 100 else 0.95  # gialli in casa / in trasferta
    for club, opp, f_own, f_opp, is_home in ((g["h"], g["a"], g["fh"], g["fa"], True),
                                             (g["a"], g["h"], g["fa"], g["fh"], False)):
        te, tn = taken[club].get(d)
        de, dn = drawn[opp].get(d)
        t = (te + L * 6) / (tn + 6) / L
        o = (de + L * 6) / (dn + 6) / L
        exp = L * t * o * (hf if is_home else 1 / hf)
        y = Y[gid].get(club, 0)
        if g["season"] >= 2013 and tn > 5:
            rows.append(dict(season=g["season"], y=y, exp=exp, own=f_own, opp=f_opp,
                             fown=family(f_own), fopp=family(f_opp), sown=style(f_own), sopp=style(f_opp)))
    for club, opp, is_home in ((g["h"], g["a"], True), (g["a"], g["h"], False)):
        y = Y[gid].get(club, 0)
        taken[club].a += y; taken[club].b += 1
        drawn[opp].a += y; drawn[opp].b += 1
        lvl[lg].a += y; lvl[lg].b += 1
        home_adv[lg][0 if is_home else 1] += y

# taratura generale dell'atteso
k = sum(r["y"] for r in rows) / sum(r["exp"] for r in rows)
for r in rows:
    r["exp"] *= k
disp = sum((r["y"] - r["exp"]) ** 2 for r in rows) / sum(r["exp"] for r in rows)
print(f"squadre-partita {len(rows)}, con modulo {sum(1 for r in rows if r['fown'] and r['fopp'])}, "
      f"dispersione {disp:.2f}")


def table(title, key, min_n=400, top=None):
    acc = defaultdict(lambda: [0, 0, 0.0])
    for r in rows:
        kk = key(r)
        if kk is None:
            continue
        a = acc[kk]; a[0] += 1; a[1] += r["y"]; a[2] += r["exp"]
    items = [(kk, v) for kk, v in acc.items() if v[0] >= min_n]
    items.sort(key=lambda kv: -kv[1][1] / kv[1][2])
    print(f"\n{title}")
    shown = items if top is None else items[:top] + ([("…", None)] if len(items) > 2 * top else []) + items[-top:]
    for kk, v in shown:
        if v is None:
            print("   …"); continue
        n, y, e = v
        se = math.sqrt(disp * e) / e
        star = " *" if abs(y / e - 1) > 1.96 * se else ""
        print(f"  {str(kk):58s} n={n:6d}  rapporto {y / e:.2f} ±{1.96 * se:.2f}{star}")


table("Modulo proprio (famiglia)", lambda r: r["fown"])
table("Modulo avversario (famiglia): gialli che fa prendere", lambda r: r["fopp"])
table("Famiglia contro famiglia", lambda r: r["fown"] and r["fopp"] and f"{r['fown']}  contro  {r['fopp']}", 600)
table("Atteggiamento contro atteggiamento", lambda r: r["own"] and r["opp"] and f"{r['sown']} contro {r['sopp']}")
table("Modulo esatto contro modulo esatto (le 10 coppie più alte e le 10 più basse, almeno 300 casi)",
      lambda r: r["own"] and r["opp"] and f"{r['own']}  contro  {r['opp']}", 300, top=10)

# Prova di previsione: il modulo aggiunge qualcosa? Correzioni imparate 2013-2019 (rapporto ridotto
# verso 1 con 150 gialli di "prudenza"), provate 2020-2025.
TR = [r for r in rows if r["season"] <= 2019 and r["fown"] and r["fopp"]]
TE = [r for r in rows if r["season"] >= 2020 and r["fown"] and r["fopp"]]
KEYS = {"famiglia contro famiglia": lambda r: (r["fown"], r["fopp"]),
        "atteggiamento contro atteggiamento": lambda r: (r["sown"], r["sopp"]),
        "modulo esatto contro esatto": lambda r: (r["own"], r["opp"])}


def nll(R, m):
    return sum(r["exp"] * m(r) - r["y"] * math.log(r["exp"] * m(r)) + math.lgamma(r["y"] + 1) for r in R) / len(R)


ktr = sum(r["y"] for r in TR) / sum(r["exp"] for r in TR)
kte = sum(r["y"] for r in TE) / sum(r["exp"] for r in TE)
base = nll(TE, lambda r: kte)
print(f"\nProva di previsione (impara {len(TR)}, prova {len(TE)} squadre-partita)")
print(f"  {'solo atteso':40s} log loss {base:.5f}")
for label, key in KEYS.items():
    acc = defaultdict(lambda: [0, 0.0])
    for r in TR:
        a = acc[key(r)]; a[0] += r["y"]; a[1] += r["exp"] * ktr
    mult = {kk: (y + 150) / (e + 150) for kk, (y, e) in acc.items()}
    l = nll(TE, lambda r: kte * mult.get(key(r), 1.0))
    print(f"  + {label:38s} log loss {l:.5f}  guadagno {100 * (base - l) / base:+.3f}%")
