import os, pickle, sys, math
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fd_load import CSV_DIR, WORK_DIR

R = [r for r in pickle.load(open(os.path.join(WORK_DIR, "fd_rows.pkl"), "rb")) if r["rnd"] > 0.2]
disp = 1.06
def ratio(sel, label):
    y = sum(r["y"] for r in sel); e = sum(r["exp"] for r in sel); se = math.sqrt(disp * e) / e
    print(f"  {label:52s} n={len(sel):6d} rapporto {y/e:.2f} ±{1.96*se:.2f}")
def cat(r):
    hp, ap, n = r["pos"]; d = abs(hp - ap)
    if r["derby"]: return "derby (+20%)"
    if d <= 3 and hp <= 6: return "vertice, posizioni vicine (+10%)"
    if hp >= n - 3 or ap >= n - 3: return "una delle ultime 4 (+12%)"
    if d <= 2: return "posizioni vicine (+8%)"
    return "nessuna tensione (x1)"
print("Fattore tensione del modello, verificato su 25 anni (dalla 8a giornata circa):")
for c in ["derby (+20%)", "vertice, posizioni vicine (+10%)", "una delle ultime 4 (+12%)", "posizioni vicine (+8%)", "nessuna tensione (x1)"]:
    ratio([r for r in R if cat(r) == c], c)
print("Fase della stagione:")
for a, b in ((0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 0.9), (0.9, 1.01)):
    ratio([r for r in R if a <= r["rnd"] < b], f"tra il {int(a*100)}% e il {int(b*100)}% della stagione")
