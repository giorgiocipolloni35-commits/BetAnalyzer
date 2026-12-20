import sys
import os
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fd_total2.py")).read().split("for name, tr, cal, te in")[0])
which = ["ref", "derby", "bal", "phase"]
TR = [r for r in R if r["season"] <= 2022]; CA = [r for r in R if r["season"] >= 2023]
w = fit(TR, which)
mu = lambda r: math.exp(sum(a * b for a, b in zip(w, feats(r, which))))
print("W =", [round(x, 4) for x in w])
cal = {}
for line in LINES:
    cal[line] = calfit([over(mu(r), line) for r in CA], [r["y"] > line for r in CA])
print("CAL =", {k: (round(a, 4), round(b, 4)) for k, (a, b) in cal.items()})
# controllo: medie
print("gialli medi 2023-27:", round(sum(r["y"] for r in CA) / len(CA), 2), "previsti:", round(sum(mu(r) for r in CA) / len(CA), 2))
