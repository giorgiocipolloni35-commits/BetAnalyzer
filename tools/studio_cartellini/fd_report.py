import os, pickle, sys, math
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fd_load import CSV_DIR, WORK_DIR

from collections import defaultdict
R = pickle.load(open(os.path.join(WORK_DIR, "fd_rows.pkl"), "rb"))
R = [r for r in R if r["rnd"] > 0.08]  # le prime giornate hanno un atteso fatto quasi solo dalla stagione prima
TOP = {"E0", "SP1", "I1", "D1", "F1"}
mean_y = sum(r["y"] for r in R) / len(R)
# dispersione: varianza dei residui / atteso
disp = sum((r["y"] - r["exp"]) ** 2 for r in R) / sum(r["exp"] for r in R)
print(f"partite {len(R)}, gialli medi {mean_y:.2f}, dispersione {disp:.2f} (1 = Poisson)")

def ratio(sel, label):
    if not sel:
        return
    y = sum(r["y"] for r in sel); e = sum(r["exp"] for r in sel)
    se = math.sqrt(disp * e) / e
    z = (y / e - 1) / se
    star = "***" if abs(z) > 3.3 else "**" if abs(z) > 2.6 else "*" if abs(z) > 2 else ""
    print(f"  {label:38s} n={len(sel):6d}  gialli {y/len(sel):4.2f}  atteso {e/len(sel):4.2f}  rapporto {y/e:4.2f} ±{1.96*se:.2f} {star}")

print("\nTaratura dell'atteso per epoca")
for a, b in ((2000, 2009), (2010, 2018), (2019, 2026)):
    ratio([r for r in R if a <= r["season"] <= b], f"{a}-{b + 1}")

print("\nGialli a partita per stagione, 5 grandi campionati")
by = defaultdict(lambda: [0, 0])
for r in R:
    if r["div"] in TOP:
        by[(r["div"], r["season"])][0] += 1; by[(r["div"], r["season"])][1] += r["y"]
for d in ["I1", "SP1", "E0", "D1", "F1"]:
    print(f"  {d:4s}", " ".join(f"{s % 100:02d}:{by[(d, s)][1] / by[(d, s)][0]:.1f}" for s in range(2000, 2027) if by[(d, s)][0] > 50))

print("\nDerby")
ratio([r for r in R if r["derby"] is None], "nessun derby")
ratio([r for r in R if r["derby"] == "stessa città/zona"], "stessa città/zona")
ratio([r for r in R if r["derby"] == "grande rivalità"], "grande rivalità")
ratio([r for r in R if r["derby"] and r["div"] in TOP], "derby, solo 5 grandi campionati")
ratio([r for r in R if r["derby"] and r["season"] >= 2019], "derby, dal 2019 (VAR)")

print("\nEquilibrio della partita (dalle quote 1X2)")
for lo, hi, lab in ((-1, -0.45, "trasferta nettamente favorita"), (-0.45, -0.15, "trasferta favorita"), (-0.15, 0.15, "equilibrata"),
                    (0.15, 0.45, "casa favorita"), (0.45, 0.65, "casa nettamente favorita"), (0.65, 1, "casa strafavorita")):
    ratio([r for r in R if r["bal"] is not None and lo <= r["bal"] < hi], lab)

print("\nGialli per squadra secondo chi è favorito (rapporto veri/attesi della squadra)")
for lab, f in (("favorita (prob. vittoria > avversaria di 30 punti)", lambda r, s: (r["bal"] if s == "h" else -r["bal"]) > 0.30),
               ("sfavorita di 30 punti", lambda r, s: (r["bal"] if s == "h" else -r["bal"]) < -0.30),
               ("alla pari", lambda r, s: abs(r["bal"]) <= 0.10)):
    y = e = n = 0
    for r in R:
        if r["bal"] is None:
            continue
        for s in ("h", "a"):
            if f(r, s):
                y += r["y" + s]; e += r["exp_" + s]; n += 1
    print(f"  {lab:50s} n={n:6d} rapporto {y / e:.2f}")

print("\nFine stagione (ultimo quarto)")
late = [r for r in R if r["rnd"] >= 0.75 and r["stake"][0]]
ratio([r for r in late if r["stake"] == ("lotta", "lotta")], "entrambe in lotta (salvezza o vertice)")
ratio([r for r in late if "lotta" in r["stake"] and "niente in palio" in r["stake"]], "una in lotta, l'altra no")
ratio([r for r in late if r["stake"] == ("niente in palio", "niente in palio")], "niente in palio per entrambe")
ratio([r for r in R if r["rnd"] < 0.75], "resto della stagione")

print("\nMese")
for mth in (8, 9, 10, 11, 12, 1, 2, 3, 4, 5):
    ratio([r for r in R if r["month"] == mth], f"mese {mth}")

print("\nGiorno")
for d, lab in enumerate(["lun", "mar", "mer", "gio", "ven", "sab", "dom"]):
    ratio([r for r in R if r["dow"] == d], lab)

print("\nPrecedente (ultima sfida tra le due, stessa o scorsa stagione)")
L = [r for r in R if r["last"]]
for lab, f in (("ultima sfida molto cattiva (+3 sull'atteso)", lambda v: v["y"] - v["exp"] >= 3),
               ("ultima sfida normale", lambda v: abs(v["y"] - v["exp"]) < 3),
               ("ultima sfida tranquilla (-3)", lambda v: v["y"] - v["exp"] <= -3),
               ("ultima sfida con espulsioni", lambda v: v["reds"] >= 1)):
    ratio([r for r in L if f(r["last"])], lab)

print("\nNeopromosse")
ratio([r for r in R if any(r["promoted"])], "almeno una neopromossa")
ratio([r for r in R if not any(r["promoted"])], "nessuna")

print("\nArbitro (Inghilterra, Scozia; almeno 10 partite già dirette)")
REF = [r for r in R if r["has_ref"]]
for lo, hi in ((0, 0.85), (0.85, 0.95), (0.95, 1.05), (1.05, 1.15), (1.15, 9)):
    sel = [r for r in REF if lo <= r["refm"] < hi]
    if sel:
        y = sum(r["y"] for r in sel); e0 = sum(r["noref"] for r in sel)
        print(f"  arbitro x{lo:.2f}-{hi:.2f}  n={len(sel):6d}  veri/atteso senza arbitro {y / e0:.2f}")

print("\nFalli: squadre che commettono più falli del solito (nella partita stessa, solo per capire)")
F = [r for r in R if r["fouls"][0] is not None and r["fouls"][1] is not None]
tf = sorted(r["fouls"][0] + r["fouls"][1] for r in F)
q1, q3 = tf[len(tf) // 4], tf[3 * len(tf) // 4]
ratio([r for r in F if sum(r["fouls"]) <= q1], f"partite con pochi falli (<= {q1})")
ratio([r for r in F if sum(r["fouls"]) >= q3], f"partite con tanti falli (>= {q3})")
